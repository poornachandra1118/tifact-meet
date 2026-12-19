# Generated manually to seed initial SubscriptionPlan & SubscriptionPlanDetails records.

from django.db import migrations


DEFAULT_PLANS = [
    {
        'code': 'free_trial',
        'name': 'Free Trial Subscription',
        'is_free_trial': True,
        'display_order': 1,
        'details': {
            'title': 'Free Trial Subscription',
            'badge_text': 'Free Trial • One-Time',
            'badge_icon': 'bi-gift-fill',
            'price': 0,
            'currency_symbol': '₹',
            'billing_period_label': '/ 14 days',
            'duration_days': 14,
            'duration_label': '14 Days',
            'features': [
                'All Regular Paid Subscription Features',
                'Valid for 14 Days from Approval Date',
                'One-Time Only (Before Paid Subscription)',
                'Live WebRTC, Exams & AI Assistance',
            ],
            'button_text': 'Free Trial Subscription',
            'button_icon': 'bi-ticket-perforated-fill',
            'accent_theme': 'success',
            'is_popular': False,
        },
    },
    {
        'code': 'monthly',
        'name': 'Plan 1',
        'is_free_trial': False,
        'display_order': 2,
        'details': {
            'title': 'Monthly Plan',
            'badge_text': 'Plan 1',
            'badge_icon': '',
            'price': 1999,
            'currency_symbol': '₹',
            'billing_period_label': '/ month',
            'duration_days': 30,
            'duration_label': '30 Days',
            'features': [
                'Dedicated Institute Admin Panel',
                'Unlimited Batches, Trainers & Students',
                'Live WebRTC Video, Audio & Screen Share',
                'Automated Attendance & Batch Analytics',
            ],
            'button_text': 'Subscribe Monthly (₹1,999)',
            'button_icon': 'bi-bag-check',
            'accent_theme': 'secondary',
            'is_popular': False,
        },
    },
    {
        'code': 'six_month',
        'name': 'Plan 2',
        'is_free_trial': False,
        'display_order': 3,
        'details': {
            'title': '6-Month Plan',
            'badge_text': 'Plan 2 • Most Popular',
            'badge_icon': '',
            'price': 5999,
            'currency_symbol': '₹',
            'billing_period_label': '/ 6 months',
            'duration_days': 180,
            'duration_label': '180 Days',
            'features': [
                'Everything in Monthly Plan',
                'Save 50% compared to monthly billing',
                'Batch Time-Window Controls & Auto-Expiry',
                'Assignments, Grading & Reports',
            ],
            'button_text': 'Subscribe 6 Months (₹5,999)',
            'button_icon': 'bi-lightning-charge-fill',
            'accent_theme': 'primary',
            'is_popular': True,
        },
    },
    {
        'code': 'yearly',
        'name': 'Plan 3',
        'is_free_trial': False,
        'display_order': 4,
        'details': {
            'title': 'Yearly Plan',
            'badge_text': 'Plan 3 • Best Value',
            'badge_icon': '',
            'price': 11999,
            'currency_symbol': '₹',
            'billing_period_label': '/ year',
            'duration_days': 365,
            'duration_label': '365 Days',
            'features': [
                'Full Year Uninterrupted Access',
                'Priority Institute Onboarding',
                'Complete Batch-Wise Records & Attendance',
                'Dedicated Admin, Trainer & Student Portals',
            ],
            'button_text': 'Subscribe Yearly (₹11,999)',
            'button_icon': 'bi-award-fill',
            'accent_theme': 'purple',
            'is_popular': False,
        },
    },
]


def seed_subscription_plans(apps, schema_editor):
    SubscriptionPlan = apps.get_model('admin_meet', 'SubscriptionPlan')
    SubscriptionPlanDetails = apps.get_model('admin_meet', 'SubscriptionPlanDetails')

    for entry in DEFAULT_PLANS:
        plan, _ = SubscriptionPlan.objects.get_or_create(
            code=entry['code'],
            defaults={
                'name': entry['name'],
                'is_free_trial': entry['is_free_trial'],
                'display_order': entry['display_order'],
                'is_active': True,
            },
        )
        SubscriptionPlanDetails.objects.get_or_create(
            plan=plan,
            defaults=entry['details'],
        )


def unseed_subscription_plans(apps, schema_editor):
    SubscriptionPlan = apps.get_model('admin_meet', 'SubscriptionPlan')
    SubscriptionPlan.objects.filter(
        code__in=[entry['code'] for entry in DEFAULT_PLANS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('admin_meet', '0019_subscriptionplan_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_subscription_plans, unseed_subscription_plans),
    ]
