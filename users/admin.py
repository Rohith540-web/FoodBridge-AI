from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import CustomUser, DonorProfile, NgoProfile, VolunteerProfile

class CustomUserAdmin(UserAdmin):
    model = CustomUser
    list_display = ['username', 'email', 'role', 'is_staff']
    fieldsets = UserAdmin.fieldsets + (
        (None, {'fields': ('role', 'phone_number', 'address')}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        (None, {'fields': ('role', 'phone_number', 'address')}),
    )

admin.site.register(CustomUser, CustomUserAdmin)

@admin.register(NgoProfile)
class NgoProfileAdmin(admin.ModelAdmin):
    list_display = ('organization_name', 'user', 'recipient_type', 'is_verified', 'num_beneficiaries')
    list_filter = ('recipient_type', 'is_verified')
    search_fields = ('organization_name', 'user__username', 'registration_number')

@admin.register(DonorProfile)
class DonorProfileAdmin(admin.ModelAdmin):
    list_display = ('organization_name', 'user', 'donor_type', 'is_verified')
    list_filter = ('donor_type', 'is_verified')

@admin.register(VolunteerProfile)
class VolunteerProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'vehicle_type', 'trust_score', 'is_verified')
    list_filter = ('is_verified',)
