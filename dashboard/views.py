from django.shortcuts import render, redirect, get_object_or_404
from django.db.models import Avg, Count
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from datetime import timedelta

from donations.models import Donation
from ngo.models import Reservation
from users.models import CustomUser
from volunteer.models import Delivery


def landing_page(request):
    featured_donations = Donation.objects.filter(status='AVAILABLE').order_by('-created_at')[:4]

    total_donations = Donation.objects.count()
    delivered_count = Donation.objects.filter(status='DELIVERED').count()
    people_fed = delivered_count * 15       # ~15 meals per donation
    co2_reduced = delivered_count * 2.5     # ~2.5 kg CO₂ per donation

    active_donors = CustomUser.objects.filter(role='DONOR', is_active=True).count()
    active_ngos = CustomUser.objects.filter(role='NGO', is_active=True).count()
    active_volunteers = CustomUser.objects.filter(role='VOLUNTEER', is_active=True).count()

    context = {
        'featured_donations': featured_donations,
        'total_donations': total_donations,
        'people_fed': people_fed,
        'co2_reduced': round(co2_reduced, 1),
        'active_donors': active_donors,
        'active_ngos': active_ngos,
        'active_volunteers': active_volunteers,
    }
    return render(request, 'landing.html', context)


@login_required
def dashboard_home(request):
    user = request.user

    # Process any pending rescue timers
    from volunteer.recovery_engine import check_all_pending_rescue_timers
    check_all_pending_rescue_timers()

    if user.role == 'DONOR':
        donor_donations = Donation.objects.filter(donor=user)
        total_donations = donor_donations.count()
        pending_requests = donor_donations.filter(status='AVAILABLE').count()
        in_transit_count = donor_donations.filter(status__in=['PICKED_UP', 'IN_TRANSIT']).count()
        completed_donations = donor_donations.filter(status='DELIVERED').count()
        avg_score = donor_donations.exclude(freshness_score__isnull=True).aggregate(
            Avg('freshness_score')
        )['freshness_score__avg']
        recent_donations = donor_donations.order_by('-created_at')[:5]

        # Active in-transit donation (food already collected by volunteer)
        active_in_transit = donor_donations.filter(
            status__in=['PICKED_UP', 'IN_TRANSIT']
        ).select_related('delivery', 'delivery__volunteer', 'reservation', 'reservation__ngo').first()

        # Upcoming scheduled pickup (waiting for volunteer arrival)
        upcoming_pickup = donor_donations.filter(
            status__in=['RESERVED', 'ASSIGNED', 'AWAITING_ACCEPTANCE', 'DELIVERY_AT_RISK', 'REASSIGNMENT_IN_PROGRESS']
        ).select_related('delivery', 'delivery__volunteer', 'reservation', 'reservation__ngo').order_by('pickup_deadline').first()

        # Delivery Management list for Donor
        delivery_management_donations = donor_donations.filter(
            reservation__isnull=False
        ).select_related('delivery', 'delivery__volunteer', 'reservation', 'reservation__ngo').order_by('-created_at')[:8]

        context = {
            'total_donations': total_donations,
            'pending_requests': pending_requests,
            'in_transit_count': in_transit_count,
            'completed_donations': completed_donations,
            'avg_ai_score': round(avg_score, 1) if avg_score else None,
            'recent_donations': recent_donations,
            'active_in_transit': active_in_transit,
            'upcoming_pickup': upcoming_pickup,
            'delivery_management_donations': delivery_management_donations,
        }
        return render(request, 'dashboard/donor_home.html', context)

    if user.role == 'NGO':
        ngo_reservations = Reservation.objects.filter(ngo=user)
        active_reservations = ngo_reservations.exclude(donation__status='DELIVERED').count()
        completed_rescues = ngo_reservations.filter(donation__status='DELIVERED').count()
        available_donations = Donation.objects.filter(status='AVAILABLE').count()
        impact_score = completed_rescues * 10
        recent_reservations = ngo_reservations.order_by('-reserved_at')[:5]
        incoming_delivery = ngo_reservations.exclude(
            donation__status='DELIVERED'
        ).select_related(
            'donation', 'donation__delivery', 'donation__delivery__volunteer', 'donation__donor'
        ).order_by('reserved_at').first()

        from ngo.models import FoodRequest
        recent_food_requests = FoodRequest.objects.filter(recipient=user).order_by('-created_at')[:5]

        context = {
            'available_donations': available_donations,
            'active_reservations': active_reservations,
            'completed_rescues': completed_rescues,
            'impact_score': impact_score,
            'recent_reservations': recent_reservations,
            'incoming_delivery': incoming_delivery,
            'ngo_profile': getattr(user, 'ngo_profile', None),
            'recent_food_requests': recent_food_requests,
        }
        return render(request, 'dashboard/ngo_home.html', context)

    if user.role == 'VOLUNTEER':
        from django.db.models import Sum
        from volunteer.models import VolunteerRewardTransaction
        from volunteer.rewards_service import preview_expected_reward
        from ai_module.priority import compute_priority_breakdown, haversine_km

        volunteer_deliveries = Delivery.objects.filter(volunteer=user)
        completed_deliveries = volunteer_deliveries.filter(status='DELIVERED').count()
        active_deliveries = volunteer_deliveries.exclude(status__in=['DELIVERED', 'COLLECTED', 'CANCELLED', 'REJECTED']).count()

        tx_qs = VolunteerRewardTransaction.objects.filter(volunteer=user, status='CREDITED')
        reward_points = tx_qs.aggregate(total=Sum('total_points'))['total']
        if reward_points is None:
            reward_points = completed_deliveries * 25

        vol_profile = getattr(user, 'volunteer_profile', None)
        trust_score = vol_profile.trust_score if vol_profile else min(100, 80 + completed_deliveries * 2)
        current_delivery = volunteer_deliveries.exclude(
            status__in=['DELIVERED', 'COLLECTED', 'CANCELLED', 'REJECTED']
        ).order_by('assigned_at').first()

        # Priority donations count & top recommendations preview
        open_res = Reservation.objects.filter(
            donation__status__in=['RESERVED', 'ASSIGNED'],
            donation__delivery_method='VOLUNTEER_DELIVERY',
            transport_mode='VOLUNTEER',
            donation__pickup_deadline__gt=timezone.now(),
        ).filter(
            donation__delivery__isnull=True
        ).select_related('donation', 'ngo', 'ngo__ngo_profile')[:6]

        recommended_preview = []
        for res in open_res:
            bd = compute_priority_breakdown(res.donation, recipient_user=res.ngo)
            if bd['eligible']:
                res.priority_score = bd['priority_score']
                res.distance_km = haversine_km(user.latitude, user.longitude, res.donation.get_latitude, res.donation.get_longitude) if (user.latitude and user.longitude) else bd['distance_km']
                res.expected_points = preview_expected_reward(res.donation)['base_points']
                recommended_preview.append(res)
        recommended_preview.sort(key=lambda r: r.priority_score, reverse=True)

        context = {
            'completed_deliveries': completed_deliveries,
            'active_deliveries': active_deliveries,
            'reward_points': reward_points,
            'trust_score': trust_score,
            'current_delivery': current_delivery,
            'recommended_preview': recommended_preview[:3],
            'priority_tasks_count': len(recommended_preview),
        }
        return render(request, 'dashboard/volunteer_home.html', context)

    # Fallback for Admin role logged in without is_staff
    total_donations = Donation.objects.count()
    delivered_count = Donation.objects.filter(status='DELIVERED').count()
    context = {
        'total_donations': total_donations,
        'people_fed': delivered_count * 15,
        'co2_reduced': round(delivered_count * 2.5, 1),
    }
    return render(request, 'dashboard/home.html', context)


