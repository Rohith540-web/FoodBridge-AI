from django.urls import path
from . import views

urlpatterns = [
    path('deliveries/', views.volunteer_deliveries, name='volunteer_deliveries'),
    path('toggle-availability/', views.toggle_availability, name='volunteer_toggle_availability'),
    path('accept/<int:reservation_id>/', views.accept_delivery, name='accept_delivery'),
    path('accept-delivery/<int:reservation_id>/', views.accept_delivery, name='accept_delivery_alias'),
    path('claim/<int:delivery_id>/', views.claim_assigned_delivery, name='volunteer_claim_assigned_delivery'),
    path('reject/<int:delivery_id>/', views.reject_delivery, name='volunteer_reject_delivery'),
    path('reject-open/<int:reservation_id>/', views.reject_open_task, name='volunteer_reject_open_task'),
    path('cancel/<int:delivery_id>/', views.cancel_delivery, name='cancel_delivery'),
    path('start-pickup/<int:delivery_id>/', views.start_pickup, name='volunteer_start_pickup'),
    path('start-delivery/<int:delivery_id>/', views.start_delivery, name='volunteer_start_delivery'),
    path('report-problem/<int:delivery_id>/', views.report_problem, name='volunteer_report_problem'),
    path('navigation/<int:delivery_id>/', views.navigation, name='volunteer_navigation'),
    path('scan-pickup/<int:delivery_id>/', views.pickup_qr_scanner, name='pickup_qr_scanner'),
    path('scan-delivery/<int:delivery_id>/', views.delivery_qr_scanner, name='delivery_qr_scanner'),
    path('certificate/<int:delivery_id>/', views.delivery_success, name='delivery_success'),
    path('rewards/', views.volunteer_rewards, name='volunteer_rewards'),
]
