from django.db import models
from django.conf import settings
from django.utils import timezone
from donations.models import Donation

class Delivery(models.Model):
    STATUS_CHOICES = (
        ('PENDING_ASSIGNMENT', 'Pending Assignment'),
        ('ASSIGNED', 'Assigned'),
        ('AWAITING_ACCEPTANCE', 'Awaiting Acceptance'),
        ('VOLUNTEER_UNAVAILABLE', 'Volunteer Unavailable'),
        ('DELIVERY_AT_RISK', 'Delivery At Risk'),
        ('REASSIGNMENT_IN_PROGRESS', 'Reassignment In Progress'),
        ('DONOR_SELF_DELIVERY', 'Donor Self-Delivery'),
        ('FOOD_RECIPIENT_SELF_DELIVERY', 'Food Recipient Self-Delivery'),
        ('BACKUP_TRANSPORT_ASSIGNED', 'Backup Transport Assigned'),
        ('PICKED_UP', 'Picked Up'),
        ('IN_TRANSIT', 'In Transit'),
        ('DELIVERED', 'Delivered'),
        ('ADMIN_INTERVENTION_REQUIRED', 'Admin Intervention Required'),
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

    # Timestamps
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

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
