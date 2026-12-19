"""
Centralized Admin Panel Employee 360° Management views (employee_manage.html).
Strictly restricted to Institute Admin (@admin_session_required).
Aggregates all employee information across HR records and existing LMS modules
(Batches, LiveClasses, Assignments, Exams, Branch KPIs) using column-projected
.values(), .values_list(), and .only() queries with zero duplicate employee rows.
"""

from datetime import date as dt_date, datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from admin_meet.branch_admin_views import _sync_all_admin_trainers_to_employees
from admin_meet.models import (
    ActivatedTopic,
    Assignment,
    Attendance,
    Batch,
    BatchEnrollment,
    LiveClass,
    StudentTopicAttempt,
)
from admin_meet.session_auth import (
    admin_session_required,
    encrypt_admin_password,
    find_existing_email_owner,
    hash_password,
)
from branch.models import (
    Branch,
    Employee,
    EmployeePerformanceReview,
    EmployeeTask,
    EmployeeWorkHistory,
)
from branch.services import (
    build_dashboard_analytics,
    compute_trainer_free_slots,
    get_admin_branch_choices,
)
from trainer.models import TrainerProfile


def _parse_decimal(raw: str, default: Decimal = Decimal('0.00')) -> Decimal:
    try:
        val = Decimal((raw or '').strip() or '0')
        return max(Decimal('0.00'), val)
    except (InvalidOperation, ValueError):
        return default


def _parse_date(raw: str):
    txt = (raw or '').strip()
    if not txt:
        return None
    try:
        return dt_date.fromisoformat(txt)
    except ValueError:
        return None


def _parse_time(raw: str):
    txt = (raw or '').strip()
    if not txt:
        return None
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(txt, fmt).time()
        except ValueError:
            continue
    return None


