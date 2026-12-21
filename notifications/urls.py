from django.urls import path
from . import views

urlpatterns = [
    path('', views.notification_list, name='notification_list'),
    path('<int:pk>/read/', views.mark_read, name='notification_mark_read'),
    path('<int:pk>/reply/', views.reply_notification, name='notification_reply'),
    path('<int:pk>/delete/', views.delete_notification, name='notification_delete'),
    path('mark-all-read/', views.mark_all_read, name='notification_mark_all_read'),
    path('clear-read/', views.clear_read_notifications, name='notification_clear_read'),
]
