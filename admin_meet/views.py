import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from admin_meet.models import (
    PAID_SUBSCRIPTION_PLAN_CODES,
    SUBSCRIPTION_PLAN_CATALOG,
    ActivatedTopic,
    AdminProfile,
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    CourseCurriculum,
    LiveClass,
    MCQQuestion,
    SubCourse,
    Subject,
    SubscriptionReactivationRequest,
    SubscriptionRequest,
    Topic,
    get_paid_subscription_plan_codes,
    get_paid_subscription_plans,
    get_subscription_plan_catalog_from_db,
    get_subscription_plan_info,
    get_subscription_plans_from_db,
)
from branch.auth import get_logged_in_branch_manager
from branch.models import Branch, StudentBatchTransferLog, StudentStatusLog
from branch.services import (
    build_dashboard_analytics,
    check_trainer_schedule_conflict,
    compute_student_subcourse_tracking,
    filter_eligible_students_for_subcourses,
    get_admin_branch_choices,
    get_admin_trainer_schedules_payload,
    sync_trainer_employee,
)
from admin_meet.exam_utils import (
    ensure_default_exam_catalog,
    ensure_topic_has_15_questions,
    get_available_subcourses_for_admin,
    get_batch_curriculum_progress,
)
from admin_meet.schedule_utils import (
    allowed_weekdays_for_batch,
    auto_complete_expired_sessions,
)
from admin_meet.subscription_utils import enforce_expired_subscriptions
from admin_meet.session_auth import (
    admin_session_required,
    encrypt_admin_password,
    find_existing_email_owner,
    get_logged_in_admin,
    get_logged_in_student,
    get_logged_in_superadmin,
    get_logged_in_trainer,
    hash_password,
    login_admin_session,
    logout_admin_session,
    verify_password,
)
from student.models import StudentProfile
from trainer.models import TrainerProfile


# ==========================================
#  BATCH ANALYTICS & DURATION HELPERS
# ==========================================

def compute_session_duration_minutes(lc: LiveClass) -> tuple[int, bool]:
    """Return (duration_in_minutes, is_actual) for a LiveClass."""
    if lc.actual_start_time and lc.actual_end_time:
        secs = (lc.actual_end_time - lc.actual_start_time).total_seconds()
        return max(1, int(round(secs / 60.0))), True

    if lc.starting_time and lc.ending_time:
        start_dt = datetime.combine(date.today(), lc.starting_time)
        end_dt = datetime.combine(date.today(), lc.ending_time)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        secs = (end_dt - start_dt).total_seconds()
        return max(1, int(round(secs / 60.0))), False

    return 0, False


def project_end_date(start_from: date, remaining_sessions: int, batch: Batch) -> tuple[date, str]:
    """Project an approximate end date given remaining sessions and batch cadence."""
    allowed_days, cadence_label = allowed_weekdays_for_batch(batch)
    cursor = start_from
    added = 0
    while added < remaining_sessions:
        cursor += timedelta(days=1)
        if cursor.weekday() in allowed_days:
            added += 1
    return cursor, cadence_label


def compute_batch_metrics(batch: Batch) -> dict:
    """Compute complete batch-wise operational metrics for the Admin Panel."""
    if batch.batch_status == 'completed':
        enrolled_count = BatchEnrollment.objects.filter(batch=batch, status__in=['active', 'completed']).count()
    else:
        enrolled_count = BatchEnrollment.objects.filter(batch=batch, status='active').count()
    live_classes = list(LiveClass.objects.filter(batch=batch).order_by('scheduled_date', 'starting_time'))

    completed_classes = [lc for lc in live_classes if lc.status == 'completed']
    active_classes = [lc for lc in live_classes if lc.status == 'active']
    scheduled_classes = [lc for lc in live_classes if lc.status == 'scheduled']
    has_started_session = any(
        (lc.status in ('active', 'completed')) or (lc.actual_start_time is not None)
        for lc in live_classes
    )

    completed_count = len(completed_classes)
    planned_sessions = batch.total_batch_duration_in_sessions or 0
    remaining_sessions = max(0, planned_sessions - completed_count) if planned_sessions > 0 else 0
    progress_pct = min(100, round((completed_count / planned_sessions) * 100)) if planned_sessions > 0 else 0

    completed_durations = [compute_session_duration_minutes(lc)[0] for lc in completed_classes]
    all_durations = [compute_session_duration_minutes(lc)[0] for lc in live_classes if compute_session_duration_minutes(lc)[0] > 0]

    total_minutes = sum(completed_durations)
    if completed_durations:
        avg_duration_min = round(total_minutes / len(completed_durations))
    elif all_durations:
        avg_duration_min = round(sum(all_durations) / len(all_durations))
    else:
        avg_duration_min = 0

    today = timezone.localdate()
    approx_end_date = None
    approx_end_note = ''

    if batch.batch_status == 'completed':
        if completed_classes:
            last_lc = completed_classes[-1]
            approx_end_date = last_lc.actual_end_time.date() if last_lc.actual_end_time else last_lc.scheduled_date
        approx_end_note = 'Completed'
    elif planned_sessions > 0:
        if remaining_sessions == 0:
            approx_end_date = completed_classes[-1].scheduled_date if completed_classes else today
            approx_end_note = 'All planned sessions completed'
        else:
            anchor = today
            if completed_classes and completed_classes[-1].scheduled_date > anchor:
                anchor = completed_classes[-1].scheduled_date
            projected, cadence_label = project_end_date(anchor, remaining_sessions, batch)
            if scheduled_classes and scheduled_classes[-1].scheduled_date > projected:
                projected = scheduled_classes[-1].scheduled_date
            approx_end_date = projected
            approx_end_note = f'{remaining_sessions} left ({cadence_label})'
    elif scheduled_classes:
        approx_end_date = scheduled_classes[-1].scheduled_date
        approx_end_note = 'Last scheduled class'
    else:
        approx_end_note = 'Set planned sessions'

    avg_att = Attendance.objects.filter(live_class__batch=batch).aggregate(avg_pct=Avg('attendance_percentage'))['avg_pct']
    avg_attendance_rate = round(float(avg_att), 1) if avg_att is not None else 0.0

    hours, mins = divmod(total_minutes, 60)
    total_duration_label = f'{hours}h {mins}m' if hours else f'{mins}m'

    return {
        'batch': batch,
        'enrolled_count': enrolled_count,
        'completed_count': completed_count,
        'active_count': len(active_classes),
        'scheduled_count': len(scheduled_classes),
        'total_sessions_count': len(live_classes),
        'has_started_session': has_started_session,
        'can_delete': not has_started_session,
        'planned_sessions': planned_sessions,
        'remaining_sessions': remaining_sessions,
        'progress_pct': progress_pct,
        'avg_duration_min': avg_duration_min,
        'total_minutes': total_minutes,
        'total_duration_label': total_duration_label,
        'approx_end_date': approx_end_date,
        'approx_end_note': approx_end_note,
        'avg_attendance_rate': avg_attendance_rate,
        'curriculum': get_batch_curriculum_progress(batch),
    }


# ==========================================
#  PORTAL HOME & PUBLIC SUBSCRIPTION FORM
# ==========================================

def portal_home(request):
    """Landing portal with dynamic DB Subscription Plans + Super Admin, Institute Admin, Branch Manager, Trainer, and Student logins."""
    db_plans = get_subscription_plans_from_db(paid_only=False, include_inactive=False)
    paid_plans = [p for p in db_plans if not p['is_free_trial']]
    context = {
        'superadmin': get_logged_in_superadmin(request),
        'admin_profile': get_logged_in_admin(request),
        'branch_manager': get_logged_in_branch_manager(request),
        'trainer': get_logged_in_trainer(request),
        'student': get_logged_in_student(request),
        'plans': db_plans,
        'paid_plans': paid_plans,
    }
    return render(request, 'admin_meet/portal.html', context)


