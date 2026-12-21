from django.shortcuts import render, redirect
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.utils.crypto import get_random_string
from django.conf import settings
from .forms import CustomUserCreationForm, DonorProfileForm, NgoProfileForm, VolunteerProfileForm
from .models import DonorProfile, NgoProfile, VolunteerProfile, OTPVerification, CustomUser


def role_selection(request):
    return render(request, 'users/role_selection.html')


def register_view(request):
    if request.method == 'POST':
        form = CustomUserCreationForm(request.POST)
        role = request.POST.get('role', 'DONOR')

        if form.is_valid():
            username = form.cleaned_data.get('username')
            email = form.cleaned_data.get('email')
            phone = form.cleaned_data.get('phone_number')

            # Clean up any stale unverified (is_active=False) registrations with matching username, email, or phone
            from django.db.models import Q
            stale_query = Q(username=username) | Q(email__iexact=email)
            if phone:
                stale_query |= Q(phone_number=phone)
            CustomUser.objects.filter(is_active=False).filter(stale_query).delete()

            user = form.save(commit=False)
            user.role = role  # Apply the role from POST (form field may not capture it)
            user.is_active = False  # Require OTP verification
            user.save()

            # Create corresponding profile based on role
            if user.role == 'DONOR':
                DonorProfile.objects.create(user=user)
            elif user.role == 'NGO':
                org_name = request.POST.get('organization_name', '').strip()
                if not org_name:
                    org_name = (user.first_name + " Organisation") if user.first_name else user.username
                recipient_type = request.POST.get('recipient_type', 'NGO')
                num_beneficiaries = int(request.POST.get('num_beneficiaries', 0) or 0)
                NgoProfile.objects.create(
                    user=user,
                    organization_name=org_name,
                    registration_number=request.POST.get('registration_number', 'PENDING') or 'PENDING',
                    recipient_type=recipient_type,
                    num_beneficiaries=num_beneficiaries,
                )
            elif user.role == 'VOLUNTEER':
                VolunteerProfile.objects.create(user=user)

            # Generate and send OTP
            otp_code = get_random_string(length=6, allowed_chars='0123456789')
            OTPVerification.objects.update_or_create(
                user=user, defaults={'otp': otp_code}
            )

            try:
                send_mail(
                    'FoodBridge AI - Account Verification Code',
                    f'Welcome to FoodBridge AI!\n\nYour 6-digit OTP verification code is: {otp_code}\n\nThis code is valid for 10 minutes.\n\nThank you,\nFoodBridge AI Team',
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                    fail_silently=False,
                )
            except Exception as e:
                print(f"[EMAIL WARNING] Could not dispatch email via SMTP: {e}")

            request.session['verification_user_id'] = user.id
            return redirect('verify_otp')
    else:
        form = CustomUserCreationForm(initial={'role': request.GET.get('role', 'DONOR')})

    context = {
        'form': form,
        'selected_role': request.GET.get('role', 'DONOR'),
    }
    return render(request, 'users/register.html', context)


def verify_otp_view(request):
    user_id = request.session.get('verification_user_id')
    if not user_id:
        return redirect('register')

    try:
        user = CustomUser.objects.get(id=user_id)
        verification = OTPVerification.objects.get(user=user)
    except (CustomUser.DoesNotExist, OTPVerification.DoesNotExist):
        return redirect('register')

    is_console_mode = settings.EMAIL_BACKEND.endswith('console.EmailBackend')

    if request.method == 'POST':
        if 'cancel' in request.POST:
            try:
                if not user.is_active:
                    user.delete()
            except Exception:
                pass
            request.session.pop('verification_user_id', None)
            return redirect('register')

        otp_entered = request.POST.get('otp', '').strip()
        if verification.otp == otp_entered and verification.is_valid():
            user.is_active = True
            user.save()
            verification.delete()
            del request.session['verification_user_id']
            from notifications.models import Notification
            Notification.objects.create(
                user=user,
                title="Welcome to FoodBridge AI!",
                message=f"Your {user.get_role_display()} account is now active. Visit your Profile to keep your address, phone, and GPS location updated for accurate matching."
            )
            login(request, user)
            return redirect('dashboard_home')
        else:
            return render(request, 'users/verify_otp.html', {
                'error': 'Invalid or expired OTP. Please check the code and try again.',
                'user_email': user.email,
                'debug_otp': verification.otp,
                'is_console_mode': is_console_mode,
            })

    return render(request, 'users/verify_otp.html', {
        'user_email': user.email,
        'debug_otp': verification.otp,
        'is_console_mode': is_console_mode,
    })


