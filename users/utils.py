def is_user_admin_verified(user):
    """Return True if user is an Admin or their role profile has been verified by Admin."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff or user.role == 'ADMIN':
        return True
    if user.role == 'DONOR':
        profile = getattr(user, 'donor_profile', None)
        return bool(profile and profile.is_verified)
    if user.role == 'NGO':
        profile = getattr(user, 'ngo_profile', None)
        return bool(profile and profile.is_verified)
    if user.role == 'VOLUNTEER':
        profile = getattr(user, 'volunteer_profile', None)
        return bool(profile and profile.is_verified)
    return False


def admin_verified_required(redirect_to='dashboard_home', block_get=False):
    """Allow viewing features, but block starting/controlling actions until Admin verifies the account."""
    from functools import wraps
    from django.contrib import messages
    from django.shortcuts import redirect

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if (block_get or request.method == 'POST') and not is_user_admin_verified(request.user):
                messages.warning(
                    request,
                    "Admin approval required: You can view all features, but cannot start or control this process until an Admin verifies your account."
                )
                return redirect(redirect_to)
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator
