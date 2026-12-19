"""
Column-projected ORM query services (.values(), .values_list(), .only())
for Admin Panel & Branch Manager Panel analytics, trainer schedule conflict
detection, trainer free-slot calculation, and Trainer <-> Employee synchronization.
"""

from datetime import time

from django.db.models import Avg, Count, Max, Min, Q

from admin_meet.models import (
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    CourseCurriculum,
    LiveClass,
    SubCourse,
)
from admin_meet.schedule_utils import DAYS_MAP
from branch.models import Branch, Employee
from student.models import StudentProfile
from trainer.models import TrainerProfile


def _safe_float(val, default=0.0) -> float:
    if val is None:
        return default
    return round(float(val), 2)


def get_admin_branch_choices(admin_profile):
    """Lightweight dropdown list of branches using .values()."""
    return list(
        Branch.objects.filter(created_by_admin=admin_profile)
        .values('branch_id', 'branch_name', 'branch_code', 'is_active')
        .order_by('branch_name')
    )


def build_dashboard_analytics(admin_profile, branch_id=None) -> dict:
    """
    Compute all 12 KPIs, 6 breakdown sections, and Chart.js datasets strictly from
    live database records using .values() / .values_list() / aggregate(Count(..., distinct=True)).
    When branch_id is supplied, EVERY metric & chart filters to that branch only.
    """
    branches_qs = Branch.objects.filter(created_by_admin=admin_profile)
    trainers_qs = TrainerProfile.objects.filter(created_by_admin=admin_profile)
    students_qs = StudentProfile.objects.filter(created_by_admin=admin_profile)
    batches_qs = Batch.objects.filter(created_by_admin=admin_profile)
    live_qs = LiveClass.objects.filter(created_by_admin=admin_profile)
    att_qs = Attendance.objects.filter(created_by_admin=admin_profile)

    if branch_id:
        branches_qs = branches_qs.filter(branch_id=branch_id)
        trainers_qs = trainers_qs.filter(branch_id=branch_id)
        students_qs = students_qs.filter(branch_id=branch_id)
        batches_qs = batches_qs.filter(branch_id=branch_id)
        live_qs = live_qs.filter(batch__branch_id=branch_id)
        att_qs = att_qs.filter(live_class__batch__branch_id=branch_id)

    total_branches = branches_qs.count()
    active_branches = branches_qs.filter(is_active=True).count()
    total_trainers = trainers_qs.values('trainer_id').distinct().count()
    student_branch_pairs = list(students_qs.values('student_id', 'branch_id'))
    total_students = len(student_branch_pairs)
    active_students = students_qs.filter(is_active=True).values('student_id').distinct().count()

    # Completed students: students who have completed ALL their enrolled subcourses
    # with zero ongoing and zero unallocated subcourses remaining.
    completed_student_ids = get_fully_completed_student_ids([r['student_id'] for r in student_branch_pairs])
    completed_students = len(completed_student_ids)

    total_batches = batches_qs.values('batch_id').distinct().count()
    ongoing_batches = batches_qs.filter(batch_status='on_going').values('batch_id').distinct().count()
    completed_batches = batches_qs.filter(batch_status='completed').values('batch_id').distinct().count()

    if branch_id:
        total_courses = batches_qs.values('course_id').distinct().count()
        total_subcourses = (
            BatchSubCourse.objects.filter(batch__created_by_admin=admin_profile, batch__branch_id=branch_id)
            .values('subcourse_id')
            .distinct()
            .count()
        )
    else:
        total_courses = (
            CourseCurriculum.objects.filter(created_by_admin=admin_profile)
            .values('course_id')
            .distinct()
            .count()
        )
        total_subcourses = (
            SubCourse.objects.filter(Q(created_by_admin=admin_profile) | Q(created_by_admin__isnull=True))
            .values('subcourse_id')
            .distinct()
            .count()
        )

    sessions_conducted = live_qs.filter(status__in=['completed', 'active']).values('class_id').distinct().count()
    total_sessions_all = live_qs.values('class_id').distinct().count()

    att_agg = att_qs.aggregate(
        avg_att=Avg('attendance_percentage'),
        high_att=Max('attendance_percentage'),
        low_att=Min('attendance_percentage'),
        total_records=Count('attendance_id', distinct=True),
        present_count=Count('attendance_id', filter=Q(attendance_status='present'), distinct=True),
        late_count=Count('attendance_id', filter=Q(attendance_status='late'), distinct=True),
        partial_count=Count('attendance_id', filter=Q(attendance_status='partial'), distinct=True),
        absent_count=Count('attendance_id', filter=Q(attendance_status='absent'), distinct=True),
    )

    avg_attendance = _safe_float(att_agg['avg_att'])
    highest_attendance = _safe_float(att_agg['high_att'])
    lowest_attendance = _safe_float(att_agg['low_att'])

    # Identify the students securing the highest and lowest attendance
    # (breaking ties on max/min session mark using each student's overall average attendance)
    per_student_att = list(
        att_qs.values(
            'student_id',
            'student__student_fullname',
            'student__branch__branch_name',
        ).annotate(
            max_pct=Max('attendance_percentage'),
            min_pct=Min('attendance_percentage'),
            avg_pct=Avg('attendance_percentage'),
        )
    )

    highest_att_row = (
        max(
            per_student_att,
            key=lambda r: (
                float(r['max_pct'] or 0),
                float(r['avg_pct'] or 0),
            ),
        )
        if per_student_att else None
    )
    lowest_att_row = (
        min(
            per_student_att,
            key=lambda r: (
                float(r['min_pct']) if r['min_pct'] is not None else 101.0,
                float(r['avg_pct']) if r['avg_pct'] is not None else 101.0,
            ),
        )
        if per_student_att else None
    )

    def _resolve_att_branch(row):
        if not row:
            return ''
        if row.get('student__branch__branch_name'):
            return row['student__branch__branch_name']
        b_name = (
            att_qs.filter(student_id=row['student_id'], live_class__batch__branch__isnull=False)
            .values_list('live_class__batch__branch__branch_name', flat=True)
            .first()
        )
        return b_name or 'Central'

    highest_attendance_student = highest_att_row['student__student_fullname'] if highest_att_row else ''
    highest_attendance_student_id = str(highest_att_row['student_id']) if highest_att_row else ''
    highest_attendance_branch = _resolve_att_branch(highest_att_row)

    lowest_attendance_student = lowest_att_row['student__student_fullname'] if lowest_att_row else ''
    lowest_attendance_student_id = str(lowest_att_row['student_id']) if lowest_att_row else ''
    lowest_attendance_branch = _resolve_att_branch(lowest_att_row)

    # Branch-wise breakdown rows (column-projected via .values())
    branch_rows = list(
        branches_qs.values(
            'branch_id', 'branch_name', 'branch_code', 'city', 'is_active',
            'branch_manager__full_name',
        ).order_by('branch_name')
    )

    trainer_by_branch = {
        row['branch_id']: row
        for row in trainers_qs.values('branch_id').annotate(
            total=Count('trainer_id', distinct=True),
            active=Count('trainer_id', filter=Q(is_active=True, trainer_status='active'), distinct=True),
        )
    }
    student_by_branch = {
        row['branch_id']: row
        for row in students_qs.values('branch_id').annotate(
            total=Count('student_id', distinct=True),
            active=Count('student_id', filter=Q(is_active=True), distinct=True),
        )
    }
    completed_by_branch: dict = {}
    for row in student_branch_pairs:
        if row['student_id'] in completed_student_ids:
            bid = row['branch_id']
            completed_by_branch[bid] = completed_by_branch.get(bid, 0) + 1
    active_batch_filter = Q(is_active=True) & ~Q(batch_status='completed')
    batch_by_branch = {
        row['branch_id']: row
        for row in batches_qs.values('branch_id').annotate(
            total=Count('batch_id', distinct=True),
            active=Count('batch_id', filter=active_batch_filter, distinct=True),
            ongoing=Count('batch_id', filter=Q(is_active=True, batch_status='on_going'), distinct=True),
            completed=Count('batch_id', filter=Q(batch_status='completed'), distinct=True),
            courses=Count('course_id', distinct=True),
            active_courses=Count('course_id', filter=active_batch_filter, distinct=True),
        )
    }
    att_by_branch = {
        row['live_class__batch__branch_id']: row
        for row in att_qs.values('live_class__batch__branch_id').annotate(
            avg=Avg('attendance_percentage'),
            high=Max('attendance_percentage'),
            low=Min('attendance_percentage'),
            records=Count('attendance_id', distinct=True),
        )
    }
    sessions_by_branch = {
        row['batch__branch_id']: row['cnt']
        for row in live_qs.filter(status__in=['completed', 'active'])
        .values('batch__branch_id')
        .annotate(cnt=Count('class_id', distinct=True))
    }

    branch_breakdown = []
    for b in branch_rows:
        bid = b['branch_id']
        tr_stat = trainer_by_branch.get(bid, {})
        st_stat = student_by_branch.get(bid, {})
        bt_stat = batch_by_branch.get(bid, {})
        at_stat = att_by_branch.get(bid, {})
        branch_breakdown.append({
            'branch_id': str(bid),
            'branch_name': b['branch_name'],
            'branch_code': b['branch_code'],
            'city': b['city'] or '—',
            'is_active': b['is_active'],
            'manager_name': b['branch_manager__full_name'] or 'Unassigned',
            'trainers': tr_stat.get('total', 0),
            'active_trainers': tr_stat.get('active', 0),
            'students': st_stat.get('total', 0),
            'active_students': st_stat.get('active', 0),
            'completed_students': completed_by_branch.get(bid, 0),
            'courses': bt_stat.get('courses', 0),
            'active_courses': bt_stat.get('active_courses', 0),
            'batches': bt_stat.get('total', 0),
            'active_batches': bt_stat.get('active', 0),
            'ongoing_batches': bt_stat.get('ongoing', 0),
            'completed_batches': bt_stat.get('completed', 0),
            'sessions': sessions_by_branch.get(bid, 0),
            'avg_attendance': _safe_float(at_stat.get('avg')),
            'high_attendance': _safe_float(at_stat.get('high')),
            'low_attendance': _safe_float(at_stat.get('low')),
            'attendance_records': at_stat.get('records', 0),
        })

    # Include Unassigned bucket when viewing All Branches if legacy unassigned records exist
    if not branch_id:
        un_tr_stat = trainer_by_branch.get(None, {})
        un_tr = un_tr_stat.get('total', 0)
        un_st = student_by_branch.get(None, {}).get('total', 0)
        un_bt_stat = batch_by_branch.get(None, {})
        un_bt = un_bt_stat.get('total', 0)
        if un_tr or un_st or un_bt:
            un_at = att_by_branch.get(None, {})
            branch_breakdown.append({
                'branch_id': '',
                'branch_name': 'Unassigned / Central',
                'branch_code': 'CENTRAL',
                'city': '—',
                'is_active': True,
                'manager_name': 'Institute Admin',
                'trainers': un_tr,
                'active_trainers': un_tr_stat.get('active', 0),
                'students': un_st,
                'active_students': student_by_branch.get(None, {}).get('active', 0),
                'completed_students': completed_by_branch.get(None, 0),
                'courses': un_bt_stat.get('courses', 0),
                'active_courses': un_bt_stat.get('active_courses', 0),
                'batches': un_bt,
                'active_batches': un_bt_stat.get('active', 0),
                'ongoing_batches': un_bt_stat.get('ongoing', 0),
                'completed_batches': un_bt_stat.get('completed', 0),
                'sessions': sessions_by_branch.get(None, 0),
                'avg_attendance': _safe_float(un_at.get('avg')),
                'high_attendance': _safe_float(un_at.get('high')),
                'low_attendance': _safe_float(un_at.get('low')),
                'attendance_records': un_at.get('records', 0),
            })

    # Subcourse breakdown using .values()
    subcourse_qs = SubCourse.objects.filter(
        Q(created_by_admin=admin_profile) | Q(created_by_admin__isnull=True)
    )
    if branch_id:
        subcourse_qs = subcourse_qs.filter(batch_mappings__batch__branch_id=branch_id)
    subcourse_breakdown = list(
        subcourse_qs.values('subcourse_id', 'name', 'course__course_title', 'is_active')
        .annotate(
            topic_count=Count('topics__topic_id', distinct=True),
            question_count=Count('question_bank__question_id', distinct=True),
            batch_count=Count(
                'batch_mappings__batch_id',
                filter=Q(batch_mappings__batch__created_by_admin=admin_profile)
                & (Q(batch_mappings__batch__branch_id=branch_id) if branch_id else Q()),
                distinct=True,
            ),
        )
        .order_by('name')[:15]
    )

    chart_payload = {
        'branch_labels': [r['branch_name'] for r in branch_breakdown],
        'branch_students': [r['active_students'] for r in branch_breakdown],
        'branch_trainers': [r['active_trainers'] for r in branch_breakdown],
        'branch_batches': [r['active_batches'] for r in branch_breakdown],
        'branch_courses': [r['active_courses'] for r in branch_breakdown],
        'branch_active_students': [r['active_students'] for r in branch_breakdown],
        'branch_active_trainers': [r['active_trainers'] for r in branch_breakdown],
        'branch_active_batches': [r['active_batches'] for r in branch_breakdown],
        'branch_active_courses': [r['active_courses'] for r in branch_breakdown],
        'branch_avg_attendance': [r['avg_attendance'] for r in branch_breakdown],
        'attendance_status_labels': ['Present', 'Late', 'Partial', 'Absent'],
        'attendance_status_counts': [
            att_agg['present_count'] or 0,
            att_agg['late_count'] or 0,
            att_agg['partial_count'] or 0,
            att_agg['absent_count'] or 0,
        ],
    }

    return {
        'kpis': {
            'total_branches': total_branches,
            'active_branches': active_branches,
            'total_trainers': total_trainers,
            'total_students': total_students,
            'active_students': active_students,
            'completed_students': completed_students,
            'total_courses': total_courses,
            'total_subcourses': total_subcourses,
            'total_batches': total_batches,
            'ongoing_batches': ongoing_batches,
            'completed_batches': completed_batches,
            'sessions_conducted': sessions_conducted,
            'total_sessions_all': total_sessions_all,
            'avg_attendance': avg_attendance,
            'highest_attendance': highest_attendance,
            'highest_attendance_student': highest_attendance_student,
            'highest_attendance_student_id': highest_attendance_student_id,
            'highest_attendance_branch': highest_attendance_branch,
            'lowest_attendance': lowest_attendance,
            'lowest_attendance_student': lowest_attendance_student,
            'lowest_attendance_student_id': lowest_attendance_student_id,
            'lowest_attendance_branch': lowest_attendance_branch,
            'attendance_records': att_agg['total_records'] or 0,
            'present_count': att_agg['present_count'] or 0,
            'late_count': att_agg['late_count'] or 0,
            'partial_count': att_agg['partial_count'] or 0,
            'absent_count': att_agg['absent_count'] or 0,
        },
        'branch_breakdown': branch_breakdown,
        'subcourse_breakdown': subcourse_breakdown,
        'chart_payload': chart_payload,
    }


