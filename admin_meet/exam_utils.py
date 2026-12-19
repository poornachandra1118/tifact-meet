"""
Examination Engine Utilities:
- Auto-seed default Subcourses (HTML, CSS, JavaScript, React.js, Python, Django, MySQL),
  Topics, and 15 MCQs per topic
- Auto-ensure 15 MCQs for any custom Topic created by an Institute Admin
- Automatic Subcourse completion when all Topics under it are activated in a Batch
- Unified Batch Curriculum Progress across Admin, Trainer, and Student panels
- Individual Student Performance Report (Topic-wise, Subcourse-wise, Overall)
- Trainer Performance Dashboard Analytics (Topic-wise, Subcourse-wise, Batch-wise + Rankings)
"""

from decimal import Decimal
import random

from django.db.models import Count, Q
from django.utils import timezone

from admin_meet.exam_bank import SUBCOURSE_BANK
from admin_meet.question_bank_seed import EXTRA_QUESTIONS_BANK
from admin_meet.models import (
    ActivatedTopic,
    ActivatedTopicQuestion,
    Batch,
    BatchEnrollment,
    BatchSubCourse,
    MCQQuestion,
    StudentTopicAttempt,
    SubCourse,
    Topic,
)


def ensure_topic_has_15_questions(topic: Topic) -> list[MCQQuestion]:
    """Guarantee that a Topic has at least 15 active MCQ questions in the DB Question Bank."""
    existing = list(MCQQuestion.objects.filter(topic=topic, is_active=True).order_by('order', 'question_id'))
    if len(existing) >= 15:
        return existing

    sub_name = topic.subcourse.name
    topic_name = topic.title
    fallback_templates = [
        (f"Which concept is fundamental to mastering '{topic_name}' in {sub_name}?", f"Core principles & syntax of {topic_name}", "Unrelated hardware drivers", "Deprecated legacy hacks", "Ignoring documentation", "A"),
        (f"When working with '{topic_name}' in {sub_name}, what is a recommended best practice?", "Writing clean, structured, and maintainable implementations", "Duplicating logic everywhere", "Skipping error validation", "Hardcoding temporary values", "A"),
        (f"How should developers verify correctness when implementing '{topic_name}'?", "Ignore edge cases", "Test both normal and boundary cases systematically", "Skip testing completely", "Rely only on guesswork", "B"),
        (f"Which approach improves readability in '{topic_name}' ({sub_name})?", "Cryptic single-letter identifiers everywhere", "Clear naming and modular structure", "Nesting logic 10 levels deep", "Removing all formatting", "B"),
        (f"What is a common pitfall to avoid in '{topic_name}'?", "Following official specifications", "Using modular helpers", "Overlooking edge cases and invalid inputs", "Writing clear unit tests", "C"),
        (f"In {sub_name}, why is '{topic_name}' important in real-world applications?", "It slows down execution intentionally", "It increases code duplication", "It provides reliable, reusable building blocks for production systems", "It replaces all testing", "C"),
        (f"Which debugging technique is most effective for issues in '{topic_name}'?", "Randomly deleting lines", "Reproducing the issue with minimal inputs and inspecting state", "Ignoring error logs", "Restarting without reading errors", "B"),
        (f"What helps optimize performance in '{topic_name}' ({sub_name})?", "Measuring bottlenecks before optimizing", "Adding unnecessary nested loops", "Loading unused assets", "Ignoring memory usage", "A"),
        (f"How does '{topic_name}' support maintainability in team projects?", "By hiding intent", "By encouraging consistent conventions and clear separation of concerns", "By avoiding code reviews", "By mixing unrelated layers", "B"),
        (f"Which habit leads to fewer bugs when practicing '{topic_name}'?", "Skipping validation", "Breaking complex problems into small verifiable steps", "Copy-pasting without understanding", "Disabling warnings", "B"),
        (f"In {sub_name}, what should you check first when '{topic_name}' behaves unexpectedly?", "The exact error message, inputs, and assumptions", "Unrelated system fonts", "Monitor brightness", "Mouse sensitivity", "A"),
        (f"Which quality attribute is directly strengthened by clean '{topic_name}' design?", "Code fragility", "Reliability and scalability", "Unpredictable side effects", "Tight coupling", "B"),
        (f"When documenting code related to '{topic_name}', what adds the most value?", "Explaining why non-obvious decisions and constraints exist", "Repeating every single line word-for-word", "Leaving outdated notes", "Adding random symbols", "A"),
        (f"How should configuration or reusable logic in '{topic_name}' be organized?", "Scattered across duplicate files", "Centralized in clean, well-named components", "Commented out in production", "Mixed into raw output strings", "B"),
        (f"What demonstrates true proficiency in '{topic_name}' ({sub_name})?", "Memorizing without practicing", "Applying concepts accurately to solve practical scenarios cleanly", "Avoiding feedback", "Never refactoring", "B"),
    ]

    next_order = MCQQuestion.objects.filter(topic=topic).count() + 1
    existing_texts = {q.question_text.strip().lower() for q in existing}
    to_create = []
    idx = 0
    while len(existing) + len(to_create) < 15:
        q_text, oa, ob, oc, od, ans = fallback_templates[idx % len(fallback_templates)]
        if q_text.strip().lower() in existing_texts:
            q_text = f"{q_text} (Practice #{next_order})"
        existing_texts.add(q_text.strip().lower())
        to_create.append(
            MCQQuestion(
                subcourse=topic.subcourse,
                topic=topic,
                question_text=q_text,
                option_a=oa,
                option_b=ob,
                option_c=oc,
                option_d=od,
                correct_option=ans,
                order=next_order,
                is_active=True,
            )
        )
        next_order += 1
        idx += 1

    if to_create:
        MCQQuestion.objects.bulk_create(to_create)
    return list(MCQQuestion.objects.filter(topic=topic, is_active=True).order_by('order', 'question_id'))


