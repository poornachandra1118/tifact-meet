"""
Branch Manager Panel views (/branch/).
Every view enforces strict backend branch isolation via @branch_manager_required,
verifies branch ownership before reading/mutating records, and projects only
required columns with .values(), .values_list(), and .only().
"""

import uuid
from datetime import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, Max, Min, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from admin_meet.exam_utils import get_available_subcourses_for_admin
from admin_meet.models import (
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    CourseCurriculum,
    LiveClass,
    StudentTopicAttempt,
    SubCourse,
)
from admin_meet.schedule_utils import auto_complete_expired_sessions
from admin_meet.session_auth import (
    encrypt_admin_password,
    find_existing_email_owner,
    hash_password,
    verify_password,
)
from admin_meet.subscription_utils import enforce_expired_subscriptions
from admin_meet.views import compute_batch_metrics, compute_session_duration_minutes
from branch.auth import (
    branch_manager_required,
    get_logged_in_branch_manager,
    login_branch_manager_session,
    logout_branch_manager_session,
)
from branch.models import Employee, StudentBatchTransferLog, StudentBranchTransfer, StudentStatusLog
from branch.services import (
    build_dashboard_analytics,
    check_trainer_schedule_conflict,
    compute_branch_subcourse_demand,
    compute_student_subcourse_tracking,
    compute_trainer_free_slots,
    filter_eligible_students_for_subcourses,
    get_admin_trainer_schedules_payload,
)
from student.models import StudentProfile
from trainer.models import TrainerProfile


# ==========================================
#  BRANCH MANAGER AUTHENTICATION
# ==========================================

def branch_login(request):
    enforce_expired_subscriptions()
    if get_logged_in_branch_manager(request) is not None:
        return redirect('branch_dashboard')

    error = request.session.pop('branch_manager_kicked_notice', None)
    identifier = ''

    if request.method == 'POST':
        identifier = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''

        emp = (
            Employee.objects.select_related('branch', 'created_by_admin')
            .filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier),
                designation='branch_manager',
            )
            .first()
        )
        pw_ok = False
        if emp is not None:
            pw_ok = verify_password(password, emp.password) or (
                password != password.strip() and verify_password(password.strip(), emp.password)
            )

        if emp is None or not pw_ok:
            error = 'Invalid Branch Manager username/email or password.'
        elif not emp.is_active:
            error = 'Your Branch Manager account is currently deactivated. Please contact your Institute Admin.'
        elif emp.branch is None:
            error = 'No branch has been assigned to your account yet. Please contact your Institute Admin.'
        elif not emp.branch.is_active:
            error = f'Your assigned branch "{emp.branch.branch_name}" is currently inactive.'
        elif emp.created_by_admin is None or not emp.created_by_admin.is_active or emp.created_by_admin.is_subscription_expired:
            error = 'Your Institute subscription is inactive or expired. Please contact your Institute Admin.'
        else:
            login_branch_manager_session(request, emp)
            messages.success(request, f'Welcome, {emp.full_name} — {emp.branch.branch_name}!')
            return redirect('branch_dashboard')

    return render(request, 'branch/login.html', {
        'error': error,
        'username_value': identifier,
    })


def branch_logout(request):
    logout_branch_manager_session(request)
    messages.info(request, 'Signed out from Branch Manager Panel.')
    return redirect('branch_login')


# ==========================================
#  BRANCH MANAGER DASHBOARD (BRANCH-ONLY)
# ==========================================

@branch_manager_required
def branch_dashboard(request):
    auto_complete_expired_sessions()
    branch = request.managed_branch
    admin_prof = request.branch_admin

    analytics = build_dashboard_analytics(admin_prof, branch_id=branch.branch_id)
    kpis = analytics['kpis']

    batches = (
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch)
        .select_related('course', 'trainer')
        .order_by('-created_at')
    )
    batch_records = [compute_batch_metrics(b) for b in batches]

    active_sessions = list(
        LiveClass.objects.filter(batch__created_by_admin=admin_prof, batch__branch=branch, status='active')
        .values(
            'class_id', 'session_title', 'meeting_id',
            'batch__batch_id', 'batch__batch_title', 'batch__trainer__trainer_full_name',
        )
        .order_by('-actual_start_time')
    )

    recent_students = list(
        StudentProfile.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('student_id', 'student_fullname', 'student_username', 'student_email', 'is_active', 'created_at')
        .order_by('-created_at')[:6]
    )

    subcourse_demand = compute_branch_subcourse_demand(admin_prof, branch)

    return render(request, 'branch/dashboard.html', {
        'active_nav': 'dashboard',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'kpis': kpis,
        'chart_payload': analytics['chart_payload'],
        'subcourse_breakdown': analytics['subcourse_breakdown'],
        'subcourse_demand': subcourse_demand,
        'batch_records': batch_records,
        'active_sessions': active_sessions,
        'recent_students': recent_students,
    })


# ==========================================
#  BRANCH MANAGER — STUDENT MANAGEMENT
# ==========================================