def _days_set_for_code(batch_days: str) -> set[int]:
    return DAYS_MAP.get(batch_days or 'daily', DAYS_MAP['daily'])[0]


def _times_overlap(s1: time, e1: time, s2: time, e2: time) -> bool:
    if not (s1 and e1 and s2 and e2):
        return False
    return s1 < e2 and s2 < e1


def check_trainer_schedule_conflict(
    trainer_id,
    start_time: time | None,
    end_time: time | None,
    batch_days: str = 'daily',
    exclude_batch_id=None,
) -> dict | None:
    """
    Check if a trainer already has an active (started_soon/on_going) batch whose
    days and time slot overlap with [start_time, end_time] on batch_days.
    Uses .values() to read only scheduling columns.
    Returns conflicting batch dict or None.
    """
    if not trainer_id or not start_time or not end_time:
        return None

    qs = Batch.objects.filter(
        trainer_id=trainer_id,
        batch_status__in=['started_soon', 'on_going'],
        is_active=True,
        start_time__isnull=False,
        end_time__isnull=False,
    ).values('batch_id', 'batch_title', 'start_time', 'end_time', 'batch_days', 'batch_timing')

    if exclude_batch_id:
        qs = qs.exclude(batch_id=exclude_batch_id)

    target_days = _days_set_for_code(batch_days)
    for row in qs:
        existing_days = _days_set_for_code(row['batch_days'])
        if target_days.intersection(existing_days) and _times_overlap(
            start_time, end_time, row['start_time'], row['end_time']
        ):
            return row
    return None


