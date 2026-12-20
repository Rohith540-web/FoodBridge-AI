import os
import qrcode
from io import BytesIO
from datetime import timedelta
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .forms import DonationForm
from .models import Donation
from ai_module.priority import recalculate_donation_priority, is_food_safe_eligible
from users.models import CustomUser
from users.utils import admin_verified_required
from notifications.models import Notification


def _notify_admins(title, message):
    admins = CustomUser.objects.filter(Q(is_superuser=True) | Q(is_staff=True), is_active=True)
    Notification.objects.bulk_create([
        Notification(user=adm, title=title, message=message) for adm in admins
    ])


@login_required
@admin_verified_required(redirect_to='dashboard_home')
def create_donation(request):
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')

    if request.method == 'POST':
        form = DonationForm(request.POST, request.FILES)
        if form.is_valid():
            food_name = form.cleaned_data.get('food_name')
            quantity = form.cleaned_data.get('quantity')
            recent_dup = Donation.objects.filter(
                donor=request.user,
                food_name=food_name,
                quantity=quantity,
                created_at__gte=timezone.now() - timedelta(seconds=10)
            ).first()
            if recent_dup:
                messages.info(request, f"Donation '{recent_dup.food_name}' ({recent_dup.donation_code}) was already recorded.")
                return redirect('donation_history')

            with transaction.atomic():
                donation = form.save(commit=False)
                donation.donor = request.user

                lat = request.POST.get('latitude')
                lng = request.POST.get('longitude')
                if lat and lng:
                    try:
                        donation.latitude = float(lat)
                        donation.longitude = float(lng)
                    except (ValueError, TypeError):
                        pass
                if not donation.latitude or not donation.longitude:
                    donation.latitude = donation.get_latitude
                    donation.longitude = donation.get_longitude

                action = request.POST.get('action', 'submit')
                if action == 'draft':
                    donation.status = 'DRAFT'
                    donation.save()
                    messages.success(request, f"Draft '{donation.food_name}' ({donation.donation_code}) saved successfully.")
                    return redirect('donation_history')

                # Admin approval workflow: unverified donor accounts require admin approval
                donor_profile = getattr(request.user, 'donor_profile', None)
                if donor_profile and not donor_profile.is_verified:
                    donation.status = 'PENDING_APPROVAL'
                else:
                    donation.status = 'AVAILABLE'

                donation.save()  # Save first to get primary key & donation_code

                # Calculate server-side AI priority score (food safety + urgency + delivery method)
                recalculate_donation_priority(donation, save=False)

                # Generate QR Code
                qr = qrcode.QRCode(version=1, box_size=10, border=4)
                qr_data = (
                    f"Donation_ID:{donation.id}, Code:{donation.donation_code}, "
                    f"Food:{donation.food_name}, Donor_ID:{donation.donor.id}, "
                    f"Method:{donation.delivery_method}, Expiry:{donation.pickup_deadline}"
                )
                qr.add_data(qr_data)
                qr.make(fit=True)
                img = qr.make_image(fill_color="black", back_color="white")

                buffer = BytesIO()
                img.save(buffer, format="PNG")
                file_name = f"qr_{request.user.username}_{donation.id}.png"
                donation.qr_code.save(file_name, ContentFile(buffer.getvalue()), save=False)
                donation.save()

            # Notify Admin
            _notify_admins(
                title=f"New Donation Created ({donation.donation_code})",
                message=(
                    f"Donor {request.user.username} submitted '{donation.food_name}' ({donation.quantity}) "
                    f"via {donation.get_delivery_method_display()}. Status: {donation.get_status_display()}."
                )
            )

            # Notify active Food Recipients when AVAILABLE
            if donation.status == 'AVAILABLE':
                ngos = CustomUser.objects.filter(role='NGO', is_active=True)
                Notification.objects.bulk_create([
                    Notification(
                        user=ngo,
                        title="New High Priority Food Available!",
                        message=(
                            f"A new donation '{donation.food_name}' ({donation.quantity}) via "
                            f"{donation.get_delivery_method_display()} is available with priority score {donation.priority_score}."
                        ),
                    )
                    for ngo in ngos
                ])
                messages.success(
                    request,
                    f"Donation '{donation.food_name}' ({donation.donation_code}) submitted! Initial Priority Score: {donation.priority_score}."
                )
            else:
                messages.info(
                    request,
                    f"Donation '{donation.food_name}' ({donation.donation_code}) submitted and is Pending Admin Approval."
                )
            return redirect('donation_history')
    else:
        form = DonationForm()
    return render(request, 'donations/create.html', {'form': form})