@branch_manager_required
def branch_students(request):
    branch = request.managed_branch
    admin_prof = request.branch_admin

    if request.method == 'POST':
        fullname = (request.POST.get('student_fullname') or '').strip()
        username = (request.POST.get('student_username') or '').strip()
        email = (request.POST.get('student_email') or '').strip()
        password = request.POST.get('student_password') or ''
        reference = (request.POST.get('reference') or '').strip()
        batch_id = (request.POST.get('batch_id') or '').strip()
        enrolled_sc_ids = request.POST.getlist('enrolled_subcourse_ids')

        if not fullname or not username or not email or not password:
            messages.error(request, 'Full name, username, email, and password are required.')
        else:
            email_owner = find_existing_email_owner(email)
            existing_student, lookup_err = StudentProfile.find_existing_profile(username=username, email=email)
            if email_owner is not None and email_owner != 'Student':
                messages.error(request, f'Email "{email}" is already registered as a {email_owner}.')
            elif lookup_err:
                messages.error(request, lookup_err)
            elif existing_student is not None and (
                existing_student.created_by_admin_id != admin_prof.admin_id
                or existing_student.branch_id != branch.branch_id
            ):
                messages.error(
                    request,
                    f'A student profile with username "{username}" or email "{email}" already exists in another branch or institute.',
                )
            else:
                reused_existing = existing_student is not None
                with transaction.atomic():
                    if reused_existing:
                        student = existing_student
                    else:
                        # Strictly locked to the manager's assigned branch
                        student = StudentProfile.objects.create(
                            student_fullname=fullname,
                            student_username=username,
                            student_email=email,
                            student_password=hash_password(password),
                            encrypted_password=encrypt_admin_password(password),
                            reference=reference or None,
                            created_by_admin=admin_prof,
                            branch=branch,
                        )
                    if enrolled_sc_ids:
                        valid_scs = SubCourse.objects.filter(
                            Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                            subcourse_id__in=enrolled_sc_ids,
                            is_active=True,
                        )
                        if reused_existing:
                            student.enrolled_subcourses.add(*valid_scs)
                        else:
                            student.enrolled_subcourses.set(valid_scs)
                    if batch_id:
                        batch = Batch.objects.filter(
                            batch_id=batch_id,
                            created_by_admin=admin_prof,
                            branch=branch,
                            is_active=True,
                            batch_status='on_going',
                        ).first()
                        has_alive_matching_sc = bool(
                            batch
                            and enrolled_sc_ids
                            and BatchSubCourse.objects.filter(
                                batch=batch,
                                is_completed=False,
                                subcourse_id__in=enrolled_sc_ids,
                            ).exists()
                        )
                        if has_alive_matching_sc:
                            BatchEnrollment.objects.get_or_create(
                                batch=batch,
                                student=student,
                                defaults={'status': 'active', 'created_by_admin': admin_prof},
                            )
                            batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
                            batch.save(update_fields=['total_strength'])
                        else:
                            messages.warning(
                                request,
                                'Selected batch was skipped because it is not an ongoing active branch batch with an alive matching subcourse.',
                            )
                if reused_existing:
                    messages.info(
                        request,
                        f'Student profile "{student.student_fullname}" (@{student.student_username}) already exists in {branch.branch_name} — reused existing profile without creating a duplicate.',
                    )
                else:
                    messages.success(request, f'Student "{fullname}" added to {branch.branch_name}.')
                return redirect('branch_students')

    search_q = (request.GET.get('q') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    students_qs = (
        StudentProfile.objects.filter(created_by_admin=admin_prof, branch=branch)
        .only('student_id', 'student_fullname', 'student_username', 'student_email', 'encrypted_password', 'reference', 'is_active', 'created_at')
        .prefetch_related('batchenrollment_set__batch__course')
        .order_by('-created_at')
    )
    if search_q:
        students_qs = students_qs.filter(
            Q(student_fullname__icontains=search_q)
            | Q(student_username__icontains=search_q)
            | Q(student_email__icontains=search_q)
            | Q(reference__icontains=search_q)
        )
    if status_filter == 'active':
        students_qs = students_qs.filter(is_active=True)
    elif status_filter == 'inactive':
        students_qs = students_qs.filter(is_active=False)

    student_list = list(students_qs)
    sc_tracking = compute_student_subcourse_tracking(
        [st.student_id for st in student_list],
        branch_id=branch.branch_id,
    )
    student_items = []
    active_student_items = []
    deactivated_student_items = []
    for st in student_list:
        enrs = [
            e for e in st.batchenrollment_set.all()
            if e.batch.branch_id == branch.branch_id and e.status == 'active'
        ]
        tr = sc_tracking.get(st.student_id, {})
        entry = {
            'student': st,
            'enrollments': enrs,
            'ongoing_subcourses': tr.get('ongoing', []),
            'completed_subcourses': tr.get('completed', []),
            'unallocated_subcourses': tr.get('unallocated', []),
            'enrolled_subcourse_ids': tr.get('enrolled_ids', []),
            'enrolled_subcourse_ids_csv': ','.join(tr.get('enrolled_ids', [])),
        }
        student_items.append(entry)
        if st.is_active:
            active_student_items.append(entry)
        else:
            deactivated_student_items.append(entry)

    branch_batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('batch_id', 'batch_title', 'trainer__trainer_full_name')
        .order_by('batch_title')
    )

    ongoing_active_batches = list(
        Batch.objects.filter(
            created_by_admin=admin_prof,
            branch=branch,
            is_active=True,
            batch_status='on_going',
        )
        .values('batch_id', 'batch_title', 'trainer__trainer_full_name', 'batch_timing')
        .order_by('batch_title')
    )
    ongoing_batch_ids = [b['batch_id'] for b in ongoing_active_batches]
    alive_sc_by_batch = {}
    if ongoing_batch_ids:
        for row in (
            BatchSubCourse.objects.filter(
                batch_id__in=ongoing_batch_ids,
                is_completed=False,
            )
            .values('batch_id', 'subcourse_id', 'subcourse__name')
            .order_by('subcourse__name')
        ):
            alive_sc_by_batch.setdefault(row['batch_id'], []).append({
                'subcourse_id': str(row['subcourse_id']),
                'name': row['subcourse__name'],
            })

    allocatable_ongoing_batches = []
    for b in ongoing_active_batches:
        alive_scs = alive_sc_by_batch.get(b['batch_id'], [])
        if not alive_scs:
            continue
        allocatable_ongoing_batches.append({
            'batch_id': str(b['batch_id']),
            'batch_title': b['batch_title'],
            'trainer_name': b['trainer__trainer_full_name'] or '',
            'batch_timing': b['batch_timing'] or '',
            'alive_subcourses': alive_scs,
        })

    return render(request, 'branch/students.html', {
        'active_nav': 'students',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'student_items': student_items,
        'active_student_items': active_student_items,
        'deactivated_student_items': deactivated_student_items,
        'batches': branch_batches,
        'allocatable_ongoing_batches': allocatable_ongoing_batches,
        'available_subcourses': get_available_subcourses_for_admin(admin_prof),
        'search_q': search_q,
        'status_filter': status_filter,
        'total_students': len(student_items),
    })


@branch_manager_required
def branch_student_detail(request, student_id):
    branch = request.managed_branch
    admin_prof = request.branch_admin

    # Strict branch ownership check -> 404 if another branch's student
    student = get_object_or_404(
        StudentProfile.objects.only(
            'student_id', 'student_fullname', 'student_username', 'student_email',
            'reference', 'is_active', 'created_at', 'branch_id',
        ),
        student_id=student_id,
        created_by_admin=admin_prof,
        branch=branch,
    )

    enrollments = list(
        BatchEnrollment.objects.filter(student=student, batch__branch=branch)
        .select_related('batch', 'batch__course', 'batch__trainer')
        .only(
            'id', 'status', 'enrolled_at',
            'batch__batch_id', 'batch__batch_title', 'batch__batch_status', 'batch__batch_timing',
            'batch__is_active', 'batch__deactivation_reason',
            'batch__course__course_title', 'batch__trainer__trainer_id', 'batch__trainer__trainer_full_name',
        )
        .order_by('-enrolled_at')
    )
    batch_ids = [e.batch_id for e in enrollments]
    sc_map = {}
    for row in BatchSubCourse.objects.filter(batch_id__in=batch_ids).values('batch_id', 'subcourse__name', 'is_completed'):
        sc_map.setdefault(row['batch_id'], []).append(row)
    for e in enrollments:
        e.subcourses = sc_map.get(e.batch_id, [])

    att_records = list(
        Attendance.objects.filter(student=student, live_class__batch__branch=branch)
        .values(
            'attendance_status', 'attendance_percentage', 'total_attended_minutes',
            'live_class__session_title', 'live_class__scheduled_date', 'live_class__batch__batch_title',
        )
        .order_by('-live_class__scheduled_date')[:20]
    )
    att_agg = Attendance.objects.filter(student=student, live_class__batch__branch=branch).aggregate(
        total=Count('attendance_id'),
        present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
        avg_pct=Avg('attendance_percentage'),
        total_mins=Sum('total_attended_minutes'),
    )
    att_summary = {
        'total': att_agg['total'] or 0,
        'present': att_agg['present'] or 0,
        'avg_pct': round(float(att_agg['avg_pct']), 1) if att_agg['avg_pct'] is not None else 0.0,
        'total_mins': att_agg['total_mins'] or 0,
    }

    exam_attempts = list(
        StudentTopicAttempt.objects.filter(student=student, activated_topic__batch__branch=branch)
        .values(
            'attempt_id', 'correct_answers', 'marks_obtained', 'total_questions', 'percentage', 'submitted_at',
            'activated_topic__topic__title', 'activated_topic__batch__batch_title',
        )
        .order_by('-submitted_at')[:15]
    )

    transfer_history = list(
        StudentBranchTransfer.objects.filter(student=student)
        .filter(Q(from_branch=branch) | Q(to_branch=branch))
        .values(
            'transfer_id', 'from_branch__branch_name', 'to_branch__branch_name',
            'reason', 'transferred_at',
        )
        .order_by('-transferred_at')[:10]
    )

    batch_transfer_logs = list(
        StudentBatchTransferLog.objects.filter(student=student)
        .filter(Q(branch=branch) | Q(from_batch__branch=branch) | Q(to_batch__branch=branch))
        .values(
            'log_id', 'from_batch_id', 'to_batch_id', 'from_batch_title', 'to_batch_title',
            'move_type', 'reason', 'moved_by_name', 'moved_by_role', 'moved_at',
        )
        .order_by('-moved_at')[:25]
    )

    student_status_logs = list(
        StudentStatusLog.objects.filter(student=student)
        .values('log_id', 'action', 'reason', 'acted_by_name', 'acted_by_role', 'acted_at')
        .order_by('-acted_at')[:25]
    )

    sc_tracking = compute_student_subcourse_tracking(
        [student.student_id],
        branch_id=branch.branch_id,
    )[student.student_id]

    return render(request, 'branch/student_detail.html', {
        'active_nav': 'students',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'student': student,
        'enrollments': enrollments,
        'subcourse_tracking': sc_tracking,
        'available_subcourses': get_available_subcourses_for_admin(admin_prof),
        'att_records': att_records,
        'att_summary': att_summary,
        'att_stats': att_summary,
        'exam_attempts': exam_attempts,
        'transfer_history': transfer_history,
        'batch_transfer_logs': batch_transfer_logs,
        'student_status_logs': student_status_logs,
    })