@require_POST
def submit_subscription(request):
    """Save a public subscription request into the database for Super Admin review."""
    subscriber_name = (request.POST.get('subscriber_name') or '').strip()
    mobile = (request.POST.get('mobile') or '').strip()
    email = (request.POST.get('email') or '').strip()
    location = (request.POST.get('location') or '').strip()
    purpose = (request.POST.get('purpose') or '').strip()
    message_text = (request.POST.get('message') or '').strip()
    subscription_type = (request.POST.get('subscription_type') or 'monthly').strip()

    plan_catalog = get_subscription_plan_catalog_from_db(include_inactive=False)
    if subscription_type not in plan_catalog:
        subscription_type = 'monthly' if 'monthly' in plan_catalog else next(iter(plan_catalog.keys()))

    if not subscriber_name or not mobile or not email or not location or not purpose:
        messages.error(request, 'Please fill in all required fields (Name, Mobile, Email, Location, Purpose, and Subscription Type).')
        return redirect('portal_home')

    # Free Trial is strictly one-time only and only before any paid subscription
    if subscription_type == 'free_trial':
        existing_admin = AdminProfile.objects.filter(
            Q(admin_email__iexact=email) | (Q(admin_mobile=mobile) if mobile else Q(pk=None))
        ).first()
        if existing_admin is not None:
            if existing_admin.has_paid_subscription:
                messages.error(
                    request,
                    'Free Trial is only available before a paid subscription. Your institute already has a paid subscription account — please renew or upgrade using a paid plan.',
                )
            else:
                messages.error(
                    request,
                    'Free Trial is provided only one time per institute. Your account has already used its Free Trial — please choose a paid subscription plan (Monthly, 6-Month, or Yearly).',
                )
            return redirect('portal_home')

        prior_trial_req = SubscriptionRequest.objects.filter(
            subscription_type='free_trial',
            status__in=('pending', 'approved'),
        ).filter(
            Q(email__iexact=email) | (Q(mobile=mobile) if mobile else Q(pk=None))
        ).first()
        if prior_trial_req is not None:
            if prior_trial_req.status == 'pending':
                messages.info(
                    request,
                    f'A Free Trial request (Ticket #{prior_trial_req.ticket_number}) is already Pending Approval for this institute.',
                )
            else:
                messages.error(
                    request,
                    'Free Trial is provided only one time per institute and has already been availed for this email/mobile. Please select a paid subscription plan.',
                )
            return redirect('portal_home')

        prior_paid_req = SubscriptionRequest.objects.filter(
            subscription_type__in=get_paid_subscription_plan_codes(),
            status__in=('pending', 'approved'),
        ).filter(
            Q(email__iexact=email) | (Q(mobile__iexact=mobile) if mobile else Q(pk=None))
        ).exists()
        if prior_paid_req:
            messages.error(
                request,
                'Free Trial is only available before a paid subscription. This email or mobile number is already associated with a paid subscription — please choose a paid plan (Monthly, 6-Month, or Yearly).',
            )
            return redirect('portal_home')

    # Duplicate email and mobile numbers are NOT allowed for ANY subscription (Free Trial or Paid)
    email_owner = find_existing_email_owner(email)
    if email_owner is not None:
        messages.error(
            request,
            f'Email "{email}" is already registered as a {email_owner}. Duplicate emails are not allowed.',
        )
        return redirect('portal_home')

    existing_email_req = SubscriptionRequest.objects.filter(
        email__iexact=email,
        status__in=('pending', 'approved'),
    ).first()
    if existing_email_req is not None:
        messages.error(
            request,
            f'Email "{email}" is already used in subscription request #{existing_email_req.ticket_number}. Duplicate emails are not allowed.',
        )
        return redirect('portal_home')

    if AdminProfile.objects.filter(admin_mobile__iexact=mobile).exists():
        messages.error(
            request,
            f'Mobile number "{mobile}" is already registered with an existing Institute Admin account. Duplicate mobile numbers are not allowed. '
            f'If you already have an account, please log in or use "Activate Existing Subscription Plan".',
        )
        return redirect('portal_home')

    existing_mobile_req = SubscriptionRequest.objects.filter(
        mobile__iexact=mobile,
        status__in=('pending', 'approved'),
    ).first()
    if existing_mobile_req is not None:
        messages.error(
            request,
            f'Mobile number "{mobile}" is already used in subscription request #{existing_mobile_req.ticket_number}. Duplicate mobile numbers are not allowed.',
        )
        return redirect('portal_home')

    plan_info = plan_catalog[subscription_type]
    sub_req = SubscriptionRequest.objects.create(
        subscriber_name=subscriber_name,
        mobile=mobile,
        email=email,
        location=location,
        purpose=purpose,
        message=message_text,
        subscription_type=subscription_type,
        plan_price=plan_info['price'],
        status='pending',
    )
    if subscription_type == 'free_trial':
        messages.success(
            request,
            f'Support Ticket #{sub_req.ticket_number} generated! Thank you, {subscriber_name} — your {plan_info["duration_days"]}-Day {plan_info["name"]} request is now Pending Approval. '
            f'Once the Super Admin approves it, your {plan_info["duration_days"]}-day Free Trial will be activated with full access and login credentials.',
        )
    else:
        messages.success(
            request,
            f'Ticket #{sub_req.ticket_number} submitted! Thank you, {subscriber_name}! Your {plan_info["name"]} (₹{plan_info["price"]:,}) request is Pending Approval. '
            f'Our Super Admin will verify it and issue your Institute Admin credentials.',
        )
    return redirect('portal_home')


# ==========================================
#  ADMIN PANEL PURE SESSION AUTHENTICATION
# ==========================================

def admin_panel_login(request):
    enforce_expired_subscriptions()

    if get_logged_in_admin(request) is not None:
        return redirect('admin_panel_dashboard')

    error = request.session.pop('admin_kicked_notice', None)
    identifier = ''
    deactivated_admin = None
    existing_pending_reactivation = None

    if request.method == 'POST':
        identifier = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''

        admin_profile = AdminProfile.objects.filter(
            Q(admin_username__iexact=identifier) | Q(admin_email__iexact=identifier)
        ).first()

        password_ok = False
        if admin_profile is not None:
            password_ok = verify_password(password, admin_profile.admin_password) or (
                password != password.strip() and verify_password(password.strip(), admin_profile.admin_password)
            )

        if admin_profile is None or not password_ok:
            error = 'Invalid admin username/email or password.'
        elif admin_profile.is_subscription_expired:
            deactivated_admin = admin_profile
            existing_pending_reactivation = SubscriptionReactivationRequest.objects.filter(
                admin_profile=admin_profile,
                status='pending',
            ).first()
            error = (
                f'Your {admin_profile.get_subscription_plan_display()} subscription expired on '
                f'{admin_profile.subscription_end_date.strftime("%b %d, %Y")}. Your Institute Admin account '
                f'(along with all Trainers and Students under it) has been automatically deactivated. '
                f'Raise a reactivation request below to activate your existing subscription plan.'
            )
        elif not admin_profile.is_active:
            deactivated_admin = admin_profile
            existing_pending_reactivation = SubscriptionReactivationRequest.objects.filter(
                admin_profile=admin_profile,
                status='pending',
            ).first()
            error = (
                'Your Institute Admin account (and all Trainers & Students under it) is currently deactivated. '
                'Raise a reactivation request below so the Super Admin can activate your subscription plan.'
            )
        else:
            login_admin_session(request, admin_profile)
            messages.success(request, f'Welcome back, {admin_profile.admin_fullname}!')
            return redirect('admin_panel_dashboard')

    return render(request, 'admin_meet/admin-login.html', {
        'error': error,
        'username_value': identifier,
        'deactivated_admin': deactivated_admin,
        'existing_pending_reactivation': existing_pending_reactivation,
        'plans': get_paid_subscription_plans(),
    })


@require_POST
def admin_request_reactivation(request):
    """Allow a deactivated/expired Institute Admin to raise a request to activate their existing subscription plan."""
    enforce_expired_subscriptions()
    identifier = (request.POST.get('identifier') or '').strip()
    requested_plan = (request.POST.get('requested_plan') or '').strip()
    mobile = (request.POST.get('mobile') or '').strip()
    message_text = (request.POST.get('message') or '').strip()
    redirect_to = (request.POST.get('next') or 'admin_panel_login').strip()
    if redirect_to not in ('admin_panel_login', 'portal_home'):
        redirect_to = 'admin_panel_login'

    if not identifier:
        messages.error(request, 'Please enter your existing Admin username or email address.')
        return redirect(redirect_to)

    admin_profile = AdminProfile.objects.filter(
        Q(admin_username__iexact=identifier) | Q(admin_email__iexact=identifier)
    ).first()

    if admin_profile is None:
        messages.error(request, f'No Institute Admin account found for "{identifier}".')
        return redirect(redirect_to)

    if admin_profile.is_active and not admin_profile.is_subscription_expired:
        messages.info(request, f'Admin account "@{admin_profile.admin_username}" is already active. You can sign in directly.')
        return redirect('admin_panel_login')

    if requested_plan == 'free_trial' and not admin_profile.is_eligible_for_free_trial:
        messages.error(
            request,
            'Free Trial is only provided one time and only before a paid subscription. Please select a paid plan (Monthly, 6-Month, or Yearly) to reactivate your account.',
        )
        return redirect(redirect_to)

    paid_codes = get_paid_subscription_plan_codes()
    if requested_plan not in paid_codes:
        requested_plan = (
            admin_profile.subscription_plan
            if admin_profile.subscription_plan in paid_codes
            else ('monthly' if 'monthly' in paid_codes else paid_codes[0])
        )

    plan_info = get_subscription_plan_info(requested_plan)
    pending_req = SubscriptionReactivationRequest.objects.filter(
        admin_profile=admin_profile,
        status='pending',
    ).first()

    if pending_req:
        pending_req.requested_plan = requested_plan
        pending_req.plan_price = plan_info['price']
        if requested_plan == 'free_trial' and not pending_req.ticket_number.startswith('FT-'):
            pending_req.ticket_number = ''
        if mobile:
            pending_req.mobile = mobile
        if message_text:
            pending_req.message = message_text
        pending_req.save()
        price_label = 'FREE — 14 Days' if requested_plan == 'free_trial' else f'₹{plan_info["price"]:,}'
        messages.success(
            request,
            f'Support Ticket #{pending_req.ticket_number} updated for "{admin_profile.admin_fullname}" ({plan_info["name"]} — {price_label}). Status: Pending Approval by Super Admin.',
        )
    else:
        ticket = SubscriptionReactivationRequest.objects.create(
            admin_profile=admin_profile,
            requested_plan=requested_plan,
            plan_price=plan_info['price'],
            mobile=mobile or admin_profile.admin_mobile,
            message=message_text or (
                'Free Trial Subscription (14 Days) activation ticket.'
                if requested_plan == 'free_trial' else ''
            ),
            status='pending',
        )
        price_label = 'FREE — 14 Days' if requested_plan == 'free_trial' else f'₹{plan_info["price"]:,}'
        messages.success(
            request,
            f'Support Ticket #{ticket.ticket_number} created for "{admin_profile.admin_fullname}" (@{admin_profile.admin_username}) — {plan_info["name"]} ({price_label}). '
            f'Status: Pending Approval. Once the Super Admin approves and activates it, your Admin, Trainer, and Student credentials will automatically become active again.',
        )

    return redirect(redirect_to)


def admin_panel_logout(request):
    logout_admin_session(request)
    messages.info(request, 'Signed out from Institute Admin Panel.')
    return redirect('admin_panel_login')


# ==========================================
#  ADMIN DASHBOARD
# ==========================================

