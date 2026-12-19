
import uuid

from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator

from trainer.models import TrainerProfile
from student.models import *

# ==========================================
#  COURSE CURRICULUM
# ==========================================

class CourseCurriculum(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('published', 'Published'),
        ('archived', 'Archived'),
    ]

    course_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    course_title = models.CharField(max_length=255)
    course_description = models.TextField(blank=True, null=True)
    course_duration = models.CharField(max_length=100, blank=True)
    course_thumbnail = models.ImageField(
        upload_to='courses/thumbnails/',
        blank=True,
        null=True
    )
    syllabus = models.FileField(
        upload_to='courses/syllabus/',
        blank=True,
        null=True
    )
    course_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='draft'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='courses'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.course_title

# ==========================================
#  BATCHES
# ==========================================

class Batch(models.Model):

    STATUS_CHOICES = [
        ('started_soon', 'Started Soon'),
        ('on_going', 'On Going'),
        ('completed', 'Completed'),
    ]

    DAYS_CHOICES = [
        ('daily', 'Daily (Mon-Sun)'),
        ('mon_fri', 'Mon - Fri'),
        ('mon_sat', 'Mon - Sat'),
        ('weekend', 'Weekends (Sat-Sun)'),
    ]

    batch_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    course = models.ForeignKey(
        CourseCurriculum,
        on_delete=models.PROTECT,
        related_name='batches'
    )

    trainer = models.ForeignKey(
            TrainerProfile,
            on_delete=models.PROTECT,
            related_name='assigned_batches'
        )

    batch_title = models.CharField(max_length=255)
    batch_descriptions = models.TextField(blank=True)

    students = models.ManyToManyField(
        StudentProfile,
        through='BatchEnrollment',
        related_name='enrolled_batches',
        blank=True
    )

    total_strength = models.PositiveIntegerField(default=0)

    start_time = models.TimeField(blank=True, null=True)
    end_time = models.TimeField(blank=True, null=True)
    batch_days = models.CharField(
        max_length=20,
        choices=DAYS_CHOICES,
        default='daily',
    )

    batch_timing = models.CharField(max_length=100, blank=True)

    total_batch_duration_in_sessions = models.PositiveIntegerField(default=0)

    room_name = models.CharField(max_length=100, blank=True)

    batch_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='started_soon'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='batches'
    )

    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='batches'
    )

    is_active = models.BooleanField(default=True)
    deactivation_reason = models.TextField(blank=True, default='')
    deactivated_at = models.DateTimeField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def format_timing_display(self):
        if self.start_time and self.end_time:
            days_label = dict(self.DAYS_CHOICES).get(self.batch_days, 'Daily')
            return f"{days_label} • {self.start_time.strftime('%I:%M %p')} - {self.end_time.strftime('%I:%M %p')}"
        return self.batch_timing or ''

    def save(self, *args, **kwargs):
        if self.start_time and self.end_time:
            self.batch_timing = self.format_timing_display()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.batch_title

# ==========================================
#   BATCH ENROLLMENT
# ==========================================

class BatchEnrollment(models.Model):

    STATUS_CHOICES = [
        ('active', 'Active'),
        ('completed', 'Completed'),
        ('dropped', 'Dropped'),
    ]

    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE
    )

    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE
    )

    enrolled_at = models.DateTimeField(auto_now_add=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='active'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='batch_enrollments'
    )

    def save(self, *args, **kwargs):
        if self.created_by_admin_id is None and self.batch_id and self.batch.created_by_admin_id:
            self.created_by_admin_id = self.batch.created_by_admin_id
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['batch', 'student'],
                name='unique_student_batch'
            )
        ]

    def __str__(self):
        return f"{self.student} - {self.batch}"



# ==========================================
#  ASSIGNMENTS
# ==========================================

class Assignment(models.Model):

    assignment_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        related_name='assignments'
    )

    question = models.TextField()

    assignment_title = models.CharField(max_length=255)

    total_marks = models.PositiveIntegerField(
        validators=[MinValueValidator(1)]
    )

    due_date = models.DateTimeField()

    allow_resubmission = models.BooleanField(default=False)

    max_attempts = models.PositiveIntegerField(default=1)

    attachment_file = models.FileField(
        upload_to='assignments/',
        blank=True,
        null=True
    )

    is_published = models.BooleanField(default=False)

    created_by = models.ForeignKey(
        TrainerProfile,
        on_delete=models.PROTECT,
        related_name='created_assignments'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assignments'
    )

    posted_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.created_by_admin_id is None:
            if self.batch_id and self.batch.created_by_admin_id:
                self.created_by_admin_id = self.batch.created_by_admin_id
            elif self.created_by_id and self.created_by.created_by_admin_id:
                self.created_by_admin_id = self.created_by.created_by_admin_id
        super().save(*args, **kwargs)

    def __str__(self):
        return self.assignment_title


