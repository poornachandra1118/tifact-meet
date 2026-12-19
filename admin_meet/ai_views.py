"""
Role-Scoped AI Assistance (RAG Chatbot) Views & JSON APIs.

Serves all three panels with pure Django session authentication (no django.contrib.auth):
  - Institute Admin Panel: /admin-panel/ai-assistant/
  - Trainer Panel:         /trainer/ai-assistant/
  - Student Panel:         /student/ai-assistant/
"""

import json
import uuid

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from admin_meet.models import AIChatMessage, AIChatSession, InstituteAnnouncement
from admin_meet.rag_engine import ROLE_SUGGESTED_QUESTIONS, answer_rag_query
from admin_meet.session_auth import (
    admin_session_required,
    student_session_required,
    trainer_session_required,
)
from branch.auth import branch_manager_required


# ==========================================
#  SHARED SERIALIZATION & SESSION HELPERS
# ==========================================

def _actor_identity(role: str, actor):
    """Return (actor_uuid, owning_admin_profile, display_name) for a session actor."""
    if role == 'admin':
        return actor.admin_id, actor, actor.admin_fullname
    if role == 'branch_manager':
        return actor.employee_id, actor.created_by_admin, actor.full_name
    if role == 'trainer':
        return actor.trainer_id, actor.created_by_admin, actor.trainer_full_name
    return actor.student_id, actor.created_by_admin, actor.student_fullname


def _serialize_message(msg: AIChatMessage) -> dict:
    payload = msg.structured_payload if isinstance(msg.structured_payload, dict) else {}
    return {
        'id': str(msg.message_id),
        'sender': msg.sender,
        'content': msg.content,
        'kpis': payload.get('kpis', []),
        'tables': payload.get('tables', []),
        'recommendations': payload.get('recommendations', []),
        'sources': payload.get('sources', []),
        'followups': payload.get('followups', []),
        'intent': payload.get('intent', ''),
        'created_at': timezone.localtime(msg.created_at).strftime('%I:%M %p'),
    }


def _serialize_session(sess: AIChatSession) -> dict:
    return {
        'id': str(sess.session_id),
        'title': sess.title,
        'updated_at': timezone.localtime(sess.updated_at).strftime('%b %d, %I:%M %p'),
        'context_memory': sess.context_memory if isinstance(sess.context_memory, dict) else {},
        'message_count': sess.messages.count(),
    }


def _parse_json_or_post(request) -> dict:
    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
            if isinstance(body, dict):
                return body
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST.dict()


def _get_owned_session(role: str, user_id, session_id_raw):
    if not session_id_raw:
        return None
    try:
        sess_uuid = uuid.UUID(str(session_id_raw))
    except (ValueError, TypeError):
        return None
    return AIChatSession.objects.filter(
        session_id=sess_uuid,
        role=role,
        user_id=user_id,
    ).first()


def _get_or_create_active_session(role: str, user_id, admin_prof, requested_session_id=None) -> AIChatSession:
    if requested_session_id:
        found = _get_owned_session(role, user_id, requested_session_id)
        if found is not None:
            return found

    existing = AIChatSession.objects.filter(role=role, user_id=user_id).order_by('-updated_at').first()
    if existing is not None:
        return existing

    return AIChatSession.objects.create(
        role=role,
        user_id=user_id,
        admin_profile=admin_prof,
        title='New Conversation',
        context_memory={},
    )


