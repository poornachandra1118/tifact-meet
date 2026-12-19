"""
Hybrid RAG (Retrieval-Augmented Generation) AI Assistance Engine for Ti-fact Meet.

Architecture:
1. Strict Role-Based Access Control (RBAC) & Multi-Tenant Scoping:
   - Admin   -> Full read access strictly scoped to their own AdminProfile tenant
   - Trainer -> Scoped to their own profile, their assigned batches, students in those batches, and authorized institute info
   - Student -> Scoped to their own profile/exams/guidance, enrolled batches, public institute/course/trainer info, and privacy-safe leaderboards
2. Dual Retrieval Layer:
   - Structured SQL/ORM Analytical Engine (exact counts, rankings, percentages, thresholds, date-range filters)
   - Real-Time TF-IDF + Cosine Similarity Vector Retriever over fresh DB chunks (dynamic, never stale)
3. Conversational Memory:
   - Persists active entities (batch, subcourse, course, topic, trainer, student, intent) per AIChatSession for natural follow-up questions.
4. Grounded Response Synthesis:
   - Zero-hallucination deterministic structured output (summary, KPI cards, ranking/data tables, recommendations, RAG source citations, follow-up chips).
   - Optional LLM narrative polish if OPENAI_API_KEY or GEMINI_API_KEY is configured in environment variables.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone

from admin_meet.exam_utils import (
    compute_student_exam_report,
    ensure_default_exam_catalog,
    get_available_subcourses_for_admin,
    get_batch_curriculum_progress,
)
from admin_meet.models import (
    ActivatedTopic,
    AdminProfile,
    Assignment,
    AssignmentSubmission,
    Attendance,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    CourseCurriculum,
    InstituteAnnouncement,
    LiveClass,
    StudentTopicAttempt,
    SubCourse,
    Topic,
)
from student.models import StudentProfile
from trainer.models import TrainerProfile

STOP_WORDS = {
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'in', 'on', 'at', 'to', 'for', 'of', 'by', 'with', 'about', 'as', 'into',
    'from', 'or', 'and', 'but', 'if', 'then', 'so', 'than', 'that', 'this',
    'these', 'those', 'it', 'its', 'my', 'our', 'your', 'their', 'me', 'i',
    'we', 'you', 'they', 'who', 'what', 'which', 'where', 'when', 'how',
    'can', 'could', 'should', 'would', 'do', 'does', 'did', 'have', 'has',
    'had', 'give', 'show', 'tell', 'list', 'get', 'find', 'please', 'all',
    'any', 'some', 'more', 'most', 'very', 'just', 'only', 'also', 'here',
}


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r'[a-z0-9\+\#\.]+', (text or '').lower())
    return [t for t in tokens if len(t) > 1 and t not in STOP_WORDS]


# ==========================================
#  LIVE TF-IDF COSINE VECTOR RETRIEVER
# ==========================================

class LiveTFIDFRetriever:
    """Zero-dependency, real-time TF-IDF + cosine similarity retriever over fresh DB records."""

    def __init__(self, docs: list[dict[str, Any]]):
        self.docs = docs
        self.doc_tokens = [_tokenize(d['text']) for d in docs]
        self.n_docs = len(docs)
        df: Counter = Counter()
        for toks in self.doc_tokens:
            for term in set(toks):
                df[term] += 1
        self.idf = {
            term: math.log((self.n_docs + 1) / (freq + 1)) + 1.0
            for term, freq in df.items()
        }
        self.doc_vecs = [self._vectorize(toks) for toks in self.doc_tokens]

    def _vectorize(self, tokens: list[str]) -> dict[str, float]:
        if not tokens:
            return {}
        tf = Counter(tokens)
        total = float(len(tokens))
        vec = {term: (cnt / total) * self.idf.get(term, 1.0) for term, cnt in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {k: v / norm for k, v in vec.items()}

    def search(self, query: str, top_k: int = 5, min_score: float = 0.06) -> list[dict[str, Any]]:
        q_vec = self._vectorize(_tokenize(query))
        if not q_vec:
            return []
        scored = []
        for idx, d_vec in enumerate(self.doc_vecs):
            if not d_vec:
                continue
            sim = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            if sim >= min_score:
                scored.append((sim, self.docs[idx]))
        scored.sort(key=lambda x: -x[0])
        return [
            {**doc, 'score': round(score, 3)}
            for score, doc in scored[:top_k]
        ]


# ==========================================
#  ROLE-BASED SUGGESTED QUESTIONS
# ==========================================

ROLE_SUGGESTED_QUESTIONS = {
    'student': [
        'Give me personalized learning guidance and what to study next',
        'Show my batch progress, completed & pending topics',
        'Who is the top trainer with the highest sessions and students?',
        'Show top-performing students across the institute',
        'Which subcourses and topics are available in our institute?',
        'Show my weak topics and how to improve my exam score',
    ],
    'trainer': [
        'Who are the top 5 students in my batches?',
        'Show students who scored below 50% or need additional attention',
        'Which students have pending examinations?',
        'Show my batch progress, completed & pending topics',
        'Show my trainer profile, sessions conducted & students trained',
        'Compare subcourse-wise exam performance across my batches',
    ],
    'admin': [
        'Give me a complete institute overview and training progress',
        'Compare all trainers by sessions conducted and students trained',
        'Show top-performing students across all batches and courses',
        'Which students scored below 50% or have pending examinations?',
        'Show best-performing subcourses and batch-wise comparisons',
        'Show all ongoing, upcoming, and completed batches with completion %',
    ],
    'branch_manager': [
        'Give me a complete overview of my branch',
        'Which subcourses have waiting students and common students for multiple subcourses?',
        'Show branch attendance summary, highest & lowest attended students',
        'Compare my branch trainers, batches, sessions & free time slots',
        'Show all active, deactivated & unallocated students in my branch',
        'Show my branch batches, progress, completed & pending topics',
    ],
}


# ==========================================
#  SCOPE & DATA ACCESS HELPERS
# ==========================================

def _resolve_owning_admin(role: str, actor) -> AdminProfile | None:
    if role == 'admin':
        return actor
    if role in ('trainer', 'student', 'branch_manager'):
        return getattr(actor, 'created_by_admin', None)
    return None


def _get_scoped_batches(role: str, actor, admin_prof: AdminProfile | None, student_enrolled_only: bool = False):
    if role == 'admin':
        return Batch.objects.filter(created_by_admin=admin_prof).select_related('course', 'trainer').order_by('batch_title')
    if role == 'branch_manager':
        return Batch.objects.filter(
            created_by_admin=admin_prof,
            branch_id=getattr(actor, 'branch_id', None),
        ).select_related('course', 'trainer', 'branch').order_by('batch_title')
    if role == 'trainer':
        return Batch.objects.filter(trainer=actor).select_related('course', 'trainer').order_by('batch_title')
    # Student
    if student_enrolled_only:
        return Batch.objects.filter(
            batchenrollment__student=actor,
            batchenrollment__status__in=['active', 'completed'],
        ).select_related('course', 'trainer').distinct().order_by('batch_title')
    if admin_prof is not None:
        return Batch.objects.filter(created_by_admin=admin_prof).select_related('course', 'trainer').order_by('batch_title')
    return Batch.objects.filter(
        batchenrollment__student=actor,
        batchenrollment__status__in=['active', 'completed'],
    ).select_related('course', 'trainer').distinct().order_by('batch_title')


def _get_scoped_trainers(role: str, actor, admin_prof: AdminProfile | None):
    if role == 'branch_manager':
        return TrainerProfile.objects.filter(
            created_by_admin=admin_prof,
            branch_id=getattr(actor, 'branch_id', None),
        ).order_by('trainer_full_name')
    if admin_prof is not None:
        return TrainerProfile.objects.filter(created_by_admin=admin_prof).order_by('trainer_full_name')
    if role == 'trainer':
        return TrainerProfile.objects.filter(trainer_id=actor.trainer_id)
    return TrainerProfile.objects.filter(
        assigned_batches__batchenrollment__student=actor
    ).distinct().order_by('trainer_full_name')


def _get_scoped_students(role: str, actor, admin_prof: AdminProfile | None):
    if role == 'admin':
        return StudentProfile.objects.filter(created_by_admin=admin_prof).order_by('student_fullname')
    if role == 'branch_manager':
        return StudentProfile.objects.filter(
            created_by_admin=admin_prof,
            branch_id=getattr(actor, 'branch_id', None),
        ).order_by('student_fullname')
    if role == 'trainer':
        return StudentProfile.objects.filter(
            batchenrollment__batch__trainer=actor,
            batchenrollment__status__in=['active', 'completed'],
        ).distinct().order_by('student_fullname')
    # Student: for institute leaderboard lookups (privacy-safe: never exposes emails/contacts of others)
    if admin_prof is not None:
        return StudentProfile.objects.filter(created_by_admin=admin_prof).order_by('student_fullname')
    return StudentProfile.objects.filter(student_id=actor.student_id)


def _compute_batch_completion(batch: Batch) -> dict[str, Any]:
    """Compute unified batch completion combining subcourse/topic progress & session progress."""
    prog = get_batch_curriculum_progress(batch)
    total_topics = sum(item['total_topics'] for item in prog['subcourse_items'])
    completed_topics = prog['total_activated_topics']
    completed_sessions = LiveClass.objects.filter(batch=batch, status='completed').count()
    planned_sessions = batch.total_batch_duration_in_sessions or 0

    if total_topics > 0:
        completion_pct = round((completed_topics / total_topics) * 100.0, 1)
    elif planned_sessions > 0:
        completion_pct = round(min(100.0, (completed_sessions / planned_sessions) * 100.0), 1)
    elif batch.batch_status == 'completed':
        completion_pct = 100.0
    else:
        completion_pct = 0.0

    remaining_topic_titles = []
    for item in prog['subcourse_items']:
        for t in item['remaining_topics']:
            remaining_topic_titles.append(f"{item['subcourse'].name}: {t.title}")

    return {
        'batch': batch,
        'progress': prog,
        'total_topics': total_topics,
        'completed_topics_count': completed_topics,
        'remaining_topics_count': max(0, total_topics - completed_topics),
        'remaining_topic_titles': remaining_topic_titles,
        'completed_sessions': completed_sessions,
        'planned_sessions': planned_sessions,
        'completion_pct': completion_pct,
        'enrolled_count': BatchEnrollment.objects.filter(batch=batch, status__in=['active', 'completed']).count(),
    }


def _compute_trainer_metrics(trainers_qs, subcourse_filter=None, course_filter=None, branch_id=None) -> list[dict[str, Any]]:
    rows = []
    for tr in trainers_qs:
        b_qs = Batch.objects.filter(trainer=tr).select_related('course')
        if branch_id:
            b_qs = b_qs.filter(branch_id=branch_id)
        if course_filter:
            b_qs = b_qs.filter(course=course_filter)
        if subcourse_filter:
            b_qs = b_qs.filter(batch_subcourses__subcourse=subcourse_filter).distinct()
        batches = list(b_qs)
        if (course_filter or subcourse_filter) and not batches:
            # Also check trainer skills text if no batch mapped yet
            skills_joined = ' '.join(tr.trainer_skills or []).lower()
            target_name = (subcourse_filter.name if subcourse_filter else course_filter.course_title).lower()
            if target_name not in skills_joined:
                continue

        batch_ids = [b.batch_id for b in batches]
        base_tr_qs = Batch.objects.filter(trainer=tr)
        if branch_id:
            base_tr_qs = base_tr_qs.filter(branch_id=branch_id)
        all_tr_batches = list(base_tr_qs) if not (course_filter or subcourse_filter) else batches
        all_b_ids = [b.batch_id for b in all_tr_batches]

        total_sessions = LiveClass.objects.filter(batch_id__in=all_b_ids, status__in=['completed', 'active']).count()
        students_trained = BatchEnrollment.objects.filter(
            batch_id__in=all_b_ids, status__in=['active', 'completed']
        ).values('student_id').distinct().count()

        avg_att = Attendance.objects.filter(live_class__batch_id__in=all_b_ids).aggregate(p=Avg('attendance_percentage'))['p']
        avg_att_pct = round(float(avg_att), 1) if avg_att is not None else 0.0

        exam_qs = StudentTopicAttempt.objects.filter(activated_topic__batch_id__in=all_b_ids)
        if subcourse_filter:
            exam_qs = exam_qs.filter(activated_topic__batch_subcourse__subcourse=subcourse_filter)
        avg_exam = exam_qs.aggregate(p=Avg('percentage'))['p']
        avg_exam_pct = round(float(avg_exam), 1) if avg_exam is not None else 0.0

        sc_names = sorted({
            bs.subcourse.name
            for bs in BatchSubCourse.objects.filter(batch_id__in=all_b_ids).select_related('subcourse')
        })
        course_names = sorted({b.course.course_title for b in all_tr_batches if b.course_id})
        ongoing_cnt = sum(1 for b in all_tr_batches if b.batch_status == 'on_going')
        completed_cnt = sum(1 for b in all_tr_batches if b.batch_status == 'completed')
        upcoming_cnt = sum(1 for b in all_tr_batches if b.batch_status == 'started_soon')
        topics_activated = ActivatedTopic.objects.filter(batch_id__in=all_b_ids).count()

        # Composite trainer effectiveness index
        perf_index = round(
            (avg_exam_pct * 0.4)
            + (avg_att_pct * 0.3)
            + (min(100.0, total_sessions * 5.0) * 0.15)
            + (min(100.0, (tr.trainer_experience or 0) * 10.0) * 0.15),
            1,
        )

        rows.append({
            'trainer': tr,
            'total_batches': len(all_tr_batches),
            'ongoing_batches': ongoing_cnt,
            'completed_batches': completed_cnt,
            'upcoming_batches': upcoming_cnt,
            'total_sessions': total_sessions,
            'students_trained': students_trained,
            'experience': tr.trainer_experience or 0,
            'avg_attendance': avg_att_pct,
            'avg_exam_score': avg_exam_pct,
            'topics_activated': topics_activated,
            'courses': course_names,
            'subcourses': sc_names,
            'perf_index': perf_index,
        })
    return rows


def _compute_student_exam_rankings(
    batches_qs,
    subcourse=None,
    topic=None,
    course=None,
    since_dt=None,
    until_dt=None,
) -> list[dict[str, Any]]:
    """Compute reliable SQL-backed student examination rankings across a scoped set of batches."""
    if course is not None:
        batches_qs = batches_qs.filter(course=course)
    batch_list = list(batches_qs)
    batch_ids = [b.batch_id for b in batch_list]
    if not batch_ids:
        return []

    act_qs = ActivatedTopic.objects.filter(batch_id__in=batch_ids).select_related(
        'batch', 'batch__course', 'batch_subcourse', 'batch_subcourse__subcourse', 'topic'
    )
    if subcourse is not None:
        act_qs = act_qs.filter(batch_subcourse__subcourse=subcourse)
    if topic is not None:
        act_qs = act_qs.filter(topic=topic)

    activations = list(act_qs)
    act_ids = [a.activation_id for a in activations]

    # Map students enrolled in these batches
    enr_qs = BatchEnrollment.objects.filter(
        batch_id__in=batch_ids, status__in=['active', 'completed']
    ).select_related('student', 'batch', 'batch__course')

    student_batches: dict[Any, list[Batch]] = {}
    student_objs: dict[Any, StudentProfile] = {}
    for enr in enr_qs:
        student_objs[enr.student_id] = enr.student
        student_batches.setdefault(enr.student_id, []).append(enr.batch)

    # Filter attempts (with optional date range)
    att_qs = StudentTopicAttempt.objects.filter(activated_topic_id__in=act_ids).select_related(
        'student', 'activated_topic__batch', 'activated_topic__batch__course',
        'activated_topic__batch_subcourse__subcourse', 'activated_topic__topic'
    )
    if since_dt is not None:
        att_qs = att_qs.filter(submitted_at__gte=since_dt)
    if until_dt is not None:
        att_qs = att_qs.filter(submitted_at__lte=until_dt)

    attempts_by_student: dict[Any, list[StudentTopicAttempt]] = {}
    for att in att_qs:
        attempts_by_student.setdefault(att.student_id, []).append(att)

    # Acts per batch
    acts_per_batch: dict[Any, list[ActivatedTopic]] = {}
    for a in activations:
        acts_per_batch.setdefault(a.batch_id, []).append(a)

    rankings = []
    for sid, st in student_objs.items():
        st_batches = student_batches.get(sid, [])
        st_act_ids = {a.activation_id for b in st_batches for a in acts_per_batch.get(b.batch_id, [])}
        st_attempts = [att for att in attempts_by_student.get(sid, []) if att.activated_topic_id in st_act_ids]

        completed_cnt = len(st_attempts)
        allocated_cnt = len(st_act_ids)
        pending_cnt = max(0, allocated_cnt - completed_cnt)

        marks_sum = sum(a.marks_obtained for a in st_attempts)
        attempted_possible = sum(a.total_questions for a in st_attempts)
        all_possible = allocated_cnt * 15
        correct_sum = sum(a.correct_answers for a in st_attempts)
        incorrect_sum = sum(a.incorrect_answers for a in st_attempts)

        attempted_pct = round((marks_sum / attempted_possible) * 100.0, 1) if attempted_possible > 0 else 0.0
        overall_pct = round((marks_sum / all_possible) * 100.0, 1) if all_possible > 0 else 0.0

        rankings.append({
            'student': st,
            'batches': st_batches,
            'batch_names': ', '.join(sorted({b.batch_title for b in st_batches})),
            'course_names': ', '.join(sorted({b.course.course_title for b in st_batches if b.course_id})),
            'allocated_exams': allocated_cnt,
            'completed_exams': completed_cnt,
            'pending_exams': pending_cnt,
            'marks_obtained': marks_sum,
            'attempted_possible': attempted_possible,
            'all_possible': all_possible,
            'correct_answers': correct_sum,
            'incorrect_answers': incorrect_sum,
            'attempted_pct': attempted_pct,
            'overall_pct': overall_pct,
            'attempts': st_attempts,
        })

    rankings.sort(
        key=lambda r: (
            -r['attempted_pct'] if r['completed_exams'] > 0 else -1.0,
            -r['marks_obtained'],
            -r['completed_exams'],
            r['student'].student_fullname.lower(),
        )
    )
    for idx, r in enumerate(rankings, start=1):
        r['rank'] = idx
    return rankings


# ==========================================
#  LIVE RAG DOCUMENT CORPUS BUILDER (RBAC-SAFE)
# ==========================================

def _build_rag_corpus(role: str, actor, admin_prof: AdminProfile | None) -> list[dict[str, Any]]:
    """Build fresh in-memory RAG documents strictly scoped to the user's RBAC permissions."""
    docs: list[dict[str, Any]] = []

    inst_label = admin_prof.display_institute_name if admin_prof else 'Ti-fact Meet Academy'
    docs.append({
        'source': 'Platform Guide: Ti-fact Meet Academy LMS',
        'kind': 'platform',
        'text': (
            f"Application purpose and overview: Ti-fact Meet ({inst_label}) is an all-in-one Academy Learning "
            f"Management System (LMS) and Live Virtual Classroom application built for training institutes. "
            f"Use of this application: manage courses, subcourses, topics, batches, trainers, and students; "
            f"conduct HD WebRTC live online classes with waiting-room moderation, screen sharing, and real-time chat; "
            f"track automated attendance and batch progress; assign and grade tasks; run 15-MCQ topic-wise "
            f"online examinations with automatic subcourse completion and performance leaderboards; customize "
            f"white-label institute branding; manage subscriptions (14-day free trial and paid plans); and use "
            f"this role-based RAG AI Assistance chatbot for instant live insights and learning guidance."
        ),
    })

    if admin_prof is not None:
        docs.append({
            'source': f'Institute Profile: {admin_prof.display_institute_name}',
            'kind': 'institute',
            'text': (
                f"Institute {admin_prof.display_institute_name} managed by {admin_prof.admin_fullname}. "
                f"Location: {admin_prof.location or 'Main Campus'}. Contact email: {admin_prof.admin_email}. "
                f"Facilities and services: Live interactive WebRTC virtual classrooms, waiting room moderation, "
                f"screen sharing, recorded sessions, automated attendance tracking, assignments & grading, "
                f"topic-wise 15-MCQ examination portal, and AI-powered learning assistance."
            ),
        })

        for ann in InstituteAnnouncement.objects.filter(admin_profile=admin_prof, is_active=True)[:25]:
            docs.append({
                'source': f'{ann.get_category_display()}: {ann.title}',
                'kind': 'announcement',
                'text': f"{ann.get_category_display()} — {ann.title}: {ann.content}",
            })

        for c in CourseCurriculum.objects.filter(created_by_admin=admin_prof):
            docs.append({
                'source': f'Course: {c.course_title}',
                'kind': 'course',
                'text': f"Course {c.course_title} ({c.get_course_status_display()}, duration {c.course_duration or 'Flexible'}): {c.course_description or ''}",
            })

    for sc in get_available_subcourses_for_admin(admin_prof):
        t_titles = list(Topic.objects.filter(subcourse=sc).values_list('title', flat=True))
        docs.append({
            'source': f'Subcourse: {sc.name}',
            'kind': 'subcourse',
            'text': f"Subcourse {sc.name}: {sc.description}. Topics covered: {', '.join(t_titles)}.",
        })

    for b in _get_scoped_batches(role, actor, admin_prof, student_enrolled_only=False):
        sc_names = list(BatchSubCourse.objects.filter(batch=b).values_list('subcourse__name', flat=True))
        docs.append({
            'source': f'Batch: {b.batch_title}',
            'kind': 'batch',
            'text': (
                f"Batch {b.batch_title} ({b.get_batch_status_display()}) for course {b.course.course_title} "
                f"by trainer {b.trainer.trainer_full_name}. Timing: {b.format_timing_display()}. "
                f"Subcourses: {', '.join(sc_names) or 'General'}. {b.batch_descriptions or ''}"
            ),
        })

    for tr in _get_scoped_trainers(role, actor, admin_prof):
        skills = ', '.join(tr.trainer_skills or [])
        docs.append({
            'source': f'Trainer: {tr.trainer_full_name}',
            'kind': 'trainer',
            'text': (
                f"Trainer {tr.trainer_full_name} (@{tr.trainer_username}), qualification {tr.trainer_qualification or 'Specialist'}, "
                f"experience {tr.trainer_experience} years, skills: {skills}. {tr.trainer_bio or ''}"
            ),
        })

    # Authorized student documents (Admin/Branch Manager/Trainer see their authorized students; Student sees ONLY self)
    if role == 'branch_manager' and getattr(actor, 'branch', None) is not None and admin_prof is not None:
        from branch.services import (
            build_dashboard_analytics,
            compute_branch_subcourse_demand,
            compute_student_subcourse_tracking,
            compute_trainer_free_slots,
        )
        br = actor.branch
        bm_analytics = build_dashboard_analytics(admin_prof, branch_id=br.branch_id)
        bk = bm_analytics['kpis']
        docs.append({
            'source': f'Branch Profile: {br.branch_name}',
            'kind': 'branch',
            'text': (
                f"Branch {br.branch_name} ({br.branch_code}) in {br.city or 'Main City'}, managed by {actor.full_name}. "
                f"Trainers: {bk['total_trainers']}, Students: {bk['total_students']} ({bk['active_students']} active, "
                f"{bk['completed_students']} completed), Batches: {bk['total_batches']} ({bk['ongoing_batches']} ongoing, "
                f"{bk['completed_batches']} done), Sessions conducted: {bk['sessions_conducted']}, "
                f"Attendance avg {bk['avg_attendance']}%, highest {bk['highest_attendance']}% ({bk['highest_attendance_student'] or 'N/A'}), "
                f"lowest {bk['lowest_attendance']}% ({bk['lowest_attendance_student'] or 'N/A'})."
            ),
        })
        demand = compute_branch_subcourse_demand(admin_prof, br)
        if demand['subcourse_rows']:
            summary_parts = [
                f"{r['name']}: {r['waiting_count']} waiting, {r['ongoing_count']} ongoing, {r['not_completed_count']} not completed"
                for r in demand['subcourse_rows'][:12]
            ]
            docs.append({
                'source': f'Branch Batch Planning ({br.branch_name})',
                'kind': 'branch_demand',
                'text': f"Subcourse pending & waiting students in {br.branch_name}: {'; '.join(summary_parts)}.",
            })
        if demand['common_waiting_groups']:
            grp_parts = [
                f"{g['student_count']} common students ({', '.join(s['full_name'] for s in g['students'])}) waiting for {', '.join(g['subcourse_names'])}"
                for g in demand['common_waiting_groups'][:8]
            ]
            docs.append({
                'source': f'Common Waiting Students ({br.branch_name})',
                'kind': 'branch_demand',
                'text': f"Common multi-subcourse waiting groups in {br.branch_name}: {'; '.join(grp_parts)}.",
            })
        for tr in _get_scoped_trainers(role, actor, admin_prof):
            slots = compute_trainer_free_slots(tr.trainer_id)['free_slots']
            docs.append({
                'source': f'Branch Trainer Availability: {tr.trainer_full_name}',
                'kind': 'trainer',
                'text': f"Branch trainer {tr.trainer_full_name} free slots: {', '.join(slots) or 'Fully booked'}.",
            })
        branch_sts = list(_get_scoped_students(role, actor, admin_prof))
        st_track = compute_student_subcourse_tracking([s.student_id for s in branch_sts], branch_id=br.branch_id)
        for st in branch_sts:
            tr_sc = st_track.get(st.student_id, {})
            ong = ', '.join(x['name'] for x in tr_sc.get('ongoing', [])) or 'None'
            comp = ', '.join(x['name'] for x in tr_sc.get('completed', [])) or 'None'
            unalloc = ', '.join(x['name'] for x in tr_sc.get('unallocated', [])) or 'None'
            docs.append({
                'source': f'Branch Student: {st.student_fullname}',
                'kind': 'student',
                'text': (
                    f"Student {st.student_fullname} (@{st.student_username}), email {st.student_email}, "
                    f"status {'Active' if st.is_active else 'Deactivated'}, branch {br.branch_name}. "
                    f"Ongoing subcourses: {ong}. Completed subcourses: {comp}. Unallocated/waiting subcourses: {unalloc}."
                ),
            })
    elif role in ('admin', 'trainer'):
        for st in _get_scoped_students(role, actor, admin_prof):
            docs.append({
                'source': f'Student: {st.student_fullname}',
                'kind': 'student',
                'text': f"Student {st.student_fullname} (@{st.student_username}), email {st.student_email}, status {'Active' if st.is_active else 'Deactivated'}.",
            })
    elif role == 'student':
        docs.append({
            'source': f'My Profile: {actor.student_fullname}',
            'kind': 'student',
            'text': f"Student {actor.student_fullname} (@{actor.student_username}), email {actor.student_email}.",
        })

    return docs


