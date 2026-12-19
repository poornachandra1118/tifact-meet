import base64
import hashlib
import hmac
import secrets
from functools import wraps

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.shortcuts import redirect

from admin_meet.models import AdminProfile, SuperAdminProfile
from student.models import StudentProfile
from trainer.models import TrainerProfile


HASH_PREFIX = 'pbkdf2_sha256$'
HASH_ITERATIONS = 260000


def _get_credential_fernet() -> Fernet:
    """Derive a stable Fernet key from Django's SECRET_KEY for Super Admin credential vault."""
    digest = hashlib.sha256(f'tifact_meet_admin_cred_v1:{settings.SECRET_KEY}'.encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_admin_password(raw_password: str) -> str:
    """Encrypt a raw password with Fernet (AES + HMAC) for Super Admin reference."""
    if not raw_password:
        return ''
    return _get_credential_fernet().encrypt(raw_password.encode('utf-8')).decode('ascii')


def decrypt_admin_password(token: str) -> str:
    """Decrypt a stored Fernet password token; returns '' if empty or invalid."""
    if not token:
        return ''
    try:
        return _get_credential_fernet().decrypt(token.encode('ascii')).decode('utf-8')
    except (InvalidToken, ValueError, TypeError):
        return ''

SINGLE_SESSION_KICKED_MSG = (
    'You have been logged out because this account was signed in on another device or browser. '
    'Only one active login is allowed at a time.'
)


def find_existing_email_owner(
    email: str,
    exclude_admin_id=None,
    exclude_trainer_id=None,
    exclude_student_id=None,
    exclude_employee_id=None,
) -> str | None:
    """
    Check case-insensitively if an email is already registered under any
    Admin, Trainer, Student, or Employee account. Returns the owning role label or None.
    """
    cleaned = (email or '').strip()
    if not cleaned:
        return None
    admin_qs = AdminProfile.objects.filter(admin_email__iexact=cleaned)
    if exclude_admin_id is not None:
        admin_qs = admin_qs.exclude(admin_id=exclude_admin_id)
    if admin_qs.exists():
        return 'Institute Admin'

    trainer_qs = TrainerProfile.objects.filter(trainer_email__iexact=cleaned)
    if exclude_trainer_id is not None:
        trainer_qs = trainer_qs.exclude(trainer_id=exclude_trainer_id)
    if trainer_qs.exists():
        return 'Trainer'

    student_qs = StudentProfile.objects.filter(student_email__iexact=cleaned)
    if exclude_student_id is not None:
        student_qs = student_qs.exclude(student_id=exclude_student_id)
    if student_qs.exists():
        return 'Student'

    from branch.models import Employee
    emp_qs = Employee.objects.filter(email__iexact=cleaned)
    if exclude_employee_id is not None:
        emp_qs = emp_qs.exclude(employee_id=exclude_employee_id)
    if exclude_trainer_id is not None:
        emp_qs = emp_qs.exclude(trainer_profile_id=exclude_trainer_id)
    if emp_qs.exists():
        return 'Employee'
    return None


def hash_password(raw_password: str) -> str:
    """Hash a password using stdlib PBKDF2-HMAC-SHA256 (no django.contrib.auth)."""
    if not raw_password:
        return ''
    if raw_password.startswith(HASH_PREFIX):
        return raw_password
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        'sha256',
        raw_password.encode('utf-8'),
        salt.encode('utf-8'),
        HASH_ITERATIONS,
    )
    return f'{HASH_PREFIX}{HASH_ITERATIONS}${salt}${dk.hex()}'


def verify_password(raw_password: str, stored_password: str) -> bool:
    """
    Verify a raw password against a stored password.
    Supports both PBKDF2-hashed passwords and plain-text passwords entered
    directly via Django Admin.
    """
    if not raw_password or not stored_password:
        return False

    if stored_password.startswith(HASH_PREFIX):
        try:
            parts = stored_password.split('$')
            # Format: pbkdf2_sha256$<iterations>$<salt>$<hex_digest>
            _, iterations_str, salt, expected_hex = parts
            iterations = int(iterations_str)
            dk = hashlib.pbkdf2_hmac(
                'sha256',
                raw_password.encode('utf-8'),
                salt.encode('utf-8'),
                iterations,
            )
            return hmac.compare_digest(dk.hex(), expected_hex)
        except (ValueError, TypeError):
            return False

    return hmac.compare_digest(raw_password, stored_password)


