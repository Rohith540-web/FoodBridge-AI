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
    if request.method == 'POST':
        form = AuthenticationForm(data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            if user.is_superuser or user.is_staff:
                return redirect('admin_home')
            return redirect('dashboard_home')
    else:
        form = AuthenticationForm()
    return render(request, 'users/login.html', {'form': form})


def logout_view(request):
    if request.method == 'POST':
        logout(request)
    # Redirect to landing on both GET and POST to avoid 500 on direct URL visits
    return redirect('landing')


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
