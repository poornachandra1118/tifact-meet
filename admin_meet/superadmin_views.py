from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from admin_meet.models import (
    AdminProfile,
    Assignment,
    AssignmentSubmission,
    Attendance,
    Batch,
    BatchEnrollment,
    CourseCurriculum,
    LiveClass,
    SubscriptionPlan,
    SubscriptionPlanDetails,
    SubscriptionReactivationRequest,
    SubscriptionRequest,
    SuperAdminProfile,
    get_paid_subscription_plan_codes,
    get_paid_subscription_plans,
    get_subscription_plan_catalog_from_db,
    get_subscription_plan_info,
    get_subscription_plans_from_db,
)
from admin_meet.schedule_utils import auto_complete_expired_sessions
from admin_meet.subscription_utils import (
    activate_admin_cascade,
    deactivate_admin_cascade,
    enforce_expired_subscriptions,
)
from admin_meet.session_auth import (
    encrypt_admin_password,
    find_existing_email_owner,
    get_logged_in_superadmin,
    hash_password,
    login_superadmin_session,
    logout_superadmin_session,
    superadmin_session_required,
    verify_password,
)
from admin_meet.views import compute_batch_metrics
from student.models import StudentProfile
from trainer.models import TrainerProfile


def _build_admin_stats(admin_profile: AdminProfile) -> dict:
    """Compute complete admin-wise subscription and operational metrics."""
    trainers_qs = TrainerProfile.objects.filter(created_by_admin=admin_profile)
    students_qs = StudentProfile.objects.filter(created_by_admin=admin_profile)
    batches_qs = Batch.objects.filter(created_by_admin=admin_profile)

    live_sessions_count = LiveClass.objects.filter(
        batch__created_by_admin=admin_profile,
        status='active',
    ).count()
    live_batches_count = (
        Batch.objects.filter(
            created_by_admin=admin_profile,
            live_classes__status='active',
        )
        .distinct()
        .count()
    )
    ongoing_batches_count = batches_qs.filter(batch_status='on_going').count()
    completed_batches_count = batches_qs.filter(batch_status='completed').count()
    completed_sessions_count = LiveClass.objects.filter(
        batch__created_by_admin=admin_profile,
        status='completed',
    ).count()
    courses_count = CourseCurriculum.objects.filter(created_by_admin=admin_profile).count()
    assignments_count = Assignment.objects.filter(
        Q(created_by_admin=admin_profile) | Q(batch__created_by_admin=admin_profile)
    ).distinct().count()

    plan_info = get_subscription_plan_info(admin_profile.subscription_plan)

    return {
        'admin': admin_profile,
        'admin_password_plain': admin_profile.decrypted_password,
        'plan_info': plan_info,
        'trainers_count': trainers_qs.count(),
        'students_count': students_qs.count(),
        'courses_count': courses_count,
        'assignments_count': assignments_count,
        'total_batches': batches_qs.count(),
        'live_batches_count': live_batches_count,
        'live_sessions_count': live_sessions_count,
        'ongoing_batches_count': ongoing_batches_count,
        'completed_batches_count': completed_batches_count,
        'completed_sessions_count': completed_sessions_count,
        'is_expired': admin_profile.is_subscription_expired,
        'is_free_trial': admin_profile.is_free_trial,
        'status_code': admin_profile.effective_subscription_status,
        'status_label': admin_profile.effective_subscription_status_display,
        'days_remaining': admin_profile.days_remaining,
    }


# ==========================================
#  SUPER ADMIN PURE SESSION AUTH
# ==========================================

def superadmin_login(request):
    if get_logged_in_superadmin(request) is not None:
        return redirect('superadmin_dashboard')

    no_superadmin_exists = not SuperAdminProfile.objects.exists()
    error = None
    identifier = ''

    if request.method == 'POST':
        action = request.POST.get('action', 'login')

        if action == 'setup' and no_superadmin_exists:
            full_name = (request.POST.get('full_name') or '').strip()
            username = (request.POST.get('username') or '').strip()
            email = (request.POST.get('email') or '').strip()
            password = request.POST.get('password') or ''

            if not full_name or not username or not email or not password:
                error = 'All fields are required to create the Super Admin account.'
            else:
                sa = SuperAdminProfile.objects.create(
                    full_name=full_name,
                    username=username,
                    email=email,
                    password=hash_password(password),
                    is_active=True,
                )
                login_superadmin_session(request, sa)
                messages.success(request, f'Super Admin "{full_name}" created and signed in!')
                return redirect('superadmin_dashboard')
        else:
            identifier = (request.POST.get('username') or '').strip()
            password = request.POST.get('password') or ''

            sa = SuperAdminProfile.objects.filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier)
            ).first()

            if sa is None or not verify_password(password, sa.password):
                error = 'Invalid Super Admin username/email or password.'
            elif not sa.is_active:
                error = 'This Super Admin account is inactive.'
            else:
                login_superadmin_session(request, sa)
                messages.success(request, f'Welcome back, {sa.full_name}!')
                return redirect('superadmin_dashboard')

    return render(request, 'admin_meet/superadmin-login.html', {
        'error': error,
        'username_value': identifier,
        'no_superadmin_exists': no_superadmin_exists,
    })


def superadmin_logout(request):
    logout_superadmin_session(request)
    messages.info(request, 'Signed out from Super Admin Panel.')
    return redirect('superadmin_login')