@admin_session_required
def admin_panel_dashboard(request):
    auto_complete_expired_sessions()
    admin_prof = request.admin_profile

    branches = get_admin_branch_choices(admin_prof)
    requested_branch = (request.GET.get('branch') or '').strip()
    selected_branch_id = None
    selected_branch_name = 'All Branches'
    if requested_branch:
        matched = next((b for b in branches if str(b['branch_id']) == requested_branch), None)
        if matched:
            selected_branch_id = matched['branch_id']
            selected_branch_name = matched['branch_name']

    analytics = build_dashboard_analytics(admin_prof, branch_id=selected_branch_id)
    kpis = analytics['kpis']

    batches_qs = (
        Batch.objects.filter(created_by_admin=admin_prof)
        .select_related('course', 'trainer', 'branch')
        .order_by('-created_at')
    )
    active_sessions_qs = (
        LiveClass.objects.filter(batch__created_by_admin=admin_prof, status='active')
        .select_related('batch', 'batch__trainer', 'batch__branch')
        .order_by('-actual_start_time')
    )
    trainers_qs = TrainerProfile.objects.filter(created_by_admin=admin_prof)
    courses_qs = CourseCurriculum.objects.filter(created_by_admin=admin_prof)

    if selected_branch_id:
        batches_qs = batches_qs.filter(branch_id=selected_branch_id)
        active_sessions_qs = active_sessions_qs.filter(batch__branch_id=selected_branch_id)
        trainers_qs = trainers_qs.filter(branch_id=selected_branch_id)
        courses_qs = courses_qs.filter(batches__branch_id=selected_branch_id).distinct()

    batch_records = [compute_batch_metrics(b) for b in batches_qs]

    context = {
        'admin_profile': admin_prof,
        'active_nav': 'dashboard',
        'branches': branches,
        'selected_branch_id': str(selected_branch_id) if selected_branch_id else '',
        'selected_branch_name': selected_branch_name,
        'kpis': kpis,
        'branch_breakdown': analytics['branch_breakdown'],
        'subcourse_breakdown': analytics['subcourse_breakdown'],
        'chart_payload': analytics['chart_payload'],
        'total_courses': kpis['total_courses'],
        'total_trainers': kpis['total_trainers'],
        'total_students': kpis['total_students'],
        'total_batches': kpis['total_batches'],
        'total_completed_sessions': kpis['sessions_conducted'],
        'overall_attendance_rate': kpis['avg_attendance'],
        'active_sessions': active_sessions_qs,
        'batch_records': batch_records,
        'trainers': list(trainers_qs.values('trainer_id', 'trainer_full_name').order_by('trainer_full_name')),
        'courses': list(courses_qs.values('course_id', 'course_title').order_by('course_title')),
    }
    return render(request, 'admin_meet/admin-dashboard.html', context)


# ==========================================
#  COURSES MANAGEMENT
# ==========================================

def _resequence_subcourse_topics(subcourse_id) -> int:
    """Re-number remaining topics in a subcourse sequentially (1, 2, 3, ...) using .only()."""
    remaining = list(
        Topic.objects.filter(subcourse_id=subcourse_id)
        .only('topic_id', 'order')
        .order_by('order', 'created_at', 'title')
    )
    to_update = []
    for idx, t in enumerate(remaining, start=1):
        if t.order != idx:
            t.order = idx
            to_update.append(t)
    if to_update:
        Topic.objects.bulk_update(to_update, ['order'])
    return len(remaining)


@admin_session_required
def admin_panel_courses(request):
    admin_prof = request.admin_profile
    ensure_default_exam_catalog()

    if request.method == 'POST':
        form_action = (request.POST.get('action') or 'create_course').strip()

        if form_action == 'edit_course':
            cid = (request.POST.get('course_id') or '').strip()
            course = get_object_or_404(CourseCurriculum, course_id=cid, created_by_admin=admin_prof)
            title = (request.POST.get('course_title') or '').strip()
            description = (request.POST.get('course_description') or '').strip()
            duration = (request.POST.get('course_duration') or '').strip()
            status = (request.POST.get('course_status') or course.course_status).strip()
            if not title:
                messages.error(request, 'Course title is required.')
            else:
                course.course_title = title
                course.course_description = description
                course.course_duration = duration
                if status in dict(CourseCurriculum.STATUS_CHOICES):
                    course.course_status = status
                course.save()
                messages.success(request, f'Course "{course.course_title}" updated.')
            return redirect('admin_panel_courses')

        if form_action == 'toggle_course':
            cid = (request.POST.get('course_id') or '').strip()
            course = get_object_or_404(CourseCurriculum, course_id=cid, created_by_admin=admin_prof)
            course.course_status = 'archived' if course.course_status == 'published' else 'published'
            course.save(update_fields=['course_status', 'updated_at'])
            label = 'activated (Published)' if course.course_status == 'published' else 'deactivated (Archived)'
            messages.success(request, f'Course "{course.course_title}" {label}.')
            return redirect('admin_panel_courses')

        if form_action == 'create_subcourse':
            sc_name = (request.POST.get('subcourse_name') or '').strip()
            sc_desc = (request.POST.get('subcourse_description') or '').strip()
            if not sc_name:
                messages.error(request, 'Subcourse name is required.')
            elif SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                name__iexact=sc_name,
            ).exists():
                messages.warning(request, f'Subcourse "{sc_name}" is already configured.')
            else:
                SubCourse.objects.create(
                    name=sc_name,
                    description=sc_desc,
                    course=None,
                    is_active=True,
                    created_by_admin=admin_prof,
                )
                messages.success(request, f'Subcourse "{sc_name}" added successfully. You can now add topics under it.')
            return redirect('admin_panel_courses')

        if form_action == 'edit_subcourse':
            sc_id = (request.POST.get('subcourse_id') or '').strip()
            sc = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id=sc_id,
            ).first()
            sc_name = (request.POST.get('subcourse_name') or '').strip()
            sc_desc = (request.POST.get('subcourse_description') or '').strip()
            if not sc or not sc_name:
                messages.error(request, 'Valid subcourse and name are required.')
            else:
                sc.name = sc_name
                sc.description = sc_desc
                sc.save(update_fields=['name', 'description'])
                messages.success(request, f'Subcourse "{sc.name}" updated.')
            return redirect('admin_panel_courses')

        if form_action == 'toggle_subcourse':
            sc_id = (request.POST.get('subcourse_id') or '').strip()
            sc = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id=sc_id,
            ).first()
            if sc:
                sc.is_active = not sc.is_active
                sc.save(update_fields=['is_active'])
                messages.success(request, f'Subcourse "{sc.name}" {"activated" if sc.is_active else "deactivated"}.')
            return redirect('admin_panel_courses')

        if form_action == 'delete_subcourse':
            sc_id = (request.POST.get('subcourse_id') or '').strip()
            sc = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id=sc_id,
            ).first()
            if not sc:
                messages.error(request, 'Subcourse not found.')
            elif BatchSubCourse.objects.filter(subcourse=sc).exists():
                messages.error(request, f'Cannot delete subcourse "{sc.name}" because it is linked to one or more batches.')
            else:
                sc_name = sc.name
                sc.delete()
                messages.info(request, f'Subcourse "{sc_name}" and its topics deleted.')
            return redirect('admin_panel_courses')

        if form_action == 'create_topic':
            sc_id = (request.POST.get('subcourse_id') or '').strip()
            t_title = (request.POST.get('topic_title') or '').strip()
            sc_obj = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id=sc_id,
            ).first() if sc_id else None
            if not sc_obj or not t_title:
                messages.error(request, 'Please select a subcourse and enter a topic title.')
            else:
                next_ord = Topic.objects.filter(subcourse=sc_obj).count() + 1
                t_obj = Topic.objects.create(subcourse=sc_obj, title=t_title, order=next_ord)
                ensure_topic_has_15_questions(t_obj)
                messages.success(request, f'Topic "{t_title}" added under {sc_obj.name} with 15 default MCQ questions.')
            return redirect('admin_panel_courses')

        if form_action == 'edit_topic':
            tid = (request.POST.get('topic_id') or '').strip()
            t_title = (request.POST.get('topic_title') or '').strip()
            order_raw = (request.POST.get('topic_order') or '').strip()
            t_obj = Topic.objects.select_related('subcourse').filter(
                Q(subcourse__created_by_admin__isnull=True) | Q(subcourse__created_by_admin=admin_prof),
                topic_id=tid,
            ).first()
            if not t_obj or not t_title:
                messages.error(request, 'Valid topic and title are required.')
            else:
                with transaction.atomic():
                    t_obj.title = t_title
                    if order_raw:
                        try:
                            new_pos = max(1, int(order_raw))
                            others = list(
                                Topic.objects.filter(subcourse_id=t_obj.subcourse_id)
                                .exclude(topic_id=t_obj.topic_id)
                                .only('topic_id', 'order')
                                .order_by('order', 'created_at', 'title')
                            )
                            insert_idx = min(new_pos - 1, len(others))
                            others.insert(insert_idx, t_obj)
                            for seq, item in enumerate(others, start=1):
                                item.order = seq
                            t_obj.save(update_fields=['title', 'order'])
                            Topic.objects.bulk_update(
                                [it for it in others if it.topic_id != t_obj.topic_id],
                                ['order'],
                            )
                        except ValueError:
                            t_obj.save(update_fields=['title'])
                    else:
                        t_obj.save(update_fields=['title'])
                messages.success(request, f'Topic "{t_obj.title}" updated (Position #{t_obj.order}).')
            return redirect('admin_panel_courses')

        if form_action == 'delete_topic':
            tid = (request.POST.get('topic_id') or '').strip()
            t_obj = Topic.objects.select_related('subcourse').filter(
                Q(subcourse__created_by_admin__isnull=True) | Q(subcourse__created_by_admin=admin_prof),
                topic_id=tid,
            ).first()
            if not t_obj:
                messages.error(request, 'Topic not found.')
            else:
                t_title = t_obj.title
                sc_id = t_obj.subcourse_id
                sc_name = t_obj.subcourse.name
                with transaction.atomic():
                    t_obj.delete()
                    rem_count = _resequence_subcourse_topics(sc_id)
                messages.success(
                    request,
                    f'Topic "{t_title}" deleted from {sc_name}. Remaining {rem_count} topic(s) re-sequenced in order (1..{rem_count}).'
                    if rem_count else f'Topic "{t_title}" deleted from {sc_name}.',
                )
            return redirect('admin_panel_courses')

        title = (request.POST.get('course_title') or '').strip()
        description = (request.POST.get('course_description') or '').strip()
        duration = (request.POST.get('course_duration') or '').strip()
        status = (request.POST.get('course_status') or 'published').strip()

        if not title:
            messages.error(request, 'Course title is required.')
        else:
            CourseCurriculum.objects.create(
                course_title=title,
                course_description=description,
                course_duration=duration,
                course_status=status if status in dict(CourseCurriculum.STATUS_CHOICES) else 'published',
                created_by_admin=admin_prof,
            )
            messages.success(request, f'Course "{title}" created.')
            return redirect('admin_panel_courses')

    courses = (
        CourseCurriculum.objects.filter(created_by_admin=admin_prof)
        .only('course_id', 'course_title', 'course_description', 'course_duration', 'course_status', 'created_at')
        .annotate(
            batch_count=Count('batches', distinct=True),
            subcourse_count=Count('subcourses', distinct=True),
        )
        .order_by('-created_at')
    )
    subcourses = get_available_subcourses_for_admin(admin_prof).prefetch_related('topics')

    return render(request, 'admin_meet/admin-courses.html', {
        'admin_profile': admin_prof,
        'active_nav': 'courses',
        'courses': courses,
        'subcourses': subcourses,
    })