# ==========================================
#  ENTITY EXTRACTION & CONVERSATIONAL MEMORY
# ==========================================

def _extract_entities_and_filters(
    query: str,
    role: str,
    actor,
    admin_prof: AdminProfile | None,
    memory: dict[str, Any],
) -> dict[str, Any]:
    q_low = (query or '').lower().strip()

    # Numeric Top-N extraction
    top_n = 5
    m_top = re.search(r'\btop\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b', q_low)
    word_num = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10}
    if m_top:
        raw_n = m_top.group(1)
        top_n = min(25, max(1, int(raw_n) if raw_n.isdigit() else word_num.get(raw_n, 5)))

    # Threshold extraction (e.g., "below 50%", "under 60", "less than 40%", "above 80%")
    threshold_op = None
    threshold_val = None
    m_below = re.search(r'\b(?:below|under|less than|<)\s*(\d{1,3})\s*%?', q_low)
    m_above = re.search(r'\b(?:above|over|more than|greater than|>=|>)\s*(\d{1,3})\s*%?', q_low)
    if m_below:
        threshold_op = 'below'
        threshold_val = float(m_below.group(1))
    elif m_above:
        threshold_op = 'above'
        threshold_val = float(m_above.group(1))

    # Date range extraction
    since_dt = None
    until_dt = None
    date_label = None
    now_dt = timezone.now()
    if 'today' in q_low:
        since_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        date_label = 'Today'
    elif 'this week' in q_low or 'last 7 days' in q_low or 'past week' in q_low:
        since_dt = now_dt - timedelta(days=7)
        date_label = 'Last 7 Days'
    elif 'this month' in q_low or 'last 30 days' in q_low or 'past month' in q_low:
        since_dt = now_dt - timedelta(days=30)
        date_label = 'Last 30 Days'
    else:
        m_days = re.search(r'\blast\s+(\d+)\s+days?\b', q_low)
        if m_days:
            days = max(1, min(365, int(m_days.group(1))))
            since_dt = now_dt - timedelta(days=days)
            date_label = f'Last {days} Days'

    # Entity lookup from live tenant DB (longest match first to avoid partial collisions)
    subcourses = list(get_available_subcourses_for_admin(admin_prof))
    subcourses.sort(key=lambda s: -len(s.name))
    matched_subcourse = None
    for sc in subcourses:
        sc_low = sc.name.lower()
        sc_base = sc_low.replace('.js', '').strip()
        if re.search(r'(?<![a-z0-9])' + re.escape(sc_low) + r'(?![a-z0-9])', q_low) or (
            len(sc_base) >= 3 and re.search(r'(?<![a-z0-9])' + re.escape(sc_base) + r'(?![a-z0-9])', q_low)
        ):
            matched_subcourse = sc
            break

    courses = list(CourseCurriculum.objects.filter(created_by_admin=admin_prof)) if admin_prof else []
    courses.sort(key=lambda c: -len(c.course_title))
    matched_course = None
    for c in courses:
        if c.course_title.lower() in q_low:
            matched_course = c
            break

    batches = list(_get_scoped_batches(role, actor, admin_prof, student_enrolled_only=False))
    batches.sort(key=lambda b: -len(b.batch_title))
    matched_batch = None
    for b in batches:
        b_low = b.batch_title.lower()
        if len(b_low) >= 3 and b_low in q_low:
            matched_batch = b
            break

    topics = list(Topic.objects.filter(subcourse__in=subcourses).select_related('subcourse'))
    topics.sort(key=lambda t: -len(t.title))
    matched_topic = None
    for t in topics:
        if t.title.lower() in q_low:
            matched_topic = t
            if matched_subcourse is None:
                matched_subcourse = t.subcourse
            break

    trainers = list(_get_scoped_trainers(role, actor, admin_prof))
    trainers.sort(key=lambda t: -len(t.trainer_full_name))
    matched_trainer = None
    for tr in trainers:
        if tr.trainer_full_name.lower() in q_low or tr.trainer_username.lower() in q_low:
            matched_trainer = tr
            break

    students = list(_get_scoped_students(role, actor, admin_prof))
    students.sort(key=lambda s: -len(s.student_fullname))
    matched_student = None
    for st in students:
        if st.student_fullname.lower() in q_low or st.student_username.lower() in q_low:
            matched_student = st
            break

    # Follow-up inheritance from session memory when user asks short follow-ups
    is_followup = bool(
        re.search(r'\b(that|those|them|there|same|this batch|what about|how about|only|also|and in)\b', q_low)
        or len(q_low.split()) <= 4
    )
    if is_followup and memory:
        if matched_batch is None and memory.get('batch_id'):
            matched_batch = next((b for b in batches if str(b.batch_id) == memory['batch_id']), None)
        if matched_subcourse is None and memory.get('subcourse_id') and not matched_course:
            matched_subcourse = next((s for s in subcourses if str(s.subcourse_id) == memory['subcourse_id']), None)

    return {
        'q_low': q_low,
        'top_n': top_n,
        'threshold_op': threshold_op,
        'threshold_val': threshold_val,
        'since_dt': since_dt,
        'until_dt': until_dt,
        'date_label': date_label,
        'course': matched_course,
        'subcourse': matched_subcourse,
        'topic': matched_topic,
        'batch': matched_batch,
        'trainer': matched_trainer,
        'student': matched_student,
        'is_followup': is_followup,
    }