# ==========================================
#  ASSIGNMENT SUBMISSIONS
# ==========================================

class AssignmentSubmission(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('submitted', 'Submitted'),
        ('evaluated', 'Evaluated'),
        ('rejected', 'Rejected'),
    ]

    submission_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    assignment = models.ForeignKey(
        Assignment,
        on_delete=models.CASCADE,
        related_name='submissions'
    )

    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name='submissions'
    )

    task_file = models.FileField(
        upload_to='assignment_submissions/',
        blank=True,
        null=True
    )

    task_github_link = models.URLField(blank=True)

    prev_all_files = models.JSONField(default=list, blank=True)

    submission_text = models.TextField(blank=True)

    submitted_at = models.DateTimeField(auto_now_add=True)

    attempt_number = models.PositiveIntegerField(default=1)

    marks_obtained = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        blank=True,
        null=True
    )

    grade = models.CharField(max_length=20, blank=True)

    graded_at = models.DateTimeField(blank=True, null=True)

    feedback = models.TextField(blank=True)

    submitted_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assignment_submissions'
    )

    def save(self, *args, **kwargs):
        if self.created_by_admin_id is None and self.assignment_id:
            self.created_by_admin_id = self.assignment.created_by_admin_id or (
                self.assignment.batch.created_by_admin_id if self.assignment.batch_id else None
            )
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['assignment', 'student', 'attempt_number'],
                name='unique_assignment_student_attempt'
            )
        ]
        ordering = ['-submitted_at']

    def __str__(self):
        return f"{self.student} - {self.assignment} - Attempt {self.attempt_number}"


# ==========================================
#  ATTENDANCE
# ==========================================

class Attendance(models.Model):

    STATUS_CHOICES = [
        ('present', 'Present'),
        ('absent', 'Absent'),
        ('late', 'Late'),
        ('partial', 'Partial'),
    ]

    attendance_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    live_class = models.ForeignKey(
        'LiveClass',
        on_delete=models.CASCADE,
        related_name='attendance_records'
    )

    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name='attendance_records'
    )

    join_date_time = models.DateTimeField(
        blank=True,
        null=True
    )

    leave_date_time = models.DateTimeField(
        blank=True,
        null=True
    )

    total_attended_minutes = models.PositiveIntegerField(default=0)

    attendance_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[
            MinValueValidator(0),
            MaxValueValidator(100)
        ]
    )

    attendance_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='absent'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='attendance_records'
    )

    def save(self, *args, **kwargs):
        if self.created_by_admin_id is None and self.live_class_id:
            self.created_by_admin_id = self.live_class.created_by_admin_id or (
                self.live_class.batch.created_by_admin_id if self.live_class.batch_id else None
            )
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['live_class', 'student'],
                name='unique_class_student_attendance'
            )
        ]

    def __str__(self):
        return f"{self.student} - {self.live_class}"



# ==========================================
#   LIVE CLASS DETAILS
# ==========================================

