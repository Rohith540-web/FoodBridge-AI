from django.db import models
from django.conf import settings
from django.utils import timezone
from donations.models import Donation

class Delivery(models.Model):
    STATUS_CHOICES = (
        ('PENDING_ASSIGNMENT', 'Pending Assignment'),
        ('ASSIGNED', 'Assigned'),
        ('ACCEPTED', 'Accepted'),
        ('AWAITING_ACCEPTANCE', 'Awaiting Acceptance'),
        ('PICKUP_STARTED', 'Pickup Started'),
        ('FOOD_COLLECTED', 'Food Collected'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('VOLUNTEER_UNAVAILABLE', 'Volunteer Unavailable'),
        ('DELIVERY_AT_RISK', 'Delivery At Risk'),
        ('REASSIGNMENT_IN_PROGRESS', 'Reassignment In Progress'),
        ('DONOR_SELF_DELIVERY', 'Donor Self-Delivery'),
        ('FOOD_RECIPIENT_SELF_DELIVERY', 'Food Recipient Self-Delivery'),
        ('BACKUP_TRANSPORT_ASSIGNED', 'Backup Transport Assigned'),
        ('PICKED_UP', 'Picked Up'),
        ('IN_TRANSIT', 'In Transit'),
        ('DELIVERED', 'Delivered'),
        ('COLLECTED', 'Collected'),
        ('ADMIN_INTERVENTION_REQUIRED', 'Admin Intervention Required'),
        ('FAILED', 'Failed'),
        ('REJECTED', 'Rejected'),
        ('CANCELLED', 'Cancelled'),
    )

    TRANSPORT_TYPES = (
        ('VOLUNTEER', 'Volunteer Delivery'),
        ('DONOR', 'Donor Self-Delivery'),
        ('RECIPIENT', 'Food Recipient Transport'),
        ('BACKUP_TRANSPORTER', 'Backup Transporter'),
    )

    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='deliveries'
    )
    donation = models.OneToOneField(Donation, on_delete=models.CASCADE, related_name='delivery')
    status = models.CharField(max_length=35, choices=STATUS_CHOICES, default='ASSIGNED')
    transport_type = models.CharField(max_length=30, choices=TRANSPORT_TYPES, default='VOLUNTEER')

    # Rescue Timer & Reassignment
    assigned_at = models.DateTimeField(auto_now_add=True)
    acceptance_deadline = models.DateTimeField(null=True, blank=True)
    reassignment_count = models.IntegerField(default=0)
    current_recovery_level = models.IntegerField(default=1)  # 1: Vol, 2: Donor, 3: Recipient, 4: Backup, 5: Admin
    cancellation_reason = models.TextField(blank=True, null=True)

    # Multi-Level Transportation Details
    vehicle_info = models.CharField(max_length=255, blank=True, null=True)
    vehicle_registration = models.CharField(max_length=100, blank=True, null=True)
    estimated_departure = models.DateTimeField(null=True, blank=True)
    estimated_arrival = models.DateTimeField(null=True, blank=True)
    transport_contact_name = models.CharField(max_length=150, blank=True, null=True)
    transport_contact_phone = models.CharField(max_length=50, blank=True, null=True)
    driver_notes = models.TextField(blank=True, null=True)

    # Timestamps & QR Verification
    pickup_started_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    qr_verified_pickup = models.BooleanField(default=False)
    qr_verified_delivery = models.BooleanField(default=False)
    qr_verified_at = models.DateTimeField(null=True, blank=True)
    issue_type = models.CharField(max_length=100, blank=True, default='')
    issue_notes = models.TextField(blank=True, default='')

    def is_timer_active(self):
        return bool(
            self.status == 'AWAITING_ACCEPTANCE' and 
            self.acceptance_deadline and 
            self.acceptance_deadline > timezone.now()
        )

    def seconds_remaining(self):
        if not self.is_timer_active():
            return 0
        diff = (self.acceptance_deadline - timezone.now()).total_seconds()
        return max(0, int(diff))

    def __str__(self):
        vol_name = self.volunteer.username if self.volunteer else 'Unassigned'
        return f"Delivery for {self.donation.food_name} [{self.get_status_display()}] ({vol_name})"