def _detect_intent(query: str, role: str, ent: dict[str, Any], memory: dict[str, Any]) -> str:
    q = ent['q_low']

    # 1. Privacy guard: Student asking for another student's private personal details (email/password/phone)
    if role == 'student' and ent['student'] is not None and any(
        k in q for k in ('email', 'password', 'mobile', 'phone', 'contact', 'private', 'personal', 'profile', 'details')
    ):
        return 'specific_student_lookup'

    # 2. Personalized Student Learning Guidance
    if role == 'student' and any(k in q for k in (
        'guidance', 'recommend', 'what to learn', 'what should i learn', 'next learning',
        'weak topic', 'revise', 'improve', 'study plan', 'my progress', 'my learning',
        'my performance', 'my exam', 'my score', 'my marks', 'next step',
    )):
        return 'student_personal_guidance'

    # 3. Trainer's own profile & session stats
    if role == 'trainer' and any(k in q for k in (
        'my profile', 'my session', 'my training', 'i conducted', 'i trained',
        'my overall', 'my trainer', 'how many sessions have i', 'how many students have i',
    )):
        return 'trainer_own_profile'

    # 3b. Branch Subcourse Demand / Waiting / Unallocated / Common Multi-Subcourse Students
    if role in ('branch_manager', 'admin') and any(k in q for k in (
        'waiting', 'unallocated', 'common student', 'multiple subcourse', 'not completed',
        'still not completed', 'plan batch', 'new batch', 'create batch', 'subcourse demand',
        'pending subcourse', 'batch planning',
    )):
        return 'branch_subcourse_demand'

    # 3c. Attendance Analytics & Calculation Rules (whole-word matching so 'latest' != 'late')
    if re.search(r'\b(attendance|absent|late|partial|present|attended)\b', q) or any(
        k in q for k in ('highest attend', 'lowest attend')
    ):
        return 'attendance_analytics'

    # 4. Pending / Completed Examinations queries
    if any(k in q for k in ('pending exam', 'not attempted', 'completed all exam', 'finished all exam', 'incomplete learning', 'incomplete progress', 'who has not submitted')):
        return 'pending_or_completed_exams'

    # 5. Low performers / threshold queries (e.g. "below 50%", "poorly", "need attention", "low score")
    if ent['threshold_op'] == 'below' or any(k in q for k in (
        'poor', 'poorly', 'low score', 'low perform', 'weak student', 'need attention',
        'needs attention', 'additional training', 'struggling', 'failing', 'lowest',
    )):
        return 'low_performers'

    # 6. Top students / rankings / leaderboard
    if ent['threshold_op'] == 'above' or any(k in q for k in (
        'top student', 'top perform', 'top 5', 'top 3', 'top 10', 'rank', 'ranking',
        'leaderboard', 'best student', 'highest mark', 'highest score', 'topper',
    )):
        return 'top_students'

    # 7. Trainer queries & comparisons
    if any(k in q for k in (
        'trainer', 'faculty', 'instructor', 'teacher', 'highest number of session',
        'most session', 'most experienced', 'trained the highest', 'best suited',
        'who handles', 'who teaches', 'compare trainer',
    )) or ent['trainer'] is not None:
        return 'trainer_analytics'

    # 8. Specific student lookup (when a student name/username is mentioned)
    if ent['student'] is not None:
        return 'specific_student_lookup'

    # 9. Performance comparison / best subcourse / exam analytics
    if any(k in q for k in (
        'best-performing subcourse', 'best performing subcourse', 'subcourse-wise',
        'topic-wise', 'batch-wise performance', 'course-wise exam', 'exam result',
        'examination performance', 'performance comparison', 'compare batch', 'analytics',
    )):
        return 'performance_analytics'

    # 10. Batch info & completion progress
    if any(k in q for k in (
        'batch', 'ongoing', 'completed batch', 'upcoming batch', 'completion percentage',
        'remaining topic', 'pending topic', 'completed topic', 'batch progress',
    )) or ent['batch'] is not None:
        return 'batches_info'

    # 11. Courses, Subcourses & Topics catalog
    if any(k in q for k in (
        'subcourse', 'sub-course', 'topic', 'syllabus', 'curriculum', 'available course',
        'courses available', 'what courses', 'list courses',
    )) or ent['subcourse'] is not None or ent['course'] is not None:
        return 'courses_subcourses_topics'

    # 12. Platform / Application Purpose, Features, Help & Greetings
    if any(k in q for k in (
        'use of this app', 'use of this application', 'use of the app', 'use of the application',
        'this application', 'this app', 'this platform', 'this portal', 'this software', 'this system',
        'what is tifact', 'what is ti-fact', 'purpose of this', 'what can you do', 'how can you help',
        'how does this work', 'how to use', 'features of', 'capabilities', 'who are you',
    )) or re.fullmatch(r'(hi|hello|hey|help|good morning|good afternoon|good evening)[!?. ]*', q):
        return 'platform_about'

    # 13. Institute / Branch Overview, Counts, Facilities, Announcements
    if any(k in q for k in (
        'institute', 'branch', 'overview', 'summary', 'total number', 'how many', 'facilit',
        'service', 'announcement', 'update', 'about', 'statistics', 'stats', 'deactivated',
    )):
        if 'deactivated' in q and role in ('admin', 'branch_manager'):
            return 'students_list'
        return 'institute_overview'

    # 14. Student list query (Admin / Branch Manager / Trainer)
    if any(k in q for k in ('student', 'enrolled', 'learners')):
        return 'students_list'

    # Follow-up fallback using last intent
    if ent['is_followup'] and memory.get('last_intent'):
        return memory['last_intent']

    return 'rag_semantic_search'


