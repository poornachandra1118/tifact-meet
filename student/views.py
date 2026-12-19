from django.contrib import messages
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from decimal import Decimal

from admin_meet.models import (
    ActivatedTopic,
    Assignment,
    AssignmentSubmission,
    Attendance,
    Batch,
    BatchEnrollment,
    LiveClass,
    StudentAnswer,
    StudentTopicAttempt,
)
from admin_meet.exam_utils import (
    compute_student_exam_report,
    ensure_topic_has_15_questions,
    get_batch_curriculum_progress,
    get_or_generate_batch_topic_questions,
)
from admin_meet.schedule_utils import auto_complete_expired_sessions
from admin_meet.session_auth import (
    get_logged_in_student,
    login_student_session,
    logout_student_session,
    student_session_required,
    verify_password,
)
from student.models import StudentProfile


# ==========================================
#  STUDENT SESSION AUTHENTICATION
# ==========================================

def student_login(request):
    from admin_meet.subscription_utils import enforce_expired_subscriptions
    enforce_expired_subscriptions()

    if get_logged_in_student(request) is not None:
        return redirect('student_dashboard')

    error = request.session.pop('student_kicked_notice', None)
    identifier = ''

    if request.method == 'POST':
        identifier = (request.POST.get('username') or '').strip()
        password = request.POST.get('password') or ''

        student = StudentProfile.objects.select_related('created_by_admin').filter(
            Q(student_username__iexact=identifier) | Q(student_email__iexact=identifier)
        ).first()

        if student is None or not verify_password(password, student.student_password):
            error = 'Invalid username/email or password.'
        elif student.created_by_admin and (not student.created_by_admin.is_active or student.created_by_admin.is_subscription_expired):
            error = (
                'Your student account has been automatically deactivated because your Institute Admin '
                'subscription is inactive or expired. Please contact your Institute Admin.'
            )
        elif not student.is_active:
            error = 'Your student account is currently deactivated. Please contact your Institute Admin.'
        else:
            if not student.encrypted_password and password:
                from admin_meet.session_auth import encrypt_admin_password
                student.encrypted_password = encrypt_admin_password(password)
                student.save(update_fields=['encrypted_password'])
            login_student_session(request, student)
            messages.success(request, f'Welcome back, {student.student_fullname}!')
            return redirect('student_dashboard')

    return render(request, 'student/student-login.html', {
        'error': error,
        'username_value': identifier,
    })


def student_logout(request):
    logout_student_session(request)
    messages.info(request, 'You have been logged out.')
    return redirect('student_login')


# ==========================================
#  STUDENT DASHBOARD
# ==========================================

@student_session_required
def student_dashboard(request):
    auto_complete_expired_sessions()
    student = request.student

    enrollment_rows = list(
        BatchEnrollment.objects.filter(student=student, status__in=['active', 'completed'])
        .values('batch_id', 'status')
    )
    enr_status_by_batch = {row['batch_id']: row['status'] for row in enrollment_rows}
    all_enrolled_ids = list(enr_status_by_batch.keys())

    all_batches = list(
        Batch.objects.filter(batch_id__in=all_enrolled_ids)
        .select_related('trainer', 'course', 'branch')
        .order_by('-created_at')
    )

    active_enrolled_batches = []
    completed_batches = []
    for b in all_batches:
        is_comp = (b.batch_status == 'completed') or (enr_status_by_batch.get(b.batch_id) == 'completed')
        if is_comp:
            completed_batches.append(b)
        else:
            active_enrolled_batches.append(b)

    active_batch_ids = [b.batch_id for b in active_enrolled_batches]

    # Live sessions currently active in student's ongoing batches
    active_sessions = (
        LiveClass.objects.filter(batch_id__in=active_batch_ids, status='active')
        .select_related('batch', 'batch__trainer')
        .order_by('-actual_start_time', '-created_at')
    )

    # Upcoming scheduled sessions in student's ongoing batches
    scheduled_sessions = (
        LiveClass.objects.filter(batch_id__in=active_batch_ids, status='scheduled')
        .select_related('batch', 'batch__trainer')
        .order_by('scheduled_date', 'starting_time')[:5]
    )

    # Recent submissions / grades
    recent_submissions = (
        AssignmentSubmission.objects.filter(student=student)
        .select_related('assignment', 'assignment__batch')
        .order_by('-submitted_at')[:10]
    )

    submitted_assignment_ids = set(
        AssignmentSubmission.objects.filter(student=student)
        .values_list('assignment_id', flat=True)
    )

    pending_assignments = (
        Assignment.objects.filter(batch_id__in=active_batch_ids, is_published=True)
        .exclude(assignment_id__in=submitted_assignment_ids)
        .select_related('batch')
        .order_by('due_date')[:10]
    )

    return render(request, 'student/student-dashboard.html', {
        'student': student,
        'active_nav': 'dashboard',
        'enrolled_batches': all_batches,
        'active_enrolled_batches': active_enrolled_batches,
        'completed_batches': completed_batches,
        'active_sessions': active_sessions,
        'scheduled_sessions': scheduled_sessions,
        'recent_submissions': recent_submissions,
        'pending_assignments': pending_assignments,
    })