def _render_ai_workspace(request, role: str, actor, template_name: str, url_prefix: str, extra_context=None):
    user_id, admin_prof, actor_name = _actor_identity(role, actor)
    requested_sid = request.GET.get('session_id')
    active_session = _get_or_create_active_session(role, user_id, admin_prof, requested_sid)
    sessions = list(AIChatSession.objects.filter(role=role, user_id=user_id).order_by('-updated_at')[:30])
    messages_list = [_serialize_message(m) for m in active_session.messages.all()]

    role_meta = {
        'admin': {
            'badge': 'Institute Admin AI',
            'badge_tone': 'primary',
            'subtitle': 'Ask about institute stats, students, trainers, batches, exam analytics, weak performers, or announcements.',
            'placeholder': 'Ask anything about your institute (e.g., "Top 5 students across the institute" or "Compare trainers")...',
        },
        'branch_manager': {
            'badge': f'{actor.branch.branch_name} AI Assistant' if getattr(actor, 'branch', None) else 'Branch Manager AI',
            'badge_tone': 'warning',
            'subtitle': (
                f'Strictly scoped to {actor.branch.branch_name}: ask about branch KPIs, waiting & common multi-subcourse students, '
                f'trainers & free slots, batches, attendance, and exam analytics.'
                if getattr(actor, 'branch', None)
                else 'Query all branch-specific KPIs, waiting students, trainers, batches, attendance, and exam analytics.'
            ),
            'placeholder': 'Ask about your branch (e.g., "Common students waiting for multiple subcourses" or "Branch attendance summary")...',
        },
        'trainer': {
            'badge': 'Trainer AI Assistant',
            'badge_tone': 'info',
            'subtitle': 'Query your assigned batches, student exam performance, pending assessments, and your session stats.',
            'placeholder': 'Ask about your batches or students (e.g., "Students scoring below 50% in my batches")...',
        },
        'student': {
            'badge': 'Student AI Mentor',
            'badge_tone': 'success',
            'subtitle': 'Get institute info, batch progress, trainer comparisons, top rankings, and personalized learning guidance.',
            'placeholder': 'Ask your AI mentor (e.g., "What should I learn next?" or "Which trainer has the highest sessions?")...',
        },
    }[role]

    ai_config = {
        'role': role,
        'actorName': actor_name,
        'activeSessionId': str(active_session.session_id),
        'activeSessionTitle': active_session.title,
        'contextMemory': active_session.context_memory or {},
        'initialMessages': messages_list,
        'sessions': [_serialize_session(s) for s in sessions],
        'suggestedQuestions': ROLE_SUGGESTED_QUESTIONS.get(role, []),
        'urls': {
            'send': reverse(f'{url_prefix}_ai_send'),
            'newSession': reverse(f'{url_prefix}_ai_new_session'),
            'clearSession': reverse(f'{url_prefix}_ai_clear_session'),
            'sessionTemplate': reverse(
                f'{url_prefix}_ai_get_session',
                kwargs={'session_id': '00000000-0000-0000-0000-000000000000'},
            ),
            'deleteTemplate': reverse(
                f'{url_prefix}_ai_delete_session',
                kwargs={'session_id': '00000000-0000-0000-0000-000000000000'},
            ),
        },
    }

    ctx = {
        'active_nav': 'ai_assistant',
        'ai_role': role,
        'ai_role_meta': role_meta,
        'ai_active_session': active_session,
        'ai_sessions': sessions,
        'ai_suggested_questions': ROLE_SUGGESTED_QUESTIONS.get(role, []),
        'ai_config_json': json.dumps(ai_config),
        'institute_name': admin_prof.display_institute_name if admin_prof else 'Ti-fact Meet',
    }
    if extra_context:
        ctx.update(extra_context)
    return render(request, template_name, ctx)


def _handle_ai_send(request, role: str, actor):
    user_id, admin_prof, _ = _actor_identity(role, actor)
    data = _parse_json_or_post(request)
    query = (data.get('query') or '').strip()
    if not query:
        return JsonResponse({'ok': False, 'error': 'Please enter a question before sending.'}, status=400)
    if len(query) > 1500:
        return JsonResponse({'ok': False, 'error': 'Query is too long (maximum 1500 characters).'}, status=400)

    session_id_raw = data.get('session_id')
    if session_id_raw:
        session = _get_owned_session(role, user_id, session_id_raw)
        if session is None:
            return JsonResponse({'ok': False, 'error': 'Chat session not found or access denied.'}, status=404)
    else:
        session = _get_or_create_active_session(role, user_id, admin_prof)

    try:
        user_msg = AIChatMessage.objects.create(
            session=session,
            sender='user',
            content=query,
            structured_payload={},
        )

        rag_result = answer_rag_query(
            role=role,
            actor=actor,
            query=query,
            memory=session.context_memory or {},
        )

        structured_payload = {
            'kpis': rag_result.get('kpis', []),
            'tables': rag_result.get('tables', []),
            'recommendations': rag_result.get('recommendations', []),
            'sources': rag_result.get('sources', []),
            'followups': rag_result.get('followups', []),
            'intent': rag_result.get('intent', ''),
        }

        assistant_msg = AIChatMessage.objects.create(
            session=session,
            sender='assistant',
            content=rag_result.get('answer', ''),
            structured_payload=structured_payload,
        )

        if session.title == 'New Conversation' or not session.title:
            trimmed = query[:56].rstrip()
            session.title = trimmed + ('…' if len(query) > 56 else '')
        session.context_memory = rag_result.get('updated_memory', {})
        session.save(update_fields=['title', 'context_memory', 'updated_at'])

        return JsonResponse({
            'ok': True,
            'session': _serialize_session(session),
            'user_message': _serialize_message(user_msg),
            'assistant_message': _serialize_message(assistant_msg),
            'context_memory': session.context_memory,
        })
    except Exception:
        return JsonResponse(
            {'ok': False, 'error': 'Unable to process your question right now. Please try again.'},
            status=500,
        )


