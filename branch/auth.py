"""
Pure Django session authentication & strict branch-scope RBAC for Branch Managers.
Does NOT use django.contrib.auth.
"""

import hmac
import secrets
from functools import wraps

from django.shortcuts import redirect

from admin_meet.session_auth import SINGLE_SESSION_KICKED_MSG
from branch.models import Employee


BRANCH_MANAGER_SESSION_KEYS = (
    'branch_manager_id',
    'branch_manager_username',
    'branch_manager_fullname',
    'branch_manager_branch_id',
    'branch_manager_session_token',
)


def login_branch_manager_session(request, employee: Employee) -> None:
    token = secrets.token_hex(24)
    Employee.objects.filter(employee_id=employee.employee_id).update(active_session_token=token)
    employee.active_session_token = token

    request.session['branch_manager_id'] = str(employee.employee_id)
    request.session['branch_manager_username'] = employee.username
    request.session['branch_manager_fullname'] = employee.full_name
    request.session['branch_manager_branch_id'] = str(employee.branch_id) if employee.branch_id else ''
    request.session['branch_manager_session_token'] = token
    request.session.pop('branch_manager_kicked_notice', None)
    request.session.modified = True


def logout_branch_manager_session(request, clear_db_token: bool = True) -> None:
    emp_id = request.session.get('branch_manager_id')
    sess_token = request.session.get('branch_manager_session_token') or ''
    if clear_db_token and emp_id and sess_token:
        try:
            Employee.objects.filter(
                employee_id=emp_id,
                active_session_token=sess_token,
            ).update(active_session_token='')
        except ValueError:
            pass
    for key in BRANCH_MANAGER_SESSION_KEYS:
        request.session.pop(key, None)
    request.session.modified = True


def get_logged_in_branch_manager(request):
    """
    Validate and return the currently signed-in Branch Manager Employee
    (with created_by_admin and branch preloaded via .only() / select_related()).
    Enforces:
      - designation == 'branch_manager'
      - employee.is_active is True
      - assigned branch exists and branch.is_active is True
      - parent AdminProfile is active and subscription not expired
      - single active session token matches DB
    """
    emp_id = request.session.get('branch_manager_id')
    if not emp_id:
        return None
    try:
        from admin_meet.subscription_utils import enforce_expired_subscriptions
        enforce_expired_subscriptions()

        emp = (
            Employee.objects.select_related('created_by_admin', 'branch')
            .only(
                'employee_id', 'full_name', 'username', 'email', 'mobile',
                'designation', 'department', 'is_active', 'active_session_token',
                'branch_id', 'created_by_admin_id',
                'branch__branch_id', 'branch__branch_name', 'branch__branch_code',
                'branch__city', 'branch__is_active', 'branch__created_by_admin_id',
                'created_by_admin__admin_id', 'created_by_admin__admin_fullname',
                'created_by_admin__institute_name', 'created_by_admin__institute_logo',
                'created_by_admin__is_active', 'created_by_admin__subscription_end_date',
                'created_by_admin__subscription_status',
            )
            .get(employee_id=emp_id)
        )
        admin_prof = emp.created_by_admin
        branch = emp.branch

        if (
            emp.designation != 'branch_manager'
            or not emp.is_active
            or branch is None
            or not branch.is_active
            or branch.created_by_admin_id != emp.created_by_admin_id
            or admin_prof is None
            or not admin_prof.is_active
            or admin_prof.is_subscription_expired
        ):
            logout_branch_manager_session(request, clear_db_token=False)
            return None

        db_token = (emp.active_session_token or '').strip()
        sess_token = (request.session.get('branch_manager_session_token') or '').strip()
        if db_token and (not sess_token or not hmac.compare_digest(sess_token, db_token)):
            logout_branch_manager_session(request, clear_db_token=False)
            request.session['branch_manager_kicked_notice'] = SINGLE_SESSION_KICKED_MSG
            request.session.modified = True
            return None

        # Keep session branch_id synchronized with DB
        if request.session.get('branch_manager_branch_id') != str(branch.branch_id):
            request.session['branch_manager_branch_id'] = str(branch.branch_id)
            request.session.modified = True

        return emp
    except (Employee.DoesNotExist, ValueError):
        logout_branch_manager_session(request, clear_db_token=False)
        return None


def branch_manager_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        manager = get_logged_in_branch_manager(request)
        if manager is None:
            return redirect('branch_login')
        request.branch_manager = manager
        request.managed_branch = manager.branch
        request.branch_admin = manager.created_by_admin
        return view_func(request, *args, **kwargs)
    return _wrapped