# ==========================================
#  STUDENT BATCH DETAILS & ASSIGNMENTS
# ==========================================

@student_session_required
def student_batch_details(request, batch_id):
    auto_complete_expired_sessions()
    student = request.student

    enrollment = get_object_or_404(
        BatchEnrollment.objects.select_related('batch', 'batch__trainer', 'batch__course', 'batch__branch'),
        batch_id=batch_id,
        student=student,
        status__in=['active', 'completed'],
    )
    batch = enrollment.batch
    is_completed_batch = (batch.batch_status == 'completed') or (enrollment.status == 'completed')

    active_session = (
        LiveClass.objects.filter(batch=batch, status='active')
        .order_by('-actual_start_time')
        .first()
        if not is_completed_batch else None
    )

    assignments = Assignment.objects.filter(batch=batch, is_published=True).order_by('-posted_at')
    student_submissions = (
        AssignmentSubmission.objects.filter(assignment__batch=batch, student=student)
        .order_by('-attempt_number', '-submitted_at')
    )
    latest_sub_by_assignment = {}
    for sub in student_submissions:
        if sub.assignment_id not in latest_sub_by_assignment:
            latest_sub_by_assignment[sub.assignment_id] = sub

    assignment_items = [
        {
            'assignment': a,
            'submission': latest_sub_by_assignment.get(a.assignment_id),
        }
        for a in assignments
    ]

    live_classes = list(LiveClass.objects.filter(batch=batch).order_by('-scheduled_date', '-starting_time'))
    attendance_map = {
        att.live_class_id: att
        for att in Attendance.objects.filter(live_class__batch=batch, student=student)
    }
    class_history = [
        {
            'live_class': lc,
            'attendance': attendance_map.get(lc.class_id),
        }
        for lc in live_classes
    ]

    attended_count = sum(
        1 for att in attendance_map.values()
        if att.attendance_status in ('present', 'late', 'partial')
    )
    total_tracked_classes = sum(1 for lc in live_classes if lc.status in ('completed', 'active'))
    total_attended_mins = sum(att.total_attended_minutes or 0 for att in attendance_map.values())
    att_pcts = [float(att.attendance_percentage) for att in attendance_map.values()]
    avg_att_pct = round(sum(att_pcts) / len(att_pcts), 1) if att_pcts else 0.0

    exam_attempts = list(
        StudentTopicAttempt.objects.filter(student=student, activated_topic__batch=batch)
        .values('attempt_id', 'correct_answers', 'total_questions', 'percentage', 'activated_topic__topic__title')
        .order_by('-submitted_at')
    )
    avg_exam_pct = (
        round(sum(float(ex['percentage']) for ex in exam_attempts) / len(exam_attempts), 1)
        if exam_attempts else 0.0
    )

    classmate_statuses = ['active', 'completed'] if is_completed_batch else ['active']
    classmates = (
        BatchEnrollment.objects.filter(batch=batch, status__in=classmate_statuses)
        .exclude(student=student)
        .select_related('student')
        .order_by('student__student_fullname')
    )

    return render(request, 'student/student-batch-detail.html', {
        'student': student,
        'active_nav': 'dashboard',
        'batch': batch,
        'enrollment': enrollment,
        'is_completed_batch': is_completed_batch,
        'batch_timing': batch.format_timing_display(),
        'curriculum': get_batch_curriculum_progress(batch),
        'active_session': active_session,
        'assignment_items': assignment_items,
        'class_history': class_history,
        'classmates': classmates,
        'student_att_summary': {
            'attended': attended_count,
            'total_classes': total_tracked_classes,
            'total_minutes': total_attended_mins,
            'avg_pct': avg_att_pct,
            'exam_count': len(exam_attempts),
            'exam_avg_pct': avg_exam_pct,
        },
    })


