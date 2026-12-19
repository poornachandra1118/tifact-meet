"""
Admin Panel views for Branch Management, Unified Employee Management,
and Student Profile / Edit / Branch Transfer (with full history preservation).
All read queries use column projection (.values(), .values_list(), .only()).
"""

from datetime import date as dt_date

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from admin_meet.exam_utils import get_available_subcourses_for_admin
from admin_meet.models import (
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    LiveClass,
    StudentTopicAttempt,
    SubCourse,
)
from admin_meet.session_auth import (
    admin_session_required,
    encrypt_admin_password,
    find_existing_email_owner,
    hash_password,
)
from branch.models import Branch, Employee, StudentBatchTransferLog, StudentBranchTransfer, StudentStatusLog
from branch.services import (
    build_dashboard_analytics,
    compute_student_subcourse_tracking,
    get_admin_branch_choices,
    sync_trainer_employee,
)
from student.models import StudentProfile
from trainer.models import TrainerProfile


def _sync_all_admin_trainers_to_employees(admin_prof) -> None:
    """
    Ensure every TrainerProfile under this admin has a unified Employee row
    and backfill existing skills, experience, and qualification from TrainerProfile.
    """
    existing_map = {
        e.trainer_profile_id: e
        for e in Employee.objects.filter(
            created_by_admin=admin_prof,
            trainer_profile__isnull=False,
        ).only('employee_id', 'trainer_profile_id', 'skills', 'experience', 'qualification', 'join_date')
    }
    all_trainers = TrainerProfile.objects.filter(created_by_admin=admin_prof).only(
        'trainer_id', 'trainer_full_name', 'trainer_username', 'trainer_email',
        'trainer_mobile', 'trainer_password', 'trainer_skills', 'trainer_experience',
        'trainer_qualification', 'is_active', 'branch_id', 'created_by_admin_id', 'created_at',
    )
    to_update = []
    for tr in all_trainers:
        emp = existing_map.get(tr.trainer_id)
        if emp is None:
            sync_trainer_employee(tr, admin_prof)
            continue
        changed = False
        if not emp.skills and tr.trainer_skills:
            emp.skills = list(tr.trainer_skills)
            changed = True
        if not emp.experience and tr.trainer_experience:
            emp.experience = tr.trainer_experience
            changed = True
        if not emp.qualification and tr.trainer_qualification:
            emp.qualification = tr.trainer_qualification
            changed = True
        if emp.join_date is None and tr.created_at:
            emp.join_date = tr.created_at.date()
            changed = True
        if changed:
            to_update.append(emp)
    if to_update:
        Employee.objects.bulk_update(to_update, ['skills', 'experience', 'qualification', 'join_date'])


# ==========================================
#  ADMIN — BRANCH MANAGEMENT
# ==========================================