# ==========================================
#  OPTIONAL LLM POLISH (STRICTLY GROUNDED)
# ==========================================

def _maybe_polish_with_llm(query: str, role: str, grounded_summary: str, tables: list[dict]) -> str:
    """
    If OPENAI_API_KEY or GEMINI_API_KEY is explicitly configured in environment,
    optionally polish the narrative strictly from the grounded retrieved facts.
    Always falls back cleanly to grounded_summary without ever failing or fabricating.
    """
    openai_key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not openai_key:
        return grounded_summary

    try:
        import requests
        compact_facts = grounded_summary[:1800]
        if tables:
            t0 = tables[0]
            compact_facts += f"\nTable ({t0.get('title')}): columns={t0.get('columns')}, rows={t0.get('rows', [])[:8]}"

        resp = requests.post(
            'https://api.openai.com/v1/chat/completions',
            headers={
                'Authorization': f'Bearer {openai_key}',
                'Content-Type': 'application/json',
            },
            json={
                'model': os.environ.get('OPENAI_MODEL', 'gpt-4o-mini'),
                'temperature': 0.2,
                'max_tokens': 240,
                'messages': [
                    {
                        'role': 'system',
                        'content': (
                            f"You are the Ti-fact Meet AI Assistant for the {role} panel. "
                            "Rewrite the factual summary below into a concise, helpful 2-4 sentence answer. "
                            "NEVER invent numbers, names, or facts that are not in the provided context."
                        ),
                    },
                    {
                        'role': 'user',
                        'content': f"User Question: {query}\n\nVerified Database Facts:\n{compact_facts}",
                    },
                ],
            },
            timeout=4,
        )
        if resp.status_code == 200:
            data = resp.json()
            text = (data.get('choices') or [{}])[0].get('message', {}).get('content', '').strip()
            if text:
                return text
    except Exception:
        pass
    return grounded_summary


# ==========================================
#  MAIN ENTRY POINT: PROCESS RAG QUERY
# ==========================================

