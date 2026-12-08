"""
FoodBridge AI - Reusable Donation Priority Calculation Service
--------------------------------------------------------------
Computes normalized 0-100 priority scores using:
  - Recipient Urgency: 30%
  - Food Safety and Remaining Time: 25%
  - Distance and Travel Time: 20%
  - Quantity Compatibility: 15%
  - Volunteer Availability: 10% (delivery-method-specific: no penalty for self-transport/self-collection)

Food safety (pickup_deadline > now) is a mandatory eligibility gate.
"""

import math
import re
from django.utils import timezone
from ai_module.utils import predict_freshness, predict_demand_score


def haversine_km(lat1, lon1, lat2, lon2):
    try:
        R = 6371.0
        dLat = math.radians(float(lat2) - float(lat1))
        dLon = math.radians(float(lon2) - float(lon1))
        a = (
            math.sin(dLat / 2) ** 2
            + math.cos(math.radians(float(lat1)))
            * math.cos(math.radians(float(lat2)))
            * math.sin(dLon / 2) ** 2
        )
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return round(R * c, 2)
    except Exception:
        return 5.0


def parse_numeric_quantity(qty_str):
    if not qty_str:
        return 10.0
    match = re.search(r'(\d+(?:\.\d+)?)', str(qty_str))
    if match:
        try:
            return max(1.0, float(match.group(1)))
        except ValueError:
            pass
    return 10.0


def is_food_safe_eligible(donation):
    """Mandatory food safety eligibility gate."""
    if not donation or not donation.pickup_deadline:
        return False
    return donation.pickup_deadline > timezone.now()