class DeliveryRecoveryLog(models.Model):
    ACTION_CHOICES = (
        ('ASSIGNED', 'Volunteer Assigned'),
        ('ACCEPTED', 'Volunteer Accepted'),
        ('REJECTED', 'Volunteer Rejected'),
        ('PICKUP_STARTED', 'Pickup Started'),
        ('FOOD_COLLECTED', 'Food Collected'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('QR_VERIFIED', 'QR Verification Completed'),
        ('ISSUE_REPORTED', 'Delivery Issue Reported'),
        ('TIMEOUT', 'Acceptance Timeout'),
        ('CANCELLED', 'Assignment Cancelled'),
        ('REASSIGNED', 'Automatic Reassignment Triggered'),
        ('DONOR_SELF_DELIVERY', 'Donor Self-Delivery Selected'),
        ('RECIPIENT_SELF_DELIVERY', 'Recipient-Owned Transport Arranged'),
        ('BACKUP_TRANSPORT', 'Backup Transporter Engaged'),
        ('ADMIN_ESCALATION', 'Escalated to Administrator'),
        ('ADMIN_OVERRIDE', 'Administrator Manual Override'),
    )

    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='recovery_logs')
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='delivery_audit_logs'
    )
    action = models.CharField(max_length=50, choices=ACTION_CHOICES)
    level = models.IntegerField(default=1)
    reason = models.TextField(blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"[{self.timestamp.strftime('%H:%M:%S')}] {self.action} on Delivery #{self.delivery_id}"


class DeliveryRescueConfig(models.Model):
    response_timeout_seconds = models.IntegerField(
        default=300, help_text="Acceptance window in seconds for assigned volunteer (e.g., 300 = 5 mins)"
    )
    max_reassignment_attempts = models.IntegerField(
        default=3, help_text="Max alternative volunteers to attempt before escalating to Level 2"
    )
    auto_escalate = models.BooleanField(
        default=True, help_text="Automatically escalate to Donor/Recipient/Admin when volunteer fails"
    )
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_config(cls):
        config, _ = cls.objects.get_or_create(id=1)
        return config

    def __str__(self):
        return f"Rescue Config (Timeout: {self.response_timeout_seconds}s, Max Reassigns: {self.max_reassignment_attempts})"


class VolunteerRejection(models.Model):
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='rejected_donations'
    )
    donation = models.ForeignKey(Donation, on_delete=models.CASCADE, related_name='volunteer_rejections')
    reason = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('volunteer', 'donation')
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.volunteer.username} rejected {self.donation.food_name}"


class VolunteerRewardTransaction(models.Model):
    URGENCY_TIERS = (
        ('CRITICAL', 'Critical Urgency (50 pts)'),
        ('HIGH', 'High Urgency (40 pts)'),
        ('NORMAL', 'Normal Urgency (25 pts)'),
    )
    STATUS_CHOICES = (
        ('CREDITED', 'Credited'),
        ('ADJUSTED', 'Admin Adjusted'),
        ('REVOKED', 'Revoked'),
    )

    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reward_transactions'
    )
    delivery = models.OneToOneField(
        Delivery, on_delete=models.CASCADE, related_name='reward_transaction'
    )
    urgency_tier = models.CharField(max_length=20, choices=URGENCY_TIERS, default='NORMAL')
    base_points = models.IntegerField(default=25)
    on_time_bonus = models.IntegerField(default=0)
    total_points = models.IntegerField(default=25)
    is_on_time = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='CREDITED')
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"+{self.total_points} pts to {self.volunteer.username} (Delivery #{self.delivery_id})"


class RewardAuditLog(models.Model):
    EVENT_TYPES = (
        ('CREDITED', 'Reward Credited'),
        ('DUPLICATE_BLOCKED', 'Duplicate Attempt Blocked'),
        ('SUSPICIOUS_ATTEMPT', 'Suspicious Reward Attempt'),
        ('ADMIN_ADJUSTMENT', 'Admin Manual Adjustment'),
    )
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='reward_audit_logs'
    )
    delivery = models.ForeignKey(
        Delivery, null=True, blank=True, on_delete=models.SET_NULL, related_name='reward_audit_logs'
    )
    event_type = models.CharField(max_length=30, choices=EVENT_TYPES)
    points_involved = models.IntegerField(default=0)
    detail = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.event_type}] {self.points_involved} pts"