class LiveClass(models.Model):

    STATUS_CHOICES = [
        ('scheduled', 'Scheduled'),
        ('active', 'Active'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    class_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        related_name='live_classes'
    )

    session_title = models.CharField(max_length=255)
    session_description = models.TextField(blank=True)

    meeting_id = models.CharField(max_length=255, blank=True)
    meeting_link = models.URLField(blank=True)
    meeting_password = models.CharField(max_length=255, blank=True)

    scheduled_date = models.DateField()
    starting_time = models.TimeField()
    ending_time = models.TimeField()

    actual_start_time = models.DateTimeField(
        blank=True,
        null=True
    )

    actual_end_time = models.DateTimeField(
        blank=True,
        null=True
    )

    recording_url = models.URLField(blank=True)

    created_by = models.ForeignKey(
        TrainerProfile,
        on_delete=models.PROTECT,
        related_name='created_live_classes'
    )

    created_by_admin = models.ForeignKey(
        'AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='live_classes'
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='scheduled'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.created_by_admin_id is None:
            if self.batch_id and self.batch.created_by_admin_id:
                self.created_by_admin_id = self.batch.created_by_admin_id
            elif self.created_by_id and self.created_by.created_by_admin_id:
                self.created_by_admin_id = self.created_by.created_by_admin_id
        super().save(*args, **kwargs)

    def __str__(self):
        return self.session_title


# ==========================================
#   SUBSCRIPTION PLANS & REQUESTS
# ==========================================

SUBSCRIPTION_PLAN_CATALOG = {
    'free_trial': {
        'code': 'free_trial',
        'plan_name': 'Free Trial Subscription',
        'name': 'Free Trial Subscription',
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
        'is_free_trial': True,
        'is_popular': False,
        'display_order': 1,
    },
    'monthly': {
        'code': 'monthly',
        'plan_name': 'Plan 1',
        'name': 'Monthly Plan',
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
        'is_free_trial': False,
        'is_popular': False,
        'display_order': 2,
    },
    'six_month': {
        'code': 'six_month',
        'plan_name': 'Plan 2',
        'name': '6-Month Plan',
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
        'is_free_trial': False,
        'is_popular': True,
        'display_order': 3,
    },
    'yearly': {
        'code': 'yearly',
        'plan_name': 'Plan 3',
        'name': 'Yearly Plan',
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
        'is_free_trial': False,
        'is_popular': False,
        'display_order': 4,
    },
}

SUBSCRIPTION_PLAN_CHOICES = [
    ('free_trial', 'Free Trial — ₹0 (14 Days)'),
    ('monthly', 'Monthly — ₹1,999'),
    ('six_month', '6 Months — ₹5,999'),
    ('yearly', 'Yearly — ₹11,999'),
]

PAID_SUBSCRIPTION_PLAN_CODES = ('monthly', 'six_month', 'yearly')


class SubscriptionPlan(models.Model):
    """Master subscription plan catalog (Free Trial Subscription, Plan 1, Plan 2, Plan 3, etc.)."""

    plan_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    code = models.CharField(
        max_length=32,
        unique=True,
        db_index=True,
        help_text='Unique plan code (e.g., free_trial, monthly, six_month, yearly).',
    )
    name = models.CharField(
        max_length=120,
        unique=True,
        help_text='Plan slot name (e.g., Free Trial Subscription, Plan 1, Plan 2, Plan 3).',
    )
    is_free_trial = models.BooleanField(default=False)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['display_order', 'created_at']
        verbose_name = 'Subscription Plan'
        verbose_name_plural = 'Subscription Plans'

    def __str__(self):
        return f"{self.name} ({self.code})"


class SubscriptionPlanDetails(models.Model):
    """Dynamic portal & billing details linked 1-to-1 with a SubscriptionPlan."""

    ACCENT_THEME_CHOICES = [
        ('success', 'Green (Free Trial)'),
        ('secondary', 'Neutral (Standard)'),
        ('primary', 'Blue (Most Popular)'),
        ('purple', 'Purple (Best Value)'),
    ]

    detail_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    plan = models.OneToOneField(
        SubscriptionPlan,
        on_delete=models.CASCADE,
        related_name='details',
    )
    title = models.CharField(
        max_length=150,
        help_text='Display title on the portal card (e.g., Monthly Plan, 6-Month Plan, Yearly Plan).',
    )
    badge_text = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text='Top badge label (e.g., Plan 2 • Most Popular, Free Trial • One-Time).',
    )
    badge_icon = models.CharField(
        max_length=60,
        blank=True,
        default='',
        help_text='Optional Bootstrap icon class for the badge (e.g., bi-gift-fill).',
    )
    price = models.PositiveIntegerField(default=0)
    currency_symbol = models.CharField(max_length=8, default='₹')
    billing_period_label = models.CharField(
        max_length=50,
        default='/ month',
        help_text='Text shown beside price (e.g., / 14 days, / month, / 6 months, / year).',
    )
    duration_days = models.PositiveIntegerField(default=30)
    duration_label = models.CharField(
        max_length=60,
        blank=True,
        default='',
        help_text='Duration pill text (e.g., 14 Days, 30 Days, 180 Days, 365 Days).',
    )
    features = models.JSONField(
        default=list,
        blank=True,
        help_text='List of feature bullet strings displayed on the subscription card.',
    )
    button_text = models.CharField(
        max_length=120,
        blank=True,
        default='',
        help_text='CTA button label (e.g., Subscribe Monthly (₹1,999)).',
    )
    button_icon = models.CharField(
        max_length=60,
        blank=True,
        default='bi-bag-check',
        help_text='Bootstrap icon class for CTA button (e.g., bi-bag-check, bi-lightning-charge-fill).',
    )
    accent_theme = models.CharField(
        max_length=20,
        choices=ACCENT_THEME_CHOICES,
        default='secondary',
    )
    is_popular = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['plan__display_order', 'created_at']
        verbose_name = 'Subscription Plan Detail'
        verbose_name_plural = 'Subscription Plan Details'

    @property
    def formatted_price(self):
        return f"{self.currency_symbol}{self.price:,}"

    @property
    def effective_duration_label(self):
        return (self.duration_label or '').strip() or f"{self.duration_days} Days"

    @property
    def effective_button_text(self):
        if (self.button_text or '').strip():
            return self.button_text.strip()
        if self.plan.is_free_trial:
            return self.title
        return f"Subscribe {self.title} ({self.formatted_price})"

    @property
    def modal_label(self):
        if self.plan.is_free_trial:
            return f"{self.title} — {self.formatted_price} ({self.effective_duration_label})"
        return f"{self.title} — {self.formatted_price}"

    @property
    def select_option_label(self):
        return f"{self.title} — {self.formatted_price} ({self.effective_duration_label})"

    @property
    def features_text(self):
        return '\n'.join(str(item) for item in (self.features or []) if str(item).strip())

    def to_plan_dict(self):
        return {
            'plan_id': str(self.plan.plan_id),
            'detail_id': str(self.detail_id),
            'code': self.plan.code,
            'plan_name': self.plan.name,
            'name': self.title,
            'title': self.title,
            'badge_text': self.badge_text or self.plan.name,
            'badge_icon': self.badge_icon,
            'price': self.price,
            'currency_symbol': self.currency_symbol,
            'formatted_price': self.formatted_price,
            'billing_period_label': self.billing_period_label,
            'duration_days': self.duration_days,
            'duration_label': self.effective_duration_label,
            'features': list(self.features or []),
            'features_text': self.features_text,
            'button_text': self.effective_button_text,
            'button_icon': self.button_icon or 'bi-bag-check',
            'accent_theme': self.accent_theme,
            'is_free_trial': self.plan.is_free_trial,
            'is_popular': self.is_popular,
            'display_order': self.plan.display_order,
            'is_active': self.plan.is_active,
            'modal_label': self.modal_label,
            'select_option_label': self.select_option_label,
        }

    def __str__(self):
        return f"{self.plan.name} — {self.title} ({self.formatted_price})"


def _fallback_plan_dict(code: str, raw: dict) -> dict:
    currency = raw.get('currency_symbol', '₹')
    price = int(raw.get('price', 0))
    formatted_price = f"{currency}{price:,}"
    duration_days = int(raw.get('duration_days', 30))
    duration_label = raw.get('duration_label') or f"{duration_days} Days"
    title = raw.get('title') or raw.get('name') or code
    is_ft = bool(raw.get('is_free_trial', code == 'free_trial'))
    features = list(raw.get('features') or [])
    return {
        'plan_id': '',
        'detail_id': '',
        'code': code,
        'plan_name': raw.get('plan_name') or title,
        'name': title,
        'title': title,
        'badge_text': raw.get('badge_text') or raw.get('plan_name') or title,
        'badge_icon': raw.get('badge_icon', ''),
        'price': price,
        'currency_symbol': currency,
        'formatted_price': formatted_price,
        'billing_period_label': raw.get('billing_period_label', f'/ {duration_days} days'),
        'duration_days': duration_days,
        'duration_label': duration_label,
        'features': features,
        'features_text': '\n'.join(features),
        'button_text': raw.get('button_text') or (title if is_ft else f"Subscribe {title} ({formatted_price})"),
        'button_icon': raw.get('button_icon') or 'bi-bag-check',
        'accent_theme': raw.get('accent_theme') or ('success' if is_ft else 'secondary'),
        'is_free_trial': is_ft,
        'is_popular': bool(raw.get('is_popular', False)),
        'display_order': int(raw.get('display_order', 0)),
        'is_active': True,
        'modal_label': f"{title} — {formatted_price} ({duration_label})" if is_ft else f"{title} — {formatted_price}",
        'select_option_label': f"{title} — {formatted_price} ({duration_label})",
    }


def ensure_default_subscription_plans() -> None:
    """Seed the 4 default plans + OneToOne details if the SubscriptionPlan table is empty."""
    from django.db.utils import OperationalError, ProgrammingError
    try:
        if SubscriptionPlan.objects.exists():
            return
        for code, cfg in SUBSCRIPTION_PLAN_CATALOG.items():
            plan_obj, _ = SubscriptionPlan.objects.get_or_create(
                code=code,
                defaults={
                    'name': cfg['plan_name'],
                    'is_free_trial': cfg['is_free_trial'],
                    'display_order': cfg['display_order'],
                    'is_active': True,
                },
            )
            SubscriptionPlanDetails.objects.get_or_create(
                plan=plan_obj,
                defaults={
                    'title': cfg['title'],
                    'badge_text': cfg['badge_text'],
                    'badge_icon': cfg['badge_icon'],
                    'price': cfg['price'],
                    'currency_symbol': cfg['currency_symbol'],
                    'billing_period_label': cfg['billing_period_label'],
                    'duration_days': cfg['duration_days'],
                    'duration_label': cfg['duration_label'],
                    'features': list(cfg['features']),
                    'button_text': cfg['button_text'],
                    'button_icon': cfg['button_icon'],
                    'accent_theme': cfg['accent_theme'],
                    'is_popular': cfg['is_popular'],
                },
            )
    except (OperationalError, ProgrammingError):
        return


def get_subscription_plans_from_db(paid_only: bool = False, include_inactive: bool = False) -> list:
    """Fetch dynamic subscription plans + OneToOne details from DB (ordered by display_order)."""
    from django.db.utils import OperationalError, ProgrammingError
    try:
        ensure_default_subscription_plans()
        qs = (
            SubscriptionPlanDetails.objects.select_related('plan')
            .only(
                'detail_id', 'title', 'badge_text', 'badge_icon', 'price',
                'currency_symbol', 'billing_period_label', 'duration_days',
                'duration_label', 'features', 'button_text', 'button_icon',
                'accent_theme', 'is_popular',
                'plan__plan_id', 'plan__code', 'plan__name', 'plan__is_free_trial',
                'plan__display_order', 'plan__is_active',
            )
            .order_by('plan__display_order', 'plan__created_at')
        )
        if not include_inactive:
            qs = qs.filter(plan__is_active=True)
        if paid_only:
            qs = qs.filter(plan__is_free_trial=False)
        rows = [d.to_plan_dict() for d in qs]
        if rows:
            return rows
    except (OperationalError, ProgrammingError):
        pass

    fallback = [
        _fallback_plan_dict(code, cfg)
        for code, cfg in SUBSCRIPTION_PLAN_CATALOG.items()
        if (not paid_only or not cfg.get('is_free_trial'))
    ]
    return sorted(fallback, key=lambda x: x['display_order'])


def get_subscription_plan_catalog_from_db(include_inactive: bool = True) -> dict:
    """Return {plan_code: plan_dict} loaded dynamically from SubscriptionPlanDetails."""
    plans = get_subscription_plans_from_db(paid_only=False, include_inactive=include_inactive)
    return {p['code']: p for p in plans}


def get_subscription_plan_info(plan_code: str, fallback_code: str = 'monthly') -> dict:
    """Resolve a single plan's live details from DB with safe fallback."""
    catalog = get_subscription_plan_catalog_from_db(include_inactive=True)
    if plan_code in catalog:
        return catalog[plan_code]
    if fallback_code in catalog:
        return catalog[fallback_code]
    return next(iter(catalog.values()))


def get_paid_subscription_plans():
    return get_subscription_plans_from_db(paid_only=True, include_inactive=False)


def get_paid_subscription_plan_codes() -> tuple:
    codes = tuple(p['code'] for p in get_subscription_plans_from_db(paid_only=True, include_inactive=True))
    return codes or PAID_SUBSCRIPTION_PLAN_CODES

SUBSCRIPTION_STATUS_CHOICES = [
    ('pending_approval', 'Pending Approval'),
    ('active', 'Active'),
    ('expired', 'Expired'),
    ('deactivated', 'Deactivated'),
]


def _generate_ticket_number(prefix: str) -> str:
    from django.utils import timezone
    stamp = timezone.localdate().strftime('%Y%m%d')
    suffix = uuid.uuid4().hex[:6].upper()
    return f'{prefix}-{stamp}-{suffix}'


class SubscriptionRequest(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Pending Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    request_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    ticket_number = models.CharField(max_length=32, blank=True, default='')
    subscriber_name = models.CharField(max_length=255)
    mobile = models.CharField(max_length=20)
    email = models.EmailField()
    location = models.CharField(max_length=255)
    purpose = models.CharField(max_length=255)
    message = models.TextField(blank=True)
    subscription_type = models.CharField(
        max_length=32,
        choices=SUBSCRIPTION_PLAN_CHOICES,
        default='monthly',
    )
    plan_price = models.PositiveIntegerField(default=1999)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
    )
    approved_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_free_trial(self):
        return self.subscription_type == 'free_trial'

    def save(self, *args, **kwargs):
        plan_info = get_subscription_plan_catalog_from_db().get(self.subscription_type)
        if plan_info:
            self.plan_price = plan_info['price']
        if not self.ticket_number:
            prefix = 'FT' if self.subscription_type == 'free_trial' else 'SUB'
            self.ticket_number = _generate_ticket_number(prefix)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.ticket_number or 'SUB'}] {self.subscriber_name} ({self.get_subscription_type_display()})"