def _handle_ai_new_session(request, role: str, actor):
    user_id, admin_prof, _ = _actor_identity(role, actor)
    session = AIChatSession.objects.create(
        role=role,
        user_id=user_id,
        admin_profile=admin_prof,
        title='New Conversation',
        context_memory={},
    )
    return JsonResponse({
        'ok': True,
        'session': _serialize_session(session),
        'messages': [],
    })


def _handle_ai_clear_session(request, role: str, actor):
    user_id, _, _ = _actor_identity(role, actor)
    data = _parse_json_or_post(request)
    session = _get_owned_session(role, user_id, data.get('session_id'))
    if session is None:
        return JsonResponse({'ok': False, 'error': 'Chat session not found or access denied.'}, status=404)

    session.messages.all().delete()
    session.context_memory = {}
    session.title = 'New Conversation'
    session.save(update_fields=['title', 'context_memory', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'session': _serialize_session(session),
        'messages': [],
    })


def _handle_ai_get_session(request, role: str, actor, session_id):
    user_id, _, _ = _actor_identity(role, actor)
    session = _get_owned_session(role, user_id, session_id)
    if session is None:
        return JsonResponse({'ok': False, 'error': 'Chat session not found or access denied.'}, status=404)

    return JsonResponse({
        'ok': True,
        'session': _serialize_session(session),
        'messages': [_serialize_message(m) for m in session.messages.all()],
    })


def _handle_ai_delete_session(request, role: str, actor, session_id):
    user_id, admin_prof, _ = _actor_identity(role, actor)
    session = _get_owned_session(role, user_id, session_id)
    if session is None:
        return JsonResponse({'ok': False, 'error': 'Chat session not found or access denied.'}, status=404)

    session.delete()
    next_session = _get_or_create_active_session(role, user_id, admin_prof)
    return JsonResponse({
        'ok': True,
        'active_session': _serialize_session(next_session),
        'messages': [_serialize_message(m) for m in next_session.messages.all()],
    })


# ==========================================
#  ADMIN PANEL AI ASSISTANT ENDPOINTS
# ==========================================

@admin_session_required
def admin_ai_assistant(request):
    announcements = list(
        InstituteAnnouncement.objects.filter(admin_profile=request.admin_profile, is_active=True)[:20]
    )
    return _render_ai_workspace(
        request,
        role='admin',
        actor=request.admin_profile,
        template_name='admin_meet/admin-ai-assistant.html',
        url_prefix='admin_panel',
        extra_context={
            'admin_profile': request.admin_profile,
            'announcements': announcements,
        },
    )


@admin_session_required
@require_POST
def admin_ai_send(request):
    return _handle_ai_send(request, role='admin', actor=request.admin_profile)


@admin_session_required
@require_POST
def admin_ai_new_session(request):
    return _handle_ai_new_session(request, role='admin', actor=request.admin_profile)


@admin_session_required
@require_POST
def admin_ai_clear_session(request):
    return _handle_ai_clear_session(request, role='admin', actor=request.admin_profile)


@admin_session_required
@require_GET
def admin_ai_get_session(request, session_id):
    return _handle_ai_get_session(request, role='admin', actor=request.admin_profile, session_id=session_id)


@admin_session_required
@require_POST
def admin_ai_delete_session(request, session_id):
    return _handle_ai_delete_session(request, role='admin', actor=request.admin_profile, session_id=session_id)


