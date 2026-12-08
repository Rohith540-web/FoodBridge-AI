from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import Notification
from .context_processors import classify_notification


def _get_base_template(user):
    if user.is_superuser or user.is_staff or user.role == 'ADMIN':
        return 'dashboard/admin_base.html'
    if user.role == 'DONOR':
        return 'dashboard/donor_base.html'
    if user.role == 'NGO':
        return 'dashboard/ngo_base.html'
    if user.role == 'VOLUNTEER':
        return 'dashboard/volunteer_base.html'
    return 'dashboard/donor_base.html'


@login_required
def notification_list(request):
    all_qs = Notification.objects.filter(user=request.user).order_by('-created_at')
    total_count = all_qs.count()
    unread_count = all_qs.filter(is_read=False).count()

    active_filter = request.GET.get('filter', 'all')
    enriched = []
    alert_count = 0
    delivery_count = 0

    for notif in all_qs:
        meta = classify_notification(notif)
        notif.ui_category = meta['category']
        notif.ui_label = meta['label']
        notif.ui_icon = meta['icon']
        notif.ui_color = meta['color']
        if meta['category'] == 'ALERT':
            alert_count += 1
        if meta['category'] == 'DELIVERY':
            delivery_count += 1

        if active_filter == 'unread' and notif.is_read:
            continue
        elif active_filter == 'deliveries' and meta['category'] != 'DELIVERY':
            continue
        elif active_filter == 'alerts' and meta['category'] != 'ALERT':
            continue
        enriched.append(notif)

    return render(request, 'notifications/list.html', {
        'base_template': _get_base_template(request.user),
        'notifications': enriched,
        'total_count': total_count,
        'unread_count': unread_count,
        'alert_count': alert_count,
        'delivery_count': delivery_count,
        'active_filter': active_filter,
    })


@login_required
def mark_read(request, pk):
    notification = get_object_or_404(Notification, pk=pk, user=request.user)
    notification.is_read = True
    notification.save(update_fields=['is_read'])
    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('notification_list')


@login_required
def mark_all_read(request):
    if request.method == 'POST':
        updated = Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        if updated:
            messages.success(request, f"Marked {updated} notification{'s' if updated != 1 else ''} as read.")
    next_url = request.POST.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('notification_list')


@login_required
def delete_notification(request, pk):
    if request.method == 'POST':
        notification = get_object_or_404(Notification, pk=pk, user=request.user)
        notification.delete()
    return redirect('notification_list')


@login_required
def clear_read_notifications(request):
    if request.method == 'POST':
        deleted, _ = Notification.objects.filter(user=request.user, is_read=True).delete()
        if deleted:
            messages.info(request, f"Cleared {deleted} read notification{'s' if deleted != 1 else ''}.")
    return redirect('notification_list')