@branch_manager_required
@require_POST
def branch_student_edit(request, student_id):
    branch = request.managed_branch
    admin_prof = request.branch_admin

    # Strict branch ownership check; cannot edit or transfer another branch's student
    student = get_object_or_404(
        StudentProfile,
        student_id=student_id,
        created_by_admin=admin_prof,
        branch=branch,
    )
    fullname = (request.POST.get('student_fullname') or '').strip()
    email = (request.POST.get('student_email') or '').strip()
    reference = (request.POST.get('reference') or '').strip()
    new_password = request.POST.get('student_password') or ''
    next_view = (request.POST.get('next') or 'list').strip()

    if not fullname or not email:
        messages.error(request, 'Student name and email are required.')
    elif find_existing_email_owner(email, exclude_student_id=student.student_id) is not None:
        messages.error(request, f'Email "{email}" is already in use.')
    else:
        student.student_fullname = fullname
        student.student_email = email
        student.reference = reference or None
        update_fields = ['student_fullname', 'student_email', 'reference']
        if new_password:
            student.student_password = hash_password(new_password)
            student.encrypted_password = encrypt_admin_password(new_password)
            update_fields.extend(['student_password', 'encrypted_password'])
        student.save(update_fields=update_fields)
        if request.POST.get('subcourses_submitted') == '1':
            enrolled_sc_ids = request.POST.getlist('enrolled_subcourse_ids')
            valid_scs = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id__in=enrolled_sc_ids,
                is_active=True,
            )
            student.enrolled_subcourses.set(valid_scs)
        messages.success(request, f'Updated student "{student.student_fullname}".')

    if next_view == 'detail':
        return redirect('branch_student_detail', student_id=student.student_id)
    return redirect('branch_students')


@branch_manager_required
@require_POST
def branch_student_status(request, student_id):
    """Deactivate or reactivate a student strictly within the Branch Manager's assigned branch."""
    branch = request.managed_branch
    admin_prof = request.branch_admin
    student = get_object_or_404(
        StudentProfile,
        student_id=student_id,
        created_by_admin=admin_prof,
        branch=branch,
    )
    target_state = (request.POST.get('is_active') or '').strip().lower()
    want_active = target_state in ('1', 'true', 'active', 'on')
    next_view = (request.POST.get('next') or 'list').strip()

    if want_active and (not admin_prof.is_active or admin_prof.is_subscription_expired):
        messages.error(request, 'Cannot activate student while the institute subscription is inactive.')
        return redirect('branch_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('branch_students')

    prev_active = bool(student.is_active)
    reason = (request.POST.get('reason') or '').strip()
    student.is_active = want_active
    update_fields = ['is_active']
    if not want_active:
        student.active_session_token = ''
        update_fields.append('active_session_token')
    with transaction.atomic():
        student.save(update_fields=update_fields)
        if prev_active != want_active:
            StudentStatusLog.objects.create(
                student=student,
                action='activated' if want_active else 'deactivated',
                reason=reason,
                acted_by_name=request.branch_manager.full_name,
                acted_by_role='Branch Manager',
                created_by_admin=admin_prof,
                branch=branch,
            )

    if student.is_active:
        messages.success(request, f'Student "{student.student_fullname}" activated and moved back to Active Students.')
    else:
        messages.success(request, f'Student "{student.student_fullname}" deactivated and moved to the Deactivated Students list.')

    if next_view == 'detail':
        return redirect('branch_student_detail', student_id=student.student_id)
    return redirect('branch_students')


# ==========================================
#  BRANCH MANAGER — TRAINERS & AVAILABILITY
# ==========================================

@branch_manager_required
def branch_trainers(request):
    branch = request.managed_branch
    admin_prof = request.branch_admin
    search_q = (request.GET.get('q') or '').strip()

    trainers_qs = (
        TrainerProfile.objects.filter(created_by_admin=admin_prof, branch=branch)
        .only(
            'trainer_id', 'trainer_full_name', 'trainer_username', 'trainer_email',
            'trainer_mobile', 'trainer_skills', 'trainer_qualification',
            'trainer_experience', 'trainer_status', 'is_active',
        )
        .annotate(
            ongoing_batches=Count(
                'assigned_batches__batch_id',
                filter=Q(assigned_batches__branch=branch, assigned_batches__batch_status__in=['on_going', 'started_soon']),
                distinct=True,
            ),
            completed_batches=Count(
                'assigned_batches__batch_id',
                filter=Q(assigned_batches__branch=branch, assigned_batches__batch_status='completed'),
                distinct=True,
            ),
            online_sessions=Count(
                'created_live_classes__class_id',
                filter=Q(created_live_classes__batch__branch=branch),
                distinct=True,
            ),
        )
        .order_by('trainer_full_name')
    )
    if search_q:
        trainers_qs = trainers_qs.filter(
            Q(trainer_full_name__icontains=search_q)
            | Q(trainer_username__icontains=search_q)
            | Q(trainer_email__icontains=search_q)
            | Q(trainer_qualification__icontains=search_q)
        )

    trainer_items = []
    for tr in trainers_qs:
        slot_info = compute_trainer_free_slots(tr.trainer_id)
        trainer_items.append({
            'trainer': tr,
            'busy_batches': slot_info['busy_batches'],
            'free_slots': slot_info['free_slots'],
        })

    return render(request, 'branch/trainers.html', {
        'active_nav': 'trainers',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'trainer_items': trainer_items,
        'search_q': search_q,
    })


@branch_manager_required
def branch_trainer_detail(request, trainer_id):
    branch = request.managed_branch
    admin_prof = request.branch_admin

    trainer = get_object_or_404(
        TrainerProfile.objects.only(
            'trainer_id', 'trainer_full_name', 'trainer_username', 'trainer_email',
            'trainer_mobile', 'trainer_skills', 'trainer_qualification',
            'trainer_experience', 'trainer_status', 'is_active', 'branch_id',
        ),
        trainer_id=trainer_id,
        created_by_admin=admin_prof,
        branch=branch,
    )

    batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch, trainer=trainer)
        .values(
            'batch_id', 'batch_title', 'batch_status', 'batch_timing', 'batch_days',
            'total_strength', 'course__course_title', 'created_at',
        )
        .order_by('-created_at')
    )
    ongoing = [b for b in batches if b['batch_status'] in ('on_going', 'started_soon')]
    completed = [b for b in batches if b['batch_status'] == 'completed']

    online_sessions = list(
        LiveClass.objects.filter(created_by=trainer, batch__branch=branch)
        .values(
            'class_id', 'session_title', 'scheduled_date', 'starting_time', 'ending_time',
            'status', 'meeting_id', 'batch__batch_title',
        )
        .order_by('-scheduled_date', '-starting_time')[:20]
    )
    slot_info = compute_trainer_free_slots(trainer.trainer_id)

    return render(request, 'branch/trainer_detail.html', {
        'active_nav': 'trainers',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'trainer': trainer,
        'ongoing_batches': ongoing,
        'completed_batches': completed,
        'online_sessions': online_sessions,
        'free_slots': slot_info['free_slots'],
    })