@student_session_required
@require_POST
def student_submit_assignment(request, assignment_id):
    student = request.student
    assignment = get_object_or_404(
        Assignment.objects.select_related('batch'),
        assignment_id=assignment_id,
        is_published=True,
    )

    enrolled = BatchEnrollment.objects.filter(
        batch=assignment.batch,
        student=student,
        status='active',
    ).exists()
    if not enrolled or assignment.batch.batch_status == 'completed':
        messages.error(request, 'Submissions are closed for completed batches or unenrolled batches.')
        return redirect('student_batch_details', batch_id=assignment.batch.batch_id) if enrolled else redirect('student_dashboard')

    task_file = request.FILES.get('task_file')
    task_github_link = (request.POST.get('task_github_link') or '').strip()
    submission_text = (request.POST.get('submission_text') or '').strip()

    if not task_file and not task_github_link and not submission_text:
        messages.error(request, 'Please upload a file, provide a GitHub link, or enter submission notes.')
        return redirect('student_batch_details', batch_id=assignment.batch.batch_id)

    existing_subs = AssignmentSubmission.objects.filter(
        assignment=assignment, student=student
    ).order_by('-attempt_number')
    latest = existing_subs.first()

    if latest:
        if not assignment.allow_resubmission and latest.submitted_status == 'evaluated':
            messages.error(request, 'This assignment has already been evaluated and does not allow resubmission.')
            return redirect('student_batch_details', batch_id=assignment.batch.batch_id)

        next_attempt = latest.attempt_number + 1
        if next_attempt > assignment.max_attempts:
            # Update latest attempt if resubmitting within cap or update file directly
            prev_files = list(latest.prev_all_files or [])
            if latest.task_file:
                prev_files.append(latest.task_file.name)
            if task_file:
                latest.task_file = task_file
            if task_github_link:
                latest.task_github_link = task_github_link
            if submission_text:
                latest.submission_text = submission_text
            latest.prev_all_files = prev_files
            latest.submitted_status = 'submitted'
            latest.save()
        else:
            prev_files = list(latest.prev_all_files or [])
            if latest.task_file:
                prev_files.append(latest.task_file.name)
            AssignmentSubmission.objects.create(
                assignment=assignment,
                student=student,
                task_file=task_file,
                task_github_link=task_github_link,
                submission_text=submission_text,
                prev_all_files=prev_files,
                attempt_number=next_attempt,
                submitted_status='submitted',
            )
    else:
        AssignmentSubmission.objects.create(
            assignment=assignment,
            student=student,
            task_file=task_file,
            task_github_link=task_github_link,
            submission_text=submission_text,
            attempt_number=1,
            submitted_status='submitted',
        )

    messages.success(request, f'Submission uploaded for "{assignment.assignment_title}".')
    return redirect('student_batch_details', batch_id=assignment.batch.batch_id)


# ==========================================
#  LIVE MEETING ROOM (STUDENT)
# ==========================================

@student_session_required
def student_meeting_room(request, meeting_id):
    auto_complete_expired_sessions()
    student = request.student
    live_class = get_object_or_404(
        LiveClass.objects.select_related('batch', 'batch__trainer'),
        meeting_id=meeting_id,
    )

    enrolled = BatchEnrollment.objects.filter(
        batch=live_class.batch,
        student=student,
        status='active',
    ).exists()
    if not enrolled:
        messages.error(request, 'You are not enrolled in this batch.')
        return redirect('student_dashboard')

    if live_class.status != 'active':
        messages.warning(request, 'This live class is not currently active.')
        return redirect('student_dashboard')

    started_iso = (live_class.actual_start_time or timezone.now()).isoformat()
    is_already_approved = Attendance.objects.filter(
        live_class=live_class,
        student=student,
        join_date_time__isnull=False,
    ).exists()

    return render(request, 'student/meeting-room-student.html', {
        'student': student,
        'live_class': live_class,
        'batch': live_class.batch,
        'trainer': live_class.batch.trainer,
        'started_iso': started_iso,
        'is_already_approved': is_already_approved,
    })


# ==========================================
#  STUDENT EXAMINATION & PERFORMANCE REPORT
# ==========================================

