
import uuid

from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator

# ==========================================
#  STUDENT PROFILE
# ==========================================

class StudentProfile(models.Model):

    student_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )
    student_fullname = models.CharField(max_length=255)
    student_email = models.EmailField(unique=True)
    student_username = models.CharField(max_length=150, unique=True)
    student_password = models.CharField(max_length=255)
    encrypted_password = models.TextField(blank=True, default='')
    student_profile = models.ImageField(
        upload_to='students/profiles/',
        blank=True,
        null=True
    )

    reference = models.CharField(
        max_length=255,
        blank=True,
        null=True
    )

    student_resume = models.FileField(
        upload_to='students/resumes/',
        blank=True,
        null=True
    )

    created_by_admin = models.ForeignKey(
        'admin_meet.AdminProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='students'
    )

    branch = models.ForeignKey(
        'branch.Branch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='students'
    )

    enrolled_subcourses = models.ManyToManyField(
        'admin_meet.SubCourse',
        blank=True,
        related_name='enrolled_students',
    )

    is_active = models.BooleanField(default=True)
    active_session_token = models.CharField(max_length=64, blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def find_existing_profile(cls, username: str = '', email: str = ''):
        """
        Look up an existing StudentProfile case-insensitively by username or email
        before creating a new profile, to prevent duplicate student profiles.
        Returns (student_or_none, conflict_error_or_none).
        """
        uname = (username or '').strip()
        mail = (email or '').strip()
        by_uname = cls.objects.filter(student_username__iexact=uname).first() if uname else None
        by_email = cls.objects.filter(student_email__iexact=mail).first() if mail else None

        if by_uname and by_email and by_uname.student_id != by_email.student_id:
            return None, (
                f'Username "{uname}" and email "{mail}" belong to two different existing student profiles.'
            )
        return (by_uname or by_email), None

    @property
    def decrypted_password(self):
        from admin_meet.session_auth import decrypt_admin_password
        return decrypt_admin_password(self.encrypted_password)

    def save(self, *args, **kwargs):
        if self.created_by_admin_id and not self.created_by_admin.is_active:
            self.is_active = False
            if kwargs.get('update_fields') is not None:
                uf = set(kwargs['update_fields'])
                uf.add('is_active')
                kwargs['update_fields'] = list(uf)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.student_fullname