# ==========================================
#   SUPER ADMIN PROFILE (Session Auth)
# ==========================================

class SuperAdminProfile(models.Model):

    superadmin_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    full_name = models.CharField(max_length=255)
    username = models.CharField(max_length=150, unique=True)
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.full_name


# ==========================================
#   INSTITUTE ADMIN PROFILE (Session Auth)
# ==========================================

class AdminProfile(models.Model):

    admin_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    admin_fullname = models.CharField(max_length=255)
    institute_name = models.CharField(max_length=255, blank=True, default='')
    institute_logo = models.ImageField(
        upload_to='institutes/logos/',
        blank=True,
        null=True,
    )
    admin_username = models.CharField(max_length=150, unique=True)
    admin_email = models.EmailField(unique=True)
    admin_mobile = models.CharField(max_length=20, blank=True)
    location = models.CharField(max_length=255, blank=True)
    admin_password = models.CharField(max_length=255)
    encrypted_password = models.TextField(blank=True, default='')

    subscription_plan = models.CharField(
        max_length=32,
        choices=SUBSCRIPTION_PLAN_CHOICES,
        default='monthly',
    )
    subscription_price = models.PositiveIntegerField(default=1999)
    subscription_start_date = models.DateField(blank=True, null=True)
    subscription_end_date = models.DateField(blank=True, null=True)
    subscription_status = models.CharField(
        max_length=24,
        choices=SUBSCRIPTION_STATUS_CHOICES,
        default='active',
    )
    trial_approved_at = models.DateTimeField(blank=True, null=True)
    has_used_free_trial = models.BooleanField(default=False)
    subscription_request = models.OneToOneField(
        SubscriptionRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_admin',
    )

    is_active = models.BooleanField(default=True)
    active_session_token = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def display_institute_name(self):
        return (self.institute_name or '').strip() or self.admin_fullname or 'Institute'

    @property
    def decrypted_password(self):
        """Return the Super Admin reference password (decrypted from Fernet vault), or '' if not recorded."""
        from admin_meet.session_auth import decrypt_admin_password
        return decrypt_admin_password(self.encrypted_password)

    def set_password(self, raw_password: str):
        """Update both the PBKDF2 auth hash and the Fernet-encrypted Super Admin reference copy."""
        from admin_meet.session_auth import encrypt_admin_password, hash_password
        self.admin_password = hash_password(raw_password)
        self.encrypted_password = encrypt_admin_password(raw_password)

    @property
    def is_free_trial(self):
        return self.subscription_plan == 'free_trial'

    @property
    def has_paid_subscription(self):
        return self.subscription_plan in get_paid_subscription_plan_codes()

    @property
    def is_eligible_for_free_trial(self):
        """Free Trial is strictly one-time only and only before any paid subscription."""
        if self.has_used_free_trial or self.subscription_plan == 'free_trial':
            return False
        if self.subscription_plan in get_paid_subscription_plan_codes():
            return False
        return True

    @property
    def is_subscription_expired(self):
        from django.utils import timezone
        if not self.subscription_end_date:
            return False
        return timezone.localdate() > self.subscription_end_date

    @property
    def days_remaining(self):
        from django.utils import timezone
        if not self.subscription_end_date:
            return None
        return (self.subscription_end_date - timezone.localdate()).days

    @property
    def effective_subscription_status(self):
        if self.is_subscription_expired:
            return 'expired'
        if self.subscription_status == 'pending_approval':
            return 'pending_approval'
        if not self.is_active:
            return 'deactivated'
        return 'active'

    @property
    def effective_subscription_status_display(self):
        return dict(SUBSCRIPTION_STATUS_CHOICES).get(self.effective_subscription_status, 'Active')

    def save(self, *args, **kwargs):
        from datetime import timedelta
        from django.utils import timezone
        plan_info = get_subscription_plan_catalog_from_db().get(self.subscription_plan)
        if plan_info:
            self.subscription_price = plan_info['price']
            if not self.subscription_start_date:
                self.subscription_start_date = timezone.localdate()
            if not self.subscription_end_date:
                self.subscription_end_date = self.subscription_start_date + timedelta(days=plan_info['duration_days'])

        if self.subscription_plan == 'free_trial' and self.is_active and not self.is_subscription_expired:
            self.has_used_free_trial = True
            if not self.trial_approved_at:
                self.trial_approved_at = timezone.now()

        # Automatically deactivate and mark Expired when subscription period has completed
        if self.subscription_end_date and timezone.localdate() > self.subscription_end_date:
            self.is_active = False
            self.subscription_status = 'expired'
            if kwargs.get('update_fields') is not None:
                uf = set(kwargs['update_fields'])
                uf.update(['is_active', 'subscription_status'])
                kwargs['update_fields'] = list(uf)
        elif not self.is_active:
            if self.subscription_status not in ('pending_approval', 'expired'):
                self.subscription_status = 'deactivated'
        else:
            self.subscription_status = 'active'

        super().save(*args, **kwargs)

        # Cascade deactivation to all Trainers & Students whenever Admin is inactive
        if not self.is_active:
            self.trainers.exclude(is_active=False, trainer_status='inactive').update(
                is_active=False,
                trainer_status='inactive',
            )
            self.students.filter(is_active=True).update(is_active=False)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['admin_mobile'],
                condition=~models.Q(admin_mobile=''),
                name='unique_non_empty_admin_mobile',
            )
        ]

    def __str__(self):
        return self.admin_fullname


