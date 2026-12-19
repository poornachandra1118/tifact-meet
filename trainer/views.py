import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib import messages
from django.db.models import Avg, Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from admin_meet.models import (
    ActivatedTopic,
    Assignment,
    AssignmentSubmission,
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    LiveClass,
    StudentTopicAttempt,
    Topic,
)
from admin_meet.exam_utils import (
    compute_trainer_exam_analytics,
    ensure_topic_has_15_questions,
    get_batch_curriculum_progress,
    get_or_generate_batch_topic_questions,
    sync_batch_subcourse_completion,
)
from admin_meet.schedule_utils import (
    auto_complete_expired_sessions,
    evaluate_batch_slot,
    evaluate_scheduled_session_slot,
    finalize_live_class,
    get_session_end_datetime,
)
from admin_meet.session_auth import (
    get_logged_in_trainer,
    login_trainer_session,
    logout_trainer_session,
    trainer_session_required,
    verify_password,
)
from student.models import StudentProfile
from trainer.models import TrainerProfile


# ==========================================
#  TRAINER SESSION AUTHENTICATION
# ==========================================

def trainer_login(request):
    from admin_meet.subscription_utils import enforce_expired_subscriptions
    enforce_expired_subscriptions()

    if get_logged_in_trainer(request) is not None:
        return redirect('trainer_dashboard')

    error = request.session.pop('trainer_kicked_notice', None)
    identifier = ''

    if request.method == 'POST':
        identifier = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''

        trainer = TrainerProfile.objects.select_related('created_by_admin').filter(
            Q(trainer_username__iexact=identifier) | Q(trainer_email__iexact=identifier)
        ).first()

        if trainer is None or not verify_password(password, trainer.trainer_password):
            error = 'Invalid username/email or password.'
        elif trainer.created_by_admin and (not trainer.created_by_admin.is_active or trainer.created_by_admin.is_subscription_expired):
            error = (
                'Your trainer account has been automatically deactivated because your Institute Admin '
                'subscription is inactive or expired. Please ask your Institute Admin to reactivate the subscription.'
            )
        elif trainer.trainer_status != 'active' or not trainer.is_active:
            error = f'Your trainer account is currently {trainer.trainer_status}. Contact the institute admin.'
        else:
            from admin_meet.session_auth import encrypt_admin_password
            from branch.models import Employee
            Employee.objects.filter(
                trainer_profile=trainer,
                encrypted_password='',
            ).update(encrypted_password=encrypt_admin_password(password))
            login_trainer_session(request, trainer)
            messages.success(request, f'Welcome back, {trainer.trainer_full_name}!')
            return redirect('trainer_dashboard')

    return render(request, 'trainer/trainer-login.html', {
        'error': error,
        'username_value': identifier,
    })


def trainer_logout(request):
    logout_trainer_session(request)
    messages.info(request, 'You have been logged out.')
    return redirect('trainer_login')


# ==========================================
#  TRAINER DASHBOARD & BATCH MANAGEMENT
# ==========================================