# ==========================================
#  SUPER ADMIN DASHBOARD (ADMIN-WISE OVERVIEW)
# ==========================================

def _sidebar_counts() -> dict:
    return {
        'pending_count': SubscriptionRequest.objects.filter(status='pending').count(),
        'deactivated_count': AdminProfile.objects.filter(is_active=False).count(),
        'pending_reactivation_count': SubscriptionReactivationRequest.objects.filter(status='pending').count(),
    }


@superadmin_session_required
def superadmin_dashboard(request):
    enforce_expired_subscriptions()
    auto_complete_expired_sessions()

    admins = AdminProfile.objects.select_related('subscription_request').order_by('-created_at')
    admin_stats = [_build_admin_stats(a) for a in admins]

    pending_requests = SubscriptionRequest.objects.filter(status='pending').order_by('-created_at')
    pending_reactivations = (
        SubscriptionReactivationRequest.objects.filter(status='pending')
        .select_related('admin_profile')
        .order_by('-created_at')
    )
    deactivated_admins = [row for row in admin_stats if not row['admin'].is_active or row['is_expired']]
    issued_creds = request.session.pop('last_issued_admin_creds', None)

    total_revenue = sum(
        a.subscription_price for a in admins if a.is_active and not a.is_subscription_expired
    )
    active_admins_count = sum(
        1 for a in admins if a.is_active and not a.is_subscription_expired
    )

    context = {
        'superadmin': request.superadmin,
        'active_nav': 'dashboard',
        'admin_stats': admin_stats,
        'deactivated_admins': deactivated_admins,
        'pending_requests': pending_requests,
        'pending_reactivations': pending_reactivations,
        'total_admins': len(admin_stats),
        'active_admins_count': active_admins_count,
        'total_revenue': total_revenue,
        'total_trainers': TrainerProfile.objects.count(),
        'total_students': StudentProfile.objects.count(),
        'total_batches': Batch.objects.count(),
        'total_live_sessions': LiveClass.objects.filter(status='active').count(),
        'total_completed_batches': Batch.objects.filter(batch_status='completed').count(),
        'plans': get_subscription_plans_from_db(),
        'paid_plans': get_paid_subscription_plans(),
        'issued_creds': issued_creds,
        **_sidebar_counts(),
    }
    return render(request, 'admin_meet/superadmin-dashboard.html', context)


# ==========================================
#  DEACTIVATED SUBSCRIPTIONS & REACTIVATION REQUESTS
# ==========================================

@superadmin_session_required
def superadmin_deactivated_subscriptions(request):
    enforce_expired_subscriptions()
    auto_complete_expired_sessions()

    status_filter = (request.GET.get('status') or 'all').strip()
    reactivations_qs = (
        SubscriptionReactivationRequest.objects.select_related('admin_profile')
        .order_by('-created_at')
    )
    if status_filter in ('pending', 'approved', 'rejected'):
        reactivations_qs = reactivations_qs.filter(status=status_filter)

    deactivated_admins_qs = AdminProfile.objects.filter(is_active=False).order_by('subscription_end_date', '-created_at')
    pending_admin_ids = set(
        SubscriptionReactivationRequest.objects.filter(status='pending').values_list('admin_profile_id', flat=True)
    )
    deactivated_rows = []
    for adm in deactivated_admins_qs:
        row = _build_admin_stats(adm)
        row['has_pending_reactivation'] = adm.admin_id in pending_admin_ids
        deactivated_rows.append(row)

    return render(request, 'admin_meet/superadmin-deactivated.html', {
        'superadmin': request.superadmin,
        'active_nav': 'deactivated',
        'deactivated_rows': deactivated_rows,
        'reactivations_list': reactivations_qs,
        'status_filter': status_filter,
        'plans': get_subscription_plans_from_db(),
        'paid_plans': get_paid_subscription_plans(),
        **_sidebar_counts(),
    })


@superadmin_session_required
@require_POST
def superadmin_approve_reactivation(request, reactivation_id):
    req = get_object_or_404(SubscriptionReactivationRequest.objects.select_related('admin_profile'), reactivation_id=reactivation_id)
    plan_catalog = get_subscription_plan_catalog_from_db()
    chosen_plan = (request.POST.get('requested_plan') or req.requested_plan).strip()
    if chosen_plan not in plan_catalog:
        chosen_plan = req.requested_plan

    admin_profile = req.admin_profile
    if chosen_plan == 'free_trial' and not admin_profile.is_eligible_for_free_trial:
        messages.error(
            request,
            f'Cannot activate Free Trial for "{admin_profile.admin_fullname}" — Free Trial is only provided one time and only before a paid subscription. Please choose Monthly, 6-Month, or Yearly.',
        )
        return redirect('superadmin_deactivated_subscriptions')

    result = activate_admin_cascade(admin_profile, plan_code=chosen_plan, renew_mode='renew')

    req.requested_plan = chosen_plan
    req.status = 'approved'
    req.processed_at = timezone.now()
    req.save()

    plan_info = get_subscription_plan_info(chosen_plan)
    ticket_label = f'Ticket #{req.ticket_number} approved! ' if req.ticket_number else ''
    messages.success(
        request,
        f'{ticket_label}Activated "{admin_profile.admin_fullname}" (@{admin_profile.admin_username}) on {plan_info["name"]} '
        f'(Active: {admin_profile.subscription_start_date.strftime("%b %d, %Y")} → Expires: {admin_profile.subscription_end_date.strftime("%b %d, %Y")}). '
        f'Automatically reactivated {result["trainers_activated"]} trainer(s) and {result["students_activated"]} student(s).',
    )
    redirect_to = (request.POST.get('next') or 'superadmin_deactivated_subscriptions').strip()
    if redirect_to == 'superadmin_admin_detail':
        return redirect('superadmin_admin_detail', admin_id=admin_profile.admin_id)
    if redirect_to == 'superadmin_dashboard':
        return redirect('superadmin_dashboard')
    return redirect('superadmin_deactivated_subscriptions')