# ==========================================
#  BRANCH MANAGER — BATCH MANAGEMENT & ALLOCATION
# ==========================================

@branch_manager_required
def branch_batches(request):
    auto_complete_expired_sessions()
    branch = request.managed_branch
    admin_prof = request.branch_admin

    if request.method == 'POST':
        batch_title = (request.POST.get('batch_title') or '').strip()
        course_id = (request.POST.get('course_id') or '').strip()
        new_course_title = (request.POST.get('new_course_title') or '').strip()
        trainer_id = (request.POST.get('trainer_id') or '').strip()
        start_time_str = (request.POST.get('start_time') or '').strip()
        end_time_str = (request.POST.get('end_time') or '').strip()
        batch_days = (request.POST.get('batch_days') or 'daily').strip()
        batch_descriptions = (request.POST.get('batch_descriptions') or '').strip()
        planned_str = request.POST.get('total_batch_duration_in_sessions') or '30'
        batch_status = (request.POST.get('batch_status') or 'on_going').strip()
        student_ids = request.POST.getlist('student_ids')
        subcourse_ids = request.POST.getlist('subcourse_ids')

        # Enforce trainer belongs strictly to this branch
        trainer = TrainerProfile.objects.filter(
            trainer_id=trainer_id,
            created_by_admin=admin_prof,
            branch=branch,
            trainer_status='active',
        ).first() if trainer_id else None

        course = CourseCurriculum.objects.filter(
            course_id=course_id,
            created_by_admin=admin_prof,
        ).first() if course_id else None

        if course is None and new_course_title:
            course, _ = CourseCurriculum.objects.get_or_create(
                created_by_admin=admin_prof,
                course_title=new_course_title,
                defaults={'course_duration': '12 Weeks', 'course_status': 'published'},
            )

        if not batch_title or trainer is None or course is None:
            messages.error(request, 'Batch title, course, and a branch-assigned active trainer are required.')
            return redirect('branch_batches')

        try:
            parsed_start = datetime.strptime(start_time_str, '%H:%M').time()
            parsed_end = datetime.strptime(end_time_str, '%H:%M').time()
        except ValueError:
            messages.error(request, 'Valid start time and end time are required.')
            return redirect('branch_batches')

        if parsed_end <= parsed_start:
            messages.error(request, 'Batch end time must be later than start time.')
            return redirect('branch_batches')

        if batch_days not in dict(Batch.DAYS_CHOICES):
            batch_days = 'daily'

        # Check trainer timetable conflict before saving
        conflict = check_trainer_schedule_conflict(
            trainer.trainer_id, parsed_start, parsed_end, batch_days
        )
        if conflict is not None:
            messages.error(
                request,
                f'Schedule conflict! {trainer.trainer_full_name} is already assigned to "{conflict["batch_title"]}" ({conflict["batch_timing"]}).',
            )
            return redirect('branch_batches')

        try:
            planned_sessions = max(1, int(planned_str))
        except ValueError:
            planned_sessions = 30

        with transaction.atomic():
            batch = Batch.objects.create(
                course=course,
                trainer=trainer,
                branch=branch,  # Always locked to assigned branch
                batch_title=batch_title,
                batch_descriptions=batch_descriptions,
                start_time=parsed_start,
                end_time=parsed_end,
                batch_days=batch_days,
                total_batch_duration_in_sessions=planned_sessions,
                room_name=f'room-{uuid.uuid4().hex[:8]}',
                batch_status=batch_status if batch_status in dict(Batch.STATUS_CHOICES) else 'on_going',
                created_by_admin=admin_prof,
            )

            mapped_batch_scs = []
            if subcourse_ids:
                valid_scs = list(
                    SubCourse.objects.filter(
                        Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                        subcourse_id__in=subcourse_ids,
                    ).only('subcourse_id', 'name')
                )
                for sc in valid_scs:
                    BatchSubCourse.objects.get_or_create(batch=batch, subcourse=sc)
                    mapped_batch_scs.append({'subcourse_id': sc.subcourse_id, 'name': sc.name})

            allocated = 0
            skipped_ineligible = 0
            if student_ids:
                # Strictly enforce students belong to THIS branch
                cand_dicts = list(
                    StudentProfile.objects.filter(
                        student_id__in=student_ids,
                        created_by_admin=admin_prof,
                        branch=branch,
                        is_active=True,
                    ).values('student_id', 'student_fullname')
                )
                eligible_dicts, skipped_ineligible = filter_eligible_students_for_subcourses(
                    cand_dicts, mapped_batch_scs
                )
                eligible_sids = [d['student_id'] for d in eligible_dicts]
                for sid in eligible_sids:
                    BatchEnrollment.objects.get_or_create(
                        batch=batch,
                        student_id=sid,
                        defaults={'status': 'active', 'created_by_admin': admin_prof},
                    )
                    allocated += 1
                batch.total_strength = allocated
                batch.save(update_fields=['total_strength'])

        skip_note = (
            f' ({skipped_ineligible} student(s) skipped because they already completed all selected subcourses).'
            if skipped_ineligible else ''
        )
        messages.success(
            request,
            f'Batch "{batch.batch_title}" created in {branch.branch_name} with {trainer.trainer_full_name} and {allocated} student(s).{skip_note}',
        )
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    status_filter = (request.GET.get('status') or '').strip()
    batches_qs = (
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch)
        .select_related('course', 'trainer', 'branch')
        .order_by('start_time', '-created_at')
    )
    if status_filter in dict(Batch.STATUS_CHOICES):
        batches_qs = batches_qs.filter(batch_status=status_filter)

    batch_records = [compute_batch_metrics(b) for b in batches_qs]
    active_or_deactivated_records = [
        rec for rec in batch_records if rec['batch'].batch_status != 'completed'
    ]
    completed_batch_records = [
        rec for rec in batch_records if rec['batch'].batch_status == 'completed'
    ]
    courses = list(
        CourseCurriculum.objects.filter(created_by_admin=admin_prof)
        .exclude(course_status='archived')
        .values('course_id', 'course_title')
        .order_by('course_title')
    )
    branch_trainers = list(
        TrainerProfile.objects.filter(created_by_admin=admin_prof, branch=branch, trainer_status='active')
        .values('trainer_id', 'trainer_full_name', 'trainer_username')
        .order_by('trainer_full_name')
    )
    branch_students_list = list(
        StudentProfile.objects.filter(created_by_admin=admin_prof, branch=branch, is_active=True)
        .values('student_id', 'student_fullname', 'student_username', 'student_email')
        .order_by('student_fullname')
    )
    st_tracking = compute_student_subcourse_tracking(
        [s['student_id'] for s in branch_students_list], branch_id=None
    )
    for s in branch_students_list:
        tr = st_tracking.get(s['student_id'], {})
        s['enrolled_scs_csv'] = ','.join(tr.get('enrolled_ids', []))
        s['completed_scs_csv'] = ','.join(sc['subcourse_id'] for sc in tr.get('completed', []))
        s['ongoing_scs_csv'] = ','.join(sc['subcourse_id'] for sc in tr.get('ongoing', []))
    available_subcourses = get_available_subcourses_for_admin(admin_prof)

    # Recent Batch Sessions strictly for this branch
    recent_live_classes = list(
        LiveClass.objects.filter(created_by_admin=admin_prof, batch__branch=branch)
        .select_related('batch', 'batch__trainer')
        .order_by('-scheduled_date', '-starting_time', '-created_at')[:15]
    )
    recent_sessions = []
    for lc in recent_live_classes:
        dur_min, is_act = compute_session_duration_minutes(lc)
        att_cnts = Attendance.objects.filter(live_class=lc).aggregate(
            present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
            absent=Count('attendance_id', filter=Q(attendance_status='absent')),
        )
        recent_sessions.append({
            'live_class': lc,
            'duration_min': dur_min,
            'is_actual': is_act,
            'present_count': att_cnts['present'] or 0,
            'absent_count': att_cnts['absent'] or 0,
        })

    return render(request, 'branch/batches.html', {
        'active_nav': 'batches',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'batch_records': batch_records,
        'active_or_deactivated_records': active_or_deactivated_records,
        'completed_batch_records': completed_batch_records,
        'courses': courses,
        'trainers': branch_trainers,
        'trainer_schedules': get_admin_trainer_schedules_payload(admin_prof, branch_id=branch.branch_id),
        'branch_students': branch_students_list,
        'available_subcourses': available_subcourses,
        'recent_sessions': recent_sessions,
        'status_filter': status_filter,
    })