def compute_priority_breakdown(donation, recipient_user=None, food_request=None):
    """
    Returns a detailed dictionary with eligibility, normalized factor scores (0-100),
    delivery-method-specific weighting, and final priority_score (0-100).
    """
    now = timezone.now()

    # Mandatory Food Safety Gate
    if not is_food_safe_eligible(donation):
        return {
            'eligible': False,
            'reason': 'Safe consumption deadline has passed',
            'priority_score': 0.0,
            'urgency_score': 0.0,
            'safety_time_score': 0.0,
            'distance_score': 0.0,
            'quantity_score': 0.0,
            'volunteer_score': 0.0,
            'distance_km': None,
            'est_travel_mins': None,
            'urgency_label': 'EXPIRED',
        }

    # 1. Recipient Urgency (30%)
    urgency_map = {'CRITICAL': 100.0, 'HIGH': 80.0, 'MEDIUM': 55.0, 'LOW': 30.0}
    urgency_label = 'MEDIUM'
    if food_request is None and recipient_user is not None:
        from ngo.models import FoodRequest
        food_request = FoodRequest.objects.filter(
            recipient=recipient_user, is_active=True
        ).order_by('-updated_at').first()

    if food_request is None:
        # Check if any active critical/high food requests match category or exist globally
        from ngo.models import FoodRequest
        active_reqs = FoodRequest.objects.filter(is_active=True, status__in=['OPEN', 'MATCHED'])
        if active_reqs.filter(urgency='CRITICAL').exists():
            urgency_label = 'CRITICAL'
        elif active_reqs.filter(urgency='HIGH').exists():
            urgency_label = 'HIGH'
        elif hasattr(donation, 'reservation') and donation.reservation.ngo:
            req = FoodRequest.objects.filter(
                recipient=donation.reservation.ngo, is_active=True
            ).first()
            if req:
                food_request = req
                urgency_label = req.urgency
    else:
        urgency_label = food_request.urgency

    urgency_score = urgency_map.get(urgency_label, 55.0)
    if food_request and getattr(food_request, 'current_food_availability', '') == 'CRITICAL_EMPTY':
        urgency_score = min(100.0, urgency_score + 10.0)

    # 2. Food Safety & Remaining Time (25%)
    hours_left = max(0.0, (donation.pickup_deadline - now).total_seconds() / 3600.0)
    if hours_left <= 2.0:
        time_urgency = 100.0
    elif hours_left <= 4.0:
        time_urgency = 88.0
    elif hours_left <= 8.0:
        time_urgency = 72.0
    elif hours_left <= 16.0:
        time_urgency = 55.0
    elif hours_left <= 24.0:
        time_urgency = 40.0
    else:
        time_urgency = 25.0

    freshness = donation.freshness_score
    if freshness is None:
        freshness = predict_freshness(donation.category, donation.preparation_time)
    freshness_pct = min(100.0, max(0.0, float(freshness) * 100.0 if float(freshness) <= 1.0 else float(freshness)))
    safety_time_score = round((time_urgency * 0.65) + (freshness_pct * 0.35), 2)

    # 3. Distance & Travel Time (20%)
    if recipient_user is not None:
        r_lat = recipient_user.latitude or 13.0827
        r_lng = recipient_user.longitude or 80.2707
    elif hasattr(donation, 'reservation') and donation.reservation.ngo:
        r_lat = donation.reservation.ngo.latitude or 13.0827
        r_lng = donation.reservation.ngo.longitude or 80.2707
    else:
        r_lat = donation.get_latitude
        r_lng = donation.get_longitude

    dist_km = haversine_km(donation.get_latitude, donation.get_longitude, r_lat, r_lng)
    est_travel_mins = max(5, int(dist_km * 3.0 + 5))
    distance_score = round(max(10.0, min(100.0, 100.0 - (dist_km * 3.5))), 2)

    # 4. Quantity Compatibility (15%)
    don_qty = parse_numeric_quantity(donation.quantity)
    if food_request is not None:
        req_qty = parse_numeric_quantity(food_request.quantity_needed)
        ratio = min(don_qty, req_qty) / max(don_qty, req_qty)
        quantity_score = round(max(25.0, min(100.0, ratio * 100.0)), 2)
    else:
        # Higher viable surplus quantity gets reasonable baseline compatibility
        quantity_score = round(min(100.0, 50.0 + min(50.0, don_qty)), 2)

    # 5. Volunteer Availability (10%) - delivery-method-specific!
    delivery_method = getattr(donation, 'delivery_method', 'VOLUNTEER_DELIVERY') or 'VOLUNTEER_DELIVERY'
    if delivery_method in ('DONOR_SELF_TRANSPORT', 'RECIPIENT_SELF_COLLECTION'):
        # Self-transport and self-collection do not require a volunteer; do not penalize!
        volunteer_score = 100.0
    else:
        from users.models import CustomUser
        avail_count = CustomUser.objects.filter(
            role='VOLUNTEER', is_active=True, volunteer_profile__is_available=True
        ).count()
        if avail_count >= 3:
            volunteer_score = 100.0
        elif avail_count == 2:
            volunteer_score = 85.0
        elif avail_count == 1:
            volunteer_score = 65.0
        else:
            volunteer_score = 25.0

    # Weighted composite score (0 - 100)
    final_score = (
        (urgency_score * 0.30)
        + (safety_time_score * 0.25)
        + (distance_score * 0.20)
        + (quantity_score * 0.15)
        + (volunteer_score * 0.10)
    )
    final_score = round(min(100.0, max(0.0, final_score)), 2)

    return {
        'eligible': True,
        'priority_score': final_score,
        'urgency_score': round(urgency_score, 2),
        'safety_time_score': safety_time_score,
        'distance_score': distance_score,
        'quantity_score': quantity_score,
        'volunteer_score': volunteer_score,
        'distance_km': dist_km,
        'est_travel_mins': est_travel_mins,
        'urgency_label': urgency_label,
    }


def recalculate_donation_priority(donation, recipient_user=None, food_request=None, save=True):
    """Recalculates freshness, demand, and weighted priority_score server-side."""
    donation.freshness_score = predict_freshness(donation.category, donation.preparation_time)
    if donation.demand_score is None:
        donation.demand_score = predict_demand_score(donation.pickup_location)
    breakdown = compute_priority_breakdown(
        donation, recipient_user=recipient_user, food_request=food_request
    )
    donation.priority_score = breakdown['priority_score']
    if save and donation.pk:
        donation.save(update_fields=['freshness_score', 'demand_score', 'priority_score'])
    return breakdown