def get_or_generate_batch_topic_questions(activation: ActivatedTopic, count: int = 15) -> list[MCQQuestion]:
    """
    Return the locked random 15-question set (in its randomized sequence) for a Batch's ActivatedTopic.
    - Generated ONCE from the dynamic database Question Bank (e.g., 50+ questions per topic) using random.sample().
    - Every student in the same batch receives the EXACT same 15 questions in the same sequence.
    - Different batches activating the same topic each get their own independent random draw & sequence.
    """
    locked = list(
        ActivatedTopicQuestion.objects.filter(activated_topic=activation)
        .select_related('question')
        .order_by('sequence_order')
    )
    if locked:
        return [item.question for item in locked]

    pool = ensure_topic_has_15_questions(activation.topic)
    sample_size = min(count, len(pool))
    chosen = random.sample(pool, sample_size)

    ActivatedTopicQuestion.objects.bulk_create(
        [
            ActivatedTopicQuestion(
                activated_topic=activation,
                question=q,
                sequence_order=seq,
            )
            for seq, q in enumerate(chosen, start=1)
        ],
        ignore_conflicts=True,
    )

    locked = list(
        ActivatedTopicQuestion.objects.filter(activated_topic=activation)
        .select_related('question')
        .order_by('sequence_order')
    )
    return [item.question for item in locked]