@student_session_required
def student_examination(request):
    """
    Student Examination Tab:
    - Shows only topics activated by trainers for the student's assigned batches
    - Defaults to Pending examinations filter (Pending / Completed / All)
    - Displays completed subcourses across the student's enrolled batches
    """
    student = request.student
    status_filter = (request.GET.get('status') or 'pending').strip().lower()
    if status_filter not in ('pending', 'completed', 'all'):
        status_filter = 'pending'

    batch_id = (request.GET.get('batch_id') or '').strip()

    enrolled_batches = list(
        Batch.objects.filter(
            batchenrollment__student=student,
            batchenrollment__status__in=['active', 'completed'],
        )
        .distinct()
        .order_by('batch_title')
    )

    report = compute_student_exam_report(student, batch_id=batch_id or None)

    if status_filter == 'pending':
        displayed_rows = report['pending_rows']
    elif status_filter == 'completed':
        displayed_rows = report['completed_rows']
    else:
        displayed_rows = report['topic_rows']

    # Completed subcourses visibility for the student
    batch_curricula = []
    for b in enrolled_batches:
        if batch_id and str(b.batch_id) != batch_id:
            continue
        prog = get_batch_curriculum_progress(b)
        if prog['subcourse_items']:
            batch_curricula.append({
                'batch': b,
                'progress': prog,
            })

    return render(request, 'student/student-examination.html', {
        'student': student,
        'active_nav': 'examination',
        'exam_subnav': 'exams',
        'status_filter': status_filter,
        'selected_batch_id': batch_id,
        'enrolled_batches': enrolled_batches,
        'displayed_rows': displayed_rows,
        'summary': report['summary'],
        'batch_curricula': batch_curricula,
    })


@student_session_required
def student_take_exam(request, activation_id):
    """
    Attempt 15 MCQs for a single trainer-activated topic (1 mark each = 15 marks),
    or review graded result if already submitted.
    """
    student = request.student
    activation = get_object_or_404(
        ActivatedTopic.objects.select_related(
            'batch', 'batch_subcourse', 'batch_subcourse__subcourse', 'topic', 'activated_by'
        ),
        activation_id=activation_id,
    )

    enrolled = BatchEnrollment.objects.filter(
        batch=activation.batch,
        student=student,
        status__in=['active', 'completed'],
    ).exists()
    if not enrolled:
        messages.error(request, 'You are not enrolled in the batch for this examination.')
        return redirect('student_examination')

    questions = get_or_generate_batch_topic_questions(activation, count=15)
    existing_attempt = StudentTopicAttempt.objects.filter(
        activated_topic=activation,
        student=student,
    ).first()

    if request.method == 'POST':
        if existing_attempt is not None:
            messages.info(request, 'You have already submitted this topic examination.')
            return redirect('student_take_exam', activation_id=activation.activation_id)

        total_q = len(questions)
        attempted_q = 0
        correct_q = 0
        incorrect_q = 0
        answers_to_save = []

        for q in questions:
            chosen = (request.POST.get(f'q_{q.question_id}') or '').strip().upper()
            if chosen not in ('A', 'B', 'C', 'D'):
                chosen = ''
            else:
                attempted_q += 1

            is_correct = (chosen == q.correct_option)
            if is_correct:
                correct_q += 1
            else:
                incorrect_q += 1

            answers_to_save.append((q, chosen, is_correct))

        marks_obtained = correct_q
        pct = Decimal(str(round((marks_obtained / total_q) * 100.0, 2))) if total_q > 0 else Decimal('0.00')

        attempt = StudentTopicAttempt.objects.create(
            activated_topic=activation,
            student=student,
            total_questions=total_q,
            attempted_questions=attempted_q,
            correct_answers=correct_q,
            incorrect_answers=incorrect_q,
            marks_obtained=marks_obtained,
            percentage=pct,
        )
        StudentAnswer.objects.bulk_create([
            StudentAnswer(
                attempt=attempt,
                question=q,
                selected_option=chosen,
                is_correct=is_corr,
            )
            for q, chosen, is_corr in answers_to_save
        ])

        messages.success(
            request,
            f'Examination submitted for "{activation.topic.title}"! You scored {marks_obtained}/{total_q} ({pct}%).',
        )
        return redirect('student_take_exam', activation_id=activation.activation_id)

    review_items = []
    if existing_attempt is not None:
        ans_map = {
            a.question_id: a
            for a in StudentAnswer.objects.filter(attempt=existing_attempt)
        }
        for idx, q in enumerate(questions, start=1):
            ans = ans_map.get(q.question_id)
            review_items.append({
                'number': idx,
                'question': q,
                'selected': ans.selected_option if ans else '',
                'is_correct': ans.is_correct if ans else False,
            })

    return render(request, 'student/student-take-exam.html', {
        'student': student,
        'active_nav': 'examination',
        'activation': activation,
        'questions': questions,
        'attempt': existing_attempt,
        'review_items': review_items,
    })