@admin_session_required
@require_POST
def admin_panel_delete_course(request, course_id):
    course = get_object_or_404(CourseCurriculum, course_id=course_id, created_by_admin=request.admin_profile)
    if course.batches.exists():
        messages.error(request, f'Cannot delete "{course.course_title}" because batches are still linked to it.')
    else:
        title = course.course_title
        course.delete()
        messages.info(request, f'Course "{title}" deleted.')
    return redirect('admin_panel_courses')


# ==========================================
#  TRAINERS MANAGEMENT
# ==========================================

@admin_session_required
def admin_panel_trainers(request):
    admin_prof = request.admin_profile
    if request.method == 'POST':
        full_name = (request.POST.get('trainer_full_name') or '').strip()
        username = (request.POST.get('trainer_username') or '').strip()
        email = (request.POST.get('trainer_email') or '').strip()
        mobile = (request.POST.get('trainer_mobile') or '').strip()
        password = request.POST.get('trainer_password') or ''
        skills_raw = (request.POST.get('trainer_skills') or '').strip()
        qualification = (request.POST.get('trainer_qualification') or '').strip()
        experience_raw = request.POST.get('trainer_experience') or '0'
        branch_id = (request.POST.get('branch_id') or '').strip()

        skills = [s.strip() for s in skills_raw.split(',') if s.strip()]
        try:
            experience = max(0, int(experience_raw))
        except ValueError:
            experience = 0
        branch = Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first() if branch_id else None

        if not full_name or not username or not email or not mobile or not password:
            messages.error(request, 'Full name, username, email, mobile, and password are required.')
        elif TrainerProfile.objects.filter(trainer_username__iexact=username).exists():
            messages.error(request, f'Trainer username "{username}" already exists.')
        elif find_existing_email_owner(email) is not None:
            owner_role = find_existing_email_owner(email)
            messages.error(request, f'Email "{email}" is already registered as a {owner_role}. Please use a unique email address.')
        elif TrainerProfile.objects.filter(trainer_mobile__iexact=mobile).exists():
            messages.error(request, f'Trainer mobile "{mobile}" already exists.')
        else:
            tr = TrainerProfile.objects.create(
                trainer_full_name=full_name,
                trainer_username=username,
                trainer_email=email,
                trainer_mobile=mobile,
                trainer_password=hash_password(password),
                trainer_skills=skills,
                trainer_qualification=qualification,
                trainer_experience=experience,
                trainer_status='active',
                created_by_admin=admin_prof,
                branch=branch,
            )
            sync_trainer_employee(tr, admin_prof, raw_password=password)
            messages.success(request, f'Trainer "{full_name}" registered successfully.')
            return redirect('admin_panel_trainers')

    trainers = (
        TrainerProfile.objects.filter(created_by_admin=admin_prof)
        .select_related('branch')
        .annotate(batch_count=Count('assigned_batches', distinct=True))
        .order_by('-created_at')
    )

    return render(request, 'admin_meet/admin-trainers.html', {
        'admin_profile': admin_prof,
        'active_nav': 'trainers',
        'trainers': trainers,
        'branches': get_admin_branch_choices(admin_prof),
    })


@admin_session_required
@require_POST
def admin_panel_trainer_status(request, trainer_id):
    trainer = get_object_or_404(TrainerProfile, trainer_id=trainer_id, created_by_admin=request.admin_profile)
    new_status = (request.POST.get('trainer_status') or '').strip()
    if new_status in dict(TrainerProfile.TRAINER_STATUS):
        if new_status == 'active' and (not request.admin_profile.is_active or request.admin_profile.is_subscription_expired):
            messages.error(request, 'Cannot activate trainer while Institute Admin subscription is deactivated.')
            return redirect('admin_panel_trainers')
        trainer.trainer_status = new_status
        trainer.is_active = (new_status == 'active')
        trainer.save(update_fields=['trainer_status', 'is_active'])
        sync_trainer_employee(trainer, request.admin_profile)
        messages.success(request, f'Status for {trainer.trainer_full_name} updated to {trainer.get_trainer_status_display()}.')
    return redirect('admin_panel_trainers')


@admin_session_required
@require_POST
def admin_panel_student_status(request, student_id):
    student = get_object_or_404(StudentProfile, student_id=student_id, created_by_admin=request.admin_profile)
    target_state = (request.POST.get('is_active') or '').strip().lower()
    want_active = target_state in ('1', 'true', 'active', 'on')
    next_view = (request.POST.get('next') or 'list').strip()
    if want_active and (not request.admin_profile.is_active or request.admin_profile.is_subscription_expired):
        messages.error(request, 'Cannot activate student while Institute Admin subscription is deactivated.')
        return redirect('admin_panel_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('admin_panel_students')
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
                acted_by_name=request.admin_profile.admin_fullname or request.admin_profile.admin_username,
                acted_by_role='Institute Admin',
                created_by_admin=request.admin_profile,
                branch=student.branch,
            )
    if student.is_active:
        messages.success(request, f'Student "{student.student_fullname}" activated and moved back to Active Students.')
    else:
        messages.success(request, f'Student "{student.student_fullname}" deactivated and moved to the Deactivated Students list.')
    if next_view == 'detail':
        return redirect('admin_panel_student_detail', student_id=student.student_id)
    return redirect('admin_panel_students')


# ==========================================
#  STUDENTS MANAGEMENT
# ==========================================