@superadmin_session_required
@require_POST
def superadmin_reject_reactivation(request, reactivation_id):
    req = get_object_or_404(SubscriptionReactivationRequest.objects.select_related('admin_profile'), reactivation_id=reactivation_id)
    req.status = 'rejected'
    req.processed_at = timezone.now()
    req.save(update_fields=['status', 'processed_at'])
    messages.info(request, f'Reactivation request from "{req.admin_profile.admin_fullname}" marked as rejected.')
    return redirect('superadmin_deactivated_subscriptions')


# ==========================================
#  SUBSCRIBER REQUESTS & ADMIN PROVISIONING
# ==========================================

@superadmin_session_required
def superadmin_subscribers(request):
    enforce_expired_subscriptions()
    status_filter = (request.GET.get('status') or 'all').strip()
    qs = SubscriptionRequest.objects.select_related('created_admin').order_by('-created_at')
    if status_filter in ('pending', 'approved', 'rejected'):
        qs = qs.filter(status=status_filter)

    issued_creds = request.session.pop('last_issued_admin_creds', None)

    return render(request, 'admin_meet/superadmin-subscribers.html', {
        'superadmin': request.superadmin,
        'active_nav': 'subscribers',
        'requests_list': qs,
        'status_filter': status_filter,
        'plans': get_subscription_plans_from_db(),
        'paid_plans': get_paid_subscription_plans(),
        'issued_creds': issued_creds,
        **_sidebar_counts(),
    })


@superadmin_session_required
@require_POST
def superadmin_create_admin(request):
    """Create an Institute Admin account (from a SubscriptionRequest or directly) and return credentials."""
    request_id = (request.POST.get('request_id') or '').strip()
    admin_fullname = (request.POST.get('admin_fullname') or '').strip()
    admin_username = (request.POST.get('admin_username') or '').strip()
    admin_email = (request.POST.get('admin_email') or '').strip()
    admin_mobile = (request.POST.get('admin_mobile') or '').strip()
    location = (request.POST.get('location') or '').strip()
    raw_password = (request.POST.get('admin_password') or '').strip()
    subscription_plan = (request.POST.get('subscription_plan') or 'monthly').strip()
    redirect_to = request.POST.get('next') or 'superadmin_subscribers'

    plan_catalog = get_subscription_plan_catalog_from_db()
    if subscription_plan not in plan_catalog:
        subscription_plan = 'monthly' if 'monthly' in plan_catalog else next(iter(plan_catalog.keys()))

    sub_req = None
    if request_id:
        sub_req = SubscriptionRequest.objects.filter(request_id=request_id).first()
        if sub_req and hasattr(sub_req, 'created_admin') and sub_req.created_admin is not None:
            messages.warning(request, 'An Admin account has already been created for this subscriber.')
            return redirect(redirect_to)

    if not admin_fullname or not admin_username or not admin_email or not raw_password:
        messages.error(request, 'Admin name, username, email, and password are required.')
        return redirect(redirect_to)

    if AdminProfile.objects.filter(admin_username__iexact=admin_username).exists():
        messages.error(request, f'Admin username "{admin_username}" already exists. Choose another username.')
        return redirect(redirect_to)

    email_owner = find_existing_email_owner(admin_email)
    if email_owner is not None:
        messages.error(request, f'Email "{admin_email}" is already registered as a {email_owner}. Please use a unique email address.')
        return redirect(redirect_to)

    if admin_mobile and AdminProfile.objects.filter(admin_mobile__iexact=admin_mobile).exists():
        messages.error(request, f'Admin mobile number "{admin_mobile}" already exists. Duplicate mobile numbers are not allowed.')
        return redirect(redirect_to)

    if subscription_plan == 'free_trial':
        prior_trial = SubscriptionRequest.objects.filter(
            subscription_type='free_trial',
            status='approved',
        ).filter(
            Q(email__iexact=admin_email) | (Q(mobile__iexact=admin_mobile) if admin_mobile else Q(pk=None))
        )
        if sub_req:
            prior_trial = prior_trial.exclude(request_id=sub_req.request_id)
        if prior_trial.exists():
            messages.error(
                request,
                'This email or mobile number has already availed a one-time Free Trial. Please assign a paid plan.',
            )
            return redirect(redirect_to)

        prior_paid = SubscriptionRequest.objects.filter(
            subscription_type__in=get_paid_subscription_plan_codes(),
            status__in=('pending', 'approved'),
        ).filter(
            Q(email__iexact=admin_email) | (Q(mobile__iexact=admin_mobile) if admin_mobile else Q(pk=None))
        )
        if sub_req:
            prior_paid = prior_paid.exclude(request_id=sub_req.request_id)
        if prior_paid.exists():
            messages.error(
                request,
                'Free Trial is only available before a paid subscription. This email or mobile number already has a paid subscription request.',
            )
            return redirect(redirect_to)

    plan_info = plan_catalog[subscription_plan]
    now = timezone.now()
    start_date = timezone.localdate()
    end_date = start_date + timedelta(days=plan_info['duration_days'])

    admin_profile = AdminProfile.objects.create(
        admin_fullname=admin_fullname,
        institute_name=(request.POST.get('institute_name') or '').strip() or admin_fullname,
        admin_username=admin_username,
        admin_email=admin_email,
        admin_mobile=admin_mobile,
        location=location,
        admin_password=hash_password(raw_password),
        encrypted_password=encrypt_admin_password(raw_password),
        subscription_plan=subscription_plan,
        subscription_price=plan_info['price'],
        subscription_start_date=start_date,
        subscription_end_date=end_date,
        subscription_status='active',
        trial_approved_at=now if subscription_plan == 'free_trial' else None,
        has_used_free_trial=(subscription_plan == 'free_trial'),
        subscription_request=sub_req,
        is_active=True,
    )

    if sub_req:
        sub_req.status = 'approved'
        sub_req.subscription_type = subscription_plan
        sub_req.approved_at = now
        sub_req.save(update_fields=['status', 'subscription_type', 'plan_price', 'approved_at'])

    login_url = request.build_absolute_uri(reverse('admin_panel_login'))
    request.session['last_issued_admin_creds'] = {
        'admin_fullname': admin_profile.admin_fullname,
        'admin_username': admin_profile.admin_username,
        'admin_email': admin_profile.admin_email,
        'admin_password': raw_password,
        'plan_name': plan_info['name'],
        'plan_price': plan_info['price'],
        'start_date': start_date.strftime('%b %d, %Y'),
        'end_date': end_date.strftime('%b %d, %Y'),
        'login_url': login_url,
    }
    request.session.modified = True

    messages.success(request, f'Admin account created for "{admin_fullname}" ({plan_info["name"]}). Share the credentials below.')
    return redirect(redirect_to)