def ensure_default_exam_catalog(force: bool = False) -> dict:
    """
    Idempotently seed the built-in Subcourses (HTML, CSS, JavaScript, React.js,
    Python, Django, MySQL), their 21 Topics, and 50 dynamic Question Bank MCQs
    per Topic (1,050 genuine technical MCQs total) into the database.

    Once seeded (default subcourses already exist in DB), subsequent automatic
    calls are fast no-ops unless force=True so Admin deletions of built-in
    subcourses or topics are respected and never silently recreated.
    """
    if not force and SubCourse.objects.filter(created_by_admin__isnull=True).exists():
        # Backfill subcourse FK on any legacy rows if needed, without recreating deleted items
        missing_sc = list(MCQQuestion.objects.filter(subcourse__isnull=True).select_related('topic')[:500])
        if missing_sc:
            for q in missing_sc:
                q.subcourse_id = q.topic.subcourse_id
            MCQQuestion.objects.bulk_update(missing_sc, ['subcourse'])
        return {'created_subcourses': 0, 'created_topics': 0, 'created_questions': 0}

    existing_default_names = set(
        SubCourse.objects.filter(created_by_admin__isnull=True).values_list('name', flat=True)
    )
    all_bank_names = {entry[0] for entry in SUBCOURSE_BANK}

    # Fast check when force=True and all 7 default subcourses + 1,050 MCQs exist
    if all_bank_names.issubset(existing_default_names):
        q_count = MCQQuestion.objects.filter(topic__subcourse__created_by_admin__isnull=True).count()
        if q_count >= 1050:
            return {'created_subcourses': 0, 'created_topics': 0, 'created_questions': 0}

    created_subcourses = 0
    created_topics = 0
    all_bulk_questions = []

    for sub_name, sub_desc, topics_spec in SUBCOURSE_BANK:
        sub_obj, sc_created = SubCourse.objects.get_or_create(
            name=sub_name,
            created_by_admin=None,
            defaults={'description': sub_desc},
        )
        if sc_created:
            created_subcourses += 1

        for t_order, (topic_title, base_questions) in enumerate(topics_spec, start=1):
            topic_obj, t_created = Topic.objects.get_or_create(
                subcourse=sub_obj,
                title=topic_title,
                defaults={'order': t_order},
            )
            if t_created:
                created_topics += 1

            # Ensure existing questions for this topic have subcourse populated
            MCQQuestion.objects.filter(topic=topic_obj, subcourse__isnull=True).update(subcourse=sub_obj)

            existing_texts = set(
                t.strip().lower()
                for t in MCQQuestion.objects.filter(topic=topic_obj).values_list('question_text', flat=True)
            )
            full_questions = list(base_questions) + list(EXTRA_QUESTIONS_BANK.get(topic_title, []))
            next_order = len(existing_texts) + 1

            for q_txt, oa, ob, oc, od, corr in full_questions:
                if q_txt.strip().lower() in existing_texts:
                    continue
                existing_texts.add(q_txt.strip().lower())
                all_bulk_questions.append(
                    MCQQuestion(
                        subcourse=sub_obj,
                        topic=topic_obj,
                        question_text=q_txt,
                        option_a=oa,
                        option_b=ob,
                        option_c=oc,
                        option_d=od,
                        correct_option=corr,
                        order=next_order,
                        is_active=True,
                    )
                )
                next_order += 1

    if all_bulk_questions:
        MCQQuestion.objects.bulk_create(all_bulk_questions, batch_size=500)

    return {
        'created_subcourses': created_subcourses,
        'created_topics': created_topics,
        'created_questions': len(all_bulk_questions),
    }


def get_available_subcourses_for_admin(admin_prof):
    """Return built-in global subcourses + subcourses configured by this Admin."""
    ensure_default_exam_catalog()
    return (
        SubCourse.objects.filter(Q(created_by_admin__isnull=True) | Q(created_by_admin=admin_prof))
        .annotate(topic_count=Count('topics', distinct=True))
        .order_by('name')
    )


def sync_batch_subcourse_completion(batch_subcourse: BatchSubCourse) -> bool:
    """
    Automatically mark a BatchSubCourse as completed once ALL topics under its
    SubCourse have been activated for that batch.
    Returns True if the subcourse is now completed.
    """
    total_topics = Topic.objects.filter(subcourse=batch_subcourse.subcourse).count()
    activated_count = ActivatedTopic.objects.filter(
        batch=batch_subcourse.batch,
        batch_subcourse=batch_subcourse,
    ).count()

    should_be_completed = total_topics > 0 and activated_count >= total_topics
    if should_be_completed and not batch_subcourse.is_completed:
        batch_subcourse.is_completed = True
        batch_subcourse.completed_at = timezone.now()
        batch_subcourse.save(update_fields=['is_completed', 'completed_at'])
    elif not should_be_completed and batch_subcourse.is_completed:
        batch_subcourse.is_completed = False
        batch_subcourse.completed_at = None
        batch_subcourse.save(update_fields=['is_completed', 'completed_at'])
    return batch_subcourse.is_completed