@admin_session_required
def admin_panel_students(request):
    admin_prof = request.admin_profile
    if request.method == 'POST':
        fullname = (request.POST.get('student_fullname') or '').strip()
        username = (request.POST.get('student_username') or '').strip()
        email = (request.POST.get('student_email') or '').strip()
        password = request.POST.get('student_password') or ''
        reference = (request.POST.get('reference') or '').strip()
        batch_id = (request.POST.get('batch_id') or '').strip()
        branch_id = (request.POST.get('branch_id') or '').strip()
        enrolled_sc_ids = request.POST.getlist('enrolled_subcourse_ids')

        branch = Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first() if branch_id else None

        if not fullname or not username or not email or not password:
            messages.error(request, 'Full name, username, email, and password are required.')
        else:
            email_owner = find_existing_email_owner(email)
            existing_student, lookup_err = StudentProfile.find_existing_profile(username=username, email=email)
            if email_owner is not None and email_owner != 'Student':
                messages.error(request, f'Email "{email}" is already registered as a {email_owner}. Please use a unique email address.')
            elif lookup_err:
                messages.error(request, lookup_err)
            elif existing_student is not None and existing_student.created_by_admin_id not in (None, admin_prof.admin_id):
                messages.error(request, f'A student profile with username "{username}" or email "{email}" already exists under another institute.')
            else:
                reused_existing = False
                if existing_student is not None:
                    student = existing_student
                    reused_existing = True
                    update_fields = []
                    if student.created_by_admin_id is None:
                        student.created_by_admin = admin_prof
                        update_fields.append('created_by_admin')
                    if student.branch_id is None and branch is not None:
                        student.branch = branch
                        update_fields.append('branch')
                    if update_fields:
                        student.save(update_fields=update_fields)
                else:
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
                    batch = Batch.objects.filter(batch_id=batch_id, created_by_admin=admin_prof).first()
                    if batch:
                        if student.branch_id is None and batch.branch_id is not None:
                            student.branch_id = batch.branch_id
                            student.save(update_fields=['branch'])
                        BatchEnrollment.objects.get_or_create(
                            batch=batch, student=student, defaults={'status': 'active'}
                        )
                        batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
                        batch.save(update_fields=['total_strength'])
                if reused_existing:
                    messages.info(
                        request,
                        f'Student profile "{student.student_fullname}" (@{student.student_username}) already exists — reused existing profile without creating a duplicate.',
                    )
                else:
                    messages.success(request, f'Student "{fullname}" registered successfully.')
                return redirect('admin_panel_students')

    branch_filter = (request.GET.get('branch') or '').strip()
    students_qs = (
        StudentProfile.objects.filter(created_by_admin=admin_prof)
        .select_related('branch')
        .only(
            'student_id', 'student_fullname', 'student_username', 'student_email',
            'encrypted_password', 'reference', 'is_active', 'created_at',
            'branch__branch_id', 'branch__branch_name',
        )
        .prefetch_related('batchenrollment_set__batch__course')
        .order_by('-created_at')
    )
    if branch_filter == 'unassigned':
        students_qs = students_qs.filter(branch__isnull=True)
    elif branch_filter:
        students_qs = students_qs.filter(branch_id=branch_filter)

    batches = list(
        Batch.objects.filter(created_by_admin=admin_prof)
        .values('batch_id', 'batch_title', 'trainer__trainer_full_name', 'branch__branch_name')
        .order_by('batch_title')
    )

    students_list = list(students_qs)
    sc_tracking = compute_student_subcourse_tracking([st.student_id for st in students_list])

    student_items = []
    active_student_items = []
    deactivated_student_items = []
    for st in students_list:
        active_enrs = [e for e in st.batchenrollment_set.all() if e.status == 'active']
        tr = sc_tracking.get(st.student_id, {})
        entry = {
            'student': st,
            'enrollments': active_enrs,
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

    return render(request, 'admin_meet/admin-students.html', {
        'admin_profile': admin_prof,
        'active_nav': 'students',
        'student_items': student_items,
        'active_student_items': active_student_items,
        'deactivated_student_items': deactivated_student_items,
        'batches': batches,
        'branches': get_admin_branch_choices(admin_prof),
        'available_subcourses': get_available_subcourses_for_admin(admin_prof),
        'branch_filter': branch_filter,
    })


# ==========================================
#  BATCHES MANAGEMENT & ALLOCATION
# ==========================================

@admin_session_required
def admin_panel_batches(request):
    auto_complete_expired_sessions()
    admin_prof = request.admin_profile
    if request.method == 'POST':
        batch_title = (request.POST.get('batch_title') or '').strip()
        course_id = (request.POST.get('course_id') or '').strip()
        new_course_title = (request.POST.get('new_course_title') or '').strip()
        trainer_id = (request.POST.get('trainer_id') or '').strip()
        start_time_str = (request.POST.get('start_time') or '').strip()
        end_time_str = (request.POST.get('end_time') or '').strip()
        batch_days = (request.POST.get('batch_days') or 'daily').strip()
        batch_descriptions = (request.POST.get('batch_descriptions') or '').strip()
        planned_str = request.POST.get('total_batch_duration_in_sessions') or '0'
        batch_status = (request.POST.get('batch_status') or 'started_soon').strip()
        branch_id = (request.POST.get('branch_id') or '').strip()

        trainer = TrainerProfile.objects.filter(trainer_id=trainer_id, created_by_admin=admin_prof).first() if trainer_id else None
        if branch_id == '__unassigned__':
            branch = None
        elif branch_id:
            branch = Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first()
        else:
            branch = trainer.branch if trainer else None
        if not batch_title or trainer is None:
            messages.error(request, 'Batch title and assigned trainer are required.')
            return redirect('admin_panel_batches')

        if not start_time_str or not end_time_str:
            messages.error(request, 'Batch start time and end time are required.')
            return redirect('admin_panel_batches')

        try:
            parsed_start = datetime.strptime(start_time_str, '%H:%M').time()
            parsed_end = datetime.strptime(end_time_str, '%H:%M').time()
        except ValueError:
            messages.error(request, 'Invalid start time or end time format.')
            return redirect('admin_panel_batches')

        if parsed_end <= parsed_start:
            messages.error(request, 'Batch end time must be later than start time.')
            return redirect('admin_panel_batches')

        if batch_days not in dict(Batch.DAYS_CHOICES):
            batch_days = 'daily'

        if batch_status != 'completed':
            conflict = check_trainer_schedule_conflict(
                trainer.trainer_id, parsed_start, parsed_end, batch_days
            )
            if conflict is not None:
                messages.error(
                    request,
                    f'Schedule conflict! {trainer.trainer_full_name} already has "{conflict["batch_title"]}" ({conflict["batch_timing"]}). Please pick a non-overlapping timing or another trainer.',
                )
                return redirect('admin_panel_batches')

        course = CourseCurriculum.objects.filter(course_id=course_id, created_by_admin=admin_prof).first() if course_id else None
        if course is None:
            course_name = new_course_title or batch_title
            course, _ = CourseCurriculum.objects.get_or_create(
                course_title=course_name,
                created_by_admin=admin_prof,
                defaults={'course_description': batch_descriptions, 'course_status': 'published'},
            )

        try:
            planned_sessions = max(0, int(planned_str))
        except ValueError:
            planned_sessions = 0

        batch = Batch.objects.create(
            course=course,
            trainer=trainer,
            batch_title=batch_title,
            batch_descriptions=batch_descriptions,
            start_time=parsed_start,
            end_time=parsed_end,
            batch_days=batch_days,
            total_batch_duration_in_sessions=planned_sessions,
            room_name=f'room-{uuid.uuid4().hex[:8]}',
            batch_status=batch_status if batch_status in dict(Batch.STATUS_CHOICES) else 'started_soon',
            created_by_admin=admin_prof,
            branch=branch,
        )

        # Map selected Subcourses to this batch
        selected_sc_ids = request.POST.getlist('subcourse_ids')
        mapped_count = 0
        if selected_sc_ids:
            valid_scs = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id__in=selected_sc_ids,
            )
            for sc in valid_scs:
                BatchSubCourse.objects.get_or_create(batch=batch, subcourse=sc)
                mapped_count += 1

        sc_note = f' with {mapped_count} subcourse(s) mapped' if mapped_count else ''
        messages.success(request, f'Batch "{batch.batch_title}" created{sc_note} and assigned to {trainer.trainer_full_name}.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    branch_filter = (request.GET.get('branch') or '').strip()
    batches_qs = (
        Batch.objects.filter(created_by_admin=admin_prof)
        .select_related('course', 'trainer', 'branch')
        .order_by('start_time', '-created_at')
    )
    if branch_filter == 'unassigned':
        batches_qs = batches_qs.filter(branch__isnull=True)
    elif branch_filter:
        batches_qs = batches_qs.filter(branch_id=branch_filter)

    batch_records = [compute_batch_metrics(b) for b in batches_qs]
    active_or_deactivated_records = [r for r in batch_records if r['batch'].batch_status != 'completed']
    completed_batch_records = [r for r in batch_records if r['batch'].batch_status == 'completed']
    courses = list(CourseCurriculum.objects.filter(created_by_admin=admin_prof).values('course_id', 'course_title').order_by('course_title'))
    trainers = list(
        TrainerProfile.objects.filter(created_by_admin=admin_prof, trainer_status='active')
        .values('trainer_id', 'trainer_full_name', 'trainer_username', 'branch__branch_name')
        .order_by('trainer_full_name')
    )
    available_subcourses = get_available_subcourses_for_admin(admin_prof)

    return render(request, 'admin_meet/admin-batches.html', {
        'admin_profile': admin_prof,
        'active_nav': 'batches',
        'batch_records': batch_records,
        'active_or_deactivated_records': active_or_deactivated_records,
        'completed_batch_records': completed_batch_records,
        'courses': courses,
        'trainers': trainers,
        'trainer_schedules': get_admin_trainer_schedules_payload(admin_prof),
        'available_subcourses': available_subcourses,
        'branches': get_admin_branch_choices(admin_prof),
        'branch_filter': branch_filter,
    })


@admin_session_required
def admin_panel_batch_detail(request, batch_id):
    auto_complete_expired_sessions()
    admin_prof = request.admin_profile
    batch = get_object_or_404(
        Batch.objects.select_related('course', 'trainer', 'branch'),
        batch_id=batch_id,
        created_by_admin=admin_prof,
    )
    metrics = compute_batch_metrics(batch)

    enrollments = list(
        BatchEnrollment.objects.filter(batch=batch)
        .select_related('student')
        .order_by('status', 'student__student_fullname')
    )
    active_enrolled_ids = [e.student.student_id for e in enrollments if e.status == 'active']
    raw_available_students = list(
        StudentProfile.objects.filter(created_by_admin=admin_prof, is_active=True)
        .exclude(student_id__in=active_enrolled_ids)
        .values(
            'student_id', 'student_fullname', 'student_username',
            'student_email', 'branch__branch_name',
        )
        .order_by('student_fullname')
    )

    live_classes = LiveClass.objects.filter(batch=batch).order_by('-scheduled_date', '-starting_time', '-created_at')
    session_rows = []
    for lc in live_classes:
        dur_min, is_actual = compute_session_duration_minutes(lc)
        att_qs = Attendance.objects.filter(live_class=lc)
        present_cnt = att_qs.filter(attendance_status__in=['present', 'late', 'partial']).count()
        absent_cnt = att_qs.filter(attendance_status='absent').count()
        session_rows.append({
            'live_class': lc,
            'duration_min': dur_min,
            'is_actual': is_actual,
            'present_count': present_cnt,
            'absent_count': absent_cnt,
        })

    # Per-student attendance summary inside this batch
    student_attendance_summary = []
    completed_or_active_count = LiveClass.objects.filter(
        batch=batch, status__in=['completed', 'active']
    ).count()
    allowed_att_statuses = ('active', 'completed') if batch.batch_status == 'completed' else ('active',)
    for enr in enrollments:
        if enr.status not in allowed_att_statuses:
            continue
        st_atts = Attendance.objects.filter(live_class__batch=batch, student=enr.student)
        attended = st_atts.filter(attendance_status__in=['present', 'late', 'partial']).count()
        total_mins = st_atts.aggregate(m=Sum('total_attended_minutes'))['m'] or 0
        avg_pct = st_atts.aggregate(p=Avg('attendance_percentage'))['p']
        student_attendance_summary.append({
            'student': enr.student,
            'attended': attended,
            'total_classes': completed_or_active_count,
            'total_minutes': total_mins,
            'avg_pct': round(float(avg_pct), 1) if avg_pct is not None else 0.0,
        })

    courses = CourseCurriculum.objects.filter(created_by_admin=admin_prof).only('course_id', 'course_title').order_by('course_title')
    trainers = (
        TrainerProfile.objects.filter(created_by_admin=admin_prof, trainer_status='active')
        .select_related('branch')
        .only('trainer_id', 'trainer_full_name', 'trainer_username', 'branch__branch_id', 'branch__branch_name')
        .order_by('trainer_full_name')
    )
    available_subcourses = get_available_subcourses_for_admin(admin_prof)
    curriculum_progress = metrics['curriculum']
    batch_subcourses = [
        {'subcourse_id': item['subcourse'].subcourse_id, 'name': item['subcourse'].name}
        for item in curriculum_progress['subcourse_items']
    ]
    selected_subcourse_ids = {sc['subcourse_id'] for sc in batch_subcourses}
    available_students, excluded_students_count = filter_eligible_students_for_subcourses(
        raw_available_students, batch_subcourses
    )

    if batch.batch_status == 'completed':
        active_enrollments = [e for e in enrollments if e.status in ('active', 'completed')]
        dropped_enrollments = []
    else:
        active_enrollments = [e for e in enrollments if e.status == 'active']
        dropped_enrollments = [e for e in enrollments if e.status == 'dropped']

    move_target_batches = list(
        Batch.objects.filter(
            created_by_admin=admin_prof,
            is_active=True,
        )
        .exclude(batch_id=batch.batch_id)
        .exclude(batch_status='completed')
        .values('batch_id', 'batch_title', 'batch_timing', 'branch__branch_name', 'trainer__trainer_full_name')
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

    return render(request, 'admin_meet/admin-batch-detail.html', {
        'admin_profile': admin_prof,
        'active_nav': 'batches',
        'batch': batch,
        'metrics': metrics,
        'curriculum': curriculum_progress,
        'available_subcourses': available_subcourses,
        'selected_subcourse_ids': selected_subcourse_ids,
        'batch_subcourses_count': len(batch_subcourses),
        'excluded_students_count': excluded_students_count,
        'enrollments': enrollments,
        'active_enrollments': active_enrollments,
        'dropped_enrollments': dropped_enrollments,
        'move_target_batches': move_target_batches,
        'batch_transfer_logs': batch_transfer_logs,
        'student_status_logs': student_status_logs,
        'available_students': available_students,
        'session_rows': session_rows,
        'student_attendance_summary': student_attendance_summary,
        'courses': courses,
        'trainers': trainers,
        'branches': get_admin_branch_choices(admin_prof),
        'trainer_schedules': get_admin_trainer_schedules_payload(admin_prof, exclude_batch_id=batch.batch_id),
    })


@admin_session_required
@require_POST
def admin_panel_edit_batch(request, batch_id):
    admin_prof = request.admin_profile
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — it cannot be edited.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
    batch_title = (request.POST.get('batch_title') or '').strip()
    course_id = (request.POST.get('course_id') or '').strip()
    trainer_id = (request.POST.get('trainer_id') or '').strip()
    start_time_str = (request.POST.get('start_time') or '').strip()
    end_time_str = (request.POST.get('end_time') or '').strip()
    batch_days = (request.POST.get('batch_days') or batch.batch_days).strip()
    batch_descriptions = (request.POST.get('batch_descriptions') or '').strip()
    planned_str = request.POST.get('total_batch_duration_in_sessions') or ''
    batch_status = (request.POST.get('batch_status') or batch.batch_status).strip()

    new_start = batch.start_time
    new_end = batch.end_time
    if start_time_str and end_time_str:
        try:
            parsed_start = datetime.strptime(start_time_str, '%H:%M').time()
            parsed_end = datetime.strptime(end_time_str, '%H:%M').time()
        except ValueError:
            messages.error(request, 'Invalid start or end time format.')
            return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
        if parsed_end <= parsed_start:
            messages.error(request, 'Batch end time must be later than start time.')
            return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
        new_start = parsed_start
        new_end = parsed_end

    new_days = batch_days if batch_days in dict(Batch.DAYS_CHOICES) else batch.batch_days
    new_trainer = batch.trainer
    if trainer_id:
        candidate = TrainerProfile.objects.filter(trainer_id=trainer_id, created_by_admin=admin_prof).first()
        if candidate:
            new_trainer = candidate

    new_status = batch_status if batch_status in dict(Batch.STATUS_CHOICES) else batch.batch_status
    if new_status != 'completed' and new_trainer and new_start and new_end:
        conflict = check_trainer_schedule_conflict(
            new_trainer.trainer_id,
            new_start,
            new_end,
            new_days,
            exclude_batch_id=batch.batch_id,
        )
        if conflict is not None:
            messages.error(
                request,
                f'Schedule conflict! {new_trainer.trainer_full_name} already has "{conflict["batch_title"]}" ({conflict["batch_timing"]}). Choose another timing or trainer.',
            )
            return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    batch.start_time = new_start
    batch.end_time = new_end
    batch.batch_days = new_days
    if batch_title:
        batch.batch_title = batch_title
    if course_id:
        course = CourseCurriculum.objects.filter(course_id=course_id, created_by_admin=admin_prof).first()
        if course:
            batch.course = course
    batch.trainer = new_trainer
    batch.batch_descriptions = batch_descriptions
    if planned_str != '':
        try:
            batch.total_batch_duration_in_sessions = max(0, int(planned_str))
        except ValueError:
            pass
    batch.batch_status = new_status
    if 'branch_id' in request.POST:
        b_id = (request.POST.get('branch_id') or '').strip()
        if b_id == '__unassigned__' or b_id == '':
            batch.branch = None
        else:
            batch.branch = Branch.objects.filter(branch_id=b_id, created_by_admin=admin_prof).first()
    batch.save()
    if batch.batch_status == 'completed':
        BatchEnrollment.objects.filter(batch=batch, status='active').update(status='completed')

    # Sync mapped subcourses if form submitted subcourses_present flag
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
    return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)


@admin_session_required
@require_POST
def admin_panel_batch_toggle_active(request, batch_id):
    """Deactivate (with required reason) or reactivate a batch from the Admin Panel."""
    admin_prof = request.admin_profile
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only.')
        return redirect('admin_panel_batches')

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
                return redirect('admin_panel_batches')
        batch.is_active = True
        batch.deactivation_reason = ''
        batch.deactivated_at = None
        batch.save(update_fields=['is_active', 'deactivation_reason', 'deactivated_at'])
        messages.success(request, f'Batch "{batch.batch_title}" has been reactivated.')
        return redirect('admin_panel_batches')

    reason = (request.POST.get('deactivation_reason') or '').strip()
    if not reason:
        messages.error(request, 'Please provide a reason before deactivating a batch.')
        return redirect('admin_panel_batches')

    batch.is_active = False
    batch.deactivation_reason = reason
    batch.deactivated_at = timezone.now()
    batch.save(update_fields=['is_active', 'deactivation_reason', 'deactivated_at'])
    messages.warning(request, f'Batch "{batch.batch_title}" deactivated. Reason: {reason}')
    return redirect('admin_panel_batches')


@admin_session_required
@require_POST
def admin_panel_batch_close(request, batch_id):
    """Close / mark a batch as Completed so it moves to the Completed Batches table."""
    admin_prof = request.admin_profile
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof)

    with transaction.atomic():
        batch.batch_status = 'completed'
        batch.is_active = True
        batch.deactivation_reason = ''
        batch.deactivated_at = None
        batch.save(update_fields=['batch_status', 'is_active', 'deactivation_reason', 'deactivated_at'])
        BatchEnrollment.objects.filter(batch=batch, status='active').update(status='completed')
    messages.success(request, f'Batch "{batch.batch_title}" closed and moved to the Completed Batches table.')
    return redirect('admin_panel_batches')


