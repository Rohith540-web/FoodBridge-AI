from django.contrib import admin
from .models import Reservation, FoodRequest

@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = ('donation', 'ngo', 'transport_mode', 'reserved_at')
    list_filter = ('transport_mode',)
    search_fields = ('donation__food_name', 'ngo__username')

@admin.register(FoodRequest)
class FoodRequestAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'food_category', 'quantity_needed', 'num_beneficiaries', 'urgency', 'status', 'required_by', 'created_at')
    list_filter = ('food_category', 'urgency', 'status')
    search_fields = ('recipient__username', 'food_category', 'quantity_needed', 'notes')