@branch_manager_required
def branch_batch_detail(request, batch_id):
    auto_complete_expired_sessions()
    branch = request.managed_branch
    admin_prof = request.branch_admin

    # Strict branch ownership guard -> 404 if batch belongs to another branch
    batch = get_object_or_404(
        Batch.objects.select_related('course', 'trainer', 'branch'),
        batch_id=batch_id,
        created_by_admin=admin_prof,
        branch=branch,
    )
    metrics = compute_batch_metrics(batch)

    enrollments = list(
        BatchEnrollment.objects.filter(batch=batch)
        .select_related('student')
        .only(
            'id', 'status', 'enrolled_at',
            'student__student_id', 'student__student_fullname',
            'student__student_username', 'student__student_email',
            'student__is_active',
        )
        .order_by('status', 'student__student_fullname')
    )
    active_ids = [e.student_id for e in enrollments if e.status == 'active']

    # Only eligible active students from THIS branch who have >= 1 not-completed batch subcourse
    raw_available_students = list(
        StudentProfile.objects.filter(created_by_admin=admin_prof, branch=branch, is_active=True)
        .exclude(student_id__in=active_ids)
        .values('student_id', 'student_fullname', 'student_username', 'student_email')
        .order_by('student_fullname')
    )

    branch_trainers = list(
        TrainerProfile.objects.filter(created_by_admin=admin_prof, branch=branch, trainer_status='active')
        .values('trainer_id', 'trainer_full_name', 'trainer_username')
        .order_by('trainer_full_name')
    )
    courses = list(
        CourseCurriculum.objects.filter(created_by_admin=admin_prof)
        .values('course_id', 'course_title')
        .order_by('course_title')
    )
    available_subcourses = get_available_subcourses_for_admin(admin_prof)
    batch_subcourses = [
        {'subcourse_id': row['subcourse_id'], 'name': row['subcourse__name']}
        for row in BatchSubCourse.objects.filter(batch=batch)
        .values('subcourse_id', 'subcourse__name')
        .order_by('subcourse__name')
    ]
    selected_sc_ids = {sc['subcourse_id'] for sc in batch_subcourses}
    available_students, excluded_students_count = filter_eligible_students_for_subcourses(
        raw_available_students, batch_subcourses
    )

    live_classes = list(
        LiveClass.objects.filter(batch=batch)
        .order_by('-scheduled_date', '-starting_time', '-created_at')[:30]
    )
    session_rows = []
    for lc in live_classes:
        dur, is_act = compute_session_duration_minutes(lc)
        att_cnts = Attendance.objects.filter(live_class=lc).aggregate(
            present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
            absent=Count('attendance_id', filter=Q(attendance_status='absent')),
        )
        session_rows.append({
            'live_class': lc,
            'duration_min': dur,
            'is_actual': is_act,
            'present_count': att_cnts['present'] or 0,
            'absent_count': att_cnts['absent'] or 0,
        })

    # Per-student attendance summary inside this branch batch (with optional date filter)
    att_from_str = (request.GET.get('att_from') or '').strip()
    att_to_str = (request.GET.get('att_to') or '').strip()
    att_from_date = None
    att_to_date = None
    if att_from_str:
        try:
            att_from_date = datetime.strptime(att_from_str, '%Y-%m-%d').date()
        except ValueError:
            att_from_str = ''
    if att_to_str:
        try:
            att_to_date = datetime.strptime(att_to_str, '%Y-%m-%d').date()
        except ValueError:
            att_to_str = ''
    if att_from_date and att_to_date and att_from_date > att_to_date:
        att_from_date, att_to_date = att_to_date, att_from_date
        att_from_str, att_to_str = att_from_date.isoformat(), att_to_date.isoformat()

    lc_tracked_qs = LiveClass.objects.filter(batch=batch, status__in=['completed', 'active'])
    if att_from_date is not None:
        lc_tracked_qs = lc_tracked_qs.filter(scheduled_date__gte=att_from_date)
    if att_to_date is not None:
        lc_tracked_qs = lc_tracked_qs.filter(scheduled_date__lte=att_to_date)
    completed_or_active_count = lc_tracked_qs.count()

    student_attendance_summary = []
    allowed_att_statuses = ('active', 'completed') if batch.batch_status == 'completed' else ('active',)
    for enr in enrollments:
        if enr.status not in allowed_att_statuses:
            continue
        st_atts = Attendance.objects.filter(live_class__batch=batch, student=enr.student)
        if att_from_date is not None:
            st_atts = st_atts.filter(live_class__scheduled_date__gte=att_from_date)
        if att_to_date is not None:
            st_atts = st_atts.filter(live_class__scheduled_date__lte=att_to_date)
        agg = st_atts.aggregate(
            attended=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
            total_mins=Sum('total_attended_minutes'),
            avg_pct=Avg('attendance_percentage'),
        )
        student_attendance_summary.append({
            'student': enr.student,
            'attended': agg['attended'] or 0,
            'total_classes': completed_or_active_count,
            'total_minutes': agg['total_mins'] or 0,
            'avg_pct': round(float(agg['avg_pct']), 1) if agg['avg_pct'] is not None else 0.0,
        })

    if batch.batch_status == 'completed':
        # Completed batch: single unified list of students present through completion
        active_enrollments = [e for e in enrollments if e.status in ('active', 'completed')]
        dropped_enrollments = []
    else:
        active_enrollments = [e for e in enrollments if e.status == 'active']
        dropped_enrollments = [e for e in enrollments if e.status == 'dropped']

    move_target_batches = list(
        Batch.objects.filter(
            created_by_admin=admin_prof,
            branch=branch,
            is_active=True,
        )
        .exclude(batch_id=batch.batch_id)
        .exclude(batch_status='completed')
        .values('batch_id', 'batch_title', 'batch_timing', 'trainer__trainer_full_name')
        .order_by('batch_title')
    )

    batch_transfer_logs = list(
        StudentBatchTransferLog.objects.filter(Q(from_batch=batch) | Q(to_batch=batch))
        .values(
            'log_id', 'student_id', 'student__student_fullname', 'student__student_username',
            'from_batch_id', 'to_batch_id', 'from_batch_title', 'to_batch_title',
            'move_type', 'reason', 'moved_by_name', 'moved_by_role', 'moved_at',
        )
        .order_by('-moved_at')[:40]
    )
    outgoing_by_student = {}
    for lg in batch_transfer_logs:
        if lg['from_batch_id'] == batch.batch_id and lg['student_id'] not in outgoing_by_student:
            outgoing_by_student[lg['student_id']] = lg
    for enr in dropped_enrollments:
        enr.move_log = outgoing_by_student.get(enr.student_id)
    for enr in active_enrollments:
        enr.move_log = outgoing_by_student.get(enr.student_id) if batch.batch_status == 'completed' else None

    batch_student_ids = [e.student_id for e in enrollments]
    student_status_logs = list(
        StudentStatusLog.objects.filter(student_id__in=batch_student_ids)
        .values(
            'log_id', 'student_id', 'student__student_fullname', 'student__student_username',
            'action', 'reason', 'acted_by_name', 'acted_by_role', 'acted_at',
        )
        .order_by('-acted_at')[:30]
    ) if batch_student_ids else []

    return render(request, 'branch/batch_detail.html', {
        'active_nav': 'batches',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'batch': batch,
        'metrics': metrics,
        'curriculum': metrics['curriculum'],
        'enrollments': enrollments,
        'active_enrollments': active_enrollments,
        'dropped_enrollments': dropped_enrollments,
        'move_target_batches': move_target_batches,
        'batch_transfer_logs': batch_transfer_logs,
        'student_status_logs': student_status_logs,
        'available_students': available_students,
        'batch_subcourses_count': len(batch_subcourses),
        'excluded_students_count': excluded_students_count,
        'trainers': branch_trainers,
        'trainer_schedules': get_admin_trainer_schedules_payload(
            admin_prof, exclude_batch_id=batch.batch_id, branch_id=branch.branch_id
        ),
        'courses': courses,
        'available_subcourses': available_subcourses,
        'selected_subcourse_ids': selected_sc_ids,
        'session_rows': session_rows,
        'student_attendance_summary': student_attendance_summary,
        'att_from': att_from_str,
        'att_to': att_to_str,
    })


