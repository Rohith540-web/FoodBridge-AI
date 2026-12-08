import math
from datetime import timedelta
from django.utils import timezone
from django.db import transaction
from django.db.models import Count, Q

from users.models import CustomUser
from notifications.models import Notification
from .models import Delivery, DeliveryRecoveryLog, DeliveryRescueConfig


def calculate_distance_km(lat1, lon1, lat2, lon2):
    try:
        R = 6371  # Earth radius in km
        dLat = math.radians(float(lat2) - float(lat1))
        dLon = math.radians(float(lon2) - float(lon1))
        a = math.sin(dLat / 2) * math.sin(dLat / 2) + \
            math.cos(math.radians(float(lat1))) * math.cos(math.radians(float(lat2))) * \
            math.sin(dLon / 2) * math.sin(dLon / 2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return round(R * c, 1)
    except Exception:
        return 5.0


def evaluate_volunteer_candidates(donation, exclude_user_ids=None):
    """
    Ranks eligible, verified, and available volunteers for the given donation.
    Evaluates:
      1. Distance from donor location
      2. Estimated arrival time
      3. Active assignments count (workload balancing)
      4. Volunteer trust score and reliability
      5. Safe distribution window of food
    """
    if exclude_user_ids is None:
        exclude_user_ids = []

    donor_lat = donation.get_latitude
    donor_lng = donation.get_longitude

    # Find candidate volunteers
    volunteers = CustomUser.objects.filter(
        role='VOLUNTEER',
        is_active=True,
    ).exclude(
        id__in=exclude_user_ids
    ).select_related('volunteer_profile')

    # Filter by profile availability if profile exists
    candidates = []
    for vol in volunteers:
        profile = getattr(vol, 'volunteer_profile', None)
        # Check explicit availability toggle
        if profile and not profile.is_available:
            continue

        # Count active deliveries
        active_count = Delivery.objects.filter(
            volunteer=vol,
            status__in=['ASSIGNED', 'AWAITING_ACCEPTANCE', 'IN_TRANSIT']
        ).count()

        # Prevent overburdening volunteers with >= 3 concurrent deliveries
        if active_count >= 3:
            continue

        vol_lat = vol.latitude or 13.0827
        vol_lng = vol.longitude or 80.2707
        dist_km = calculate_distance_km(donor_lat, donor_lng, vol_lat, vol_lng)

        # Estimated arrival time: ~3 mins per km driving in city + 5 mins prep
        eta_mins = int(dist_km * 3 + 5)

        trust_score = profile.trust_score if profile else 100

        # Proximity score (0-100)
        dist_score = max(0, min(100, int(100 - (dist_km * 4))))

        # Workload score (0-100)
        workload_score = max(0, 100 - (active_count * 30))

        # Composite Ranking Score (0-100)
        # 40% Trust Score + 40% Proximity + 20% Workload
        composite_score = (trust_score * 0.4) + (dist_score * 0.4) + (workload_score * 0.2)

        candidates.append({
            'volunteer': vol,
            'dist_km': dist_km,
            'eta_mins': eta_mins,
            'trust_score': trust_score,
            'active_deliveries': active_count,
            'score': round(composite_score, 1),
            'vehicle_type': profile.vehicle_type if profile else 'Bike',
            'vehicle_capacity': profile.vehicle_capacity if profile else '50 kg',
        })

    # Sort descending by composite ranking score
    candidates.sort(key=lambda c: c['score'], reverse=True)
    return candidates


def assign_candidate_with_timer(delivery, volunteer, reason="Initial volunteer assignment"):
    """
    Assigns a volunteer with an active rescue countdown timer.
    Transitions status to AWAITING_ACCEPTANCE and dispatches notifications.
    """
    config = DeliveryRescueConfig.get_config()
    timeout_secs = config.response_timeout_seconds

    deadline = timezone.now() + timedelta(seconds=timeout_secs)

    with transaction.atomic():
        delivery = Delivery.objects.select_for_update().get(id=delivery.id)
        delivery.volunteer = volunteer
        delivery.status = 'AWAITING_ACCEPTANCE'
        delivery.acceptance_deadline = deadline
        delivery.reassignment_count += 1
        delivery.current_recovery_level = 1
        delivery.transport_type = 'VOLUNTEER'
        delivery.save()

        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=volunteer,
            action='ASSIGNED',
            level=1,
            reason=reason,
            notes=f"Response timer set for {timeout_secs}s (Deadline: {deadline.strftime('%H:%M:%S')})"
        )

    # 1. Notify Volunteer
    mins = max(1, timeout_secs // 60)
    Notification.objects.create(
        user=volunteer,
        title="New Food Rescue Assignment!",
        message=f"You have been assigned to rescue '{delivery.donation.food_name}' ({delivery.donation.quantity}). Please accept or reject within {mins} minutes!"
    )

    # 2. Notify Donor
    Notification.objects.create(
        user=delivery.donation.donor,
        title="Volunteer Assigned for Pickup",
        message=f"Volunteer {volunteer.username} has been assigned to pick up '{delivery.donation.food_name}'. Waiting for acceptance confirmation."
    )

    # 3. Notify Food Recipient
    if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
        Notification.objects.create(
            user=delivery.donation.reservation.ngo,
            title="Volunteer Assigned to Your Food Rescue",
            message=f"Volunteer {volunteer.username} has been assigned to deliver '{delivery.donation.food_name}' to your center."
        )

    return delivery


def trigger_reassignment_or_escalation(delivery, reason="Volunteer became unavailable"):
    """
    Orchestrates the Multi-Level Delivery Recovery Pipeline:
      Level 1: Reassign to next best backup volunteer.
      Level 2 & 3: Fallback to Donor Self-Delivery and Food Recipient-Owned Transport.
      Level 5: Admin Emergency Intervention.
    """
    with transaction.atomic():
        delivery = Delivery.objects.select_for_update().get(id=delivery.id)
        donation = delivery.donation

        # Food Safety & Urgency Protection:
        # Check safe distribution deadline
        now = timezone.now()
        safe_deadline = donation.pickup_deadline
        is_urgently_expiring = False
        if safe_deadline and (safe_deadline - now).total_seconds() < 1800:  # < 30 minutes
            is_urgently_expiring = True

        # Find previously attempted volunteers to exclude
        attempted_ids = list(
            delivery.recovery_logs.filter(
                action__in=['ASSIGNED', 'REJECTED', 'TIMEOUT', 'CANCELLED']
            ).values_list('volunteer_id', flat=True)
        )
        if delivery.volunteer_id:
            attempted_ids.append(delivery.volunteer_id)
        attempted_ids = list(set([uid for uid in attempted_ids if uid is not None]))

        # Search for eligible backup volunteers
        candidates = evaluate_volunteer_candidates(donation, exclude_user_ids=attempted_ids)
        config = DeliveryRescueConfig.get_config()

        # If safe deadline has already passed, critically close (<30m), max attempts reached, or level >= 4
        if is_urgently_expiring or delivery.reassignment_count >= config.max_reassignment_attempts or not candidates or delivery.current_recovery_level >= 4:
            # Escalate to Level 5: Admin Intervention Required
            delivery.status = 'ADMIN_INTERVENTION_REQUIRED'
            delivery.current_recovery_level = 5
            delivery.acceptance_deadline = None
            delivery.cancellation_reason = reason
            delivery.save()

            DeliveryRecoveryLog.objects.create(
                delivery=delivery,
                volunteer=delivery.volunteer,
                action='ADMIN_ESCALATION',
                level=5,
                reason=reason,
                notes=f"No backup volunteers available (Attempted {len(attempted_ids)}). Escalated for Admin intervention."
            )

            # Notify Administrator
            admin_users = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
            for adm in admin_users:
                Notification.objects.create(
                    user=adm,
                    title="🚨 Urgent: Delivery Recovery Emergency Intervention!",
                    message=f"Delivery #{delivery.id} for '{donation.food_name}' has no available volunteers ({reason}). Immediate admin intervention required!"
                )

            # Notify Donor & Recipient of fallback availability
            Notification.objects.create(
                user=donation.donor,
                title="Delivery At Risk - Self-Delivery Option Available",
                message=f"The assigned volunteer for '{donation.food_name}' is unavailable. You can now opt for Donor Self-Delivery on your dashboard to save this donation."
            )
            if hasattr(donation, 'reservation') and donation.reservation.ngo:
                Notification.objects.create(
                    user=donation.reservation.ngo,
                    title="Delivery At Risk - Recipient Transport Option",
                    message=f"Volunteer delivery for '{donation.food_name}' encountered delays. You can arrange Recipient-Owned Transportation on your dashboard."
                )

            return 'ESCALATED_TO_ADMIN', None

        # Level 1: Assign next ranked volunteer
        next_candidate = candidates[0]['volunteer']
        delivery.status = 'REASSIGNMENT_IN_PROGRESS'
        delivery.current_recovery_level = 1
        delivery.save()

        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=next_candidate,
            action='REASSIGNED',
            level=1,
            reason=reason,
            notes=f"Reassigned to candidate {next_candidate.username} (Rank Score: {candidates[0]['score']})"
        )

        # Assign with fresh rescue timer
        assign_candidate_with_timer(delivery, next_candidate, reason=f"Backup Volunteer Reassignment: {reason}")
        return 'REASSIGNED', next_candidate


