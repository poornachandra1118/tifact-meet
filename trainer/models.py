import uuid

from django.db import models
from django.conf import settings
from student.models import *


# ==========================================
#   TRAINER PROFILE
# ==========================================
class TrainerProfile(models.Model):

    TRAINER_STATUS = [
        ('active', 'Active'),
        ('inactive', 'Inactive'),
        ('suspended', 'Suspended'),
    ]

    trainer_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    

    trainer_full_name = models.CharField(
        max_length=255
    )
    trainer_username = models.CharField(max_length=150, unique=True)
    trainer_password = models.CharField(max_length=255)

    trainer_skills = models.JSONField(
        default=list,
        blank=True
    )

    trainer_additional_skills = models.JSONField(
        default=list,
        blank=True
    )

    trainer_experience = models.PositiveIntegerField(
        default=0
    )

    trainer_mobile = models.CharField(
        max_length=15,
        unique=True
    )

    trainer_email = models.EmailField(
        unique=True
    )

    trainer_profile = models.ImageField(
        upload_to='trainers/profiles/',
        blank=True,
        null=True
    )

    trainer_bio = models.TextField(
        blank=True
    )

    trainer_qualification = models.CharField(
        max_length=255,
        blank=True
    )

    trainer_linkedin = models.URLField(
        blank=True
    )

    trainer_resume = models.FileField(
        upload_to='trainers/resumes/',
        blank=True,
        null=True
    )

    trainer_status = models.CharField(
        max_length=20,
        choices=TRAINER_STATUS,
        default='active'
    )

    is_active = models.BooleanField(default=True)
    active_session_token = models.CharField(max_length=64, blank=True, default='')

    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='trainers'
    )

    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='trainers'
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    @property
    def total_live_batches(self):
        return self.assigned_batches.count()

    @property
    def total_trained_students(self):
        return StudentProfile.objects.filter(
            enrolled_batches__trainer=self
        ).distinct().count()

    def save(self, *args, **kwargs):
        if self.created_by_admin_id and not self.created_by_admin.is_active:
            self.is_active = False
            self.trainer_status = 'inactive'
        else:
            self.is_active = (self.trainer_status == 'active')
        if kwargs.get('update_fields') is not None:
            uf = set(kwargs['update_fields'])
            uf.update({'is_active', 'trainer_status'})
            kwargs['update_fields'] = list(uf)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.trainer_full_name

    class Meta:
        verbose_name = "Trainer"
        verbose_name_plural = "Trainers"
        ordering = ['-created_at']
