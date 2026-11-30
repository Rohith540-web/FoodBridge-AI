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
        volunteer_deliveries = Delivery.objects.filter(volunteer=user)
        completed_deliveries = volunteer_deliveries.filter(status='DELIVERED').count()
        active_deliveries = volunteer_deliveries.exclude(status='DELIVERED').count()
        reward_points = completed_deliveries * 50
        trust_score = min(100, 80 + completed_deliveries * 2)
        current_delivery = volunteer_deliveries.exclude(
            status='DELIVERED'
        ).order_by('assigned_at').first()

        context = {
            'completed_deliveries': completed_deliveries,
            'active_deliveries': active_deliveries,
            'reward_points': reward_points,
            'trust_score': trust_score,
            'current_delivery': current_delivery,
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

    users = CustomUser.objects.exclude(is_superuser=True).select_related(
        'donor_profile', 'ngo_profile', 'volunteer_profile'
    ).order_by('-date_joined')
    donors = users.filter(role='DONOR')
    ngos = users.filter(role='NGO')
    volunteers = users.filter(role='VOLUNTEER')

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

    context = {
        'donors': donors,
        'ngos': ngos,
        'volunteers': volunteers,
        'users_map_json': json.dumps(users_map_data),
    }
    return render(request, 'dashboard/admin_users.html', context)


@login_required
def admin_user_action(request, user_id, action):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    target_user = get_object_or_404(CustomUser, id=user_id)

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
        if hasattr(target_user, 'ngo_profile'):
            target_user.ngo_profile.is_verified = True
            target_user.ngo_profile.save()
            messages.success(request, f"Organisation '{target_user.username}' successfully verified.")
        elif hasattr(target_user, 'donor_profile'):
            target_user.donor_profile.is_verified = True
            target_user.donor_profile.save()
            messages.success(request, f"Donor '{target_user.username}' successfully verified.")
        elif hasattr(target_user, 'volunteer_profile'):
            target_user.volunteer_profile.is_verified = True
            target_user.volunteer_profile.save()
            messages.success(request, f"Volunteer '{target_user.username}' successfully verified.")
    elif action == 'unverify':
        if hasattr(target_user, 'ngo_profile'):
            target_user.ngo_profile.is_verified = False
            target_user.ngo_profile.save()
            messages.warning(request, f"Organisation '{target_user.username}' marked as unverified.")
    elif action == 'suspend':
        target_user.is_active = False
        target_user.save()
        messages.warning(request, f"User {target_user.username} suspended.")
    elif action == 'delete':
        if request.method == 'POST':
            username = target_user.username
            target_user.delete()
            messages.error(request, f"User {username} deleted.")
        else:
            messages.error(request, "Delete requires POST.")

    return redirect('admin_users')


@login_required
def admin_deliveries(request):
    if not (request.user.is_superuser or request.user.is_staff):
        return redirect('dashboard_home')

    active_deliveries = Delivery.objects.filter(
        status__in=['ASSIGNED', 'IN_TRANSIT']
    ).select_related(
        'volunteer', 'volunteer__volunteer_profile',
        'donation', 'donation__donor', 'donation__donor__donor_profile',
        'donation__reservation', 'donation__reservation__ngo', 'donation__reservation__ngo__ngo_profile'
    ).order_by('-assigned_at')

    completed_deliveries = Delivery.objects.filter(
        status='DELIVERED'
    ).select_related(
        'volunteer',
        'donation', 'donation__donor',
        'donation__reservation', 'donation__reservation__ngo'
    ).order_by('-delivered_at')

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
                'username': d.volunteer.username,
                'phone': d.volunteer.phone_number or 'N/A',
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
                'username': ngo_user.username if ngo_user else 'NGO Center',
                'org': getattr(ngo_profile, 'organization_name', '') if ngo_profile else (ngo_user.username if ngo_user else 'NGO Center'),
                'address': ngo_user.address if ngo_user and ngo_user.address else 'NGO Dropoff Center',
                'phone': ngo_user.phone_number if ngo_user and ngo_user.phone_number else 'N/A',
                'lat': float(ngo_lat),
                'lng': float(ngo_lng),
            }
        })

    context = {
        'deliveries': active_deliveries,
        'completed_deliveries': completed_deliveries,
        'tracking_json': json.dumps(tracking_data),
    }
    return render(request, 'dashboard/admin_deliveries.html', context)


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