@superadmin_session_required
@require_POST
def superadmin_reject_request(request, request_id):
    sub_req = get_object_or_404(SubscriptionRequest, request_id=request_id)
    sub_req.status = 'rejected'
    sub_req.save(update_fields=['status'])
    messages.info(request, f'Subscription request from "{sub_req.subscriber_name}" marked as rejected.')
    return redirect('superadmin_subscribers')


# ==========================================
#  ADMIN-WISE DRILL-DOWN & SUBSCRIPTION RENEWAL
# ==========================================

@superadmin_session_required
def superadmin_admin_detail(request, admin_id):
    enforce_expired_subscriptions()
    auto_complete_expired_sessions()
    admin_profile = get_object_or_404(AdminProfile, admin_id=admin_id)
    stats = _build_admin_stats(admin_profile)

    trainers = TrainerProfile.objects.filter(created_by_admin=admin_profile).annotate(
        batch_count=Count('assigned_batches', distinct=True)
    ).order_by('-created_at')
    students = StudentProfile.objects.filter(created_by_admin=admin_profile).order_by('-created_at')
    courses = CourseCurriculum.objects.filter(created_by_admin=admin_profile).annotate(
        batch_count=Count('batches', distinct=True)
    ).order_by('-created_at')
    batches = Batch.objects.filter(created_by_admin=admin_profile).select_related('course', 'trainer').order_by('-created_at')
    batch_records = [compute_batch_metrics(b) for b in batches]
    assignments = (
        Assignment.objects.filter(
            Q(created_by_admin=admin_profile) | Q(batch__created_by_admin=admin_profile)
        )
        .select_related('batch', 'created_by')
        .annotate(submission_count=Count('submissions', distinct=True))
        .distinct()
        .order_by('-posted_at')
    )

    reset_creds = request.session.pop('last_reset_admin_creds', None)
    pending_reactivations = SubscriptionReactivationRequest.objects.filter(
        admin_profile=admin_profile,
        status='pending',
    ).order_by('-created_at')

    return render(request, 'admin_meet/superadmin-admin-detail.html', {
        'superadmin': request.superadmin,
        'active_nav': 'dashboard',
        'stats': stats,
        'admin_obj': admin_profile,
        'trainers': trainers,
        'students': students,
        'courses': courses,
        'batch_records': batch_records,
        'assignments': assignments,
        'plans': get_subscription_plans_from_db(),
        'paid_plans': get_paid_subscription_plans(),
        'reset_creds': reset_creds,
        'pending_reactivations': pending_reactivations,
        **_sidebar_counts(),
    })


# ==========================================
#  SUPER ADMIN GLOBAL SEARCH & DIRECTORY
# ==========================================

