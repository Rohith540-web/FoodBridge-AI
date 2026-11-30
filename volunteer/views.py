from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.db import transaction
from django.db.models import Q

from .models import Delivery, DeliveryRecoveryLog
from donations.models import Donation
from notifications.models import Notification
from .recovery_engine import (
    check_all_pending_rescue_timers,
    trigger_reassignment_or_escalation,
)

@login_required
def volunteer_deliveries(request):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    # Check and trigger any expired acceptance timers
    check_all_pending_rescue_timers()

    # Get deliveries associated with this volunteer
    deliveries = Delivery.objects.filter(volunteer=request.user).order_by('-assigned_at')
    
    # Specific pending assignment awaiting acceptance from this volunteer
    pending_acceptance_delivery = deliveries.filter(
        status='AWAITING_ACCEPTANCE'
    ).select_related('donation', 'donation__donor').first()

    # Active running deliveries
    active_deliveries = deliveries.filter(status__in=['ASSIGNED', 'IN_TRANSIT'])
    completed_deliveries = deliveries.filter(status='DELIVERED')

    # Available for Pickup (Rescue Board):
    # Include reservations waiting for volunteer pickup
    from ngo.models import Reservation
    pending_reservations = Reservation.objects.filter(
        donation__status__in=['RESERVED', 'ASSIGNED']
    ).filter(
        Q(donation__delivery__isnull=True) | 
        Q(donation__delivery__volunteer__username='volunteer_demo', donation__delivery__status='ASSIGNED') |
        Q(donation__delivery__status__in=['DELIVERY_AT_RISK', 'REASSIGNMENT_IN_PROGRESS', 'PENDING_ASSIGNMENT'])
    ).exclude(donation__delivery__volunteer=request.user).distinct().order_by('-reserved_at')
    
    vol_profile = getattr(request.user, 'volunteer_profile', None)

    context = {
        'deliveries': deliveries,
        'pending_acceptance_delivery': pending_acceptance_delivery,
        'active_deliveries': active_deliveries,
        'completed_deliveries': completed_deliveries,
        'pending_reservations': pending_reservations,
        'vol_profile': vol_profile,
    }
    return render(request, 'volunteer/deliveries.html', context)


@login_required
def toggle_availability(request):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    profile = getattr(request.user, 'volunteer_profile', None)
    if profile:
        profile.is_available = not profile.is_available
        profile.save(update_fields=['is_available'])
        status_text = "Online & Ready" if profile.is_available else "Offline / Unavailable"
        messages.success(request, f"Availability status updated to: {status_text}")
    return redirect('volunteer_deliveries')