@login_required
def donation_history(request):
    if request.user.role == 'DONOR':
        donations = Donation.objects.filter(donor=request.user).select_related(
            'reservation', 'reservation__ngo', 'reservation__ngo__ngo_profile',
            'delivery', 'delivery__volunteer'
        ).order_by('-created_at')
    else:
        donations = Donation.objects.none()
    return render(request, 'donations/my_listings.html', {'donations': donations})


def browse_food(request):
    donations = Donation.objects.filter(
        status='AVAILABLE', pickup_deadline__gt=timezone.now()
    ).order_by('-priority_score', '-created_at')

    category = request.GET.get('category')
    if category:
        donations = donations.filter(category__icontains=category)

    context = {'donations': donations}
    return render(request, 'donations/browse.html', context)


def food_details(request, donation_id):
    donation = get_object_or_404(
        Donation.objects.select_related(
            'donor', 'donor__donor_profile',
            'reservation', 'reservation__ngo', 'reservation__ngo__ngo_profile',
            'delivery', 'delivery__volunteer'
        ),
        id=donation_id
    )
    donor_profile = getattr(donation.donor, 'donor_profile', None)
    ngo_profile = None
    is_verified = False
    distance_km = None
    est_travel_mins = None

    if request.user.is_authenticated and request.user.role == 'NGO':
        ngo_profile = getattr(request.user, 'ngo_profile', None)
        is_verified = ngo_profile.is_verified if ngo_profile else True
        from ai_module.priority import compute_priority_breakdown
        breakdown = compute_priority_breakdown(donation, recipient_user=request.user)
        distance_km = breakdown.get('distance_km')
        est_travel_mins = breakdown.get('est_travel_mins')

    return render(request, 'donations/details.html', {
        'donation': donation,
        'donor_profile': donor_profile,
        'ngo_profile': ngo_profile,
        'is_verified': is_verified,
        'distance_km': distance_km,
        'est_travel_mins': est_travel_mins,
    })


def donate_food_redirect(request):
    if not request.user.is_authenticated:
        return redirect('login')
    if request.user.role == 'DONOR':
        return redirect('create_donation')
    messages.error(request, "Only registered donors can add food.")
    return redirect('landing')


@login_required
@admin_verified_required(redirect_to='donation_history')
def edit_donation(request, donation_id):
    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    if not donation.is_editable:
        messages.error(request, f"Donation '{donation.food_name}' cannot be edited in its current status ({donation.get_status_display()}).")
        return redirect('donation_history')

    if request.method == 'POST':
        form = DonationForm(request.POST, request.FILES, instance=donation)
        if form.is_valid():
            updated = form.save(commit=False)
            lat = request.POST.get('latitude')
            lng = request.POST.get('longitude')
            if lat and lng:
                try:
                    updated.latitude = float(lat)
                    updated.longitude = float(lng)
                except (ValueError, TypeError):
                    pass

            action = request.POST.get('action')
            if action == 'submit' and updated.status == 'DRAFT':
                donor_profile = getattr(request.user, 'donor_profile', None)
                updated.status = 'PENDING_APPROVAL' if (donor_profile and not donor_profile.is_verified) else 'AVAILABLE'
            elif action == 'draft':
                updated.status = 'DRAFT'

            updated.save()
            recalculate_donation_priority(updated, save=True)
            messages.success(request, f"Donation '{updated.food_name}' updated and priority recalculated ({updated.priority_score}).")
            return redirect('donation_history')
    else:
        form = DonationForm(instance=donation)
    return render(request, 'donations/create.html', {'form': form, 'edit_mode': True, 'donation': donation})


@login_required
@admin_verified_required(redirect_to='donation_history')
def cancel_donation(request, donation_id):
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    if not donation.is_cancellable:
        messages.error(request, f"Cannot cancel '{donation.food_name}' because delivery or collection is already in progress or completed.")
        return redirect('donation_history')

    if request.method == 'POST':
        with transaction.atomic():
            if hasattr(donation, 'delivery'):
                if donation.delivery.volunteer:
                    Notification.objects.create(
                        user=donation.delivery.volunteer,
                        title="Donation Cancelled by Donor",
                        message=f"Donor {request.user.username} cancelled the donation '{donation.food_name}' ({donation.donation_code})."
                    )
                donation.delivery.status = 'CANCELLED'
                donation.delivery.cancellation_reason = "Cancelled by Donor"
                donation.delivery.save()

            if hasattr(donation, 'reservation'):
                if donation.reservation.ngo:
                    Notification.objects.create(
                        user=donation.reservation.ngo,
                        title="Donation Cancelled by Donor",
                        message=f"Donor {request.user.username} cancelled '{donation.food_name}' ({donation.donation_code})."
                    )
                donation.reservation.status = 'CANCELLED'
                donation.reservation.save()

            donation.status = 'CANCELLED'
            donation.save()

        _notify_admins(
            title=f"Donation Cancelled ({donation.donation_code})",
            message=f"Donor {request.user.username} cancelled '{donation.food_name}'."
        )
        messages.success(request, f"Donation '{donation.food_name}' ({donation.donation_code}) has been cancelled.")
    return redirect('donation_history')


