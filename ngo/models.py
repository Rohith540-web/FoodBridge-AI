from django.db import models
from django.conf import settings
from donations.models import Donation

class Reservation(models.Model):
    TRANSPORT_CHOICES = (
        ('VOLUNTEER', 'Volunteer Delivery'),
        ('SELF_PICKUP', 'Recipient Self-Pickup'),
        ('DONOR_DELIVERY', 'Donor Self-Delivery'),
    )
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('CONFIRMED', 'Confirmed'),
        ('IN_PROGRESS', 'In Progress'),
        ('COLLECTED', 'Collected'),
        ('DELIVERED', 'Delivered'),
        ('CANCELLED', 'Cancelled'),
        ('REJECTED', 'Rejected'),
    )
    ngo = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reservations')
    donation = models.OneToOneField(Donation, on_delete=models.CASCADE, related_name='reservation')
    transport_mode = models.CharField(max_length=30, choices=TRANSPORT_CHOICES, default='VOLUNTEER')
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default='CONFIRMED')
    requested_quantity = models.CharField(max_length=100, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    donor_approved = models.BooleanField(default=True)
    donor_approved_at = models.DateTimeField(null=True, blank=True)
    reserved_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.donation.food_name} reserved by {self.ngo.username} ({self.get_transport_mode_display()})"


class FoodRequest(models.Model):
    URGENCY_CHOICES = (
        ('LOW', 'Low'),
        ('MEDIUM', 'Medium'),
        ('HIGH', 'High'),
        ('CRITICAL', 'Critical'),
    )
    STATUS_CHOICES = (
        ('OPEN', 'Open'),
        ('MATCHED', 'Matched'),
        ('FULFILLED', 'Fulfilled'),
        ('EXPIRED', 'Expired'),
    )
    FOOD_CATEGORY_CHOICES = (
        ('COOKED', 'Cooked Meals'),
        ('RAW', 'Raw Ingredients'),
        ('PACKAGED', 'Packaged Food'),
        ('BAKED', 'Baked Goods'),
        ('DAIRY', 'Dairy Products'),
        ('FRUITS_VEG', 'Fruits & Vegetables'),
        ('ANY', 'Any Food Type'),
    )
    AVAILABILITY_CHOICES = (
        ('CRITICAL_EMPTY', 'Critical / No Food Available'),
        ('LOW', 'Low (< 1 day supply)'),
        ('MODERATE', 'Moderate (1-2 days supply)'),
        ('SUFFICIENT', 'Sufficient (> 2 days supply)'),
    )
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='food_requests')
    food_category = models.CharField(max_length=50, choices=FOOD_CATEGORY_CHOICES, default='ANY')
    quantity_needed = models.CharField(max_length=100)
    num_beneficiaries = models.IntegerField(default=1)
    urgency = models.CharField(max_length=20, choices=URGENCY_CHOICES, default='MEDIUM')
    required_by = models.DateTimeField()
    receiving_location = models.TextField(blank=True, default='')
    current_food_availability = models.CharField(
        max_length=30, choices=AVAILABILITY_CHOICES, default='LOW', blank=True
    )
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='OPEN')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    matched_donation = models.ForeignKey(
        'donations.Donation', null=True, blank=True, on_delete=models.SET_NULL, related_name='matched_requests'
    )

    class Meta:
        ordering = ['-updated_at', '-created_at']

    def __str__(self):
        return f"Food Request by {self.recipient.username} - {self.urgency} urgency"
