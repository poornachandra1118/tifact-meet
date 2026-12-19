import uuid

from django.db import models


class Branch(models.Model):
    branch_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.CASCADE,
        related_name='branches',
    )
    branch_name = models.CharField(max_length=255)
    branch_code = models.CharField(max_length=50, blank=True, default='')
    address = models.TextField(blank=True, default='')
    city = models.CharField(max_length=120, blank=True, default='')
    phone = models.CharField(max_length=25, blank=True, default='')
    email = models.EmailField(blank=True, default='')
    branch_manager = models.ForeignKey(
        'Employee',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='managed_branches',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['branch_name']
        constraints = [
            models.UniqueConstraint(
                fields=['created_by_admin', 'branch_name'],
                name='unique_admin_branch_name',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self.branch_code:
            prefix = ''.join(ch for ch in (self.branch_name or 'BR').upper() if ch.isalnum())[:4] or 'BR'
            self.branch_code = f'{prefix}-{uuid.uuid4().hex[:4].upper()}'
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.branch_name} ({self.branch_code})'


class Employee(models.Model):
    DESIGNATION_CHOICES = [
        ('branch_manager', 'Branch Manager'),
        ('trainer', 'Trainer'),
        ('coordinator', 'Academic Coordinator'),
        ('staff', 'Support Staff'),
    ]

    employee_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.CASCADE,
        related_name='employees',
    )
    branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='employees',
    )
    trainer_profile = models.OneToOneField(
        'trainer.TrainerProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='employee_record',
    )
    full_name = models.CharField(max_length=255)
    username = models.CharField(max_length=150, unique=True)
    email = models.EmailField(unique=True)
    mobile = models.CharField(max_length=20, blank=True, default='')
    password = models.CharField(max_length=255, blank=True, default='')
    encrypted_password = models.TextField(blank=True, default='')
    designation = models.CharField(
        max_length=32,
        choices=DESIGNATION_CHOICES,
        default='staff',
        db_index=True,
    )
    department = models.CharField(max_length=120, blank=True, default='')
    skills = models.JSONField(default=list, blank=True)
    experience = models.PositiveIntegerField(default=0)
    qualification = models.CharField(max_length=255, blank=True, default='')
    join_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    active_session_token = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
    
    @property
    def decrypted_password(self):
        from admin_meet.session_auth import decrypt_admin_password
        return decrypt_admin_password(self.encrypted_password)

    @property
    def display_join_date(self):
        if self.join_date:
            return self.join_date
        return self.created_at.date() if self.created_at else None

    def save(self, *args, **kwargs):
        if self.created_by_admin_id and not self.created_by_admin.is_active:
            self.is_active = False
            if kwargs.get('update_fields') is not None:
                uf = set(kwargs['update_fields'])
                uf.add('is_active')
                kwargs['update_fields'] = list(uf)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.full_name} ({self.get_designation_display()})'


class StudentBranchTransfer(models.Model):
    """Audit history when a student is assigned or transferred between branches."""

    transfer_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    student = models.ForeignKey(
        'student.StudentProfile',
        on_delete=models.CASCADE,
        related_name='branch_transfers',
    )
    from_branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transfers_out',
    )
    to_branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transfers_in',
    )
    transferred_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_branch_transfers',
    )
    reason = models.TextField(blank=True, default='')
    transferred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-transferred_at']

    def __str__(self):
        src = self.from_branch.branch_name if self.from_branch_id else 'Unassigned'
        dst = self.to_branch.branch_name if self.to_branch_id else 'Unassigned'
        return f'{self.student.student_fullname}: {src} -> {dst}'