def _build_employee_360_data(
    admin_prof,
    emp: Employee,
    batch_id: str = '',
    completed_batch_id: str = '',
) -> dict:
    """
    Collect all details for a single Employee across HR tables + LMS modules
    using column-projected .values() / .only() queries.
    For trainers on the Work History tab, activities are loaded only when an
    Allocated/Ongoing batch OR Completed batch filter is explicitly selected.
    """
    # 1. Tasks & Projects
    all_tasks = list(
        EmployeeTask.objects.filter(employee=emp, created_by_admin=admin_prof)
        .values(
            'task_id', 'title', 'description', 'category', 'priority',
            'status', 'progress_pct', 'due_date', 'created_at', 'updated_at',
        )
        .order_by('-created_at')
    )
    projects_list = [t for t in all_tasks if t['category'] == 'project']
    tasks_only = [t for t in all_tasks if t['category'] != 'project']
    task_stats = {
        'total': len(all_tasks),
        'projects': len(projects_list),
        'completed': sum(1 for t in all_tasks if t['status'] == 'completed'),
        'in_progress': sum(1 for t in all_tasks if t['status'] == 'in_progress'),
        'pending': sum(1 for t in all_tasks if t['status'] == 'pending'),
    }

    # 5. Performance reviews
    reviews = list(
        EmployeePerformanceReview.objects.filter(employee=emp, created_by_admin=admin_prof)
        .values(
            'review_id', 'review_period', 'rating',
            'strengths', 'areas_to_improve', 'remarks', 'reviewed_at', 'created_at',
        )
        .order_by('-reviewed_at', '-created_at')[:20]
    )
    rev_agg = EmployeePerformanceReview.objects.filter(employee=emp, created_by_admin=admin_prof).aggregate(
        avg_rating=Avg('rating'),
        total=Count('review_id'),
    )

    # 6. Work history entries
    work_history = list(
        EmployeeWorkHistory.objects.filter(employee=emp, created_by_admin=admin_prof)
        .values('history_id', 'event_type', 'title', 'details', 'effective_date', 'created_at')
        .order_by('-effective_date', '-created_at')[:40]
    )

    # 7. Cross-module LMS & Operations Data (Trainer / Branch Manager)
    trainer_module = None
    activity_feed = []
    history_feed = []
    history_filter_active = False
    valid_batch_id = ''
    valid_completed_batch_id = ''

    if emp.trainer_profile_id:
        tid = emp.trainer_profile_id
        tr_batches = list(
            Batch.objects.filter(created_by_admin=admin_prof, trainer_id=tid)
            .values(
                'batch_id', 'batch_title', 'batch_status', 'batch_timing',
                'total_strength', 'course__course_title', 'branch__branch_name', 'created_at',
            )
            .order_by('-created_at')
        )
        ongoing_batches_list = [b for b in tr_batches if b['batch_status'] in ('on_going', 'started_soon')]
        completed_batches_list = [b for b in tr_batches if b['batch_status'] == 'completed']

        ongoing_ids = {str(b['batch_id']) for b in ongoing_batches_list}
        completed_ids = {str(b['batch_id']) for b in completed_batches_list}

        # Determine active history scope:
        # Default = ALL ongoing/allocated batches for the trainer;
        # selecting a specific allocated batch or completed batch filters strictly to that selection.
        target_batch_ids = None
        if completed_batch_id == '__all_completed__':
            valid_completed_batch_id = '__all_completed__'
            target_batch_ids = list(completed_ids)
            history_filter_active = True
        elif completed_batch_id and completed_batch_id in completed_ids:
            valid_completed_batch_id = completed_batch_id
            target_batch_ids = [completed_batch_id]
            history_filter_active = True
        elif batch_id and batch_id in ongoing_ids:
            valid_batch_id = batch_id
            target_batch_ids = [batch_id]
            history_filter_active = True
        elif batch_id and batch_id in completed_ids:
            valid_completed_batch_id = batch_id
            target_batch_ids = [batch_id]
            history_filter_active = True
        else:
            target_batch_ids = list(ongoing_ids)
            history_filter_active = True

        # Recent overview feed (small widget on Overview tab)
        recent_sessions = list(
            LiveClass.objects.filter(created_by_admin=admin_prof, created_by_id=tid)
            .values('class_id', 'session_title', 'scheduled_date', 'status', 'batch__batch_title', 'batch__batch_id')
            .order_by('-scheduled_date', '-starting_time')[:8]
        )
        recent_assignments = list(
            Assignment.objects.filter(created_by_admin=admin_prof, created_by_id=tid)
            .values('assignment_id', 'assignment_title', 'total_marks', 'batch__batch_title', 'batch__batch_id', 'posted_at')
            .order_by('-posted_at')[:5]
        )
        recent_exams = list(
            ActivatedTopic.objects.filter(activated_by_id=tid, batch__created_by_admin=admin_prof)
            .values('activation_id', 'topic__title', 'batch__batch_title', 'batch__batch_id', 'activated_at')
            .order_by('-activated_at')[:5]
        )

        trained_students = (
            BatchEnrollment.objects.filter(batch__created_by_admin=admin_prof, batch__trainer_id=tid)
            .values('student_id')
            .distinct()
            .count()
        )
        student_att_avg = (
            Attendance.objects.filter(created_by_admin=admin_prof, live_class__batch__trainer_id=tid)
            .aggregate(avg=Avg('attendance_percentage'))['avg']
        )
        student_exam_avg = (
            StudentTopicAttempt.objects.filter(activated_topic__batch__trainer_id=tid)
            .aggregate(avg=Avg('percentage'))['avg']
        )
        slot_info = compute_trainer_free_slots(tid)

        trainer_module = {
            'batches': tr_batches,
            'ongoing_batches_list': ongoing_batches_list,
            'completed_batches_list': completed_batches_list,
            'ongoing_batches': len(ongoing_batches_list),
            'completed_batches': len(completed_batches_list),
            'trained_students': trained_students,
            'sessions_conducted': LiveClass.objects.filter(
                created_by_admin=admin_prof, created_by_id=tid, status__in=['completed', 'active']
            ).count(),
            'assignments_count': Assignment.objects.filter(created_by_admin=admin_prof, created_by_id=tid).count(),
            'exams_activated': ActivatedTopic.objects.filter(activated_by_id=tid, batch__created_by_admin=admin_prof).count(),
            'avg_student_attendance': round(float(student_att_avg), 1) if student_att_avg is not None else 0.0,
            'avg_student_exam_pct': round(float(student_exam_avg), 1) if student_exam_avg is not None else 0.0,
            'free_slots': slot_info['free_slots'],
        }

        for s in recent_sessions:
            activity_feed.append({
                'date': s['scheduled_date'],
                'badge': 'Live Class',
                'badge_cls': 'bg-primary',
                'batch_id': str(s['batch__batch_id']),
                'batch_name': s['batch__batch_title'],
                'title': s['session_title'],
                'detail': f"Status: {s['status'].title()}",
            })
        for a in recent_assignments:
            activity_feed.append({
                'date': a['posted_at'].date() if a['posted_at'] else timezone.localdate(),
                'badge': 'Assignment',
                'badge_cls': 'bg-info text-dark',
                'batch_id': str(a['batch__batch_id']),
                'batch_name': a['batch__batch_title'],
                'title': a['assignment_title'],
                'detail': f"{a['total_marks']} marks",
            })
        for ex in recent_exams:
            activity_feed.append({
                'date': ex['activated_at'].date() if ex['activated_at'] else timezone.localdate(),
                'badge': 'Exam Activated',
                'badge_cls': 'bg-warning text-dark',
                'batch_id': str(ex['batch__batch_id']),
                'batch_name': ex['batch__batch_title'],
                'title': ex['topic__title'],
                'detail': 'Topic examination activated',
            })

        # Load full filtered work history for the active batch scope (ongoing by default, or selected batch/completed)
        if history_filter_active and target_batch_ids:
            target_batch_set = set(target_batch_ids)
            for b in tr_batches:
                bid_str = str(b['batch_id'])
                if bid_str in target_batch_set:
                    status_label = b['batch_status'].replace('_', ' ').title()
                    course_lbl = b.get('course__course_title') or 'Course'
                    timing_lbl = b.get('batch_timing') or 'Schedule TBD'
                    history_feed.append({
                        'date': b['created_at'].date() if b.get('created_at') else timezone.localdate(),
                        'badge': 'Batch',
                        'badge_cls': 'bg-success' if b['batch_status'] == 'completed' else 'bg-secondary',
                        'batch_id': bid_str,
                        'batch_name': b['batch_title'],
                        'title': f"Batch Allocated: {b['batch_title']}",
                        'detail': f"{course_lbl} • {timing_lbl} • {b['total_strength']} students • {status_label}",
                    })

            f_sessions = list(
                LiveClass.objects.filter(created_by_admin=admin_prof, batch_id__in=target_batch_ids)
                .values(
                    'class_id', 'session_title', 'scheduled_date', 'starting_time', 'status',
                    'batch__batch_title', 'batch__batch_id', 'created_by_id', 'created_by__trainer_full_name',
                )
                .order_by('-scheduled_date', '-starting_time')
            )
            f_assignments = list(
                Assignment.objects.filter(created_by_admin=admin_prof, batch_id__in=target_batch_ids)
                .values(
                    'assignment_id', 'assignment_title', 'total_marks',
                    'batch__batch_title', 'batch__batch_id', 'posted_at',
                    'created_by_id', 'created_by__trainer_full_name',
                )
                .order_by('-posted_at')
            )
            f_exams = list(
                ActivatedTopic.objects.filter(batch__created_by_admin=admin_prof, batch_id__in=target_batch_ids)
                .values(
                    'activation_id', 'topic__title', 'batch__batch_title', 'batch__batch_id',
                    'activated_at', 'activated_by_id', 'activated_by__trainer_full_name',
                )
                .order_by('-activated_at')
            )
            for s in f_sessions:
                detail = f"Status: {s['status'].title()}"
                if s['created_by_id'] and s['created_by_id'] != tid and s.get('created_by__trainer_full_name'):
                    detail += f" • Conducted by {s['created_by__trainer_full_name']}"
                history_feed.append({
                    'date': s['scheduled_date'],
                    'badge': 'Live Class',
                    'badge_cls': 'bg-primary',
                    'batch_id': str(s['batch__batch_id']),
                    'batch_name': s['batch__batch_title'],
                    'title': s['session_title'],
                    'detail': detail,
                })
            for a in f_assignments:
                detail = f"{a['total_marks']} marks"
                if a['created_by_id'] and a['created_by_id'] != tid and a.get('created_by__trainer_full_name'):
                    detail += f" • Posted by {a['created_by__trainer_full_name']}"
                history_feed.append({
                    'date': a['posted_at'].date() if a['posted_at'] else timezone.localdate(),
                    'badge': 'Assignment',
                    'badge_cls': 'bg-info text-dark',
                    'batch_id': str(a['batch__batch_id']),
                    'batch_name': a['batch__batch_title'],
                    'title': a['assignment_title'],
                    'detail': detail,
                })
            for ex in f_exams:
                detail = 'Topic examination activated'
                if ex['activated_by_id'] and ex['activated_by_id'] != tid and ex.get('activated_by__trainer_full_name'):
                    detail += f" • By {ex['activated_by__trainer_full_name']}"
                history_feed.append({
                    'date': ex['activated_at'].date() if ex['activated_at'] else timezone.localdate(),
                    'badge': 'Exam Activated',
                    'badge_cls': 'bg-warning text-dark',
                    'batch_id': str(ex['batch__batch_id']),
                    'batch_name': ex['batch__batch_title'],
                    'title': ex['topic__title'],
                    'detail': detail,
                })
            history_feed.sort(key=lambda x: x['date'] or dt_date.min, reverse=True)

    branch_manager_module = None
    if emp.designation == 'branch_manager' and emp.branch_id:
        bm_analytics = build_dashboard_analytics(admin_prof, branch_id=emp.branch_id)
        managed_branches = list(
            Branch.objects.filter(created_by_admin=admin_prof, branch_manager=emp)
            .values('branch_id', 'branch_name', 'branch_code', 'city', 'is_active')
        )
        branch_manager_module = {
            'branch_name': emp.branch.branch_name if emp.branch else '',
            'kpis': bm_analytics['kpis'],
            'managed_branches': managed_branches,
        }

    # Merge HR milestones & recent tasks into general activity feed
    for h in work_history[:10]:
        activity_feed.append({
            'date': h['effective_date'],
            'badge': dict(EmployeeWorkHistory.EVENT_CHOICES).get(h['event_type'], 'History'),
            'badge_cls': 'bg-secondary',
            'batch_id': '',
            'batch_name': '',
            'title': h['title'],
            'detail': h['details'] or '',
        })
    for t in all_tasks[:6]:
        activity_feed.append({
            'date': t['created_at'].date() if t['created_at'] else timezone.localdate(),
            'badge': 'Project' if t['category'] == 'project' else 'Task',
            'badge_cls': 'bg-success' if t['status'] == 'completed' else 'bg-warning text-dark',
            'batch_id': '',
            'batch_name': '',
            'title': t['title'],
            'detail': f"Status: {t['status'].replace('_', ' ').title()} • Progress: {t['progress_pct']}%",
        })

    activity_feed.sort(key=lambda x: x['date'] or dt_date.min, reverse=True)

    # For non-trainer employees (no batches), history tab shows their unified activity feed
    if trainer_module is None:
        history_feed = activity_feed[:25]
        history_filter_active = True

    return {
        'all_tasks': all_tasks,
        'projects_list': projects_list,
        'tasks_only': tasks_only,
        'task_stats': task_stats,
        'reviews': reviews,
        'review_stats': {
            'avg_rating': round(float(rev_agg['avg_rating']), 1) if rev_agg['avg_rating'] is not None else 0.0,
            'total': rev_agg['total'] or 0,
        },
        'work_history': work_history,
        'trainer_module': trainer_module,
        'branch_manager_module': branch_manager_module,
        'activity_feed': activity_feed[:25],
        'history_feed': history_feed,
        'history_filter_active': history_filter_active,
        'selected_batch_id': valid_batch_id,
        'selected_completed_batch_id': valid_completed_batch_id,
    }