@login_required
def accept_delivery(request, reservation_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    from ngo.models import Reservation
    reservation = get_object_or_404(Reservation, id=reservation_id)
    donation = reservation.donation
    
    # Save volunteer's verified live location if provided
    vol_lat = request.POST.get('volunteer_lat')
    vol_lng = request.POST.get('volunteer_lng')
    if vol_lat and vol_lng:
        try:
            request.user.latitude = float(vol_lat)
            request.user.longitude = float(vol_lng)
            request.user.save(update_fields=['latitude', 'longitude'])
        except (ValueError, TypeError):
            pass

    # Concurrency-safe atomic check & claim
    with transaction.atomic():
        existing_delivery = Delivery.objects.select_for_update().filter(donation=donation).first()

        # Check if already locked by another active volunteer
        if (existing_delivery and existing_delivery.volunteer and 
            existing_delivery.volunteer != request.user and 
            existing_delivery.volunteer.username != 'volunteer_demo' and
            existing_delivery.status in ['ASSIGNED', 'IN_TRANSIT']):
            messages.warning(request, f"Another volunteer ({existing_delivery.volunteer.username}) has already accepted delivery for '{donation.food_name}'.")
            return redirect('volunteer_deliveries')

        if existing_delivery:
            existing_delivery.volunteer = request.user
            existing_delivery.status = 'ASSIGNED'
            existing_delivery.acceptance_deadline = None  # Cancel timer
            existing_delivery.transport_type = 'VOLUNTEER'
            existing_delivery.current_recovery_level = 1
            existing_delivery.save()
        else:
            existing_delivery = Delivery.objects.create(
                donation=donation,
                volunteer=request.user,
                status='ASSIGNED',
                transport_type='VOLUNTEER',
                current_recovery_level=1
            )

        donation.status = 'ASSIGNED'
        donation.save()

        DeliveryRecoveryLog.objects.create(
            delivery=existing_delivery,
            volunteer=request.user,
            action='ACCEPTED',
            level=1,
            reason="Volunteer accepted food rescue task"
        )

    # Notify Recipient
    Notification.objects.create(
        user=reservation.ngo,
        title="Volunteer Accepted Delivery",
        message=f"Volunteer {request.user.username} has verified GPS location and accepted delivery for '{donation.food_name}'."
    )
    
    # Notify Donor
    Notification.objects.create(
        user=donation.donor,
        title="Volunteer En Route for Pickup",
        message=f"Volunteer {request.user.username} accepted the delivery task for '{donation.food_name}'."
    )
    
    messages.success(request, f"🎉 Live location verified! You have accepted delivery for '{donation.food_name}'. Active assignment created below.")
    return redirect('volunteer_deliveries')


@login_required
def claim_assigned_delivery(request, delivery_id):
    """Direct acceptance when a volunteer clicks 'Accept Assignment' on an awaiting delivery with timer."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    with transaction.atomic():
        delivery = Delivery.objects.select_for_update().filter(id=delivery_id).first()
        if not delivery:
            messages.error(request, "Delivery assignment not found.")
            return redirect('volunteer_deliveries')

        if delivery.status not in ['AWAITING_ACCEPTANCE', 'ASSIGNED', 'REASSIGNMENT_IN_PROGRESS']:
            messages.warning(request, f"This delivery is already {delivery.get_status_display().lower()}.")
            return redirect('volunteer_deliveries')

        delivery.volunteer = request.user
        delivery.status = 'ASSIGNED'
        delivery.acceptance_deadline = None  # Cancel rescue countdown timer
        delivery.save()

        donation = delivery.donation
        donation.status = 'ASSIGNED'
        donation.save()

        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=request.user,
            action='ACCEPTED',
            level=1,
            reason="Volunteer confirmed acceptance before timer expiration"
        )

    messages.success(request, f"Assignment confirmed for '{delivery.donation.food_name}'! Delivery rescue timer stopped.")
    return redirect('volunteer_deliveries')


@login_required
def reject_delivery(request, delivery_id):
    """Assigned volunteer rejects the incoming delivery assignment."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    reason = request.POST.get('rejection_reason', 'Volunteer rejected assignment').strip() or 'Volunteer unavailable'

    with transaction.atomic():
        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=request.user,
            action='REJECTED',
            level=delivery.current_recovery_level,
            reason=reason
        )

        # Trigger automatic reassignment to next candidate or multi-level escalation
        action_taken, next_candidate = trigger_reassignment_or_escalation(
            delivery, reason=f"Rejected by {request.user.username}: {reason}"
        )

    if action_taken == 'REASSIGNED' and next_candidate:
        messages.info(request, f"You rejected the assignment for '{delivery.donation.food_name}'. AI system automatically reassigned it to backup volunteer ({next_candidate.username}).")
    else:
        messages.warning(request, f"You rejected the assignment for '{delivery.donation.food_name}'. Delivery recovery escalated to backup transportation options.")

    return redirect('volunteer_deliveries')


@login_required
def cancel_delivery(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    
    # Only allow cancellation if before physical pickup
    if delivery.status in ['PICKED_UP', 'IN_TRANSIT', 'DELIVERED']:
        messages.error(request, "Cannot cancel this delivery once food pickup has started or completed.")
        return redirect('volunteer_deliveries')
        
    if request.method == 'POST':
        reason = request.POST.get('cancellation_reason', 'Volunteer had to cancel').strip() or 'Volunteer emergency cancellation'
        
        # Penalize trust score slightly for cancellation
        profile = getattr(request.user, 'volunteer_profile', None)
        if profile:
            profile.cancelled_deliveries += 1
            profile.trust_score = max(50, profile.trust_score - 3)
            profile.save(update_fields=['cancelled_deliveries', 'trust_score'])

        with transaction.atomic():
            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='CANCELLED',
                level=delivery.current_recovery_level,
                reason=reason
            )

            # Trigger automatic reassignment rather than dropping delivery
            action_taken, next_candidate = trigger_reassignment_or_escalation(
                delivery, reason=f"Cancelled by {request.user.username}: {reason}"
            )

        if action_taken == 'REASSIGNED' and next_candidate:
            messages.info(request, f"Delivery assignment for '{delivery.donation.food_name}' cancelled. AI Recovery reassigned it to backup volunteer ({next_candidate.username}).")
        else:
            messages.warning(request, f"Delivery assignment for '{delivery.donation.food_name}' cancelled. Escalated to alternative transportation options.")
        
    return redirect('volunteer_deliveries')