@login_required
def admin_home(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    total_users = CustomUser.objects.count()
    live_deliveries = Delivery.objects.filter(status__in=['ASSIGNED', 'IN_TRANSIT']).count()
    total_rescues = Delivery.objects.filter(status='DELIVERED').count()

    # Calculate real AI efficiency: percentage of donations that got a freshness score
    total_scored = Donation.objects.exclude(freshness_score__isnull=True).count()
    total_all = Donation.objects.count()
    ai_efficiency = round((total_scored / total_all * 100), 1) if total_all else 0.0

    context = {
        'total_users': total_users,
        'live_deliveries': live_deliveries,
        'total_rescues': total_rescues,
        'ai_efficiency': ai_efficiency,
    }
    return render(request, 'dashboard/admin_home.html', context)


@login_required
def admin_users(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from django.db.models import Q
    users = CustomUser.objects.exclude(is_superuser=True).select_related(
        'donor_profile', 'ngo_profile', 'volunteer_profile'
    ).order_by('-date_joined')
    donors = users.filter(role='DONOR')
    ngos = users.filter(role='NGO')
    volunteers = users.filter(role='VOLUNTEER')
    admins = CustomUser.objects.filter(
        Q(role='ADMIN') | Q(is_superuser=True) | Q(is_staff=True)
    ).distinct().order_by('-date_joined')

    import json
    users_map_data = []
    for u in users:
        lat = u.latitude
        lng = u.longitude
        if not lat or not lng:
            addr = (u.address or '').lower()
            if 'thiruvallur' in addr or 'tiruvallur' in addr:
                lat, lng = 13.1433, 79.9079
            elif 'saveetha' in addr or 'thandalam' in addr:
                lat, lng = 13.0280, 80.0163
            elif 'sriperumbudur' in addr:
                lat, lng = 12.9675, 79.9439
            elif 'mannur' in addr:
                lat, lng = 13.0199, 79.9880
            elif 'chennai' in addr or 'madras' in addr or 'mgr nagar' in addr:
                lat, lng = 13.0827, 80.2707
            else:
                if u.role == 'DONOR':
                    lat, lng = 13.0827, 80.2707
                elif u.role == 'NGO':
                    lat, lng = 13.0500, 80.2300
                elif u.role == 'VOLUNTEER':
                    lat, lng = 13.0289, 80.0191
                else:
                    lat, lng = 13.0827, 80.2707

        details = ""
        org_name = ""
        if u.role == 'DONOR' and hasattr(u, 'donor_profile'):
            org_name = u.donor_profile.organization_name or u.username
            details = f"Org: {org_name} | Type: {u.donor_profile.donor_type} | FSL: {u.donor_profile.food_safety_license or 'Verified'}"
        elif u.role == 'NGO' and hasattr(u, 'ngo_profile'):
            org_name = u.ngo_profile.organization_name or u.username
            recipient_cat = u.ngo_profile.get_recipient_type_display()
            details = f"Category: {recipient_cat} | Reg: {u.ngo_profile.registration_number or 'N/A'} | Beneficiaries: {u.ngo_profile.num_beneficiaries} | Verified: {'Yes' if u.ngo_profile.is_verified else 'Pending'}"
        elif u.role == 'VOLUNTEER' and hasattr(u, 'volunteer_profile'):
            details = f"Vehicle: {u.volunteer_profile.vehicle_type or 'Bike'} | Trust: {u.volunteer_profile.trust_score}% | Deliveries: {u.volunteer_profile.successful_deliveries}"

        recipient_type = ''
        recipient_category = ''
        is_org_verified = False
        if u.role == 'NGO' and hasattr(u, 'ngo_profile'):
            recipient_type = u.ngo_profile.recipient_type
            recipient_category = u.ngo_profile.get_recipient_type_display()
            is_org_verified = u.ngo_profile.is_verified

        users_map_data.append({
            'id': u.id,
            'username': u.username,
            'org_name': org_name,
            'email': u.email,
            'phone': u.phone_number or 'Not provided',
            'role': u.role,
            'recipient_type': recipient_type,
            'recipient_category': recipient_category,
            'is_org_verified': is_org_verified,
            'address': u.address or 'Address not specified',
            'lat': float(lat),
            'lng': float(lng),
            'is_active': u.is_active,
            'details': details,
            'date_joined': u.date_joined.strftime('%b %d, %Y'),
        })

    active_tab = request.GET.get('tab', 'donors')
    if active_tab not in ('donors', 'ngos', 'volunteers', 'admins', 'city-map'):
        active_tab = 'donors'

    from django.conf import settings
    allowed_admin_emails = sorted(getattr(settings, 'ALLOWED_ADMIN_EMAILS', []))

    context = {
        'donors': donors,
        'ngos': ngos,
        'volunteers': volunteers,
        'admins': admins,
        'users_map_json': json.dumps(users_map_data),
        'active_tab': active_tab,
        'allowed_admin_emails': allowed_admin_emails,
        'admin_allowlist_configured': bool(allowed_admin_emails),
    }
    return render(request, 'dashboard/admin_users.html', context)


@login_required
def admin_user_action(request, user_id, action):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from django.urls import reverse
    target_user = get_object_or_404(CustomUser, id=user_id)
    role_to_tab = {'DONOR': 'donors', 'NGO': 'ngos', 'VOLUNTEER': 'volunteers', 'ADMIN': 'admins'}
    tab = request.POST.get('tab') or role_to_tab.get(target_user.role, 'donors')
    if tab not in ('donors', 'ngos', 'volunteers', 'admins', 'city-map'):
        tab = 'donors'

    if action == 'approve':
        target_user.is_active = True
        target_user.save()
        if hasattr(target_user, 'ngo_profile'):
            target_user.ngo_profile.is_verified = True
            target_user.ngo_profile.save()
        elif hasattr(target_user, 'donor_profile'):
            target_user.donor_profile.is_verified = True
            target_user.donor_profile.save()
        elif hasattr(target_user, 'volunteer_profile'):
            target_user.volunteer_profile.is_verified = True
            target_user.volunteer_profile.save()
        messages.success(request, f"User {target_user.username} approved and verified.")
    elif action == 'verify':
        from notifications.models import Notification
        role_unlock_msg = {
            'DONOR': "You can now create, edit, and manage food donations, approve self-collection requests, and complete deliveries.",
            'NGO': "You can now update food requirements, request or self-collect available donations, and confirm collections via QR verification.",
            'VOLUNTEER': "You can now accept priority delivery tasks, confirm food pickups, start deliveries, and earn reward points.",
        }
        if hasattr(target_user, 'ngo_profile'):
            target_user.ngo_profile.is_verified = True
            target_user.ngo_profile.save()
            messages.success(request, f"Food Recipient '{target_user.username}' successfully verified.")
        elif hasattr(target_user, 'donor_profile'):
            target_user.donor_profile.is_verified = True
            target_user.donor_profile.save()
            messages.success(request, f"Donor '{target_user.username}' successfully verified.")
        elif hasattr(target_user, 'volunteer_profile'):
            target_user.volunteer_profile.is_verified = True
            target_user.volunteer_profile.save()
            messages.success(request, f"Volunteer '{target_user.username}' successfully verified.")
        role_label = target_user.get_role_display()
        Notification.objects.create(
            user=target_user,
            title=f"[VERIFIED • {role_label.upper()}] Account Approved by Admin",
            message=f"Your {role_label} account has been verified by a System Admin. {role_unlock_msg.get(target_user.role, 'You now have full access to all workflows.')}"
        )
    elif action == 'unverify':
        from notifications.models import Notification
        role_lock_msg = {
            'DONOR': "Creating, editing, or cancelling donations and approving self-collections are paused until re-verified.",
            'NGO': "Requesting food, self-collecting donations, and updating requirements are paused until re-verified.",
            'VOLUNTEER': "Accepting delivery tasks, confirming pickups, and starting deliveries are paused until re-verified.",
        }
        if hasattr(target_user, 'ngo_profile'):
            target_user.ngo_profile.is_verified = False
            target_user.ngo_profile.save()
            messages.warning(request, f"Food Recipient '{target_user.username}' marked as unverified.")
        elif hasattr(target_user, 'donor_profile'):
            target_user.donor_profile.is_verified = False
            target_user.donor_profile.save()
            messages.warning(request, f"Donor '{target_user.username}' marked as unverified.")
        elif hasattr(target_user, 'volunteer_profile'):
            target_user.volunteer_profile.is_verified = False
            target_user.volunteer_profile.save()
            messages.warning(request, f"Volunteer '{target_user.username}' marked as unverified.")
        role_label = target_user.get_role_display()
        Notification.objects.create(
            user=target_user,
            title=f"[UNVERIFIED • {role_label.upper()}] Verification Revoked (View-Only Mode)",
            message=f"A System Admin has removed verification from your {role_label} account. You can still log in and view pages, but {role_lock_msg.get(target_user.role, 'starting or controlling actions is paused.')} Click Reply to contact an Admin if you have questions."
        )
    elif action == 'request_info':
        from notifications.models import Notification
        if request.method == 'POST':
            note = (request.POST.get('note') or '').strip()
            if not note:
                messages.error(request, "Please specify what profile information is missing.")
            else:
                role_label = target_user.get_role_display()
                Notification.objects.create(
                    user=target_user,
                    title=f"[ACTION REQUIRED • {role_label.upper()}] Missing Profile Information",
                    message=f"Admin Review: Please update your {role_label} profile before verification. Missing / Required: {note} | Open My Profile to complete it and click Reply if you have questions."
                )
                messages.info(request, f"Missing information request sent to '{target_user.username}'.")
        else:
            messages.error(request, "Request info action requires POST.")
    elif action == 'make_admin':
        messages.error(request, "Direct role promotion is disabled for security. Use '+ Add Admin' with an allowlisted email.")
    elif action == 'suspend':
        if target_user.id == request.user.id or target_user.role == 'ADMIN' or target_user.is_superuser:
            messages.error(request, "Admin accounts cannot be suspended from the user table.")
        else:
            target_user.is_active = False
            target_user.save()
            messages.warning(request, f"User {target_user.username} suspended.")
    elif action == 'delete':
        if request.method == 'POST':
            if target_user.id == request.user.id or target_user.role == 'ADMIN' or target_user.is_superuser:
                messages.error(request, "Admin accounts cannot be deleted from the user table.")
            else:
                username = target_user.username
                target_user.delete()
                messages.error(request, f"User {username} deleted.")
        else:
            messages.error(request, "Delete requires POST.")

    return redirect(f"{reverse('admin_users')}?tab={tab}")


@login_required
def admin_add_admin(request):
    """Create a new active System Admin user directly from the FoodBridge AI Admin Dashboard."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from django.conf import settings
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError
    from django.urls import reverse

    if request.method == 'POST':
        allowed_emails = getattr(settings, 'ALLOWED_ADMIN_EMAILS', [])
        if not allowed_emails:
            messages.error(
                request,
                "Admin creation is locked. Set ALLOWED_ADMIN_EMAILS in your environment variables with your approved team emails first."
            )
            return redirect(f"{reverse('admin_users')}?tab=admins")

        username = (request.POST.get('username') or '').strip()
        email = (request.POST.get('email') or '').strip().lower()
        confirm_email = (request.POST.get('confirm_email') or '').strip().lower()
        full_name = (request.POST.get('full_name') or '').strip()
        password = request.POST.get('password') or ''

        if not username or not email or not password:
            messages.error(request, "Username, email, and password are required to create an Admin.")
            return redirect(f"{reverse('admin_users')}?tab=admins")

        if confirm_email != email:
            messages.error(request, "Confirmation email does not match the email address entered.")
            return redirect(f"{reverse('admin_users')}?tab=admins")

        if email not in allowed_emails:
            messages.error(
                request,
                f"Access denied: '{email}' is not in ALLOWED_ADMIN_EMAILS. Only pre-approved team emails can be added as Admins."
            )
            return redirect(f"{reverse('admin_users')}?tab=admins")

        CustomUser.objects.filter(is_active=False, username__iexact=username).delete()
        CustomUser.objects.filter(is_active=False, email__iexact=email).delete()

        if CustomUser.objects.filter(username__iexact=username).exists():
            messages.error(request, f"Username '{username}' is already in use.")
            return redirect(f"{reverse('admin_users')}?tab=admins")
        if CustomUser.objects.filter(email__iexact=email).exists():
            messages.error(request, f"Email '{email}' is already registered.")
            return redirect(f"{reverse('admin_users')}?tab=admins")

        try:
            validate_password(password)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(f"{reverse('admin_users')}?tab=admins")

        parts = full_name.split(None, 1)
        first_name = parts[0] if parts else ''
        last_name = parts[1] if len(parts) > 1 else ''

        new_admin = CustomUser.objects.create_superuser(
            username=username,
            email=email,
            password=password,
            role='ADMIN',
            first_name=first_name,
            last_name=last_name,
            is_active=True,
        )
        messages.success(request, f"Admin '{new_admin.username}' ({new_admin.email}) added! They can sign in with Username/Email or Continue with Google.")

    return redirect(f"{reverse('admin_users')}?tab=admins")


@login_required
def admin_message_admin(request, user_id):
    """Send an in-app notification message from one Admin to another Admin."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from django.urls import reverse
    from notifications.models import Notification

    if request.method == 'POST':
        target_admin = get_object_or_404(CustomUser, id=user_id, role='ADMIN')
        msg_text = (request.POST.get('message') or '').strip()
        if not msg_text:
            messages.error(request, "Message cannot be empty.")
        else:
            sender_name = request.user.get_full_name() or request.user.username
            Notification.objects.create(
                user=target_admin,
                title=f"Message from Admin {sender_name}",
                message=msg_text,
            )
            messages.success(request, f"Message sent to {target_admin.get_full_name() or target_admin.username}.")

    return redirect(reverse('admin_users'))


@login_required
def admin_deliveries(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    active_deliveries = Delivery.objects.filter(
        status__in=['ASSIGNED', 'ACCEPTED', 'PICKUP_STARTED', 'FOOD_COLLECTED', 'OUT_FOR_DELIVERY', 'IN_TRANSIT', 'PICKED_UP'],
        volunteer__isnull=False
    ).select_related(
        'volunteer', 'volunteer__volunteer_profile',
        'donation', 'donation__donor', 'donation__donor__donor_profile',
        'donation__reservation', 'donation__reservation__ngo', 'donation__reservation__ngo__ngo_profile'
    ).order_by('-assigned_at')

    completed_deliveries = Delivery.objects.filter(
        status__in=['DELIVERED', 'COLLECTED']
    ).select_related(
        'volunteer',
        'donation', 'donation__donor',
        'donation__reservation', 'donation__reservation__ngo'
    ).order_by('-delivered_at')

    # Comprehensive Delivery Management records across all delivery methods
    tab = request.GET.get('tab', 'all')
    all_donations_qs = Donation.objects.select_related(
        'donor', 'donor__donor_profile',
        'reservation', 'reservation__ngo', 'reservation__ngo__ngo_profile',
        'delivery', 'delivery__volunteer'
    ).order_by('-created_at')

    if tab == 'donor_self':
        filtered_donations = all_donations_qs.filter(delivery_method='DONOR_SELF_TRANSPORT')
    elif tab == 'volunteer':
        filtered_donations = all_donations_qs.filter(delivery_method='VOLUNTEER_DELIVERY')
    elif tab == 'self_collect':
        filtered_donations = all_donations_qs.filter(delivery_method='RECIPIENT_SELF_COLLECTION')
    elif tab == 'pending':
        filtered_donations = all_donations_qs.filter(status__in=['PENDING_APPROVAL', 'AVAILABLE', 'RESERVED', 'AWAITING_ACCEPTANCE'])
    elif tab == 'in_progress':
        filtered_donations = all_donations_qs.filter(status__in=['ASSIGNED', 'APPROVED', 'PICKUP_STARTED', 'FOOD_COLLECTED', 'PICKED_UP', 'OUT_FOR_DELIVERY', 'IN_TRANSIT'])
    elif tab == 'completed':
        filtered_donations = all_donations_qs.filter(status__in=['DELIVERED', 'COLLECTED'])
    elif tab == 'failed':
        filtered_donations = all_donations_qs.filter(status__in=['CANCELLED', 'REJECTED', 'FAILED', 'EXPIRED'])
    else:
        filtered_donations = all_donations_qs

    import json
    tracking_data = []
    for d in active_deliveries:
        vol_lat = d.volunteer.latitude if d.volunteer and d.volunteer.latitude else 13.0289
        vol_lng = d.volunteer.longitude if d.volunteer and d.volunteer.longitude else 80.0191

        donor_lat = d.donation.get_latitude
        donor_lng = d.donation.get_longitude

        ngo_user = getattr(getattr(d.donation, 'reservation', None), 'ngo', None)
        ngo_lat = (ngo_user.latitude if ngo_user and ngo_user.latitude else 13.0500)
        ngo_lng = (ngo_user.longitude if ngo_user and ngo_user.longitude else 80.2300)

        vol_profile = getattr(d.volunteer, 'volunteer_profile', None)
        donor_profile = getattr(d.donation.donor, 'donor_profile', None)
        ngo_profile = getattr(ngo_user, 'ngo_profile', None) if ngo_user else None

        tracking_data.append({
            'delivery_id': d.id,
            'food_name': d.donation.food_name,
            'quantity': d.donation.quantity,
            'status': d.status,
            'status_display': d.get_status_display(),
            'assigned_at': d.assigned_at.strftime('%b %d, %H:%M') if d.assigned_at else 'Recent',
            'volunteer': {
                'username': d.volunteer.username if d.volunteer else 'Direct Transport',
                'phone': d.volunteer.phone_number or 'N/A' if d.volunteer else 'N/A',
                'lat': float(vol_lat),
                'lng': float(vol_lng),
                'vehicle': getattr(vol_profile, 'vehicle_type', 'Bike') or 'Bike',
                'trust_score': getattr(vol_profile, 'trust_score', 100),
            },
            'donor': {
                'username': d.donation.donor.username,
                'org': getattr(donor_profile, 'organization_name', '') or d.donation.donor.username,
                'pickup_location': d.donation.pickup_location or 'Pickup Address',
                'phone': d.donation.donor.phone_number or 'N/A',
                'lat': float(donor_lat),
                'lng': float(donor_lng),
            },
            'ngo': {
                'username': ngo_user.username if ngo_user else 'Recipient Center',
                'org': getattr(ngo_profile, 'organization_name', '') if ngo_profile else (ngo_user.username if ngo_user else 'Recipient Center'),
                'address': ngo_user.address if ngo_user and ngo_user.address else 'Recipient Dropoff Center',
                'phone': ngo_user.phone_number if ngo_user and ngo_user.phone_number else 'N/A',
                'lat': float(ngo_lat),
                'lng': float(ngo_lng),
            }
        })

    context = {
        'deliveries': active_deliveries,
        'completed_deliveries': completed_deliveries,
        'managed_donations': filtered_donations,
        'active_tab': tab,
        'tracking_json': json.dumps(tracking_data),
    }
    return render(request, 'dashboard/admin_deliveries.html', context)


@login_required
def admin_donation_action(request, donation_id, action):
    """Admin Approve or Reject donation (enforces food safety eligibility)."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id)
    if request.method == 'POST':
        from notifications.models import Notification
        from ai_module.priority import is_food_safe_eligible, recalculate_donation_priority

        if action == 'approve':
            if not is_food_safe_eligible(donation):
                donation.status = 'EXPIRED'
                donation.save(update_fields=['status'])
                messages.error(request, f"Food safety gate blocked approval: '{donation.food_name}' has passed its safe consumption deadline.")
                return redirect('admin_deliveries')

            donation.status = 'AVAILABLE'
            donation.save()
            recalculate_donation_priority(donation, save=True)
            Notification.objects.create(
                user=donation.donor,
                title=f"Donation Approved ({donation.donation_code})",
                message=f"Your donation '{donation.food_name}' has been approved by Admin and is now AVAILABLE to Food Recipients."
            )
            messages.success(request, f"Donation '{donation.food_name}' ({donation.donation_code}) approved and set to AVAILABLE.")

        elif action == 'reject':
            if donation.status in ('DELIVERED', 'COLLECTED'):
                messages.error(request, "Cannot reject an already delivered or collected donation.")
                return redirect('admin_deliveries')

            donation.status = 'REJECTED'
            donation.save()
            if hasattr(donation, 'delivery'):
                donation.delivery.status = 'REJECTED'
                donation.delivery.save()
            if hasattr(donation, 'reservation'):
                donation.reservation.status = 'REJECTED'
                donation.reservation.save()
            Notification.objects.create(
                user=donation.donor,
                title=f"Donation Rejected ({donation.donation_code})",
                message=f"Your donation '{donation.food_name}' was rejected by Administrator."
            )
            messages.warning(request, f"Donation '{donation.food_name}' ({donation.donation_code}) marked as REJECTED.")

    return redirect('admin_deliveries')


@login_required
def admin_priority_monitor(request):
    """Admin Priority Monitoring: highest-priority donations, critical requirements, approaching safety deadlines, unassigned & failed deliveries."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from ngo.models import FoodRequest
    now = timezone.now()
    soon_cutoff = now + timedelta(hours=3)

    highest_priority_donations = Donation.objects.filter(
        status__in=['AVAILABLE', 'RESERVED', 'ASSIGNED'],
        pickup_deadline__gt=now
    ).select_related('donor', 'reservation', 'reservation__ngo').order_by('-priority_score', 'pickup_deadline')[:15]

    critical_requirements = FoodRequest.objects.filter(
        is_active=True,
        urgency__in=['CRITICAL', 'HIGH']
    ).exclude(status='FULFILLED').select_related('recipient', 'recipient__ngo_profile').order_by('required_by')

    approaching_deadlines = Donation.objects.filter(
        pickup_deadline__gt=now,
        pickup_deadline__lte=soon_cutoff
    ).exclude(status__in=['DELIVERED', 'COLLECTED', 'CANCELLED', 'REJECTED', 'EXPIRED']).order_by('pickup_deadline')

    unassigned_volunteer_tasks = Reservation.objects.filter(
        transport_mode='VOLUNTEER',
        donation__delivery_method='VOLUNTEER_DELIVERY',
        donation__status='RESERVED',
        donation__pickup_deadline__gt=now,
    ).filter(
        donation__delivery__isnull=True
    ).select_related('donation', 'donation__donor', 'ngo')

    failed_or_at_risk_deliveries = Delivery.objects.filter(
        status__in=['DELIVERY_AT_RISK', 'ADMIN_INTERVENTION_REQUIRED', 'FAILED', 'REASSIGNMENT_IN_PROGRESS', 'AWAITING_ACCEPTANCE']
    ).select_related('donation', 'volunteer', 'donation__reservation', 'donation__reservation__ngo').order_by('-assigned_at')

    return render(request, 'dashboard/admin_priority.html', {
        'highest_priority_donations': highest_priority_donations,
        'critical_requirements': critical_requirements,
        'approaching_deadlines': approaching_deadlines,
        'unassigned_volunteer_tasks': unassigned_volunteer_tasks,
        'failed_or_at_risk_deliveries': failed_or_at_risk_deliveries,
    })


@login_required
def admin_reward_management(request):
    """Admin Reward Management: transactions, verified deliveries, issued points, duplicate/suspicious attempt audit logs."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from django.db.models import Sum
    from volunteer.models import VolunteerRewardTransaction, RewardAuditLog

    transactions = VolunteerRewardTransaction.objects.select_related(
        'volunteer', 'delivery', 'delivery__donation'
    ).order_by('-created_at')

    total_points_issued = transactions.filter(status='CREDITED').aggregate(total=Sum('total_points'))['total'] or 0
    verified_deliveries_count = Delivery.objects.filter(status='DELIVERED', qr_verified_delivery=True).count()
    suspicious_logs = RewardAuditLog.objects.filter(
        event_type__in=['DUPLICATE_BLOCKED', 'SUSPICIOUS_ATTEMPT']
    ).select_related('volunteer', 'delivery', 'delivery__donation').order_by('-created_at')
    all_audit_logs = RewardAuditLog.objects.select_related('volunteer', 'delivery').order_by('-created_at')[:30]

    return render(request, 'dashboard/admin_rewards.html', {
        'transactions': transactions,
        'total_points_issued': total_points_issued,
        'verified_deliveries_count': verified_deliveries_count,
        'suspicious_logs': suspicious_logs,
        'all_audit_logs': all_audit_logs,
    })


@login_required
def admin_reward_action(request, tx_id):
    """Securely review, adjust, or revoke a volunteer reward transaction with mandatory audit log."""
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    from volunteer.models import VolunteerRewardTransaction, RewardAuditLog
    tx = get_object_or_404(VolunteerRewardTransaction, id=tx_id)

    if request.method == 'POST':
        action_type = request.POST.get('action_type')
        reason = request.POST.get('reason', 'Admin review').strip() or 'Admin review'
        if action_type == 'revoke':
            tx.status = 'REVOKED'
            tx.notes = f"{tx.notes} | Revoked by {request.user.username}: {reason}"
            tx.save()
            RewardAuditLog.objects.create(
                volunteer=tx.volunteer,
                delivery=tx.delivery,
                event_type='ADMIN_ADJUSTMENT',
                points_involved=-tx.total_points,
                detail=f"Admin {request.user.username} revoked reward #{tx.id} (-{tx.total_points} pts). Reason: {reason}"
            )
            messages.warning(request, f"Reward transaction #{tx.id} revoked and logged.")
        elif action_type == 'restore':
            tx.status = 'CREDITED'
            tx.notes = f"{tx.notes} | Restored by {request.user.username}: {reason}"
            tx.save()
            RewardAuditLog.objects.create(
                volunteer=tx.volunteer,
                delivery=tx.delivery,
                event_type='ADMIN_ADJUSTMENT',
                points_involved=tx.total_points,
                detail=f"Admin {request.user.username} restored reward #{tx.id} (+{tx.total_points} pts). Reason: {reason}"
            )
            messages.success(request, f"Reward transaction #{tx.id} restored and logged.")

    return redirect('admin_reward_management')


@login_required
def admin_analytics(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    delivered_count = Donation.objects.filter(status='DELIVERED').count()
    meals_served = delivered_count * 15
    waste_reduced = delivered_count * 5     # kg
    co2_savings = delivered_count * 2.5     # kg

    # Average time from donation creation to pickup (in minutes)
    delivered = Donation.objects.filter(status='DELIVERED').select_related('delivery')
    total_time_mins = 0
    count = 0
    for d in delivered:
        if hasattr(d, 'delivery') and d.delivery.picked_up_at:
            diff = (d.delivery.picked_up_at - d.created_at).total_seconds() / 60
            if diff > 0:
                total_time_mins += diff
                count += 1

    avg_pickup_time = round(total_time_mins / count) if count > 0 else 45

    # Real AI accuracy: % of donations that received a freshness prediction
    total_all = Donation.objects.count()
    total_scored = Donation.objects.exclude(freshness_score__isnull=True).count()
    ai_accuracy = round((total_scored / total_all * 100), 1) if total_all else 0.0

    context = {
        'meals_served': meals_served,
        'waste_reduced': waste_reduced,
        'co2_savings': round(co2_savings, 1),
        'avg_pickup_time': avg_pickup_time,
        'ai_accuracy': ai_accuracy,
    }
    return render(request, 'dashboard/admin_analytics.html', context)


@login_required
def donor_self_deliver_action(request, donation_id):
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')
        
    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    if request.method == 'POST':
        vehicle_info = request.POST.get('vehicle_info', 'Personal Vehicle').strip() or 'Personal Vehicle'
        vehicle_reg = request.POST.get('vehicle_registration', '').strip()
        departure_str = request.POST.get('estimated_departure')
        arrival_str = request.POST.get('estimated_arrival')
        contact_name = request.POST.get('contact_name', request.user.username).strip()
        contact_phone = request.POST.get('contact_phone', request.user.phone_number or '').strip()
        notes = request.POST.get('driver_notes', '').strip()

        from django.utils.dateparse import parse_datetime
        from datetime import timedelta
        est_departure = parse_datetime(departure_str) if departure_str else timezone.now()
        est_arrival = parse_datetime(arrival_str) if arrival_str else (timezone.now() + timedelta(hours=1))

        if est_departure and timezone.is_naive(est_departure):
            est_departure = timezone.make_aware(est_departure)
        if est_arrival and timezone.is_naive(est_arrival):
            est_arrival = timezone.make_aware(est_arrival)

        # Get or create delivery for this donation
        delivery = getattr(donation, 'delivery', None)
        if not delivery:
            delivery = Delivery.objects.create(
                donation=donation,
                status='DONOR_SELF_DELIVERY',
                transport_type='DONOR',
                current_recovery_level=2
            )

        from volunteer.recovery_engine import assign_donor_self_delivery
        assign_donor_self_delivery(
            delivery=delivery,
            vehicle_info=vehicle_info,
            vehicle_reg=vehicle_reg,
            est_departure=est_departure,
            est_arrival=est_arrival,
            contact_name=contact_name,
            contact_phone=contact_phone,
            driver_notes=notes,
        )
        messages.success(request, f"🚗 Donor Self-Delivery scheduled for '{donation.food_name}'! Food recipient has been notified.")
    return redirect('dashboard_home')


@login_required
def recipient_self_deliver_action(request, reservation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')
        
    reservation = get_object_or_404(Reservation, id=reservation_id, ngo=request.user)
    donation = reservation.donation

    if request.method == 'POST':
        vehicle_info = request.POST.get('vehicle_info', 'Organisation Van').strip() or 'Organisation Van'
        vehicle_reg = request.POST.get('vehicle_registration', '').strip()
        departure_str = request.POST.get('estimated_departure')
        arrival_str = request.POST.get('estimated_arrival')
        contact_name = request.POST.get('contact_name', request.user.username).strip()
        contact_phone = request.POST.get('contact_phone', request.user.phone_number or '').strip()
        notes = request.POST.get('driver_notes', '').strip()

        from django.utils.dateparse import parse_datetime
        from datetime import timedelta
        est_departure = parse_datetime(departure_str) if departure_str else timezone.now()
        est_arrival = parse_datetime(arrival_str) if arrival_str else (timezone.now() + timedelta(hours=1))

        if est_departure and timezone.is_naive(est_departure):
            est_departure = timezone.make_aware(est_departure)
        if est_arrival and timezone.is_naive(est_arrival):
            est_arrival = timezone.make_aware(est_arrival)

        delivery = getattr(donation, 'delivery', None)
        if not delivery:
            delivery = Delivery.objects.create(
                donation=donation,
                status='FOOD_RECIPIENT_SELF_DELIVERY',
                transport_type='RECIPIENT',
                current_recovery_level=3
            )

        from volunteer.recovery_engine import assign_recipient_self_delivery
        assign_recipient_self_delivery(
            delivery=delivery,
            vehicle_info=vehicle_info,
            vehicle_reg=vehicle_reg,
            est_departure=est_departure,
            est_arrival=est_arrival,
            contact_name=contact_name,
            contact_phone=contact_phone,
            driver_notes=notes,
        )
        messages.success(request, f"🚚 Recipient-owned transport registered for '{donation.food_name}'. Donor has been notified of your pickup schedule.")
    return redirect('ngo_reservations')


@login_required
def admin_recovery_monitor(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')
        
    from volunteer.recovery_engine import check_all_pending_rescue_timers
    check_all_pending_rescue_timers()

    from volunteer.models import Delivery, DeliveryRecoveryLog, DeliveryRescueConfig
    config = DeliveryRescueConfig.get_config()

    # Deliveries at risk / awaiting / reassigning
    at_risk_deliveries = Delivery.objects.filter(
        status__in=['DELIVERY_AT_RISK', 'AWAITING_ACCEPTANCE', 'REASSIGNMENT_IN_PROGRESS', 'ADMIN_INTERVENTION_REQUIRED']
    ).select_related('donation', 'donation__donor', 'volunteer', 'donation__reservation', 'donation__reservation__ngo').order_by('-assigned_at')

    # Unassigned deliveries
    unassigned_deliveries = Delivery.objects.filter(
        volunteer__isnull=True
    ).exclude(status__in=['DELIVERED', 'CANCELLED']).select_related('donation', 'donation__donor')

    # Emergency intervention required
    emergency_deliveries = Delivery.objects.filter(
        status='ADMIN_INTERVENTION_REQUIRED'
    ).select_related('donation', 'donation__donor', 'donation__reservation')

    # Available registered volunteers for manual reassignment
    available_volunteers = CustomUser.objects.filter(
        role='VOLUNTEER', is_active=True
    ).select_related('volunteer_profile')

    # Recent recovery logs
    recovery_logs = DeliveryRecoveryLog.objects.select_related('delivery', 'volunteer', 'delivery__donation').order_by('-timestamp')[:35]

    context = {
        'config': config,
        'at_risk_deliveries': at_risk_deliveries,
        'unassigned_deliveries': unassigned_deliveries,
        'emergency_deliveries': emergency_deliveries,
        'available_volunteers': available_volunteers,
        'recovery_logs': recovery_logs,
    }
    return render(request, 'dashboard/admin_recovery_monitor.html', context)


@login_required
def admin_delivery_override(request, delivery_id):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id)
    if request.method == 'POST':
        action_type = request.POST.get('action_type', 'REASSIGN_VOLUNTEER')
        notes = request.POST.get('admin_notes', 'Admin manual override').strip()

        from django.db import transaction
        with transaction.atomic():
            if action_type == 'REASSIGN_VOLUNTEER':
                volunteer_id = request.POST.get('volunteer_id')
                vol = get_object_or_404(CustomUser, id=volunteer_id, role='VOLUNTEER')
                from volunteer.recovery_engine import assign_candidate_with_timer
                assign_candidate_with_timer(delivery, vol, reason=f"Admin Manual Override: {notes}")
                messages.success(request, f"Delivery #{delivery.id} manually reassigned to {vol.username}.")

            elif action_type == 'RESOLVE_DONOR':
                delivery.status = 'DONOR_SELF_DELIVERY'
                delivery.transport_type = 'DONOR'
                delivery.current_recovery_level = 2
                delivery.acceptance_deadline = None
                delivery.save()
                messages.success(request, f"Delivery #{delivery.id} set to Donor Self-Delivery.")

            elif action_type == 'RESOLVE_RECIPIENT':
                delivery.status = 'FOOD_RECIPIENT_SELF_DELIVERY'
                delivery.transport_type = 'RECIPIENT'
                delivery.current_recovery_level = 3
                delivery.acceptance_deadline = None
                delivery.save()
                messages.success(request, f"Delivery #{delivery.id} set to Recipient Self-Delivery.")

            elif action_type == 'MARK_DELIVERED':
                delivery.status = 'DELIVERED'
                delivery.delivered_at = timezone.now()
                delivery.save()
                delivery.donation.status = 'DELIVERED'
                delivery.donation.save()
                messages.success(request, f"Delivery #{delivery.id} manually marked as DELIVERED.")

            from volunteer.models import DeliveryRecoveryLog
            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='ADMIN_OVERRIDE',
                level=5,
                notes=f"Admin action: {action_type}. Notes: {notes}"
            )

    return redirect('admin_recovery_monitor')


@login_required
def admin_update_rescue_config(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    if request.method == 'POST':
        from volunteer.models import DeliveryRescueConfig
        config = DeliveryRescueConfig.get_config()
        try:
            config.response_timeout_seconds = int(request.POST.get('response_timeout_seconds', 300))
            config.max_reassignment_attempts = int(request.POST.get('max_reassignment_attempts', 3))
            config.save()
            messages.success(request, "Delivery rescue timer configuration updated successfully.")
        except Exception as e:
            messages.error(request, f"Failed to update config: {e}")

    return redirect('admin_recovery_monitor')