@superadmin_session_required
def superadmin_search(request):
    """
    Search across Trainers, Students, Batches, Courses, and Assignments/Tasks,
    returning complete entity details + full owning Institute Admin information.
    """
    enforce_expired_subscriptions()
    auto_complete_expired_sessions()
    q = (request.GET.get('q') or '').strip()
    category = (request.GET.get('category') or 'all').strip()
    admin_filter = (request.GET.get('admin_id') or '').strip()

    all_admins = AdminProfile.objects.all().order_by('admin_fullname')

    trainer_results = []
    student_results = []
    batch_results = []
    course_results = []
    task_results = []

    # ── Trainers ──
    if category in ('all', 'trainers'):
        t_qs = TrainerProfile.objects.select_related('created_by_admin').order_by('trainer_full_name')
        if admin_filter == 'unassigned':
            t_qs = t_qs.filter(created_by_admin__isnull=True)
        elif admin_filter:
            t_qs = t_qs.filter(created_by_admin_id=admin_filter)
        if q:
            t_qs = t_qs.filter(
                Q(trainer_full_name__icontains=q)
                | Q(trainer_username__icontains=q)
                | Q(trainer_email__icontains=q)
                | Q(trainer_mobile__icontains=q)
                | Q(trainer_qualification__icontains=q)
                | Q(created_by_admin__admin_fullname__icontains=q)
                | Q(created_by_admin__admin_username__icontains=q)
            )
        for tr in t_qs:
            tr_batches = list(Batch.objects.filter(trainer=tr).select_related('course').order_by('-created_at'))
            tr_live = LiveClass.objects.filter(batch__trainer=tr, status='active').count()
            tr_completed = LiveClass.objects.filter(batch__trainer=tr, status='completed').count()
            tr_tasks = Assignment.objects.filter(created_by=tr).count()
            trainer_results.append({
                'trainer': tr,
                'admin': tr.created_by_admin,
                'batches': tr_batches,
                'batches_count': len(tr_batches),
                'students_count': tr.total_trained_students,
                'live_sessions': tr_live,
                'completed_sessions': tr_completed,
                'tasks_count': tr_tasks,
            })

    # ── Students ──
    if category in ('all', 'students'):
        s_qs = StudentProfile.objects.select_related('created_by_admin').order_by('student_fullname')
        if admin_filter == 'unassigned':
            s_qs = s_qs.filter(created_by_admin__isnull=True)
        elif admin_filter:
            s_qs = s_qs.filter(created_by_admin_id=admin_filter)
        if q:
            s_qs = s_qs.filter(
                Q(student_fullname__icontains=q)
                | Q(student_username__icontains=q)
                | Q(student_email__icontains=q)
                | Q(created_by_admin__admin_fullname__icontains=q)
                | Q(created_by_admin__admin_username__icontains=q)
            )
        for st in s_qs:
            enrs = list(
                BatchEnrollment.objects.filter(student=st, status='active')
                .select_related('batch', 'batch__trainer')
            )
            sub_cnt = AssignmentSubmission.objects.filter(student=st).count()
            att_mins = Attendance.objects.filter(student=st).aggregate(m=Sum('total_attended_minutes'))['m'] or 0
            student_results.append({
                'student': st,
                'admin': st.created_by_admin,
                'enrollments': enrs,
                'submissions_count': sub_cnt,
                'attended_minutes': att_mins,
            })

    # ── Batches ──
    if category in ('all', 'batches'):
        b_qs = Batch.objects.select_related('course', 'trainer', 'created_by_admin').order_by('-created_at')
        if admin_filter == 'unassigned':
            b_qs = b_qs.filter(created_by_admin__isnull=True)
        elif admin_filter:
            b_qs = b_qs.filter(created_by_admin_id=admin_filter)
        if q:
            b_qs = b_qs.filter(
                Q(batch_title__icontains=q)
                | Q(course__course_title__icontains=q)
                | Q(trainer__trainer_full_name__icontains=q)
                | Q(trainer__trainer_username__icontains=q)
                | Q(created_by_admin__admin_fullname__icontains=q)
                | Q(created_by_admin__admin_username__icontains=q)
            )
        for b in b_qs:
            batch_results.append({
                'metrics': compute_batch_metrics(b),
                'admin': b.created_by_admin,
            })

    # ── Courses ──
    if category in ('all', 'courses'):
        c_qs = CourseCurriculum.objects.select_related('created_by_admin').annotate(
            batch_count=Count('batches', distinct=True)
        ).order_by('-created_at')
        if admin_filter == 'unassigned':
            c_qs = c_qs.filter(created_by_admin__isnull=True)
        elif admin_filter:
            c_qs = c_qs.filter(created_by_admin_id=admin_filter)
        if q:
            c_qs = c_qs.filter(
                Q(course_title__icontains=q)
                | Q(course_description__icontains=q)
                | Q(created_by_admin__admin_fullname__icontains=q)
            )
        course_results = list(c_qs)

    # ── Assignments / Tasks ──
    if category in ('all', 'tasks'):
        a_qs = (
            Assignment.objects.select_related('batch', 'created_by', 'created_by_admin', 'batch__created_by_admin')
            .annotate(submission_count=Count('submissions', distinct=True))
            .order_by('-posted_at')
        )
        if admin_filter == 'unassigned':
            a_qs = a_qs.filter(created_by_admin__isnull=True)
        elif admin_filter:
            a_qs = a_qs.filter(Q(created_by_admin_id=admin_filter) | Q(batch__created_by_admin_id=admin_filter))
        if q:
            a_qs = a_qs.filter(
                Q(assignment_title__icontains=q)
                | Q(question__icontains=q)
                | Q(batch__batch_title__icontains=q)
                | Q(created_by__trainer_full_name__icontains=q)
                | Q(created_by_admin__admin_fullname__icontains=q)
            )
        task_results = list(a_qs)

    unassigned_total = (
        TrainerProfile.objects.filter(created_by_admin__isnull=True).count()
        + StudentProfile.objects.filter(created_by_admin__isnull=True).count()
        + Batch.objects.filter(created_by_admin__isnull=True).count()
        + CourseCurriculum.objects.filter(created_by_admin__isnull=True).count()
        + Assignment.objects.filter(created_by_admin__isnull=True).count()
    )

    return render(request, 'admin_meet/superadmin-search.html', {
        'superadmin': request.superadmin,
        'active_nav': 'search',
        'q': q,
        'category': category,
        'admin_filter': admin_filter,
        'all_admins': all_admins,
        'trainer_results': trainer_results,
        'student_results': student_results,
        'batch_results': batch_results,
        'course_results': course_results,
        'task_results': task_results,
        'unassigned_total': unassigned_total,
        **_sidebar_counts(),
    })