def resend_otp_view(request):
    user_id = request.session.get('verification_user_id')
    if not user_id:
        return redirect('register')

    try:
        from django.utils import timezone
        user = CustomUser.objects.get(id=user_id)
        new_otp = get_random_string(length=6, allowed_chars='0123456789')
        verification, created = OTPVerification.objects.update_or_create(
            user=user, defaults={'otp': new_otp}
        )
        verification.created_at = timezone.now()
        verification.save()

        try:
            send_mail(
                'FoodBridge AI - Account Verification Code (Resent)',
                f'Your new 6-digit OTP verification code is: {new_otp}\n\nThis code is valid for 10 minutes.\n\nThank you,\nFoodBridge AI Team',
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                fail_silently=False,
            )
        except Exception as e:
            print(f"[EMAIL WARNING] Could not dispatch email via SMTP: {e}")

        from django.contrib import messages
        messages.success(request, 'A fresh 6-digit OTP code has been generated.')
    except CustomUser.DoesNotExist:
        return redirect('register')

    return redirect('verify_otp')


def login_view(request):
    from django.db.models import Q

    extra_context = {}
    if request.method == 'POST':
        post_data = request.POST.copy()
        identifier = (post_data.get('username') or '').strip()
        matched_user = CustomUser.objects.filter(
            Q(username__iexact=identifier) | Q(email__iexact=identifier)
        ).first() if identifier else None

        if identifier and not matched_user:
            form = AuthenticationForm(data=post_data)
            extra_context['unregistered_attempt'] = True
            extra_context['attempted_identifier'] = identifier
            return render(request, 'users/login.html', {'form': form, **extra_context})

        if matched_user and not matched_user.is_active:
            form = AuthenticationForm(data=post_data)
            if OTPVerification.objects.filter(user=matched_user).exists():
                extra_context['incomplete_registration'] = True
            else:
                extra_context['account_suspended'] = True
            extra_context['attempted_identifier'] = identifier
            return render(request, 'users/login.html', {'form': form, **extra_context})

        if matched_user and '@' in identifier:
            post_data['username'] = matched_user.username

        form = AuthenticationForm(data=post_data)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            if user.is_superuser or user.is_staff:
                return redirect('admin_home')
            return redirect('dashboard_home')
    else:
        form = AuthenticationForm()
    return render(request, 'users/login.html', {'form': form, **extra_context})


def forgot_password_view(request):
    """Two-step OTP password reset using email or username."""
    from django.contrib import messages
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError
    from django.db.models import Q
    from django.utils import timezone

    is_console_mode = settings.EMAIL_BACKEND.endswith('console.EmailBackend')
    reset_user_id = request.session.get('password_reset_user_id')
    reset_user = CustomUser.objects.filter(id=reset_user_id, is_active=True).first() if reset_user_id else None

    if request.method == 'POST':
        step = request.POST.get('step', 'request')
        if step == 'cancel':
            request.session.pop('password_reset_user_id', None)
            return redirect('login')

        if step == 'request':
            identifier = (request.POST.get('identifier') or '').strip()
            user = CustomUser.objects.filter(is_active=True).filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier)
            ).first()
            if not user:
                messages.error(request, 'No active account found with that username or email.')
                return render(request, 'users/forgot_password.html', {'step': 'request'})

            otp_code = get_random_string(length=6, allowed_chars='0123456789')
            verification, _ = OTPVerification.objects.update_or_create(
                user=user, defaults={'otp': otp_code}
            )
            verification.created_at = timezone.now()
            verification.save()

            try:
                send_mail(
                    'FoodBridge AI - Password Reset OTP',
                    f'Your 6-digit password reset code is: {otp_code}\n\nThis code is valid for 10 minutes.',
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                    fail_silently=False,
                )
            except Exception as exc:
                print(f"[EMAIL WARNING] Could not send password reset email: {exc}")

            request.session['password_reset_user_id'] = user.id
            messages.success(request, f'A 6-digit password reset OTP has been sent to {user.email}.')
            return render(request, 'users/forgot_password.html', {
                'step': 'verify',
                'user_email': user.email,
                'debug_otp': otp_code if is_console_mode else '',
                'is_console_mode': is_console_mode,
            })

        if step == 'verify':
            if not reset_user:
                messages.error(request, 'Password reset session expired. Please request a new OTP.')
                return redirect('forgot_password')

            otp_entered = (request.POST.get('otp') or '').strip()
            new_password = request.POST.get('new_password') or ''
            confirm_password = request.POST.get('confirm_password') or ''
            verification = OTPVerification.objects.filter(user=reset_user).first()

            if not verification or verification.otp != otp_entered or not verification.is_valid():
                messages.error(request, 'Invalid or expired OTP code.')
                return render(request, 'users/forgot_password.html', {
                    'step': 'verify',
                    'user_email': reset_user.email,
                    'debug_otp': verification.otp if (verification and is_console_mode) else '',
                    'is_console_mode': is_console_mode,
                })

            if new_password != confirm_password:
                messages.error(request, 'Passwords do not match.')
                return render(request, 'users/forgot_password.html', {
                    'step': 'verify',
                    'user_email': reset_user.email,
                    'debug_otp': verification.otp if is_console_mode else '',
                    'is_console_mode': is_console_mode,
                })

            try:
                validate_password(new_password, user=reset_user)
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
                return render(request, 'users/forgot_password.html', {
                    'step': 'verify',
                    'user_email': reset_user.email,
                    'debug_otp': verification.otp if is_console_mode else '',
                    'is_console_mode': is_console_mode,
                })

            reset_user.set_password(new_password)
            reset_user.save()
            verification.delete()
            request.session.pop('password_reset_user_id', None)
            messages.success(request, 'Password updated successfully! Please sign in with your new password.')
            return redirect('login')

    if reset_user:
        verification = OTPVerification.objects.filter(user=reset_user).first()
        return render(request, 'users/forgot_password.html', {
            'step': 'verify',
            'user_email': reset_user.email,
            'debug_otp': verification.otp if (verification and is_console_mode) else '',
            'is_console_mode': is_console_mode,
        })

    return render(request, 'users/forgot_password.html', {'step': 'request'})