@admin_session_required
def admin_panel_employee_manage(request):
    """
    Centralized Employee 360° Management Console (employee_manage.html).
    Admin selects any employee from the dropdown (searchable when > 5 employees)
    and views/manages all details across Personal, Attendance, Salary, Performance,
    Tasks/Projects, Leave Records, Work History & Live LMS Activities.
    """
    admin_prof = request.admin_profile
    _sync_all_admin_trainers_to_employees(admin_prof)

    all_employees = list(
        Employee.objects.filter(created_by_admin=admin_prof)
        .values('employee_id', 'full_name', 'username', 'designation', 'branch__branch_name', 'is_active')
        .order_by('full_name')
    )

    emp_id_param = (request.POST.get('employee_id') or request.GET.get('employee_id') or '').strip()
    active_tab = (request.POST.get('active_tab') or request.GET.get('tab') or 'overview').strip()
    valid_tabs = {'overview', 'performance', 'tasks', 'history'}
    if active_tab not in valid_tabs:
        active_tab = 'overview'

    selected_emp = None
    if emp_id_param:
        selected_emp = (
            Employee.objects.select_related('branch', 'trainer_profile')
            .filter(employee_id=emp_id_param, created_by_admin=admin_prof)
            .first()
        )
    if selected_emp is None and all_employees:
        selected_emp = (
            Employee.objects.select_related('branch', 'trainer_profile')
            .filter(employee_id=all_employees[0]['employee_id'], created_by_admin=admin_prof)
            .first()
        )

    def _redir(tab_name: str = 'overview'):
        base_url = reverse('admin_panel_employee_manage')
        if selected_emp:
            return redirect(f'{base_url}?employee_id={selected_emp.employee_id}&tab={tab_name}')
        return redirect(base_url)

    # Handle all Admin CRUD mutations for the selected employee
    if request.method == 'POST' and selected_emp is not None:
        action = (request.POST.get('action') or '').strip()

        if action == 'update_profile':
            full_name = (request.POST.get('full_name') or '').strip()
            email = (request.POST.get('email') or '').strip()
            mobile = (request.POST.get('mobile') or '').strip()
            designation = (request.POST.get('designation') or selected_emp.designation).strip()
            department = (request.POST.get('department') or '').strip()
            branch_id = (request.POST.get('branch_id') or '').strip()
            qualification = (request.POST.get('qualification') or '').strip()
            skills_raw = (request.POST.get('skills') or '').strip()
            exp_raw = (request.POST.get('experience') or '0').strip()
            join_date_val = _parse_date(request.POST.get('join_date'))
            new_pw = request.POST.get('password') or ''

            if designation not in dict(Employee.DESIGNATION_CHOICES):
                designation = selected_emp.designation

            if not full_name or not email:
                messages.error(request, 'Full name and email are required.')
                return _redir('overview')

            owner = find_existing_email_owner(
                email,
                exclude_employee_id=selected_emp.employee_id,
                exclude_trainer_id=selected_emp.trainer_profile_id,
            )
            if owner is not None:
                messages.error(request, f'Email "{email}" is already registered as a {owner}.')
                return _redir('overview')

            skills_list = [s.strip() for s in skills_raw.split(',') if s.strip()]
            try:
                exp_yrs = max(0, int(exp_raw))
            except ValueError:
                exp_yrs = selected_emp.experience or 0

            new_branch = (
                Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first()
                if branch_id else None
            )

            with transaction.atomic():
                old_branch_name = selected_emp.branch.branch_name if selected_emp.branch_id else 'Unassigned'
                new_branch_name = new_branch.branch_name if new_branch else 'Unassigned'
                old_designation = selected_emp.get_designation_display()
                branch_changed = selected_emp.branch_id != (new_branch.branch_id if new_branch else None)
                role_changed = selected_emp.designation != designation

                selected_emp.full_name = full_name
                selected_emp.email = email
                selected_emp.mobile = mobile
                selected_emp.designation = designation
                selected_emp.department = department
                selected_emp.branch = new_branch
                selected_emp.qualification = qualification
                selected_emp.skills = skills_list
                selected_emp.experience = exp_yrs
                if join_date_val:
                    selected_emp.join_date = join_date_val
                if new_pw:
                    selected_emp.password = hash_password(new_pw)
                    selected_emp.encrypted_password = encrypt_admin_password(new_pw)
                selected_emp.save()

                if selected_emp.trainer_profile_id:
                    tr = selected_emp.trainer_profile
                    tr.trainer_full_name = full_name
                    tr.trainer_email = email
                    if mobile and not TrainerProfile.objects.filter(trainer_mobile__iexact=mobile).exclude(trainer_id=tr.trainer_id).exists():
                        tr.trainer_mobile = mobile
                    tr.trainer_skills = skills_list
                    tr.trainer_experience = exp_yrs
                    tr.trainer_qualification = qualification
                    tr.branch = new_branch
                    if new_pw:
                        tr.trainer_password = selected_emp.password
                    tr.save()

                if branch_changed:
                    EmployeeWorkHistory.objects.create(
                        employee=selected_emp,
                        created_by_admin=admin_prof,
                        event_type='branch_transfer',
                        title=f'Branch updated: {old_branch_name} → {new_branch_name}',
                        details='Updated via Centralized Employee Management.',
                        effective_date=timezone.localdate(),
                    )
                if role_changed:
                    EmployeeWorkHistory.objects.create(
                        employee=selected_emp,
                        created_by_admin=admin_prof,
                        event_type='role_change',
                        title=f'Role changed: {old_designation} → {selected_emp.get_designation_display()}',
                        details='Updated via Centralized Employee Management.',
                        effective_date=timezone.localdate(),
                    )

            messages.success(request, f'Profile updated for {selected_emp.full_name}.')
            return _redir('overview')

        if action == 'toggle_status':
            want_active = not selected_emp.is_active
            if want_active and (not admin_prof.is_active or admin_prof.is_subscription_expired):
                messages.error(request, 'Cannot activate employee while Admin subscription is deactivated.')
                return _redir('overview')
            with transaction.atomic():
                selected_emp.is_active = want_active
                selected_emp.save(update_fields=['is_active', 'updated_at'])
                if selected_emp.trainer_profile_id:
                    TrainerProfile.objects.filter(trainer_id=selected_emp.trainer_profile_id).update(
                        is_active=want_active,
                        trainer_status='active' if want_active else 'inactive',
                    )
            messages.success(request, f'{selected_emp.full_name} marked as {"Active" if want_active else "Inactive"}.')
            return _redir('overview')

        if action == 'save_task':
            title = (request.POST.get('title') or '').strip()
            desc = (request.POST.get('description') or '').strip()
            cat = (request.POST.get('category') or 'task').strip()
            prio = (request.POST.get('priority') or 'medium').strip()
            st = (request.POST.get('status') or 'pending').strip()
            due = _parse_date(request.POST.get('due_date'))
            try:
                pct = max(0, min(100, int(request.POST.get('progress_pct') or '0')))
            except ValueError:
                pct = 0
            if not title:
                messages.error(request, 'Task / Project title is required.')
                return _redir('tasks')
            if cat not in dict(EmployeeTask.CATEGORY_CHOICES):
                cat = 'task'
            if prio not in dict(EmployeeTask.PRIORITY_CHOICES):
                prio = 'medium'
            if st not in dict(EmployeeTask.STATUS_CHOICES):
                st = 'pending'
            if st == 'completed':
                pct = 100
            EmployeeTask.objects.create(
                employee=selected_emp,
                created_by_admin=admin_prof,
                title=title,
                description=desc,
                category=cat,
                priority=prio,
                status=st,
                progress_pct=pct,
                due_date=due,
            )
            messages.success(request, f'Assigned "{title}" to {selected_emp.full_name}.')
            return _redir('tasks')

        if action == 'update_task_status':
            tid = (request.POST.get('task_id') or '').strip()
            new_st = (request.POST.get('status') or '').strip()
            t_obj = EmployeeTask.objects.filter(task_id=tid, employee=selected_emp, created_by_admin=admin_prof).first()
            if t_obj and new_st in dict(EmployeeTask.STATUS_CHOICES):
                t_obj.status = new_st
                if new_st == 'completed':
                    t_obj.progress_pct = 100
                elif new_st == 'in_progress' and t_obj.progress_pct == 0:
                    t_obj.progress_pct = 50
                t_obj.save(update_fields=['status', 'progress_pct', 'updated_at'])
                messages.success(request, f'Updated "{t_obj.title}" to {t_obj.get_status_display()}.')
            return _redir('tasks')

        if action == 'delete_task':
            tid = (request.POST.get('task_id') or '').strip()
            EmployeeTask.objects.filter(task_id=tid, employee=selected_emp, created_by_admin=admin_prof).delete()
            messages.info(request, 'Task / Project deleted.')
            return _redir('tasks')

        if action == 'save_review':
            period = (request.POST.get('review_period') or '').strip()
            rating = min(Decimal('5.0'), max(Decimal('1.0'), _parse_decimal(request.POST.get('rating'), Decimal('4.0'))))
            strengths = (request.POST.get('strengths') or '').strip()
            areas = (request.POST.get('areas_to_improve') or '').strip()
            remarks = (request.POST.get('remarks') or '').strip()
            rev_date = _parse_date(request.POST.get('reviewed_at')) or timezone.localdate()
            if not period:
                messages.error(request, 'Review period (e.g., Dec 2026 / Q4 2026) is required.')
                return _redir('performance')
            EmployeePerformanceReview.objects.create(
                employee=selected_emp,
                created_by_admin=admin_prof,
                review_period=period,
                rating=rating,
                strengths=strengths,
                areas_to_improve=areas,
                remarks=remarks,
                reviewed_at=rev_date,
            )
            messages.success(request, f'Performance review ({period}) added for {selected_emp.full_name}.')
            return _redir('performance')

        if action == 'delete_review':
            rid = (request.POST.get('review_id') or '').strip()
            EmployeePerformanceReview.objects.filter(review_id=rid, employee=selected_emp, created_by_admin=admin_prof).delete()
            messages.info(request, 'Performance review removed.')
            return _redir('performance')

        if action == 'save_history':
            ev_type = (request.POST.get('event_type') or 'note').strip()
            if ev_type not in dict(EmployeeWorkHistory.EVENT_CHOICES):
                ev_type = 'note'
            title = (request.POST.get('title') or '').strip()
            details = (request.POST.get('details') or '').strip()
            eff_date = _parse_date(request.POST.get('effective_date')) or timezone.localdate()
            if not title:
                messages.error(request, 'Milestone / activity title is required.')
                return _redir('history')
            EmployeeWorkHistory.objects.create(
                employee=selected_emp,
                created_by_admin=admin_prof,
                event_type=ev_type,
                title=title,
                details=details,
                effective_date=eff_date,
            )
            messages.success(request, f'Work history entry "{title}" recorded.')
            return _redir('history')

        if action == 'delete_history':
            hid = (request.POST.get('history_id') or '').strip()
            EmployeeWorkHistory.objects.filter(history_id=hid, employee=selected_emp, created_by_admin=admin_prof).delete()
            messages.info(request, 'Work history entry removed.')
            return _redir('history')

    selected_batch_id = (request.GET.get('batch_id') or '').strip()
    selected_completed_batch_id = (request.GET.get('completed_batch_id') or '').strip()
    emp_data = (
        _build_employee_360_data(
            admin_prof,
            selected_emp,
            batch_id=selected_batch_id,
            completed_batch_id=selected_completed_batch_id,
        )
        if selected_emp else None
    )

    return render(request, 'admin_meet/employee_manage.html', {
        'admin_profile': admin_prof,
        'active_nav': 'employees',
        'all_employees': all_employees,
        'show_dropdown_search': len(all_employees) > 5,
        'selected_emp': selected_emp,
        'emp_data': emp_data,
        'selected_batch_id': emp_data['selected_batch_id'] if emp_data else '',
        'selected_completed_batch_id': emp_data['selected_completed_batch_id'] if emp_data else '',
        'active_tab': active_tab,
        'branches': get_admin_branch_choices(admin_prof),
        'designation_choices': Employee.DESIGNATION_CHOICES,
        'task_categories': EmployeeTask.CATEGORY_CHOICES,
        'task_priorities': EmployeeTask.PRIORITY_CHOICES,
        'task_statuses': EmployeeTask.STATUS_CHOICES,
        'history_events': EmployeeWorkHistory.EVENT_CHOICES,
        'today_iso': timezone.localdate().isoformat(),
    })