@login_required
@admin_verified_required(redirect_to='donation_history')
def approve_collection_request(request, donation_id):
    """Donor approves a Food Recipient's Self-Collection request (Workflow 11)."""
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    reservation = getattr(donation, 'reservation', None)
    if not reservation or reservation.transport_mode != 'SELF_PICKUP':
        messages.error(request, "No active self-collection request found for this donation.")
        return redirect('donation_history')

    if request.method == 'POST':
        from volunteer.models import Delivery
        with transaction.atomic():
            reservation.donor_approved = True
            reservation.donor_approved_at = timezone.now()
            reservation.status = 'APPROVED'
            reservation.save()

            delivery, created = Delivery.objects.get_or_create(
                donation=donation,
                defaults={
                    'volunteer': None,
                    'status': 'FOOD_RECIPIENT_SELF_DELIVERY',
                    'transport_type': 'RECIPIENT',
                    'current_recovery_level': 3,
                }
            )
            if not created:
                delivery.volunteer = None
                delivery.status = 'FOOD_RECIPIENT_SELF_DELIVERY'
                delivery.transport_type = 'RECIPIENT'
                delivery.save()

            donation.status = 'APPROVED'
            donation.save()

        pickup_window = donation.available_pickup_time.strftime('%b %d, %H:%M') if donation.available_pickup_time else donation.pickup_deadline.strftime('%b %d, %H:%M')
        Notification.objects.create(
            user=reservation.ngo,
            title="Self-Collection Approved by Donor!",
            message=(
                f"Donor {request.user.username} approved your self-collection for '{donation.food_name}' "
                f"({donation.donation_code}). Pickup Location: {donation.pickup_location} | Ready at: {pickup_window}."
            )
        )
        messages.success(request, f"Approved self-collection request for '{donation.food_name}'. Authorized pickup details sent to {reservation.ngo.username}.")
    return redirect('donation_history')


@login_required
@admin_verified_required(redirect_to='donation_history')
def reject_collection_request(request, donation_id):
    """Donor declines a Food Recipient's Self-Collection request and releases donation."""
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    reservation = getattr(donation, 'reservation', None)
    if not reservation:
        return redirect('donation_history')

    if request.method == 'POST':
        recipient_user = reservation.ngo
        with transaction.atomic():
            if hasattr(donation, 'delivery'):
                donation.delivery.delete()
            reservation.delete()
            donation.status = 'AVAILABLE'
            donation.save()

        Notification.objects.create(
            user=recipient_user,
            title="Self-Collection Request Declined",
            message=f"Donor {request.user.username} could not accommodate the self-collection request for '{donation.food_name}'."
        )
        messages.info(request, f"Declined collection request for '{donation.food_name}'. Donation is AVAILABLE again.")
    return redirect('donation_history')


@login_required
@admin_verified_required(redirect_to='donation_history')
def delete_donation(request, donation_id):
    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)
    if request.method == 'POST':
        if donation.status in ('DELIVERED', 'COLLECTED'):
            messages.error(request, "Cannot delete a donation after completed delivery/collection.")
            return redirect('donation_history')
        # Notify reserved NGO or assigned volunteer if active
        if hasattr(donation, 'reservation') and donation.reservation.ngo:
            Notification.objects.create(
                user=donation.reservation.ngo,
                title="Donation Cancelled by Donor",
                message=f"Donor {request.user.username} cancelled the listing for '{donation.food_name}'."
            )
        if hasattr(donation, 'delivery') and donation.delivery.volunteer:
            Notification.objects.create(
                user=donation.delivery.volunteer,
                title="Delivery Cancelled",
                message=f"The listing for '{donation.food_name}' was cancelled by the donor."
            )
        donation.delete()
        messages.success(request, 'Donation deleted successfully.')
    return redirect('donation_history')


@login_required
@admin_verified_required(redirect_to='donation_history')
def cancel_donation_reservation(request, donation_id):
    if request.user.role != 'DONOR':
        return redirect('dashboard_home')

    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)

    if donation.status in ['PICKED_UP', 'DELIVERED']:
        messages.error(request, "Cannot cancel reservation once food is already in transit or delivered.")
        return redirect('donation_history')

    if request.method == 'POST':
        # Remove delivery if exists
        if hasattr(donation, 'delivery'):
            if donation.delivery.volunteer:
                Notification.objects.create(
                    user=donation.delivery.volunteer,
                    title="Delivery Cancelled by Donor",
                    message=f"Donor {request.user.username} cancelled the reservation for '{donation.food_name}'."
                )
            donation.delivery.delete()

        # Notify NGO and delete reservation
        if hasattr(donation, 'reservation'):
            Notification.objects.create(
                user=donation.reservation.ngo,
                title="Reservation Cancelled by Donor",
                message=f"Donor {request.user.username} cancelled the reservation for '{donation.food_name}'. The food has been reset to available."
            )
            donation.reservation.delete()

        donation.status = 'AVAILABLE'
        donation.save()
        messages.success(request, f"Reservation for '{donation.food_name}' cancelled. The food is now AVAILABLE again.")

    return redirect('donation_history')


