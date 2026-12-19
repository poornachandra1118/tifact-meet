from django.urls import path

from . import ai_views, branch_admin_views, employee_manage_views, views

urlpatterns = [
    path('login/', views.admin_panel_login, name='admin_panel_login'),
    path('logout/', views.admin_panel_logout, name='admin_panel_logout'),
    path('request-reactivation/', views.admin_request_reactivation, name='admin_request_reactivation'),

    path('', views.admin_panel_dashboard, name='admin_panel_dashboard'),

    path('branches/', branch_admin_views.admin_panel_branches, name='admin_panel_branches'),
    path('branches/<uuid:branch_id>/', branch_admin_views.admin_panel_branch_detail, name='admin_panel_branch_detail'),
    path('branches/<uuid:branch_id>/toggle/', branch_admin_views.admin_panel_branch_toggle, name='admin_panel_branch_toggle'),

    path('employees/', branch_admin_views.admin_panel_employees, name='admin_panel_employees'),
    path('employees/manage/', employee_manage_views.admin_panel_employee_manage, name='admin_panel_employee_manage'),
    path('employees/<uuid:employee_id>/toggle/', branch_admin_views.admin_panel_employee_toggle, name='admin_panel_employee_toggle'),

    path('courses/', views.admin_panel_courses, name='admin_panel_courses'),
    path('courses/<uuid:course_id>/delete/', views.admin_panel_delete_course, name='admin_panel_delete_course'),
    path('question-bank/', views.admin_panel_question_bank, name='admin_panel_question_bank'),

    path('trainers/', views.admin_panel_trainers, name='admin_panel_trainers'),
    path('trainers/<uuid:trainer_id>/status/', views.admin_panel_trainer_status, name='admin_panel_trainer_status'),

    path('students/', views.admin_panel_students, name='admin_panel_students'),
    path('students/<uuid:student_id>/', branch_admin_views.admin_panel_student_detail, name='admin_panel_student_detail'),
    path('students/<uuid:student_id>/edit/', branch_admin_views.admin_panel_student_edit, name='admin_panel_student_edit'),
    path('students/<uuid:student_id>/transfer/', branch_admin_views.admin_panel_student_transfer, name='admin_panel_student_transfer'),
    path('students/<uuid:student_id>/status/', views.admin_panel_student_status, name='admin_panel_student_status'),

    path('batches/', views.admin_panel_batches, name='admin_panel_batches'),
    path('batch/<uuid:batch_id>/', views.admin_panel_batch_detail, name='admin_panel_batch_detail'),
    path('batch/<uuid:batch_id>/edit/', views.admin_panel_edit_batch, name='admin_panel_edit_batch'),
    path('batch/<uuid:batch_id>/toggle-active/', views.admin_panel_batch_toggle_active, name='admin_panel_batch_toggle_active'),
    path('batch/<uuid:batch_id>/close/', views.admin_panel_batch_close, name='admin_panel_batch_close'),
    path('batch/<uuid:batch_id>/delete/', views.admin_panel_delete_batch, name='admin_panel_delete_batch'),
    path('batch/<uuid:batch_id>/allocate-students/', views.admin_panel_allocate_students, name='admin_panel_allocate_students'),
    path('batch/<uuid:batch_id>/remove-student/<uuid:student_id>/', views.admin_panel_remove_student, name='admin_panel_remove_student'),
    path('batch/<uuid:batch_id>/move-student/<uuid:student_id>/', views.admin_panel_move_student, name='admin_panel_move_student'),
    path('batch/<uuid:batch_id>/schedule-session/', views.admin_panel_schedule_session, name='admin_panel_schedule_session'),

    path('attendance/', views.admin_panel_attendance, name='admin_panel_attendance'),
    path('branding/', views.admin_panel_branding, name='admin_panel_branding'),
    path('subscription/', views.admin_panel_subscription, name='admin_panel_subscription'),
    path('subscription/request-ticket/', views.admin_panel_request_subscription_ticket, name='admin_panel_request_subscription_ticket'),

    path('ai-assistant/', ai_views.admin_ai_assistant, name='admin_panel_ai_assistant'),
    path('ai-assistant/send/', ai_views.admin_ai_send, name='admin_panel_ai_send'),
    path('ai-assistant/new/', ai_views.admin_ai_new_session, name='admin_panel_ai_new_session'),
    path('ai-assistant/clear/', ai_views.admin_ai_clear_session, name='admin_panel_ai_clear_session'),
    path('ai-assistant/session/<uuid:session_id>/', ai_views.admin_ai_get_session, name='admin_panel_ai_get_session'),
    path('ai-assistant/session/<uuid:session_id>/delete/', ai_views.admin_ai_delete_session, name='admin_panel_ai_delete_session'),
    path('ai-assistant/announcement/', ai_views.admin_ai_announcement, name='admin_panel_ai_announcement'),
]