def get_batch_curriculum_progress(batch: Batch) -> dict:
    """
    Compute complete Subcourse & Topic completion progress for a Batch.
    Shared consistently across Admin, Trainer, and Student panels.
    """
    mappings = list(
        BatchSubCourse.objects.filter(batch=batch)
        .select_related('subcourse')
        .order_by('subcourse__name')
    )

    all_activations = list(
        ActivatedTopic.objects.filter(batch=batch)
        .select_related('topic', 'topic__subcourse', 'batch_subcourse', 'activated_by')
        .order_by('-activated_at')
    )
    activations_by_bs = {}
    for act in all_activations:
        activations_by_bs.setdefault(act.batch_subcourse_id, []).append(act)

    subcourse_items = []
    completed_subcourses_list = []

    for bs in mappings:
        all_topics = list(Topic.objects.filter(subcourse=bs.subcourse).order_by('order', 'title'))
        total_topics = len(all_topics)
        activated_list = activations_by_bs.get(bs.batch_subcourse_id, [])
        activated_topic_ids = {a.topic_id for a in activated_list}
        activated_count = len(activated_topic_ids)

        # Ensure completion state stays synced automatically
        is_completed = sync_batch_subcourse_completion(bs)
        pct = round((activated_count / total_topics) * 100) if total_topics > 0 else 0

        remaining_topics = [t for t in all_topics if t.topic_id not in activated_topic_ids]

        item = {
            'batch_subcourse': bs,
            'subcourse': bs.subcourse,
            'total_topics': total_topics,
            'activated_count': activated_count,
            'remaining_count': len(remaining_topics),
            'progress_pct': pct,
            'is_completed': is_completed,
            'completed_at': bs.completed_at,
            'activated_topics': activated_list,
            'remaining_topics': remaining_topics,
        }
        subcourse_items.append(item)
        if is_completed:
            completed_subcourses_list.append(item)

    return {
        'subcourse_items': subcourse_items,
        'completed_subcourses': completed_subcourses_list,
        'completed_topics': all_activations,
        'total_subcourses': len(subcourse_items),
        'completed_subcourses_count': len(completed_subcourses_list),
        'total_activated_topics': len(all_activations),
    }


def _performance_tier(pct: float) -> tuple[str, str]:
    if pct >= 85:
        return 'Top Performer', 'bg-warning text-dark'
    if pct >= 70:
        return 'Excellent', 'bg-success'
    if pct >= 50:
        return 'Good', 'bg-primary'
    if pct > 0:
        return 'Needs Improvement', 'bg-danger'
    return 'Not Attempted', 'bg-secondary'