@admin_session_required
@require_POST
def admin_panel_delete_batch(request, batch_id):
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=request.admin_profile)
    title = batch.batch_title
    batch.delete()
    messages.info(request, f'Batch "{title}" deleted.')
    return redirect('admin_panel_batches')


@admin_session_required
@require_POST
def admin_panel_allocate_students(request, batch_id):
    """Allocate one or multiple students to a batch."""
    admin_prof = request.admin_profile
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — students cannot be added.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
    student_ids = request.POST.getlist('student_ids')
    if not student_ids:
        single_id = request.POST.get('student_id')
        if single_id:
            student_ids = [single_id]

    if not student_ids:
        messages.error(request, 'Please select at least one student to allocate.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    cand_dicts = list(
        StudentProfile.objects.filter(
            student_id__in=student_ids,
            created_by_admin=admin_prof,
            is_active=True,
        ).values('student_id', 'student_fullname')
    )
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
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    added_count = 0
    for st in eligible_dicts:
        BatchEnrollment.objects.update_or_create(
            batch=batch,
            student_id=st['student_id'],
            defaults={'status': 'active'},
        )
        added_count += 1

    batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
    batch.save(update_fields=['total_strength'])
    skip_note = f' ({skipped_count} ineligible student(s) skipped).' if skipped_count else ''
    messages.success(request, f'Allocated {added_count} student(s) to "{batch.batch_title}".{skip_note}')
    return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)


@admin_session_required
@require_POST
def admin_panel_remove_student(request, batch_id, student_id):
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=request.admin_profile)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — enrolled students cannot be modified.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
    enr = BatchEnrollment.objects.filter(batch=batch, student_id=student_id).select_related('student').first()
    if enr:
        name = enr.student.student_fullname
        with transaction.atomic():
            enr.status = 'dropped'
            enr.save(update_fields=['status'])
            batch.total_strength = BatchEnrollment.objects.filter(batch=batch, status='active').count()
            batch.save(update_fields=['total_strength'])
        messages.info(request, f'Marked {name} as dropped from "{batch.batch_title}" (history preserved).')
    return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)