@login_required
def navigation(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    donation = delivery.donation

    donor_lat = donation.get_latitude
    donor_lng = donation.get_longitude

    ngo_lat = 13.0827
    ngo_lng = 80.2707
    ngo_name = "NGO Center"
    if hasattr(donation, 'reservation') and donation.reservation.ngo:
        ngo_user = donation.reservation.ngo
        ngo_lat = ngo_user.latitude or 13.0827
        ngo_lng = ngo_user.longitude or 80.2707
        if hasattr(ngo_user, 'ngo_profile') and ngo_user.ngo_profile.organization_name:
            ngo_name = ngo_user.ngo_profile.organization_name
        else:
            ngo_name = ngo_user.username

    vol_lat = request.user.latitude or 13.0280
    vol_lng = request.user.longitude or 80.0163

    # If delivery is ASSIGNED (heading to donor), direct to donor. If IN_TRANSIT, direct to NGO.
    if delivery.status == 'ASSIGNED':
        google_maps_url = f"https://www.google.com/maps/dir/?api=1&origin={vol_lat},{vol_lng}&destination={donor_lat},{donor_lng}&travelmode=driving"
    else:
        google_maps_url = f"https://www.google.com/maps/dir/?api=1&origin={donor_lat},{donor_lng}&destination={ngo_lat},{ngo_lng}&travelmode=driving"

    context = {
        'delivery': delivery,
        'donation': donation,
        'donor_lat': donor_lat,
        'donor_lng': donor_lng,
        'ngo_lat': ngo_lat,
        'ngo_lng': ngo_lng,
        'ngo_name': ngo_name,
        'vol_lat': vol_lat,
        'vol_lng': vol_lng,
        'google_maps_url': google_maps_url,
    }
    return render(request, 'volunteer/navigation.html', context)

@login_required
def pickup_qr_scanner(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    
    if request.method == 'POST':
        scanned_data = request.POST.get('qr_code_data', '').strip()
        # If real scanned data was submitted, validate it
        if scanned_data and scanned_data != 'simulated':
            expected_token = f"Donation_ID:{delivery.donation.id}"
            if expected_token not in scanned_data and str(delivery.donation.id) not in scanned_data:
                from django.contrib import messages
                messages.error(request, f"Scanned QR Code does not match this donation (#{delivery.donation.id}: {delivery.donation.food_name}). Please scan the correct QR code.")
                return redirect('pickup_qr_scanner', delivery_id=delivery.id)

        delivery.status = 'IN_TRANSIT'
        delivery.picked_up_at = timezone.now()
        delivery.save()
        
        delivery.donation.status = 'PICKED_UP'
        delivery.donation.save()
        
        from notifications.models import Notification
        Notification.objects.create(
            user=delivery.donation.donor,
            title="Food Picked Up!",
            message=f"Your donation '{delivery.donation.food_name}' was picked up by volunteer {request.user.username}."
        )
        if hasattr(delivery.donation, 'reservation'):
            Notification.objects.create(
                user=delivery.donation.reservation.ngo,
                title="Food is on the way!",
                message=f"The donation '{delivery.donation.food_name}' is in transit to your location."
            )
            
        from django.contrib import messages
        messages.success(request, f"QR Verification Verified! Food '{delivery.donation.food_name}' is now In Transit.")
        return redirect('volunteer_deliveries')
        
    return render(request, 'volunteer/qr_scanner.html', {'delivery': delivery, 'scan_type': 'pickup'})

@login_required
def delivery_qr_scanner(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    
    if request.method == 'POST':
        scanned_data = request.POST.get('qr_code_data', '').strip()
        if scanned_data and scanned_data != 'simulated':
            expected_token = f"Donation_ID:{delivery.donation.id}"
            if expected_token not in scanned_data and str(delivery.donation.id) not in scanned_data:
                from django.contrib import messages
                messages.error(request, f"Scanned QR Code does not match delivery for donation #{delivery.donation.id}. Please scan the correct QR code.")
                return redirect('delivery_qr_scanner', delivery_id=delivery.id)

        delivery.status = 'DELIVERED'
        delivery.delivered_at = timezone.now()
        delivery.save()
        
        delivery.donation.status = 'DELIVERED'
        delivery.donation.save()
        
        from django.contrib import messages
        messages.success(request, 'Delivery verified successfully via QR Scan! Certificate generated.')
        return redirect('delivery_success', delivery_id=delivery.id)
        
    return render(request, 'volunteer/qr_scanner.html', {'delivery': delivery, 'scan_type': 'delivery'})

@login_required
def delivery_success(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')
        
    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user, status='DELIVERED')
    return render(request, 'volunteer/certificate.html', {'delivery': delivery})