def compute_student_exam_report(student, batch_id=None) -> dict:
    """
    Generate a complete Individual Student Examination Report:
    - All activated topics across the student's enrolled batches (with Pending vs Completed status)
    - Topic-wise marks, percentage, attempted, correct, incorrect
    - Subcourse-wise overall performance
    - Overall examination performance summary
    """
    enrolled_batch_ids = list(
        BatchEnrollment.objects.filter(student=student, status__in=['active', 'completed'])
        .values_list('batch_id', flat=True)
    )
    if batch_id:
        enrolled_batch_ids = [bid for bid in enrolled_batch_ids if str(bid) == str(batch_id)]

    activations = list(
        ActivatedTopic.objects.filter(batch_id__in=enrolled_batch_ids)
        .select_related('batch', 'batch_subcourse', 'batch_subcourse__subcourse', 'topic', 'activated_by')
        .order_by('-activated_at')
    )
    act_ids = [a.activation_id for a in activations]

    attempts_map = {
        att.activated_topic_id: att
        for att in StudentTopicAttempt.objects.filter(
            student=student,
            activated_topic_id__in=act_ids,
        )
    }

    topic_rows = []
    pending_rows = []
    completed_rows = []
    subcourse_agg = {}

    total_marks_earned = 0
    total_possible_completed = 0
    total_attempted_q = 0
    total_correct_q = 0
    total_incorrect_q = 0

    for act in activations:
        attempt = attempts_map.get(act.activation_id)
        is_done = attempt is not None
        marks = attempt.marks_obtained if is_done else 0
        total_q = attempt.total_questions if is_done else 15
        pct = float(attempt.percentage) if is_done else 0.0
        attempted_q = attempt.attempted_questions if is_done else 0
        correct_q = attempt.correct_answers if is_done else 0
        incorrect_q = attempt.incorrect_answers if is_done else 0

        if is_done:
            total_marks_earned += marks
            total_possible_completed += total_q
            total_attempted_q += attempted_q
            total_correct_q += correct_q
            total_incorrect_q += incorrect_q

        tier_label, tier_badge = _performance_tier(pct) if is_done else ('Pending', 'bg-warning text-dark')

        row = {
            'activation': act,
            'topic': act.topic,
            'batch': act.batch,
            'batch_subcourse': act.batch_subcourse,
            'subcourse': act.batch_subcourse.subcourse,
            'attempt': attempt,
            'status': 'completed' if is_done else 'pending',
            'is_completed': is_done,
            'marks_obtained': marks,
            'total_questions': total_q,
            'attempted_questions': attempted_q,
            'correct_answers': correct_q,
            'incorrect_answers': incorrect_q,
            'percentage': round(pct, 1),
            'tier_label': tier_label,
            'tier_badge': tier_badge,
        }
        topic_rows.append(row)
        if is_done:
            completed_rows.append(row)
        else:
            pending_rows.append(row)

        # Aggregate per (batch, subcourse)
        sc_key = (act.batch_id, act.batch_subcourse.subcourse_id)
        bucket = subcourse_agg.setdefault(sc_key, {
            'batch': act.batch,
            'batch_subcourse': act.batch_subcourse,
            'subcourse': act.batch_subcourse.subcourse,
            'activated_count': 0,
            'completed_count': 0,
            'pending_count': 0,
            'marks_obtained': 0,
            'total_possible': 0,
            'correct_answers': 0,
            'incorrect_answers': 0,
        })
        bucket['activated_count'] += 1
        if is_done:
            bucket['completed_count'] += 1
            bucket['marks_obtained'] += marks
            bucket['total_possible'] += total_q
            bucket['correct_answers'] += correct_q
            bucket['incorrect_answers'] += incorrect_q
        else:
            bucket['pending_count'] += 1

    subcourse_reports = []
    for bucket in subcourse_agg.values():
        sc_pct = round((bucket['marks_obtained'] / bucket['total_possible']) * 100.0, 1) if bucket['total_possible'] > 0 else 0.0
        tier_label, tier_badge = _performance_tier(sc_pct) if bucket['completed_count'] > 0 else ('Pending', 'bg-secondary')
        bucket['percentage'] = sc_pct
        bucket['tier_label'] = tier_label
        bucket['tier_badge'] = tier_badge
        subcourse_reports.append(bucket)

    subcourse_reports.sort(key=lambda x: (-x['percentage'], x['subcourse'].name))

    overall_pct = round((total_marks_earned / total_possible_completed) * 100.0, 1) if total_possible_completed > 0 else 0.0
    overall_tier_label, overall_tier_badge = _performance_tier(overall_pct) if completed_rows else ('Pending', 'bg-secondary')

    return {
        'topic_rows': topic_rows,
        'pending_rows': pending_rows,
        'completed_rows': completed_rows,
        'subcourse_reports': subcourse_reports,
        'summary': {
            'total_allocated': len(topic_rows),
            'pending_count': len(pending_rows),
            'completed_count': len(completed_rows),
            'total_marks_obtained': total_marks_earned,
            'total_possible_marks': total_possible_completed,
            'overall_percentage': overall_pct,
            'total_attempted_questions': total_attempted_q,
            'total_correct_answers': total_correct_q,
            'total_incorrect_answers': total_incorrect_q,
            'tier_label': overall_tier_label,
            'tier_badge': overall_tier_badge,
        },
    }