def answer_rag_query(role: str, actor, query: str, memory: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Execute the complete Hybrid RAG pipeline for the authenticated user.
    Returns:
      {
        'answer': str,
        'kpis': [{'label': ..., 'value': ..., 'tone': ...}],
        'tables': [{'title': ..., 'columns': [...], 'rows': [[...]]}],
        'recommendations': [str],
        'sources': [str],
        'followups': [str],
        'intent': str,
        'updated_memory': dict,
      }
    """
    ensure_default_exam_catalog()
    memory = dict(memory or {})
    admin_prof = _resolve_owning_admin(role, actor)

    # 1. Build live RBAC-safe RAG corpus & retrieve semantically matching documents
    corpus = _build_rag_corpus(role, actor, admin_prof)
    retriever = LiveTFIDFRetriever(corpus)
    retrieved_docs = retriever.search(query, top_k=5)
    rag_sources = [d['source'] for d in retrieved_docs]

    # 2. Extract entities, thresholds, date filters & intent (with conversational memory)
    ent = _extract_entities_and_filters(query, role, actor, admin_prof, memory)
    intent = _detect_intent(query, role, ent, memory)

    kpis: list[dict[str, str]] = []
    tables: list[dict[str, Any]] = []
    recommendations: list[str] = []
    followups: list[str] = []
    answer = ''

    # Helper for updating session conversational memory
    new_memory = dict(memory)
    new_memory['last_intent'] = intent
    if ent['batch']:
        new_memory['batch_id'] = str(ent['batch'].batch_id)
        new_memory['batch_title'] = ent['batch'].batch_title
    if ent['subcourse']:
        new_memory['subcourse_id'] = str(ent['subcourse'].subcourse_id)
        new_memory['subcourse_name'] = ent['subcourse'].name
    if ent['course']:
        new_memory['course_id'] = str(ent['course'].course_id)
        new_memory['course_title'] = ent['course'].course_title

    # ==========================================================
    #  INTENT HANDLERS (100% LIVE SQL/ORM + RAG GROUNDED)
    # ==========================================================

    if intent == 'branch_subcourse_demand' and role in ('branch_manager', 'admin'):
        from branch.services import compute_branch_subcourse_demand
        if role == 'branch_manager' and getattr(actor, 'branch', None) is not None:
            br = actor.branch
            demand = compute_branch_subcourse_demand(admin_prof, br)
            scope_lbl = br.branch_name
        else:
            # Admin fallback: aggregate across all active students if asked
            from branch.models import Branch
            first_br = Branch.objects.filter(created_by_admin=admin_prof, is_active=True).first()
            if first_br:
                demand = compute_branch_subcourse_demand(admin_prof, first_br)
                scope_lbl = first_br.branch_name
            else:
                demand = {'subcourse_rows': [], 'common_waiting_groups': [], 'multi_waiting_students': [], 'total_waiting_students': 0, 'total_not_completed_entries': 0}
                scope_lbl = 'Institute'

        kpis = [
            {'label': 'Students Waiting', 'value': str(demand['total_waiting_students']), 'tone': 'warning'},
            {'label': 'Pending Subcourses', 'value': str(len(demand['subcourse_rows'])), 'tone': 'info'},
            {'label': 'Common Multi-Subcourse Groups', 'value': str(len(demand['common_waiting_groups'])), 'tone': 'success'},
            {'label': 'Multi-Waiting Students', 'value': str(len(demand['multi_waiting_students'])), 'tone': 'primary'},
        ]
        if demand['subcourse_rows']:
            tables.append({
                'title': f'Subcourse-Wise Pending & Waiting Students ({scope_lbl})',
                'columns': ['Subcourse', 'Waiting (Unallocated)', 'Ongoing', 'Not Completed', 'Waiting Students'],
                'rows': [
                    [
                        r['name'],
                        str(r['waiting_count']),
                        str(r['ongoing_count']),
                        str(r['not_completed_count']),
                        ', '.join(s['full_name'] for s in r['waiting_students']) or '—',
                    ]
                    for r in demand['subcourse_rows']
                ],
            })
        if demand['common_waiting_groups']:
            tables.append({
                'title': f'Common Students Waiting for Multiple Subcourses ({scope_lbl})',
                'columns': ['Shared Waiting Subcourses', 'Common Students Count', 'Student Names'],
                'rows': [
                    [
                        ', '.join(g['subcourse_names']),
                        str(g['student_count']),
                        ', '.join(s['full_name'] for s in g['students']),
                    ]
                    for g in demand['common_waiting_groups']
                ],
            })
            top_g = demand['common_waiting_groups'][0]
            recommendations.append(
                f"Create a combined batch for {', '.join(top_g['subcourse_names'])} — {top_g['student_count']} common student(s) "
                f"({', '.join(s['full_name'] for s in top_g['students'])}) are ready to enroll together."
            )
        if demand['multi_waiting_students']:
            tables.append({
                'title': f'Individual Students Waiting for 2+ Subcourses ({scope_lbl})',
                'columns': ['Student', 'Waiting Count', 'Waiting Subcourses'],
                'rows': [
                    [
                        f"{s['full_name']} (@{s['username']})",
                        str(s['waiting_count']),
                        ', '.join(sc['name'] for sc in s['waiting_subcourses']),
                    ]
                    for s in demand['multi_waiting_students']
                ],
            })
        if demand['subcourse_rows']:
            top_sc = demand['subcourse_rows'][0]
            answer = (
                f"In {scope_lbl}, {demand['total_waiting_students']} active student(s) are currently waiting for batch allocation "
                f"across {len(demand['subcourse_rows'])} pending subcourse(s). Highest demand is for {top_sc['name']} "
                f"({top_sc['waiting_count']} waiting, {top_sc['ongoing_count']} ongoing, {top_sc['not_completed_count']} total not completed). "
                f"Found {len(demand['common_waiting_groups'])} common multi-subcourse group(s) ready to batch together."
            )
        else:
            answer = f"All enrolled subcourses for active students in {scope_lbl} are either completed or already allocated to batches!"
        rag_sources = list(dict.fromkeys([f"Branch Batch Planning ({scope_lbl})"] + rag_sources))
        followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    elif intent == 'attendance_analytics':
        from django.db.models import Max, Min
        batches_qs = _get_scoped_batches(role, actor, admin_prof, student_enrolled_only=(role == 'student'))
        if ent['batch'] is not None:
            batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
        batch_ids = list(batches_qs.values_list('batch_id', flat=True))
        att_qs = Attendance.objects.filter(live_class__batch_id__in=batch_ids)
        if role == 'student':
            att_qs = att_qs.filter(student=actor)
        elif ent['student'] is not None:
            att_qs = att_qs.filter(student=ent['student'])

        agg = att_qs.aggregate(
            total=Count('attendance_id'),
            avg_pct=Avg('attendance_percentage'),
            high_pct=Max('attendance_percentage'),
            low_pct=Min('attendance_percentage'),
            present=Count('attendance_id', filter=Q(attendance_status='present')),
            late=Count('attendance_id', filter=Q(attendance_status='late')),
            partial=Count('attendance_id', filter=Q(attendance_status='partial')),
            absent=Count('attendance_id', filter=Q(attendance_status='absent')),
        )
        avg_v = round(float(agg['avg_pct']), 1) if agg['avg_pct'] is not None else 0.0
        hi_v = round(float(agg['high_pct']), 1) if agg['high_pct'] is not None else 0.0
        lo_v = round(float(agg['low_pct']), 1) if agg['low_pct'] is not None else 0.0

        st_rows = list(
            att_qs.values('student_id', 'student__student_fullname', 'student__student_username')
            .annotate(
                total_c=Count('attendance_id', distinct=True),
                attended=Count('attendance_id', filter=Q(attendance_status__in=['present', 'late', 'partial'])),
                total_mins=Sum('total_attended_minutes'),
                avg_pct=Avg('attendance_percentage'),
                max_pct=Max('attendance_percentage'),
                min_pct=Min('attendance_percentage'),
            )
            .order_by('-avg_pct')
        )
        hi_st = max(st_rows, key=lambda r: (float(r['max_pct'] or 0), float(r['avg_pct'] or 0))) if st_rows else None
        lo_st = min(st_rows, key=lambda r: (float(r['min_pct']) if r['min_pct'] is not None else 101.0, float(r['avg_pct']) if r['avg_pct'] is not None else 101.0)) if st_rows else None

        scope_label = actor.branch.branch_name if (role == 'branch_manager' and getattr(actor, 'branch', None)) else (admin_prof.display_institute_name if admin_prof else 'Your Scope')
        kpis = [
            {'label': 'Avg Attendance', 'value': f"{avg_v}%", 'tone': 'success'},
            {'label': 'Highest Attendance', 'value': f"{hi_v}% ({hi_st['student__student_fullname']})" if hi_st else f"{hi_v}%", 'tone': 'info'},
            {'label': 'Lowest Attendance', 'value': f"{lo_v}% ({lo_st['student__student_fullname']})" if lo_st else f"{lo_v}%", 'tone': 'danger'},
            {'label': 'P / L / Part / Abs', 'value': f"{agg['present'] or 0} / {agg['late'] or 0} / {agg['partial'] or 0} / {agg['absent'] or 0}", 'tone': 'primary'},
        ]
        b_att = list(
            att_qs.values('live_class__batch__batch_title', 'live_class__batch__trainer__trainer_full_name')
            .annotate(
                sessions=Count('live_class_id', distinct=True),
                avg_pct=Avg('attendance_percentage'),
                records=Count('attendance_id', distinct=True),
            )
            .order_by('-avg_pct')
        )
        if b_att:
            tables.append({
                'title': f'Batch-Wise Attendance ({scope_label})',
                'columns': ['Batch', 'Trainer', 'Sessions', 'Records', 'Avg %'],
                'rows': [
                    [r['live_class__batch__batch_title'], r['live_class__batch__trainer__trainer_full_name'], str(r['sessions']), str(r['records']), f"{round(float(r['avg_pct'] or 0), 1)}%"]
                    for r in b_att
                ],
            })
        if st_rows and role != 'student':
            tables.append({
                'title': f'Student-Wise Attendance ({scope_label})',
                'columns': ['Student', 'Attended / Total', 'Total Mins', 'Avg %'],
                'rows': [
                    [f"{r['student__student_fullname']} (@{r['student__student_username']})", f"{r['attended']} / {r['total_c']}", f"{r['total_mins'] or 0}m", f"{round(float(r['avg_pct'] or 0), 1)}%"]
                    for r in st_rows[:25]
                ],
            })
        answer = (
            f"Attendance summary for {scope_label}: average attendance is {avg_v}% across {agg['total'] or 0} record(s) "
            f"(Present: {agg['present'] or 0}, Late: {agg['late'] or 0}, Partial: {agg['partial'] or 0}, Absent: {agg['absent'] or 0}). "
            + (f"Highest: {hi_v}% ({hi_st['student__student_fullname']}); Lowest: {lo_v}% ({lo_st['student__student_fullname']}). " if hi_st and lo_st else "")
            + "Calculation rule: Present = joined within 15 min & attended ≥ 50%; Late = joined > 15 min after start; Partial = joined within 15 min & attended < 50%; Absent = never joined."
        )
        rag_sources = list(dict.fromkeys([f"Attendance Analytics ({scope_label})"] + rag_sources))
        followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    elif intent == 'student_personal_guidance' and role == 'student':
        report = compute_student_exam_report(actor, batch_id=ent['batch'].batch_id if ent['batch'] else None)
        summary = report['summary']
        enrolled_batches = list(_get_scoped_batches('student', actor, admin_prof, student_enrolled_only=True))

        kpis = [
            {'label': 'Overall Exam %', 'value': f"{summary['overall_percentage']}%", 'tone': 'info'},
            {'label': 'Completed Exams', 'value': f"{summary['completed_count']} / {summary['total_allocated']}", 'tone': 'success'},
            {'label': 'Pending Exams', 'value': str(summary['pending_count']), 'tone': 'warning'},
            {'label': 'Correct / Wrong', 'value': f"{summary['total_correct_answers']} / {summary['total_incorrect_answers']}", 'tone': 'primary'},
        ]

        # Batch progress table
        batch_rows = []
        next_topics_queue = []
        for b in enrolled_batches:
            comp = _compute_batch_completion(b)
            completed_scs = [i['subcourse'].name for i in comp['progress']['completed_subcourses']]
            pending_scs = [i['subcourse'].name for i in comp['progress']['subcourse_items'] if not i['is_completed']]
            batch_rows.append([
                b.batch_title,
                f"{comp['completion_pct']}%",
                ', '.join(completed_scs) or 'None yet',
                ', '.join(pending_scs) or 'All Completed',
                f"{comp['completed_topics_count']}/{comp['total_topics']} topics",
            ])
            next_topics_queue.extend(comp['remaining_topic_titles'][:3])

        if batch_rows:
            tables.append({
                'title': 'Your Batch Learning Progress',
                'columns': ['Batch', 'Completion %', 'Completed Subcourses', 'Pending Subcourses', 'Topics Covered'],
                'rows': batch_rows,
            })

        # Weak & Completed topics analysis
        weak_topics = [r for r in report['completed_rows'] if r['percentage'] < 60.0]
        weak_topics.sort(key=lambda r: r['percentage'])

        if report['topic_rows']:
            tables.append({
                'title': 'Your Topic-Wise Examination Status',
                'columns': ['Subcourse', 'Topic', 'Status', 'Marks', 'Percentage'],
                'rows': [
                    [
                        r['subcourse'].name,
                        r['topic'].title,
                        'Completed' if r['is_completed'] else 'Pending',
                        f"{r['marks_obtained']}/{r['total_questions']}" if r['is_completed'] else '—',
                        f"{r['percentage']}%" if r['is_completed'] else 'Pending',
                    ]
                    for r in report['topic_rows'][:12]
                ],
            })

        if report['pending_rows']:
            pending_names = ', '.join(f"{r['subcourse'].name}: {r['topic'].title}" for r in report['pending_rows'][:3])
            recommendations.append(f"Attempt your {len(report['pending_rows'])} pending examination(s) first: {pending_names}.")
        if weak_topics:
            weak_str = ', '.join(f"{r['topic'].title} ({r['percentage']}%)" for r in weak_topics[:3])
            recommendations.append(f"Revise your weak topic(s) where you scored below 60%: {weak_str}.")
        if next_topics_queue:
            recommendations.append(f"Recommended next curriculum topics to prepare for: {', '.join(next_topics_queue[:3])}.")
        if summary['completed_count'] > 0 and summary['overall_percentage'] >= 80:
            recommendations.append("Strong examination consistency! Challenge yourself with advanced practice projects and help peers in live classes.")
        elif not recommendations:
            recommendations.append("Stay consistent in live classes and attempt each topic's 15-MCQ exam as soon as your trainer activates it.")

        answer = (
            f"Hi {actor.student_fullname}! You are enrolled in {len(enrolled_batches)} batch(es) with an overall examination score of "
            f"{summary['overall_percentage']}% ({summary['total_marks_obtained']}/{summary['total_possible_marks']} marks across "
            f"{summary['completed_count']} completed exam(s), {summary['pending_count']} pending)."
        )
        rag_sources = list(dict.fromkeys([f"Student Exam Report: {actor.student_fullname}"] + rag_sources))
        followups = [
            'Show top-performing students across the institute',
            'Who is the best trainer for my subcourses?',
            'Show all ongoing and completed batches',
        ]

    elif intent == 'trainer_own_profile' and role == 'trainer':
        t_metrics = _compute_trainer_metrics(TrainerProfile.objects.filter(trainer_id=actor.trainer_id))
        tm = t_metrics[0] if t_metrics else None
        if tm:
            kpis = [
                {'label': 'Batches Allocated', 'value': str(tm['total_batches']), 'tone': 'primary'},
                {'label': 'Sessions Conducted', 'value': str(tm['total_sessions']), 'tone': 'info'},
                {'label': 'Students Trained', 'value': str(tm['students_trained']), 'tone': 'success'},
                {'label': 'Avg Exam Score', 'value': f"{tm['avg_exam_score']}%", 'tone': 'warning'},
            ]
            tables.append({
                'title': f"Trainer Profile Summary — {actor.trainer_full_name}",
                'columns': ['Metric', 'Value'],
                'rows': [
                    ['Username / Email', f"@{actor.trainer_username} • {actor.trainer_email}"],
                    ['Qualification & Experience', f"{actor.trainer_qualification or 'N/A'} • {tm['experience']} year(s)"],
                    ['Skills', ', '.join(actor.trainer_skills or []) or 'General'],
                    ['Batches Breakdown', f"{tm['ongoing_batches']} On-Going • {tm['completed_batches']} Completed • {tm['upcoming_batches']} Upcoming"],
                    ['Courses Handled', ', '.join(tm['courses']) or 'None yet'],
                    ['Subcourses Handled', ', '.join(tm['subcourses']) or 'None mapped yet'],
                    ['Topics Activated', str(tm['topics_activated'])],
                    ['Average Class Attendance', f"{tm['avg_attendance']}%"],
                ],
            })
            answer = (
                f"Here is your live training profile, {actor.trainer_full_name}: you manage {tm['total_batches']} batch(es) "
                f"({tm['ongoing_batches']} ongoing, {tm['completed_batches']} completed), have conducted {tm['total_sessions']} session(s), "
                f"and trained {tm['students_trained']} unique student(s) with an average student exam score of {tm['avg_exam_score']}%."
            )
            followups = [
                'Who are the top 5 students in my batches?',
                'Show my batch progress, completed & pending topics',
                'Show students who scored below 50%',
            ]

    elif intent == 'trainer_analytics':
        trainers_qs = _get_scoped_trainers(role, actor, admin_prof)
        if ent['trainer'] is not None:
            trainers_qs = trainers_qs.filter(trainer_id=ent['trainer'].trainer_id)
        metrics = _compute_trainer_metrics(
            trainers_qs,
            subcourse_filter=ent['subcourse'],
            course_filter=ent['course'],
            branch_id=getattr(actor, 'branch_id', None) if role == 'branch_manager' else None,
        )

        if not metrics:
            scope_txt = ent['subcourse'].name if ent['subcourse'] else (ent['course'].course_title if ent['course'] else 'your query')
            answer = f"I could not find any trainer records currently assigned to or matching {scope_txt} in the institute database."
        else:
            q_low = ent['q_low']
            if 'session' in q_low:
                metrics.sort(key=lambda m: (-m['total_sessions'], -m['students_trained']))
                sort_note = 'highest number of sessions conducted'
            elif 'student' in q_low and ('highest' in q_low or 'most' in q_low or 'trained' in q_low):
                metrics.sort(key=lambda m: (-m['students_trained'], -m['total_sessions']))
                sort_note = 'highest number of students trained'
            elif 'experience' in q_low:
                metrics.sort(key=lambda m: (-m['experience'], -m['perf_index']))
                sort_note = 'years of teaching experience'
            else:
                metrics.sort(key=lambda m: (-m['perf_index'], -m['avg_exam_score'], -m['total_sessions']))
                sort_note = 'overall training performance (exam results, attendance, sessions & experience)'

            top_t = metrics[0]
            subject_label = f" for {ent['subcourse'].name}" if ent['subcourse'] else (f" for {ent['course'].course_title}" if ent['course'] else '')
            kpis = [
                {'label': 'Top Ranked Trainer', 'value': top_t['trainer'].trainer_full_name, 'tone': 'warning'},
                {'label': 'Sessions Conducted', 'value': str(top_t['total_sessions']), 'tone': 'info'},
                {'label': 'Students Trained', 'value': str(top_t['students_trained']), 'tone': 'success'},
                {'label': 'Avg Exam Score', 'value': f"{top_t['avg_exam_score']}%", 'tone': 'primary'},
            ]
            cols = ['Rank', 'Trainer', 'Exp (Yrs)', 'Batches', 'Sessions', 'Students', 'Avg Exam %', 'Subcourses']
            if role == 'admin':
                cols.append('Status')
            elif role == 'branch_manager':
                cols.append('Free Time Slots')
            from branch.services import compute_trainer_free_slots
            t_rows = []
            for idx, m in enumerate(metrics, start=1):
                row = [
                    f"#{idx}",
                    m['trainer'].trainer_full_name,
                    f"{m['experience']} yr(s)",
                    f"{m['total_batches']} ({m['ongoing_batches']} live/on)",
                    str(m['total_sessions']),
                    str(m['students_trained']),
                    f"{m['avg_exam_score']}%",
                    ', '.join(m['subcourses']) or (', '.join(m['trainer'].trainer_skills or []) or '—'),
                ]
                if role == 'admin':
                    row.append(m['trainer'].get_trainer_status_display())
                elif role == 'branch_manager':
                    free_s = compute_trainer_free_slots(m['trainer'].trainer_id)['free_slots']
                    row.append(', '.join(free_s) if free_s else 'Fully Booked')
                t_rows.append(row)

            tables.append({
                'title': f"Trainer Performance Comparison{subject_label}",
                'columns': cols,
                'rows': t_rows,
            })
            answer = (
                f"Based on live database records ranked by {sort_note}{subject_label}, "
                f"{top_t['trainer'].trainer_full_name} leads with {top_t['total_sessions']} session(s) conducted, "
                f"{top_t['students_trained']} student(s) trained, {top_t['experience']} year(s) of experience, "
                f"and {top_t['avg_exam_score']}% average student examination score."
            )
            rag_sources = list(dict.fromkeys([f"Trainer Analytics ({len(metrics)} trainer(s))"] + rag_sources))
            followups = [
                'Which trainer has conducted the highest number of sessions?',
                'Which trainer has trained the highest number of students?',
                'Show top-performing students across all batches',
            ]

    elif intent in ('top_students', 'low_performers'):
        batches_qs = _get_scoped_batches(role, actor, admin_prof, student_enrolled_only=False)
        if ent['batch'] is not None:
            batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
        rankings = _compute_student_exam_rankings(
            batches_qs,
            subcourse=ent['subcourse'],
            topic=ent['topic'],
            course=ent['course'],
            since_dt=ent['since_dt'],
            until_dt=ent['until_dt'],
        )

        # Privacy check: Student role can view rankings (name, batch, marks, %), never private emails
        scope_parts = []
        if ent['course']:
            scope_parts.append(f"Course: {ent['course'].course_title}")
        if ent['batch']:
            scope_parts.append(f"Batch: {ent['batch'].batch_title}")
        if ent['subcourse']:
            scope_parts.append(f"Subcourse: {ent['subcourse'].name}")
        if ent['topic']:
            scope_parts.append(f"Topic: {ent['topic'].title}")
        if ent['date_label']:
            scope_parts.append(ent['date_label'])
        scope_desc = f" ({' • '.join(scope_parts)})" if scope_parts else ''

        if intent == 'low_performers':
            if role == 'student':
                # Students shouldn't shame-list other low-performing peers — redirect to their own weak topics!
                report = compute_student_exam_report(actor)
                weak = [r for r in report['completed_rows'] if r['percentage'] < (ent['threshold_val'] or 50.0)]
                answer = (
                    f"For student privacy, low-score peer lists are restricted to Trainers and Admins. "
                    f"In your own exams, you currently have {len(weak)} topic(s) below {int(ent['threshold_val'] or 50)}%."
                )
                if weak:
                    tables.append({
                        'title': 'Your Topics Needing Revision',
                        'columns': ['Subcourse', 'Topic', 'Marks', 'Percentage'],
                        'rows': [[r['subcourse'].name, r['topic'].title, f"{r['marks_obtained']}/{r['total_questions']}", f"{r['percentage']}%"] for r in weak],
                    })
            else:
                cutoff = ent['threshold_val'] if ent['threshold_val'] is not None else 50.0
                low_list = [
                    r for r in rankings
                    if (r['completed_exams'] > 0 and r['attempted_pct'] < cutoff)
                    or (r['allocated_exams'] > 0 and r['completed_exams'] == 0)
                ]
                low_list.sort(key=lambda r: (r['attempted_pct'], r['completed_exams']))
                if not low_list:
                    answer = f"Great news! No students are currently scoring below {cutoff:.0f}%{scope_desc} (or no exams have been activated yet)."
                else:
                    kpis = [
                        {'label': f'Below {cutoff:.0f}% / Unattempted', 'value': str(len(low_list)), 'tone': 'danger'},
                        {'label': 'Total Students Evaluated', 'value': str(len(rankings)), 'tone': 'info'},
                    ]
                    tables.append({
                        'title': f"Students Needing Attention (< {cutoff:.0f}%){scope_desc}",
                        'columns': ['Student', 'Batch', 'Completed / Allocated', 'Marks', 'Score %', 'Status'],
                        'rows': [
                            [
                                r['student'].student_fullname,
                                r['batch_names'],
                                f"{r['completed_exams']}/{r['allocated_exams']}",
                                f"{r['marks_obtained']}/{r['attempted_possible']}" if r['completed_exams'] > 0 else '0',
                                f"{r['attempted_pct']}%" if r['completed_exams'] > 0 else '0%',
                                'Pending Exams' if r['completed_exams'] == 0 else 'Needs Coaching',
                            ]
                            for r in low_list[:20]
                        ],
                    })
                    recommendations.append("Schedule a doubt-clearing revision session for these students on their lowest-scoring topics.")
                    answer = f"Found {len(low_list)} student(s) scoring below {cutoff:.0f}% or with unattempted exams{scope_desc}."
        else:
            # Top students / above threshold
            attempted_rankings = [r for r in rankings if r['completed_exams'] > 0]
            if ent['threshold_op'] == 'above' and ent['threshold_val'] is not None:
                attempted_rankings = [r for r in attempted_rankings if r['attempted_pct'] >= ent['threshold_val']]
            shown = attempted_rankings[:ent['top_n']]

            if not shown:
                answer = f"No submitted examination results were found yet{scope_desc}. Once students submit their 15-MCQ topic exams, rankings will appear here automatically."
            else:
                leader = shown[0]
                kpis = [
                    {'label': '#1 Top Performer', 'value': leader['student'].student_fullname, 'tone': 'warning'},
                    {'label': 'Top Score', 'value': f"{leader['attempted_pct']}%", 'tone': 'success'},
                    {'label': 'Marks Earned', 'value': f"{leader['marks_obtained']}/{leader['attempted_possible']}", 'tone': 'info'},
                    {'label': 'Ranked Students', 'value': str(len(attempted_rankings)), 'tone': 'primary'},
                ]
                tables.append({
                    'title': f"Top {len(shown)} Student Leaderboard{scope_desc}",
                    'columns': ['Rank', 'Student', 'Course / Batch', 'Exams Done', 'Marks', 'Percentage'],
                    'rows': [
                        [
                            f"#{idx}",
                            r['student'].student_fullname,
                            f"{r['course_names']} • {r['batch_names']}",
                            f"{r['completed_exams']}/{r['allocated_exams']}",
                            f"{r['marks_obtained']}/{r['attempted_possible']}",
                            f"{r['attempted_pct']}%",
                        ]
                        for idx, r in enumerate(shown, start=1)
                    ],
                })
                answer = (
                    f"Top performer{scope_desc} is {leader['student'].student_fullname} with {leader['attempted_pct']}% "
                    f"({leader['marks_obtained']}/{leader['attempted_possible']} marks across {leader['completed_exams']} completed exam(s))."
                )
        rag_sources = list(dict.fromkeys(["Examination Results & Student Rankings"] + rag_sources))
        followups = [
            'Show students scoring below 50%',
            'Which students have pending examinations?',
            'Compare subcourse-wise exam performance',
        ] if role != 'student' else [
            'Give me personalized learning guidance',
            'Show top trainers in the institute',
            'Show my batch progress',
        ]

    elif intent == 'pending_or_completed_exams':
        if role == 'student':
            report = compute_student_exam_report(actor)
            s = report['summary']
            kpis = [
                {'label': 'Pending Exams', 'value': str(s['pending_count']), 'tone': 'warning'},
                {'label': 'Completed Exams', 'value': str(s['completed_count']), 'tone': 'success'},
            ]
            rows = report['pending_rows'] if 'pending' in ent['q_low'] else report['topic_rows']
            if rows:
                tables.append({
                    'title': 'Your Pending / Allocated Examinations',
                    'columns': ['Subcourse', 'Topic', 'Batch', 'Status', 'Score'],
                    'rows': [
                        [r['subcourse'].name, r['topic'].title, r['batch'].batch_title, 'Completed' if r['is_completed'] else 'Pending', f"{r['marks_obtained']}/{r['total_questions']} ({r['percentage']}%)" if r['is_completed'] else 'Not Attempted']
                        for r in rows
                    ],
                })
            answer = f"You currently have {s['pending_count']} pending examination(s) and {s['completed_count']} completed examination(s)."
        else:
            batches_qs = _get_scoped_batches(role, actor, admin_prof)
            if ent['batch'] is not None:
                batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
            rankings = _compute_student_exam_rankings(batches_qs, subcourse=ent['subcourse'], topic=ent['topic'], course=ent['course'])
            want_completed_all = 'completed all' in ent['q_low'] or 'finished all' in ent['q_low']
            if want_completed_all:
                matched = [r for r in rankings if r['allocated_exams'] > 0 and r['pending_exams'] == 0]
                title = 'Students Who Completed All Allocated Examinations'
            else:
                matched = [r for r in rankings if r['pending_exams'] > 0]
                matched.sort(key=lambda r: (-r['pending_exams'], r['student'].student_fullname.lower()))
                title = 'Students With Pending Examinations'

            kpis = [
                {'label': 'Matched Students', 'value': str(len(matched)), 'tone': 'warning' if not want_completed_all else 'success'},
                {'label': 'Total Tracked Students', 'value': str(len(rankings)), 'tone': 'info'},
            ]
            if matched:
                tables.append({
                    'title': title,
                    'columns': ['Student', 'Batch', 'Completed', 'Pending', 'Current Score %'],
                    'rows': [
                        [r['student'].student_fullname, r['batch_names'], str(r['completed_exams']), str(r['pending_exams']), f"{r['attempted_pct']}%" if r['completed_exams'] > 0 else '—']
                        for r in matched[:25]
                    ],
                })
                answer = f"Found {len(matched)} student(s) matching '{title.lower()}'."
            else:
                answer = f"No students currently match '{title.lower()}'."

    elif intent == 'specific_student_lookup':
        target_st = ent['student']
        if role == 'student' and target_st.student_id != actor.student_id:
            # Strict RBAC privacy protection!
            answer = (
                "For student data privacy and security, you can only view your own personal profile and detailed exam report. "
                "You can still ask for institute-wide or batch-wise Top Student Rankings!"
            )
            followups = ['Give me personalized learning guidance', 'Show top-performing students across the institute']
        else:
            report = compute_student_exam_report(target_st)
            s = report['summary']
            enrs = BatchEnrollment.objects.filter(student=target_st, status__in=['active', 'completed']).select_related('batch', 'batch__course', 'batch__trainer')
            if role == 'trainer':
                enrs = enrs.filter(batch__trainer=actor)
            elif role == 'branch_manager':
                enrs = enrs.filter(batch__branch_id=getattr(actor, 'branch_id', None))
            enrs_list = list(enrs)
            batch_ids = [e.batch_id for e in enrs_list]
            att_avg = Attendance.objects.filter(student=target_st, live_class__batch_id__in=batch_ids).aggregate(p=Avg('attendance_percentage'))['p']
            att_pct = round(float(att_avg), 1) if att_avg is not None else 0.0
            from branch.services import compute_student_subcourse_tracking
            sc_tr = compute_student_subcourse_tracking(
                [target_st.student_id],
                branch_id=getattr(actor, 'branch_id', None) if role == 'branch_manager' else None,
            ).get(target_st.student_id, {})

            kpis = [
                {'label': 'Overall Exam %', 'value': f"{s['overall_percentage']}%", 'tone': 'info'},
                {'label': 'Exams Completed', 'value': f"{s['completed_count']}/{s['total_allocated']}", 'tone': 'success'},
                {'label': 'Avg Attendance', 'value': f"{att_pct}%", 'tone': 'primary'},
                {'label': 'Account Status', 'value': 'Active' if target_st.is_active else 'Deactivated', 'tone': 'success' if target_st.is_active else 'danger'},
            ]
            tables.append({
                'title': f"Student Profile — {target_st.student_fullname}",
                'columns': ['Field', 'Details'],
                'rows': [
                    ['Username / Email', f"@{target_st.student_username} • {target_st.student_email}"],
                    ['Enrolled Batches', ', '.join(f"{e.batch.batch_title} ({e.batch.course.course_title})" for e in enrs_list) or 'None'],
                    ['Ongoing Subcourses', ', '.join(x['name'] for x in sc_tr.get('ongoing', [])) or 'None'],
                    ['Completed Subcourses', ', '.join(x['name'] for x in sc_tr.get('completed', [])) or 'None'],
                    ['Unallocated (Waiting)', ', '.join(x['name'] for x in sc_tr.get('unallocated', [])) or 'None'],
                    ['Total Marks Obtained', f"{s['total_marks_obtained']} / {s['total_possible_marks']} ({s['overall_percentage']}%)"],
                    ['Correct / Incorrect', f"{s['total_correct_answers']} correct • {s['total_incorrect_answers']} incorrect"],
                    ['Pending Examinations', str(s['pending_count'])],
                ],
            })
            if report['subcourse_reports']:
                tables.append({
                    'title': f"Subcourse-Wise Performance — {target_st.student_fullname}",
                    'columns': ['Subcourse', 'Batch', 'Done / Pending', 'Marks', 'Percentage'],
                    'rows': [
                        [sc['subcourse'].name, sc['batch'].batch_title, f"{sc['completed_count']}/{sc['pending_count']}", f"{sc['marks_obtained']}/{sc['total_possible']}", f"{sc['percentage']}%"]
                        for sc in report['subcourse_reports']
                    ],
                })
            answer = (
                f"{target_st.student_fullname} (@{target_st.student_username}) is enrolled in {len(enrs_list)} batch(es) "
                f"with {att_pct}% average attendance and {s['overall_percentage']}% overall examination score "
                f"({s['completed_count']} completed, {s['pending_count']} pending)."
            )

    elif intent == 'batches_info':
        student_only = role == 'student' and any(k in ent['q_low'] for k in ('my batch', 'my progress', 'my topic', 'remaining topic', 'pending topic'))
        batches_qs = _get_scoped_batches(role, actor, admin_prof, student_enrolled_only=student_only)
        if ent['batch'] is not None:
            batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
        if ent['course'] is not None:
            batches_qs = batches_qs.filter(course=ent['course'])
        if ent['subcourse'] is not None:
            batches_qs = batches_qs.filter(batch_subcourses__subcourse=ent['subcourse']).distinct()

        q_low = ent['q_low']
        if 'completed batch' in q_low and 'ongoing' not in q_low:
            batches_qs = batches_qs.filter(batch_status='completed')
        elif ('ongoing' in q_low or 'on-going' in q_low) and 'completed' not in q_low:
            batches_qs = batches_qs.filter(batch_status='on_going')
        elif 'upcoming' in q_low or 'started soon' in q_low:
            batches_qs = batches_qs.filter(batch_status='started_soon')

        batch_list = list(batches_qs)
        if not batch_list:
            answer = "I could not find any batches matching your filter criteria in the database."
        else:
            comps = [_compute_batch_completion(b) for b in batch_list]
            ongoing_c = sum(1 for c in comps if c['batch'].batch_status == 'on_going')
            completed_c = sum(1 for c in comps if c['batch'].batch_status == 'completed')
            upcoming_c = sum(1 for c in comps if c['batch'].batch_status == 'started_soon')
            avg_comp = round(sum(c['completion_pct'] for c in comps) / len(comps), 1)

            kpis = [
                {'label': 'Matching Batches', 'value': str(len(comps)), 'tone': 'primary'},
                {'label': 'On-Going / Upcoming', 'value': f"{ongoing_c} / {upcoming_c}", 'tone': 'success'},
                {'label': 'Completed Batches', 'value': str(completed_c), 'tone': 'info'},
                {'label': 'Avg Completion', 'value': f"{avg_comp}%", 'tone': 'warning'},
            ]
            tables.append({
                'title': 'Batch Progress & Curriculum Breakdown',
                'columns': ['Batch', 'Status', 'Trainer', 'Students', 'Subcourses (Done/Total)', 'Topics Done', 'Completion %'],
                'rows': [
                    [
                        f"{c['batch'].batch_title} ({c['batch'].course.course_title})",
                        c['batch'].get_batch_status_display(),
                        c['batch'].trainer.trainer_full_name,
                        str(c['enrolled_count']),
                        f"{c['progress']['completed_subcourses_count']}/{c['progress']['total_subcourses']}",
                        f"{c['completed_topics_count']}/{c['total_topics']}",
                        f"{c['completion_pct']}%",
                    ]
                    for c in comps
                ],
            })
            if len(comps) == 1 and comps[0]['remaining_topic_titles']:
                recommendations.append(f"Upcoming remaining topics in {comps[0]['batch'].batch_title}: {', '.join(comps[0]['remaining_topic_titles'][:5])}.")
            answer = (
                f"Found {len(comps)} batch(es) ({ongoing_c} ongoing, {completed_c} completed, {upcoming_c} upcoming) "
                f"with an average curriculum completion of {avg_comp}%."
            )

    elif intent == 'courses_subcourses_topics':
        courses = list(CourseCurriculum.objects.filter(created_by_admin=admin_prof).annotate(b_cnt=Count('batches', distinct=True))) if admin_prof else []
        subcourses = list(get_available_subcourses_for_admin(admin_prof).prefetch_related('topics'))
        if ent['subcourse'] is not None:
            subcourses = [sc for sc in subcourses if sc.subcourse_id == ent['subcourse'].subcourse_id]

        total_topics = sum(sc.topics.count() for sc in subcourses)
        kpis = [
            {'label': 'Courses', 'value': str(len(courses)), 'tone': 'primary'},
            {'label': 'Subcourses', 'value': str(len(subcourses)), 'tone': 'info'},
            {'label': 'Total Topics', 'value': str(total_topics), 'tone': 'success'},
            {'label': 'MCQs / Topic', 'value': '15 MCQs', 'tone': 'warning'},
        ]
        if courses and ent['subcourse'] is None:
            tables.append({
                'title': 'Configured Courses',
                'columns': ['Course', 'Duration', 'Status', 'Batches'],
                'rows': [[c.course_title, c.course_duration or 'Flexible', c.get_course_status_display(), str(c.b_cnt)] for c in courses],
            })
        if subcourses:
            tables.append({
                'title': 'Subcourses & Topics Catalog',
                'columns': ['Subcourse', 'Topics Count', 'Topics Covered'],
                'rows': [
                    [sc.name, str(sc.topics.count()), ', '.join(t.title for t in sc.topics.all())]
                    for sc in subcourses
                ],
            })
        answer = (
            f"The institute currently offers {len(courses)} course(s) and {len(subcourses)} subcourse(s) "
            f"covering {total_topics} structured examination topic(s) (15 MCQs per topic)."
        )

    elif intent == 'performance_analytics':
        batches_qs = _get_scoped_batches(role, actor, admin_prof)
        if ent['batch'] is not None:
            batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
        batch_list = list(batches_qs)
        batch_ids = [b.batch_id for b in batch_list]

        att_qs = StudentTopicAttempt.objects.filter(activated_topic__batch_id__in=batch_ids).select_related(
            'activated_topic__batch', 'activated_topic__batch__course',
            'activated_topic__batch_subcourse__subcourse', 'activated_topic__topic',
        )
        if ent['since_dt'] is not None:
            att_qs = att_qs.filter(submitted_at__gte=ent['since_dt'])
        attempts = list(att_qs)

        # Subcourse-wise average scores
        sc_agg: dict[str, list[float]] = {}
        batch_agg: dict[str, list[float]] = {}
        for a in attempts:
            sc_agg.setdefault(a.activated_topic.batch_subcourse.subcourse.name, []).append(float(a.percentage))
            batch_agg.setdefault(a.activated_topic.batch.batch_title, []).append(float(a.percentage))

        sc_rows = sorted(
            [[name, str(len(vals)), f"{round(sum(vals)/len(vals), 1)}%"] for name, vals in sc_agg.items()],
            key=lambda r: -float(r[2].rstrip('%')),
        )
        b_rows = sorted(
            [[name, str(len(vals)), f"{round(sum(vals)/len(vals), 1)}%"] for name, vals in batch_agg.items()],
            key=lambda r: -float(r[2].rstrip('%')),
        )

        overall_avg = round(sum(float(a.percentage) for a in attempts) / len(attempts), 1) if attempts else 0.0
        kpis = [
            {'label': 'Total Exam Submissions', 'value': str(len(attempts)), 'tone': 'primary'},
            {'label': 'Overall Avg Score', 'value': f"{overall_avg}%", 'tone': 'info'},
            {'label': 'Top Subcourse', 'value': sc_rows[0][0] if sc_rows else 'N/A', 'tone': 'success'},
            {'label': 'Top Batch', 'value': b_rows[0][0] if b_rows else 'N/A', 'tone': 'warning'},
        ]
        if sc_rows:
            tables.append({'title': 'Subcourse-Wise Examination Performance', 'columns': ['Subcourse', 'Submissions', 'Avg Score %'], 'rows': sc_rows})
        if b_rows:
            tables.append({'title': 'Batch-Wise Examination Comparison', 'columns': ['Batch', 'Submissions', 'Avg Score %'], 'rows': b_rows})

        if not attempts:
            answer = "No examination submissions have been recorded yet for the selected scope. Once students complete activated topic exams, full subcourse and batch comparisons will appear here."
        else:
            answer = (
                f"Across {len(attempts)} examination submission(s), the overall average score is {overall_avg}%. "
                f"Best-performing subcourse: {sc_rows[0][0]} ({sc_rows[0][2]}). "
                f"Top-scoring batch: {b_rows[0][0]} ({b_rows[0][2]})."
            )

    elif intent == 'students_list' and role in ('admin', 'trainer', 'branch_manager'):
        if role == 'branch_manager' and getattr(actor, 'branch', None) is not None:
            from branch.services import compute_student_subcourse_tracking
            br = actor.branch
            all_st = list(_get_scoped_students(role, actor, admin_prof))
            want_deact = 'deactivated' in ent['q_low'] and 'active' not in ent['q_low'].replace('deactivated', '')
            filtered_st = [s for s in all_st if not s.is_active] if want_deact else all_st
            sc_tr = compute_student_subcourse_tracking([s.student_id for s in filtered_st], branch_id=br.branch_id)
            enr_map: dict = {}
            for e in BatchEnrollment.objects.filter(student__in=filtered_st, batch__branch=br, status='active').values('student_id', 'batch__batch_title'):
                enr_map.setdefault(e['student_id'], []).append(e['batch__batch_title'])

            active_cnt = sum(1 for s in all_st if s.is_active)
            deact_cnt = len(all_st) - active_cnt
            unalloc_cnt = sum(1 for s in all_st if s.is_active and not enr_map.get(s.student_id))
            kpis = [
                {'label': 'Total Branch Students', 'value': str(len(all_st)), 'tone': 'primary'},
                {'label': 'Active', 'value': str(active_cnt), 'tone': 'success'},
                {'label': 'Deactivated', 'value': str(deact_cnt), 'tone': 'danger'},
                {'label': 'Unallocated (No Batch)', 'value': str(unalloc_cnt), 'tone': 'warning'},
            ]
            if filtered_st:
                tables.append({
                    'title': f"{br.branch_name} Students & Subcourse Tracking ({len(filtered_st)})",
                    'columns': ['Student', 'Status', 'Batches', 'Ongoing Subcourses', 'Completed', 'Unallocated'],
                    'rows': [
                        [
                            f"{st.student_fullname} (@{st.student_username})",
                            'Active' if st.is_active else 'Deactivated',
                            ', '.join(enr_map.get(st.student_id, [])) or 'Unallocated',
                            ', '.join(x['name'] for x in sc_tr.get(st.student_id, {}).get('ongoing', [])) or '—',
                            ', '.join(x['name'] for x in sc_tr.get(st.student_id, {}).get('completed', [])) or '—',
                            ', '.join(x['name'] for x in sc_tr.get(st.student_id, {}).get('unallocated', [])) or '—',
                        ]
                        for st in filtered_st[:30]
                    ],
                })
                answer = (
                    f"{br.branch_name} has {len(all_st)} student(s): {active_cnt} active ({unalloc_cnt} unallocated to any batch) "
                    f"and {deact_cnt} deactivated."
                )
            else:
                answer = f"No matching students found in {br.branch_name}."
        else:
            batches_qs = _get_scoped_batches(role, actor, admin_prof)
            if ent['batch'] is not None:
                batches_qs = batches_qs.filter(batch_id=ent['batch'].batch_id)
            if ent['course'] is not None:
                batches_qs = batches_qs.filter(course=ent['course'])
            rankings = _compute_student_exam_rankings(batches_qs, subcourse=ent['subcourse'], topic=ent['topic'])
            kpis = [
                {'label': 'Total Students', 'value': str(len(rankings)), 'tone': 'primary'},
                {'label': 'Active Exam Takers', 'value': str(sum(1 for r in rankings if r['completed_exams'] > 0)), 'tone': 'success'},
            ]
            if rankings:
                tables.append({
                    'title': 'Authorized Students Directory & Exam Overview',
                    'columns': ['Student', 'Email', 'Batches', 'Exams Done / Pending', 'Avg Exam %'],
                    'rows': [
                        [r['student'].student_fullname, r['student'].student_email, r['batch_names'], f"{r['completed_exams']} / {r['pending_exams']}", f"{r['attempted_pct']}%" if r['completed_exams'] > 0 else '—']
                        for r in rankings[:25]
                    ],
                })
                answer = f"Retrieved {len(rankings)} student record(s) from your authorized scope."
            else:
                answer = "No enrolled students were found for the requested filter."

    elif intent == 'platform_about':
        inst_name = admin_prof.display_institute_name if admin_prof else 'Ti-fact Meet'
        kpis = [
            {'label': 'Live Classrooms', 'value': 'HD WebRTC + Screen Share', 'tone': 'primary'},
            {'label': 'Examinations', 'value': '15-MCQ Auto-Graded', 'tone': 'success'},
            {'label': 'Attendance', 'value': 'Automated Tracking', 'tone': 'info'},
            {'label': 'AI Assistance', 'value': 'Live RAG Insights', 'tone': 'warning'},
        ]

        if role == 'admin':
            role_summary = (
                f"As an Institute Admin for {inst_name}, you use this application to centrally manage courses, "
                f"subcourses, batches, trainers, and students, monitor live classes and automated attendance, "
                f"configure institute branding & subscription plans, publish announcements, and query real-time "
                f"institute-wide analytics via AI Assistance."
            )
            module_rows = [
                ['Courses & Subcourses', 'Create courses and configure subcourses/topics (HTML, CSS, JavaScript, React.js, Python, Django, MySQL, etc.) mapped to batches.'],
                ['Batches & Allocations', 'Schedule batch timings, assign trainers, allocate students, and track completion & projected end dates.'],
                ['Live Classes & Attendance', 'Monitor active WebRTC classrooms and review automated session-by-session student attendance percentages.'],
                ['Examinations & Analytics', 'Track completed subcourses/topics and institute-wide student & trainer performance rankings.'],
                ['Branding & Subscription', 'Customize your institute name & logo across all panels and track subscription status & renewals.'],
                ['AI Assistance (RAG)', 'Ask natural-language questions about institute metrics, top/low performers, trainers, batches, and announcements.'],
            ]
        elif role == 'branch_manager':
            br_name = actor.branch.branch_name if getattr(actor, 'branch', None) else 'your branch'
            role_summary = (
                f"As the Branch Manager for {br_name} ({inst_name}), you use this panel to manage {br_name}'s students, "
                f"trainers, batch schedules, subcourse demand & waiting student groups, session attendance, training records, "
                f"and query live branch-only analytics via AI Assistance."
            )
            module_rows = [
                ['Branch Dashboard & Batch Planning', f'Monitor {br_name} KPIs, subcourse-wise waiting students, and common students waiting for multiple subcourses.'],
                ['Branch Students', 'Register, edit, deactivate/reactivate students and track their Ongoing, Completed, and Unallocated subcourses.'],
                ['Branch Trainers & Free Slots', 'Inspect assigned branch trainers, active/completed batches, workload, and available free time slots.'],
                ['Branch Batches & Allocation', 'Create conflict-checked batches locked to your branch, map subcourses, and allocate branch students.'],
                ['Branch Attendance & Records', 'Filter attendance by batch and session, inspect highest/lowest attended students, and review training records.'],
                ['Branch AI Assistance (RAG)', f'Ask live natural-language questions across all aspects of {br_name} with strict branch-level privacy.'],
            ]
        elif role == 'trainer':
            role_summary = (
                f"As a Trainer at {inst_name}, you use this application to conduct live WebRTC classes for your "
                f"assigned batches with waiting-room approval and screen sharing, post and grade assignments, "
                f"activate topic-wise 15-MCQ examinations, and track student performance dashboards."
            )
            module_rows = [
                ['Live Virtual Classroom', 'Launch scheduled classes, admit students one-by-one from the waiting room, share screen, and chat live.'],
                ['Students & Leaderboards', 'Filter ongoing/completed batch students and view batch-wise top performers by attendance and scores.'],
                ['Examination Activation', 'Activate single or multiple topics for your allocated subcourses; subcourses auto-complete when all topics finish.'],
                ['Performance Dashboards', 'Inspect Topic-Wise, Subcourse-Wise, and Batch-Wise exam marks, percentages, and students needing attention.'],
                ['Assignments & Reports', 'Create batch assignments, grade student submissions, and review attendance & session reports.'],
                ['AI Assistance (RAG)', 'Query your assigned batches, pending exams, low-scoring students, and your own session metrics instantly.'],
            ]
        else:
            role_summary = (
                f"As a Student at {inst_name}, you use this application to attend live interactive online classes, "
                f"submit assignments, take topic-wise 15-MCQ examinations, track your subcourse and batch progress, "
                f"and get personalized AI study guidance based on your real exam scores."
            )
            module_rows = [
                ['Live Online Classes', 'Join scheduled WebRTC classes via the waiting room, view trainer screen shares, unmute, and chat in real time.'],
                ['Batch Progress & Assignments', 'Track your enrolled batches, completed vs. pending topics/subcourses, and submit graded assignments.'],
                ['15-MCQ Examinations', 'Attempt trainer-activated topic exams (15 marks each) with instant auto-scoring and Pending/Completed filters.'],
                ['Performance Reports', 'View your topic-wise marks, percentages, correct/incorrect counts, and subcourse-wise overall performance.'],
                ['AI Assistance (RAG Mentor)', 'Ask about institute courses, trainers, top rankings, weak topics to revise, and what to learn next.'],
            ]

        tables.append({
            'title': f'{inst_name} (Ti-fact Meet) — Key Capabilities for Your Panel',
            'columns': ['Module', 'What You Can Do'],
            'rows': module_rows,
        })

        answer = (
            f"Ti-fact Meet ({inst_name}) is an all-in-one Academy LMS and Live Virtual Classroom platform designed "
            f"for training institutes to run online classes, automated attendance, assignments, topic-wise 15-MCQ "
            f"examinations, and live AI-powered academic analytics in one unified portal.\n\n{role_summary}"
        )
        followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    elif intent == 'institute_overview':
        inst_name = admin_prof.display_institute_name if admin_prof else 'Ti-fact Meet Academy'
        if role == 'branch_manager' and getattr(actor, 'branch', None) is not None and admin_prof is not None:
            from branch.services import build_dashboard_analytics, compute_branch_subcourse_demand
            br = actor.branch
            bm_data = build_dashboard_analytics(admin_prof, branch_id=br.branch_id)
            bk = bm_data['kpis']
            demand = compute_branch_subcourse_demand(admin_prof, br)
            deact_cnt = StudentProfile.objects.filter(created_by_admin=admin_prof, branch=br, is_active=False).count()

            kpis = [
                {'label': 'Branch Students', 'value': f"{bk['total_students']} ({bk['active_students']} act)", 'tone': 'success'},
                {'label': 'Branch Trainers', 'value': str(bk['total_trainers']), 'tone': 'primary'},
                {'label': 'Branch Batches', 'value': f"{bk['total_batches']} ({bk['ongoing_batches']} live)", 'tone': 'info'},
                {'label': 'Avg Attendance', 'value': f"{bk['avg_attendance']}%", 'tone': 'warning'},
            ]
            tables.append({
                'title': f"{br.branch_name} ({br.branch_code}) — Complete Branch Snapshot",
                'columns': ['Metric', 'Current Value'],
                'rows': [
                    ['Branch & Location', f"{br.branch_name} ({br.branch_code}) • {br.city or 'Campus'} • Manager: {actor.full_name}"],
                    ['Students Breakdown', f"{bk['total_students']} Total • {bk['active_students']} Active • {deact_cnt} Deactivated • {bk['completed_students']} Completed"],
                    ['Trainers & Batches', f"{bk['total_trainers']} Trainer(s) • {bk['total_batches']} Batch(es) ({bk['ongoing_batches']} On-Going, {bk['completed_batches']} Completed)"],
                    ['Sessions Conducted', f"{bk['sessions_conducted']} conducted ({bk['total_sessions_all']} scheduled total)"],
                    ['Attendance Summary', f"Avg {bk['avg_attendance']}% • Highest: {bk['highest_attendance']}% ({bk['highest_attendance_student'] or 'N/A'}) • Lowest: {bk['lowest_attendance']}% ({bk['lowest_attendance_student'] or 'N/A'})"],
                    ['Batch Planning Demand', f"{demand['total_waiting_students']} student(s) waiting across {len(demand['subcourse_rows'])} pending subcourse(s) • {len(demand['common_waiting_groups'])} common multi-subcourse group(s)"],
                ],
            })
            if demand['subcourse_rows']:
                tables.append({
                    'title': f'Top Waiting Subcourses in {br.branch_name}',
                    'columns': ['Subcourse', 'Waiting', 'Ongoing', 'Not Completed'],
                    'rows': [[r['name'], str(r['waiting_count']), str(r['ongoing_count']), str(r['not_completed_count'])] for r in demand['subcourse_rows'][:8]],
                })
            answer = (
                f"{br.branch_name} ({br.branch_code}) currently has {bk['total_students']} student(s) "
                f"({bk['active_students']} active, {deact_cnt} deactivated), {bk['total_trainers']} trainer(s), "
                f"and {bk['total_batches']} batch(es) ({bk['ongoing_batches']} ongoing, {bk['completed_batches']} completed) "
                f"with {bk['sessions_conducted']} session(s) conducted and {bk['avg_attendance']}% average attendance. "
                f"{demand['total_waiting_students']} student(s) are currently waiting for unallocated subcourses."
            )
            rag_sources = list(dict.fromkeys([f"Branch Profile: {br.branch_name}"] + rag_sources))
            followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]
        else:
            batches_qs = _get_scoped_batches(role, actor, admin_prof, student_enrolled_only=False)
            batch_list = list(batches_qs)
            ongoing_c = sum(1 for b in batch_list if b.batch_status == 'on_going')
            completed_c = sum(1 for b in batch_list if b.batch_status == 'completed')
            upcoming_c = sum(1 for b in batch_list if b.batch_status == 'started_soon')
            courses_cnt = CourseCurriculum.objects.filter(created_by_admin=admin_prof).count() if admin_prof else 0
            subcourses = list(get_available_subcourses_for_admin(admin_prof))
            topics_cnt = Topic.objects.filter(subcourse__in=subcourses).count()
            trainers_cnt = _get_scoped_trainers(role, actor, admin_prof).count()
            students_cnt = _get_scoped_students(role, actor, admin_prof).count()
            comps = [_compute_batch_completion(b)['completion_pct'] for b in batch_list]
            overall_progress = round(sum(comps) / len(comps), 1) if comps else 0.0

            kpis = [
                {'label': 'Students', 'value': str(students_cnt), 'tone': 'success'},
                {'label': 'Trainers', 'value': str(trainers_cnt), 'tone': 'primary'},
                {'label': 'Courses / Subcourses', 'value': f"{courses_cnt} / {len(subcourses)}", 'tone': 'info'},
                {'label': 'Batches (Training %)', 'value': f"{len(batch_list)} ({overall_progress}%)", 'tone': 'warning'},
            ]

            tables.append({
                'title': f"{inst_name} — Live Institute Snapshot",
                'columns': ['Metric', 'Current Value'],
                'rows': [
                    ['Institute Name', inst_name],
                    ['Location & Contact', f"{(admin_prof.location or 'Main Campus') if admin_prof else 'Campus'} • {admin_prof.admin_email if admin_prof else ''}"],
                    ['Total Students / Trainers', f"{students_cnt} Student(s) • {trainers_cnt} Trainer(s)"],
                    ['Curriculum Catalog', f"{courses_cnt} Course(s) • {len(subcourses)} Subcourse(s) • {topics_cnt} Exam Topic(s)"],
                    ['Batches Breakdown', f"{ongoing_c} On-Going • {completed_c} Completed • {upcoming_c} Upcoming"],
                    ['Overall Training Progress', f"{overall_progress}%"],
                    ['Key Facilities & Services', 'HD WebRTC Live Classrooms, Waiting Room, Screen Share, Attendance Automation, 15-MCQ Exam Portal, Performance Analytics & AI Assistance'],
                ],
            })

            announcements = list(InstituteAnnouncement.objects.filter(admin_profile=admin_prof, is_active=True)[:5]) if admin_prof else []
            if announcements:
                tables.append({
                    'title': 'Latest Institute Announcements & Facilities',
                    'columns': ['Category', 'Title', 'Details'],
                    'rows': [[a.get_category_display(), a.title, a.content[:140]] for a in announcements],
                })

            answer = (
                f"{inst_name} currently operates {len(batch_list)} batch(es) ({ongoing_c} ongoing, {completed_c} completed, {upcoming_c} upcoming) "
                f"with {students_cnt} student(s), {trainers_cnt} trainer(s), {courses_cnt} course(s), {len(subcourses)} subcourse(s), "
                f"and {topics_cnt} exam topic(s). Overall institute training progress stands at {overall_progress}%."
            )
            followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    else:
        # Pure RAG Semantic Retrieval fallback over live DB documents
        if retrieved_docs:
            tables.append({
                'title': 'Retrieved Live Institute Knowledge (RAG Matches)',
                'columns': ['Source', 'Relevance', 'Retrieved Information'],
                'rows': [
                    [d['source'], f"{int(round(d['score'] * 100))}%", d['text'][:180]]
                    for d in retrieved_docs
                ],
            })
            answer = (
                f"Here is the most relevant verified information retrieved from the live institute database for your query:\n"
                f"• {retrieved_docs[0]['source']}: {retrieved_docs[0]['text']}"
            )
        else:
            answer = (
                "I could not find matching records in the institute database for that query. "
                "Try asking about courses, subcourses (HTML, CSS, JavaScript, React.js, Python, Django, MySQL), "
                "batches, trainers, examination rankings, or your learning progress."
            )
            followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    if not followups:
        followups = ROLE_SUGGESTED_QUESTIONS.get(role, [])[:3]

    # Optional grounded LLM narrative polish (only if OPENAI_API_KEY is explicitly configured)
    final_answer = _maybe_polish_with_llm(query, role, answer, tables)

    return {
        'answer': final_answer,
        'kpis': kpis,
        'tables': tables,
        'recommendations': recommendations,
        'sources': rag_sources[:6],
        'followups': followups,
        'intent': intent,
        'updated_memory': new_memory,
    }