def compute_trainer_free_slots(trainer_id) -> dict:
    """
    Compute a trainer's busy schedule windows and free working slots (07:00 - 21:00)
    from active batches using .values().
    """
    active_batches = list(
        Batch.objects.filter(
            trainer_id=trainer_id,
            batch_status__in=['started_soon', 'on_going'],
            is_active=True,
        )
        .values('batch_id', 'batch_title', 'start_time', 'end_time', 'batch_days', 'batch_timing')
        .order_by('start_time')
    )

    intervals = []
    for b in active_batches:
        if b['start_time'] and b['end_time'] and b['end_time'] > b['start_time']:
            intervals.append((b['start_time'], b['end_time']))

    intervals.sort(key=lambda x: x[0])
    merged = []
    for st, en in intervals:
        if not merged or st > merged[-1][1]:
            merged.append([st, en])
        else:
            if en > merged[-1][1]:
                merged[-1][1] = en

    day_start = time(7, 0)
    day_end = time(21, 0)
    free_slots = []
    cursor = day_start
    for st, en in merged:
        if st > cursor:
            free_slots.append(f"{cursor.strftime('%I:%M %p')} - {st.strftime('%I:%M %p')}")
        if en > cursor:
            cursor = en
    if cursor < day_end:
        free_slots.append(f"{cursor.strftime('%I:%M %p')} - {day_end.strftime('%I:%M %p')}")

    return {
        'busy_batches': active_batches,
        'free_slots': free_slots,
    }