# ==========================================
#   SUBSCRIPTION REACTIVATION / TRIAL TICKET
# ==========================================

class SubscriptionReactivationRequest(models.Model):

    STATUS_CHOICES = [
        ('pending', 'Pending Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]

    reactivation_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    ticket_number = models.CharField(max_length=32, blank=True, default='')
    admin_profile = models.ForeignKey(
        AdminProfile,
        on_delete=models.CASCADE,
        related_name='reactivation_requests'
    )
    requested_plan = models.CharField(
        max_length=32,
        choices=SUBSCRIPTION_PLAN_CHOICES,
        default='monthly',
    )
    plan_price = models.PositiveIntegerField(default=1999)
    mobile = models.CharField(max_length=20, blank=True)
    message = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(blank=True, null=True)

    @property
    def is_free_trial(self):
        return self.requested_plan == 'free_trial'

    def save(self, *args, **kwargs):
        plan_info = get_subscription_plan_catalog_from_db().get(self.requested_plan)
        if plan_info:
            self.plan_price = plan_info['price']
        if not self.ticket_number:
            prefix = 'FT' if self.requested_plan == 'free_trial' else 'TKT'
            self.ticket_number = _generate_ticket_number(prefix)
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.ticket_number or 'TKT'}] {self.admin_profile.admin_fullname} ({self.get_requested_plan_display()})"