def compute_trainer_exam_analytics(trainer, batch_id=None, subcourse_id=None, topic_id=None) -> dict:
    """
    Compute complete Trainer Examination Performance Dashboards:
    - 4.1 Topic-Wise Performance (student list per topic, marks, %, top performer)
    - 4.2 Subcourse-Wise Performance (student rankings, overall %, best & low performers)
    - 4.3 Batch-Wise Performance (topic & subcourse comparisons + batch-level student ranking)
    """
    batches_qs = Batch.objects.filter(trainer=trainer).select_related('course').order_by('batch_title')
    all_batches = list(batches_qs)
    target_batches = [b for b in all_batches if not batch_id or str(b.batch_id) == str(batch_id)]
    target_batch_ids = [b.batch_id for b in target_batches]

    # Enrollments per batch
    enrollments_by_batch = {bid: [] for bid in target_batch_ids}
    for enr in (
        BatchEnrollment.objects.filter(batch_id__in=target_batch_ids, status__in=['active', 'completed'])
        .select_related('student')
        .order_by('student__student_fullname')
    ):
        enrollments_by_batch.setdefault(enr.batch_id, []).append(enr.student)

    # All activated topics in target batches
    act_qs = (
        ActivatedTopic.objects.filter(batch_id__in=target_batch_ids)
        .select_related('batch', 'batch_subcourse', 'batch_subcourse__subcourse', 'topic')
        .order_by('batch__batch_title', 'batch_subcourse__subcourse__name', 'topic__order')
    )
    all_activations = list(act_qs)

    filtered_activations = [
        a for a in all_activations
        if (not subcourse_id or str(a.batch_subcourse.subcourse_id) == str(subcourse_id))
        and (not topic_id or str(a.topic_id) == str(topic_id))
    ]

    act_ids = [a.activation_id for a in all_activations]
    attempts_by_act_student = {}
    for att in StudentTopicAttempt.objects.filter(activated_topic_id__in=act_ids).select_related('student'):
        attempts_by_act_student[(att.activated_topic_id, att.student_id)] = att

    # ---- 4.1 TOPIC-WISE PERFORMANCE ----
    topic_dashboards = []
    for act in filtered_activations:
        students = enrollments_by_batch.get(act.batch_id, [])
        st_rows = []
        completed_scores = []

        for st in students:
            att = attempts_by_act_student.get((act.activation_id, st.student_id))
            is_done = att is not None
            marks = att.marks_obtained if is_done else 0
            total_q = att.total_questions if is_done else 15
            pct = round(float(att.percentage), 1) if is_done else 0.0
            if is_done:
                completed_scores.append(pct)
            tier_label, tier_badge = _performance_tier(pct) if is_done else ('Pending', 'bg-secondary')
            st_rows.append({
                'student': st,
                'is_completed': is_done,
                'marks_obtained': marks,
                'total_questions': total_q,
                'correct_answers': att.correct_answers if is_done else 0,
                'incorrect_answers': att.incorrect_answers if is_done else 0,
                'percentage': pct,
                'submitted_at': att.submitted_at if is_done else None,
                'tier_label': tier_label,
                'tier_badge': tier_badge,
            })

        st_rows.sort(key=lambda r: (not r['is_completed'], -r['percentage'], -r['marks_obtained'], r['student'].student_fullname.lower()))
        for idx, r in enumerate(st_rows, start=1):
            r['rank'] = idx

        top_performers = [r for r in st_rows if r['is_completed'] and r['marks_obtained'] == st_rows[0]['marks_obtained'] and r['marks_obtained'] > 0] if st_rows else []
        avg_pct = round(sum(completed_scores) / len(completed_scores), 1) if completed_scores else 0.0

        topic_dashboards.append({
            'activation': act,
            'batch': act.batch,
            'subcourse': act.batch_subcourse.subcourse,
            'topic': act.topic,
            'student_rows': st_rows,
            'top_performers': top_performers,
            'completed_count': len(completed_scores),
            'enrolled_count': len(students),
            'avg_percentage': avg_pct,
        })

    # ---- 4.2 SUBCOURSE-WISE PERFORMANCE ----
    sc_groups = {}
    for act in all_activations:
        if subcourse_id and str(act.batch_subcourse.subcourse_id) != str(subcourse_id):
            continue
        key = (act.batch_id, act.batch_subcourse_id)
        sc_groups.setdefault(key, {
            'batch': act.batch,
            'batch_subcourse': act.batch_subcourse,
            'subcourse': act.batch_subcourse.subcourse,
            'activations': [],
        })['activations'].append(act)

    subcourse_dashboards = []
    for grp in sc_groups.values():
        students = enrollments_by_batch.get(grp['batch'].batch_id, [])
        acts = grp['activations']
        total_possible_all = len(acts) * 15

        rankings = []
        for st in students:
            marks_sum = 0
            completed_cnt = 0
            attempted_possible = 0
            for act in acts:
                att = attempts_by_act_student.get((act.activation_id, st.student_id))
                if att is not None:
                    completed_cnt += 1
                    marks_sum += att.marks_obtained
                    attempted_possible += att.total_questions

            overall_pct = round((marks_sum / total_possible_all) * 100.0, 1) if total_possible_all > 0 else 0.0
            attempted_pct = round((marks_sum / attempted_possible) * 100.0, 1) if attempted_possible > 0 else 0.0
            tier_label, tier_badge = _performance_tier(overall_pct)
            rankings.append({
                'student': st,
                'completed_topics': completed_cnt,
                'total_activated_topics': len(acts),
                'marks_obtained': marks_sum,
                'total_possible': total_possible_all,
                'overall_percentage': overall_pct,
                'attempted_percentage': attempted_pct,
                'tier_label': tier_label,
                'tier_badge': tier_badge,
            })

        rankings.sort(key=lambda r: (-r['overall_percentage'], -r['marks_obtained'], -r['completed_topics'], r['student'].student_fullname.lower()))
        for idx, r in enumerate(rankings, start=1):
            r['rank'] = idx

        best_performers = [r for r in rankings if r['completed_topics'] > 0 and r['overall_percentage'] >= 70][:3]
        if not best_performers and rankings and rankings[0]['completed_topics'] > 0:
            best_performers = [rankings[0]]
        low_performers = [r for r in rankings if r['overall_percentage'] < 50]
        avg_sc_pct = round(sum(r['overall_percentage'] for r in rankings) / len(rankings), 1) if rankings else 0.0

        subcourse_dashboards.append({
            'batch': grp['batch'],
            'batch_subcourse': grp['batch_subcourse'],
            'subcourse': grp['subcourse'],
            'activated_topics_count': len(acts),
            'rankings': rankings,
            'best_performers': best_performers,
            'low_performers': low_performers,
            'avg_percentage': avg_sc_pct,
        })

    # ---- 4.3 BATCH-WISE PERFORMANCE ----
    batch_dashboards = []
    for batch in target_batches:
        students = enrollments_by_batch.get(batch.batch_id, [])
        batch_acts = [a for a in all_activations if a.batch_id == batch.batch_id]
        total_possible = len(batch_acts) * 15

        # Subcourse comparison inside batch
        sc_comp_map = {}
        topic_comp = []
        for act in batch_acts:
            act_scores = []
            for st in students:
                att = attempts_by_act_student.get((act.activation_id, st.student_id))
                if att is not None:
                    act_scores.append(float(att.percentage))
            t_avg = round(sum(act_scores) / len(act_scores), 1) if act_scores else 0.0
            topic_comp.append({
                'topic': act.topic,
                'subcourse': act.batch_subcourse.subcourse,
                'avg_percentage': t_avg,
                'submissions_count': len(act_scores),
                'enrolled_count': len(students),
            })

            sc_bucket = sc_comp_map.setdefault(act.batch_subcourse.subcourse_id, {
                'subcourse': act.batch_subcourse.subcourse,
                'is_completed': act.batch_subcourse.is_completed,
                'scores': [],
                'topic_count': 0,
            })
            sc_bucket['topic_count'] += 1
            sc_bucket['scores'].extend(act_scores)

        subcourse_comparison = []
        for bkt in sc_comp_map.values():
            avg_v = round(sum(bkt['scores']) / len(bkt['scores']), 1) if bkt['scores'] else 0.0
            subcourse_comparison.append({
                'subcourse': bkt['subcourse'],
                'is_completed': bkt['is_completed'],
                'topic_count': bkt['topic_count'],
                'avg_percentage': avg_v,
            })
        subcourse_comparison.sort(key=lambda x: (-x['avg_percentage'], x['subcourse'].name))

        # Batch-level student rankings
        batch_rankings = []
        for st in students:
            marks_sum = 0
            completed_cnt = 0
            for act in batch_acts:
                att = attempts_by_act_student.get((act.activation_id, st.student_id))
                if att is not None:
                    completed_cnt += 1
                    marks_sum += att.marks_obtained
            pct = round((marks_sum / total_possible) * 100.0, 1) if total_possible > 0 else 0.0
            tier_label, tier_badge = _performance_tier(pct)
            batch_rankings.append({
                'student': st,
                'completed_topics': completed_cnt,
                'total_activated_topics': len(batch_acts),
                'marks_obtained': marks_sum,
                'total_possible': total_possible,
                'overall_percentage': pct,
                'tier_label': tier_label,
                'tier_badge': tier_badge,
            })

        batch_rankings.sort(key=lambda r: (-r['overall_percentage'], -r['marks_obtained'], -r['completed_topics'], r['student'].student_fullname.lower()))
        for idx, r in enumerate(batch_rankings, start=1):
            r['rank'] = idx

        batch_avg = round(sum(r['overall_percentage'] for r in batch_rankings) / len(batch_rankings), 1) if batch_rankings else 0.0

        batch_dashboards.append({
            'batch': batch,
            'enrolled_count': len(students),
            'activated_topics_count': len(batch_acts),
            'avg_percentage': batch_avg,
            'rankings': batch_rankings,
            'top_student': batch_rankings[0] if batch_rankings and batch_rankings[0]['marks_obtained'] > 0 else None,
            'subcourse_comparison': subcourse_comparison,
            'topic_comparison': topic_comp,
        })

    return {
        'all_batches': all_batches,
        'topic_dashboards': topic_dashboards,
        'subcourse_dashboards': subcourse_dashboards,
        'batch_dashboards': batch_dashboards,
    }