# ==========================================
#  TRAINER SESSION HELPERS (SINGLE ACTIVE SESSION)
# ==========================================

def login_trainer_session(request, trainer: TrainerProfile) -> None:
    token = secrets.token_hex(24)
    TrainerProfile.objects.filter(trainer_id=trainer.trainer_id).update(active_session_token=token)
    trainer.active_session_token = token

    request.session['trainer_id'] = str(trainer.trainer_id)
    request.session['trainer_username'] = trainer.trainer_username
    request.session['trainer_fullname'] = trainer.trainer_full_name
    request.session['trainer_session_token'] = token
    request.session.pop('trainer_kicked_notice', None)
    request.session.modified = True


def logout_trainer_session(request, clear_db_token: bool = True) -> None:
    trainer_id = request.session.get('trainer_id')
    sess_token = request.session.get('trainer_session_token') or ''
    if clear_db_token and trainer_id and sess_token:
        try:
            TrainerProfile.objects.filter(
                trainer_id=trainer_id,
                active_session_token=sess_token,
            ).update(active_session_token='')
        except ValueError:
            pass
    for key in ('trainer_id', 'trainer_username', 'trainer_fullname', 'trainer_session_token'):
        request.session.pop(key, None)
    request.session.modified = True


def get_logged_in_trainer(request):
    trainer_id = request.session.get('trainer_id')
    if not trainer_id:
        return None
    try:
        from admin_meet.subscription_utils import enforce_expired_subscriptions
        enforce_expired_subscriptions()
        trainer = TrainerProfile.objects.select_related('created_by_admin').get(trainer_id=trainer_id)
        admin_prof = trainer.created_by_admin
        if (
            trainer.trainer_status != 'active'
            or not trainer.is_active
            or (admin_prof is not None and (not admin_prof.is_active or admin_prof.is_subscription_expired))
        ):
            logout_trainer_session(request, clear_db_token=False)
            return None

        db_token = (trainer.active_session_token or '').strip()
        sess_token = (request.session.get('trainer_session_token') or '').strip()
        if db_token and (not sess_token or not hmac.compare_digest(sess_token, db_token)):
            logout_trainer_session(request, clear_db_token=False)
            request.session['trainer_kicked_notice'] = SINGLE_SESSION_KICKED_MSG
            request.session.modified = True
            return None

        return trainer
    except (TrainerProfile.DoesNotExist, ValueError):
        logout_trainer_session(request, clear_db_token=False)
        return None


def trainer_session_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        trainer = get_logged_in_trainer(request)
        if trainer is None:
            return redirect('trainer_login')
        request.trainer = trainer
        return view_func(request, *args, **kwargs)
    return _wrapped


# ==========================================
#  STUDENT SESSION HELPERS (SINGLE ACTIVE SESSION)
# ==========================================

def login_student_session(request, student: StudentProfile) -> None:
    token = secrets.token_hex(24)
    StudentProfile.objects.filter(student_id=student.student_id).update(active_session_token=token)
    student.active_session_token = token

    request.session['student_id'] = str(student.student_id)
    request.session['student_username'] = student.student_username
    request.session['student_fullname'] = student.student_fullname
    request.session['student_session_token'] = token
    request.session.pop('student_kicked_notice', None)
    request.session.modified = True


def logout_student_session(request, clear_db_token: bool = True) -> None:
    student_id = request.session.get('student_id')
    sess_token = request.session.get('student_session_token') or ''
    if clear_db_token and student_id and sess_token:
        try:
            StudentProfile.objects.filter(
                student_id=student_id,
                active_session_token=sess_token,
            ).update(active_session_token='')
        except ValueError:
            pass
    for key in ('student_id', 'student_username', 'student_fullname', 'student_session_token'):
        request.session.pop(key, None)
    request.session.modified = True


def get_logged_in_student(request):
    student_id = request.session.get('student_id')
    if not student_id:
        return None
    try:
        from admin_meet.subscription_utils import enforce_expired_subscriptions
        enforce_expired_subscriptions()
        student = StudentProfile.objects.select_related('created_by_admin').get(student_id=student_id)
        admin_prof = student.created_by_admin
        if (
            not student.is_active
            or (admin_prof is not None and (not admin_prof.is_active or admin_prof.is_subscription_expired))
        ):
            logout_student_session(request, clear_db_token=False)
            return None

        db_token = (student.active_session_token or '').strip()
        sess_token = (request.session.get('student_session_token') or '').strip()
        if db_token and (not sess_token or not hmac.compare_digest(sess_token, db_token)):
            logout_student_session(request, clear_db_token=False)
            request.session['student_kicked_notice'] = SINGLE_SESSION_KICKED_MSG
            request.session.modified = True
            return None

        return student
    except (StudentProfile.DoesNotExist, ValueError):
        logout_student_session(request, clear_db_token=False)
        return None


