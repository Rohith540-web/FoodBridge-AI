"""
FoodBridge AI - Volunteer Reward Calculation & Audit Service
------------------------------------------------------------
Calculates and credits volunteer reward points exclusively on the backend
after successful QR-verified Volunteer Delivery. Guarantees idempotency
so points are never credited twice for the same delivery.
"""

from django.db import transaction
from django.utils import timezone
from notifications.models import Notification
from volunteer.models import Delivery, VolunteerRewardTransaction, RewardAuditLog


URGENCY_POINTS = {
    'CRITICAL': 50,
    'HIGH': 40,
    'NORMAL': 25,
}
ON_TIME_BONUS_POINTS = 10


def determine_urgency_tier(donation):
    """Determines reward urgency tier (CRITICAL / HIGH / NORMAL) for a donation."""
    # Check active food request of the matched recipient if any
    if hasattr(donation, 'reservation') and donation.reservation.ngo:
        from ngo.models import FoodRequest
        req = FoodRequest.objects.filter(
            recipient=donation.reservation.ngo, is_active=True
        ).order_by('-updated_at').first()
        if req:
            if req.urgency == 'CRITICAL':
                return 'CRITICAL'
            if req.urgency == 'HIGH':
                return 'HIGH'

    score = donation.priority_score or 0
    if score >= 82:
        return 'CRITICAL'
    if score >= 65:
        return 'HIGH'
    return 'NORMAL'


def preview_expected_reward(donation):
    """Returns expected reward breakdown dict for display on Volunteer cards."""
    tier = determine_urgency_tier(donation)
    base = URGENCY_POINTS.get(tier, 25)
    return {
        'urgency_tier': tier,
        'base_points': base,
        'on_time_bonus': ON_TIME_BONUS_POINTS,
        'max_points': base + ON_TIME_BONUS_POINTS,
    }


def award_volunteer_delivery_reward(delivery, verified_by_user=None):
    """
    Credits reward points exactly once for a QR-verified Volunteer Delivery.
    Never credits rewards for Donor Self-Transport or Recipient Self-Collection.
    Returns (transaction_obj, created_bool, message).
    """
    if not delivery:
        return None, False, "Delivery record not found."

    donation = delivery.donation

    # Ensure Volunteer Delivery workflow only
    if delivery.transport_type != 'VOLUNTEER' or donation.delivery_method != 'VOLUNTEER_DELIVERY':
        RewardAuditLog.objects.create(
            volunteer=delivery.volunteer,
            delivery=delivery,
            event_type='SUSPICIOUS_ATTEMPT',
            points_involved=0,
            detail=f"Reward blocked: delivery #{delivery.id} used non-volunteer method ({delivery.transport_type} / {donation.delivery_method})."
        )
        return None, False, "No volunteer reward points issued for self-transport or self-collection."

    if not delivery.volunteer:
        return None, False, "No volunteer assigned to this delivery."

    # Must be QR-verified and DELIVERED
    if not delivery.qr_verified_delivery or delivery.status != 'DELIVERED':
        RewardAuditLog.objects.create(
            volunteer=delivery.volunteer,
            delivery=delivery,
            event_type='SUSPICIOUS_ATTEMPT',
            points_involved=0,
            detail=f"Unverified reward attempt on delivery #{delivery.id} (status={delivery.status}, qr_verified={delivery.qr_verified_delivery})."
        )
        return None, False, "QR verification is required before issuing reward points."

    with transaction.atomic():
        locked_delivery = Delivery.objects.select_for_update().get(id=delivery.id)

        existing = VolunteerRewardTransaction.objects.filter(delivery=locked_delivery).first()
        if existing:
            RewardAuditLog.objects.create(
                volunteer=locked_delivery.volunteer,
                delivery=locked_delivery,
                event_type='DUPLICATE_BLOCKED',
                points_involved=existing.total_points,
                detail=f"Blocked duplicate reward credit attempt for Delivery #{locked_delivery.id} (by {verified_by_user.username if verified_by_user else 'system'})."
            )
            return existing, False, "Reward points already credited for this delivery."

        tier = determine_urgency_tier(donation)
        base_pts = URGENCY_POINTS.get(tier, 25)
        delivered_time = locked_delivery.delivered_at or timezone.now()
        is_on_time = bool(donation.pickup_deadline and delivered_time <= donation.pickup_deadline)
        bonus_pts = ON_TIME_BONUS_POINTS if is_on_time else 0
        total_pts = base_pts + bonus_pts

        tx = VolunteerRewardTransaction.objects.create(
            volunteer=locked_delivery.volunteer,
            delivery=locked_delivery,
            urgency_tier=tier,
            base_points=base_pts,
            on_time_bonus=bonus_pts,
            total_points=total_pts,
            is_on_time=is_on_time,
            status='CREDITED',
            notes=f"Verified via QR handover ({tier} urgency{', On-Time +10' if is_on_time else ''}).",
        )

        # Update VolunteerProfile stats
        vol_profile = getattr(locked_delivery.volunteer, 'volunteer_profile', None)
        if vol_profile:
            vol_profile.successful_deliveries += 1
            vol_profile.trust_score = min(100, vol_profile.trust_score + 2)
            vol_profile.save(update_fields=['successful_deliveries', 'trust_score'])

        RewardAuditLog.objects.create(
            volunteer=locked_delivery.volunteer,
            delivery=locked_delivery,
            event_type='CREDITED',
            points_involved=total_pts,
            detail=f"Credited +{total_pts} pts ({tier}: {base_pts} + On-Time: {bonus_pts}) for Delivery #{locked_delivery.id}."
        )

    Notification.objects.create(
        user=locked_delivery.volunteer,
        title=f"+{total_pts} Reward Points Credited!",
        message=f"You earned {total_pts} points ({tier} urgency{', +10 on-time bonus' if is_on_time else ''}) for QR-verified delivery of '{donation.food_name}'."
    )

    return tx, True, f"Credited {total_pts} reward points."