def get_admin_trainer_schedules_payload(admin_profile, exclude_batch_id=None, branch_id=None) -> list[dict]:
    """
    Build a column-projected (.values() only) list of active trainers for an admin
    (optionally scoped to a single branch), grouped with each trainer's branch,
    existing active/upcoming batch timings, and computed free time slots (07:00 - 21:00)
    in 2 flat SQL queries (no N+1).
    """
    trainers_qs = TrainerProfile.objects.filter(created_by_admin=admin_profile, trainer_status='active')
    if branch_id:
        trainers_qs = trainers_qs.filter(branch_id=branch_id)
    trainers = list(
        trainers_qs
        .values(
            'trainer_id', 'trainer_full_name', 'trainer_username',
            'branch_id', 'branch__branch_name',
        )
        .order_by('trainer_full_name')
    )
    trainer_ids = [t['trainer_id'] for t in trainers]

    batches_qs = Batch.objects.filter(
        created_by_admin=admin_profile,
        trainer_id__in=trainer_ids,
        batch_status__in=['started_soon', 'on_going'],
        is_active=True,
    )
    if exclude_batch_id:
        batches_qs = batches_qs.exclude(batch_id=exclude_batch_id)

    batch_rows = list(
        batches_qs.values(
            'batch_id', 'trainer_id', 'batch_title', 'batch_timing',
            'batch_days', 'start_time', 'end_time', 'batch_status',
            'branch__branch_name',
        ).order_by('start_time', 'batch_title')
    )

    batches_by_trainer: dict = {}
    for b in batch_rows:
        batches_by_trainer.setdefault(b['trainer_id'], []).append(b)

    days_labels = dict(Batch.DAYS_CHOICES)
    status_labels = dict(Batch.STATUS_CHOICES)
    day_start = time(7, 0)
    day_end = time(21, 0)

    payload = []
    for t in trainers:
        tid = t['trainer_id']
        t_batches = batches_by_trainer.get(tid, [])

        intervals = []
        serialized_batches = []
        for b in t_batches:
            st, en = b['start_time'], b['end_time']
            if st and en and en > st:
                intervals.append((st, en))
            timing_text = b['batch_timing'] or (
                f"{days_labels.get(b['batch_days'], 'Daily')} • {st.strftime('%I:%M %p')} - {en.strftime('%I:%M %p')}"
                if st and en else 'Timing not set'
            )
            serialized_batches.append({
                'batch_id': str(b['batch_id']),
                'batch_title': b['batch_title'],
                'batch_timing': timing_text,
                'batch_days': b['batch_days'] or 'daily',
                'batch_days_label': days_labels.get(b['batch_days'], 'Daily'),
                'start_hhmm': st.strftime('%H:%M') if st else '',
                'end_hhmm': en.strftime('%H:%M') if en else '',
                'batch_status': status_labels.get(b['batch_status'], b['batch_status']),
                'branch_name': b['branch__branch_name'] or 'Central',
            })

        intervals.sort(key=lambda x: x[0])
        merged = []
        for st, en in intervals:
            if not merged or st > merged[-1][1]:
                merged.append([st, en])
            elif en > merged[-1][1]:
                merged[-1][1] = en

        free_slots = []
        cursor = day_start
        for st, en in merged:
            if st > cursor:
                free_slots.append(f"{cursor.strftime('%I:%M %p')} - {st.strftime('%I:%M %p')}")
            if en > cursor:
                cursor = en
        if cursor < day_end:
            free_slots.append(f"{cursor.strftime('%I:%M %p')} - {day_end.strftime('%I:%M %p')}")

        payload.append({
            'trainer_id': str(tid),
            'full_name': t['trainer_full_name'],
            'username': t['trainer_username'],
            'branch_id': str(t['branch_id']) if t['branch_id'] else '',
            'branch_name': t['branch__branch_name'] or 'Central / Unassigned',
            'batches': serialized_batches,
            'free_slots': free_slots,
        })

    return payload


