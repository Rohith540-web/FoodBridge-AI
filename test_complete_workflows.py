import os
import sys
import django
from datetime import timedelta
from django.utils import timezone

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'foodbridge_project.settings')
django.setup()

from django.test import Client
from users.models import CustomUser, DonorProfile, NgoProfile, VolunteerProfile
from donations.models import Donation
from ngo.models import Reservation, FoodRequest
from volunteer.models import Delivery, VolunteerRejection, VolunteerRewardTransaction, RewardAuditLog
from notifications.models import Notification
from volunteer.rewards_service import award_volunteer_delivery_reward

results = []

def record(test_name, passed, detail=""):
    status = "PASS" if passed else "FAIL"
    results.append((test_name, status, detail))
    icon = "[PASS]" if passed else "[FAIL]"
    print(f"{icon} {test_name}: {detail}", flush=True)

print("=================================================================")
print("   FOODBRIDGE AI - PART 10 COMPLETE WORKFLOW VERIFICATION TEST   ")
print("=================================================================")

client = Client()
now = timezone.localtime(timezone.now())
prep_str = (now - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')
avail_str = (now + timedelta(minutes=30)).strftime('%Y-%m-%dT%H:%M')
deadline_str = (now + timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M')

donor = CustomUser.objects.get(username='donor_demo')
ngo = CustomUser.objects.get(username='ngo_demo')
vol1 = CustomUser.objects.filter(role='VOLUNTEER', is_active=True).exclude(username='volunteer_demo').first() or CustomUser.objects.get(username='volunteer_demo')
vol2, _ = CustomUser.objects.get_or_create(
    username='vol_test_p10',
    defaults={'email': 'vol_p10@foodbridge.ai', 'role': 'VOLUNTEER', 'is_active': True, 'latitude': 12.97, 'longitude': 77.59}
)
vol2.set_password('Pass@1234')
vol2.is_active = True
vol2.save()
VolunteerProfile.objects.get_or_create(user=vol2, defaults={'is_available': True, 'is_verified': True, 'vehicle_type': 'Bike'})

# Ensure clean slate for idempotent runs
Donation.objects.filter(food_name__startswith='P10 ').delete()
VolunteerRejection.objects.filter(volunteer=vol2).delete()

# Ensure donor & ngo verified
if hasattr(donor, 'donor_profile'):
    donor.donor_profile.is_verified = True
    donor.donor_profile.save()
if hasattr(ngo, 'ngo_profile'):
    ngo.ngo_profile.is_verified = True
    ngo.ngo_profile.save()
if hasattr(vol1, 'volunteer_profile'):
    vol1.volunteer_profile.is_verified = True
    vol1.volunteer_profile.save()

# ---------------------------------------------------------------------
# TEST 1: Donor creates a donation (Draft + Submit + Unique ID + Priority + No duplicate)
# ---------------------------------------------------------------------
client.login(username='donor_demo', password='Pass@1234')
resp = client.post('/donations/create/', {
    'food_name': 'P10 Draft Biryani',
    'category': 'cooked meals',
    'quantity': '40 meals',
    'food_condition': 'Freshly Cooked / Hot',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'available_pickup_time': avail_str,
    'storage_type': 'Hot Insulated Boxes',
    'delivery_method': 'VOLUNTEER_DELIVERY',
    'pickup_location': 'MG Road, Bengaluru',
    'action': 'draft',
})
draft_don = Donation.objects.filter(donor=donor, food_name='P10 Draft Biryani').order_by('-id').first()
record("1a. Donor saves donation as Draft", draft_don is not None and draft_don.status == 'DRAFT' and bool(draft_don.donation_code), f"Code: {draft_don.donation_code if draft_don else None}")

# Submit donation + test duplicate prevention
resp = client.post('/donations/create/', {
    'food_name': 'P10 Volunteer Meals',
    'category': 'cooked meals',
    'quantity': '50 meals',
    'food_condition': 'Freshly Cooked / Hot',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'available_pickup_time': avail_str,
    'storage_type': 'Hot Box',
    'delivery_method': 'VOLUNTEER_DELIVERY',
    'pickup_location': 'MG Road, Bengaluru',
    'action': 'submit',
})
count_before = Donation.objects.filter(donor=donor, food_name='P10 Volunteer Meals').count()
# Immediate second submit (double click)
client.post('/donations/create/', {
    'food_name': 'P10 Volunteer Meals',
    'category': 'cooked meals',
    'quantity': '50 meals',
    'food_condition': 'Freshly Cooked / Hot',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'available_pickup_time': avail_str,
    'storage_type': 'Hot Box',
    'delivery_method': 'VOLUNTEER_DELIVERY',
    'pickup_location': 'MG Road, Bengaluru',
    'action': 'submit',
})
count_after = Donation.objects.filter(donor=donor, food_name='P10 Volunteer Meals').count()
vol_don = Donation.objects.filter(donor=donor, food_name='P10 Volunteer Meals').order_by('-id').first()
record("1b. Donor creates donation with unique code & priority", vol_don is not None and bool(vol_don.donation_code) and vol_don.priority_score > 0, f"Code: {vol_don.donation_code}, Priority: {vol_don.priority_score}")
record("1c. Duplicate rapid submission prevented", count_before == 1 and count_after == 1, f"Count before={count_before}, after={count_after}")

# ---------------------------------------------------------------------
# TEST 2: Donor edits and cancels an eligible donation
# ---------------------------------------------------------------------
old_priority = draft_don.priority_score
resp = client.post(f'/donations/edit/{draft_don.id}/', {
    'food_name': 'P10 Edited Meals',
    'category': 'cooked meals',
    'quantity': '60 meals',
    'food_condition': 'Chilled / Refrigerated',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'available_pickup_time': avail_str,
    'storage_type': 'Chilled',
    'delivery_method': 'VOLUNTEER_DELIVERY',
    'pickup_location': 'MG Road, Bengaluru',
    'action': 'submit',
})
draft_don.refresh_from_db()
record("2a. Donor edits eligible donation & recalculates priority", draft_don.food_name == 'P10 Edited Meals' and draft_don.status == 'AVAILABLE' and draft_don.priority_score is not None, f"Status: {draft_don.status}, Priority: {draft_don.priority_score}")

resp = client.post(f'/donations/cancel/{draft_don.id}/')
draft_don.refresh_from_db()
record("2b. Donor cancels eligible donation", draft_don.status == 'CANCELLED', f"Status: {draft_don.status}")
client.logout()

# ---------------------------------------------------------------------
# TEST 3: Food Recipient updates requirements (single active record, no duplicates)
# ---------------------------------------------------------------------
client.login(username='ngo_demo', password='Pass@1234')
FoodRequest.objects.filter(recipient=ngo).delete()
req_by_str = (now + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M')
client.post('/ngo/request/create/', {
    'food_category': 'COOKED',
    'quantity_needed': '45 meals',
    'num_beneficiaries': 45,
    'urgency': 'HIGH',
    'required_by': req_by_str,
    'receiving_location': 'Hope Shelter, Bengaluru',
    'current_food_availability': 'LOW',
    'notes': 'Initial requirement'
})
client.post('/ngo/request/create/', {
    'food_category': 'COOKED',
    'quantity_needed': '55 meals',
    'num_beneficiaries': 55,
    'urgency': 'CRITICAL',
    'required_by': req_by_str,
    'receiving_location': 'Hope Shelter Main Gate, Bengaluru',
    'current_food_availability': 'CRITICAL_EMPTY',
    'notes': 'Updated requirement'
})
active_reqs = FoodRequest.objects.filter(recipient=ngo, is_active=True)
record("3. Recipient updates requirements without duplicate active records", active_reqs.count() == 1 and active_reqs.first().urgency == 'CRITICAL' and active_reqs.first().quantity_needed == '55 meals', f"Active count={active_reqs.count()}, Urgency={active_reqs.first().urgency}")

# ---------------------------------------------------------------------
# TEST 4: Food Recipient views food -> inspects Donor/Location -> Accept It + Warning -> Verified & Reserved
# ---------------------------------------------------------------------
r_map = client.get('/ngo/map/')
has_view_food_btn = (b'View Food' in r_map.content) and (f'/donations/details/{vol_don.id}/'.encode() in r_map.content)
r_details = client.get(f'/donations/details/{vol_don.id}/')
has_donor_and_accept = (
    b'Who Is Donating' in r_details.content
    and b'Donor Pickup Location' in r_details.content
    and b'Accept It' in r_details.content
    and b'Warning: Verify Before Accepting Donation' in r_details.content
)
record("4a-pre. View Food -> Donor/Location Details -> Accept It & Warning rendered", has_view_food_btn and has_donor_and_accept, f"MapBtn={has_view_food_btn}, Details={has_donor_and_accept}")

resp = client.post(f'/ngo/reserve/{vol_don.id}/', {'transport_mode': 'VOLUNTEER', 'confirm_accept': '1'})
vol_don.refresh_from_db()
res_vol = Reservation.objects.filter(donation=vol_don, ngo=ngo).first()
record("4a. Food Recipient requests donation", vol_don.status == 'RESERVED' and res_vol is not None, f"Reservation ID={res_vol.id if res_vol else None}")

# Second recipient cannot claim same donation
other_recip, _ = CustomUser.objects.get_or_create(username='other_recip_p10', defaults={'email': 'other_p10@foodbridge.ai', 'role': 'NGO', 'is_active': True})
other_recip.set_password('Pass@1234')
other_recip.save()
NgoProfile.objects.get_or_create(user=other_recip, defaults={'organization_name': 'Other Shelter', 'registration_number': 'REG-999', 'is_verified': True})
client.logout()
client.login(username='other_recip_p10', password='Pass@1234')
client.post(f'/ngo/reserve/{vol_don.id}/', {'transport_mode': 'VOLUNTEER'})
res_count = Reservation.objects.filter(donation=vol_don).count()
record("4b. Concurrent/second recipient blocked from claiming same donation", res_count == 1 and Reservation.objects.get(donation=vol_don).ngo == ngo, f"Reservation count={res_count}")
client.logout()

# ---------------------------------------------------------------------
# TEST 5: Donor Self-Transport completes end-to-end (no volunteer task, QR -> DELIVERED, no vol reward)
# ---------------------------------------------------------------------
client.login(username='donor_demo', password='Pass@1234')
client.post('/donations/create/', {
    'food_name': 'P10 Donor Self Food',
    'category': 'cooked meals',
    'quantity': '20 meals',
    'food_condition': 'Freshly Cooked / Hot',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'storage_type': 'Hot Box',
    'delivery_method': 'DONOR_SELF_TRANSPORT',
    'pickup_location': 'MG Road',
    'action': 'submit',
})
donor_self_don = Donation.objects.filter(donor=donor, food_name='P10 Donor Self Food').order_by('-id').first()
client.logout()

# Verify Volunteer Priority Donations does NOT show Donor Self-Transport
client.login(username='ngo_demo', password='Pass@1234')
client.post(f'/ngo/reserve/{donor_self_don.id}/', {'transport_mode': 'DONOR_DELIVERY'})
client.logout()

client.login(username=vol1.username, password='Pass@1234')
resp_vol_list = client.get('/volunteer/deliveries/')
record("5a. Donor Self-Transport excluded from Volunteer Priority Donations", b'P10 Donor Self Food' not in resp_vol_list.content, "Not shown on volunteer board")
client.logout()

# Donor starts self-transport
client.login(username='donor_demo', password='Pass@1234')
client.post(f'/dashboard/donor/self-deliver/{donor_self_don.id}/', {'vehicle_info': 'Honda City', 'contact_phone': '9876543001'})
donor_self_don.refresh_from_db()
record("5b. Donor Self-Transport sets DONOR_SELF_DELIVERY without volunteer", donor_self_don.delivery.status == 'DONOR_SELF_DELIVERY' and donor_self_don.delivery.volunteer is None, f"Status: {donor_self_don.delivery.status}")
client.logout()

# Recipient scans QR to complete Donor Self-Transport
client.login(username='ngo_demo', password='Pass@1234')
client.post(f'/ngo/qr-scanner/{donor_self_don.id}/', {'qr_code_data': f'Donation_ID:{donor_self_don.id}'})
donor_self_don.refresh_from_db()
donor_self_tx_exists = VolunteerRewardTransaction.objects.filter(delivery=donor_self_don.delivery).exists()
record("5c. Donor Self-Transport QR verified -> DELIVERED with zero volunteer rewards", donor_self_don.status == 'DELIVERED' and not donor_self_tx_exists, f"Status={donor_self_don.status}, RewardTx={donor_self_tx_exists}")
client.logout()

# ---------------------------------------------------------------------
# TEST 6, 8, 9, 10, 11: Volunteer Delivery + Reject + Recovery + Multi-step + QR + Single Reward
# ---------------------------------------------------------------------
# Test 8: vol2 rejects open priority task -> hidden for vol2; vol1 accepts
client.login(username=vol2.username, password='Pass@1234')
resp_v2 = client.get('/volunteer/deliveries/?rec_filter=nearest')
card_marker = f'rejectOpenModal{res_vol.id}'.encode()
has_vol_don_before = card_marker in resp_v2.content
client.post(f'/volunteer/reject-open/{res_vol.id}/', {'rejection_reason': 'Too far'})
resp_v2_after = client.get('/volunteer/deliveries/')
has_vol_don_after = card_marker in resp_v2_after.content
rej_recorded = VolunteerRejection.objects.filter(volunteer=vol2, donation=vol_don).exists()
record("8. Volunteer open task rejection hides task from rejecting volunteer", has_vol_don_before and not has_vol_don_after and rej_recorded, f"Before={has_vol_don_before}, After={has_vol_don_after}, DB={rej_recorded}")
client.logout()

# vol1 accepts task, Start Pickup -> Confirm Food Pickup (QR) -> Start Delivery -> Report Problem (non-fatal) -> Delivery QR -> Reward
client.login(username=vol1.username, password='Pass@1234')
client.post(f'/volunteer/accept/{res_vol.id}/')
deliv_vol = Delivery.objects.get(donation=vol_don)
record("6a. Volunteer accepts task -> ASSIGNED", deliv_vol.status == 'ASSIGNED' and deliv_vol.volunteer == vol1, f"Status={deliv_vol.status}")

client.post(f'/volunteer/start-pickup/{deliv_vol.id}/')
deliv_vol.refresh_from_db()
record("6b. Volunteer Start Pickup -> PICKUP_STARTED", deliv_vol.status == 'PICKUP_STARTED' and deliv_vol.pickup_started_at is not None, f"Status={deliv_vol.status}")

client.post(f'/volunteer/scan-pickup/{deliv_vol.id}/', {'qr_code_data': f'Donation_ID:{vol_don.id}', 'next_stage': 'collected'})
deliv_vol.refresh_from_db()
record("6c. Confirm Food Pickup QR -> FOOD_COLLECTED", deliv_vol.status == 'FOOD_COLLECTED' and deliv_vol.qr_verified_pickup, f"Status={deliv_vol.status}")

client.post(f'/volunteer/start-delivery/{deliv_vol.id}/')
deliv_vol.refresh_from_db()
record("6d. Start Delivery -> OUT_FOR_DELIVERY", deliv_vol.status == 'OUT_FOR_DELIVERY', f"Status={deliv_vol.status}")

# Test Report Problem (logs issue & notifies admin without marking completed)
client.post(f'/volunteer/report-problem/{deliv_vol.id}/', {'issue_type': 'Delay', 'issue_notes': 'Heavy traffic'})
deliv_vol.refresh_from_db()
record("9a. Volunteer Report Problem logs issue safely", deliv_vol.issue_type == 'Delay' and deliv_vol.status == 'OUT_FOR_DELIVERY', f"Issue={deliv_vol.issue_type}, Status={deliv_vol.status}")
client.logout()

# Food Recipient verifies delivery via QR -> DELIVERED + Reward credited once
client.login(username='ngo_demo', password='Pass@1234')
client.post(f'/ngo/qr-scanner/{vol_don.id}/', {'qr_code_data': f'Donation_ID:{vol_don.id}'})
deliv_vol.refresh_from_db()
vol_don.refresh_from_db()
tx_count = VolunteerRewardTransaction.objects.filter(delivery=deliv_vol).count()
tx_obj = VolunteerRewardTransaction.objects.filter(delivery=deliv_vol).first()
record("6e. Recipient QR verification completes delivery & credits reward", deliv_vol.status == 'DELIVERED' and vol_don.status == 'DELIVERED' and tx_count == 1 and tx_obj.total_points >= 25, f"Status={deliv_vol.status}, Pts={tx_obj.total_points if tx_obj else 0}")

# Test 10: Duplicate QR completion attempt blocked
resp_dup_qr = client.post(f'/ngo/qr-scanner/{vol_don.id}/', {'qr_code_data': f'Donation_ID:{vol_don.id}'})
# Test 11: Duplicate reward credit attempt blocked
_, created_again, dup_msg = award_volunteer_delivery_reward(deliv_vol, verified_by_user=ngo)
dup_log = RewardAuditLog.objects.filter(delivery=deliv_vol, event_type='DUPLICATE_BLOCKED').exists()
record("10 & 11. Duplicate QR & duplicate reward credit strictly blocked", not created_again and VolunteerRewardTransaction.objects.filter(delivery=deliv_vol).count() == 1 and dup_log, f"Dup blocked log={dup_log}")
client.logout()

# Donor cannot cancel after completed delivery
client.login(username='donor_demo', password='Pass@1234')
client.post(f'/donations/cancel/{vol_don.id}/')
vol_don.refresh_from_db()
record("2c. Donor cancellation blocked after DELIVERED", vol_don.status == 'DELIVERED', f"Status remained {vol_don.status}")
client.logout()

# ---------------------------------------------------------------------
# TEST 7: Recipient Self-Collection Workflow (PENDING -> Donor Approve -> QR Verify -> COLLECTED)
# ---------------------------------------------------------------------
client.login(username='donor_demo', password='Pass@1234')
client.post('/donations/create/', {
    'food_name': 'P10 Self Collect Bread',
    'category': 'bakery',
    'quantity': '30 loaves',
    'food_condition': 'Packaged / Ambient',
    'preparation_time': prep_str,
    'pickup_deadline': deadline_str,
    'available_pickup_time': avail_str,
    'storage_type': 'Dry Room Temp',
    'delivery_method': 'RECIPIENT_SELF_COLLECTION',
    'pickup_location': 'MG Road Bakery',
    'action': 'submit',
})
sc_don = Donation.objects.filter(donor=donor, food_name='P10 Self Collect Bread').order_by('-id').first()
client.logout()

client.login(username='ngo_demo', password='Pass@1234')
client.post(f'/ngo/reserve/{sc_don.id}/', {'transport_mode': 'SELF_PICKUP', 'notes': 'Van arriving at 5 PM'})
sc_res = Reservation.objects.get(donation=sc_don)
# Should NOT allow QR completion before donor approves
client.post(f'/ngo/qr-scanner/{sc_don.id}/', {'qr_code_data': f'Donation_ID:{sc_don.id}'})
sc_don.refresh_from_db()
record("7a. Self-Collect requires Donor approval before QR collection", not sc_res.donor_approved and sc_don.status == 'RESERVED', f"Status={sc_don.status}, Approved={sc_res.donor_approved}")
client.logout()

# Donor approves self-collection
client.login(username='donor_demo', password='Pass@1234')
client.post(f'/donations/approve-collection/{sc_don.id}/')
sc_res.refresh_from_db()
sc_don.refresh_from_db()
record("7b. Donor approves Self-Collection (no volunteer assigned)", sc_res.donor_approved and sc_don.delivery.volunteer is None and sc_don.status == 'APPROVED', f"Approved={sc_res.donor_approved}, Status={sc_don.status}")
client.logout()

# Recipient verifies collection via QR -> COLLECTED (no volunteer rewards)
client.login(username='ngo_demo', password='Pass@1234')
client.post(f'/ngo/qr-scanner/{sc_don.id}/', {'qr_code_data': f'Donation_ID:{sc_don.id}'})
sc_don.refresh_from_db()
sc_reward = VolunteerRewardTransaction.objects.filter(delivery=sc_don.delivery).exists()
record("7c. Self-Collection QR verified -> COLLECTED with zero volunteer rewards", sc_don.status == 'COLLECTED' and not sc_reward, f"Status={sc_don.status}, Reward={sc_reward}")
client.logout()

# ---------------------------------------------------------------------
# TEST 12 & 14: Admin Panels & Volunteer Rewards Page render properly
# ---------------------------------------------------------------------
client.login(username=vol1.username, password='Pass@1234')
r_rew = client.get('/volunteer/rewards/')
record("14a. Volunteer My Rewards page renders with points", r_rew.status_code == 200 and b'My Rewards' in r_rew.content, f"Status={r_rew.status_code}")
client.logout()

client.login(username='admin', password='Pass@1234')
r_adm_del = client.get('/dashboard/admin/deliveries/?tab=all')
r_adm_pri = client.get('/dashboard/admin/priority/')
r_adm_rew = client.get('/dashboard/admin/rewards/')
record("12a. Admin Delivery Management renders", r_adm_del.status_code == 200 and b'Delivery Management' in r_adm_del.content, f"Status={r_adm_del.status_code}")
record("12b. Admin Priority Monitoring renders", r_adm_pri.status_code == 200 and b'Priority Monitoring' in r_adm_pri.content, f"Status={r_adm_pri.status_code}")
record("12c. Admin Reward Management renders", r_adm_rew.status_code == 200 and b'Reward Management' in r_adm_rew.content, f"Status={r_adm_rew.status_code}")

# Admin cannot approve expired donation (Food Safety Gate)
expired_don = Donation.objects.create(
    donor=donor, food_name='Expired Safety Test', category='cooked meals', quantity='10 meals',
    preparation_time=now - timedelta(hours=10), pickup_deadline=now - timedelta(hours=1),
    pickup_location='MG Road', storage_type='Room', status='PENDING_APPROVAL'
)
client.post(f'/dashboard/admin/donations/{expired_don.id}/approve/')
expired_don.refresh_from_db()
record("12d. Admin cannot bypass Food Safety Gate on expired donation", expired_don.status == 'EXPIRED', f"Status={expired_don.status}")

# Admin Reward Management Revoke & Restore audit test
if tx_obj:
    client.post(f'/dashboard/admin/rewards/{tx_obj.id}/action/', {'action_type': 'revoke', 'reason': 'Test audit'})
    tx_obj.refresh_from_db()
    revoked_ok = (tx_obj.status == 'REVOKED')
    client.post(f'/dashboard/admin/rewards/{tx_obj.id}/action/', {'action_type': 'restore', 'reason': 'Verified'})
    tx_obj.refresh_from_db()
    restored_ok = (tx_obj.status == 'CREDITED')
    audit_adj = RewardAuditLog.objects.filter(delivery=deliv_vol, event_type='ADMIN_ADJUSTMENT').count() >= 2
    record("12e. Admin Reward Review & Audit Log works securely", revoked_ok and restored_ok and audit_adj, f"Revoked={revoked_ok}, Restored={restored_ok}, Audit={audit_adj}")

# Admin Manage Users tab persistence on Verify / Suspend / Approve
r_v_ngo = client.post(f'/dashboard/admin/users/{ngo.id}/verify/', {'tab': 'ngos'})
r_v_vol = client.post(f'/dashboard/admin/users/{vol2.id}/suspend/', {'tab': 'volunteers'})
r_get_ngo = client.get('/dashboard/admin/users/?tab=ngos')
client.post(f'/dashboard/admin/users/{vol2.id}/approve/', {'tab': 'volunteers'})
ngo_tab_ok = ('?tab=ngos' in r_v_ngo.url) and (b'tab-pane fade show active" id="ngos"' in r_get_ngo.content)
vol_tab_ok = ('?tab=volunteers' in r_v_vol.url)
record("12f. Admin Manage Users preserves Food Recipients & Volunteers tab after actions", ngo_tab_ok and vol_tab_ok, f"NGO={r_v_ngo.url}, Vol={r_v_vol.url}")
client.logout()

# ---------------------------------------------------------------------
# TEST 13 & 14: Role-Aware Profile Pages & Enhanced Notifications
# ---------------------------------------------------------------------
for uname, role_label, extra_post in [
    ('donor_demo', 'Donor', {'organization_name': 'Ravi Kitchen Updated', 'donor_type': 'Restaurant'}),
    ('ngo_demo', 'Food Recipient', {'organization_name': 'Hope Foundation', 'recipient_type': 'NGO', 'num_beneficiaries': 120}),
    (vol1.username, 'Volunteer', {'vehicle_type': 'Scooter', 'vehicle_capacity': '60 kg', 'is_available': 'on'}),
    ('admin', 'Admin', {}),
]:
    client.login(username=uname, password='Pass@1234')
    rp_get = client.get('/users/profile/')
    rp_post = client.post('/users/profile/', {'first_name': uname.title(), 'address': 'Bengaluru Central', **extra_post})
    rn_get = client.get('/notifications/?filter=all')
    record(f"Profile & Notifications render/update for {role_label}", rp_get.status_code == 200 and rp_post.status_code == 302 and rn_get.status_code == 200 and b'My Profile' in rp_get.content and b'Notification Center' in rn_get.content, f"Profile={rp_get.status_code}, Notif={rn_get.status_code}")
    client.logout()

# Verify unread notification stays NEW until marked read, then mark_read updates it
client.login(username='donor_demo', password='Pass@1234')
test_notif = Notification.objects.create(user=donor, title="P10 Test Alert", message="Test alert message", is_read=False)
rn_unread = client.get('/notifications/?filter=unread')
unread_visible = b'P10 Test Alert' in rn_unread.content and b'NEW' in rn_unread.content
client.post(f'/notifications/{test_notif.id}/read/')
test_notif.refresh_from_db()
record("Notifications preserve NEW status until explicitly read", unread_visible and test_notif.is_read, f"Visible={unread_visible}, IsRead={test_notif.is_read}")
client.logout()

print("\n" + "="*65)
print("              PART 10 WORKFLOW TEST SUMMARY                      ")
print("=================================================================")
passed_count = sum(1 for _, s, _ in results if s == "PASS")
failed_count = sum(1 for _, s, _ in results if s == "FAIL")
total = len(results)
print(f"TOTAL TESTS:  {total}")
print(f"PASSED:       {passed_count}")
print(f"FAILED:       {failed_count}")
print(f"SUCCESS RATE: {(passed_count/total)*100:.1f}%\n")
if failed_count > 0:
    for n, s, d in results:
        if s == "FAIL":
            print(f" - FAIL: {n} ({d})")
    sys.exit(1)