@admin_session_required
@require_POST
def admin_ai_announcement(request):
    """Create or delete institute announcements/facilities that are immediately indexed by live RAG."""
    action = (request.POST.get('action') or 'create').strip()
    if action == 'delete':
        ann_id = request.POST.get('announcement_id')
        deleted, _ = InstituteAnnouncement.objects.filter(
            announcement_id=ann_id,
            admin_profile=request.admin_profile,
        ).delete()
        if deleted:
            messages.success(request, 'Announcement removed from the AI knowledge base.')
        else:
            messages.warning(request, 'Announcement not found.')
        return redirect('admin_panel_ai_assistant')

    title = (request.POST.get('title') or '').strip()
    category = (request.POST.get('category') or 'announcement').strip()
    content = (request.POST.get('content') or '').strip()
    if category not in {'announcement', 'facility', 'update'}:
        category = 'announcement'

    if not title or not content:
        messages.error(request, 'Please provide both a title and details for the announcement.')
        return redirect('admin_panel_ai_assistant')

    InstituteAnnouncement.objects.create(
        admin_profile=request.admin_profile,
        title=title,
        category=category,
        content=content,
        is_active=True,
    )
    messages.success(request, f'"{title}" published and immediately available to AI Assistance across all panels.')
    return redirect('admin_panel_ai_assistant')


# ==========================================
#  TRAINER PANEL AI ASSISTANT ENDPOINTS
# ==========================================

@trainer_session_required
def trainer_ai_assistant(request):
    return _render_ai_workspace(
        request,
        role='trainer',
        actor=request.trainer,
        template_name='trainer/trainer-ai-assistant.html',
        url_prefix='trainer',
        extra_context={'trainer': request.trainer},
    )


@trainer_session_required
@require_POST
def trainer_ai_send(request):
    return _handle_ai_send(request, role='trainer', actor=request.trainer)


@trainer_session_required
@require_POST
def trainer_ai_new_session(request):
    return _handle_ai_new_session(request, role='trainer', actor=request.trainer)


@trainer_session_required
@require_POST
def trainer_ai_clear_session(request):
    return _handle_ai_clear_session(request, role='trainer', actor=request.trainer)


@trainer_session_required
@require_GET
def trainer_ai_get_session(request, session_id):
    return _handle_ai_get_session(request, role='trainer', actor=request.trainer, session_id=session_id)


@trainer_session_required
@require_POST
def trainer_ai_delete_session(request, session_id):
    return _handle_ai_delete_session(request, role='trainer', actor=request.trainer, session_id=session_id)


# ==========================================
#  STUDENT PANEL AI ASSISTANT ENDPOINTS
# ==========================================

@student_session_required
def student_ai_assistant(request):
    return _render_ai_workspace(
        request,
        role='student',
        actor=request.student,
        template_name='student/student-ai-assistant.html',
        url_prefix='student',
        extra_context={'student': request.student},
    )


@student_session_required
@require_POST
def student_ai_send(request):
    return _handle_ai_send(request, role='student', actor=request.student)


@student_session_required
@require_POST
def student_ai_new_session(request):
    return _handle_ai_new_session(request, role='student', actor=request.student)


@student_session_required
@require_POST
def student_ai_clear_session(request):
    return _handle_ai_clear_session(request, role='student', actor=request.student)


@student_session_required
@require_GET
def student_ai_get_session(request, session_id):
    return _handle_ai_get_session(request, role='student', actor=request.student, session_id=session_id)


@student_session_required
@require_POST
def student_ai_delete_session(request, session_id):
    return _handle_ai_delete_session(request, role='student', actor=request.student, session_id=session_id)


# ==========================================
#  BRANCH MANAGER PANEL AI ASSISTANT ENDPOINTS
# ==========================================

@branch_manager_required
def branch_ai_assistant(request):
    return _render_ai_workspace(
        request,
        role='branch_manager',
        actor=request.branch_manager,
        template_name='branch/ai_assistant.html',
        url_prefix='branch',
        extra_context={
            'branch_manager': request.branch_manager,
            'branch': request.managed_branch,
        },
    )


@branch_manager_required
@require_POST
def branch_ai_send(request):
    return _handle_ai_send(request, role='branch_manager', actor=request.branch_manager)


@branch_manager_required
@require_POST
def branch_ai_new_session(request):
    return _handle_ai_new_session(request, role='branch_manager', actor=request.branch_manager)


@branch_manager_required
@require_POST
def branch_ai_clear_session(request):
    return _handle_ai_clear_session(request, role='branch_manager', actor=request.branch_manager)


@branch_manager_required
@require_GET
def branch_ai_get_session(request, session_id):
    return _handle_ai_get_session(request, role='branch_manager', actor=request.branch_manager, session_id=session_id)


@branch_manager_required
@require_POST
def branch_ai_delete_session(request, session_id):
    return _handle_ai_delete_session(request, role='branch_manager', actor=request.branch_manager, session_id=session_id)