@admin_session_required
@require_POST
def admin_panel_move_student(request, batch_id, student_id):
    """
    Move an allocated student from `batch` to another active batch with a required reason.
      - Incomplete source batch: marks source enrollment 'dropped' (appears under Dropped Students)
        and enrolls student into destination batch.
      - Completed source batch: preserves student in the completed batch's single student list
        and enrolls student into destination batch.
    Logs transfer in StudentBatchTransferLog for both student and batch tracking.
    """
    admin_prof = request.admin_profile
    batch = get_object_or_404(Batch, batch_id=batch_id, created_by_admin=admin_prof)

    target_batch_id = (request.POST.get('target_batch_id') or '').strip()
    reason = (request.POST.get('reason') or '').strip()

    if not reason:
        messages.error(request, 'Please provide a reason before moving the student.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    if not target_batch_id or str(target_batch_id) == str(batch.batch_id):
        messages.error(request, 'Please select a different destination batch.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    target_batch = Batch.objects.filter(
        batch_id=target_batch_id,
        created_by_admin=admin_prof,
        is_active=True,
    ).exclude(batch_status='completed').first()
    if target_batch is None:
        messages.error(request, 'Selected destination batch is invalid or inactive.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    allowed_statuses = ['active', 'completed'] if batch.batch_status == 'completed' else ['active']
    enr = BatchEnrollment.objects.filter(
        batch=batch,
        student_id=student_id,
        status__in=allowed_statuses,
    ).select_related('student').first()
    if enr is None:
        messages.error(request, 'Student enrollment not found or cannot be moved from this batch.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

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
            moved_by_name=admin_prof.admin_fullname or admin_prof.admin_username,
            moved_by_role='Institute Admin',
            created_by_admin=admin_prof,
            branch=target_batch.branch or batch.branch,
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
    return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)


@admin_session_required
@require_POST
def admin_panel_schedule_session(request, batch_id):
    """Allow Admin to schedule a session for a batch."""
    batch = get_object_or_404(Batch.objects.select_related('trainer'), batch_id=batch_id, created_by_admin=request.admin_profile)
    if batch.batch_status == 'completed':
        messages.error(request, f'Batch "{batch.batch_title}" is completed and read-only — new sessions cannot be scheduled.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)
    session_title = (request.POST.get('session_title') or '').strip()
    session_description = (request.POST.get('session_description') or '').strip()
    scheduled_date_str = request.POST.get('scheduled_date') or ''
    starting_time_str = request.POST.get('starting_time') or ''
    ending_time_str = request.POST.get('ending_time') or ''

    if not session_title or not scheduled_date_str or not starting_time_str or not ending_time_str:
        messages.error(request, 'Session title, date, start time, and end time are required.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    try:
        scheduled_date = datetime.strptime(scheduled_date_str, '%Y-%m-%d').date()
        starting_time = datetime.strptime(starting_time_str, '%H:%M').time()
        ending_time = datetime.strptime(ending_time_str, '%H:%M').time()
    except ValueError:
        messages.error(request, 'Invalid date or time format.')
        return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)

    LiveClass.objects.create(
        batch=batch,
        session_title=session_title,
        session_description=session_description,
        meeting_id=uuid.uuid4().hex[:12],
        scheduled_date=scheduled_date,
        starting_time=starting_time,
        ending_time=ending_time,
        created_by=batch.trainer,
        status='scheduled',
    )
    messages.success(request, f'Scheduled session "{session_title}" for {batch.batch_title}.')
    return redirect('admin_panel_batch_detail', batch_id=batch.batch_id)


# ==========================================
#  ATTENDANCE MANAGEMENT (BATCH & SESSION WISE)
# ==========================================

@admin_session_required
def admin_panel_attendance(request):
    admin_prof = request.admin_profile
    branch_filter = (request.GET.get('branch') or '').strip()
    batches = Batch.objects.filter(created_by_admin=admin_prof).select_related('trainer', 'branch').order_by('batch_title')
    if branch_filter:
        batches = batches.filter(branch_id=branch_filter)
    selected_batch_id = request.GET.get('batch_id') or request.POST.get('batch_id') or ''
    selected_class_id = request.GET.get('class_id') or request.POST.get('class_id') or ''

    selected_batch = None
    if selected_batch_id:
        selected_batch = Batch.objects.filter(batch_id=selected_batch_id, created_by_admin=admin_prof).select_related('trainer').first()
    elif batches.exists():
        selected_batch = batches.first()

    batch_sessions = []
    selected_session = None
    session_duration_min = 60

    if selected_batch:
        batch_sessions = list(
            LiveClass.objects.filter(batch=selected_batch).order_by('-scheduled_date', '-starting_time')
        )
        if selected_class_id:
            selected_session = next((s for s in batch_sessions if str(s.class_id) == str(selected_class_id)), None)
        if selected_session is None and batch_sessions:
            selected_session = batch_sessions[0]

    if selected_session:
        dur, _ = compute_session_duration_minutes(selected_session)
        session_duration_min = dur if dur > 0 else 60

    # Save / update attendance records for the selected session
    if request.method == 'POST' and selected_session:
        enrollments = BatchEnrollment.objects.filter(
            batch=selected_session.batch, status='active'
        ).select_related('student')

        updated = 0
        for enr in enrollments:
            sid = str(enr.student.student_id)
            status_val = (request.POST.get(f'status_{sid}') or 'absent').strip()
            mins_raw = (request.POST.get(f'minutes_{sid}') or '').strip()

            if status_val not in dict(Attendance.STATUS_CHOICES):
                status_val = 'absent'

            if mins_raw != '':
                try:
                    attended_min = max(0, int(mins_raw))
                except ValueError:
                    attended_min = 0
            else:
                if status_val == 'present':
                    attended_min = session_duration_min
                elif status_val == 'late':
                    attended_min = max(1, int(round(session_duration_min * 0.75)))
                elif status_val == 'partial':
                    attended_min = max(1, int(round(session_duration_min * 0.5)))
                else:
                    attended_min = 0

            if status_val == 'absent':
                attended_min = 0
                pct = Decimal('0.00')
            else:
                pct_val = min(100.0, round((attended_min / max(1, session_duration_min)) * 100.0, 2))
                pct = Decimal(str(pct_val))

            Attendance.objects.update_or_create(
                live_class=selected_session,
                student=enr.student,
                defaults={
                    'attendance_status': status_val,
                    'total_attended_minutes': attended_min,
                    'attendance_percentage': pct,
                },
            )
            updated += 1

        messages.success(request, f'Attendance saved for {updated} student(s) in "{selected_session.session_title}".')
        return redirect(f'{request.path}?batch_id={selected_batch.batch_id}&class_id={selected_session.class_id}')

    attendance_rows = []
    if selected_session:
        enrollments = (
            BatchEnrollment.objects.filter(batch=selected_session.batch, status='active')
            .select_related('student')
            .order_by('student__student_fullname')
        )
        existing_map = {
            att.student_id: att
            for att in Attendance.objects.filter(live_class=selected_session)
        }
        for enr in enrollments:
            att = existing_map.get(enr.student.student_id)
            attendance_rows.append({
                'student': enr.student,
                'attendance': att,
                'status': att.attendance_status if att else 'absent',
                'minutes': att.total_attended_minutes if att else 0,
                'percentage': att.attendance_percentage if att else Decimal('0.00'),
            })

    return render(request, 'admin_meet/admin-attendance.html', {
        'admin_profile': request.admin_profile,
        'active_nav': 'attendance',
        'batches': batches,
        'branches': get_admin_branch_choices(admin_prof),
        'branch_filter': branch_filter,
        'selected_batch': selected_batch,
        'batch_sessions': batch_sessions,
        'selected_session': selected_session,
        'session_duration_min': session_duration_min,
        'attendance_rows': attendance_rows,
    })


# ==========================================
#  INSTITUTE BRANDING (NAME & LOGO)
# ==========================================

ALLOWED_LOGO_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
MAX_LOGO_BYTES = 5 * 1024 * 1024  # 5 MB


@admin_session_required
def admin_panel_branding(request):
    admin_prof = request.admin_profile

    if request.method == 'POST':
        action = (request.POST.get('action') or 'save').strip()

        if action == 'remove_logo':
            if admin_prof.institute_logo:
                admin_prof.institute_logo.delete(save=False)
                admin_prof.institute_logo = None
                admin_prof.save(update_fields=['institute_logo'])
                messages.info(request, 'Institute logo removed.')
            return redirect('admin_panel_branding')

        institute_name = (request.POST.get('institute_name') or '').strip()
        logo_file = request.FILES.get('institute_logo')

        if not institute_name:
            messages.error(request, 'Please enter your Institute Name.')
            return redirect('admin_panel_branding')

        if logo_file is not None:
            import os
            ext = os.path.splitext(logo_file.name or '')[1].lower()
            if ext not in ALLOWED_LOGO_EXTS:
                messages.error(request, 'Invalid logo format. Please upload a PNG, JPG, WEBP, or GIF image.')
                return redirect('admin_panel_branding')
            if logo_file.size > MAX_LOGO_BYTES:
                messages.error(request, 'Logo file is too large. Maximum allowed size is 5 MB.')
                return redirect('admin_panel_branding')

            if admin_prof.institute_logo:
                admin_prof.institute_logo.delete(save=False)
            admin_prof.institute_logo = logo_file

        admin_prof.institute_name = institute_name
        admin_prof.save()
        messages.success(
            request,
            f'Institute branding updated! "{admin_prof.display_institute_name} Admin Panel" and your logo will now appear across your Admin, Trainer, and Student dashboards.',
        )
        return redirect('admin_panel_branding')

    return render(request, 'admin_meet/admin-branding.html', {
        'admin_profile': admin_prof,
        'active_nav': 'branding',
    })


# ==========================================
#  ADMIN SUBSCRIPTION & FREE TRIAL TICKETS
# ==========================================

@admin_session_required
def admin_panel_subscription(request):
    """Display the Admin's current subscription validity, Free Trial & Paid plan cards, and support tickets."""
    enforce_expired_subscriptions()
    admin_prof = request.admin_profile
    admin_prof.refresh_from_db()

    plan_info = get_subscription_plan_info(admin_prof.subscription_plan)
    tickets = list(
        SubscriptionReactivationRequest.objects.filter(admin_profile=admin_prof).order_by('-created_at')
    )
    pending_ticket = next((t for t in tickets if t.status == 'pending'), None)
    pending_free_trial_ticket = next(
        (t for t in tickets if t.status == 'pending' and t.requested_plan == 'free_trial'),
        None,
    )

    total_days = plan_info.get('duration_days') or 30
    days_left = max(0, admin_prof.days_remaining or 0) if admin_prof.subscription_end_date else 0
    days_elapsed = max(0, total_days - days_left)
    validity_progress_pct = min(100, round((days_elapsed / total_days) * 100)) if total_days > 0 else 0

    return render(request, 'admin_meet/admin-subscription.html', {
        'admin_profile': admin_prof,
        'active_nav': 'subscription',
        'plan_info': plan_info,
        'free_trial_plan': get_subscription_plan_info('free_trial'),
        'show_free_trial_card': admin_prof.is_eligible_for_free_trial,
        'paid_plans': get_paid_subscription_plans(),
        'tickets': tickets,
        'pending_ticket': pending_ticket,
        'pending_free_trial_ticket': pending_free_trial_ticket,
        'initial_request': admin_prof.subscription_request,
        'days_left': days_left,
        'total_days': total_days,
        'validity_progress_pct': validity_progress_pct,
    })


@admin_session_required
@require_POST
def admin_panel_request_subscription_ticket(request):
    """Auto-generate a subscription upgrade/renewal ticket for Super Admin approval (Free Trial strictly 1x before paid)."""
    admin_prof = request.admin_profile
    requested_plan = (request.POST.get('requested_plan') or 'monthly').strip()
    plan_catalog = get_subscription_plan_catalog_from_db(include_inactive=False)
    if requested_plan not in plan_catalog:
        requested_plan = 'monthly' if 'monthly' in plan_catalog else next(iter(plan_catalog.keys()))
    message_text = (request.POST.get('message') or '').strip()

    if requested_plan == 'free_trial' and not admin_prof.is_eligible_for_free_trial:
        messages.error(
            request,
            'Free Trial is only provided one time and only before a paid subscription. Please select a paid plan (Monthly, 6-Month, or Yearly).',
        )
        return redirect('admin_panel_subscription')

    plan_info = plan_catalog[requested_plan]

    existing_pending = SubscriptionReactivationRequest.objects.filter(
        admin_profile=admin_prof,
        requested_plan=requested_plan,
        status='pending',
    ).first()

    if existing_pending:
        if message_text:
            existing_pending.message = message_text
            existing_pending.save(update_fields=['message'])
        messages.info(
            request,
            f'Support Ticket #{existing_pending.ticket_number} for {plan_info["name"]} is already Pending Approval by the Super Admin.',
        )
        return redirect('admin_panel_subscription')

    default_msg = (
        'Automated support ticket requesting 14-day Free Trial Subscription activation.'
        if requested_plan == 'free_trial'
        else f'Subscription plan activation / upgrade request for {plan_info["name"]}.'
    )
    ticket = SubscriptionReactivationRequest.objects.create(
        admin_profile=admin_prof,
        requested_plan=requested_plan,
        plan_price=plan_info['price'],
        mobile=admin_prof.admin_mobile,
        message=message_text or default_msg,
        status='pending',
    )

    if requested_plan == 'free_trial':
        messages.success(
            request,
            f'Free Trial Support Ticket #{ticket.ticket_number} generated! Status: Pending Approval. '
            f'Once the Super Admin approves your ticket, your 14-day Free Trial Subscription will be activated immediately with full features.',
        )
    else:
        messages.success(
            request,
            f'Subscription Ticket #{ticket.ticket_number} created for {plan_info["name"]} (₹{plan_info["price"]:,}). Status: Pending Approval by Super Admin.',
        )
    return redirect('admin_panel_subscription')


# ==========================================
#  DYNAMIC QUESTION BANK MANAGEMENT (ADMIN)
# ==========================================

@admin_session_required
def admin_panel_question_bank(request):
    """
    Dynamic Question Bank CRUD connected to SubCourse -> Topic -> MCQQuestion.
    Admins can view all ~50+ questions per topic, add new MCQs, edit, or delete questions.
    """
    admin_prof = request.admin_profile
    subcourses = list(get_available_subcourses_for_admin(admin_prof).prefetch_related('topics'))

    sc_id_param = (request.GET.get('subcourse_id') or request.POST.get('subcourse_id') or '').strip()
    subject_id_param = (request.GET.get('subject_id') or request.POST.get('subject_id') or '').strip()
    topic_id_param = (request.GET.get('topic_id') or request.POST.get('topic_id') or '').strip()
    search_q = (request.GET.get('q') or '').strip()

    subjects_list = list(
        Subject.objects.filter(created_by_admin=admin_prof)
        .values('subject_id', 'name', 'subcourse_id', 'course__course_title')
        .order_by('name')
    )

    selected_sc = next((s for s in subcourses if str(s.subcourse_id) == sc_id_param), None)
    if selected_sc is None and subcourses:
        selected_sc = subcourses[0]

    sc_topics_qs = Topic.objects.filter(subcourse=selected_sc).select_related('subject').order_by('order', 'title') if selected_sc else Topic.objects.none()
    if subject_id_param:
        sc_topics_qs = sc_topics_qs.filter(subject_id=subject_id_param)
    sc_topics = list(sc_topics_qs)
    selected_topic = next((t for t in sc_topics if str(t.topic_id) == topic_id_param), None)
    if selected_topic is None and sc_topics:
        selected_topic = sc_topics[0]

    def _redirect_qb(sc_obj=None, t_obj=None):
        sc_ref = sc_obj or selected_sc
        t_ref = t_obj or selected_topic
        params = []
        if sc_ref:
            params.append(f'subcourse_id={sc_ref.subcourse_id}')
        if t_ref:
            params.append(f'topic_id={t_ref.topic_id}')
        qs = ('?' + '&'.join(params)) if params else ''
        return redirect(f'/admin-panel/question-bank/{qs}')

    if request.method == 'POST':
        action = (request.POST.get('action') or 'create').strip()

        if action == 'create':
            target_topic_id = (request.POST.get('topic_id') or '').strip()
            target_topic = Topic.objects.select_related('subcourse').filter(
                Q(subcourse__created_by_admin__isnull=True) | Q(subcourse__created_by_admin=admin_prof),
                topic_id=target_topic_id,
            ).first()
            q_text = (request.POST.get('question_text') or '').strip()
            oa = (request.POST.get('option_a') or '').strip()
            ob = (request.POST.get('option_b') or '').strip()
            oc = (request.POST.get('option_c') or '').strip()
            od = (request.POST.get('option_d') or '').strip()
            corr = (request.POST.get('correct_option') or 'A').strip().upper()
            if corr not in ('A', 'B', 'C', 'D'):
                corr = 'A'

            if not target_topic:
                messages.error(request, 'Please select a valid subcourse and topic.')
                return _redirect_qb()
            if not q_text or not oa or not ob or not oc or not od:
                messages.error(request, 'Question text and all four options (A, B, C, D) are required.')
                return _redirect_qb(target_topic.subcourse, target_topic)

            next_ord = MCQQuestion.objects.filter(topic=target_topic).count() + 1
            MCQQuestion.objects.create(
                subcourse=target_topic.subcourse,
                topic=target_topic,
                question_text=q_text,
                option_a=oa,
                option_b=ob,
                option_c=oc,
                option_d=od,
                correct_option=corr,
                order=next_ord,
                is_active=True,
            )
            messages.success(
                request,
                f'Question added to "{target_topic.title}" ({target_topic.subcourse.name}). '
                f'Total questions in this topic bank: {MCQQuestion.objects.filter(topic=target_topic, is_active=True).count()}.',
            )
            return _redirect_qb(target_topic.subcourse, target_topic)

        if action == 'edit':
            qid = (request.POST.get('question_id') or '').strip()
            q_obj = MCQQuestion.objects.select_related('topic', 'topic__subcourse').filter(
                Q(topic__subcourse__created_by_admin__isnull=True) | Q(topic__subcourse__created_by_admin=admin_prof),
                question_id=qid,
            ).first()
            if not q_obj:
                messages.error(request, 'Question not found.')
                return _redirect_qb()
            q_text = (request.POST.get('question_text') or '').strip()
            oa = (request.POST.get('option_a') or '').strip()
            ob = (request.POST.get('option_b') or '').strip()
            oc = (request.POST.get('option_c') or '').strip()
            od = (request.POST.get('option_d') or '').strip()
            corr = (request.POST.get('correct_option') or 'A').strip().upper()
            if corr not in ('A', 'B', 'C', 'D'):
                corr = q_obj.correct_option
            if not q_text or not oa or not ob or not oc or not od:
                messages.error(request, 'Question text and all four options are required.')
                return _redirect_qb(q_obj.topic.subcourse, q_obj.topic)
            q_obj.subcourse = q_obj.topic.subcourse
            q_obj.question_text = q_text
            q_obj.option_a = oa
            q_obj.option_b = ob
            q_obj.option_c = oc
            q_obj.option_d = od
            q_obj.correct_option = corr
            q_obj.save()
            messages.success(request, 'Question updated in the Question Bank.')
            return _redirect_qb(q_obj.topic.subcourse, q_obj.topic)

        if action == 'delete':
            qid = (request.POST.get('question_id') or '').strip()
            q_obj = MCQQuestion.objects.select_related('topic', 'topic__subcourse').filter(
                Q(topic__subcourse__created_by_admin__isnull=True) | Q(topic__subcourse__created_by_admin=admin_prof),
                question_id=qid,
            ).first()
            if q_obj:
                sc_ref, t_ref = q_obj.topic.subcourse, q_obj.topic
                q_obj.delete()
                messages.info(request, 'Question removed from the Question Bank.')
                return _redirect_qb(sc_ref, t_ref)
            return _redirect_qb()

    questions_qs = MCQQuestion.objects.filter(topic=selected_topic, is_active=True).order_by('order', 'question_id') if selected_topic else MCQQuestion.objects.none()
    total_topic_questions = questions_qs.count()
    if search_q:
        questions_qs = questions_qs.filter(
            Q(question_text__icontains=search_q)
            | Q(option_a__icontains=search_q)
            | Q(option_b__icontains=search_q)
            | Q(option_c__icontains=search_q)
            | Q(option_d__icontains=search_q)
        )
    questions_list = list(questions_qs)

    topic_counts = dict(
        MCQQuestion.objects.filter(topic__in=sc_topics, is_active=True)
        .values('topic_id')
        .annotate(c=Count('question_id'))
        .values_list('topic_id', 'c')
    )
    for t in sc_topics:
        t.question_count = topic_counts.get(t.topic_id, 0)

    total_bank_questions = MCQQuestion.objects.filter(
        Q(topic__subcourse__created_by_admin__isnull=True) | Q(topic__subcourse__created_by_admin=admin_prof),
        is_active=True,
    ).count()

    return render(request, 'admin_meet/admin-question-bank.html', {
        'admin_profile': admin_prof,
        'active_nav': 'question_bank',
        'subcourses': subcourses,
        'selected_sc': selected_sc,
        'subjects': subjects_list,
        'selected_subject_id': subject_id_param,
        'sc_topics': sc_topics,
        'selected_topic': selected_topic,
        'questions': questions_list,
        'total_topic_questions': total_topic_questions,
        'total_bank_questions': total_bank_questions,
        'search_q': search_q,
    })