def check_all_pending_rescue_timers():
    """
    Idempotent background & request-triggered checker for expired acceptance timers.
    Automatically identifies timed-out assignments and triggers recovery.
    """
    now = timezone.now()
    expired_deliveries = Delivery.objects.filter(
        status='AWAITING_ACCEPTANCE',
        acceptance_deadline__isnull=False,
        acceptance_deadline__lte=now
    )

    processed_count = 0
    for delivery in expired_deliveries:
        with transaction.atomic():
            deliv = Delivery.objects.select_for_update().filter(id=delivery.id).first()
            if not deliv or deliv.status != 'AWAITING_ACCEPTANCE' or not deliv.acceptance_deadline or deliv.acceptance_deadline > now:
                continue

            timed_out_vol = deliv.volunteer

            # Record timeout
            DeliveryRecoveryLog.objects.create(
                delivery=deliv,
                volunteer=timed_out_vol,
                action='TIMEOUT',
                level=deliv.current_recovery_level,
                reason="Volunteer did not accept within the configured response period"
            )

            # Penalty: slight trust score adjustment
            if timed_out_vol and hasattr(timed_out_vol, 'volunteer_profile'):
                prof = timed_out_vol.volunteer_profile
                prof.late_deliveries += 1
                prof.trust_score = max(50, prof.trust_score - 2)
                prof.save(update_fields=['late_deliveries', 'trust_score'])

                Notification.objects.create(
                    user=timed_out_vol,
                    title="Delivery Assignment Expired",
                    message=f"Your acceptance window for '{deliv.donation.food_name}' expired. The task has been automatically reassigned to another volunteer."
                )

            # Trigger reassignment
            trigger_reassignment_or_escalation(deliv, reason=f"Timeout: {timed_out_vol.username if timed_out_vol else 'Volunteer'} failed to accept in time")
            processed_count += 1

    return processed_count


