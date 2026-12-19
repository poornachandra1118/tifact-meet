from django.urls import path

from admin_meet import ai_views
from . import views

urlpatterns = [
    path('login/', views.trainer_login, name='trainer_login'),
    path('logout/', views.trainer_logout, name='trainer_logout'),

    path('', views.trainer_dashboard, name='trainer_dashboard'),
    path('api/schedule-status/', views.trainer_schedule_status, name='trainer_schedule_status'),
    path('batch/<uuid:batch_id>/', views.trainer_batch_details, name='trainer_batch_details'),
    path('batch/<uuid:batch_id>/start-session/', views.trainer_start_session, name='trainer_start_session'),
    path('batch/<uuid:batch_id>/schedule-session/', views.trainer_schedule_session, name='trainer_schedule_session'),
    path('batch/<uuid:batch_id>/create-assignment/', views.trainer_create_assignment, name='trainer_create_assignment'),

    path('session/<uuid:class_id>/start/', views.trainer_launch_scheduled_session, name='trainer_launch_scheduled_session'),
    path('session/<uuid:class_id>/end/', views.trainer_end_session, name='trainer_end_session'),
    path('meeting/<str:meeting_id>/', views.trainer_meet_room, name='trainer_meet_room'),

    path('submission/<uuid:submission_id>/grade/', views.trainer_grade_submission, name='trainer_grade_submission'),

    path('students/', views.trainer_students, name='trainer_students'),
    path('batch/<uuid:batch_id>/student/<uuid:student_id>/', views.trainer_student_detail, name='trainer_student_detail'),
    path('reports/', views.trainer_reports, name='trainer_reports'),

    path('examination/', views.trainer_examination, name='trainer_examination'),
    path('examination/activate/', views.trainer_activate_topics, name='trainer_activate_topics'),
    path('examination/performance/', views.trainer_exam_performance, name='trainer_exam_performance'),

    path('ai-assistant/', ai_views.trainer_ai_assistant, name='trainer_ai_assistant'),
    path('ai-assistant/send/', ai_views.trainer_ai_send, name='trainer_ai_send'),
    path('ai-assistant/new/', ai_views.trainer_ai_new_session, name='trainer_ai_new_session'),
    path('ai-assistant/clear/', ai_views.trainer_ai_clear_session, name='trainer_ai_clear_session'),
    path('ai-assistant/session/<uuid:session_id>/', ai_views.trainer_ai_get_session, name='trainer_ai_get_session'),
    path('ai-assistant/session/<uuid:session_id>/delete/', ai_views.trainer_ai_delete_session, name='trainer_ai_delete_session'),

    # Legacy route aliases kept for backward compatibility
    path('tainer_students', views.trainer_students, name='tainer_students'),
    path('tainer_report', views.trainer_reports, name='tainer_report'),
]