@trainer_session_required
def trainer_dashboard(request):
    trainer = request.trainer
    auto_complete_expired_sessions()
    now_local = timezone.localtime()

    batches_qs = (
        Batch.objects.filter(trainer=trainer)
        .select_related('course')
        .annotate(
            enrolled_count=Count(
                'batchenrollment',
                filter=Q(batchenrollment__status='active') | Q(batch_status='completed', batchenrollment__status='completed'),
                distinct=True,
            ),
            class_count=Count('live_classes', distinct=True),
        )
        .order_by('start_time', '-created_at')
    )

    active_sessions_qs = (
        LiveClass.objects.filter(batch__trainer=trainer, status='active')
        .select_related('batch')
        .order_by('ending_time', '-actual_start_time')
    )
    active_sessions = []
    active_batch_ids = set()
    for sess in active_sessions_qs:
        end_dt = get_session_end_datetime(sess)
        active_batch_ids.add(sess.batch_id)
        active_sessions.append({
            'session': sess,
            'end_dt_iso': end_dt.isoformat(),
            'end_time_str': sess.ending_time.strftime('%I:%M %p') if sess.ending_time else '',
        })

    batch_cards = []
    ready_now_batches = []
    upcoming_today_batches = []

    for batch in batches_qs:
        slot = evaluate_batch_slot(batch, enrolled_count=batch.enrolled_count, now_dt=now_local)
        is_currently_live = batch.batch_id in active_batch_ids
        item = {
            'batch': batch,
            'slot': slot,
            'is_currently_live': is_currently_live,
        }
        batch_cards.append(item)

        if not is_currently_live and batch.batch_status != 'completed':
            if slot['slot_status'] == 'in_window':
                ready_now_batches.append(item)
            elif slot['slot_status'] == 'upcoming_today' or (
                slot['slot_status'] == 'no_students' and slot['has_schedule'] and slot['is_today_scheduled']
                and batch.start_time and now_local.time() < batch.end_time
            ):
                upcoming_today_batches.append(item)

    upcoming_today_batches.sort(key=lambda x: x['batch'].start_time or datetime.max.time())
    next_batch_today = upcoming_today_batches[0] if upcoming_today_batches else None

    scheduled_sessions_qs = (
        LiveClass.objects.filter(batch__trainer=trainer, status='scheduled')
        .select_related('batch')
        .order_by('scheduled_date', 'starting_time')
    )
    scheduled_sessions = []
    for sess in scheduled_sessions_qs:
        enr_cnt = BatchEnrollment.objects.filter(batch=sess.batch, status='active').count()
        sched_slot = evaluate_scheduled_session_slot(sess, enrolled_count=enr_cnt, now_dt=now_local)
        scheduled_sessions.append({
            'session': sess,
            'slot': sched_slot,
            'enrolled_count': enr_cnt,
        })

    # Calculate average class duration in minutes from completed classes
    completed_classes = LiveClass.objects.filter(
        batch__trainer=trainer,
        status='completed',
        actual_start_time__isnull=False,
        actual_end_time__isnull=False,
    )
    durations = [
        max(1, int((lc.actual_end_time - lc.actual_start_time).total_seconds() // 60))
        for lc in completed_classes
    ]
    avg_duration_min = round(sum(durations) / len(durations)) if durations else 0

    # Assigned Branch & Branch Manager details (column-projected .values())
    branch_info = None
    if trainer.branch_id:
        from branch.models import Branch, Employee
        b_row = (
            Branch.objects.filter(branch_id=trainer.branch_id)
            .values(
                'branch_id', 'branch_name', 'branch_code', 'city',
                'address', 'phone', 'email',
                'branch_manager__full_name', 'branch_manager__email', 'branch_manager__mobile',
            )
            .first()
        )
        if b_row:
            mgr_name = b_row['branch_manager__full_name'] or ''
            mgr_email = b_row['branch_manager__email'] or ''
            mgr_mobile = b_row['branch_manager__mobile'] or ''
            if not mgr_name:
                mgr_emp = (
                    Employee.objects.filter(branch_id=trainer.branch_id, designation='branch_manager', is_active=True)
                    .values('full_name', 'email', 'mobile')
                    .first()
                )
                if mgr_emp:
                    mgr_name = mgr_emp['full_name']
                    mgr_email = mgr_emp['email']
                    mgr_mobile = mgr_emp['mobile']
            branch_info = {
                'branch_name': b_row['branch_name'],
                'branch_code': b_row['branch_code'],
                'city': b_row['city'],
                'address': b_row['address'],
                'phone': b_row['phone'],
                'email': b_row['email'],
                'manager_name': mgr_name,
                'manager_email': mgr_email,
                'manager_mobile': mgr_mobile,
            }

    # Batch & Student KPI counts for Trainer Dashboard
    available_batches_count = sum(
        1 for item in batch_cards if item['batch'].batch_status in ('on_going', 'started_soon')
    )
    completed_batches_count = sum(
        1 for item in batch_cards if item['batch'].batch_status == 'completed'
    )
    ongoing_enr_qs = BatchEnrollment.objects.filter(
        batch__trainer=trainer,
        batch__batch_status__in=['on_going', 'started_soon'],
        status='active',
    )
    ongoing_students_total = ongoing_enr_qs.count()
    ongoing_students_unique = ongoing_enr_qs.values('student_id').distinct().count()

    completed_students_qs = BatchEnrollment.objects.filter(
        batch__trainer=trainer,
    ).filter(
        Q(status='completed') | Q(batch__batch_status='completed', status='active')
    )
    completed_students_count = completed_students_qs.values('student_id').distinct().count()

    context = {
        'trainer': trainer,
        'branch_info': branch_info,
        'active_nav': 'dashboard',
        'now_local': now_local,
        'batch_cards': batch_cards,
        'active_sessions': active_sessions,
        'ready_now_batches': ready_now_batches,
        'next_batch_today': next_batch_today,
        'upcoming_today_batches': upcoming_today_batches,
        'scheduled_sessions': scheduled_sessions,
        'total_batches': len(batch_cards),
        'available_batches_count': available_batches_count,
        'completed_batches_count': completed_batches_count,
        'ongoing_students_total': ongoing_students_total,
        'ongoing_students_unique': ongoing_students_unique,
        'completed_students_count': completed_students_count,
        'active_students_count': trainer.total_trained_students,
        'avg_duration_min': avg_duration_min,
    }
    return render(request, 'trainer/trainer-dashboard.html', context)


@trainer_session_required
def trainer_schedule_status(request):
    """
    Lightweight polling endpoint that auto-completes expired live sessions and
    reports current active/next-batch state so the dashboard stays synced with
    the local system clock without manual refresh.
    """
    trainer = request.trainer
    ended_ids = auto_complete_expired_sessions()
    now_local = timezone.localtime()

    active_ids = list(
        LiveClass.objects.filter(batch__trainer=trainer, status='active')
        .values_list('class_id', flat=True)
    )
    in_window_ids = []
    for batch in Batch.objects.filter(trainer=trainer):
        slot = evaluate_batch_slot(batch, now_dt=now_local)
        if slot['can_start']:
            in_window_ids.append(str(batch.batch_id))

    return JsonResponse({
        'server_time': now_local.strftime('%I:%M:%S %p'),
        'ended_ids': ended_ids,
        'active_session_ids': [str(cid) for cid in active_ids],
        'can_start_batch_ids': in_window_ids,
    })


@trainer_session_required
def trainer_batch_details(request, batch_id):
    from admin_meet.views import compute_batch_metrics, compute_session_duration_minutes
    from branch.models import StudentBatchTransferLog

    trainer = request.trainer
    auto_complete_expired_sessions()
    now_local = timezone.localtime()
    batch = get_object_or_404(
        Batch.objects.select_related('course', 'trainer', 'branch'),
        batch_id=batch_id,
        trainer=trainer,
    )
    metrics = compute_batch_metrics(batch)

    all_enrollments = list(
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
    if batch.batch_status == 'completed':
        active_enrollments = [e for e in all_enrollments if e.status in ('active', 'completed')]
        dropped_enrollments = []
    else:
        active_enrollments = [e for e in all_enrollments if e.status == 'active']
        dropped_enrollments = [e for e in all_enrollments if e.status == 'dropped']

    enrolled_count = len(active_enrollments)
    batch_slot = evaluate_batch_slot(batch, enrolled_count=enrolled_count, now_dt=now_local)

    assignments = (
        Assignment.objects.filter(batch=batch)
        .prefetch_related('submissions__student')
        .order_by('-posted_at')
    )

    live_classes_qs = (
        LiveClass.objects.filter(batch=batch)
        .annotate(
            attended_count=Count(
                'attendance_records',
                filter=Q(attendance_records__attendance_status__in=['present', 'late', 'partial']),
                distinct=True,
            ),
            absent_count=Count(
                'attendance_records',
                filter=Q(attendance_records__attendance_status='absent'),
                distinct=True,
            ),
        )
        .order_by('-scheduled_date', '-starting_time', '-created_at')
    )
    live_classes = list(live_classes_qs)

    session_rows = []
    for lc in live_classes:
        dur_min, is_act = compute_session_duration_minutes(lc)
        session_rows.append({
            'live_class': lc,
            'duration_min': dur_min,
            'is_actual': is_act,
            'present_count': lc.attended_count or 0,
            'absent_count': lc.absent_count or 0,
        })

    active_session = next((lc for lc in live_classes if lc.status == 'active'), None)
    scheduled_sessions = [
        {
            'session': s,
            'slot': evaluate_scheduled_session_slot(s, enrolled_count=enrolled_count, now_dt=now_local),
        }
        for s in live_classes
        if s.status == 'scheduled'
    ]

    # Per-student attendance summary inside this batch (works for both Ongoing & Completed batches, with optional date filter)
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

    filtered_tracked_lcs = [
        lc for lc in live_classes
        if lc.status in ('completed', 'active')
        and (att_from_date is None or lc.scheduled_date >= att_from_date)
        and (att_to_date is None or lc.scheduled_date <= att_to_date)
    ]
    completed_or_active_count = len(filtered_tracked_lcs)
    student_attendance_summary = []
    for enr in active_enrollments:
        att_qs = Attendance.objects.filter(live_class__batch=batch, student=enr.student)
        if att_from_date is not None:
            att_qs = att_qs.filter(live_class__scheduled_date__gte=att_from_date)
        if att_to_date is not None:
            att_qs = att_qs.filter(live_class__scheduled_date__lte=att_to_date)
        agg = att_qs.aggregate(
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

    # Batch student movement & activation/deactivation audit logs (read-only for Trainer)
    batch_transfer_logs = list(
        StudentBatchTransferLog.objects.filter(Q(from_batch=batch) | Q(to_batch=batch))
        .values(
            'log_id', 'student_id', 'student__student_fullname', 'student__student_username',
            'from_batch_id', 'to_batch_id', 'from_batch_title', 'to_batch_title',
            'move_type', 'reason', 'moved_by_name', 'moved_by_role', 'moved_at',
        )
        .order_by('-moved_at')[:30]
    )
    outgoing_by_student = {}
    for lg in batch_transfer_logs:
        if lg['from_batch_id'] == batch.batch_id and lg['student_id'] not in outgoing_by_student:
            outgoing_by_student[lg['student_id']] = lg
    for enr in dropped_enrollments:
        enr.move_log = outgoing_by_student.get(enr.student_id)
    for enr in active_enrollments:
        enr.move_log = outgoing_by_student.get(enr.student_id) if batch.batch_status == 'completed' else None

    context = {
        'trainer': trainer,
        'active_nav': 'dashboard',
        'batch': batch,
        'metrics': metrics,
        'batch_slot': batch_slot,
        'curriculum': metrics['curriculum'],
        'enrollments': active_enrollments,
        'active_enrollments': active_enrollments,
        'dropped_enrollments': dropped_enrollments,
        'assignments': assignments,
        'live_classes': live_classes,
        'session_rows': session_rows,
        'student_attendance_summary': student_attendance_summary,
        'att_from': att_from_str,
        'att_to': att_to_str,
        'batch_transfer_logs': batch_transfer_logs,
        'active_session': active_session,
        'scheduled_sessions': scheduled_sessions,
    }
    return render(request, 'trainer/trainer-batch-detail.html', context)


# ==========================================
#  LIVE SESSIONS & MEETING ROOM (TRAINER)
# ==========================================

@trainer_session_required
@require_POST
def trainer_start_session(request, batch_id):
    trainer = request.trainer
    auto_complete_expired_sessions()
    now_local = timezone.localtime()
    batch = get_object_or_404(Batch, batch_id=batch_id, trainer=trainer)

    enrolled_count = BatchEnrollment.objects.filter(batch=batch, status='active').count()
    slot = evaluate_batch_slot(batch, enrolled_count=enrolled_count, now_dt=now_local)
    if not slot['can_start']:
        messages.error(request, f'Cannot start live session: {slot["lock_reason"]}.')
        return redirect('trainer_batch_details', batch_id=batch.batch_id)

    # Reuse existing active session for this batch if already live in this window
    existing_active = LiveClass.objects.filter(batch=batch, status='active').first()
    if existing_active:
        return redirect('trainer_meet_room', meeting_id=existing_active.meeting_id)

    session_title = (request.POST.get('session_title') or '').strip()
    if not session_title:
        session_title = f'Live Class: {batch.batch_title}'
    session_description = (request.POST.get('session_description') or '').strip()

    meeting_id = uuid.uuid4().hex[:12]

    live_class = LiveClass.objects.create(
        batch=batch,
        session_title=session_title,
        session_description=session_description,
        meeting_id=meeting_id,
        scheduled_date=now_local.date(),
        starting_time=batch.start_time,
        ending_time=batch.end_time,
        actual_start_time=timezone.now(),
        created_by=trainer,
        status='active',
    )
    if batch.batch_status == 'started_soon':
        batch.batch_status = 'on_going'
        batch.save(update_fields=['batch_status'])

    return redirect('trainer_meet_room', meeting_id=live_class.meeting_id)


@trainer_session_required
@require_POST
def trainer_schedule_session(request, batch_id):
    trainer = request.trainer
    batch = get_object_or_404(Batch, batch_id=batch_id, trainer=trainer)

    session_title = (request.POST.get('session_title') or '').strip()
    session_description = (request.POST.get('session_description') or '').strip()
    scheduled_date_str = request.POST.get('scheduled_date') or ''
    starting_time_str = request.POST.get('starting_time') or ''
    ending_time_str = request.POST.get('ending_time') or ''

    if not session_title or not scheduled_date_str or not starting_time_str or not ending_time_str:
        messages.error(request, 'Please fill in session title, date, start time, and end time.')
        return redirect('trainer_batch_details', batch_id=batch.batch_id)

    try:
        scheduled_date = datetime.strptime(scheduled_date_str, '%Y-%m-%d').date()
        starting_time = datetime.strptime(starting_time_str, '%H:%M').time()
        ending_time = datetime.strptime(ending_time_str, '%H:%M').time()
    except ValueError:
        messages.error(request, 'Invalid date or time format.')
        return redirect('trainer_batch_details', batch_id=batch.batch_id)

    LiveClass.objects.create(
        batch=batch,
        session_title=session_title,
        session_description=session_description,
        meeting_id=uuid.uuid4().hex[:12],
        scheduled_date=scheduled_date,
        starting_time=starting_time,
        ending_time=ending_time,
        created_by=trainer,
        status='scheduled',
    )
    messages.success(request, f'Session "{session_title}" scheduled.')
    return redirect('trainer_batch_details', batch_id=batch.batch_id)


@trainer_session_required
@require_POST
def trainer_launch_scheduled_session(request, class_id):
    trainer = request.trainer
    auto_complete_expired_sessions()
    live_class = get_object_or_404(
        LiveClass.objects.select_related('batch'),
        class_id=class_id,
        batch__trainer=trainer,
    )

    enrolled_count = BatchEnrollment.objects.filter(batch=live_class.batch, status='active').count()
    sched_slot = evaluate_scheduled_session_slot(live_class, enrolled_count=enrolled_count)
    if not sched_slot['can_start']:
        messages.error(request, f'Cannot start scheduled session: {sched_slot["lock_reason"]}.')
        return redirect('trainer_dashboard')

    if not live_class.meeting_id:
        live_class.meeting_id = uuid.uuid4().hex[:12]
    live_class.status = 'active'
    if not live_class.actual_start_time:
        live_class.actual_start_time = timezone.now()
    live_class.save(update_fields=['meeting_id', 'status', 'actual_start_time'])

    return redirect('trainer_meet_room', meeting_id=live_class.meeting_id)


@trainer_session_required
@require_POST
def trainer_end_session(request, class_id):
    trainer = request.trainer
    live_class = get_object_or_404(
        LiveClass.objects.select_related('batch'),
        class_id=class_id,
        batch__trainer=trainer,
    )
    finalize_live_class(
        live_class,
        ended_at=timezone.now(),
        reason_message='The trainer has ended this live session.',
    )
    messages.success(request, f'Session "{live_class.session_title}" has been ended.')
    return redirect('trainer_dashboard')


@trainer_session_required
def trainer_meet_room(request, meeting_id):
    trainer = request.trainer
    auto_complete_expired_sessions()
    live_class = get_object_or_404(
        LiveClass.objects.select_related('batch', 'batch__course', 'batch__trainer'),
        meeting_id=meeting_id,
        batch__trainer=trainer,
    )

    if live_class.status == 'cancelled':
        messages.error(request, 'This session was cancelled.')
        return redirect('trainer_dashboard')

    if live_class.status == 'completed':
        messages.info(request, f'Session "{live_class.session_title}" has completed its allocated time window.')
        return redirect('trainer_dashboard')

    if live_class.status == 'scheduled':
        enrolled_count = BatchEnrollment.objects.filter(batch=live_class.batch, status='active').count()
        sched_slot = evaluate_scheduled_session_slot(live_class, enrolled_count=enrolled_count)
        if not sched_slot['can_start']:
            messages.error(request, f'Cannot enter room yet: {sched_slot["lock_reason"]}.')
            return redirect('trainer_dashboard')
        live_class.status = 'active'
        if not live_class.actual_start_time:
            live_class.actual_start_time = timezone.now()
        live_class.save(update_fields=['status', 'actual_start_time'])

    started_iso = (live_class.actual_start_time or timezone.now()).isoformat()
    ends_iso = get_session_end_datetime(live_class).isoformat()

    return render(request, 'trainer/meeting-room-trainer.html', {
        'trainer': trainer,
        'live_class': live_class,
        'batch': live_class.batch,
        'started_iso': started_iso,
        'ends_iso': ends_iso,
    })


# ==========================================
#  ASSIGNMENTS & GRADING (TRAINER)
# ==========================================

@trainer_session_required
@require_POST
def trainer_create_assignment(request, batch_id):
    trainer = request.trainer
    batch = get_object_or_404(Batch, batch_id=batch_id, trainer=trainer)

    title = (request.POST.get('assignment_title') or '').strip()
    question = (request.POST.get('question') or '').strip()
    due_date_str = request.POST.get('due_date') or ''
    total_marks_str = request.POST.get('total_marks') or '100'
    allow_resubmission = request.POST.get('allow_resubmission') == 'on'
    attachment_file = request.FILES.get('attachment_file')

    if not title or not question or not due_date_str:
        messages.error(request, 'Title, instructions, and due date are required.')
        return redirect('trainer_batch_details', batch_id=batch.batch_id)

    due_dt = parse_datetime(due_date_str)
    if due_dt is None:
        try:
            due_dt = datetime.strptime(due_date_str, '%Y-%m-%dT%H:%M')
        except ValueError:
            messages.error(request, 'Invalid due date format.')
            return redirect('trainer_batch_details', batch_id=batch.batch_id)

    if timezone.is_naive(due_dt):
        due_dt = timezone.make_aware(due_dt)

    try:
        total_marks = max(1, int(total_marks_str))
    except ValueError:
        total_marks = 100

    Assignment.objects.create(
        batch=batch,
        assignment_title=title,
        question=question,
        total_marks=total_marks,
        due_date=due_dt,
        allow_resubmission=allow_resubmission,
        max_attempts=5 if allow_resubmission else 1,
        attachment_file=attachment_file,
        is_published=True,
        created_by=trainer,
    )
    messages.success(request, f'Assignment "{title}" published.')
    return redirect('trainer_batch_details', batch_id=batch.batch_id)


@trainer_session_required
@require_POST
def trainer_grade_submission(request, submission_id):
    submission = get_object_or_404(
        AssignmentSubmission.objects.select_related('assignment__batch'),
        submission_id=submission_id,
        assignment__batch__trainer=request.trainer,
    )

    marks_str = (request.POST.get('marks_obtained') or '').strip()
    feedback = (request.POST.get('feedback') or '').strip()

    try:
        marks = Decimal(marks_str)
    except (InvalidOperation, ValueError):
        messages.error(request, 'Please enter a valid numeric grade/marks.')
        return redirect('trainer_batch_details', batch_id=submission.assignment.batch.batch_id)

    total = Decimal(submission.assignment.total_marks or 100)
    pct = min(Decimal('100'), max(Decimal('0'), (marks / total) * Decimal('100')))
    if pct >= 90:
        grade_letter = 'A+'
    elif pct >= 80:
        grade_letter = 'A'
    elif pct >= 70:
        grade_letter = 'B'
    elif pct >= 60:
        grade_letter = 'C'
    elif pct >= 40:
        grade_letter = 'D'
    else:
        grade_letter = 'F'

    submission.marks_obtained = marks
    submission.grade = grade_letter
    submission.feedback = feedback
    submission.graded_at = timezone.now()
    submission.submitted_status = 'evaluated'
    submission.save()

    messages.success(request, f'Graded submission for {submission.student.student_fullname}.')
    return redirect('trainer_batch_details', batch_id=submission.assignment.batch.batch_id)


# ==========================================
#  ALLOCATED STUDENTS & REPORTS (TRAINER)
# ==========================================

@trainer_session_required
def trainer_students(request):
    """
    Trainer Students Directory & Batch-Wise Top Students Leaderboard:
    - Separates On-Going batch students and Completed batch students
    - Supports combinational search by Student Name, Batch, and Batch Timing
    - Computes batch-wise Top Student Board ranked by Attendance %, Assignment Score %, and Overall Performance
    """
    auto_complete_expired_sessions()
    trainer = request.trainer

    batches = list(
        Batch.objects.filter(trainer=trainer)
        .select_related('course')
        .order_by('batch_title')
    )
    batch_ids = [b.batch_id for b in batches]

    # 1. Session counts per batch (completed & active)
    completed_sessions_map = {
        row['batch_id']: row['cnt']
        for row in LiveClass.objects.filter(batch_id__in=batch_ids, status='completed')
        .values('batch_id')
        .annotate(cnt=Count('class_id'))
    }
    tracked_sessions_map = {
        row['batch_id']: row['cnt']
        for row in LiveClass.objects.filter(batch_id__in=batch_ids, status__in=['completed', 'active'])
        .values('batch_id')
        .annotate(cnt=Count('class_id'))
    }

    # 2. Published assignment totals per batch
    assignment_totals_map = {}
    for row in (
        Assignment.objects.filter(batch_id__in=batch_ids, is_published=True)
        .values('batch_id')
        .annotate(cnt=Count('assignment_id'), max_marks=Sum('total_marks'))
    ):
        assignment_totals_map[row['batch_id']] = {
            'count': row['cnt'] or 0,
            'max_marks': float(row['max_marks'] or 0),
        }

    # 3. Attendance aggregation per (batch_id, student_id)
    att_stats = {}
    for att in Attendance.objects.filter(live_class__batch_id__in=batch_ids).values(
        'live_class__batch_id',
        'student_id',
        'attendance_status',
        'attendance_percentage',
        'total_attended_minutes',
    ):
        key = (att['live_class__batch_id'], att['student_id'])
        bucket = att_stats.setdefault(key, {
            'attended_classes': 0,
            'records_count': 0,
            'sum_pct': 0.0,
            'total_minutes': 0,
        })
        bucket['records_count'] += 1
        bucket['sum_pct'] += float(att['attendance_percentage'] or 0)
        bucket['total_minutes'] += int(att['total_attended_minutes'] or 0)
        if att['attendance_status'] in ('present', 'late', 'partial'):
            bucket['attended_classes'] += 1

    # 4. Best assignment submission per (batch_id, student_id, assignment_id)
    best_subs = {}
    for sub in (
        AssignmentSubmission.objects.filter(assignment__batch_id__in=batch_ids)
        .select_related('assignment')
        .order_by('submitted_at')
    ):
        s_key = (sub.assignment.batch_id, sub.student_id, sub.assignment_id)
        prev = best_subs.get(s_key)
        if prev is None:
            best_subs[s_key] = sub
        else:
            prev_marks = float(prev.marks_obtained) if prev.marks_obtained is not None else -1.0
            cur_marks = float(sub.marks_obtained) if sub.marks_obtained is not None else -1.0
            if cur_marks >= prev_marks:
                best_subs[s_key] = sub

    sub_stats = {}
    for (b_id, s_id, _a_id), sub in best_subs.items():
        key = (b_id, s_id)
        bucket = sub_stats.setdefault(key, {
            'submitted_count': 0,
            'evaluated_count': 0,
            'marks_obtained': 0.0,
            'evaluated_max_marks': 0.0,
        })
        bucket['submitted_count'] += 1
        if sub.marks_obtained is not None:
            bucket['evaluated_count'] += 1
            bucket['marks_obtained'] += float(sub.marks_obtained)
            bucket['evaluated_max_marks'] += float(sub.assignment.total_marks or 0)

    # 5. Classify batches & build enrollments with performance metrics
    batch_meta = {}
    for b in batches:
        comp_cnt = completed_sessions_map.get(b.batch_id, 0)
        planned = b.total_batch_duration_in_sessions or 0
        is_completed = (b.batch_status == 'completed') or (planned > 0 and comp_cnt >= planned)
        timing_display = b.format_timing_display() or 'Timing Not Set'
        batch_meta[b.batch_id] = {
            'batch': b,
            'is_completed': is_completed,
            'timing_display': timing_display,
            'tracked_classes': tracked_sessions_map.get(b.batch_id, 0),
            'completed_classes': comp_cnt,
            'assignment_count': assignment_totals_map.get(b.batch_id, {}).get('count', 0),
            'assignment_max_marks': assignment_totals_map.get(b.batch_id, {}).get('max_marks', 0.0),
        }

    enrollments = (
        BatchEnrollment.objects.filter(
            batch_id__in=batch_ids,
            status__in=['active', 'completed'],
        )
        .select_related('student', 'batch', 'batch__course')
        .order_by('batch__batch_title', 'student__student_fullname')
    )

    batch_rows_grouped = {b.batch_id: [] for b in batches}
    unique_student_ids = set()

    for enr in enrollments:
        meta = batch_meta[enr.batch_id]
        unique_student_ids.add(enr.student_id)
        key = (enr.batch_id, enr.student_id)

        a_stat = att_stats.get(key, {
            'attended_classes': 0,
            'records_count': 0,
            'sum_pct': 0.0,
            'total_minutes': 0,
        })
        s_stat = sub_stats.get(key, {
            'submitted_count': 0,
            'evaluated_count': 0,
            'marks_obtained': 0.0,
            'evaluated_max_marks': 0.0,
        })

        total_classes = meta['tracked_classes']
        denom_classes = max(total_classes, a_stat['records_count'])
        attendance_pct = round(min(100.0, a_stat['sum_pct'] / denom_classes), 1) if denom_classes > 0 else 0.0

        assign_max = meta['assignment_max_marks'] if meta['assignment_max_marks'] > 0 else s_stat['evaluated_max_marks']
        assignment_pct = round(min(100.0, (s_stat['marks_obtained'] / assign_max) * 100.0), 1) if assign_max > 0 else 0.0

        has_classes = denom_classes > 0
        has_assignments = assign_max > 0
        if has_classes and has_assignments:
            overall_score = round((0.5 * attendance_pct) + (0.5 * assignment_pct), 1)
        elif has_classes:
            overall_score = attendance_pct
        elif has_assignments:
            overall_score = assignment_pct
        else:
            overall_score = 0.0

        if overall_score >= 85:
            perf_label, perf_badge = 'Top Performer', 'bg-warning text-dark'
        elif overall_score >= 70:
            perf_label, perf_badge = 'Excellent', 'bg-success'
        elif overall_score >= 50:
            perf_label, perf_badge = 'Good', 'bg-primary'
        elif overall_score > 0:
            perf_label, perf_badge = 'Improving', 'bg-info text-dark'
        else:
            perf_label, perf_badge = 'No Activity Yet', 'bg-secondary'

        row = {
            'student': enr.student,
            'batch': enr.batch,
            'enrollment': enr,
            'is_completed': meta['is_completed'],
            'timing_display': meta['timing_display'],
            'attended_classes': a_stat['attended_classes'],
            'total_classes': total_classes,
            'total_minutes': a_stat['total_minutes'],
            'attendance_pct': attendance_pct,
            'submitted_count': s_stat['submitted_count'],
            'evaluated_count': s_stat['evaluated_count'],
            'assignment_count': meta['assignment_count'],
            'marks_obtained': round(s_stat['marks_obtained'], 1),
            'assignment_max_marks': round(assign_max, 1),
            'assignment_pct': assignment_pct,
            'overall_score': overall_score,
            'perf_label': perf_label,
            'perf_badge': perf_badge,
            'batch_rank': 0,
        }
        batch_rows_grouped[enr.batch_id].append(row)

    # 6. Rank students batch-wise to build Student Boards & separate On-Going vs Completed lists
    batch_boards = []
    ongoing_student_rows = []
    completed_student_rows = []
    top_overall_performer = None

    for b in batches:
        meta = batch_meta[b.batch_id]
        b.timing_display_str = meta['timing_display']
        rows = batch_rows_grouped[b.batch_id]
        rows.sort(
            key=lambda r: (
                -r['overall_score'],
                -r['attendance_pct'],
                -r['assignment_pct'],
                -r['attended_classes'],
                -r['total_minutes'],
                r['student'].student_fullname.lower(),
            )
        )
        for idx, r in enumerate(rows, start=1):
            r['batch_rank'] = idx
            if meta['is_completed']:
                completed_student_rows.append(r)
            else:
                ongoing_student_rows.append(r)

        top_student = rows[0] if rows else None
        if top_student and (
            top_overall_performer is None
            or top_student['overall_score'] > top_overall_performer['overall_score']
        ):
            top_overall_performer = top_student

        batch_boards.append({
            'batch': b,
            'is_completed': meta['is_completed'],
            'timing_display': meta['timing_display'],
            'tracked_classes': meta['tracked_classes'],
            'assignment_count': meta['assignment_count'],
            'students': rows,
            'top_students': rows[:5],
            'top_student': top_student,
            'enrolled_count': len(rows),
        })

    ongoing_batches = [batch_meta[b.batch_id]['batch'] for b in batches if not batch_meta[b.batch_id]['is_completed']]
    completed_batches = [batch_meta[b.batch_id]['batch'] for b in batches if batch_meta[b.batch_id]['is_completed']]

    ongoing_timings = sorted({
        batch_meta[b.batch_id]['timing_display']
        for b in batches
        if not batch_meta[b.batch_id]['is_completed']
    })
    completed_timings = sorted({
        batch_meta[b.batch_id]['timing_display']
        for b in batches
        if batch_meta[b.batch_id]['is_completed']
    })
    all_timings = sorted({batch_meta[b.batch_id]['timing_display'] for b in batches})

    return render(request, 'trainer/trainer-students.html', {
        'trainer': trainer,
        'active_nav': 'students',
        'unique_students_count': len(unique_student_ids),
        'ongoing_student_rows': ongoing_student_rows,
        'completed_student_rows': completed_student_rows,
        'all_student_rows': ongoing_student_rows + completed_student_rows,
        'batch_boards': batch_boards,
        'top_overall_performer': top_overall_performer,
        'all_batches': batches,
        'all_timings': all_timings,
        'ongoing_batches': ongoing_batches,
        'ongoing_timings': ongoing_timings,
        'completed_batches': completed_batches,
        'completed_timings': completed_timings,
    })


@trainer_session_required
def trainer_student_detail(request, batch_id, student_id):
    """
    Batch-scoped Student Details page for Trainers (same structure as Branch Student Detail,
    strictly showing information regarding this particular batch owned by the logged-in trainer).
    """
    auto_complete_expired_sessions()
    trainer = request.trainer

    batch = get_object_or_404(
        Batch.objects.select_related('course', 'branch', 'trainer'),
        batch_id=batch_id,
        trainer=trainer,
    )
    enrollment = get_object_or_404(
        BatchEnrollment.objects.select_related('student', 'student__branch'),
        batch=batch,
        student_id=student_id,
    )
    student = enrollment.student

    # Batch subcourse progress strictly for this batch
    batch_subcourses = list(
        BatchSubCourse.objects.filter(batch=batch)
        .values('batch_subcourse_id', 'subcourse__name', 'is_completed')
        .order_by('subcourse__name')
    )
    batch_done = batch.batch_status == 'completed' or enrollment.status == 'completed'
    ongoing_subcourses = [
        sc for sc in batch_subcourses if not (batch_done or sc['is_completed'])
    ]
    completed_subcourses = [
        sc for sc in batch_subcourses if (batch_done or sc['is_completed'])
    ]

    # Attendance strictly for this student in this batch (.values())
    att_records = list(
        Attendance.objects.filter(student=student, live_class__batch=batch)
        .values(
            'attendance_status', 'attendance_percentage', 'total_attended_minutes',
            'live_class__session_title', 'live_class__scheduled_date',
        )
        .order_by('-live_class__scheduled_date', '-live_class__starting_time')[:25]
    )
    att_agg = Attendance.objects.filter(student=student, live_class__batch=batch).aggregate(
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

    # Exam attempts strictly for this student in this batch (.values())
    exam_attempts = list(
        StudentTopicAttempt.objects.filter(student=student, activated_topic__batch=batch)
        .values(
            'attempt_id', 'correct_answers', 'marks_obtained', 'total_questions',
            'percentage', 'submitted_at',
            'activated_topic__topic__title', 'activated_topic__batch_subcourse__subcourse__name',
        )
        .order_by('-submitted_at')[:20]
    )
    total_activated_exams = ActivatedTopic.objects.filter(batch=batch).count()
    exam_avg_pct = (
        round(sum(float(ex['percentage']) for ex in exam_attempts) / len(exam_attempts), 1)
        if exam_attempts else 0.0
    )

    # Assignment submissions strictly for this student in this batch
    batch_assignments = list(
        Assignment.objects.filter(batch=batch, is_published=True)
        .values('assignment_id', 'assignment_title', 'total_marks', 'due_date')
        .order_by('-posted_at')
    )
    sub_map = {
        row['assignment_id']: row
        for row in AssignmentSubmission.objects.filter(
            assignment__batch=batch, student=student
        ).values(
            'assignment_id', 'submitted_status', 'marks_obtained',
            'grade', 'feedback', 'submitted_at',
        )
    }
    assignment_rows = []
    for asgn in batch_assignments:
        sub = sub_map.get(asgn['assignment_id'])
        assignment_rows.append({
            'title': asgn['assignment_title'],
            'total_marks': asgn['total_marks'],
            'due_date': asgn['due_date'],
            'status': sub['submitted_status'] if sub else 'not_submitted',
            'marks_obtained': sub['marks_obtained'] if sub else None,
            'grade': sub['grade'] if sub else '',
            'feedback': sub['feedback'] if sub else '',
            'submitted_at': sub['submitted_at'] if sub else None,
        })

    return render(request, 'trainer/trainer-student-detail.html', {
        'trainer': trainer,
        'active_nav': 'students',
        'batch': batch,
        'enrollment': enrollment,
        'student': student,
        'batch_timing': batch.format_timing_display(),
        'batch_subcourses': batch_subcourses,
        'ongoing_subcourses': ongoing_subcourses,
        'completed_subcourses': completed_subcourses,
        'att_summary': att_summary,
        'att_records': att_records,
        'exam_attempts': exam_attempts,
        'total_activated_exams': total_activated_exams,
        'exam_avg_pct': exam_avg_pct,
        'assignment_rows': assignment_rows,
    })


@trainer_session_required
def trainer_reports(request):
    trainer = request.trainer

    batches = list(
        Batch.objects.filter(trainer=trainer)
        .select_related('course', 'branch')
        .order_by('batch_title')
    )
    batch_summaries = []
    chart_labels = []
    chart_values = []
    chart_items = []

    for batch in batches:
        completed_count = batch.live_classes.filter(status='completed').count()
        if batch.batch_status == 'completed':
            enrolled_count = BatchEnrollment.objects.filter(
                batch=batch, status__in=['active', 'completed']
            ).count()
        else:
            enrolled_count = BatchEnrollment.objects.filter(
                batch=batch, status='active'
            ).count()
        avg_att = Attendance.objects.filter(live_class__batch=batch).aggregate(
            avg_pct=Avg('attendance_percentage')
        )['avg_pct']
        avg_rate = round(float(avg_att), 1) if avg_att is not None else 0.0

        if batch.batch_status == 'completed':
            status_category = 'completed'
        elif not batch.is_active:
            status_category = 'deactivated'
        else:
            status_category = 'active'

        batch_summaries.append({
            'batch': batch,
            'completed_count': completed_count,
            'enrolled_count': enrolled_count,
            'avg_rate': avg_rate,
            'status_category': status_category,
            'timing_display': batch.format_timing_display() or '',
        })
        chart_labels.append(batch.batch_title)
        chart_values.append(avg_rate)
        chart_items.append({
            'batch_id': str(batch.batch_id),
            'title': batch.batch_title,
            'avg_rate': avg_rate,
            'status': status_category,
            'completed_count': completed_count,
            'enrolled_count': enrolled_count,
        })

    student_engagement = (
        Attendance.objects.filter(
            live_class__batch__trainer=trainer,
            attendance_status__in=['present', 'late', 'partial'],
        )
        .values('student__student_username', 'student__student_fullname')
        .annotate(
            classes_attended=Count('attendance_id'),
            total_minutes=Sum('total_attended_minutes'),
        )
        .order_by('-total_minutes', '-classes_attended')[:20]
    )

    return render(request, 'trainer/trainer-reports.html', {
        'trainer': trainer,
        'active_nav': 'reports',
        'batch_summaries': batch_summaries,
        'student_engagement': student_engagement,
        'chart_data': {
            'labels': chart_labels,
            'values': chart_values,
            'items': chart_items,
        },
    })


# ==========================================
#  EXAMINATION, TOPIC ACTIVATION & PERFORMANCE (TRAINER)
# ==========================================

@trainer_session_required
def trainer_examination(request):
    """
    Trainer Examination Hub:
    - Select assigned batch -> see only Admin-allocated subcourses for that batch
    - Select subcourse -> pick 1 or multiple unactivated topics -> Activate for Students
    - Already activated topics cannot be re-selected and appear under Completed Topics
    """
    trainer = request.trainer
    batches = list(
        Batch.objects.filter(trainer=trainer)
        .select_related('course')
        .order_by('batch_title')
    )

    batch_id_param = (request.GET.get('batch_id') or '').strip()
    subcourse_id_param = (request.GET.get('subcourse_id') or '').strip()

    selected_batch = None
    if batch_id_param:
        selected_batch = next((b for b in batches if str(b.batch_id) == batch_id_param), None)
    if selected_batch is None and batches:
        selected_batch = batches[0]

    curriculum = None
    selected_sc_item = None
    available_topics = []
    activated_topics_in_sc = []

    if selected_batch is not None:
        curriculum = get_batch_curriculum_progress(selected_batch)
        sc_items = curriculum['subcourse_items']
        if subcourse_id_param:
            selected_sc_item = next(
                (item for item in sc_items if str(item['subcourse'].subcourse_id) == subcourse_id_param),
                None,
            )
        if selected_sc_item is None and sc_items:
            selected_sc_item = sc_items[0]

        if selected_sc_item is not None:
            available_topics = selected_sc_item['remaining_topics']
            activated_topics_in_sc = selected_sc_item['activated_topics']
            # Attach live dynamic Question Bank counts to each topic for trainer visibility
            from admin_meet.models import MCQQuestion
            t_ids = [t.topic_id for t in available_topics] + [a.topic_id for a in activated_topics_in_sc]
            bank_counts = dict(
                MCQQuestion.objects.filter(topic_id__in=t_ids, is_active=True)
                .values('topic_id')
                .annotate(c=Count('question_id'))
                .values_list('topic_id', 'c')
            )
            for t in available_topics:
                t.bank_count = bank_counts.get(t.topic_id, 0)
            for a in activated_topics_in_sc:
                a.bank_count = bank_counts.get(a.topic_id, 0)

    return render(request, 'trainer/trainer-examination.html', {
        'trainer': trainer,
        'active_nav': 'examination',
        'exam_subnav': 'activate',
        'batches': batches,
        'selected_batch': selected_batch,
        'curriculum': curriculum,
        'selected_sc_item': selected_sc_item,
        'available_topics': available_topics,
        'activated_topics_in_sc': activated_topics_in_sc,
    })


@trainer_session_required
@require_POST
def trainer_activate_topics(request):
    """Activate one or multiple topics under a batch's allocated subcourse for Student Examinations."""
    trainer = request.trainer
    batch_id = (request.POST.get('batch_id') or '').strip()
    batch_subcourse_id = (request.POST.get('batch_subcourse_id') or '').strip()
    topic_ids = request.POST.getlist('topic_ids')

    batch = get_object_or_404(Batch, batch_id=batch_id, trainer=trainer)
    bs = get_object_or_404(
        BatchSubCourse.objects.select_related('subcourse'),
        batch_subcourse_id=batch_subcourse_id,
        batch=batch,
    )

    if not topic_ids:
        messages.warning(request, 'Please select at least one topic to activate.')
        return redirect(f"{request.META.get('HTTP_REFERER') or '/trainer/examination/'}")

    valid_topics = list(
        Topic.objects.filter(subcourse=bs.subcourse, topic_id__in=topic_ids).order_by('order', 'title')
    )
    already_activated_ids = set(
        ActivatedTopic.objects.filter(batch=batch, topic__in=valid_topics).values_list('topic_id', flat=True)
    )

    newly_activated = 0
    for topic in valid_topics:
        if topic.topic_id in already_activated_ids:
            continue
        ensure_topic_has_15_questions(topic)
        activation = ActivatedTopic.objects.create(
            batch=batch,
            batch_subcourse=bs,
            topic=topic,
            activated_by=trainer,
        )
        # Immediately generate & lock a random 15-MCQ set from the DB Question Bank for the whole batch
        get_or_generate_batch_topic_questions(activation, count=15)
        newly_activated += 1

    subcourse_completed = sync_batch_subcourse_completion(bs)

    if newly_activated > 0:
        msg = f'Activated {newly_activated} topic(s) under {bs.subcourse.name} for "{batch.batch_title}" (15 random MCQs drawn from the Question Bank and locked for the entire batch).'
        if subcourse_completed:
            msg += f' All topics in {bs.subcourse.name} are now activated — {bs.subcourse.name} has been automatically marked as Completed!'
        messages.success(request, msg)
    else:
        messages.info(request, 'Selected topic(s) were already activated for this batch.')

    return redirect(f'/trainer/examination/?batch_id={batch.batch_id}&subcourse_id={bs.subcourse.subcourse_id}')


@trainer_session_required
def trainer_exam_performance(request):
    """
    Trainer Examination Performance Dashboard:
    - Topic-Wise Performance
    - Subcourse-Wise Performance & Rankings (Best & Low Performers)
    - Batch-Wise Performance, Comparisons & Batch-Level Student Ranking
    """
    trainer = request.trainer
    batch_id = (request.GET.get('batch_id') or '').strip()
    subcourse_id = (request.GET.get('subcourse_id') or '').strip()
    topic_id = (request.GET.get('topic_id') or '').strip()
    active_tab = (request.GET.get('tab') or 'topic').strip()
    if active_tab not in ('topic', 'subcourse', 'batch'):
        active_tab = 'topic'

    analytics = compute_trainer_exam_analytics(
        trainer,
        batch_id=batch_id or None,
        subcourse_id=subcourse_id or None,
        topic_id=topic_id or None,
    )

    # Filter dropdown options scoped to trainer's batches
    sc_qs = BatchSubCourse.objects.filter(batch__trainer=trainer).select_related('subcourse')
    if batch_id:
        sc_qs = sc_qs.filter(batch_id=batch_id)
    seen_sc = {}
    for bs in sc_qs:
        seen_sc[bs.subcourse_id] = bs.subcourse
    filter_subcourses = sorted(seen_sc.values(), key=lambda s: s.name)

    act_qs = ActivatedTopic.objects.filter(batch__trainer=trainer).select_related('topic', 'topic__subcourse')
    if batch_id:
        act_qs = act_qs.filter(batch_id=batch_id)
    if subcourse_id:
        act_qs = act_qs.filter(batch_subcourse__subcourse_id=subcourse_id)
    seen_topics = {}
    for a in act_qs:
        seen_topics[a.topic_id] = a.topic
    filter_topics = sorted(seen_topics.values(), key=lambda t: (t.subcourse.name, t.order, t.title))

    return render(request, 'trainer/trainer-exam-performance.html', {
        'trainer': trainer,
        'active_nav': 'examination',
        'exam_subnav': 'performance',
        'active_tab': active_tab,
        'selected_batch_id': batch_id,
        'selected_subcourse_id': subcourse_id,
        'selected_topic_id': topic_id,
        'all_batches': analytics['all_batches'],
        'filter_subcourses': filter_subcourses,
        'filter_topics': filter_topics,
        'topic_dashboards': analytics['topic_dashboards'],
        'subcourse_dashboards': analytics['subcourse_dashboards'],
        'batch_dashboards': analytics['batch_dashboards'],
    })