def assign_donor_self_delivery(delivery, vehicle_info, vehicle_reg="", est_departure=None, est_arrival=None, contact_name="", contact_phone="", driver_notes=""):
    """Level 2: Donor arranges direct self-delivery using their own vehicle."""
    with transaction.atomic():
        delivery = Delivery.objects.select_for_update().get(id=delivery.id)
        delivery.volunteer = None
        delivery.status = 'DONOR_SELF_DELIVERY'
        delivery.transport_type = 'DONOR'
        delivery.current_recovery_level = 2
        delivery.acceptance_deadline = None
        delivery.vehicle_info = vehicle_info
        delivery.vehicle_registration = vehicle_reg
        delivery.estimated_departure = est_departure
        delivery.estimated_arrival = est_arrival
        delivery.transport_contact_name = contact_name or delivery.donation.donor.username
        delivery.transport_contact_phone = contact_phone or (delivery.donation.donor.phone_number or '')
        delivery.driver_notes = driver_notes
        delivery.save()

        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=None,
            action='DONOR_SELF_DELIVERY',
            level=2,
            reason="Donor selected self-delivery option",
            notes=f"Vehicle: {vehicle_info} | Departure: {est_departure} | Contact: {delivery.transport_contact_phone}"
        )

    # Notify Recipient
    if hasattr(delivery.donation, 'reservation') and delivery.donation.reservation.ngo:
        recipient = delivery.donation.reservation.ngo
        Notification.objects.create(
            user=recipient,
            title="Donor Self-Delivery Scheduled!",
            message=f"Great news! Donor {delivery.donation.donor.username} is personally delivering '{delivery.donation.food_name}' to your center via {vehicle_info}."
        )

    # Notify Admin
    admin_users = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
    for adm in admin_users:
        Notification.objects.create(
            user=adm,
            title="Delivery Recovery: Donor Self-Delivery",
            message=f"Delivery #{delivery.id} recovered via Donor Self-Delivery ({delivery.donation.donor.username})."
        )

    return delivery


