from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from donations.models import Donation
from notifications.models import Notification
from users.models import CustomUser
from users.utils import admin_verified_required
from volunteer.models import Delivery, DeliveryRecoveryLog
from volunteer.rewards_service import award_volunteer_delivery_reward
from ai_module.priority import (
    compute_priority_breakdown,
    is_food_safe_eligible,
    recalculate_donation_priority,
)
from .models import Reservation, FoodRequest

import math


def _notify_admins(title, message):
    admins = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
    Notification.objects.bulk_create([
        Notification(user=adm, title=title, message=message) for adm in admins
    ])


def calculate_distance_km(lat1, lon1, lat2, lon2):
    try:
        R = 6371
        dLat = math.radians(float(lat2) - float(lat1))
        dLon = math.radians(float(lon2) - float(lon1))
        a = math.sin(dLat / 2) * math.sin(dLat / 2) + \
            math.cos(math.radians(float(lat1))) * math.cos(math.radians(float(lat2))) * \
            math.sin(dLon / 2) * math.sin(dLon / 2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return round(R * c, 1)
    except Exception:
        return 5.0


@login_required
def ngo_map_view(request):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    ngo_profile = getattr(request.user, 'ngo_profile', None)
    is_verified = ngo_profile.is_verified if ngo_profile else True

    # Only food-safe, available donations enter matching
    available_donations = list(
        Donation.objects.filter(status='AVAILABLE', pickup_deadline__gt=timezone.now())
        .select_related('donor', 'donor__donor_profile')
    )
    active_req = FoodRequest.objects.filter(recipient=request.user, is_active=True).order_by('-updated_at').first()

    for donation in available_donations:
        breakdown = compute_priority_breakdown(donation, recipient_user=request.user, food_request=active_req)
        donation.distance_km = breakdown['distance_km'] or 1.0
        donation.est_travel_mins = breakdown['est_travel_mins']
        donation.computed_priority = breakdown['priority_score']
        donation.ai_match_score = max(60, min(99, int(round(breakdown['priority_score']))))

        if donation.ai_match_score >= 85:
            donation.match_badge = "Excellent AI Match"
            donation.match_badge_color = "success"
        elif donation.ai_match_score >= 70:
            donation.match_badge = "High Match"
            donation.match_badge_color = "primary"
        else:
            donation.match_badge = "Recommended"
            donation.match_badge_color = "info"

    available_donations.sort(key=lambda d: d.computed_priority, reverse=True)

    return render(request, 'ngo/map.html', {
        'donations': available_donations,
        'ngo_lat': request.user.latitude or 13.0827,
        'ngo_lng': request.user.longitude or 80.2707,
        'ngo_profile': ngo_profile,
        'is_verified': is_verified,
        'active_req': active_req,
    })


@login_required
@admin_verified_required(redirect_to='ngo_map_view')
def reserve_donation(request, donation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    ngo_profile = getattr(request.user, 'ngo_profile', None)
    if ngo_profile and not ngo_profile.is_verified:
        messages.error(request, "Your organisation account is pending administrator verification. You cannot request food until approved by an admin.")
        return redirect('ngo_map_view')

    if request.method != 'POST':
        return redirect('ngo_map_view')

    with transaction.atomic():
        donation = Donation.objects.select_for_update().filter(id=donation_id).first()
        if not donation:
            messages.error(request, "Donation not found.")
            return redirect('ngo_map_view')

        if donation.status != 'AVAILABLE':
            messages.warning(request, f"'{donation.food_name}' is no longer available (current status: {donation.get_status_display()}).")
            return redirect('ngo_map_view')

        if not is_food_safe_eligible(donation):
            donation.status = 'EXPIRED'
            donation.save(update_fields=['status'])
            messages.error(request, f"'{donation.food_name}' has passed its safe consumption deadline and cannot be claimed.")
            return redirect('ngo_map_view')

        if Reservation.objects.filter(donation=donation).exists():
            messages.warning(request, f"'{donation.food_name}' has already been requested by another Food Recipient.")
            return redirect('ngo_map_view')

        # Enforce donation's configured delivery method if explicit override wasn't requested
        requested_mode = request.POST.get('transport_mode', '').strip()
        if not requested_mode:
            if donation.delivery_method == 'DONOR_SELF_TRANSPORT':
                requested_mode = 'DONOR_DELIVERY'
            elif donation.delivery_method == 'RECIPIENT_SELF_COLLECTION':
                requested_mode = 'SELF_PICKUP'
            else:
                requested_mode = 'VOLUNTEER'

        # Prevent requesting Self-Collect when Donor did not allow Recipient Self-Collection
        if requested_mode == 'SELF_PICKUP' and donation.delivery_method == 'DONOR_SELF_TRANSPORT':
            requested_mode = 'DONOR_DELIVERY'

        is_self_collect = (requested_mode == 'SELF_PICKUP')
        reservation = Reservation.objects.create(
            ngo=request.user,
            donation=donation,
            transport_mode=requested_mode,
            status='PENDING' if is_self_collect else 'CONFIRMED',
            requested_quantity=request.POST.get('requested_quantity', donation.quantity),
            notes=request.POST.get('notes', ''),
            donor_approved=(not is_self_collect),
        )
        donation.status = 'RESERVED'
        donation.save()

        # Match active FoodRequest if exists
        active_req = FoodRequest.objects.filter(recipient=request.user, is_active=True, status='OPEN').first()
        if active_req:
            active_req.status = 'MATCHED'
            active_req.matched_donation = donation
            active_req.save(update_fields=['status', 'matched_donation'])

    recipient_org = ngo_profile.organization_name if ngo_profile and ngo_profile.organization_name else request.user.username

    if requested_mode == 'SELF_PICKUP':
        Notification.objects.create(
            user=donation.donor,
            title="Self-Collection Request Pending Approval",
            message=f"{recipient_org} requested to self-collect '{donation.food_name}' ({donation.donation_code}). Please approve in My Donations to share authorized collection details."
        )
        _notify_admins(
            title=f"Recipient Self-Collection Requested ({donation.donation_code})",
            message=f"{recipient_org} requested direct self-collection for '{donation.food_name}' from {donation.donor.username}."
        )
        messages.success(request, f"Self-Collection request sent for '{donation.food_name}'! Waiting for Donor approval before collection.")
        return redirect('ngo_reservations')

    elif requested_mode == 'DONOR_DELIVERY':
        Notification.objects.create(
            user=donation.donor,
            title="Food Reserved - Donor Self-Transport Accepted!",
            message=(
                f"'{donation.food_name}' ({donation.donation_code}) was accepted by {recipient_org}. "
                f"Deliver to: {request.user.address or 'Recipient Center'} (Contact: {request.user.phone_number or 'On file'})."
            )
        )
        _notify_admins(
            title=f"Donor Self-Transport Matched ({donation.donation_code})",
            message=f"{recipient_org} accepted '{donation.food_name}' for Donor Self-Transport by {donation.donor.username}."
        )
        messages.success(request, f"Requested '{donation.food_name}' via Donor Self-Transport! Donor has received your delivery address.")
        return redirect('ngo_reservations')

    else:
        # VOLUNTEER DELIVERY
        chosen_vol_id = request.POST.get('volunteer_id')
        if chosen_vol_id:
            chosen_vol = CustomUser.objects.filter(id=chosen_vol_id, role='VOLUNTEER', is_active=True).first()
            if chosen_vol:
                Delivery.objects.create(
                    volunteer=chosen_vol,
                    donation=donation,
                    status='ASSIGNED',
                    transport_type='VOLUNTEER',
                )
                Notification.objects.create(
                    user=chosen_vol,
                    title="New Delivery Assigned!",
                    message=f"Food Recipient {recipient_org} assigned you to deliver '{donation.food_name}'."
                )

        Notification.objects.create(
            user=donation.donor,
            title="Food Reserved!",
            message=f"Your donation '{donation.food_name}' has been reserved by {recipient_org}. Waiting for a volunteer to accept pickup."
        )
        _notify_admins(
            title=f"Food Request Created ({donation.donation_code})",
            message=f"{recipient_org} requested '{donation.food_name}' ({donation.quantity}) for Volunteer Delivery."
        )

        active_volunteers = CustomUser.objects.filter(role='VOLUNTEER', is_active=True)
        Notification.objects.bulk_create([
            Notification(
                user=vol,
                title="New Food Rescue Available!",
                message=f"'{donation.food_name}' ({donation.quantity}) at {donation.pickup_location[:35]} is available for pickup on Priority Donations."
            )
            for vol in active_volunteers
        ])

        messages.success(request, f"Successfully requested '{donation.food_name}'! Available on the Volunteer Priority Board.")
        return redirect('ngo_reservations')


@login_required
@admin_verified_required(redirect_to='ngo_reservations')
def cancel_reservation(request, reservation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    reservation = get_object_or_404(Reservation, id=reservation_id, ngo=request.user)
    donation = reservation.donation

    if donation.status in ['PICKED_UP', 'FOOD_COLLECTED', 'IN_TRANSIT', 'OUT_FOR_DELIVERY', 'DELIVERED', 'COLLECTED']:
        messages.error(request, "Cannot cancel this request because food pickup or delivery is already in progress or completed.")
        return redirect('ngo_reservations')

    if request.method == 'POST':
        with transaction.atomic():
            if hasattr(donation, 'delivery'):
                vol = donation.delivery.volunteer
                if vol:
                    Notification.objects.create(
                        user=vol,
                        title="Delivery Assignment Cancelled",
                        message=f"Food Recipient {request.user.username} cancelled the request for '{donation.food_name}'."
                    )
                donation.delivery.delete()

            donation.status = 'AVAILABLE'
            donation.save()

            Notification.objects.create(
                user=donation.donor,
                title="Food Request Cancelled",
                message=f"Food Recipient {request.user.username} cancelled their request for '{donation.food_name}'. Your donation is AVAILABLE again."
            )

            food_name = donation.food_name
            reservation.delete()
        messages.success(request, f"Request for '{food_name}' was cancelled successfully. The food is available again.")

    return redirect('ngo_reservations')


@login_required
@admin_verified_required(redirect_to='ngo_reservations')
def assign_volunteer(request, reservation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    reservation = get_object_or_404(Reservation, id=reservation_id, ngo=request.user)
    if reservation.transport_mode != 'VOLUNTEER':
        messages.warning(request, "Volunteer assignment is only applicable to Volunteer Delivery tasks.")
        return redirect('ngo_reservations')

    if request.method == 'POST':
        volunteer_id = request.POST.get('volunteer_id')
        if volunteer_id == 'unassign' or not volunteer_id:
            if hasattr(reservation.donation, 'delivery'):
                old_vol = reservation.donation.delivery.volunteer
                reservation.donation.delivery.delete()
                if old_vol:
                    Notification.objects.create(
                        user=old_vol,
                        title="Delivery Assignment Released",
                        message=f"The delivery task for '{reservation.donation.food_name}' was released back to the open volunteer board."
                    )
            messages.success(request, f"'{reservation.donation.food_name}' is now open on the Volunteer Priority Board.")
        else:
            vol = get_object_or_404(CustomUser, id=volunteer_id, role='VOLUNTEER', is_active=True)
            delivery, created = Delivery.objects.get_or_create(
                donation=reservation.donation,
                defaults={'volunteer': vol, 'status': 'ASSIGNED', 'transport_type': 'VOLUNTEER'}
            )
            if not created:
                delivery.volunteer = vol
                delivery.status = 'ASSIGNED'
                delivery.transport_type = 'VOLUNTEER'
                delivery.save()

            Notification.objects.create(
                user=vol,
                title="Delivery Assigned by Food Recipient",
                message=f"{request.user.username} assigned you to deliver '{reservation.donation.food_name}'."
            )
            messages.success(request, f"Assigned volunteer '{vol.username}' to deliver '{reservation.donation.food_name}'.")
    return redirect('ngo_reservations')


@login_required
def my_reservations(request):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    reservations = Reservation.objects.filter(ngo=request.user).select_related(
        'donation', 'donation__donor', 'donation__delivery', 'donation__delivery__volunteer'
    ).order_by('-reserved_at')
    food_requests = FoodRequest.objects.filter(recipient=request.user).order_by('-updated_at', '-created_at')
    active_volunteers = CustomUser.objects.filter(role='VOLUNTEER', is_active=True).exclude(username='volunteer_demo')
    return render(request, 'ngo/reservations.html', {
        'reservations': reservations,
        'food_requests': food_requests,
        'active_volunteers': active_volunteers
    })


def _complete_recipient_handover(request, donation, reservation):
    """Shared atomic completion for QR-verified Delivery (Donor/Volunteer) or Collection (Self-Pickup)."""
    if donation.status in ('DELIVERED', 'COLLECTED'):
        return False, "This donation has already been verified and completed."

    now = timezone.now()
    is_self_collect = (
        reservation.transport_mode == 'SELF_PICKUP'
        or donation.delivery_method == 'RECIPIENT_SELF_COLLECTION'
    )
    final_status = 'COLLECTED' if is_self_collect else 'DELIVERED'

    with transaction.atomic():
        donation = Donation.objects.select_for_update().get(id=donation.id)
        if donation.status in ('DELIVERED', 'COLLECTED'):
            return False, "This donation has already been completed."

        donation.status = final_status
        donation.save()

        reservation.status = final_status
        reservation.save(update_fields=['status'])

        delivery = getattr(donation, 'delivery', None)
        if delivery:
            delivery.status = final_status
            delivery.delivered_at = now
            delivery.qr_verified_delivery = True
            delivery.qr_verified_at = now
            delivery.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=delivery.volunteer,
                action='QR_VERIFIED',
                level=delivery.current_recovery_level,
                reason=f"Verified by Food Recipient {request.user.username} ({final_status})"
            )

        # Fulfill matched food request if exists
        FoodRequest.objects.filter(
            recipient=request.user, matched_donation=donation
        ).update(status='FULFILLED')

    # Credit volunteer rewards ONLY for Volunteer Delivery (never for Donor Self-Transport / Self-Collection)
    if delivery and delivery.transport_type == 'VOLUNTEER' and donation.delivery_method == 'VOLUNTEER_DELIVERY' and delivery.volunteer:
        award_volunteer_delivery_reward(delivery, verified_by_user=request.user)

    # Notify Donor and Admin
    Notification.objects.create(
        user=donation.donor,
        title=f"Food {final_status.title()} Confirmed!",
        message=f"'{donation.food_name}' ({donation.donation_code}) was verified via QR by {request.user.username} and marked as {final_status}."
    )
    _notify_admins(
        title=f"Food {final_status.title()} ({donation.donation_code})",
        message=f"'{donation.food_name}' verified and marked {final_status} by Food Recipient {request.user.username}."
    )

    return True, final_status


@login_required
@admin_verified_required(redirect_to='ngo_reservations')
def confirm_pickup(request, donation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id)
    reservation = get_object_or_404(Reservation, donation=donation, ngo=request.user)

    if request.method == 'POST':
        ok, res = _complete_recipient_handover(request, donation, reservation)
        if ok:
            messages.success(request, f"'{donation.food_name}' confirmed and marked as {res}!")
        else:
            messages.warning(request, res)
        return redirect('ngo_reservations')

    return redirect('ngo_reservations')


@login_required
def ngo_track_volunteer(request, donation_id):
    donation = get_object_or_404(Donation, id=donation_id)
    is_admin = request.user.is_superuser or request.user.is_staff or request.user.role == 'ADMIN'
    is_donor_owner = (request.user.id == donation.donor_id)

    if is_admin or is_donor_owner:
        reservation = Reservation.objects.filter(donation=donation).first()
        ngo_user = reservation.ngo if reservation else None
    elif request.user.role == 'NGO':
        reservation = get_object_or_404(Reservation, donation=donation, ngo=request.user)
        ngo_user = request.user
    else:
        return redirect('dashboard_home')

    delivery = getattr(donation, 'delivery', None)

    donor_lat = donation.get_latitude
    donor_lng = donation.get_longitude

    if ngo_user:
        ngo_lat = ngo_user.latitude or 13.0827
        ngo_lng = ngo_user.longitude or 80.2707
        if hasattr(ngo_user, 'ngo_profile') and ngo_user.ngo_profile.organization_name:
            ngo_name = ngo_user.ngo_profile.organization_name
        else:
            ngo_name = ngo_user.username
    else:
        ngo_lat = 13.0827
        ngo_lng = 80.2707
        ngo_name = 'Recipient Location Pending'

    vol_lat = 13.0280
    vol_lng = 80.0163
    vol_name = "Volunteer"
    if delivery and delivery.volunteer:
        vol_lat = delivery.volunteer.latitude or 13.0280
        vol_lng = delivery.volunteer.longitude or 80.0163
        vol_name = delivery.volunteer.username

    google_maps_url = f"https://www.google.com/maps/dir/?api=1&origin={donor_lat},{donor_lng}&destination={ngo_lat},{ngo_lng}&travelmode=driving"

    context = {
        'donation': donation,
        'delivery': delivery,
        'reservation': reservation,
        'donor_lat': donor_lat,
        'donor_lng': donor_lng,
        'ngo_lat': ngo_lat,
        'ngo_lng': ngo_lng,
        'ngo_name': ngo_name,
        'vol_lat': vol_lat,
        'vol_lng': vol_lng,
        'vol_name': vol_name,
        'google_maps_url': google_maps_url,
    }
    return render(request, 'ngo/tracking.html', context)


@login_required
@admin_verified_required(redirect_to='ngo_reservations')
def qr_scanner(request, donation_id):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id)
    reservation = get_object_or_404(Reservation, donation=donation, ngo=request.user)

    # Prevent duplicate completion
    if donation.status in ('DELIVERED', 'COLLECTED'):
        messages.warning(request, f"Donation '{donation.food_name}' has already been verified and marked {donation.get_status_display()}.")
        return redirect('ngo_reservations')

    # Self-Collection requires Donor approval first
    if reservation.transport_mode == 'SELF_PICKUP' and not reservation.donor_approved:
        messages.error(request, "Donor approval is required before verifying Self-Collection via QR.")
        return redirect('ngo_reservations')

    if request.method == 'POST':
        scanned_data = request.POST.get('qr_code_data', '').strip()
        if scanned_data and scanned_data != 'simulated':
            expected_token = f"Donation_ID:{donation.id}"
            if expected_token not in scanned_data and str(donation.id) not in scanned_data and (donation.donation_code or '') not in scanned_data:
                messages.error(request, f"Scanned QR Code does not match donation #{donation.id} ({donation.food_name}). Please scan the correct QR code.")
                return redirect('ngo_qr_scanner', donation_id=donation.id)

        ok, res = _complete_recipient_handover(request, donation, reservation)
        if ok:
            messages.success(request, f"QR Verification Successful! Food '{donation.food_name}' marked as {res}.")
        else:
            messages.warning(request, res)
        return redirect('ngo_reservations')

    return render(request, 'ngo/qr_scanner.html', {'donation': donation, 'reservation': reservation})


@login_required
@admin_verified_required(redirect_to='create_food_request')
def create_food_request(request):
    """My Food Requirements: Create or update the recipient's active requirement record without duplicates."""
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    ngo_profile = getattr(request.user, 'ngo_profile', None)
    existing_req = FoodRequest.objects.filter(recipient=request.user, is_active=True).order_by('-updated_at').first()

    if request.method == 'POST':
        food_category = request.POST.get('food_category', 'ANY')
        quantity_needed = request.POST.get('quantity_needed', '').strip()
        num_beneficiaries = int(request.POST.get('num_beneficiaries', 1) or 1)
        urgency = request.POST.get('urgency', 'MEDIUM')
        required_by_str = request.POST.get('required_by', '')
        receiving_location = request.POST.get('receiving_location', request.user.address or '').strip()
        current_food_availability = request.POST.get('current_food_availability', 'LOW')
        notes = request.POST.get('notes', '').strip()

        if not quantity_needed or not required_by_str or num_beneficiaries <= 0:
            messages.error(request, 'Please fill in all required food requirement fields accurately.')
            return redirect('create_food_request')

        from django.utils.dateparse import parse_datetime
        required_by = parse_datetime(required_by_str)
        if not required_by:
            messages.error(request, 'Invalid date/time format for Required By field.')
            return redirect('create_food_request')

        if timezone.is_naive(required_by):
            required_by = timezone.make_aware(required_by)

        with transaction.atomic():
            if existing_req:
                existing_req.food_category = food_category
                existing_req.quantity_needed = quantity_needed
                existing_req.num_beneficiaries = num_beneficiaries
                existing_req.urgency = urgency
                existing_req.required_by = required_by
                existing_req.receiving_location = receiving_location
                existing_req.current_food_availability = current_food_availability
                existing_req.notes = notes
                if existing_req.status == 'EXPIRED':
                    existing_req.status = 'OPEN'
                existing_req.save()
                req_obj = existing_req
                action_word = "updated"
            else:
                # Deactivate any stale older records so only 1 active requirement record exists
                FoodRequest.objects.filter(recipient=request.user, is_active=True).update(is_active=False)
                req_obj = FoodRequest.objects.create(
                    recipient=request.user,
                    food_category=food_category,
                    quantity_needed=quantity_needed,
                    num_beneficiaries=num_beneficiaries,
                    urgency=urgency,
                    required_by=required_by,
                    receiving_location=receiving_location,
                    current_food_availability=current_food_availability,
                    notes=notes,
                    is_active=True,
                )
                action_word = "saved"

            # Sync profile beneficiaries & receiving location
            if ngo_profile:
                ngo_profile.num_beneficiaries = num_beneficiaries
                ngo_profile.save(update_fields=['num_beneficiaries'])
            if receiving_location:
                request.user.address = receiving_location
                request.user.save(update_fields=['address'])

            # Recalculate priority for open available donations
            for don in Donation.objects.filter(status='AVAILABLE', pickup_deadline__gt=timezone.now()):
                recalculate_donation_priority(don, recipient_user=request.user, food_request=req_obj, save=True)

        messages.success(request, f"Food requirements {action_word} successfully! Matching priorities recalculated.")
        return redirect('my_food_requests')

    return render(request, 'ngo/food_request_form.html', {
        'food_categories': FoodRequest.FOOD_CATEGORY_CHOICES,
        'urgency_choices': FoodRequest.URGENCY_CHOICES,
        'availability_choices': FoodRequest.AVAILABILITY_CHOICES,
        'ngo_profile': ngo_profile,
        'existing_req': existing_req,
    })


@login_required
def my_food_requests(request):
    if request.user.role != 'NGO':
        return redirect('dashboard_home')

    food_requests = FoodRequest.objects.filter(recipient=request.user).order_by('-updated_at', '-created_at')
    reservations = Reservation.objects.filter(ngo=request.user).select_related('donation', 'donation__delivery').order_by('-reserved_at')
    return render(request, 'ngo/food_requests.html', {
        'food_requests': food_requests,
        'reservations': reservations,
    })
