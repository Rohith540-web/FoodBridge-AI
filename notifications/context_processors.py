from .models import Notification


def classify_notification(notif):
    """Assigns category tag, icon class, and Bootstrap color for rich UI display."""
    text = f"{notif.title} {notif.message}".lower()
    if any(k in text for k in ('urgent alert', 'verification needed', 'new registration', 'unverified', 'pending verification', 'revoked', 'intervention', 'at risk', 'problem', 'issue', 'cancel', 'reject', 'expired', 'suspend', 'blocked')):
        return {'category': 'ALERT', 'label': 'Alert', 'icon': 'fa-triangle-exclamation', 'color': 'danger'}
    if any(k in text for k in ('reward', 'points', 'verified', 'approved', 'delivered', 'collected', 'completed', 'welcome')):
        return {'category': 'SUCCESS', 'label': 'Success', 'icon': 'fa-circle-check', 'color': 'success'}
    if any(k in text for k in ('pickup', 'transit', 'delivery', 'volunteer', 'self-delivery', 'self-collection', 'assigned', 'en route', 'way')):
        return {'category': 'DELIVERY', 'label': 'Delivery', 'icon': 'fa-truck-fast', 'color': 'primary'}
    return {'category': 'FOOD', 'label': 'Food Update', 'icon': 'fa-utensils', 'color': 'warning'}


def notification_summary(request):
    from users.utils import is_user_admin_verified

    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
            'user_admin_verified': False,
        }

    qs = Notification.objects.filter(user=request.user).order_by('-created_at')
    unread_count = qs.filter(is_read=False).count()
    recent = []
    for n in qs[:5]:
        meta = classify_notification(n)
        n.ui_label = meta['label']
        n.ui_icon = meta['icon']
        n.ui_color = meta['color']
        recent.append(n)

    return {
        'unread_notifications_count': unread_count,
        'recent_notifications': recent,
        'user_admin_verified': is_user_admin_verified(request.user),
    }