def assign_recipient_self_delivery(delivery, vehicle_info, vehicle_reg="", est_departure=None, est_arrival=None, contact_name="", contact_phone="", driver_notes=""):
    """Level 3: Food Recipient arranges direct pickup using their own vehicle."""
    with transaction.atomic():
        delivery = Delivery.objects.select_for_update().get(id=delivery.id)
        delivery.volunteer = None
        delivery.status = 'FOOD_RECIPIENT_SELF_DELIVERY'
        delivery.transport_type = 'RECIPIENT'
        delivery.current_recovery_level = 3
        delivery.acceptance_deadline = None
        delivery.vehicle_info = vehicle_info
        delivery.vehicle_registration = vehicle_reg
        delivery.estimated_departure = est_departure
        delivery.estimated_arrival = est_arrival
        recipient_user = delivery.donation.reservation.ngo if hasattr(delivery.donation, 'reservation') else None
        delivery.transport_contact_name = contact_name or (recipient_user.username if recipient_user else '')
        delivery.transport_contact_phone = contact_phone or ((recipient_user.phone_number if recipient_user else '') or '')
        delivery.driver_notes = driver_notes
        delivery.save()

        DeliveryRecoveryLog.objects.create(
            delivery=delivery,
            volunteer=None,
            action='RECIPIENT_SELF_DELIVERY',
            level=3,
            reason="Food Recipient arranged own transportation",
            notes=f"Vehicle: {vehicle_info} | Pickup: {est_departure} | Contact: {delivery.transport_contact_phone}"
        )

    # Notify Donor
    Notification.objects.create(
        user=delivery.donation.donor,
        title="Recipient Self-Pickup Scheduled!",
        message=f"Food Recipient organisation ({delivery.transport_contact_name}) is arriving with vehicle ({vehicle_info}) to collect '{delivery.donation.food_name}'."
    )

    # Notify Admin
    admin_users = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
    for adm in admin_users:
        Notification.objects.create(
            user=adm,
            title="Delivery Recovery: Recipient Transport",
            message=f"Delivery #{delivery.id} recovered via Recipient-Owned Transportation."
        )

    return delivery
