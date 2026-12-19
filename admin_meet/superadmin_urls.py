from django.urls import path

from . import superadmin_views

urlpatterns = [
    path('login/', superadmin_views.superadmin_login, name='superadmin_login'),
    path('logout/', superadmin_views.superadmin_logout, name='superadmin_logout'),

    path('', superadmin_views.superadmin_dashboard, name='superadmin_dashboard'),
    path('deactivated/', superadmin_views.superadmin_deactivated_subscriptions, name='superadmin_deactivated_subscriptions'),
    path('reactivations/<uuid:reactivation_id>/approve/', superadmin_views.superadmin_approve_reactivation, name='superadmin_approve_reactivation'),
    path('reactivations/<uuid:reactivation_id>/reject/', superadmin_views.superadmin_reject_reactivation, name='superadmin_reject_reactivation'),
    path('search/', superadmin_views.superadmin_search, name='superadmin_search'),
    path('allocate-unassigned/', superadmin_views.superadmin_allocate_unassigned, name='superadmin_allocate_unassigned'),
    path('subscribers/', superadmin_views.superadmin_subscribers, name='superadmin_subscribers'),
    path('subscribers/<uuid:request_id>/reject/', superadmin_views.superadmin_reject_request, name='superadmin_reject_request'),

    path('plans/', superadmin_views.superadmin_subscription_plans, name='superadmin_subscription_plans'),
    path('plans/create/', superadmin_views.superadmin_create_subscription_plan, name='superadmin_create_subscription_plan'),
    path('plans/<uuid:plan_id>/details/', superadmin_views.superadmin_save_subscription_plan_details, name='superadmin_save_subscription_plan_details'),
    path('plans/<uuid:plan_id>/toggle/', superadmin_views.superadmin_toggle_subscription_plan, name='superadmin_toggle_subscription_plan'),

    path('admins/create/', superadmin_views.superadmin_create_admin, name='superadmin_create_admin'),
    path('admin/<uuid:admin_id>/', superadmin_views.superadmin_admin_detail, name='superadmin_admin_detail'),
    path('admin/<uuid:admin_id>/edit/', superadmin_views.superadmin_edit_admin, name='superadmin_edit_admin'),
    path('admin/<uuid:admin_id>/subscription/', superadmin_views.superadmin_update_subscription, name='superadmin_update_subscription'),
]
