"""
Subscription lifecycle & cascading activation/deactivation utilities.

Rules enforced:
1. When an Institute Admin's subscription (including 14-day Free Trial) period ends
   (today > subscription_end_date), automatically set AdminProfile.is_active = False
   and AdminProfile.subscription_status = 'expired'.
2. Whenever an Institute Admin is inactive (is_active = False), automatically
   deactivate all Trainers and Students belonging to that Admin so their credentials
   cannot be used to sign in or join live classes.
3. Trainers and Students under an inactive Admin remain deactivated until the
   Admin is reactivated (and their subscription is active again).
4. When the Super Admin activates / approves a Free Trial or paid plan, automatically
   record the approval date, calculate the exact validity period (14 days for Free Trial),
   set status = 'active', reactivate all Trainers and Students under that Admin, and
   approve pending activation/reactivation tickets for that Admin.
"""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from admin_meet.models import (
    AdminProfile,
    SubscriptionReactivationRequest,
    get_subscription_plan_catalog_from_db,
)
from branch.models import Employee
from student.models import StudentProfile
from trainer.models import TrainerProfile


def deactivate_admin_cascade(admin_profile: AdminProfile, expired: bool = False) -> dict:
    """Deactivate an Institute Admin and cascade deactivation to all their Trainers & Students."""
    new_status = 'expired' if (expired or admin_profile.is_subscription_expired) else 'deactivated'
    if admin_profile.is_active or admin_profile.subscription_status != new_status:
        admin_profile.is_active = False
        admin_profile.subscription_status = new_status
        admin_profile.save(update_fields=['is_active', 'subscription_status'])

    trainers_updated = (
        TrainerProfile.objects.filter(created_by_admin=admin_profile)
        .exclude(is_active=False, trainer_status='inactive')
        .update(is_active=False, trainer_status='inactive')
    )
    students_updated = (
        StudentProfile.objects.filter(created_by_admin=admin_profile, is_active=True)
        .update(is_active=False)
    )
    employees_updated = (
        Employee.objects.filter(created_by_admin=admin_profile, is_active=True)
        .update(is_active=False)
    )
    return {
        'trainers_deactivated': trainers_updated,
        'students_deactivated': students_updated,
        'employees_deactivated': employees_updated,
    }


def activate_admin_cascade(
    admin_profile: AdminProfile,
    plan_code: str | None = None,
    renew_mode: str = 'renew',
) -> dict:
    """
    Activate an Institute Admin (approving Free Trial or renewing a paid plan if expired/requested)
    and cascade reactivation to all Trainers & Students belonging to that Admin.
    """
    today = timezone.localdate()
    now = timezone.now()
    needs_renewal = bool(plan_code) or admin_profile.is_subscription_expired

    if needs_renewal:
        plan_catalog = get_subscription_plan_catalog_from_db()
        target_plan = plan_code if plan_code in plan_catalog else admin_profile.subscription_plan
        if target_plan not in plan_catalog:
            target_plan = 'monthly' if 'monthly' in plan_catalog else next(iter(plan_catalog.keys()))
        plan_info = plan_catalog[target_plan]

        if (
            renew_mode == 'extend'
            and target_plan != 'free_trial'
            and admin_profile.subscription_end_date
            and admin_profile.subscription_end_date >= today
        ):
            base_date = admin_profile.subscription_end_date
            if not admin_profile.subscription_start_date:
                admin_profile.subscription_start_date = today
        else:
            base_date = today
            admin_profile.subscription_start_date = today

        admin_profile.subscription_plan = target_plan
        admin_profile.subscription_price = plan_info['price']
        admin_profile.subscription_end_date = base_date + timedelta(days=plan_info['duration_days'])

        if target_plan == 'free_trial':
            admin_profile.trial_approved_at = now
            admin_profile.has_used_free_trial = True

    admin_profile.is_active = True
    admin_profile.subscription_status = 'active'
    admin_profile.save()

    trainers_updated = TrainerProfile.objects.filter(created_by_admin=admin_profile).update(
        is_active=True,
        trainer_status='active',
    )
    students_updated = StudentProfile.objects.filter(created_by_admin=admin_profile).update(
        is_active=True,
    )
    employees_updated = Employee.objects.filter(created_by_admin=admin_profile).update(
        is_active=True,
    )

    # Mark any pending reactivation / free-trial tickets for this admin as approved
    SubscriptionReactivationRequest.objects.filter(
        admin_profile=admin_profile,
        status='pending',
    ).update(status='approved', processed_at=now)

    return {
        'trainers_activated': trainers_updated,
        'students_activated': students_updated,
        'employees_activated': employees_updated,
    }


def enforce_expired_subscriptions() -> int:
    """
    Automatically deactivate and mark 'expired' any Institute Admin whose
    subscription_end_date (including 14-day Free Trial) has passed, and ensure
    all Trainers & Students under any inactive Admin remain deactivated.
    Returns the count of Admins newly transitioned from active -> inactive.
    """
    today = timezone.localdate()

    # 1. Flip is_active=False & subscription_status='expired' for any active Admin past end date
    newly_deactivated = AdminProfile.objects.filter(
        is_active=True,
        subscription_end_date__lt=today,
    ).update(is_active=False, subscription_status='expired')

    # Ensure already-inactive Admins whose period elapsed also reflect subscription_status='expired'
    AdminProfile.objects.filter(
        subscription_end_date__lt=today,
    ).exclude(subscription_status='expired').update(is_active=False, subscription_status='expired')

    # 2. Ensure ALL Trainers under any inactive or expired Admin are deactivated
    inactive_admin_filter = Q(created_by_admin__is_active=False) | Q(
        created_by_admin__subscription_end_date__lt=today
    )
    TrainerProfile.objects.filter(inactive_admin_filter).exclude(
        is_active=False,
        trainer_status='inactive',
    ).update(is_active=False, trainer_status='inactive')

    # 3. Ensure ALL Students under any inactive or expired Admin are deactivated
    StudentProfile.objects.filter(inactive_admin_filter, is_active=True).update(
        is_active=False,
    )

    # 4. Ensure ALL Employees under any inactive or expired Admin are deactivated
    Employee.objects.filter(inactive_admin_filter, is_active=True).update(
        is_active=False,
    )

    return newly_deactivated