def _get_google_redirect_uri(request):
    from django.urls import reverse
    return request.build_absolute_uri(reverse('google_callback'))


def google_login_view(request):
    """Redirect to Google OAuth 2.0 consent screen or show config guide if keys are unset."""
    import secrets
    from urllib.parse import urlencode

    client_id = getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '')
    client_secret = getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '')
    if not client_id or not client_secret:
        return render(request, 'users/google_setup.html', {
            'callback_uri': _get_google_redirect_uri(request),
        })

    state = secrets.token_urlsafe(32)
    request.session['google_oauth_state'] = state
    params = urlencode({
        'client_id': client_id,
        'redirect_uri': _get_google_redirect_uri(request),
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'prompt': 'select_account',
    })
    return redirect(f'https://accounts.google.com/o/oauth2/v2/auth?{params}')


def google_callback_view(request):
    """Handle Google OAuth 2.0 callback, exchange token, and log in or onboard user."""
    import json
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    from django.contrib import messages

    error = request.GET.get('error')
    if error:
        messages.error(request, f'Google sign-in was cancelled or denied ({error}).')
        return redirect('login')

    state = request.GET.get('state', '')
    expected_state = request.session.pop('google_oauth_state', '')
    if not state or not expected_state or state != expected_state:
        messages.error(request, 'Invalid Google login state. Please try again.')
        return redirect('login')

    code = request.GET.get('code', '')
    client_id = getattr(settings, 'GOOGLE_OAUTH_CLIENT_ID', '')
    client_secret = getattr(settings, 'GOOGLE_OAUTH_CLIENT_SECRET', '')
    if not code or not client_id or not client_secret:
        messages.error(request, 'Google login configuration is incomplete.')
        return redirect('login')

    try:
        token_payload = urlencode({
            'code': code,
            'client_id': client_id,
            'client_secret': client_secret,
            'redirect_uri': _get_google_redirect_uri(request),
            'grant_type': 'authorization_code',
        }).encode('utf-8')
        token_req = Request(
            'https://oauth2.googleapis.com/token',
            data=token_payload,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
        )
        with urlopen(token_req, timeout=15) as resp:
            token_data = json.loads(resp.read().decode('utf-8'))

        access_token = token_data.get('access_token')
        if not access_token:
            raise ValueError('No access token returned by Google.')

        userinfo_req = Request(
            'https://openidconnect.googleapis.com/v1/userinfo',
            headers={'Authorization': f'Bearer {access_token}'},
        )
        with urlopen(userinfo_req, timeout=15) as resp:
            profile = json.loads(resp.read().decode('utf-8'))
    except Exception as exc:
        messages.error(request, f'Could not complete Google sign-in: {exc}')
        return redirect('login')

    email = (profile.get('email') or '').strip().lower()
    if not email or not profile.get('email_verified', False):
        messages.error(request, 'Google account email must be verified to sign in.')
        return redirect('login')

    allowed_admins = getattr(settings, 'ALLOWED_ADMIN_EMAILS', [])
    is_allowlisted_admin = email in allowed_admins

    existing_user = CustomUser.objects.filter(email__iexact=email).first()
    if existing_user:
        if is_allowlisted_admin:
            existing_user.role = 'ADMIN'
            existing_user.is_staff = True
            existing_user.is_superuser = True
            existing_user.is_active = True
            existing_user.save()
        elif not existing_user.is_active:
            messages.error(request, 'Your account is inactive or pending registration.')
            return redirect('login')
        login(request, existing_user)
        if existing_user.is_superuser or existing_user.is_staff:
            return redirect('admin_home')
        return redirect('dashboard_home')

    # Allowlisted team members bypass role selection and are created directly as Super Admin
    if is_allowlisted_admin:
        import re
        base_username = re.sub(r'[^a-zA-Z0-9_]', '', email.split('@')[0]) or 'admin'
        username = base_username[:24]
        suffix = 1
        while CustomUser.objects.filter(username__iexact=username).exists():
            username = f'{base_username[:20]}_{suffix}'
            suffix += 1
        admin_user = CustomUser(
            username=username,
            email=email,
            first_name=(profile.get('given_name') or '')[:30],
            last_name=(profile.get('family_name') or '')[:30],
            role='ADMIN',
            is_staff=True,
            is_superuser=True,
            is_active=True,
        )
        admin_user.set_unusable_password()
        admin_user.save()
        login(request, admin_user)
        messages.success(request, f'Welcome, {admin_user.get_full_name() or admin_user.username}! Signed in as Super Admin.')
        return redirect('admin_home')

    request.session['google_pending_profile'] = {
        'email': email,
        'first_name': (profile.get('given_name') or '')[:30],
        'last_name': (profile.get('family_name') or '')[:30],
        'name': (profile.get('name') or email.split('@')[0])[:60],
    }
    return redirect('google_select_role')