@student_session_required
def student_exam_performance(request):
    """Individual Student Examination Performance Report (Topic-wise, Subcourse-wise, Overall)."""
    student = request.student
    batch_id = (request.GET.get('batch_id') or '').strip()

    enrolled_batches = list(
        Batch.objects.filter(
            batchenrollment__student=student,
            batchenrollment__status__in=['active', 'completed'],
        )
        .distinct()
        .order_by('batch_title')
    )
    report = compute_student_exam_report(student, batch_id=batch_id or None)

    return render(request, 'student/student-exam-performance.html', {
        'student': student,
        'active_nav': 'examination',
        'exam_subnav': 'performance',
        'selected_batch_id': batch_id,
        'enrolled_batches': enrolled_batches,
        'report': report,
        'summary': report['summary'],
    })


# ==========================================
#  STUDENT PROFILE & PORTFOLIO
# ==========================================

@student_session_required
def student_profile(request):
    """Student Profile & Portfolio showing live DB subcourse mastery, graded projects, exam scores, attendance & resume."""
    from branch.services import compute_student_subcourse_tracking

    student = request.student

    if request.method == 'POST':
        profile_photo = request.FILES.get('student_profile')
        resume_file = request.FILES.get('student_resume')
        reference = (request.POST.get('reference') or '').strip()

        update_fields = []
        if profile_photo:
            student.student_profile = profile_photo
            update_fields.append('student_profile')
        if resume_file:
            student.student_resume = resume_file
            update_fields.append('student_resume')
        if 'reference' in request.POST:
            student.reference = reference or None
            update_fields.append('reference')

        if update_fields:
            student.save(update_fields=update_fields)
            messages.success(request, 'Your profile & portfolio details have been updated.')
        else:
            messages.info(request, 'No changes were submitted.')
        return redirect('student_profile')

    # Attendance summary (column-projected aggregate)
    att_agg = Attendance.objects.filter(student=student).aggregate(
        total=Count('attendance_id'),
        present=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
        avg_pct=Avg('attendance_percentage'),
        total_mins=Sum('total_attended_minutes'),
    )
    att_summary = {
        'total': att_agg['total'] or 0,
        'present': att_agg['present'] or 0,
        'avg_pct': round(float(att_agg['avg_pct']), 1) if att_agg['avg_pct'] is not None else 0.0,
        'total_mins': att_agg['total_mins'] or 0,
    }

    # Subcourse mastery tracking
    sc_tracking = compute_student_subcourse_tracking([student.student_id]).get(student.student_id, {
        'enrolled': [],
        'ongoing': [],
        'completed': [],
        'unallocated': [],
    })
    total_tracked_scs = (
        len(sc_tracking['completed'])
        + len(sc_tracking['ongoing'])
        + len(sc_tracking['unallocated'])
    )
    mastery_pct = (
        round((len(sc_tracking['completed']) / total_tracked_scs) * 100)
        if total_tracked_scs > 0 else 0
    )

    # Exam summary & top scores
    exam_report = compute_student_exam_report(student)
    exam_summary = exam_report['summary']
    top_exam_rows = sorted(
        exam_report['completed_rows'],
        key=lambda r: (-float(r.get('percentage') or 0), r['topic'].title),
    )[:5]

    # Graded / submitted assignments portfolio
    portfolio_submissions = list(
        AssignmentSubmission.objects.filter(student=student)
        .select_related('assignment', 'assignment__batch')
        .order_by('-submitted_at')[:12]
    )
    evaluated_count = sum(1 for s in portfolio_submissions if s.submitted_status == 'evaluated')

    # Batch journey
    batch_enrollments = list(
        BatchEnrollment.objects.filter(student=student, status__in=['active', 'completed'])
        .select_related('batch', 'batch__course', 'batch__trainer', 'batch__branch')
        .order_by('-enrolled_at')
    )

    return render(request, 'student/student-profile.html', {
        'student': student,
        'active_nav': 'profile',
        'att_summary': att_summary,
        'sc_tracking': sc_tracking,
        'total_tracked_scs': total_tracked_scs,
        'mastery_pct': mastery_pct,
        'exam_summary': exam_summary,
        'top_exam_rows': top_exam_rows,
        'portfolio_submissions': portfolio_submissions,
        'evaluated_count': evaluated_count,
        'batch_enrollments': batch_enrollments,
    })
