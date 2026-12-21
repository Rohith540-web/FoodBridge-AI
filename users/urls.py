from django.urls import path
from . import views

urlpatterns = [
    path('select-role/', views.role_selection, name='select_role'),
    path('register/', views.register_view, name='register'),
    path('verify-otp/', views.verify_otp_view, name='verify_otp'),
    path('resend-otp/', views.resend_otp_view, name='resend_otp'),
    path('login/', views.login_view, name='login'),
    path('forgot-password/', views.forgot_password_view, name='forgot_password'),
    path('google/login/', views.google_login_view, name='google_login'),
    path('google/callback/', views.google_callback_view, name='google_callback'),
    path('google/select-role/', views.google_select_role_view, name='google_select_role'),
    path('logout/', views.logout_view, name='logout'),
    path('profile/', views.profile_view, name='user_profile'),
    path('request-verification/', views.request_verification_alert, name='request_verification_alert'),
]
