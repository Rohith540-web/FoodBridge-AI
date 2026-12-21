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
    import re
    from users.models import CustomUser

    all_qs = Notification.objects.filter(user=request.user).order_by('-created_at')
    total_count = all_qs.count()
    unread_count = all_qs.filter(is_read=False).count()

    is_admin = request.user.is_superuser or request.user.is_staff or request.user.role == 'ADMIN'
    role_to_tab = {'DONOR': 'donors', 'NGO': 'ngos', 'VOLUNTEER': 'volunteers'}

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
        notif.action_user = None
        notif.action_tab = 'donors'
        notif.action_is_verified = False

        if is_admin and (
            'NEW REGISTRATION' in (notif.title or '')
            or 'URGENT ALERT' in (notif.title or '')
            or 'Verification' in (notif.title or '')
        ):
            m_user = re.search(r'User:\s*([A-Za-z0-9_.\-]+)', notif.message or '')
            target = None
            if m_user:
                target = CustomUser.objects.filter(username__iexact=m_user.group(1)).exclude(role='ADMIN').first()
            if not target:
                m_email = re.search(r'[\w.\-+]+@[\w\-]+\.[\w.\-]+', notif.message or '')
                if m_email:
                    target = CustomUser.objects.filter(email__iexact=m_email.group(0)).exclude(role='ADMIN').first()
            if target:
                notif.action_user = target
                notif.action_tab = role_to_tab.get(target.role, 'donors')
                if target.role == 'DONOR' and hasattr(target, 'donor_profile'):
                    notif.action_is_verified = target.donor_profile.is_verified
                elif target.role == 'NGO' and hasattr(target, 'ngo_profile'):
                    notif.action_is_verified = target.ngo_profile.is_verified
                elif target.role == 'VOLUNTEER' and hasattr(target, 'volunteer_profile'):
                    notif.action_is_verified = target.volunteer_profile.is_verified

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
def reply_notification(request, pk):
    """Reply directly to a notification — routes back to the sender/user if identified, or to active Admins."""
    import re
    from users.models import CustomUser

    original = get_object_or_404(Notification, pk=pk, user=request.user)
    if request.method == 'POST':
        reply_text = (request.POST.get('reply_message') or '').strip()
        if not reply_text:
            messages.error(request, "Reply message cannot be empty.")
            return redirect('notification_list')

        sender = request.user
        sender_label = sender.get_full_name() or sender.username
        sender_role = 'SUPER ADMIN' if (sender.is_superuser or sender.is_staff or sender.role == 'ADMIN') else sender.get_role_display().upper()
        title_text = original.title or ''
        msg_text = original.message or ''

        target_users = []

        # 1. Try matching "User: <username>" in structured alerts
        m_user = re.search(r'User:\s*([A-Za-z0-9_.\-]+)', msg_text)
        if m_user:
            found = CustomUser.objects.filter(username__iexact=m_user.group(1)).exclude(id=sender.id).first()
            if found:
                target_users = [found]

        # 2. Try matching "[REPLY from ... • <username>]"
        if not target_users:
            m_rep = re.search(r'•\s*([A-Za-z0-9_.\-]+)\]', title_text)
            if m_rep:
                found = CustomUser.objects.filter(username__iexact=m_rep.group(1)).exclude(id=sender.id).first()
                if found:
                    target_users = [found]

        # 3. Try matching email in message body
        if not target_users:
            m_email = re.search(r'[\w.\-+]+@[\w\-]+\.[\w.\-]+', msg_text)
            if m_email:
                found = CustomUser.objects.filter(email__iexact=m_email.group(0)).exclude(id=sender.id).first()
                if found:
                    target_users = [found]

        # 4. Fallback: send reply to all active Admins
        if not target_users:
            target_users = list(CustomUser.objects.filter(role='ADMIN', is_active=True).exclude(id=sender.id))

        short_orig = (title_text[:50] + '...') if len(title_text) > 50 else title_text
        for recipient in target_users:
            Notification.objects.create(
                user=recipient,
                title=f"[REPLY from {sender_role} • {sender.username}] Re: {short_orig}",
                message=f"From: {sender_label} ({sender.email}) | Reply: {reply_text}",
            )

        original.is_read = True
        original.save(update_fields=['is_read'])

        if target_users:
            names = ", ".join(u.get_full_name() or u.username for u in target_users)
            messages.success(request, f"Reply sent to {names}.")
        else:
            messages.info(request, "No other recipient was found to receive your reply.")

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
