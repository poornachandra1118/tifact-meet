from django.urls import path

from admin_meet import ai_views
from . import views

urlpatterns = [
    path('login/', views.branch_login, name='branch_login'),
    path('logout/', views.branch_logout, name='branch_logout'),

    path('', views.branch_dashboard, name='branch_dashboard'),

    path('students/', views.branch_students, name='branch_students'),
    path('students/<uuid:student_id>/', views.branch_student_detail, name='branch_student_detail'),
    path('students/<uuid:student_id>/edit/', views.branch_student_edit, name='branch_student_edit'),
    path('students/<uuid:student_id>/status/', views.branch_student_status, name='branch_student_status'),

    path('trainers/', views.branch_trainers, name='branch_trainers'),
    path('trainers/<uuid:trainer_id>/', views.branch_trainer_detail, name='branch_trainer_detail'),

    path('batches/', views.branch_batches, name='branch_batches'),
    path('batches/<uuid:batch_id>/', views.branch_batch_detail, name='branch_batch_detail'),
    path('batches/<uuid:batch_id>/edit/', views.branch_batch_edit, name='branch_batch_edit'),
    path('batches/<uuid:batch_id>/toggle-active/', views.branch_batch_toggle_active, name='branch_batch_toggle_active'),
    path('batches/<uuid:batch_id>/close/', views.branch_batch_close, name='branch_batch_close'),
    path('batches/<uuid:batch_id>/delete/', views.branch_batch_delete, name='branch_batch_delete'),
    path('batches/<uuid:batch_id>/allocate-students/', views.branch_allocate_students, name='branch_allocate_students'),
    path('batches/<uuid:batch_id>/remove-student/<uuid:student_id>/', views.branch_remove_student, name='branch_remove_student'),
    path('batches/<uuid:batch_id>/move-student/<uuid:student_id>/', views.branch_move_student, name='branch_move_student'),

    path('attendance/', views.branch_attendance, name='branch_attendance'),
    path('training-records/', views.branch_training_records, name='branch_training_records'),

    path('ai-assistant/', ai_views.branch_ai_assistant, name='branch_ai_assistant'),
    path('ai-assistant/send/', ai_views.branch_ai_send, name='branch_ai_send'),
    path('ai-assistant/new/', ai_views.branch_ai_new_session, name='branch_ai_new_session'),
    path('ai-assistant/clear/', ai_views.branch_ai_clear_session, name='branch_ai_clear_session'),
    path('ai-assistant/session/<uuid:session_id>/', ai_views.branch_ai_get_session, name='branch_ai_get_session'),
    path('ai-assistant/session/<uuid:session_id>/delete/', ai_views.branch_ai_delete_session, name='branch_ai_delete_session'),
]