@branch_manager_required
@require_POST
def branch_batch_edit(request, batch_id):
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — it cannot be edited.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    batch_title = (request.POST.get('batch_title') or batch.batch_title).strip()
    course_id = (request.POST.get('course_id') or '').strip()
    trainer_id = (request.POST.get('trainer_id') or '').strip()
    start_time_str = (request.POST.get('start_time') or '').strip()
    end_time_str = (request.POST.get('end_time') or '').strip()
    batch_days = (request.POST.get('batch_days') or batch.batch_days).strip()
    batch_status = (request.POST.get('batch_status') or batch.batch_status).strip()
    planned_str = (request.POST.get('total_batch_duration_in_sessions') or '').strip()
    batch_descriptions = (request.POST.get('batch_descriptions') or '').strip()

    new_start = batch.start_time
    new_end = batch.end_time
    if start_time_str and end_time_str:
        try:
            new_start = datetime.strptime(start_time_str, '%H:%M').time()
            new_end = datetime.strptime(end_time_str, '%H:%M').time()
        except ValueError:
            messages.error(request, 'Invalid start or end time.')
            return redirect('branch_batch_detail', batch_id=batch.batch_id)
        if new_end <= new_start:
            messages.error(request, 'End time must be later than start time.')
            return redirect('branch_batch_detail', batch_id=batch.batch_id)

    new_trainer = batch.trainer
    if trainer_id and str(trainer_id) != str(batch.trainer_id):
        candidate = TrainerProfile.objects.filter(
            trainer_id=trainer_id,
            created_by_admin=admin_prof,
            branch=branch,
            trainer_status='active',
        ).first()
        if candidate is None:
            messages.error(request, 'Selected trainer does not belong to your branch.')
            return redirect('branch_batch_detail', batch_id=batch.batch_id)
        new_trainer = candidate

    if batch_status != 'completed':
        conflict = check_trainer_schedule_conflict(
            new_trainer.trainer_id,
            new_start,
            new_end,
            batch_days,
            exclude_batch_id=batch.batch_id,
        )
        if conflict is not None:
            messages.error(
                request,
                f'Trainer conflict! {new_trainer.trainer_full_name} is already scheduled for "{conflict["batch_title"]}" ({conflict["batch_timing"]}).',
            )
            return redirect('branch_batch_detail', batch_id=batch.batch_id)

    with transaction.atomic():
        batch.batch_title = batch_title
        batch.trainer = new_trainer
        batch.start_time = new_start
        batch.end_time = new_end
        if batch_days in dict(Batch.DAYS_CHOICES):
            batch.batch_days = batch_days
        if course_id:
            c_obj = CourseCurriculum.objects.filter(course_id=course_id, created_by_admin=admin_prof).first()
            if c_obj:
                batch.course = c_obj
        if batch_status in dict(Batch.STATUS_CHOICES):
            batch.batch_status = batch_status
        if planned_str:
            try:
                batch.total_batch_duration_in_sessions = max(1, int(planned_str))
            except ValueError:
                pass
        batch.batch_descriptions = batch_descriptions
        batch.branch = branch  # Never allow branch reassignment
        batch.save()
        if batch.batch_status == 'completed':
            BatchEnrollment.objects.filter(batch=batch, status='active').update(status='completed')

        if request.POST.get('subcourses_submitted') == '1':
            selected_sc_ids = set(request.POST.getlist('subcourse_ids'))
            valid_scs = list(
                SubCourse.objects.filter(
                    Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                    subcourse_id__in=selected_sc_ids,
                )
            )
            valid_ids = {sc.subcourse_id for sc in valid_scs}
            BatchSubCourse.objects.filter(batch=batch).exclude(subcourse_id__in=valid_ids).delete()
            for sc in valid_scs:
                BatchSubCourse.objects.get_or_create(batch=batch, subcourse=sc)

    messages.success(request, f'Batch "{batch.batch_title}" updated.')
    return redirect('branch_batch_detail', batch_id=batch.batch_id)


@branch_manager_required
@require_POST
def branch_batch_toggle_active(request, batch_id):
    """Deactivate (with required reason) or reactivate a batch strictly within this branch."""
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only.')
        return redirect('branch_batches')

    action = (request.POST.get('action') or 'deactivate').strip().lower()
    if action == 'activate':
        if batch.trainer_id and batch.start_time and batch.end_time:
            conflict = check_trainer_schedule_conflict(
                batch.trainer_id,
                batch.start_time,
                batch.end_time,
                batch.batch_days,
                exclude_batch_id=batch.batch_id,
            )
            if conflict is not None:
                messages.error(
                    request,
                    f'Cannot reactivate "{batch.batch_title}": trainer {batch.trainer.trainer_full_name} now conflicts with "{conflict["batch_title"]}" ({conflict["batch_timing"]}).',
                )
                return redirect('branch_batches')
        batch.is_active = True
        batch.deactivation_reason = ''
        batch.deactivated_at = None
        batch.save(update_fields=['is_active', 'deactivation_reason', 'deactivated_at'])
        messages.success(request, f'Batch "{batch.batch_title}" has been reactivated.')
        return redirect('branch_batches')

    # Deactivate requires a reason from the Branch Manager
    reason = (request.POST.get('deactivation_reason') or '').strip()
    if not reason:
        messages.error(request, 'Please provide a reason before deactivating a batch.')
        return redirect('branch_batches')

    batch.is_active = False
    batch.deactivation_reason = reason
    batch.deactivated_at = timezone.now()
    batch.save(update_fields=['is_active', 'deactivation_reason', 'deactivated_at'])
    messages.warning(request, f'Batch "{batch.batch_title}" deactivated. Reason: {reason}')
    return redirect('branch_batches')


@branch_manager_required
@require_POST
def branch_batch_close(request, batch_id):
    """Close / mark a branch batch as Completed so it moves to the Completed Batches table."""
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)

    with transaction.atomic():
        batch.batch_status = 'completed'
        batch.is_active = True
        batch.deactivation_reason = ''
        batch.deactivated_at = None
        batch.save(update_fields=['batch_status', 'is_active', 'deactivation_reason', 'deactivated_at'])
        BatchEnrollment.objects.filter(batch=batch, status='active').update(status='completed')
    messages.success(request, f'Batch "{batch.batch_title}" closed and moved to the Completed Batches table.')
    return redirect('branch_batches')