def sync_trainer_employee(trainer: TrainerProfile, admin_profile=None, raw_password: str = '') -> Employee | None:
    """
    Keep a single unified Employee record synchronized with a TrainerProfile
    (designation='trainer') without duplicating trainer credentials.
    """
    from admin_meet.session_auth import encrypt_admin_password

    owner = admin_profile or trainer.created_by_admin
    if owner is None:
        return None
    emp = Employee.objects.filter(trainer_profile=trainer).first()
    if emp is None:
        emp = Employee.objects.filter(username=trainer.trainer_username).first()
    if emp is None:
        emp = Employee.objects.filter(email__iexact=trainer.trainer_email).first()

    enc_pw = encrypt_admin_password(raw_password) if raw_password else ''

    if emp is None:
        return Employee.objects.create(
            created_by_admin=owner,
            branch=trainer.branch,
            trainer_profile=trainer,
            full_name=trainer.trainer_full_name,
            username=trainer.trainer_username,
            email=trainer.trainer_email,
            mobile=trainer.trainer_mobile or '',
            password=trainer.trainer_password,
            encrypted_password=enc_pw,
            designation='trainer',
            department='Training',
            skills=list(trainer.trainer_skills or []),
            experience=trainer.trainer_experience or 0,
            qualification=trainer.trainer_qualification or '',
            join_date=trainer.created_at.date() if trainer.created_at else None,
            is_active=trainer.is_active,
        )

    emp.created_by_admin = owner
    emp.branch = trainer.branch
    emp.trainer_profile = trainer
    emp.full_name = trainer.trainer_full_name
    emp.mobile = trainer.trainer_mobile or ''
    emp.designation = 'trainer'
    emp.skills = list(trainer.trainer_skills or [])
    emp.experience = trainer.trainer_experience or 0
    emp.qualification = trainer.trainer_qualification or ''
    emp.is_active = trainer.is_active
    upd_fields = [
        'created_by_admin', 'branch', 'trainer_profile', 'full_name',
        'mobile', 'designation', 'skills', 'experience', 'qualification',
        'is_active', 'updated_at',
    ]
    if enc_pw:
        emp.encrypted_password = enc_pw
        upd_fields.append('encrypted_password')
    emp.save(update_fields=upd_fields)
    return emp