class StudentBatchTransferLog(models.Model):
    """
    Audit log for student movements between batches (both mid-batch moves where
    the student is marked dropped in the incomplete source batch, and
    post-completion moves where a student from a completed batch joins a new batch).
    """

    MOVE_TYPE_CHOICES = [
        ('mid_batch_move', 'Moved (Incomplete Batch -> Dropped)'),
        ('post_completion_move', 'Moved to New Batch (After Completion)'),
    ]

    log_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    student = models.ForeignKey(
        'student.StudentProfile',
        on_delete=models.CASCADE,
        related_name='batch_transfer_logs',
    )
    from_batch = models.ForeignKey(
        'admin_meet.Batch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='outgoing_student_transfers',
    )
    to_batch = models.ForeignKey(
        'admin_meet.Batch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incoming_student_transfers',
    )
    from_batch_title = models.CharField(max_length=255, blank=True, default='')
    to_batch_title = models.CharField(max_length=255, blank=True, default='')
    move_type = models.CharField(
        max_length=30,
        choices=MOVE_TYPE_CHOICES,
        default='mid_batch_move',
    )
    reason = models.TextField()
    moved_by_name = models.CharField(max_length=150, blank=True, default='')
    moved_by_role = models.CharField(max_length=40, blank=True, default='')
    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_batch_transfer_logs',
    )
    branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_batch_transfer_logs',
    )
    moved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-moved_at']
        indexes = [
            models.Index(fields=['student', '-moved_at']),
            models.Index(fields=['from_batch', '-moved_at']),
            models.Index(fields=['to_batch', '-moved_at']),
        ]

    def __str__(self):
        return f'{self.student.student_fullname}: {self.from_batch_title} -> {self.to_batch_title}'


class StudentStatusLog(models.Model):
    """Audit log recording every student deactivation and reactivation event."""

    ACTION_CHOICES = [
        ('deactivated', 'Deactivated'),
        ('activated', 'Activated'),
    ]

    log_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    student = models.ForeignKey(
        'student.StudentProfile',
        on_delete=models.CASCADE,
        related_name='status_logs',
    )
    action = models.CharField(
        max_length=20,
        choices=ACTION_CHOICES,
    )
    reason = models.TextField(blank=True, default='')
    acted_by_name = models.CharField(max_length=150, blank=True, default='')
    acted_by_role = models.CharField(max_length=40, blank=True, default='')
    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_status_logs',
    )
    branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='student_status_logs',
    )
    acted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-acted_at']
        indexes = [
            models.Index(fields=['student', '-acted_at']),
            models.Index(fields=['branch', '-acted_at']),
        ]

    def __str__(self):
        return f'{self.student.student_fullname} — {self.get_action_display()}'


class EmployeeTask(models.Model):
    CATEGORY_CHOICES = [
        ('task', 'Task'),
        ('project', 'Project'),
        ('training', 'Training Delivery'),
        ('operations', 'Operations'),
    ]
    PRIORITY_CHOICES = [
        ('low', 'Low'),
        ('medium', 'Medium'),
        ('high', 'High'),
        ('urgent', 'Urgent'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('on_hold', 'On Hold'),
    ]

    task_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='tasks')
    created_by_admin = models.ForeignKey('admin_meet.AdminProfile', on_delete=models.CASCADE, related_name='employee_tasks')
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='task')
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='medium')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    progress_pct = models.PositiveIntegerField(default=0)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.title} ({self.employee.full_name})'


class EmployeePerformanceReview(models.Model):
    review_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='performance_reviews')
    created_by_admin = models.ForeignKey('admin_meet.AdminProfile', on_delete=models.CASCADE, related_name='employee_performance_reviews')
    review_period = models.CharField(max_length=60)
    rating = models.DecimalField(max_digits=3, decimal_places=1, default=4.0)
    strengths = models.TextField(blank=True, default='')
    areas_to_improve = models.TextField(blank=True, default='')
    remarks = models.TextField(blank=True, default='')
    reviewed_at = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-reviewed_at', '-created_at']

    def __str__(self):
        return f'{self.employee.full_name} — {self.review_period} ({self.rating}/5)'


class EmployeeWorkHistory(models.Model):
    EVENT_CHOICES = [
        ('joined', 'Joined Organization'),
        ('branch_transfer', 'Branch Transfer'),
        ('promotion', 'Promotion / Increment'),
        ('role_change', 'Role / Designation Change'),
        ('project_milestone', 'Project Milestone'),
        ('note', 'Activity / HR Note'),
    ]

    history_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='work_history')
    created_by_admin = models.ForeignKey('admin_meet.AdminProfile', on_delete=models.CASCADE, related_name='employee_work_history')
    event_type = models.CharField(max_length=30, choices=EVENT_CHOICES, default='note')
    title = models.CharField(max_length=255)
    details = models.TextField(blank=True, default='')
    effective_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-effective_date', '-created_at']

    def __str__(self):
        return f'{self.employee.full_name} — {self.title}'