@login_required
def generate_qr(request, donation_id):
    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)

    reservation_id = "None"
    if hasattr(donation, 'reservation'):
        reservation_id = str(donation.reservation.id)

    qr_data = (
        f"Donation_ID:{donation.id}, Food:{donation.food_name}, "
        f"Donor_ID:{donation.donor.id}, Reservation_ID:{reservation_id}, "
        f"Expiry:{donation.pickup_deadline}"
    )

    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(qr_data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buffer = BytesIO()
    img.save(buffer, format="PNG")
    file_name = f"qr_{request.user.username}_{donation.id}.png"

    donation.qr_code.save(file_name, ContentFile(buffer.getvalue()), save=True)
    messages.success(request, 'QR Code generated successfully. You can view and download it below.')
    return redirect(f"/donations/history/?show_qr={donation.id}")


def serve_qr_code(request, donation_id):
    """
    Dynamically stream the QR code image for a donation.
    Always returns HTTP 200 with image/png, generating on the fly if file is missing from disk.
    """
    donation = get_object_or_404(Donation, id=donation_id)
    
    # If file exists on disk, serve it
    if donation.qr_code:
        try:
            if hasattr(donation.qr_code, 'path') and os.path.exists(donation.qr_code.path):
                with open(donation.qr_code.path, 'rb') as f:
                    return HttpResponse(f.read(), content_type="image/png")
        except Exception:
            pass

    # Generate dynamically on the fly
    reservation_id = "None"
    if hasattr(donation, 'reservation'):
        reservation_id = str(donation.reservation.id)

    qr_data = (
        f"Donation_ID:{donation.id}, Food:{donation.food_name}, "
        f"Donor_ID:{donation.donor.id}, Reservation_ID:{reservation_id}, "
        f"Expiry:{donation.pickup_deadline}"
    )

    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(qr_data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buffer = BytesIO()
    img.save(buffer, format="PNG")
    png_bytes = buffer.getvalue()

    # Attempt to persist to storage if possible
    try:
        file_name = f"qr_{donation.donor.username}_{donation.id}.png"
        donation.qr_code.save(file_name, ContentFile(png_bytes), save=True)
    except Exception:
        pass

    response = HttpResponse(png_bytes, content_type="image/png")
    response['Content-Disposition'] = f'inline; filename="qr_{donation.id}.png"'
    return response


@login_required
def track_volunteer(request, donation_id):
    donation = get_object_or_404(Donation, id=donation_id, donor=request.user)

    delivery = None
    if hasattr(donation, 'delivery'):
        delivery = donation.delivery

    donor_lat = donation.get_latitude
    donor_lng = donation.get_longitude
    
    ngo_lat = 13.0827
    ngo_lng = 80.2707
    ngo_name = "Assigned NGO Center"
    if hasattr(donation, 'reservation') and donation.reservation.ngo:
        ngo_user = donation.reservation.ngo
        ngo_lat = ngo_user.latitude or 13.0827
        ngo_lng = ngo_user.longitude or 80.2707
        if hasattr(ngo_user, 'ngo_profile') and ngo_user.ngo_profile.organization_name:
            ngo_name = ngo_user.ngo_profile.organization_name
        else:
            ngo_name = ngo_user.username

    vol_lat = 13.0280
    vol_lng = 80.0163
    vol_name = "Volunteer"
    if delivery and delivery.volunteer:
        vol_lat = delivery.volunteer.latitude or 13.0280
        vol_lng = delivery.volunteer.longitude or 80.0163
        vol_name = delivery.volunteer.username

    google_maps_url = f"https://www.google.com/maps/dir/?api=1&origin={donor_lat},{donor_lng}&destination={ngo_lat},{ngo_lng}&travelmode=driving"

    context = {
        'donation': donation,
        'delivery': delivery,
        'donor_lat': donor_lat,
        'donor_lng': donor_lng,
        'ngo_lat': ngo_lat,
        'ngo_lng': ngo_lng,
        'ngo_name': ngo_name,
        'vol_lat': vol_lat,
        'vol_lng': vol_lng,
        'vol_name': vol_name,
        'google_maps_url': google_maps_url,
    }
    return render(request, 'donations/tracking.html', context)