def student_session_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        student = get_logged_in_student(request)
        if student is None:
            return redirect('student_login')
        request.student = student
        return view_func(request, *args, **kwargs)
    return _wrapped


# ==========================================
#  INSTITUTE ADMIN SESSION HELPERS (SINGLE ACTIVE SESSION)
# ==========================================

def login_admin_session(request, admin_profile: AdminProfile) -> None:
    token = secrets.token_hex(24)
    AdminProfile.objects.filter(admin_id=admin_profile.admin_id).update(active_session_token=token)
    admin_profile.active_session_token = token

    request.session['admin_id'] = str(admin_profile.admin_id)
    request.session['admin_username'] = admin_profile.admin_username
    request.session['admin_fullname'] = admin_profile.admin_fullname
    request.session['admin_session_token'] = token
    request.session.pop('admin_kicked_notice', None)
    request.session.modified = True


def logout_admin_session(request, clear_db_token: bool = True) -> None:
    admin_id = request.session.get('admin_id')
    sess_token = request.session.get('admin_session_token') or ''
    if clear_db_token and admin_id and sess_token:
        try:
            AdminProfile.objects.filter(
                admin_id=admin_id,
                active_session_token=sess_token,
            ).update(active_session_token='')
        except ValueError:
            pass
    for key in ('admin_id', 'admin_username', 'admin_fullname', 'admin_session_token'):
        request.session.pop(key, None)
    request.session.modified = True


def get_logged_in_admin(request):
    admin_id = request.session.get('admin_id')
    if not admin_id:
        return None
    try:
        from admin_meet.subscription_utils import enforce_expired_subscriptions
        enforce_expired_subscriptions()
        admin_profile = AdminProfile.objects.get(admin_id=admin_id)
        if not admin_profile.is_active or admin_profile.is_subscription_expired:
            logout_admin_session(request, clear_db_token=False)
            return None

        db_token = (admin_profile.active_session_token or '').strip()
        sess_token = (request.session.get('admin_session_token') or '').strip()
        if db_token and (not sess_token or not hmac.compare_digest(sess_token, db_token)):
            logout_admin_session(request, clear_db_token=False)
            request.session['admin_kicked_notice'] = SINGLE_SESSION_KICKED_MSG
            request.session.modified = True
            return None

        return admin_profile
    except (AdminProfile.DoesNotExist, ValueError):
        logout_admin_session(request, clear_db_token=False)
        return None


def admin_session_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        admin_profile = get_logged_in_admin(request)
        if admin_profile is None:
            return redirect('admin_panel_login')
        request.admin_profile = admin_profile
        return view_func(request, *args, **kwargs)
    return _wrapped


# ==========================================
#  SUPER ADMIN SESSION HELPERS
# ==========================================

def login_superadmin_session(request, superadmin: SuperAdminProfile) -> None:
    request.session['superadmin_id'] = str(superadmin.superadmin_id)
    request.session['superadmin_username'] = superadmin.username
    request.session['superadmin_fullname'] = superadmin.full_name
    request.session.modified = True


def logout_superadmin_session(request) -> None:
    for key in ('superadmin_id', 'superadmin_username', 'superadmin_fullname'):
        request.session.pop(key, None)
    request.session.modified = True


def get_logged_in_superadmin(request):
    sa_id = request.session.get('superadmin_id')
    if not sa_id:
        return None
    try:
        sa = SuperAdminProfile.objects.get(superadmin_id=sa_id)
        if not sa.is_active:
            logout_superadmin_session(request)
            return None
        return sa
    except (SuperAdminProfile.DoesNotExist, ValueError):
        logout_superadmin_session(request)
        return None


def superadmin_session_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        sa = get_logged_in_superadmin(request)
        if sa is None:
            return redirect('superadmin_login')
        request.superadmin = sa
        return view_func(request, *args, **kwargs)
    return _wrapped