def google_select_role_view(request):
    """Complete first-time Google user onboarding by choosing Donor, Food Recipient, or Volunteer."""
    import re
    from django.contrib import messages

    pending = request.session.get('google_pending_profile')
    if not pending:
        return redirect('login')

    if request.method == 'POST':
        role = request.POST.get('role', 'DONOR')
        if role not in ('DONOR', 'NGO', 'VOLUNTEER'):
            role = 'DONOR'

        email = pending['email']
        # Clean up stale unverified registrations with same email before creating active Google user
        CustomUser.objects.filter(is_active=False, email__iexact=email).delete()

        base_username = re.sub(r'[^a-zA-Z0-9_]', '', email.split('@')[0]) or 'user'
        username = base_username[:24]
        suffix = 1
        while CustomUser.objects.filter(username__iexact=username).exists():
            username = f'{base_username[:20]}_{suffix}'
            suffix += 1

        user = CustomUser(
            username=username,
            email=email,
            first_name=pending.get('first_name', ''),
            last_name=pending.get('last_name', ''),
            role=role,
            is_active=True,
        )
        user.set_unusable_password()
        user.save()

        if role == 'DONOR':
            DonorProfile.objects.create(user=user, organization_name=pending.get('name', username))
        elif role == 'NGO':
            org_name = (request.POST.get('organization_name') or '').strip() or pending.get('name', username)
            recipient_type = request.POST.get('recipient_type', 'NGO')
            num_beneficiaries = int(request.POST.get('num_beneficiaries', 0) or 0)
            NgoProfile.objects.create(
                user=user,
                organization_name=org_name,
                recipient_type=recipient_type,
                num_beneficiaries=num_beneficiaries,
            )
        else:
            VolunteerProfile.objects.create(user=user)

        from notifications.models import Notification
        Notification.objects.create(
            user=user,
            title='[SYSTEM] Welcome to FoodBridge AI!',
            message=f'Signed in with Google as {user.get_role_display()}. Your account is currently in View-Only Mode until a System Admin verifies you. Please complete your phone number and GPS location in Profile.',
        )
        # Notify all active Super Admins immediately about the new user pending verification
        admin_users = CustomUser.objects.filter(role='ADMIN', is_active=True)
        for adm in admin_users:
            Notification.objects.create(
                user=adm,
                title=f'[NEW REGISTRATION • {user.get_role_display().upper()}] {user.username}',
                message=f'Source: Google Registration | User: {user.username} ({user.email}) | Role: {user.get_role_display()} | Action Required: Open Manage Users → {user.get_role_display()} tab and click Verify to unlock their workflow.',
            )
        request.session.pop('google_pending_profile', None)
        login(request, user)
        messages.success(request, f'Welcome, {user.username}! Your {user.get_role_display()} account is ready.')
        return redirect('dashboard_home')

    return render(request, 'users/google_role.html', {'pending': pending})