@superadmin_session_required
@require_POST
def superadmin_allocate_unassigned(request):
    """Allocate all unassigned legacy trainers, students, courses, batches, tasks, and attendance to a chosen Admin."""
    target_admin_id = (request.POST.get('target_admin_id') or '').strip()
    admin_obj = get_object_or_404(AdminProfile, admin_id=target_admin_id)

    t_c = TrainerProfile.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    s_c = StudentProfile.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    c_c = CourseCurriculum.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    b_c = Batch.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    e_c = BatchEnrollment.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    a_c = Assignment.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    sub_c = AssignmentSubmission.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    lc_c = LiveClass.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)
    att_c = Attendance.objects.filter(created_by_admin__isnull=True).update(created_by_admin=admin_obj)

    total = t_c + s_c + c_c + b_c + e_c + a_c + sub_c + lc_c + att_c
    messages.success(
        request,
        f'Allocated {total} unassigned record(s) (trainers: {t_c}, students: {s_c}, courses: {c_c}, batches: {b_c}, tasks: {a_c}, sessions: {lc_c}) to "{admin_obj.admin_fullname}".',
    )
    return redirect('superadmin_search')


@superadmin_session_required
@require_POST
def superadmin_update_subscription(request, admin_id):
    enforce_expired_subscriptions()
    admin_profile = get_object_or_404(AdminProfile, admin_id=admin_id)
    action = request.POST.get('action', 'renew')
    redirect_to = (request.POST.get('next') or 'superadmin_admin_detail').strip()

    if action == 'toggle_active':
        if admin_profile.is_active:
            res = deactivate_admin_cascade(admin_profile)
            messages.warning(
                request,
                f'Admin "{admin_profile.admin_fullname}" deactivated along with '
                f'{res["trainers_deactivated"]} trainer(s) and {res["students_deactivated"]} student(s).',
            )
        else:
            if admin_profile.is_subscription_expired:
                messages.error(
                    request,
                    f'Subscription for "{admin_profile.admin_fullname}" expired on '
                    f'{admin_profile.subscription_end_date.strftime("%b %d, %Y")}. '
                    f'Renew or select a subscription plan to reactivate this Admin and their Trainers & Students.',
                )
            else:
                res = activate_admin_cascade(admin_profile)
                messages.success(
                    request,
                    f'Admin "{admin_profile.admin_fullname}" activated along with '
                    f'{res["trainers_activated"]} trainer(s) and {res["students_activated"]} student(s).',
                )
    elif action == 'reset_password':
        new_password = (request.POST.get('new_password') or '').strip()
        if len(new_password) < 4:
            messages.error(request, 'New password must be at least 4 characters.')
        else:
            admin_profile.set_password(new_password)
            admin_profile.save(update_fields=['admin_password', 'encrypted_password'])
            request.session['last_reset_admin_creds'] = {
                'admin_fullname': admin_profile.admin_fullname,
                'admin_username': admin_profile.admin_username,
                'admin_email': admin_profile.admin_email,
                'admin_password': new_password,
                'login_url': request.build_absolute_uri(reverse('admin_panel_login')),
            }
            request.session.modified = True
            messages.success(request, f'Password reset for "{admin_profile.admin_fullname}" (@{admin_profile.admin_username}).')
    else:
        plan_code = (request.POST.get('subscription_plan') or admin_profile.subscription_plan).strip()
        plan_catalog = get_subscription_plan_catalog_from_db()
        if plan_code == 'free_trial' and not admin_profile.is_eligible_for_free_trial:
            messages.error(
                request,
                f'Free Trial is only provided one time before a paid subscription and cannot be applied to "{admin_profile.admin_fullname}". Please select Monthly, 6-Month, or Yearly.',
            )
        elif plan_code in plan_catalog:
            plan_info = plan_catalog[plan_code]
            res = activate_admin_cascade(admin_profile, plan_code=plan_code, renew_mode=action)
            messages.success(
                request,
                f'Activated "{admin_profile.admin_fullname}" on {plan_info["name"]} '
                f'(valid until {admin_profile.subscription_end_date.strftime("%b %d, %Y")}). '
                f'Reactivated {res["trainers_activated"]} trainer(s) and {res["students_activated"]} student(s).',
            )

    if redirect_to == 'superadmin_deactivated_subscriptions':
        return redirect('superadmin_deactivated_subscriptions')
    return redirect('superadmin_admin_detail', admin_id=admin_profile.admin_id)