def compute_student_subcourse_tracking(student_ids, branch_id=None) -> dict:
    """
    Compute ongoing, completed, and unallocated subcourses for a list of student_ids
    in 3 flat column-projected (.values()) SQL queries (zero N+1).

    Returns {student_id: {
        'enrolled_ids': [str, ...],
        'enrolled': [{'subcourse_id': str, 'name': str}, ...],
        'ongoing': [{'subcourse_id': str, 'name': str}, ...],
        'completed': [{'subcourse_id': str, 'name': str}, ...],
        'unallocated': [{'subcourse_id': str, 'name': str}, ...],
    }}.
    """
    sids = list(student_ids)
    result = {
        sid: {
            'enrolled_ids': [],
            'enrolled': [],
            'ongoing': [],
            'completed': [],
            'unallocated': [],
        }
        for sid in sids
    }
    if not sids:
        return result

    # 1. Enrolled subcourses selected at registration / profile edit
    enrolled_by_st: dict = {}
    through_model = StudentProfile.enrolled_subcourses.through
    for row in (
        through_model.objects.filter(studentprofile_id__in=sids)
        .values('studentprofile_id', 'subcourse_id', 'subcourse__name')
        .order_by('subcourse__name')
    ):
        enrolled_by_st.setdefault(row['studentprofile_id'], {})[row['subcourse_id']] = row['subcourse__name']

    # 2. Student batch enrollments (active or completed)
    enr_qs = BatchEnrollment.objects.filter(
        student_id__in=sids,
        status__in=['active', 'completed'],
    )
    if branch_id:
        enr_qs = enr_qs.filter(batch__branch_id=branch_id)

    enr_rows = list(
        enr_qs.values('student_id', 'batch_id', 'status', 'batch__batch_status', 'batch__is_active')
    )
    batch_ids = list({r['batch_id'] for r in enr_rows})

    # 3. BatchSubCourse mappings for those batches
    bsc_by_batch: dict = {}
    if batch_ids:
        for row in (
            BatchSubCourse.objects.filter(batch_id__in=batch_ids)
            .values('batch_id', 'subcourse_id', 'subcourse__name', 'is_completed')
            .order_by('subcourse__name')
        ):
            bsc_by_batch.setdefault(row['batch_id'], []).append(row)

    completed_by_st: dict = {}
    ongoing_by_st: dict = {}
    for enr in enr_rows:
        sid = enr['student_id']
        batch_done = enr['status'] == 'completed' or enr['batch__batch_status'] == 'completed'
        batch_active = bool(enr.get('batch__is_active', True))
        for bsc in bsc_by_batch.get(enr['batch_id'], []):
            sc_id = bsc['subcourse_id']
            sc_name = bsc['subcourse__name']
            if batch_done or bsc['is_completed']:
                completed_by_st.setdefault(sid, {})[sc_id] = sc_name
            elif batch_active:
                ongoing_by_st.setdefault(sid, {})[sc_id] = sc_name

    for sid in sids:
        enr_map = enrolled_by_st.get(sid, {})
        comp_map = completed_by_st.get(sid, {})
        # If a subcourse is already completed in any batch, exclude it from ongoing
        ong_map = {k: v for k, v in ongoing_by_st.get(sid, {}).items() if k not in comp_map}
        unalloc_map = {
            k: v for k, v in enr_map.items()
            if k not in comp_map and k not in ong_map
        }

        result[sid] = {
            'enrolled_ids': [str(k) for k in enr_map.keys()],
            'enrolled': sorted(
                [{'subcourse_id': str(k), 'name': v} for k, v in enr_map.items()],
                key=lambda x: x['name'].lower(),
            ),
            'ongoing': sorted(
                [{'subcourse_id': str(k), 'name': v} for k, v in ong_map.items()],
                key=lambda x: x['name'].lower(),
            ),
            'completed': sorted(
                [{'subcourse_id': str(k), 'name': v} for k, v in comp_map.items()],
                key=lambda x: x['name'].lower(),
            ),
            'unallocated': sorted(
                [{'subcourse_id': str(k), 'name': v} for k, v in unalloc_map.items()],
                key=lambda x: x['name'].lower(),
            ),
        }

    return result


def get_fully_completed_student_ids(student_ids) -> set:
    """
    Return the set of student_ids who have fully completed their course:
      - If the student has enrolled subcourses selected: ALL enrolled subcourses must be
        completed, with ZERO ongoing and ZERO unallocated subcourses remaining.
      - If the student has no enrolled_subcourses selected (legacy profile):
        * When subcourses are tracked via batches: at least 1 completed subcourse,
          ZERO ongoing subcourses, and ZERO active (non-completed) batch enrollments.
        * When no subcourses are mapped on any batch: at least 1 completed batch enrollment
          and ZERO active (non-completed) batch enrollments.
    """
    sids = list(dict.fromkeys(student_ids))
    if not sids:
        return set()

    tracking = compute_student_subcourse_tracking(sids, branch_id=None)

    has_completed_batch: set = set()
    has_active_batch: set = set()
    for enr in BatchEnrollment.objects.filter(
        student_id__in=sids,
        status__in=['active', 'completed'],
    ).values('student_id', 'status', 'batch__batch_status', 'batch__is_active'):
        sid = enr['student_id']
        if enr['status'] == 'completed' or enr['batch__batch_status'] == 'completed':
            has_completed_batch.add(sid)
        elif enr['batch__is_active']:
            has_active_batch.add(sid)

    fully_completed: set = set()
    for sid in sids:
        tr = tracking.get(sid, {})
        enrolled = tr.get('enrolled', [])
        completed = tr.get('completed', [])
        ongoing = tr.get('ongoing', [])
        unallocated = tr.get('unallocated', [])

        if enrolled:
            if completed and not ongoing and not unallocated:
                fully_completed.add(sid)
        elif completed or ongoing:
            if completed and not ongoing and not unallocated and sid not in has_active_batch:
                fully_completed.add(sid)
        else:
            if sid in has_completed_batch and sid not in has_active_batch:
                fully_completed.add(sid)

    return fully_completed


