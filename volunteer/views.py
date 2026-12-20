from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.db import transaction
from django.db.models import Q, Sum, Count

from .models import Delivery, DeliveryRecoveryLog, VolunteerRejection, VolunteerRewardTransaction
from donations.models import Donation
from users.models import CustomUser
from users.utils import admin_verified_required
from notifications.models import Notification
from ai_module.priority import compute_priority_breakdown, haversine_km
from .rewards_service import award_volunteer_delivery_reward, preview_expected_reward
from .recovery_engine import (
    check_all_pending_rescue_timers,
    trigger_reassignment_or_escalation,
)


def _notify_admins(title, message):
    admins = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
    Notification.objects.bulk_create([
        Notification(user=adm, title=title, message=message) for adm in admins
    ])


@login_required
def volunteer_deliveries(request):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    # Check and trigger any expired acceptance timers
    check_all_pending_rescue_timers()

    deliveries = Delivery.objects.filter(volunteer=request.user).select_related(
        'donation', 'donation__donor', 'donation__reservation', 'donation__reservation__ngo',
        'donation__reservation__ngo__ngo_profile'
    ).order_by('-assigned_at')

    pending_acceptance_delivery = deliveries.filter(
        status='AWAITING_ACCEPTANCE'
    ).first()

    active_deliveries = deliveries.filter(
        status__in=['ASSIGNED', 'ACCEPTED', 'PICKUP_STARTED', 'FOOD_COLLECTED', 'OUT_FOR_DELIVERY', 'IN_TRANSIT', 'PICKED_UP']
    )
    completed_deliveries = deliveries.filter(status='DELIVERED')

    vol_profile = getattr(request.user, 'volunteer_profile', None)
    vol_available = vol_profile.is_available if vol_profile else True
    current_workload = active_deliveries.count()

    # Exclude tasks previously rejected by this volunteer
    rejected_donation_ids = list(
        VolunteerRejection.objects.filter(volunteer=request.user).values_list('donation_id', flat=True)
    )

    # All Priority Donations: ONLY tasks requiring Volunteer delivery & still food-safe
    from ngo.models import Reservation
    raw_reservations = Reservation.objects.filter(
        donation__status__in=['RESERVED', 'ASSIGNED'],
        donation__delivery_method='VOLUNTEER_DELIVERY',
        transport_mode='VOLUNTEER',
        donation__pickup_deadline__gt=timezone.now(),
    ).filter(
        Q(donation__delivery__isnull=True) |
        Q(donation__delivery__volunteer__username='volunteer_demo', donation__delivery__status='ASSIGNED') |
        Q(donation__delivery__status__in=['DELIVERY_AT_RISK', 'REASSIGNMENT_IN_PROGRESS', 'PENDING_ASSIGNMENT'])
    ).exclude(
        donation__delivery__volunteer=request.user
    ).exclude(
        donation_id__in=rejected_donation_ids
    ).select_related(
        'donation', 'donation__donor', 'ngo', 'ngo__ngo_profile'
    ).distinct()

    vol_lat = request.user.latitude
    vol_lng = request.user.longitude

    priority_tasks = []
    for res in raw_reservations:
        don = res.donation
        breakdown = compute_priority_breakdown(don, recipient_user=res.ngo)
        if not breakdown['eligible']:
            continue

        # Real distance from volunteer to donor (if volunteer has GPS coordinates stored)
        if vol_lat and vol_lng:
            vol_to_donor_km = haversine_km(vol_lat, vol_lng, don.get_latitude, don.get_longitude)
        else:
            vol_to_donor_km = breakdown['distance_km']

        est_travel_mins = max(5, int((vol_to_donor_km or 3.0) * 3 + 5))
        reward_info = preview_expected_reward(don)
        recipient_cat = res.ngo.ngo_profile.get_recipient_type_display() if hasattr(res.ngo, 'ngo_profile') else 'Food Recipient'

        # Compute real recommendation suitability score using volunteer location, availability, workload, priority
        dist_factor = max(0.0, 100.0 - ((vol_to_donor_km or 5.0) * 4.0))
        workload_factor = max(20.0, 100.0 - (current_workload * 25.0))
        avail_factor = 100.0 if vol_available else 20.0
        rec_score = round(
            (breakdown['priority_score'] * 0.45)
            + (dist_factor * 0.30)
            + (workload_factor * 0.15)
            + (avail_factor * 0.10),
            1
        )

        res.priority_score = breakdown['priority_score']
        res.urgency_label = breakdown['urgency_label']
        res.distance_km = vol_to_donor_km
        res.est_travel_mins = est_travel_mins
        res.recipient_category = recipient_cat
        res.expected_points = reward_info['base_points']
        res.on_time_bonus = reward_info['on_time_bonus']
        res.rec_score = rec_score
        priority_tasks.append(res)

    # All Priority Donations sorted descending by Priority Score
    priority_tasks.sort(key=lambda r: r.priority_score, reverse=True)

    # Recommended for You with filter support
    rec_filter = request.GET.get('rec_filter', 'highest_priority')
    recommended_tasks = list(priority_tasks)
    if rec_filter == 'nearest':
        recommended_tasks.sort(key=lambda r: r.distance_km if r.distance_km is not None else 999)
    elif rec_filter == 'most_urgent':
        recommended_tasks.sort(key=lambda r: r.donation.pickup_deadline)
    elif rec_filter == 'available_tasks':
        if not vol_available:
            recommended_tasks = []
        else:
            recommended_tasks.sort(key=lambda r: r.rec_score, reverse=True)
    else:
        # highest_priority
        recommended_tasks.sort(key=lambda r: (r.priority_score, r.rec_score), reverse=True)

    context = {
        'deliveries': deliveries,
        'pending_acceptance_delivery': pending_acceptance_delivery,
        'active_deliveries': active_deliveries,
        'completed_deliveries': completed_deliveries,
        'pending_reservations': priority_tasks,
        'recommended_tasks': recommended_tasks[:6],
        'rec_filter': rec_filter,
        'vol_profile': vol_profile,
        'vol_available': vol_available,
        'current_workload': current_workload,
    }
    return render(request, 'volunteer/deliveries.html', context)


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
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
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def accept_delivery(request, reservation_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    from ngo.models import Reservation
    reservation = get_object_or_404(Reservation, id=reservation_id)
    donation = reservation.donation

    # Ensure task actually requires Volunteer delivery
    if donation.delivery_method != 'VOLUNTEER_DELIVERY' or reservation.transport_mode != 'VOLUNTEER':
        messages.error(request, "This donation uses direct Donor/Recipient transportation and does not require a Volunteer.")
        return redirect('volunteer_deliveries')

    if not donation.is_food_safe:
        messages.error(request, "This donation has exceeded its safe consumption deadline.")
        return redirect('volunteer_deliveries')

    vol_profile = getattr(request.user, 'volunteer_profile', None)
    if vol_profile and not vol_profile.is_available:
        messages.warning(request, "You are currently marked Offline. Switch your availability to Online & Ready to accept new tasks.")
        return redirect('volunteer_deliveries')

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
            existing_delivery.status in ['ASSIGNED', 'ACCEPTED', 'PICKUP_STARTED', 'FOOD_COLLECTED', 'OUT_FOR_DELIVERY', 'IN_TRANSIT', 'DELIVERED']):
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
            reason="Volunteer accepted priority food rescue task"
        )

    # Notify Recipient
    Notification.objects.create(
        user=reservation.ngo,
        title="Volunteer Accepted Delivery",
        message=f"Volunteer {request.user.username} accepted delivery for '{donation.food_name}'."
    )

    # Notify Donor
    Notification.objects.create(
        user=donation.donor,
        title="Volunteer Assigned for Pickup",
        message=f"Volunteer {request.user.username} accepted the delivery task for '{donation.food_name}'."
    )

    messages.success(request, f"Task accepted! '{donation.food_name}' is now in My Assigned Tasks.")
    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def reject_open_task(request, reservation_id):
    """Rejects an open Priority Donation task so it is not offered to this volunteer again."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    from ngo.models import Reservation
    reservation = get_object_or_404(Reservation, id=reservation_id)
    donation = reservation.donation
    reason = request.POST.get('rejection_reason', 'Volunteer declined task').strip() or 'Volunteer declined task'

    if request.method == 'POST':
        VolunteerRejection.objects.get_or_create(
            volunteer=request.user,
            donation=donation,
            defaults={'reason': reason}
        )

        # Check if any other eligible volunteer remains available
        from .recovery_engine import evaluate_volunteer_candidates
        excluded = list(VolunteerRejection.objects.filter(donation=donation).values_list('volunteer_id', flat=True))
        candidates = evaluate_volunteer_candidates(donation, exclude_user_ids=excluded)

        existing_delivery = getattr(donation, 'delivery', None)
        if existing_delivery and existing_delivery.volunteer == request.user:
            trigger_reassignment_or_escalation(existing_delivery, reason=f"Rejected by {request.user.username}: {reason}")
        elif not candidates:
            _notify_admins(
                title=f"No Volunteer Available ({donation.donation_code})",
                message=f"Volunteer {request.user.username} rejected '{donation.food_name}', and no eligible backup volunteers are currently available."
            )

        messages.info(request, f"Task '{donation.food_name}' declined and removed from your Priority list.")
    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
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
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def reject_delivery(request, delivery_id):
    """Assigned volunteer rejects the incoming delivery assignment."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    reason = request.POST.get('rejection_reason', 'Volunteer rejected assignment').strip() or 'Volunteer unavailable'

    with transaction.atomic():
        VolunteerRejection.objects.get_or_create(
            volunteer=request.user,
            donation=delivery.donation,
            defaults={'reason': reason}
        )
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
        messages.warning(request, f"You rejected the assignment for '{delivery.donation.food_name}'. Admin notified & delivery recovery escalated.")

    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def cancel_delivery(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)

    # Only allow cancellation if before physical pickup
    if delivery.status in ['FOOD_COLLECTED', 'PICKED_UP', 'OUT_FOR_DELIVERY', 'IN_TRANSIT', 'DELIVERED']:
        messages.error(request, "Cannot cancel this delivery once food pickup has been collected or delivered.")
        return redirect('volunteer_deliveries')

    if request.method == 'POST':
        reason = request.POST.get('cancellation_reason', 'Volunteer had to cancel').strip() or 'Volunteer emergency cancellation'

        profile = getattr(request.user, 'volunteer_profile', None)
        if profile:
            profile.cancelled_deliveries += 1
            profile.trust_score = max(50, profile.trust_score - 3)
            profile.save(update_fields=['cancelled_deliveries', 'trust_score'])

        with transaction.atomic():
            VolunteerRejection.objects.get_or_create(
                volunteer=request.user,
                donation=delivery.donation,
                defaults={'reason': reason}
            )
            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='CANCELLED',
                level=delivery.current_recovery_level,
                reason=reason
            )

            action_taken, next_candidate = trigger_reassignment_or_escalation(
                delivery, reason=f"Cancelled by {request.user.username}: {reason}"
            )

        if action_taken == 'REASSIGNED' and next_candidate:
            messages.info(request, f"Delivery assignment for '{delivery.donation.food_name}' cancelled. AI Recovery reassigned it to backup volunteer ({next_candidate.username}).")
        else:
            messages.warning(request, f"Delivery assignment for '{delivery.donation.food_name}' cancelled. Escalated to alternative transportation options.")

    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def start_pickup(request, delivery_id):
    """Step 1 of Assigned Task: Volunteer clicks Start Pickup -> status becomes PICKUP_STARTED."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    if request.method == 'POST':
        if delivery.status not in ('ASSIGNED', 'ACCEPTED'):
            messages.warning(request, f"Cannot start pickup in status: {delivery.get_status_display()}.")
            return redirect('volunteer_deliveries')

        with transaction.atomic():
            delivery.status = 'PICKUP_STARTED'
            delivery.pickup_started_at = timezone.now()
            delivery.save()

            delivery.donation.status = 'PICKUP_STARTED'
            delivery.donation.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='PICKUP_STARTED',
                level=1,
                reason=f"Volunteer {request.user.username} started heading to Donor pickup point."
            )

        Notification.objects.create(
            user=delivery.donation.donor,
            title="Volunteer On The Way for Pickup!",
            message=f"Volunteer {request.user.username} has started pickup for '{delivery.donation.food_name}'."
        )
        if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
            Notification.objects.create(
                user=delivery.donation.reservation.ngo,
                title="Volunteer Heading to Pickup",
                message=f"Volunteer {request.user.username} is on the way to collect '{delivery.donation.food_name}'."
            )

        messages.success(request, f"Pickup started for '{delivery.donation.food_name}'! Scan the Donor's QR code upon arrival.")
    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def start_delivery(request, delivery_id):
    """Step 3 of Assigned Task: Volunteer clicks Start Delivery after Food Collected -> OUT_FOR_DELIVERY / IN_TRANSIT."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    if request.method == 'POST':
        if delivery.status not in ('FOOD_COLLECTED', 'PICKED_UP') or not delivery.qr_verified_pickup:
            messages.error(request, "You must confirm food pickup via QR verification before starting delivery.")
            return redirect('volunteer_deliveries')

        with transaction.atomic():
            delivery.status = 'OUT_FOR_DELIVERY'
            delivery.save()

            delivery.donation.status = 'OUT_FOR_DELIVERY'
            delivery.donation.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='OUT_FOR_DELIVERY',
                level=1,
                reason="Volunteer departed pickup location and is Out for Delivery."
            )

        if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
            Notification.objects.create(
                user=delivery.donation.reservation.ngo,
                title="Food Out for Delivery!",
                message=f"Volunteer {request.user.username} is now Out for Delivery with '{delivery.donation.food_name}'. Live GPS tracking is active."
            )

        messages.success(request, f"Delivery started for '{delivery.donation.food_name}'! Follow navigation to the Food Recipient.")
        return redirect('volunteer_navigation', delivery_id=delivery.id)
    return redirect('volunteer_deliveries')


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries', block_get=True)
def report_problem(request, delivery_id):
    """Allows volunteer to report delivery obstacles and triggers Admin notification & recovery."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)
    if delivery.status in ('DELIVERED', 'COLLECTED'):
        messages.error(request, "Cannot report an issue on an already completed delivery.")
        return redirect('volunteer_deliveries')

    if request.method == 'POST':
        issue_type = request.POST.get('issue_type', 'Other delivery issue').strip()
        issue_notes = request.POST.get('issue_notes', '').strip()
        request_reassignment = request.POST.get('request_reassignment') == '1' or issue_type in (
            'Vehicle problem', 'Unable to reach Donor'
        )

        with transaction.atomic():
            delivery.issue_type = issue_type
            delivery.issue_notes = issue_notes
            if not delivery.qr_verified_pickup and request_reassignment:
                delivery.status = 'DELIVERY_AT_RISK'
            delivery.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='ISSUE_REPORTED',
                level=delivery.current_recovery_level,
                reason=issue_type,
                notes=issue_notes or "Reported by volunteer"
            )

        _notify_admins(
            title=f"Delivery Issue Reported ({delivery.donation.donation_code})",
            message=f"Volunteer {request.user.username} reported '{issue_type}' on Delivery #{delivery.id} ('{delivery.donation.food_name}'). Notes: {issue_notes or 'None'}"
        )

        if request_reassignment and not delivery.qr_verified_pickup:
            action_taken, next_candidate = trigger_reassignment_or_escalation(
                delivery, reason=f"Issue reported ({issue_type}): {issue_notes}"
            )
            if action_taken == 'REASSIGNED' and next_candidate:
                messages.warning(request, f"Issue logged. Recovery system reassigned delivery to backup volunteer ({next_candidate.username}).")
            else:
                messages.warning(request, "Issue logged and escalated to Administrator & alternative transport recovery.")
        else:
            messages.warning(request, f"Issue '{issue_type}' reported to Administrator. Please await instructions or coordinate safely.")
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
    ngo_name = "Food Recipient Center"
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

    if delivery.status in ('ASSIGNED', 'ACCEPTED', 'PICKUP_STARTED'):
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
@admin_verified_required(redirect_to='volunteer_deliveries')
def pickup_qr_scanner(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)

    if delivery.qr_verified_pickup or delivery.status in ('DELIVERED', 'COLLECTED'):
        messages.warning(request, f"Pickup QR has already been verified for '{delivery.donation.food_name}'.")
        return redirect('volunteer_deliveries')

    if request.method == 'POST':
        scanned_data = request.POST.get('qr_code_data', '').strip()
        if scanned_data and scanned_data != 'simulated':
            expected_token = f"Donation_ID:{delivery.donation.id}"
            if expected_token not in scanned_data and str(delivery.donation.id) not in scanned_data and (delivery.donation.donation_code or '') not in scanned_data:
                messages.error(request, f"Scanned QR Code does not match this donation (#{delivery.donation.id}: {delivery.donation.food_name}). Please scan the correct QR code.")
                return redirect('pickup_qr_scanner', delivery_id=delivery.id)

        next_stage = request.POST.get('next_stage', '').strip()
        now = timezone.now()

        with transaction.atomic():
            delivery = Delivery.objects.select_for_update().get(id=delivery.id)
            if delivery.qr_verified_pickup:
                messages.warning(request, "Pickup QR was already verified.")
                return redirect('volunteer_deliveries')

            delivery.picked_up_at = now
            delivery.qr_verified_pickup = True
            delivery.qr_verified_at = now

            if next_stage == 'collected':
                delivery.status = 'FOOD_COLLECTED'
                delivery.donation.status = 'FOOD_COLLECTED'
            else:
                delivery.status = 'IN_TRANSIT'
                delivery.donation.status = 'PICKED_UP'

            delivery.save()
            delivery.donation.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='FOOD_COLLECTED',
                level=1,
                reason=f"Pickup QR verified by volunteer {request.user.username}"
            )

        Notification.objects.create(
            user=delivery.donation.donor,
            title="Food Picked Up!",
            message=f"Your donation '{delivery.donation.food_name}' was picked up and QR-verified by volunteer {request.user.username}."
        )
        if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
            Notification.objects.create(
                user=delivery.donation.reservation.ngo,
                title="Food Collected by Volunteer!",
                message=f"'{delivery.donation.food_name}' has been collected by volunteer {request.user.username} and is heading to your center."
            )

        messages.success(request, f"Pickup QR verified! Food '{delivery.donation.food_name}' collected.")
        return redirect('volunteer_deliveries')

    next_stage = request.GET.get('next_stage', '')
    return render(request, 'volunteer/qr_scanner.html', {'delivery': delivery, 'scan_type': 'pickup', 'next_stage': next_stage})


@login_required
@admin_verified_required(redirect_to='volunteer_deliveries')
def delivery_qr_scanner(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user)

    if delivery.status in ('DELIVERED', 'COLLECTED') or delivery.qr_verified_delivery:
        messages.warning(request, "This delivery has already been completed and verified via QR.")
        return redirect('delivery_success', delivery_id=delivery.id)

    if request.method == 'POST':
        scanned_data = request.POST.get('qr_code_data', '').strip()
        if scanned_data and scanned_data != 'simulated':
            expected_token = f"Donation_ID:{delivery.donation.id}"
            if expected_token not in scanned_data and str(delivery.donation.id) not in scanned_data and (delivery.donation.donation_code or '') not in scanned_data:
                messages.error(request, f"Scanned QR Code does not match delivery for donation #{delivery.donation.id}. Please scan the correct QR code.")
                return redirect('delivery_qr_scanner', delivery_id=delivery.id)

        now = timezone.now()
        with transaction.atomic():
            delivery = Delivery.objects.select_for_update().get(id=delivery.id)
            if delivery.status == 'DELIVERED':
                messages.warning(request, "Delivery already completed.")
                return redirect('delivery_success', delivery_id=delivery.id)

            delivery.status = 'DELIVERED'
            delivery.delivered_at = now
            delivery.qr_verified_delivery = True
            delivery.qr_verified_at = now
            delivery.save()

            delivery.donation.status = 'DELIVERED'
            delivery.donation.save()

            if hasattr(delivery.donation, 'reservation'):
                delivery.donation.reservation.status = 'DELIVERED'
                delivery.donation.reservation.save(update_fields=['status'])

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=request.user,
                action='QR_VERIFIED',
                level=1,
                reason="Delivery verified via QR handover"
            )

        # Credit reward points strictly once on backend after QR verification
        award_volunteer_delivery_reward(delivery, verified_by_user=request.user)

        Notification.objects.create(
            user=delivery.donation.donor,
            title="Donation Delivered!",
            message=f"Your donation '{delivery.donation.food_name}' has been safely delivered by {request.user.username}."
        )
        if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
            Notification.objects.create(
                user=delivery.donation.reservation.ngo,
                title="Food Delivery Completed!",
                message=f"'{delivery.donation.food_name}' has been delivered and QR-verified."
            )

        messages.success(request, 'Delivery verified successfully via QR Scan! Reward points credited and certificate generated.')
        return redirect('delivery_success', delivery_id=delivery.id)

    return render(request, 'volunteer/qr_scanner.html', {'delivery': delivery, 'scan_type': 'delivery'})


@login_required
def delivery_success(request, delivery_id):
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    delivery = get_object_or_404(Delivery, id=delivery_id, volunteer=request.user, status='DELIVERED')
    reward_tx = getattr(delivery, 'reward_transaction', None)
    return render(request, 'volunteer/certificate.html', {'delivery': delivery, 'reward_tx': reward_tx})


@login_required
def volunteer_rewards(request):
    """My Rewards Dashboard: displays backend-calculated reward points, urgent/on-time counts, history, leaderboard."""
    if request.user.role != 'VOLUNTEER':
        return redirect('dashboard_home')

    transactions = VolunteerRewardTransaction.objects.filter(
        volunteer=request.user, status='CREDITED'
    ).select_related('delivery', 'delivery__donation').order_by('-created_at')

    total_points = transactions.aggregate(total=Sum('total_points'))['total'] or 0
    total_completed = Delivery.objects.filter(volunteer=request.user, status='DELIVERED').count()
    urgent_completed = transactions.filter(urgency_tier__in=['CRITICAL', 'HIGH']).count()
    on_time_completed = transactions.filter(is_on_time=True).count()

    # Leaderboard across active volunteers
    leaderboard_rows = (
        CustomUser.objects.filter(role='VOLUNTEER', is_active=True)
        .annotate(
            total_pts=Sum('reward_transactions__total_points', filter=Q(reward_transactions__status='CREDITED')),
            verified_count=Count('reward_transactions', filter=Q(reward_transactions__status='CREDITED')),
        )
        .select_related('volunteer_profile')
    )
    leaderboard = sorted(
        [
            {
                'username': v.username,
                'points': v.total_pts or 0,
                'deliveries': v.verified_count or 0,
                'trust_score': v.volunteer_profile.trust_score if hasattr(v, 'volunteer_profile') else 100,
                'is_self': v.id == request.user.id,
            }
            for v in leaderboard_rows
        ],
        key=lambda x: (x['points'], x['deliveries']),
        reverse=True,
    )

    return render(request, 'volunteer/rewards.html', {
        'total_points': total_points,
        'total_completed': total_completed,
        'urgent_completed': urgent_completed,
        'on_time_completed': on_time_completed,
        'transactions': transactions,
        'leaderboard': leaderboard,
    })