@superadmin_session_required
@require_POST
def superadmin_edit_admin(request, admin_id):
    """Allow Super Admin to modify an Institute Admin's profile & contact information."""
    admin_profile = get_object_or_404(AdminProfile, admin_id=admin_id)
    redirect_to = (request.POST.get('next') or 'superadmin_admin_detail').strip()

    admin_fullname = (request.POST.get('admin_fullname') or '').strip()
    institute_name = (request.POST.get('institute_name') or '').strip()
    admin_username = (request.POST.get('admin_username') or '').strip()
    admin_email = (request.POST.get('admin_email') or '').strip()
    admin_mobile = (request.POST.get('admin_mobile') or '').strip()
    location = (request.POST.get('location') or '').strip()
    new_password = (request.POST.get('admin_password') or '').strip()

    def _redirect_back():
        if redirect_to == 'superadmin_dashboard':
            return redirect('superadmin_dashboard')
        return redirect('superadmin_admin_detail', admin_id=admin_profile.admin_id)

    if not admin_fullname or not admin_username or not admin_email:
        messages.error(request, 'Admin Full Name, Username, and Email are required.')
        return _redirect_back()

    if new_password and len(new_password) < 4:
        messages.error(request, 'New password must be at least 4 characters long (or leave blank to keep current password).')
        return _redirect_back()

    if AdminProfile.objects.filter(admin_username__iexact=admin_username).exclude(admin_id=admin_profile.admin_id).exists():
        messages.error(request, f'Admin username "{admin_username}" is already taken by another Institute Admin.')
        return _redirect_back()

    email_owner = find_existing_email_owner(admin_email, exclude_admin_id=admin_profile.admin_id)
    if email_owner is not None:
        messages.error(request, f'Email "{admin_email}" is already registered as a {email_owner}. Please use a unique email address.')
        return _redirect_back()

    if admin_mobile and AdminProfile.objects.filter(admin_mobile__iexact=admin_mobile).exclude(admin_id=admin_profile.admin_id).exists():
        messages.error(request, f'Mobile number "{admin_mobile}" is already registered with another Institute Admin. Duplicate mobile numbers are not allowed.')
        return _redirect_back()

    admin_profile.admin_fullname = admin_fullname
    admin_profile.institute_name = institute_name or admin_fullname
    admin_profile.admin_username = admin_username
    admin_profile.admin_email = admin_email
    admin_profile.admin_mobile = admin_mobile
    admin_profile.location = location
    update_fields = [
        'admin_fullname',
        'institute_name',
        'admin_username',
        'admin_email',
        'admin_mobile',
        'location',
    ]
    if new_password:
        admin_profile.set_password(new_password)
        update_fields.extend(['admin_password', 'encrypted_password'])
    admin_profile.save(update_fields=update_fields)

    if new_password:
        messages.success(request, f'Updated profile, contact details, and login password for "{admin_profile.display_institute_name}" (@{admin_profile.admin_username}).')
    else:
        messages.success(request, f'Updated profile and contact information for "{admin_profile.display_institute_name}" (@{admin_profile.admin_username}).')
    return _redirect_back()


# ==========================================
#  DYNAMIC SUBSCRIPTION PLANS & DETAILS CRUD
# ==========================================

@superadmin_session_required
def superadmin_subscription_plans(request):
    """Manage dynamic SubscriptionPlan records and their OneToOne SubscriptionPlanDetails."""
    from admin_meet.models import ensure_default_subscription_plans
    ensure_default_subscription_plans()

    plan_records = list(
        SubscriptionPlan.objects.select_related('details')
        .order_by('display_order', 'created_at')
    )
    plans_without_details = [p for p in plan_records if not hasattr(p, 'details')]

    return render(request, 'admin_meet/superadmin-plans.html', {
        'superadmin': request.superadmin,
        'active_nav': 'plans',
        'plan_records': plan_records,
        'plans_without_details': plans_without_details,
        'accent_choices': SubscriptionPlanDetails.ACCENT_THEME_CHOICES,
        **_sidebar_counts(),
    })


