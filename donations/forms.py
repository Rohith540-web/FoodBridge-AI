import re
from django import forms
from django.utils import timezone
from .models import Donation


class DonationForm(forms.ModelForm):
    STORAGE_TYPE_CHOICES = [
        ('Room Temperature', 'Room Temperature (Ambient)'),
        ('Insulated Hot Box (Keep Warm)', 'Insulated Hot Box (Keep Warm)'),
        ('Refrigerated (0°C - 4°C)', 'Refrigerated (0°C - 4°C)'),
        ('Frozen (-18°C)', 'Frozen (-18°C)'),
        ('Dry & Cool Storage', 'Dry & Cool Storage'),
        ('Sealed / Airtight Container', 'Sealed / Airtight Container'),
    ]

    food_condition = forms.ChoiceField(
        choices=Donation.FOOD_CONDITION_CHOICES,
        required=False,
        initial='Freshly Cooked / Hot',
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    storage_type = forms.ChoiceField(
        choices=STORAGE_TYPE_CHOICES,
        required=True,
        initial='Insulated Hot Box (Keep Warm)',
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    delivery_method = forms.ChoiceField(
        choices=Donation.DELIVERY_METHOD_CHOICES,
        required=False,
        initial='VOLUNTEER_DELIVERY',
        widget=forms.RadioSelect()
    )

    class Meta:
        model = Donation
        fields = [
            'food_name', 'category', 'quantity', 'preparation_time',
            'food_condition', 'pickup_deadline', 'available_pickup_time',
            'storage_type', 'delivery_method', 'pickup_location',
            'special_instructions', 'description', 'image'
        ]
        widgets = {
            'preparation_time': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'pickup_deadline': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'available_pickup_time': forms.DateTimeInput(attrs={'type': 'datetime-local'}),
            'special_instructions': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'image': forms.FileInput(attrs={'capture': 'environment', 'accept': 'image/*'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['available_pickup_time'].required = False

    def clean_quantity(self):
        qty = (self.cleaned_data.get('quantity') or '').strip()
        if not qty:
            raise forms.ValidationError("Please enter a valid food quantity.")
        match = re.search(r'(\d+(?:\.\d+)?)', qty)
        if match and float(match.group(1)) <= 0:
            raise forms.ValidationError("Food quantity must be greater than zero.")
        return qty

    def clean_food_condition(self):
        val = self.cleaned_data.get('food_condition')
        return val or 'Freshly Cooked / Hot'

    def clean_delivery_method(self):
        val = self.cleaned_data.get('delivery_method')
        return val or 'VOLUNTEER_DELIVERY'

    def clean(self):
        cleaned_data = super().clean()
        prep_time = cleaned_data.get('preparation_time')
        deadline = cleaned_data.get('pickup_deadline')
        avail_time = cleaned_data.get('available_pickup_time')

        if prep_time and deadline and deadline <= prep_time:
            self.add_error('pickup_deadline', "Safe consumption deadline must be after preparation time.")

        if deadline and deadline <= timezone.now():
            self.add_error('pickup_deadline', "Safe consumption deadline must be in the future.")

        if avail_time and deadline and avail_time > deadline:
            self.add_error('available_pickup_time', "Available pickup time cannot be after the safe consumption deadline.")

        return cleaned_data