# ==========================================
#   EXAMINATION: SUBCOURSES, TOPICS & MCQs
# ==========================================

class SubCourse(models.Model):
    subcourse_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    course = models.ForeignKey(
        CourseCurriculum,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subcourses',
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by_admin = models.ForeignKey(
        AdminProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subcourses',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Subject(models.Model):
    subject_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    course = models.ForeignKey(
        CourseCurriculum,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subjects',
    )
    subcourse = models.ForeignKey(
        SubCourse,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subjects',
    )
    name = models.CharField(max_length=180)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by_admin = models.ForeignKey(
        AdminProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subjects',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Topic(models.Model):
    topic_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    subcourse = models.ForeignKey(
        SubCourse,
        on_delete=models.CASCADE,
        related_name='topics',
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='topics',
    )
    title = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['subcourse__name', 'order', 'title']

    def __str__(self):
        return f"{self.subcourse.name} — {self.title}"


class MCQQuestion(models.Model):
    """Dynamic Question Bank entry connected to both SubCourse and Topic."""

    OPTION_CHOICES = [
        ('A', 'Option A'),
        ('B', 'Option B'),
        ('C', 'Option C'),
        ('D', 'Option D'),
    ]

    question_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    subcourse = models.ForeignKey(
        SubCourse,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='question_bank',
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='questions',
    )
    topic = models.ForeignKey(
        Topic,
        on_delete=models.CASCADE,
        related_name='questions',
    )
    question_text = models.TextField()
    option_a = models.CharField(max_length=300)
    option_b = models.CharField(max_length=300)
    option_c = models.CharField(max_length=300)
    option_d = models.CharField(max_length=300)
    correct_option = models.CharField(max_length=1, choices=OPTION_CHOICES)
    order = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    def save(self, *args, **kwargs):
        if self.topic_id:
            if self.subcourse_id is None:
                self.subcourse_id = self.topic.subcourse_id
            if self.subject_id is None and self.topic.subject_id is not None:
                self.subject_id = self.topic.subject_id
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['order', 'question_id']
        verbose_name = 'Question Bank Entry'
        verbose_name_plural = 'Question Bank'

    def __str__(self):
        return f"Q{self.order}: {self.question_text[:60]}"


# Clear semantic alias so code & admin can reference QuestionBank directly
QuestionBank = MCQQuestion


class BatchSubCourse(models.Model):
    batch_subcourse_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        related_name='batch_subcourses',
    )
    subcourse = models.ForeignKey(
        SubCourse,
        on_delete=models.CASCADE,
        related_name='batch_mappings',
    )
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['subcourse__name']
        constraints = [
            models.UniqueConstraint(
                fields=['batch', 'subcourse'],
                name='unique_batch_subcourse',
            )
        ]

    def __str__(self):
        status = 'Completed' if self.is_completed else 'In Progress'
        return f"{self.batch.batch_title} → {self.subcourse.name} ({status})"


class ActivatedTopic(models.Model):
    activation_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    batch = models.ForeignKey(
        Batch,
        on_delete=models.CASCADE,
        related_name='activated_topics',
    )
    batch_subcourse = models.ForeignKey(
        BatchSubCourse,
        on_delete=models.CASCADE,
        related_name='activated_topics',
    )
    topic = models.ForeignKey(
        Topic,
        on_delete=models.CASCADE,
        related_name='activations',
    )
    activated_by = models.ForeignKey(
        TrainerProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activated_topics',
    )
    activated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-activated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['batch', 'topic'],
                name='unique_batch_activated_topic',
            )
        ]

    def __str__(self):
        return f"{self.batch.batch_title} | {self.topic.title}"


