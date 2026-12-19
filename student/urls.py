from django.urls import path

from admin_meet import ai_views
from . import views

urlpatterns = [
    path('login/', views.student_login, name='student_login'),
    path('logout/', views.student_logout, name='student_logout'),

    path('', views.student_dashboard, name='student_dashboard'),
    path('profile/', views.student_profile, name='student_profile'),
    path('batch/<uuid:batch_id>/', views.student_batch_details, name='student_batch_details'),
    path('assignment/<uuid:assignment_id>/submit/', views.student_submit_assignment, name='student_submit_assignment'),
    path('meeting/<str:meeting_id>/', views.student_meeting_room, name='student_meeting_room'),

    path('examination/', views.student_examination, name='student_examination'),
    path('examination/topic/<uuid:activation_id>/', views.student_take_exam, name='student_take_exam'),
    path('examination/performance/', views.student_exam_performance, name='student_exam_performance'),

    path('ai-assistant/', ai_views.student_ai_assistant, name='student_ai_assistant'),
    path('ai-assistant/send/', ai_views.student_ai_send, name='student_ai_send'),
    path('ai-assistant/new/', ai_views.student_ai_new_session, name='student_ai_new_session'),
    path('ai-assistant/clear/', ai_views.student_ai_clear_session, name='student_ai_clear_session'),
    path('ai-assistant/session/<uuid:session_id>/', ai_views.student_ai_get_session, name='student_ai_get_session'),
    path('ai-assistant/session/<uuid:session_id>/delete/', ai_views.student_ai_delete_session, name='student_ai_delete_session'),
]