@branch_manager_required
@require_POST
def branch_batch_delete(request, batch_id):
    """Delete a branch batch ONLY before its first session has started."""
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)

    has_started_session = LiveClass.objects.filter(batch=batch).filter(
        Q(status__in=['active', 'completed']) | Q(actual_start_time__isnull=False)
    ).exists()
    if has_started_session:
        messages.error(
            request,
            f'Cannot delete "{batch.batch_title}" because its first session has already started. Use Deactivate or Close instead.',
        )
        return redirect('branch_batches')

    title = batch.batch_title
    batch.delete()
    messages.info(request, f'Batch "{title}" deleted.')
    return redirect('branch_batches')


@branch_manager_required
@require_POST
def branch_allocate_students(request, batch_id):
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — students cannot be added.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    student_ids = request.POST.getlist('student_ids')
    if not student_ids:
        messages.error(request, 'Please select at least one branch student to allocate.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    # Strictly validate students belong to THIS branch and have >= 1 pending batch subcourse
    cand_dicts = list(
        StudentProfile.objects.filter(
            student_id__in=student_ids,
            created_by_admin=admin_prof,
            branch=branch,
            is_active=True,
        ).values('student_id', 'student_fullname')
    )
    if not cand_dicts:
        messages.error(request, 'Selected students do not belong to your assigned branch.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    batch_subcourses = [
        {'subcourse_id': row['subcourse_id'], 'name': row['subcourse__name']}
        for row in BatchSubCourse.objects.filter(batch=batch).values('subcourse_id', 'subcourse__name')
    ]
    eligible_dicts, skipped_count = filter_eligible_students_for_subcourses(cand_dicts, batch_subcourses)
    if not eligible_dicts:
        messages.error(
            request,
            'Selected student(s) are not eligible because they have no pending/uncompleted subcourses from this batch.',
        )
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    with transaction.atomic():
        for st in eligible_dicts:
            BatchEnrollment.objects.update_or_create(
                batch=batch,
                student_id=st['student_id'],
                defaults={'status': 'active', 'created_by_admin': admin_prof},
            )
        batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
        batch.save(update_fields=['total_strength'])

    skip_note = f' ({skipped_count} ineligible student(s) skipped).' if skipped_count else ''
    messages.success(request, f'Allocated {len(eligible_dicts)} student(s) to "{batch.batch_title}".{skip_note}')
    return redirect('branch_batch_detail', batch_id=batch.batch_id)


@branch_manager_required
@require_POST
def branch_remove_student(request, batch_id, student_id):
    """Preserve allocation history by marking enrollment 'dropped' rather than destroying history."""
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — enrolled students cannot be modified.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)
    enr = BatchEnrollment.objects.filter(
        batch=batch,
        student_id=student_id,
        student__branch=branch,
    ).select_related('student').first()
    if enr:
        with transaction.atomic():
            enr.status = 'dropped'
            enr.save(update_fields=['status'])
            batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
            batch.save(update_fields=['total_strength'])
        messages.info(request, f'Marked {enr.student.student_fullname} as dropped from "{batch.batch_title}" (history preserved).')
    return redirect('branch_batch_detail', batch_id=batch.batch_id)