@superadmin_session_required
@require_POST
def superadmin_create_subscription_plan(request):
    """Create a new SubscriptionPlan and optionally attach its OneToOne SubscriptionPlanDetails."""
    name = (request.POST.get('name') or '').strip()
    code = (request.POST.get('code') or '').strip().lower().replace(' ', '_')
    is_free_trial = request.POST.get('is_free_trial') == '1'
    try:
        display_order = max(0, int(request.POST.get('display_order') or 0))
    except (TypeError, ValueError):
        display_order = 0

    if not name or not code:
        messages.error(request, 'Plan Name and Plan Code are required.')
        return redirect('superadmin_subscription_plans')
    if len(code) > 32:
        messages.error(request, 'Plan Code must be 32 characters or fewer.')
        return redirect('superadmin_subscription_plans')
    if SubscriptionPlan.objects.filter(Q(code__iexact=code) | Q(name__iexact=name)).exists():
        messages.error(request, f'A subscription plan with name "{name}" or code "{code}" already exists.')
        return redirect('superadmin_subscription_plans')

    plan = SubscriptionPlan.objects.create(
        name=name,
        code=code,
        is_free_trial=is_free_trial,
        display_order=display_order or (SubscriptionPlan.objects.count() + 1),
        is_active=True,
    )

    title = (request.POST.get('title') or '').strip()
    if title:
        try:
            price = max(0, int(request.POST.get('price') or 0))
        except (TypeError, ValueError):
            price = 0
        try:
            duration_days = max(1, int(request.POST.get('duration_days') or 30))
        except (TypeError, ValueError):
            duration_days = 30
        raw_features = request.POST.get('features') or ''
        features = [line.strip() for line in raw_features.splitlines() if line.strip()]
        accent = (request.POST.get('accent_theme') or 'secondary').strip()
        if accent not in dict(SubscriptionPlanDetails.ACCENT_THEME_CHOICES):
            accent = 'secondary'
        SubscriptionPlanDetails.objects.create(
            plan=plan,
            title=title,
            badge_text=(request.POST.get('badge_text') or name).strip(),
            badge_icon=(request.POST.get('badge_icon') or '').strip(),
            price=price,
            currency_symbol=(request.POST.get('currency_symbol') or '₹').strip() or '₹',
            billing_period_label=(request.POST.get('billing_period_label') or f'/ {duration_days} days').strip(),
            duration_days=duration_days,
            duration_label=(request.POST.get('duration_label') or f'{duration_days} Days').strip(),
            features=features,
            button_text=(request.POST.get('button_text') or '').strip(),
            button_icon=(request.POST.get('button_icon') or 'bi-bag-check').strip(),
            accent_theme=accent,
            is_popular=request.POST.get('is_popular') == '1',
        )
        messages.success(request, f'Subscription plan "{name}" and its portal details created successfully.')
    else:
        messages.success(request, f'Subscription plan "{name}" created. Add its Plan Details below to publish it on the portal.')
    return redirect('superadmin_subscription_plans')


@superadmin_session_required
@require_POST
def superadmin_save_subscription_plan_details(request, plan_id):
    """Create or update the OneToOne SubscriptionPlanDetails for a selected SubscriptionPlan."""
    plan = get_object_or_404(SubscriptionPlan, plan_id=plan_id)

    plan_name = (request.POST.get('plan_name') or plan.name).strip()
    title = (request.POST.get('title') or '').strip()
    badge_text = (request.POST.get('badge_text') or '').strip()
    badge_icon = (request.POST.get('badge_icon') or '').strip()
    currency_symbol = (request.POST.get('currency_symbol') or '₹').strip() or '₹'
    billing_period_label = (request.POST.get('billing_period_label') or '').strip()
    duration_label = (request.POST.get('duration_label') or '').strip()
    button_text = (request.POST.get('button_text') or '').strip()
    button_icon = (request.POST.get('button_icon') or 'bi-bag-check').strip()
    accent_theme = (request.POST.get('accent_theme') or 'secondary').strip()
    is_popular = request.POST.get('is_popular') == '1'
    is_free_trial = request.POST.get('is_free_trial') == '1'

    try:
        price = max(0, int(request.POST.get('price') or 0))
    except (TypeError, ValueError):
        price = 0
    try:
        duration_days = max(1, int(request.POST.get('duration_days') or 30))
    except (TypeError, ValueError):
        duration_days = 30
    try:
        display_order = max(0, int(request.POST.get('display_order') or plan.display_order))
    except (TypeError, ValueError):
        display_order = plan.display_order

    if not title:
        messages.error(request, 'Display Title is required for Subscription Plan Details.')
        return redirect('superadmin_subscription_plans')
    if accent_theme not in dict(SubscriptionPlanDetails.ACCENT_THEME_CHOICES):
        accent_theme = 'secondary'

    raw_features = request.POST.get('features') or ''
    features = [line.strip() for line in raw_features.splitlines() if line.strip()]

    if plan_name and not SubscriptionPlan.objects.filter(name__iexact=plan_name).exclude(plan_id=plan.plan_id).exists():
        plan.name = plan_name
    plan.display_order = display_order
    plan.is_free_trial = is_free_trial
    plan.save(update_fields=['name', 'display_order', 'is_free_trial', 'updated_at'])

    SubscriptionPlanDetails.objects.update_or_create(
        plan=plan,
        defaults={
            'title': title,
            'badge_text': badge_text or plan.name,
            'badge_icon': badge_icon,
            'price': price,
            'currency_symbol': currency_symbol,
            'billing_period_label': billing_period_label or f'/ {duration_days} days',
            'duration_days': duration_days,
            'duration_label': duration_label or f'{duration_days} Days',
            'features': features,
            'button_text': button_text,
            'button_icon': button_icon or 'bi-bag-check',
            'accent_theme': accent_theme,
            'is_popular': is_popular,
        },
    )
    messages.success(request, f'Saved dynamic portal details for "{plan.name}" ({title} — {currency_symbol}{price:,}).')
    return redirect('superadmin_subscription_plans')


@superadmin_session_required
@require_POST
def superadmin_toggle_subscription_plan(request, plan_id):
    """Activate or deactivate a SubscriptionPlan on the public portal."""
    plan = get_object_or_404(SubscriptionPlan, plan_id=plan_id)
    plan.is_active = not plan.is_active
    plan.save(update_fields=['is_active', 'updated_at'])
    state = 'activated' if plan.is_active else 'hidden'
    messages.success(request, f'Subscription plan "{plan.name}" has been {state} on the public portal.')
    return redirect('superadmin_subscription_plans')