class ActivatedTopicQuestion(models.Model):
    """
    Locks the exact 15 randomly selected questions (and their randomized sequence)
    for a specific Batch's ActivatedTopic so every student in that batch sees the
    exact same 15-question paper.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    activated_topic = models.ForeignKey(
        ActivatedTopic,
        on_delete=models.CASCADE,
        related_name='selected_questions',
    )
    question = models.ForeignKey(
        MCQQuestion,
        on_delete=models.CASCADE,
        related_name='batch_activations',
    )
    sequence_order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['sequence_order']
        constraints = [
            models.UniqueConstraint(
                fields=['activated_topic', 'question'],
                name='unique_activated_topic_question',
            )
        ]

    def __str__(self):
        return f"{self.activated_topic} — #{self.sequence_order}"


class StudentTopicAttempt(models.Model):
    attempt_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    activated_topic = models.ForeignKey(
        ActivatedTopic,
        on_delete=models.CASCADE,
        related_name='attempts',
    )
    student = models.ForeignKey(
        StudentProfile,
        on_delete=models.CASCADE,
        related_name='exam_attempts',
    )
    total_questions = models.PositiveIntegerField(default=15)
    attempted_questions = models.PositiveIntegerField(default=0)
    correct_answers = models.PositiveIntegerField(default=0)
    incorrect_answers = models.PositiveIntegerField(default=0)
    marks_obtained = models.PositiveIntegerField(default=0)
    percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-submitted_at']
        constraints = [
            models.UniqueConstraint(
                fields=['activated_topic', 'student'],
                name='unique_student_topic_attempt',
            )
        ]

    def __str__(self):
        return f"{self.student.student_fullname} — {self.activated_topic.topic.title} ({self.marks_obtained}/{self.total_questions})"


class StudentAnswer(models.Model):
    answer_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    attempt = models.ForeignKey(
        StudentTopicAttempt,
        on_delete=models.CASCADE,
        related_name='answers',
    )
    question = models.ForeignKey(
        MCQQuestion,
        on_delete=models.CASCADE,
    )
    selected_option = models.CharField(max_length=1, blank=True)
    is_correct = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['attempt', 'question'],
                name='unique_attempt_question_answer',
            )
        ]

    def __str__(self):
        return f"{self.attempt.student.student_username} Q{self.question.order}: {self.selected_option or '-'}"


# ==========================================
#   INSTITUTE ANNOUNCEMENTS & AI ASSISTANCE (RAG)
# ==========================================

class InstituteAnnouncement(models.Model):
    CATEGORY_CHOICES = [
        ('announcement', 'Announcement'),
        ('facility', 'Facility / Service'),
        ('update', 'Institute Update'),
    ]

    announcement_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    admin_profile = models.ForeignKey(
        AdminProfile,
        on_delete=models.CASCADE,
        related_name='announcements',
    )
    title = models.CharField(max_length=255)
    category = models.CharField(
        max_length=30,
        choices=CATEGORY_CHOICES,
        default='announcement',
    )
    content = models.TextField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.admin_profile.display_institute_name}: {self.title}"


class AIChatSession(models.Model):
    ROLE_CHOICES = [
        ('admin', 'Admin'),
        ('branch_manager', 'Branch Manager'),
        ('trainer', 'Trainer'),
        ('student', 'Student'),
    ]

    session_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    user_id = models.UUIDField()
    admin_profile = models.ForeignKey(
        AdminProfile,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='ai_chat_sessions',
    )
    title = models.CharField(max_length=255, default='New Conversation')
    context_memory = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f"[{self.role}] {self.title}"


class AIChatMessage(models.Model):
    SENDER_CHOICES = [
        ('user', 'User'),
        ('assistant', 'Assistant'),
    ]

    message_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    session = models.ForeignKey(
        AIChatSession,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    sender = models.CharField(max_length=10, choices=SENDER_CHOICES)
    content = models.TextField()
    structured_payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"{self.sender}: {self.content[:50]}"