@admin_session_required
def admin_panel_branches(request):
    admin_prof = request.admin_profile

    if request.method == 'POST':
        action = (request.POST.get('action') or 'create').strip()
        branch_name = (request.POST.get('branch_name') or '').strip()
        branch_code = (request.POST.get('branch_code') or '').strip().upper()
        city = (request.POST.get('city') or '').strip()
        address = (request.POST.get('address') or '').strip()
        phone = (request.POST.get('phone') or '').strip()
        email = (request.POST.get('email') or '').strip()
        manager_id = (request.POST.get('branch_manager_id') or '').strip()

        if action == 'edit':
            branch_id = (request.POST.get('branch_id') or '').strip()
            branch = get_object_or_404(Branch, branch_id=branch_id, created_by_admin=admin_prof)
            if not branch_name:
                messages.error(request, 'Branch name is required.')
                return redirect('admin_panel_branches')
            if Branch.objects.filter(
                created_by_admin=admin_prof, branch_name__iexact=branch_name
            ).exclude(branch_id=branch.branch_id).exists():
                messages.error(request, f'Another branch named "{branch_name}" already exists.')
                return redirect('admin_panel_branches')

            with transaction.atomic():
                branch.branch_name = branch_name
                if branch_code:
                    branch.branch_code = branch_code
                branch.city = city
                branch.address = address
                branch.phone = phone
                branch.email = email

                if manager_id:
                    mgr = Employee.objects.filter(
                        employee_id=manager_id,
                        created_by_admin=admin_prof,
                        designation='branch_manager',
                    ).first()
                    if mgr:
                        branch.branch_manager = mgr
                        if mgr.branch_id != branch.branch_id:
                            mgr.branch = branch
                            mgr.save(update_fields=['branch', 'updated_at'])
                else:
                    branch.branch_manager = None

                branch.save()
            messages.success(request, f'Branch "{branch.branch_name}" updated successfully.')
            return redirect('admin_panel_branches')

        # Create branch
        if not branch_name:
            messages.error(request, 'Branch name is required.')
            return redirect('admin_panel_branches')
        if Branch.objects.filter(created_by_admin=admin_prof, branch_name__iexact=branch_name).exists():
            messages.error(request, f'Branch "{branch_name}" already exists.')
            return redirect('admin_panel_branches')

        with transaction.atomic():
            mgr = None
            if manager_id:
                mgr = Employee.objects.filter(
                    employee_id=manager_id,
                    created_by_admin=admin_prof,
                    designation='branch_manager',
                ).first()
            branch = Branch.objects.create(
                created_by_admin=admin_prof,
                branch_name=branch_name,
                branch_code=branch_code,
                city=city,
                address=address,
                phone=phone,
                email=email,
                branch_manager=mgr,
                is_active=True,
            )
            if mgr is not None:
                mgr.branch = branch
                mgr.save(update_fields=['branch', 'updated_at'])
        messages.success(request, f'Branch "{branch.branch_name}" created successfully.')
        return redirect('admin_panel_branches')

    search_q = (request.GET.get('q') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    branches_qs = (
        Branch.objects.filter(created_by_admin=admin_prof)
        .select_related('branch_manager')
        .only(
            'branch_id', 'branch_name', 'branch_code', 'city', 'address',
            'phone', 'email', 'is_active', 'created_at',
            'branch_manager__employee_id', 'branch_manager__full_name',
            'branch_manager__email',
        )
        .annotate(
            trainer_count=Count('trainers__trainer_id', distinct=True),
            student_count=Count('students__student_id', distinct=True),
            batch_count=Count('batches__batch_id', distinct=True),
            employee_count=Count('employees__employee_id', distinct=True),
        )
        .order_by('branch_name')
    )
    if search_q:
        branches_qs = branches_qs.filter(
            Q(branch_name__icontains=search_q)
            | Q(branch_code__icontains=search_q)
            | Q(city__icontains=search_q)
            | Q(email__icontains=search_q)
        )
    if status_filter == 'active':
        branches_qs = branches_qs.filter(is_active=True)
    elif status_filter == 'inactive':
        branches_qs = branches_qs.filter(is_active=False)

    paginator = Paginator(branches_qs, 12)
    page_obj = paginator.get_page(request.GET.get('page'))

    branch_managers = list(
        Employee.objects.filter(
            created_by_admin=admin_prof,
            designation='branch_manager',
        )
        .values('employee_id', 'full_name', 'username', 'branch__branch_name', 'is_active')
        .order_by('full_name')
    )

    return render(request, 'admin_meet/admin-branches.html', {
        'admin_profile': admin_prof,
        'active_nav': 'branches',
        'page_obj': page_obj,
        'branches': page_obj.object_list,
        'total_branches': Branch.objects.filter(created_by_admin=admin_prof).count(),
        'active_branches': Branch.objects.filter(created_by_admin=admin_prof, is_active=True).count(),
        'branch_managers': branch_managers,
        'search_q': search_q,
        'status_filter': status_filter,
    })


@admin_session_required
@require_POST
def admin_panel_branch_toggle(request, branch_id):
    branch = get_object_or_404(Branch, branch_id=branch_id, created_by_admin=request.admin_profile)
    branch.is_active = not branch.is_active
    branch.save(update_fields=['is_active', 'updated_at'])
    state = 'activated' if branch.is_active else 'deactivated'
    messages.success(request, f'Branch "{branch.branch_name}" has been {state}.')
    next_url = request.POST.get('next') or 'admin_panel_branches'
    if next_url == 'detail':
        return redirect('admin_panel_branch_detail', branch_id=branch.branch_id)
    return redirect('admin_panel_branches')


@admin_session_required
def admin_panel_branch_detail(request, branch_id):
    admin_prof = request.admin_profile
    _sync_all_admin_trainers_to_employees(admin_prof)

    branch = get_object_or_404(
        Branch.objects.select_related('branch_manager'),
        branch_id=branch_id,
        created_by_admin=admin_prof,
    )

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        if action == 'assign_manager':
            mgr_id = (request.POST.get('branch_manager_id') or '').strip()
            with transaction.atomic():
                if mgr_id:
                    mgr = get_object_or_404(
                        Employee,
                        employee_id=mgr_id,
                        created_by_admin=admin_prof,
                        designation='branch_manager',
                    )
                    branch.branch_manager = mgr
                    branch.save(update_fields=['branch_manager', 'updated_at'])
                    mgr.branch = branch
                    mgr.save(update_fields=['branch', 'updated_at'])
                    messages.success(request, f'Assigned {mgr.full_name} as Branch Manager for {branch.branch_name}.')
                else:
                    branch.branch_manager = None
                    branch.save(update_fields=['branch_manager', 'updated_at'])
                    messages.info(request, f'Cleared Branch Manager assignment for {branch.branch_name}.')
            return redirect('admin_panel_branch_detail', branch_id=branch.branch_id)

        if action == 'assign_employee':
            emp_id = (request.POST.get('employee_id') or '').strip()
            emp = Employee.objects.select_related('trainer_profile').filter(
                employee_id=emp_id,
                created_by_admin=admin_prof,
            ).first()
            if emp:
                with transaction.atomic():
                    emp.branch = branch
                    emp.save(update_fields=['branch', 'updated_at'])
                    if emp.trainer_profile_id:
                        TrainerProfile.objects.filter(trainer_id=emp.trainer_profile_id).update(branch=branch)
                messages.success(request, f'Allocated {emp.full_name} ({emp.get_designation_display()}) to {branch.branch_name}.')
            return redirect('admin_panel_branch_detail', branch_id=branch.branch_id)

        if action == 'unassign_employee':
            emp_id = (request.POST.get('employee_id') or '').strip()
            emp = Employee.objects.filter(
                employee_id=emp_id,
                created_by_admin=admin_prof,
                branch=branch,
            ).first()
            if emp:
                with transaction.atomic():
                    if branch.branch_manager_id == emp.employee_id:
                        branch.branch_manager = None
                        branch.save(update_fields=['branch_manager', 'updated_at'])
                    emp.branch = None
                    emp.save(update_fields=['branch', 'updated_at'])
                    if emp.trainer_profile_id:
                        TrainerProfile.objects.filter(trainer_id=emp.trainer_profile_id).update(branch=None)
                messages.info(request, f'Removed {emp.full_name} from {branch.branch_name}.')
            return redirect('admin_panel_branch_detail', branch_id=branch.branch_id)

    analytics = build_dashboard_analytics(admin_prof, branch_id=branch.branch_id)

    branch_employees = list(
        Employee.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('employee_id', 'full_name', 'username', 'email', 'mobile', 'designation', 'department', 'join_date', 'created_at', 'is_active')
        .order_by('designation', 'full_name')
    )
    unassigned_employees = list(
        Employee.objects.filter(created_by_admin=admin_prof, branch__isnull=True, is_active=True)
        .values('employee_id', 'full_name', 'designation', 'username')
        .order_by('full_name')
    )
    branch_managers = list(
        Employee.objects.filter(created_by_admin=admin_prof, designation='branch_manager', is_active=True)
        .values('employee_id', 'full_name', 'username', 'branch__branch_name')
        .order_by('full_name')
    )
    branch_students = list(
        StudentProfile.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values('student_id', 'student_fullname', 'student_username', 'student_email', 'is_active', 'created_at')
        .order_by('-created_at')[:25]
    )
    branch_batches = list(
        Batch.objects.filter(created_by_admin=admin_prof, branch=branch)
        .values(
            'batch_id', 'batch_title', 'batch_status', 'batch_timing',
            'course__course_title', 'trainer__trainer_full_name', 'total_strength',
        )
        .order_by('-created_at')[:25]
    )

    return render(request, 'admin_meet/admin-branch-detail.html', {
        'admin_profile': admin_prof,
        'active_nav': 'branches',
        'branch': branch,
        'kpis': analytics['kpis'],
        'branch_employees': branch_employees,
        'unassigned_employees': unassigned_employees,
        'branch_managers': branch_managers,
        'branch_students': branch_students,
        'branch_batches': branch_batches,
        'designation_map': dict(Employee.DESIGNATION_CHOICES),
    })


# ==========================================
#  ADMIN — UNIFIED EMPLOYEE MANAGEMENT
# ==========================================

@admin_session_required
def admin_panel_employees(request):
    admin_prof = request.admin_profile
    _sync_all_admin_trainers_to_employees(admin_prof)

    if request.method == 'POST':
        action = (request.POST.get('action') or 'create').strip()
        full_name = (request.POST.get('full_name') or '').strip()
        username = (request.POST.get('username') or '').strip()
        email = (request.POST.get('email') or '').strip()
        mobile = (request.POST.get('mobile') or '').strip()
        password = request.POST.get('password') or ''
        designation = (request.POST.get('designation') or 'staff').strip()
        department = (request.POST.get('department') or '').strip()
        branch_id = (request.POST.get('branch_id') or '').strip()
        qualification = (request.POST.get('qualification') or '').strip()
        skills_raw = (request.POST.get('skills') or '').strip()
        experience_raw = (request.POST.get('experience') or '0').strip()
        join_date_raw = (request.POST.get('join_date') or '').strip()

        skills_list = [s.strip() for s in skills_raw.split(',') if s.strip()]
        try:
            experience_yrs = max(0, int(experience_raw))
        except ValueError:
            experience_yrs = 0
        parsed_join_date = None
        if join_date_raw:
            try:
                parsed_join_date = dt_date.fromisoformat(join_date_raw)
            except ValueError:
                parsed_join_date = None

        if designation not in dict(Employee.DESIGNATION_CHOICES):
            designation = 'staff'

        branch = (
            Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first()
            if branch_id else None
        )

        if action == 'edit':
            emp_id = (request.POST.get('employee_id') or '').strip()
            emp = get_object_or_404(
                Employee.objects.select_related('trainer_profile', 'branch'),
                employee_id=emp_id,
                created_by_admin=admin_prof,
            )
            if not full_name or not email:
                messages.error(request, 'Full name and email are required.')
                return redirect('admin_panel_employees')

            email_owner = find_existing_email_owner(
                email,
                exclude_employee_id=emp.employee_id,
                exclude_trainer_id=emp.trainer_profile_id,
            )
            if email_owner is not None:
                messages.error(request, f'Email "{email}" is already used by a {email_owner}.')
                return redirect('admin_panel_employees')

            with transaction.atomic():
                old_branch_id = emp.branch_id
                emp.full_name = full_name
                emp.email = email
                emp.mobile = mobile
                emp.designation = designation
                emp.department = department
                emp.skills = skills_list
                emp.experience = experience_yrs
                emp.qualification = qualification
                if parsed_join_date is not None:
                    emp.join_date = parsed_join_date
                emp.branch = branch
                if password:
                    emp.password = hash_password(password)
                    emp.encrypted_password = encrypt_admin_password(password)
                emp.save()

                # Keep TrainerProfile synchronized if linked or switched to trainer
                if emp.trainer_profile_id:
                    tr = emp.trainer_profile
                    tr.trainer_full_name = full_name
                    tr.trainer_email = email
                    if mobile and not TrainerProfile.objects.filter(trainer_mobile__iexact=mobile).exclude(trainer_id=tr.trainer_id).exists():
                        tr.trainer_mobile = mobile
                    tr.trainer_skills = skills_list
                    tr.trainer_experience = experience_yrs
                    tr.trainer_qualification = qualification
                    tr.branch = branch
                    if password:
                        tr.trainer_password = emp.password
                    tr.save()
                elif designation == 'trainer':
                    safe_mobile = mobile or f'TR-{str(emp.employee_id)[:10]}'
                    if TrainerProfile.objects.filter(trainer_mobile__iexact=safe_mobile).exists():
                        safe_mobile = f'TR-{str(emp.employee_id)[:10]}'
                    tr = TrainerProfile.objects.create(
                        trainer_full_name=full_name,
                        trainer_username=emp.username,
                        trainer_email=email,
                        trainer_mobile=safe_mobile,
                        trainer_password=emp.password or hash_password('Trainer@123'),
                        trainer_qualification=qualification,
                        trainer_skills=skills_list,
                        trainer_experience=experience_yrs,
                        trainer_status='active' if emp.is_active else 'inactive',
                        is_active=emp.is_active,
                        created_by_admin=admin_prof,
                        branch=branch,
                    )
                    emp.trainer_profile = tr
                    emp.save(update_fields=['trainer_profile', 'updated_at'])

                # Sync branch_manager link if designation is branch_manager
                if old_branch_id and old_branch_id != (branch.branch_id if branch else None):
                    Branch.objects.filter(branch_id=old_branch_id, branch_manager=emp).update(branch_manager=None)
                if designation != 'branch_manager':
                    Branch.objects.filter(created_by_admin=admin_prof, branch_manager=emp).update(branch_manager=None)
                elif branch and (request.POST.get('set_as_branch_manager') == '1' or branch.branch_manager_id is None):
                    branch.branch_manager = emp
                    branch.save(update_fields=['branch_manager', 'updated_at'])

            messages.success(request, f'Employee "{emp.full_name}" updated successfully.')
            return redirect('admin_panel_employees')

        # Create new employee
        if not full_name or not username or not email or not password:
            messages.error(request, 'Full name, username, email, and password are required.')
            return redirect('admin_panel_employees')

        if Employee.objects.filter(username__iexact=username).exists() or TrainerProfile.objects.filter(trainer_username__iexact=username).exists():
            messages.error(request, f'Username "{username}" already exists.')
            return redirect('admin_panel_employees')

        email_owner = find_existing_email_owner(email)
        if email_owner is not None:
            messages.error(request, f'Email "{email}" is already registered as a {email_owner}.')
            return redirect('admin_panel_employees')

        if designation == 'trainer' and mobile and TrainerProfile.objects.filter(trainer_mobile__iexact=mobile).exists():
            messages.error(request, f'Trainer mobile "{mobile}" already exists.')
            return redirect('admin_panel_employees')

        hashed_pw = hash_password(password)
        with transaction.atomic():
            trainer_obj = None
            if designation == 'trainer':
                safe_mobile = mobile or f'TR-{username[:10]}'
                if TrainerProfile.objects.filter(trainer_mobile__iexact=safe_mobile).exists():
                    safe_mobile = f'TR-{username[:6]}-{str(admin_prof.admin_id)[:4]}'
                trainer_obj = TrainerProfile.objects.create(
                    trainer_full_name=full_name,
                    trainer_username=username,
                    trainer_email=email,
                    trainer_mobile=safe_mobile,
                    trainer_password=hashed_pw,
                    trainer_qualification=qualification,
                    trainer_skills=skills_list,
                    trainer_experience=experience_yrs,
                    trainer_status='active',
                    is_active=True,
                    created_by_admin=admin_prof,
                    branch=branch,
                )

            emp = Employee.objects.create(
                created_by_admin=admin_prof,
                branch=branch,
                trainer_profile=trainer_obj,
                full_name=full_name,
                username=username,
                email=email,
                mobile=mobile,
                password=hashed_pw,
                encrypted_password=encrypt_admin_password(password),
                designation=designation,
                department=department or ('Training' if designation == 'trainer' else 'Operations'),
                skills=skills_list,
                experience=experience_yrs,
                qualification=qualification,
                join_date=parsed_join_date or timezone.localdate(),
                is_active=True,
            )

            if designation == 'branch_manager' and branch and (
                request.POST.get('set_as_branch_manager') == '1' or branch.branch_manager_id is None
            ):
                branch.branch_manager = emp
                branch.save(update_fields=['branch_manager', 'updated_at'])

        messages.success(request, f'{emp.get_designation_display()} "{emp.full_name}" added successfully.')
        return redirect('admin_panel_employees')

    search_q = (request.GET.get('q') or '').strip()
    branch_filter = (request.GET.get('branch') or '').strip()
    role_filter = (request.GET.get('designation') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    emp_qs = (
        Employee.objects.filter(created_by_admin=admin_prof)
        .select_related('branch')
        .only(
            'employee_id', 'full_name', 'username', 'email', 'mobile',
            'encrypted_password', 'designation', 'department', 'skills',
            'experience', 'qualification', 'join_date', 'is_active', 'created_at',
            'trainer_profile_id', 'branch__branch_id', 'branch__branch_name',
        )
        .order_by('-created_at')
    )
    if search_q:
        emp_qs = emp_qs.filter(
            Q(full_name__icontains=search_q)
            | Q(username__icontains=search_q)
            | Q(email__icontains=search_q)
            | Q(mobile__icontains=search_q)
        )
    if branch_filter == 'unassigned':
        emp_qs = emp_qs.filter(branch__isnull=True)
    elif branch_filter:
        emp_qs = emp_qs.filter(branch_id=branch_filter)
    if role_filter in dict(Employee.DESIGNATION_CHOICES):
        emp_qs = emp_qs.filter(designation=role_filter)
    if status_filter == 'active':
        emp_qs = emp_qs.filter(is_active=True)
    elif status_filter == 'inactive':
        emp_qs = emp_qs.filter(is_active=False)

    paginator = Paginator(emp_qs, 15)
    page_obj = paginator.get_page(request.GET.get('page'))

    role_counts = dict(
        Employee.objects.filter(created_by_admin=admin_prof)
        .values('designation')
        .annotate(c=Count('employee_id'))
        .values_list('designation', 'c')
    )

    return render(request, 'admin_meet/admin-employees.html', {
        'admin_profile': admin_prof,
        'active_nav': 'employees',
        'page_obj': page_obj,
        'employees': page_obj.object_list,
        'branches': get_admin_branch_choices(admin_prof),
        'designation_choices': Employee.DESIGNATION_CHOICES,
        'total_employees': Employee.objects.filter(created_by_admin=admin_prof).count(),
        'bm_count': role_counts.get('branch_manager', 0),
        'trainer_emp_count': role_counts.get('trainer', 0),
        'other_emp_count': role_counts.get('coordinator', 0) + role_counts.get('staff', 0),
        'search_q': search_q,
        'branch_filter': branch_filter,
        'role_filter': role_filter,
        'status_filter': status_filter,
    })


@admin_session_required
@require_POST
def admin_panel_employee_toggle(request, employee_id):
    emp = get_object_or_404(
        Employee.objects.select_related('trainer_profile'),
        employee_id=employee_id,
        created_by_admin=request.admin_profile,
    )
    want_active = not emp.is_active
    if want_active and (not request.admin_profile.is_active or request.admin_profile.is_subscription_expired):
        messages.error(request, 'Cannot activate employee while Institute Admin subscription is deactivated.')
        return redirect('admin_panel_employees')

    with transaction.atomic():
        emp.is_active = want_active
        emp.save(update_fields=['is_active', 'updated_at'])
        if emp.trainer_profile_id:
            TrainerProfile.objects.filter(trainer_id=emp.trainer_profile_id).update(
                is_active=want_active,
                trainer_status='active' if want_active else 'inactive',
            )
    state = 'activated' if want_active else 'deactivated'
    messages.success(request, f'Employee "{emp.full_name}" {state}.')
    return redirect('admin_panel_employees')


# ==========================================
#  ADMIN — STUDENT PROFILE, EDIT & BRANCH TRANSFER
# ==========================================

@admin_session_required
def admin_panel_student_detail(request, student_id):
    admin_prof = request.admin_profile
    student = get_object_or_404(
        StudentProfile.objects.select_related('branch').only(
            'student_id', 'student_fullname', 'student_username', 'student_email',
            'reference', 'is_active', 'created_at', 'branch__branch_id',
            'branch__branch_name', 'branch__branch_code', 'branch__city',
        ),
        student_id=student_id,
        created_by_admin=admin_prof,
    )

    enrollments = list(
        BatchEnrollment.objects.filter(student=student)
        .select_related('batch', 'batch__course', 'batch__trainer', 'batch__branch')
        .only(
            'id', 'status', 'enrolled_at',
            'batch__batch_id', 'batch__batch_title', 'batch__batch_status', 'batch__batch_timing',
            'batch__is_active', 'batch__deactivation_reason',
            'batch__course__course_title', 'batch__trainer__trainer_full_name',
            'batch__branch__branch_name',
        )
        .order_by('-enrolled_at')
    )

    batch_ids = [e.batch_id for e in enrollments]
    subcourse_rows = list(
        BatchSubCourse.objects.filter(batch_id__in=batch_ids)
        .values('batch_id', 'subcourse__name', 'is_completed')
    )
    subcourses_by_batch = {}
    for row in subcourse_rows:
        subcourses_by_batch.setdefault(row['batch_id'], []).append(row)

    for e in enrollments:
        e.subcourse_list = subcourses_by_batch.get(e.batch_id, [])

    att_summary = Attendance.objects.filter(student=student).aggregate(
        total=Count('attendance_id'),
        present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
        avg_pct=Avg('attendance_percentage'),
        total_mins=Sum('total_attended_minutes'),
    )
    recent_attendance = list(
        Attendance.objects.filter(student=student)
        .values(
            'attendance_status', 'attendance_percentage', 'total_attended_minutes',
            'live_class__session_title', 'live_class__scheduled_date', 'live_class__batch__batch_title',
        )
        .order_by('-live_class__scheduled_date')[:15]
    )
    transfer_history = list(
        StudentBranchTransfer.objects.filter(student=student)
        .values(
            'transfer_id', 'from_branch__branch_name', 'to_branch__branch_name',
            'reason', 'transferred_at', 'transferred_by_admin__admin_fullname',
        )
        .order_by('-transferred_at')
    )
    batch_transfer_logs = list(
        StudentBatchTransferLog.objects.filter(student=student, created_by_admin=admin_prof)
        .values(
            'log_id', 'from_batch_id', 'to_batch_id', 'from_batch_title', 'to_batch_title',
            'move_type', 'reason', 'moved_by_name', 'moved_by_role', 'moved_at',
        )
        .order_by('-moved_at')[:30]
    )
    student_status_logs = list(
        StudentStatusLog.objects.filter(student=student)
        .values('log_id', 'action', 'reason', 'acted_by_name', 'acted_by_role', 'acted_at')
        .order_by('-acted_at')[:25]
    )
    exam_attempts = list(
        StudentTopicAttempt.objects.filter(student=student)
        .values(
            'attempt_id', 'correct_answers', 'marks_obtained', 'total_questions', 'percentage', 'submitted_at',
            'activated_topic__topic__title', 'activated_topic__batch__batch_title',
        )
        .order_by('-submitted_at')[:15]
    )

    sc_tracking = compute_student_subcourse_tracking([student.student_id])[student.student_id]

    return render(request, 'admin_meet/admin-student-detail.html', {
        'admin_profile': admin_prof,
        'active_nav': 'students',
        'student': student,
        'enrollments': enrollments,
        'subcourse_tracking': sc_tracking,
        'available_subcourses': get_available_subcourses_for_admin(admin_prof),
        'att_summary': {
            'total': att_summary['total'] or 0,
            'present': att_summary['present'] or 0,
            'avg_pct': round(float(att_summary['avg_pct']), 1) if att_summary['avg_pct'] is not None else 0.0,
            'total_mins': att_summary['total_mins'] or 0,
        },
        'recent_attendance': recent_attendance,
        'transfer_history': transfer_history,
        'batch_transfer_logs': batch_transfer_logs,
        'student_status_logs': student_status_logs,
        'exam_attempts': exam_attempts,
        'branches': get_admin_branch_choices(admin_prof),
    })


@admin_session_required
@require_POST
def admin_panel_student_edit(request, student_id):
    admin_prof = request.admin_profile
    student = get_object_or_404(StudentProfile, student_id=student_id, created_by_admin=admin_prof)

    fullname = (request.POST.get('student_fullname') or '').strip()
    email = (request.POST.get('student_email') or '').strip()
    reference = (request.POST.get('reference') or '').strip()
    new_password = request.POST.get('student_password') or ''
    branch_id = (request.POST.get('branch_id') or '').strip()
    next_view = (request.POST.get('next') or 'list').strip()

    if not fullname or not email:
        messages.error(request, 'Student name and email are required.')
        return redirect('admin_panel_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('admin_panel_students')

    email_owner = find_existing_email_owner(email, exclude_student_id=student.student_id)
    if email_owner is not None:
        messages.error(request, f'Email "{email}" is already used by a {email_owner}.')
        return redirect('admin_panel_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('admin_panel_students')

    target_branch = (
        Branch.objects.filter(branch_id=branch_id, created_by_admin=admin_prof).first()
        if branch_id else None
    )

    with transaction.atomic():
        old_branch = student.branch
        student.student_fullname = fullname
        student.student_email = email
        student.reference = reference or None
        if new_password:
            student.student_password = hash_password(new_password)
            student.encrypted_password = encrypt_admin_password(new_password)
        branch_changed = (old_branch.branch_id if old_branch else None) != (target_branch.branch_id if target_branch else None)
        student.branch = target_branch
        student.save()

        if request.POST.get('subcourses_submitted') == '1':
            enrolled_sc_ids = request.POST.getlist('enrolled_subcourse_ids')
            valid_scs = SubCourse.objects.filter(
                Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof),
                subcourse_id__in=enrolled_sc_ids,
                is_active=True,
            )
            student.enrolled_subcourses.set(valid_scs)

        if branch_changed:
            StudentBranchTransfer.objects.create(
                student=student,
                from_branch=old_branch,
                to_branch=target_branch,
                transferred_by_admin=admin_prof,
                reason='Updated via Admin Student Edit',
            )

    messages.success(request, f'Student "{student.student_fullname}" updated successfully.')
    if next_view == 'detail':
        return redirect('admin_panel_student_detail', student_id=student.student_id)
    return redirect('admin_panel_students')


@admin_session_required
@require_POST
def admin_panel_student_transfer(request, student_id):
    """Transfer a student to another branch while preserving all enrollments, attendance, and exam history."""
    admin_prof = request.admin_profile
    student = get_object_or_404(StudentProfile, student_id=student_id, created_by_admin=admin_prof)
    to_branch_id = (request.POST.get('to_branch_id') or '').strip()
    reason = (request.POST.get('reason') or '').strip()
    next_view = (request.POST.get('next') or 'detail').strip()

    to_branch = (
        Branch.objects.filter(branch_id=to_branch_id, created_by_admin=admin_prof, is_active=True).first()
        if to_branch_id else None
    )
    if to_branch is None:
        messages.error(request, 'Please select a valid active target branch for transfer.')
        return redirect('admin_panel_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('admin_panel_students')

    if student.branch_id == to_branch.branch_id:
        messages.info(request, f'"{student.student_fullname}" is already assigned to {to_branch.branch_name}.')
        return redirect('admin_panel_student_detail', student_id=student.student_id) if next_view == 'detail' else redirect('admin_panel_students')

    with transaction.atomic():
        old_branch = student.branch
        student.branch = to_branch
        student.save(update_fields=['branch'])
        StudentBranchTransfer.objects.create(
            student=student,
            from_branch=old_branch,
            to_branch=to_branch,
            transferred_by_admin=admin_prof,
            reason=reason or 'Admin Branch Transfer',
        )

    old_label = old_branch.branch_name if old_branch else 'Unassigned'
    messages.success(
        request,
        f'Transferred "{student.student_fullname}" from {old_label} to {to_branch.branch_name}. All historical records were preserved.',
    )
    if next_view == 'detail':
        return redirect('admin_panel_student_detail', student_id=student.student_id)
    return redirect('admin_panel_students')
