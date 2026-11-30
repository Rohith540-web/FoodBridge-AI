from django.urls import path
from . import views

urlpatterns = [
    path('', views.dashboard_home, name='dashboard_home'),
    path('admin/', views.admin_home, name='admin_home'),
    path('admin/users/', views.admin_users, name='admin_users'),
    path('admin/users/<int:user_id>/<str:action>/', views.admin_user_action, name='admin_user_action'),
    path('admin/deliveries/', views.admin_deliveries, name='admin_deliveries'),
    path('admin/analytics/', views.admin_analytics, name='admin_analytics'),
    path('admin/recovery/', views.admin_recovery_monitor, name='admin_recovery_monitor'),
    path('admin/recovery/<int:delivery_id>/override/', views.admin_delivery_override, name='admin_delivery_override'),
    path('admin/recovery/config/', views.admin_update_rescue_config, name='admin_update_rescue_config'),
    path('donor/self-deliver/<int:donation_id>/', views.donor_self_deliver_action, name='donor_self_deliver_action'),
    path('recipient/self-deliver/<int:reservation_id>/', views.recipient_self_deliver_action, name='recipient_self_deliver_action'),
]