@branch_manager_required
@require_POST
def branch_move_student(request, batch_id, student_id):
    """
    Move an allocated student from `batch` to another active branch batch with a required reason.
      - Incomplete source batch: marks source enrollment 'dropped' (appears under Dropped Students)
        and enrolls student into destination batch.
      - Completed source batch: preserves student in the completed batch's single student list
        and enrolls student into destination batch.
    Records a StudentBatchTransferLog entry linked to both student and batches.
    """
    branch = request.managed_branch
    admin_prof = request.branch_admin
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof, branch=branch)

    target_batch_id = (request.POST.get('target_batch_id') or '').strip()
    reason = (request.POST.get('reason') or '').strip()

    if not reason:
        messages.error(request, 'Please provide a reason before moving the student.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    if not target_batch_id or str(target_batch_id) == str(batch.batch_id):
        messages.error(request, 'Please select a different destination batch.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    target_batch = Batch.objects.filter(
        batch_id=target_batch_id,
        created_by_admin=admin_prof,
        branch=branch,
        is_active=True,
    ).exclude(batch_status='completed').first()
    if target_batch is None:
        messages.error(request, 'Selected destination batch is invalid, inactive, or outside your branch.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    allowed_statuses = ['active', 'completed'] if batch.batch_status == 'completed' else ['active']
    enr = BatchEnrollment.objects.filter(
        batch=batch,
        student_id=student_id,
        student__branch=branch,
        status__in=allowed_statuses,
    ).select_related('student').first()
    if enr is None:
        messages.error(request, 'Student enrollment not found or cannot be moved from this batch.')
        return redirect('branch_batch_detail', batch_id=batch.batch_id)

    student = enr.student
    is_completed_source = batch.batch_status == 'completed'
    move_type = 'post_completion_move' if is_completed_source else 'mid_batch_move'

    with transaction.atomic():
        BatchEnrollment.objects.update_or_create(
            batch=target_batch,
            student=student,
            defaults={'status': 'active', 'created_by_admin': admin_prof},
        )
        target_batch.total_strength = BatchEnrollment.objects.filter(batch=target_batch, status='active').count()
        target_batch.save(update_fields=['total_strength'])

        if not is_completed_source:
            enr.status = 'dropped'
            enr.save(update_fields=['status'])
            batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
            batch.save(update_fields=['total_strength'])

        StudentBatchTransferLog.objects.create(
            student=student,
            from_batch=batch,
            to_batch=target_batch,
            from_batch_title=batch.batch_title,
            to_batch_title=target_batch.batch_title,
            move_type=move_type,
            reason=reason,
            moved_by_name=request.branch_manager.full_name,
            moved_by_role='Branch Manager',
            created_by_admin=admin_prof,
            branch=branch,
        )

    if is_completed_source:
        messages.success(
            request,
            f'Moved {student.student_fullname} to "{target_batch.batch_title}" (kept in completed batch list & logged).',
        )
    else:
        messages.success(
            request,
            f'Moved {student.student_fullname} to "{target_batch.batch_title}" and recorded under Dropped Students in "{batch.batch_title}".',
        )
    return redirect('branch_batch_detail', batch_id=batch.batch_id)


# ==========================================
#  BRANCH MANAGER — ATTENDANCE & TRAINING RECORDS
# ==========================================

@branch_manager_required
def branch_attendance(request):
    branch = request.managed_branch
    admin_prof = request.branch_admin

    branch_batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('batch_id', 'batch_title', 'trainer__trainer_full_name', 'batch_status')
        .order_by('batch_title')
    )
    valid_batch_ids = {str(b['batch_id']) for b in branch_batches}
    raw_batch_id = (request.GET.get('batch_id') or '').strip()
    selected_batch_id = raw_batch_id if raw_batch_id in valid_batch_ids else ''

    # Load sessions strictly for the selected batch in this branch
    batch_sessions = []
    if selected_batch_id:
        batch_sessions = list(
            LiveClass.objects.filter(
                created_by_admin=admin_prof,
                batch_id=selected_batch_id,
                batch__branch=branch,
            )
            .values('class_id', 'session_title', 'scheduled_date', 'starting_time', 'ending_time', 'status')
            .order_by('-scheduled_date', '-starting_time', '-created_at')
        )

    valid_class_ids = {str(s['class_id']) for s in batch_sessions}
    raw_class_id = (request.GET.get('class_id') or '').strip()
    selected_class_id = raw_class_id if raw_class_id in valid_class_ids else ''
    selected_session = next(
        (s for s in batch_sessions if str(s['class_id']) == selected_class_id),
        None,
    )
    selected_batch = next(
        (b for b in branch_batches if str(b['batch_id']) == selected_batch_id),
        None,
    )

    att_base = Attendance.objects.filter(created_by_admin=admin_prof, live_class__batch__branch=branch)
    if selected_batch_id:
        att_base = att_base.filter(live_class__batch_id=selected_batch_id)
    if selected_class_id:
        att_base = att_base.filter(live_class_id=selected_class_id)

    overall_stats = att_base.aggregate(
        total=Count('attendance_id'),
        avg_pct=Avg('attendance_percentage'),
        high_pct=Max('attendance_percentage'),
        low_pct=Min('attendance_percentage'),
        present=Count('attendance_id', filter=Q(attendance_status='present')),
        late=Count('attendance_id', filter=Q(attendance_status='late')),
        partial=Count('attendance_id', filter=Q(attendance_status='partial')),
        absent=Count('attendance_id', filter=Q(attendance_status='absent')),
    )

    # Batch-wise attendance summary (.values())
    batch_att_summary = list(
        Attendance.objects.filter(created_by_admin=admin_prof, live_class__batch__branch=branch)
        .values(
            'live_class__batch_id',
            'live_class__batch__batch_title',
            'live_class__batch__trainer__trainer_full_name',
            'live_class__batch__batch_status',
        )
        .annotate(
            sessions=Count('live_class_id', distinct=True),
            records=Count('attendance_id', distinct=True),
            avg_pct=Avg('attendance_percentage'),
            present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
        )
        .order_by('live_class__batch__batch_title')
    )

    # Optional date-range filter for Student-Wise Attendance
    att_from_str = (request.GET.get('att_from') or '').strip()
    att_to_str = (request.GET.get('att_to') or '').strip()
    att_from_date = None
    att_to_date = None
    if att_from_str:
        try:
            att_from_date = datetime.strptime(att_from_str, '%Y-%m-%d').date()
        except ValueError:
            att_from_str = ''
    if att_to_str:
        try:
            att_to_date = datetime.strptime(att_to_str, '%Y-%m-%d').date()
        except ValueError:
            att_to_str = ''
    if att_from_date and att_to_date and att_from_date > att_to_date:
        att_from_date, att_to_date = att_to_date, att_from_date
        att_from_str, att_to_str = att_from_date.isoformat(), att_to_date.isoformat()

    student_att_base = att_base
    if att_from_date is not None:
        student_att_base = student_att_base.filter(live_class__scheduled_date__gte=att_from_date)
    if att_to_date is not None:
        student_att_base = student_att_base.filter(live_class__scheduled_date__lte=att_to_date)

    # Student-wise attendance summary (.values())
    student_att_summary = list(
        student_att_base.values(
            'student_id',
            'student__student_fullname',
            'student__student_username',
            'student__branch_id',
        )
        .annotate(
            total_classes=Count('attendance_id', distinct=True),
            attended=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
            total_mins=Sum('total_attended_minutes'),
            avg_pct=Avg('attendance_percentage'),
            max_pct=Max('attendance_percentage'),
            min_pct=Min('attendance_percentage'),
        )
        .order_by('-avg_pct')
    )

    high_student_row = (
        max(
            student_att_summary,
            key=lambda r: (float(r['max_pct'] or 0), float(r['avg_pct'] or 0)),
        )
        if student_att_summary else None
    )
    low_student_row = (
        min(
            student_att_summary,
            key=lambda r: (
                float(r['min_pct']) if r['min_pct'] is not None else 101.0,
                float(r['avg_pct']) if r['avg_pct'] is not None else 101.0,
            ),
        )
        if student_att_summary else None
    )

    # Detailed session attendance records when a specific session is selected
    session_att_records = []
    if selected_class_id:
        session_att_records = list(
            att_base.values(
                'student_id',
                'student__student_fullname',
                'student__student_username',
                'attendance_status',
                'total_attended_minutes',
                'attendance_percentage',
                'join_date_time',
                'leave_date_time',
            ).order_by('student__student_fullname')
        )

    return render(request, 'branch/attendance.html', {
        'active_nav': 'attendance',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'batches': branch_batches,
        'selected_batch_id': selected_batch_id,
        'selected_batch': selected_batch,
        'batch_sessions': batch_sessions,
        'selected_class_id': selected_class_id,
        'selected_session': selected_session,
        'session_att_records': session_att_records,
        'stats': {
            'total': overall_stats['total'] or 0,
            'avg_pct': round(float(overall_stats['avg_pct']), 1) if overall_stats['avg_pct'] is not None else 0.0,
            'high_pct': round(float(overall_stats['high_pct']), 1) if overall_stats['high_pct'] is not None else 0.0,
            'low_pct': round(float(overall_stats['low_pct']), 1) if overall_stats['low_pct'] is not None else 0.0,
            'high_student_name': high_student_row['student__student_fullname'] if high_student_row else '',
            'high_student_id': str(high_student_row['student_id']) if (high_student_row and high_student_row['student__branch_id'] == branch.branch_id) else '',
            'low_student_name': low_student_row['student__student_fullname'] if low_student_row else '',
            'low_student_id': str(low_student_row['student_id']) if (low_student_row and low_student_row['student__branch_id'] == branch.branch_id) else '',
            'present': overall_stats['present'] or 0,
            'late': overall_stats['late'] or 0,
            'partial': overall_stats['partial'] or 0,
            'absent': overall_stats['absent'] or 0,
        },
        'batch_att_summary': batch_att_summary,
        'student_att_summary': student_att_summary,
        'att_from': att_from_str,
        'att_to': att_to_str,
    })


@branch_manager_required
def branch_training_records(request):
    auto_complete_expired_sessions()
    branch = request.managed_branch
    admin_prof = request.branch_admin

    trainer_records = list(
        TrainerProfile.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('trainer_id', 'trainer_full_name', 'trainer_username', 'trainer_status')
        .annotate(
            ongoing_batches=Count(
                'assigned_batches__batch_id',
                filter=Q(assigned_batches__branch=branch, assigned_batches__batch_status__in=['on_going', 'started_soon']),
                distinct=True,
            ),
            completed_batches=Count(
                'assigned_batches__batch_id',
                filter=Q(assigned_batches__branch=branch, assigned_batches__batch_status='completed'),
                distinct=True,
            ),
            sessions_conducted=Count(
                'created_live_classes__class_id',
                filter=Q(created_live_classes__batch__branch=branch, created_live_classes__status__in=['completed', 'active']),
                distinct=True,
            ),
            total_scheduled=Count(
                'created_live_classes__class_id',
                filter=Q(created_live_classes__batch__branch=branch),
                distinct=True,
            ),
        )
        .order_by('trainer_full_name')
    )

    recent_sessions = list(
        LiveClass.objects.filter(created_by_admin=admin_prof, batch__branch=branch)
        .values(
            'class_id', 'session_title', 'scheduled_date', 'starting_time', 'ending_time',
            'status', 'meeting_id', 'batch__batch_id', 'batch__batch_title',
            'created_by__trainer_full_name',
        )
        .order_by('-scheduled_date', '-starting_time')[:30]
    )

    ongoing_batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch, batch_status__in=['on_going', 'started_soon'])
        .values('batch_id', 'batch_title', 'batch_status', 'batch_timing', 'course__course_title', 'trainer__trainer_full_name', 'total_strength')
        .order_by('-created_at')
    )
    completed_batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch, batch_status='completed')
        .values('batch_id', 'batch_title', 'batch_timing', 'course__course_title', 'trainer__trainer_full_name', 'total_strength')
        .order_by('-created_at')
    )

    return render(request, 'branch/training_records.html', {
        'active_nav': 'training_records',
        'branch_manager': request.branch_manager,
        'branch': branch,
        'trainer_records': trainer_records,
        'recent_sessions': recent_sessions,
        'ongoing_batches': ongoing_batches,
        'completed_batches': completed_batches,
    })