def compute_branch_subcourse_demand(admin_profile, branch) -> dict:
    """
    For a Branch Manager's assigned branch, compute batch-planning demand strictly from
    this branch's active students using column-projected (.values()) queries:
      1. subcourse_rows: per-subcourse counts of students Waiting (unallocated),
         Ongoing (in an active batch, not completed yet), and Total Still Not Completed,
         plus the exact waiting student list and pre-select IDs to launch a new batch.
      2. common_waiting_groups: groups of >= 2 common students who are waiting for the
         same >= 2 subcourses together (maximal overlapping subcourse combinations).
      3. multi_waiting_students: every active branch student currently waiting for >= 2
         unallocated subcourses, with their exact waiting subcourse names.
    """
    students = list(
        StudentProfile.objects.filter(
            created_by_admin=admin_profile,
            branch=branch,
            is_active=True,
        )
        .values('student_id', 'student_fullname', 'student_username')
        .order_by('student_fullname')
    )
    if not students:
        return {
            'subcourse_rows': [],
            'common_waiting_groups': [],
            'multi_waiting_students': [],
            'total_waiting_students': 0,
            'total_not_completed_entries': 0,
        }

    st_by_id = {s['student_id']: s for s in students}
    tracking = compute_student_subcourse_tracking(
        [s['student_id'] for s in students],
        branch_id=branch.branch_id,
    )

    sc_buckets: dict[str, dict] = {}
    multi_waiting_students = []
    student_waiting_sets: dict = {}
    sc_name_to_id: dict[str, str] = {}
    waiting_student_ids: set = set()

    for st in students:
        sid = st['student_id']
        tr = tracking.get(sid, {})
        unalloc = tr.get('unallocated', [])
        ongoing = tr.get('ongoing', [])

        if unalloc:
            waiting_student_ids.add(sid)

        for sc in unalloc:
            sc_id = sc['subcourse_id']
            sc_name = sc['name']
            sc_name_to_id[sc_name] = sc_id
            bucket = sc_buckets.setdefault(sc_id, {
                'subcourse_id': sc_id,
                'name': sc_name,
                'waiting_students': [],
                'ongoing_students': [],
            })
            bucket['waiting_students'].append({
                'student_id': str(sid),
                'full_name': st['student_fullname'],
                'username': st['student_username'],
            })

        for sc in ongoing:
            sc_id = sc['subcourse_id']
            sc_name = sc['name']
            sc_name_to_id[sc_name] = sc_id
            bucket = sc_buckets.setdefault(sc_id, {
                'subcourse_id': sc_id,
                'name': sc_name,
                'waiting_students': [],
                'ongoing_students': [],
            })
            bucket['ongoing_students'].append({
                'student_id': str(sid),
                'full_name': st['student_fullname'],
                'username': st['student_username'],
            })

        if len(unalloc) >= 2:
            sc_names_sorted = sorted(sc['name'] for sc in unalloc)
            student_waiting_sets[sid] = frozenset(sc_names_sorted)
            multi_waiting_students.append({
                'student_id': str(sid),
                'full_name': st['student_fullname'],
                'username': st['student_username'],
                'waiting_subcourses': unalloc,
                'waiting_count': len(unalloc),
            })

    # Build subcourse summary rows sorted by Waiting desc, then Total Not Completed desc, then Name
    subcourse_rows = []
    total_not_completed_entries = 0
    for sc_id, b in sc_buckets.items():
        w_cnt = len(b['waiting_students'])
        o_cnt = len(b['ongoing_students'])
        not_comp = w_cnt + o_cnt
        if not_comp == 0:
            continue
        total_not_completed_entries += not_comp
        subcourse_rows.append({
            'subcourse_id': sc_id,
            'name': b['name'],
            'waiting_count': w_cnt,
            'ongoing_count': o_cnt,
            'not_completed_count': not_comp,
            'waiting_students': b['waiting_students'],
            'ongoing_students': b['ongoing_students'],
            'waiting_student_ids_csv': ','.join(x['student_id'] for x in b['waiting_students']),
        })
    subcourse_rows.sort(key=lambda r: (-r['waiting_count'], -r['not_completed_count'], r['name'].lower()))

    # Compute common groups: >= 2 students sharing >= 2 waiting subcourses
    # Collect candidate sets from each multi-waiting student and pairwise intersections
    mw_ids = list(student_waiting_sets.keys())
    candidate_sets: set[frozenset] = set()
    for i, sid_a in enumerate(mw_ids):
        set_a = student_waiting_sets[sid_a]
        candidate_sets.add(set_a)
        for sid_b in mw_ids[i + 1:]:
            inter = set_a & student_waiting_sets[sid_b]
            if len(inter) >= 2:
                candidate_sets.add(inter)

    # Map each unique matched student-frozenset to its maximal shared subcourse set
    best_by_student_group: dict[frozenset, frozenset] = {}
    for cand in candidate_sets:
        matched_sids = frozenset(sid for sid in mw_ids if cand <= student_waiting_sets[sid])
        if len(matched_sids) < 2:
            continue
        prev = best_by_student_group.get(matched_sids)
        if prev is None or len(cand) > len(prev):
            best_by_student_group[matched_sids] = cand

    common_waiting_groups = []
    for matched_sids, sc_name_set in best_by_student_group.items():
        sorted_names = sorted(sc_name_set, key=str.lower)
        matched_students = sorted(
            [
                {
                    'student_id': str(sid),
                    'full_name': st_by_id[sid]['student_fullname'],
                    'username': st_by_id[sid]['student_username'],
                }
                for sid in matched_sids
            ],
            key=lambda x: x['full_name'].lower(),
        )
        common_waiting_groups.append({
            'subcourse_names': sorted_names,
            'subcourse_ids_csv': ','.join(sc_name_to_id[n] for n in sorted_names if n in sc_name_to_id),
            'subcourse_count': len(sorted_names),
            'students': matched_students,
            'student_ids_csv': ','.join(x['student_id'] for x in matched_students),
            'student_count': len(matched_students),
        })
    common_waiting_groups.sort(
        key=lambda g: (-g['student_count'], -g['subcourse_count'], g['subcourse_names'])
    )

    multi_waiting_students.sort(key=lambda x: (-x['waiting_count'], x['full_name'].lower()))

    return {
        'subcourse_rows': subcourse_rows,
        'common_waiting_groups': common_waiting_groups,
        'multi_waiting_students': multi_waiting_students,
        'total_waiting_students': len(waiting_student_ids),
        'total_not_completed_entries': total_not_completed_entries,
    }