def logout_view(request):
    if request.method == 'POST':
        logout(request)
    # Redirect to landing on both GET and POST to avoid 500 on direct URL visits
    return redirect('landing')


@login_required
def request_verification_alert(request):
    """Allow an unverified user to send an urgent verification alert to all active Super Admins."""
    from django.contrib import messages
    from notifications.models import Notification

    if request.method == 'POST':
        user = request.user
        note = (request.POST.get('note') or '').strip()
        reason_part = f' | Reason: {note}' if note else ''
        admin_users = CustomUser.objects.filter(role='ADMIN', is_active=True)
        for adm in admin_users:
            Notification.objects.create(
                user=adm,
                title=f'[URGENT ALERT • {user.get_role_display().upper()}] Verification Needed: {user.username}',
                message=f'Source: Urgent Verification Button | User: {user.username} ({user.email}) | Phone: {user.phone_number or "Not provided"} | Role: {user.get_role_display()}{reason_part} | Action Required: Open Manage Users and click Verify.',
            )
        Notification.objects.create(
            user=user,
            title='[SYSTEM] Verification Alert Sent to Admins',
            message='Your urgent verification request has been sent to all System Admins. You will be notified as soon as your account is approved.',
        )
        messages.success(request, 'Urgent verification alert sent to all Admins! You will be notified once approved.')

    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or 'dashboard_home'
    return redirect(next_url)