def filter_eligible_students_for_subcourses(
    candidate_students: list[dict],
    batch_subcourses: list[dict],
) -> tuple[list[dict], int]:
    """
    Filter & annotate candidate students for batch allocation based on the batch's subcourses.

    Each entry in `candidate_students` must contain 'student_id' and 'student_fullname'.
    Each entry in `batch_subcourses` must contain 'subcourse_id' and 'name'.

    Returns `(eligible_students, excluded_count)`:
      - When `batch_subcourses` is empty, all candidates are returned with 0 excluded.
      - When `batch_subcourses` is non-empty, computes each student's completed, ongoing,
        and enrolled subcourses via `compute_student_subcourse_tracking` (3 flat queries):
          * If the student has `enrolled_subcourses` set, checks the subset of
            `batch_subcourses` that they are enrolled in.
          * If the student has NO `enrolled_subcourses` set (legacy profile), checks
            all `batch_subcourses`.
          * Keeps ONLY students who have >= 1 subcourse from that set NOT yet completed.
      - Annotates each returned dict with:
          `not_completed_subcourses`: [{'subcourse_id', 'name', 'is_ongoing'}, ...]
          `not_completed_count`: int
          `batch_subcourse_total`: len(batch_subcourses)
          `completed_from_batch_count`: int
    """
    total_batch_scs = len(batch_subcourses)
    if not candidate_students:
        return [], 0

    if total_batch_scs == 0:
        annotated = []
        for st in candidate_students:
            item = dict(st)
            item['not_completed_subcourses'] = []
            item['not_completed_count'] = 0
            item['batch_subcourse_total'] = 0
            item['completed_from_batch_count'] = 0
            annotated.append(item)
        return annotated, 0

    normalized_batch_scs = [
        {'subcourse_id': str(sc['subcourse_id']), 'name': sc['name']}
        for sc in batch_subcourses
    ]

    sids = [st['student_id'] for st in candidate_students]
    tracking = compute_student_subcourse_tracking(sids, branch_id=None)

    eligible = []
    excluded = 0
    for st in candidate_students:
        sid = st['student_id']
        tr = tracking.get(sid, {})
        completed_ids = {sc['subcourse_id'] for sc in tr.get('completed', [])}
        ongoing_ids = {sc['subcourse_id'] for sc in tr.get('ongoing', [])}
        enrolled_ids = set(tr.get('enrolled_ids', []))

        if enrolled_ids:
            target_scs = [sc for sc in normalized_batch_scs if sc['subcourse_id'] in enrolled_ids]
        else:
            target_scs = normalized_batch_scs

        not_completed = [
            {
                'subcourse_id': sc['subcourse_id'],
                'name': sc['name'],
                'is_ongoing': sc['subcourse_id'] in ongoing_ids,
            }
            for sc in target_scs
            if sc['subcourse_id'] not in completed_ids
        ]

        if not not_completed:
            excluded += 1
            continue

        completed_from_batch = sum(
            1 for sc in normalized_batch_scs if sc['subcourse_id'] in completed_ids
        )
        item = dict(st)
        item['not_completed_subcourses'] = not_completed
        item['not_completed_count'] = len(not_completed)
        item['batch_subcourse_total'] = total_batch_scs
        item['completed_from_batch_count'] = completed_from_batch
        eligible.append(item)

    eligible.sort(
        key=lambda x: (-x['not_completed_count'], (x.get('student_fullname') or '').lower())
    )
    return eligible, excluded