@login_required
def profile_view(request):
    """Comprehensive role-aware Profile view & updater for Donor, Food Recipient, Volunteer, and Admin."""
    from django.contrib import messages
    from django.db.models import Sum
    from donations.models import Donation
    from ngo.models import Reservation, FoodRequest
    from volunteer.models import Delivery, VolunteerRewardTransaction

    user = request.user
    role = user.role

    donor_profile = None
    ngo_profile = None
    volunteer_profile = None
    stats = {}

    if user.is_superuser or user.is_staff or role == 'ADMIN':
        base_template = 'dashboard/admin_base.html'
        stats = {
            'total_users': CustomUser.objects.count(),
            'total_donations': Donation.objects.count(),
            'active_deliveries': Delivery.objects.filter(status__in=['ASSIGNED', 'PICKUP_STARTED', 'FOOD_COLLECTED', 'OUT_FOR_DELIVERY', 'IN_TRANSIT']).count(),
            'completed_rescues': Donation.objects.filter(status__in=['DELIVERED', 'COLLECTED']).count(),
        }
    elif role == 'DONOR':
        base_template = 'dashboard/donor_base.html'
        donor_profile, _ = DonorProfile.objects.get_or_create(
            user=user,
            defaults={'organization_name': user.get_full_name() or user.username}
        )
        qs = Donation.objects.filter(donor=user)
        stats = {
            'total_donations': qs.count(),
            'available_donations': qs.filter(status='AVAILABLE').count(),
            'completed_donations': qs.filter(status__in=['DELIVERED', 'COLLECTED']).count(),
        }
    elif role == 'NGO':
        base_template = 'dashboard/ngo_base.html'
        ngo_profile, _ = NgoProfile.objects.get_or_create(
            user=user,
            defaults={
                'organization_name': user.get_full_name() or user.username,
                'registration_number': f'REG-{user.id:04d}',
            }
        )
        res_qs = Reservation.objects.filter(ngo=user)
        stats = {
            'total_reservations': res_qs.count(),
            'completed_rescues': res_qs.filter(donation__status__in=['DELIVERED', 'COLLECTED']).count(),
            'active_requests': FoodRequest.objects.filter(recipient=user, is_active=True).count(),
        }
    elif role == 'VOLUNTEER':
        base_template = 'dashboard/volunteer_base.html'
        volunteer_profile, _ = VolunteerProfile.objects.get_or_create(user=user)
        deliv_qs = Delivery.objects.filter(volunteer=user)
        pts = VolunteerRewardTransaction.objects.filter(volunteer=user, status='CREDITED').aggregate(total=Sum('total_points'))['total']
        stats = {
            'completed_deliveries': deliv_qs.filter(status='DELIVERED').count(),
            'active_deliveries': deliv_qs.exclude(status__in=['DELIVERED', 'COLLECTED', 'CANCELLED', 'REJECTED']).count(),
            'reward_points': pts if pts is not None else deliv_qs.filter(status='DELIVERED').count() * 25,
        }
    else:
        base_template = 'base.html'

    if request.method == 'POST':
        user.first_name = request.POST.get('first_name', user.first_name).strip()
        user.last_name = request.POST.get('last_name', user.last_name).strip()
        phone = request.POST.get('phone_number', '').strip()
        if phone and phone != (user.phone_number or ''):
            if CustomUser.objects.filter(phone_number=phone).exclude(id=user.id).exists():
                messages.error(request, "That phone number is already registered to another account.")
                return redirect('user_profile')
            user.phone_number = phone
        elif not phone:
            user.phone_number = None
        user.address = request.POST.get('address', user.address or '').strip()

        lat_str = request.POST.get('latitude', '').strip()
        lng_str = request.POST.get('longitude', '').strip()
        if lat_str and lng_str:
            try:
                user.latitude = float(lat_str)
                user.longitude = float(lng_str)
            except ValueError:
                pass
        user.save()

        if donor_profile:
            donor_profile.donor_type = request.POST.get('donor_type', donor_profile.donor_type)
            donor_profile.organization_name = request.POST.get('organization_name', donor_profile.organization_name or '').strip()
            donor_profile.food_safety_license = request.POST.get('food_safety_license', donor_profile.food_safety_license or '').strip()
            donor_profile.contact_details = request.POST.get('contact_details', donor_profile.contact_details or '').strip()
            donor_profile.save()
        elif ngo_profile:
            ngo_profile.recipient_type = request.POST.get('recipient_type', ngo_profile.recipient_type)
            ngo_profile.organization_name = request.POST.get('organization_name', ngo_profile.organization_name).strip() or ngo_profile.organization_name
            ngo_profile.registration_number = request.POST.get('registration_number', ngo_profile.registration_number).strip() or ngo_profile.registration_number
            ngo_profile.service_area = request.POST.get('service_area', ngo_profile.service_area or '').strip()
            ngo_profile.contact_person = request.POST.get('contact_person', ngo_profile.contact_person or '').strip()
            ngo_profile.storage_capacity = request.POST.get('storage_capacity', ngo_profile.storage_capacity).strip()
            ngo_profile.daily_prep_capacity = request.POST.get('daily_prep_capacity', ngo_profile.daily_prep_capacity).strip()
            ngo_profile.food_requirements = request.POST.get('food_requirements', ngo_profile.food_requirements).strip()
            ngo_profile.organization_description = request.POST.get('organization_description', ngo_profile.organization_description or '').strip()
            try:
                ngo_profile.num_beneficiaries = max(0, int(request.POST.get('num_beneficiaries', ngo_profile.num_beneficiaries) or 0))
            except ValueError:
                pass
            ngo_profile.save()
        elif volunteer_profile:
            volunteer_profile.vehicle_type = request.POST.get('vehicle_type', volunteer_profile.vehicle_type or '').strip()
            volunteer_profile.vehicle_details = request.POST.get('vehicle_details', volunteer_profile.vehicle_details or '').strip()
            volunteer_profile.vehicle_capacity = request.POST.get('vehicle_capacity', volunteer_profile.vehicle_capacity).strip()
            volunteer_profile.emergency_contact = request.POST.get('emergency_contact', volunteer_profile.emergency_contact or '').strip()
            volunteer_profile.availability = request.POST.get('availability', volunteer_profile.availability or '').strip()
            volunteer_profile.is_available = request.POST.get('is_available') == 'on'
            volunteer_profile.save()

        messages.success(request, "Your profile details have been updated successfully.")
        return redirect('user_profile')

    return render(request, 'users/profile.html', {
        'base_template': base_template,
        'donor_profile': donor_profile,
        'ngo_profile': ngo_profile,
        'volunteer_profile': volunteer_profile,
        'donor_types': DonorProfile.DONOR_TYPES,
        'recipient_types': NgoProfile.RECIPIENT_TYPES,
        'stats': stats,
    })
