"""
Automated smoke tests for the SmartCab product upgrade.
Run:  pip install -r requirements-dev.txt && pytest tests/ -q
"""
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from main import app, USERS, TRIPS, DRIVERS, EMERGENCIES, ROUTE_CHECKS, SHARE_LINKS, SUPPORT_REQUESTS

client = TestClient(app)

ADMIN_KEY = "smartcab-admin-dev-key"


@pytest.fixture(autouse=True)
def fresh_state():
    """Isolate tests from each other by resetting mutable stores."""
    global USERS, TRIPS, EMERGENCIES, ROUTE_CHECKS
    # NOTE: module-level lists are re-imported; mutate in place.
    USERS.clear()
    TRIPS.clear()
    EMERGENCIES.clear()
    ROUTE_CHECKS.clear()
    SHARE_LINKS.clear()
    SUPPORT_REQUESTS.clear()
    from main import seed_samples, _RATE_BUCKETS, _drop_admin_credentials
    import main
    main._safety_agent = None  # rebuild the (optional) LLM agent per test
    main._safety_agent_error = None
    _RATE_BUCKETS.clear()
    _drop_admin_credentials()  # always start each test with the env dev key
    seed_samples(force=True)
    yield


def _signup(email=None, password="supersecure123"):
    email = email or f"user_{uuid.uuid4().hex[:8]}@example.com"
    res = client.post("/api/auth/signup", json={
        "name": "Test Rider", "email": email, "phone": "+91 99999 99999", "password": password,
    })
    assert res.status_code == 200, res.text
    return res.json()


def _token(email="aayushi@example.com", password="smartcab123"):
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def _upload_hdr(app_id):
    """Applicant's secret upload token (returned only by POST /api/drivers/apply)."""
    from main import DRIVER_APPLICATIONS
    app_rec = next(a for a in DRIVER_APPLICATIONS if a["id"] == app_id)
    return {"X-Upload-Token": app_rec["uploadToken"]}


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
def test_health():
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_signup_never_returns_password_and_issues_token():
    data = _signup()
    assert "password" not in data and "passwordHash" not in data
    assert data["token"] and data["tokenType"] == "Bearer"


def test_stored_password_is_hashed():
    from main import hash_password, verify_password
    data = _signup(password="mysecretpass123")
    user = next(u for u in USERS if u["email"] == data["email"])
    stored = user["passwordHash"]
    assert stored.startswith("pbkdf2_sha256$")
    assert stored != "mysecretpass123"
    assert verify_password("mysecretpass123", stored)
    assert not verify_password("wrong", stored)


def test_signup_requires_8_char_password():
    res = client.post("/api/auth/signup", json={
        "name": "X", "email": f"x{uuid.uuid4().hex[:6]}@e.com", "phone": "1", "password": "short",
    })
    assert res.status_code == 400


def test_login_wrong_password_401():
    res = client.post("/api/auth/login", json={"email": "aayushi@example.com", "password": "nope"})
    assert res.status_code == 401


def test_me_with_token():
    token = _token()
    res = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.json()["name"] == "Aayushi S."


def test_protected_endpoint_rejects_missing_token():
    assert client.get("/api/users/1/trips").status_code == 401


def test_cross_user_access_forbidden():
    token = _token()
    res = client.get("/api/users/2/trips", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403


def test_admin_requires_key():
    assert client.get("/api/admin/stats").status_code == 401
    res = client.get("/api/admin/stats", headers={"X-Admin-Key": ADMIN_KEY})
    assert res.status_code == 200
    assert "activeRides" in res.json()


def test_debug_endpoints_disabled_by_default(monkeypatch):
    import main
    monkeypatch.setattr(main, "SMARTCAB_DEBUG", False)
    res = client.post("/api/debug/create_test_link")
    assert res.status_code == 404


# ---------------------------------------------------------------------------
# Ride lifecycle + Ride IDs
# ---------------------------------------------------------------------------
def test_create_trip_gets_ride_code_driver_and_lifecycle_status():
    token = _token()
    res = client.post("/api/trips", headers={"Authorization": f"Bearer {token}"}, json={
        "pickupLocation": "Saraspur", "dropoffLocation": "Gota",
        "distanceKm": 12.4, "selectedCar": "SmartMini", "status": "PENDING",
    })
    assert res.status_code == 200, res.text
    trip = res.json()
    assert re.match(r"^SC-\d{4}-\d{6}$", trip["rideCode"])
    assert trip["status"] == "DRIVER_ASSIGNED"
    assert trip["driver"]["name"]
    assert trip["userId"] == 1


def test_full_lifecycle_transitions():
    token = _token()
    trip = client.post("/api/trips", headers={"Authorization": f"Bearer {token}"}, json={
        "pickupLocation": "A", "dropoffLocation": "B", "distanceKm": 5,
    }).json()
    tid = trip["id"]
    for status in ["DRIVER_ACCEPTED", "DRIVER_ARRIVING", "RIDE_STARTED", "IN_PROGRESS", "COMPLETED"]:
        res = client.post(f"/api/trips/{tid}/status", headers={"Authorization": f"Bearer {token}"},
                          json={"status": status})
        assert res.status_code == 200, res.text
        assert res.json()["status"] == status
    # Invalid transition
    res = client.post(f"/api/trips/{tid}/status", headers={"Authorization": f"Bearer {token}"},
                      json={"status": "DRIVER_ACCEPTED"})
    assert res.status_code == 400


def test_sos_creates_emergency_record():
    token = _token()
    trip = client.post("/api/trips", headers={"Authorization": f"Bearer {token}"}, json={
        "pickupLocation": "A", "dropoffLocation": "B", "distanceKm": 5,
    }).json()
    res = client.put(f"/api/trips/{trip['id']}/sos", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    body = res.json()
    assert body["trip"]["status"] == "DANGER"
    assert body["emergency"]["rideCode"] == trip["rideCode"]
    assert body["emergency"]["status"] == "ACTIVE"


# ---------------------------------------------------------------------------
# Real route check (honest, geometric)
# ---------------------------------------------------------------------------
def test_route_check_on_route_is_safe():
    res = client.post("/api/ai/route-safety/check", json={
        "pickupLat": 23.0283, "pickupLng": 72.5924,
        "dropoffLat": 23.1033, "dropoffLng": 72.5930,
        "currentLat": 23.06, "currentLng": 72.5927,
    })
    assert res.status_code == 200
    body = res.json()
    assert body["status"] in ("SAFE", "WARNING")
    assert "rule-based" in body["method"]
    assert "honestNote" in body


def test_route_check_off_route_flags_deviation():
    res = client.post("/api/ai/route-safety/check", json={
        "pickupLat": 23.0283, "pickupLng": 72.5924,
        "dropoffLat": 23.1033, "dropoffLng": 72.5930,
        "currentLat": 23.1500, "currentLng": 72.6500,
    })
    body = res.json()
    assert body["status"] == "DEVIATION"
    assert body["distanceFromRouteMeters"] > 1000


# ---------------------------------------------------------------------------
# Emergency + safety share
# ---------------------------------------------------------------------------
def test_emergency_returns_checklist_and_quick_dial():
    res = client.post("/api/emergency", json={
        "bookingId": None, "riderName": "Test", "rideCode": "SC-2026-999999",
        "lat": 23.05, "lng": 72.58,
        "contacts": [{"name": "Mom", "phone": "+91 98765 11111"}],
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "ACTIVE"
    assert body["checklist"]["alertCreated"] is True
    assert body["checklist"]["locationRecorded"] is True
    assert len(body["quickDial"]) >= 2
    assert "does NOT automatically call" in body["notice"]


def test_share_ride_returns_track_url_and_notification_preview():
    res = client.post("/api/safety/share-ride", json={
        "rideCode": "SC-2026-999999",
        "riderName": "Aayushi", "driverName": "Rahul S.", "carPlate": "MH 02 AB 1234",
        "pickup": "A", "dropoff": "B", "lat": 23.05, "lng": 72.58,
        "contacts": [{"name": "Mom", "phone": "+91 98765 11111"}],
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["trackUrl"].startswith("/track/")
    assert body["notification"]["transport"] == "preview"
    assert "Smart Security AI Cab ride has started" in body["notification"]["message"]


# ---------------------------------------------------------------------------
# Driver application flow
# ---------------------------------------------------------------------------
def test_driver_application_creates_reference_and_persists():
    from main import DRIVER_APPLICATIONS
    res = client.post("/api/drivers/apply", json={
        "fullName": "Rohan Driver",
        "phone": "+91 98765 33333",
        "email": "rohan@example.com",
        "city": "Ahmedabad",
        "vehicleType": "SmartSedan",
        "licenseNumber": "GJ01-2023-1122334",
        "experienceYears": 3,
        "ownVehicle": True,
        "agreeTerms": True,
        "criminalRecordDeclaration": True,
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["application"]["reference"].startswith("DRV-")
    assert body["application"]["status"] == "PENDING"
    assert body["nextSteps"]
    assert any(a["reference"] == body["application"]["reference"] for a in DRIVER_APPLICATIONS)


def test_driver_application_rejects_bad_payload():
    # Pydantic required fields -> 422 when missing entirely
    res = client.post("/api/drivers/apply", json={"fullName": "", "phone": "123"})
    assert res.status_code in (400, 422)
    # Blank-ish values that pass Pydantic but fail business validation -> 400
    res2 = client.post("/api/drivers/apply", json={
        "fullName": "   ", "phone": "123", "city": "X",
        "vehicleType": "SmartMini", "licenseNumber": "ABC12", "agreeTerms": True,
    })
    assert res2.status_code == 400


def test_driver_application_requires_terms():
    res = client.post("/api/drivers/apply", json={
        "fullName": "X", "phone": "+91 98765 44444", "city": "Mumbai",
        "vehicleType": "SmartMini", "licenseNumber": "MH01-1234567", "agreeTerms": False,
    })
    assert res.status_code == 400


def test_admin_approves_application_into_fleet():
    from main import DRIVER_APPLICATIONS, DRIVERS
    res = client.post("/api/drivers/apply", json={
        "fullName": "Approved Driver", "phone": "+91 98765 55555", "city": "Pune",
        "vehicleType": "SmartSUV", "licenseNumber": "MH12-9876543",
        "agreeTerms": True, "criminalRecordDeclaration": True,
    })
    assert res.status_code == 200, res.text
    app_id = res.json()["application"]["id"]
    before = len(DRIVERS)
    # Admin-only: no key -> 401
    assert client.post(f"/api/admin/driver-applications/{app_id}/approve").status_code == 401
    # Gated flow: docs + cleared background check, then approval.
    res_docs = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                files={"licencePhoto": ("l.png", _fake_png_bytes((200, 60, 60)), "image/png"),
                       "vehiclePhoto": ("v.png", _fake_png_bytes((60, 120, 200)), "image/png")})
    assert res_docs.status_code == 200, res_docs.text
    for d in res_docs.json()["documents"]:
        assert d["check"]["status"] == "OK", d
    client.post(f"/api/admin/driver-applications/{app_id}/background-check",
                headers={"X-Admin-Key": ADMIN_KEY}, json={"status": "CLEARED"})
    ok = client.post(f"/api/admin/driver-applications/{app_id}/approve",
                     headers={"X-Admin-Key": ADMIN_KEY})
    assert ok.status_code == 200, ok.text
    assert ok.json()["application"]["status"] == "APPROVED"
    assert len(DRIVERS) == before + 1
    # Fleet now contains the approved driver
    assert any(d.get("applicationId") == app_id for d in DRIVERS)


# ---------------------------------------------------------------------------
# Driver vetting: documents + background check + approval gate
# ---------------------------------------------------------------------------
def _apply_driver(full_name="Vetted Driver", **overrides):
    payload = {
        "fullName": full_name, "phone": "+91 98765 66666", "email": "v@example.com",
        "city": "Surat", "vehicleType": "SmartSedan",
        "licenseNumber": "GJ05-2020-9988776", "agreeTerms": True,
        "criminalRecordDeclaration": True,
    }
    payload.update(overrides)
    return client.post("/api/drivers/apply", json=payload).json()


def _fake_png_bytes(color=(200, 60, 60), size=(800, 600)):
    """A REAL 800x600 PNG so the automatic document screening passes."""
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_apply_requires_criminal_declaration():
    res = client.post("/api/drivers/apply", json={
        "fullName": "X", "phone": "+91 1", "city": "A", "vehicleType": "SmartMini",
        "licenseNumber": "ABC123", "agreeTerms": True, "criminalRecordDeclaration": False,
    })
    assert res.status_code == 400


def test_documents_upload_and_admin_download():
    app = _apply_driver(full_name="Doc Uploader")
    app_id = app["application"]["id"]
    res = client.post(
        f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
        files={
            "licencePhoto": ("licence.png", _fake_png_bytes((200, 60, 60)), "image/png"),
            "vehiclePhoto": ("vehicle.png", _fake_png_bytes((60, 120, 200)), "image/png"),
        },
    )
    assert res.status_code == 200, res.text
    docs = res.json()["documents"]
    assert {d["type"] for d in docs} == {"licence", "vehicle"}
    # 🔍 auto-screening passes for real, distinct photos
    assert all((d.get("check") or {}).get("status") == "OK" for d in docs), docs
    # Admin can download; no key -> 401
    doc_id = docs[0]["id"]
    assert client.get(f"/api/admin/driver-applications/{app_id}/documents/{doc_id}").status_code == 401
    ok = client.get(f"/api/admin/driver-applications/{app_id}/documents/{doc_id}",
                    headers={"X-Admin-Key": ADMIN_KEY})
    assert ok.status_code == 200
    assert ok.headers["content-type"].startswith("image/")
    # Reject bad file type
    bad = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                      files={"licencePhoto": ("x.exe", b"123456789012345678901234567890", "application/x-msdownload")})
    assert bad.status_code == 400


def test_approval_requires_cleared_background_and_docs():
    app = _apply_driver(full_name="Gate Tester")
    app_id = app["application"]["id"]
    # 1) Approve before docs/background -> 400
    res = client.post(f"/api/admin/driver-applications/{app_id}/approve",
                      headers={"X-Admin-Key": ADMIN_KEY})
    assert res.status_code == 400
    # 2) Upload docs (distinct real photos → auto-check OK)
    client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                files={"licencePhoto": ("l.png", _fake_png_bytes((200, 60, 60)), "image/png"),
                       "vehiclePhoto": ("v.png", _fake_png_bytes((60, 120, 200)), "image/png")})
    # 3) Clear background check
    bg = client.post(f"/api/admin/driver-applications/{app_id}/background-check",
                     headers={"X-Admin-Key": ADMIN_KEY},
                     json={"status": "CLEARED", "note": "Police certificate verified"})
    assert bg.status_code == 200
    assert bg.json()["application"]["backgroundCheck"]["status"] == "CLEARED"
    # 4) Now approve works
    ok = client.post(f"/api/admin/driver-applications/{app_id}/approve",
                     headers={"X-Admin-Key": ADMIN_KEY})
    assert ok.status_code == 200
    assert ok.json()["application"]["status"] == "APPROVED"


def test_background_flag_rejects_application():
    app = _apply_driver(full_name="Flagged Person")
    app_id = app["application"]["id"]
    res = client.post(f"/api/admin/driver-applications/{app_id}/background-check",
                      headers={"X-Admin-Key": ADMIN_KEY},
                      json={"status": "FLAGGED", "note": "Record mismatch"})
    assert res.status_code == 200
    assert res.json()["application"]["status"] == "REJECTED"


# ---------------------------------------------------------------------------
# Driver protection (two-way safety)
# ---------------------------------------------------------------------------
def _new_trip():
    token = _token()
    trip = client.post("/api/trips", headers={"Authorization": f"Bearer {token}"}, json={
        "pickupLocation": "A", "dropoffLocation": "B", "distanceKm": 5,
        "riderName": "Aayushi S.",
    }).json()
    return trip


def test_rider_verify_records_proof():
    trip = _new_trip()
    url = f"/api/trips/{trip['id']}/rider-verify"
    body = {"verified": True, "method": "ID shown at pickup"}
    # Used to be open to anyone AND returned the full trip incl. its secret
    # accessToken, so walking sequential ids harvested every ride's token.
    assert client.post(url, json=body).status_code in (401, 403)
    res = client.post(url, json=body, headers={"X-Trip-Token": trip["accessToken"]})
    assert res.status_code == 200
    assert res.json()["trip"]["riderVerified"] is True
    assert "accessToken" not in res.json()["trip"]


def test_driver_alert_flow_and_admin_exoneration():
    trip = _new_trip()
    res = client.post(f"/api/trips/{trip['id']}/driver-alert", json={
        "reason": "Suspected illegal items in bag",
        "notes": "Rider refused inspection",
    }, headers={"X-Trip-Token": trip["accessToken"]})
    assert res.status_code == 200, res.text
    alert = res.json()["alert"]
    assert alert["status"] == "OPEN"
    assert alert["rideCode"] == trip["rideCode"]
    assert "exonerate" in res.json()["guide"].lower()
    # Attach evidence
    ev = client.post(f"/api/trips/{trip['id']}/driver-alerts/{alert['id']}/evidence",
                     files={"file": ("proof.png", _fake_png_bytes(), "image/png")},
                     headers={"X-Trip-Token": trip["accessToken"]})
    assert ev.status_code == 200
    # Admin exonerates the driver
    ok = client.post(f"/api/admin/driver-alerts/{alert['id']}/resolve",
                     headers={"X-Admin-Key": ADMIN_KEY},
                     json={"outcome": "EXONERATED", "note": "Rider confirmed at fault"})
    assert ok.status_code == 200
    assert ok.json()["alert"]["driverExonerated"] is True
    assert ok.json()["alert"]["status"] == "RESOLVED"


def test_driver_alert_requires_reason():
    trip = _new_trip()
    res = client.post(f"/api/trips/{trip['id']}/driver-alert", json={"reason": ""},
                      headers={"X-Trip-Token": trip["accessToken"]})
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# 🧭 I18n: international languages (RU / JA / ZH / FR / DE) + help & assistant
# ---------------------------------------------------------------------------

def test_assistant_answers_in_english_and_other_languages():
    en = client.post("/api/assistant", json={"message": "how do I book a ride?", "language": "en"})
    assert en.status_code == 200, en.text
    body = en.json()
    assert body["intent"] == "book"
    assert "Ride" in body["reply"] or "book" in body["reply"].lower()
    assert len(body["suggestions"]) >= 4

    ru = client.post("/api/assistant", json={"message": "как заказать поездку?", "language": "ru"})
    assert ru.status_code == 200
    assert ru.json()["language"] == "ru"
    # Reply should be Russian after matching a Russian keyword.
    assert ru.json()["intent"] == "book"

    zh = client.post("/api/assistant", json={"message": "如何预约行程", "language": "zh-CN"})
    assert zh.status_code == 200
    assert zh.json()["language"] == "zh"
    assert zh.json()["intent"] == "book"

    ja = client.post("/api/assistant", json={"message": "予約方法", "language": "ja"})
    assert ja.status_code == 200
    assert ja.json()["intent"] == "book"

    de = client.post("/api/assistant", json={"message": "wie buche ich eine fahrt", "language": "de"})
    assert de.status_code == 200
    assert de.json()["intent"] == "book"

    fr = client.post("/api/assistant", json={"message": "comment réserver une course", "language": "fr"})
    assert fr.status_code == 200
    assert fr.json()["intent"] == "book"


def test_assistant_falls_back_to_local_help_without_false_claims():
    res = client.post("/api/assistant", json={"message": "do you call ambulances for me?", "language": "en"})
    assert res.status_code == 200
    assert res.json()["intent"] == "sos"
    # The SOS answer must not claim the app calls emergency services.
    assert "call" not in res.json()["reply"].lower() or "not a phone call" in res.json()["reply"].lower()


def test_support_request_flow_and_admin_resolution():
    res = client.post("/api/support/requests", json={
        "name": "Rider Namesh", "email": "rider@example.com",
        "category": "report_driver", "rideCode": "SC-2026-000001",
        "message": "Driver was rude and took a longer route.", "language": "en",
    })
    assert res.status_code == 200, res.text
    req = res.json()["request"]
    assert req["status"] == "OPEN"
    assert req["reference"].startswith("SRV-")
    assert req["category"] == "report_driver"

    admin_list = client.get("/api/admin/support-requests", headers={"X-Admin-Key": ADMIN_KEY})
    assert admin_list.status_code == 200
    assert any(r["id"] == req["id"] for r in admin_list.json())

    resolved = client.post(f"/api/admin/support-requests/{req['id']}/resolve",
                           headers={"X-Admin-Key": ADMIN_KEY},
                           json={"note": "Contacted rider, driver counselled."})
    assert resolved.status_code == 200
    assert resolved.json()["request"]["status"] == "RESOLVED"
    assert resolved.json()["request"]["resolutionNote"]


def test_support_request_rejects_empty_message():
    res = client.post("/api/support/requests", json={
        "category": "other", "message": "   ",
    })
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# 🔍 Automatic document screening (wrong/corrupt/tiny/duplicate photos)
# ---------------------------------------------------------------------------

def test_doc_screening_rejects_corrupt_or_tiny_upload_and_blocks_approval():
    app = _apply_driver(full_name="Bad Uploader")
    app_id = app["application"]["id"]
    # Corrupt file renamed to .png → server accepts (>50 bytes), auto-check REJECTED
    res = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                      files={"licencePhoto": ("licence.png", b"not-a-png-just-text-bytes-padded-" * 3, "image/png")})
    assert res.status_code == 200, res.text
    assert res.json()["documents"][0]["check"]["status"] == "REJECTED"
    # Tiny 1x1 photo → REJECTED (too small)
    from io import BytesIO
    from PIL import Image
    tiny = BytesIO()
    Image.new("RGB", (1, 1), (0, 0, 0)).save(tiny, format="PNG")
    res2 = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                       files={"vehiclePhoto": ("v.png", tiny.getvalue(), "image/png")})
    assert res2.status_code == 200
    assert res2.json()["documents"][0]["check"]["status"] == "REJECTED"
    # Even a CLEARED background check cannot approve while a doc is REJECTED
    client.post(f"/api/admin/driver-applications/{app_id}/background-check",
                headers={"X-Admin-Key": ADMIN_KEY}, json={"status": "CLEARED"})
    ok = client.post(f"/api/admin/driver-applications/{app_id}/approve",
                     headers={"X-Admin-Key": ADMIN_KEY})
    assert ok.status_code == 400
    assert "re-upload" in ok.json()["detail"].lower()


def test_doc_screening_detects_duplicate_photo_across_types():
    app = _apply_driver(full_name="Same Photo Guy")
    app_id = app["application"]["id"]
    same = _fake_png_bytes((120, 40, 40))  # identical bytes for both slots
    res = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                      files={"licencePhoto": ("l.png", same, "image/png"),
                             "vehiclePhoto": ("v.png", same, "image/png")})
    assert res.status_code == 200, res.text
    by_type = {d["type"]: d for d in res.json()["documents"]}
    assert by_type["licence"]["check"]["status"] == "OK"
    assert by_type["vehicle"]["check"]["status"] == "REJECTED"
    assert "same photo" in " ".join(by_type["vehicle"]["check"]["issues"]).lower()
    # Approve still blocked
    client.post(f"/api/admin/driver-applications/{app_id}/background-check",
                headers={"X-Admin-Key": ADMIN_KEY}, json={"status": "CLEARED"})
    ok = client.post(f"/api/admin/driver-applications/{app_id}/approve",
                     headers={"X-Admin-Key": ADMIN_KEY})
    assert ok.status_code == 400


def test_doc_screening_marks_unusual_shape_as_review_not_rejected():
    app = _apply_driver(full_name="Portrait Vehicle")
    app_id = app["application"]["id"]
    # Very tall, narrow "photo" → REVIEW, but still owner-decidable (not blocked)
    res = client.post(f"/api/drivers/apply/{app_id}/documents", headers=_upload_hdr(app_id),
                      files={"vehiclePhoto": ("v.png", _fake_png_bytes((200, 60, 60), size=(300, 2000)), "image/png")})
    assert res.status_code == 200
    assert res.json()["documents"][0]["check"]["status"] == "REVIEW"


# ---------------------------------------------------------------------------
# 🔑 Owner admin key rotation (change the access key without a redeploy)
# ---------------------------------------------------------------------------

def test_owner_can_change_admin_key_without_redeploy():
    import main as main_mod
    main_mod._drop_admin_credentials()
    new_key = "owner-super-secret-2026"

    # Wrong current key → 401
    r = client.post("/api/admin/rotate-key",
                    headers={"X-Admin-Key": "wrong-key-123"},
                    json={"newKey": new_key})
    assert r.status_code == 401
    # Too short → 400
    r = client.post("/api/admin/rotate-key",
                    headers={"X-Admin-Key": ADMIN_KEY},
                    json={"newKey": "short"})
    assert r.status_code == 400
    # Same as current → 400
    r = client.post("/api/admin/rotate-key",
                    headers={"X-Admin-Key": ADMIN_KEY},
                    json={"newKey": ADMIN_KEY})
    assert r.status_code == 400
    # Rotate with the current (dev) key → 200; old key dies, new key works
    r = client.post("/api/admin/rotate-key",
                    headers={"X-Admin-Key": ADMIN_KEY},
                    json={"newKey": new_key})
    assert r.status_code == 200, r.text
    assert main_mod._admin_credentials.get("hash") and "salt" in main_mod._admin_credentials
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": ADMIN_KEY}).status_code == 401
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": new_key}).status_code == 200
    # Credentials file persisted (survives restart)
    with open(main_mod._admin_creds_file()) as f:
        import json as _json
        assert _json.load(f).get("hash")

    # Owner can reset back to the environment value (recovery path)
    r = client.post("/api/admin/reset-key-to-default", headers={"X-Admin-Key": new_key})
    assert r.status_code == 200, r.text
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": ADMIN_KEY}).status_code == 200
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": new_key}).status_code == 401


# ---------------------------------------------------------------------------
# 🤖 AI Safety Agent (LangChain ReAct) — tools + graceful fallback.
# These tests run WITHOUT an LLM API key: the endpoint must transparently
# fall back to the scripted assistant, and every tool must work against the
# real data stores.
# ---------------------------------------------------------------------------
def _book_trip_for_agent():
    res = client.post("/api/bookings", json={
        "riderName": "Agent Test Rider",
        "pickupLocation": "Gota, Ahmedabad",
        "dropoffLocation": "Chandlodia, Ahmedabad",
        "distanceKm": 3.2,
        "fare": 64.0,
        "status": "IN_PROGRESS",
    })
    assert res.status_code == 200, res.text
    return res.json()


def test_agent_endpoint_falls_back_without_api_key(monkeypatch):
    import main as main_mod
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    main_mod._safety_agent = None
    main_mod._safety_agent_error = None
    res = client.post("/api/agent", json={"message": "Is SOS real?", "language": "en"})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["engine"] == "fallback"
    assert data["fallbackReason"]
    assert data["reply"]  # scripted assistant still answers
    assert data["suggestions"]


def test_agent_tool_get_ride_status_unknown_code():
    import main as main_mod
    out = main_mod.agent_get_ride_status(ride_code="SC-NOPE")
    assert "no active ride" in out.lower() or "not found" in out.lower()


def test_agent_tool_share_creates_link_for_family():
    import main as main_mod
    trip = _book_trip_for_agent()
    code = trip["rideCode"]
    out = main_mod.agent_share_live_location(ride_code=code)
    assert f"/track/" in out
    link = main_mod._trip_share_link(trip)
    assert link is not None and link["bookingId"] == str(trip["id"])
    assert any(l.get("bookingId") == str(trip["id"]) for l in main_mod.SHARE_LINKS.values())
    # Second call reuses the same link (idempotent)
    out2 = main_mod.agent_share_live_location(ride_code=code)
    assert out == out2


def test_agent_tool_sos_marks_trip_danger_and_logs_emergency():
    import main as main_mod
    trip = _book_trip_for_agent()
    code = trip["rideCode"]
    # Rider adds emergency contacts in Live Guard (stored on the live trip object)
    main_mod._find_trip_by_code(code)["emergencyContacts"] = [{"name": "Mom", "phone": "+91 98765 00001"}]
    out = main_mod.agent_trigger_sos(ride_code=code, reason="rider felt unsafe (test)")
    assert "sos fired" in out.lower()
    updated = main_mod._find_trip_by_code(code)
    assert updated["status"] == "DANGER"
    assert updated.get("sosAt")
    rec = next((e for e in main_mod.EMERGENCIES if e.get("rideCode") == code), None)
    assert rec is not None
    assert rec["reason"] == "rider felt unsafe (test)"
    assert rec["contacts"], "saved emergency contacts must be attached to the alert"


def test_agent_tool_report_driver_files_support_request():
    import main as main_mod
    trip = _book_trip_for_agent()
    before = len(main_mod.SUPPORT_REQUESTS)
    out = main_mod.agent_report_driver(ride_code=trip["rideCode"], reason="driver was rude")
    assert "SRV-" in out
    assert len(main_mod.SUPPORT_REQUESTS) == before + 1
    req = main_mod.SUPPORT_REQUESTS[-1]
    assert req["category"] == "report_driver"
    assert req["rideCode"] == trip["rideCode"]
    assert req["status"] == "OPEN"


def test_agent_endpoint_resolves_active_ride_for_context():
    import main as main_mod
    trip = _book_trip_for_agent()
    res = client.post("/api/agent", json={
        "message": "Where is my driver?", "language": "en", "rideCode": trip["rideCode"],
    }, headers={"X-Trip-Token": trip["accessToken"]})
    assert res.status_code == 200, res.text
    assert res.json()["activeRideCode"] == trip["rideCode"]


def test_agent_tips_tool_returns_local_tips():
    import main as main_mod
    out = main_mod.agent_get_safety_tips(topic="night")
    assert "Live Guard" in out


# ---------------------------------------------------------------------------
# 📱 Live cabin video — Content-Type must match what the phone encoded.
# Hardcoding video/webm used to leave the family tracker black on phones
# (iOS records/needs video/mp4; the tracker also only accepted webm).
# ---------------------------------------------------------------------------
def test_video_chunk_media_type_preserved_end_to_end():
    link_id = "RIDE_TEST_MP4_WEBM"
    # iPhone-style MP4 chunk
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"x" * 300
    res = client.post(
        f"/api/video/stream/{link_id}/chunk",
        files={"file": ("chunk_1.mp4", fake_mp4, "video/mp4")},
        data={"lat": "23.0", "lng": "72.5", "durationMs": "5000"},
    )
    assert res.status_code == 200, res.text
    got = client.get(f"/api/video/stream/{link_id}/latest")
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("video/mp4"), got.headers["content-type"]
    assert got.headers.get("X-Chunk-Id")
    assert got.content == fake_mp4
    # Android/desktop-style WebM chunk keeps its type
    fake_webm = b"\x1a\x45\xdf\xa3webm" + b"y" * 300
    res = client.post(
        f"/api/video/stream/{link_id}/chunk",
        files={"file": ("chunk_2.webm", fake_webm, "video/webm")},
        data={},
    )
    assert res.status_code == 200
    got = client.get(f"/api/video/stream/{link_id}/latest")
    assert got.headers["content-type"].startswith("video/webm"), got.headers["content-type"]
    # Scrub endpoint reports the same per-chunk type
    chunk_id = got.headers["X-Chunk-Id"]
    got2 = client.get(f"/api/video/stream/{link_id}/chunk/{chunk_id}")
    assert got2.headers["content-type"].startswith("video/webm")


# ===========================================================================
# 🔐 SECURITY REGRESSION TESTS
# ===========================================================================
def _guest_trip(**overrides):
    body = {"riderName": "Guest Rider", "pickupLocation": "A", "dropoffLocation": "B",
            "distanceKm": 10, "selectedCar": "SmartMini"}
    body.update(overrides)
    res = client.post("/api/trips", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def test_create_trip_ignores_client_fare_status_and_issues_token():
    trip = _guest_trip(fare=1, status="COMPLETED", baseFare=0, surgeMultiplier=0.01)
    assert trip["fare"] > 1                       # server-computed, not the client's ₹1
    assert trip["status"] == "DRIVER_ASSIGNED"    # lifecycle can't be skipped
    assert trip["paymentStatus"] == "UNPAID"
    assert len(trip["accessToken"]) >= 24


@pytest.mark.parametrize("bad", [0, -5, 100000])
def test_create_trip_rejects_absurd_distance(bad):
    res = client.post("/api/trips", json={"pickupLocation": "A", "dropoffLocation": "B", "distanceKm": bad})
    assert res.status_code == 400


def test_trip_lists_are_not_public():
    trip = _guest_trip()
    assert client.get("/api/trips").json() == []
    assert client.get("/api/bookings").json() == []
    admin = client.get("/api/trips", headers={"X-Admin-Key": ADMIN_KEY}).json()
    assert trip["id"] in [t["id"] for t in admin]
    assert all("accessToken" not in t for t in admin)


def test_logged_in_user_only_lists_own_trips():
    a, b = _signup(), _signup()
    for u in (a, b):
        res = client.post("/api/trips", json={"pickupLocation": "A", "dropoffLocation": "B", "distanceKm": 5},
                          headers={"Authorization": f"Bearer {u['token']}"})
        assert res.status_code == 200
    mine = client.get("/api/trips", headers={"Authorization": f"Bearer {a['token']}"}).json()
    assert len(mine) == 1 and mine[0]["userId"] == a["id"]


def test_get_trip_requires_ride_token_owner_or_admin():
    trip = _guest_trip()
    url = f"/api/trips/{trip['id']}"
    assert client.get(url).status_code in (401, 403)
    assert client.get(url, headers={"X-Trip-Token": "wrong"}).status_code in (401, 403)
    ok = client.get(url, headers={"X-Trip-Token": trip["accessToken"]})
    assert ok.status_code == 200 and "accessToken" not in ok.json()
    assert client.get(url, headers={"X-Admin-Key": ADMIN_KEY}).status_code == 200


def test_trip_status_update_requires_access():
    trip = _guest_trip()
    url = f"/api/trips/{trip['id']}/status"
    assert client.post(url, json={"status": "CANCELLED"}).status_code in (401, 403)
    res = client.post(url, json={"status": "CANCELLED"}, headers={"X-Trip-Token": trip["accessToken"]})
    assert res.status_code == 200 and res.json()["status"] == "CANCELLED"


def test_sos_alias_works_and_strangers_get_minimal_view():
    trip = _guest_trip()
    # The old alias crashed (TypeError -> 500). Anonymous SOS must still work...
    res = client.put(f"/api/bookings/{trip['id']}/sos")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "SOS_RECORDED"
    # ...but must not leak the ride's private details to a non-owner.
    assert "driver" not in body["trip"] and "accessToken" not in body["trip"]
    assert len(EMERGENCIES) == 1
    # The ride holder still gets the full record.
    full = client.put(f"/api/trips/{trip['id']}/sos", headers={"X-Trip-Token": trip["accessToken"]})
    assert full.status_code == 200 and "emergency" in full.json() and "driver" in full.json()["trip"]


def test_sos_cannot_be_used_to_claim_someone_elses_guest_ride():
    trip = _guest_trip()
    stranger = _signup()
    client.put(f"/api/trips/{trip['id']}/sos", headers={"Authorization": f"Bearer {stranger['token']}"})
    assert not next(t for t in TRIPS if t["id"] == trip["id"]).get("userId")


def test_evidence_listing_is_admin_only():
    assert client.get("/api/evidence").status_code == 401
    assert client.get("/api/evidence", headers={"X-Admin-Key": ADMIN_KEY}).status_code == 200


def test_evidence_upload_sanitises_filename_and_lists_it():
    res = client.post("/api/evidence/upload", files={"file": ("../../etc/pass wd?.bin", b"x" * 200)})
    assert res.status_code == 200
    name = res.json()["file"]
    assert "/" not in name and ".." not in name and " " not in name and "?" not in name


def test_video_evidence_endpoint_checks_key_and_does_not_crash():
    files = {"file": ("v.webm", b"x" * 300, "video/webm")}
    # Used to raise NameError (HTTP 500) on EVERY call, and returned 200 for a wrong key.
    bad = client.post("/api/video/upload-evidence", files=files, data={"driver_id": "7", "api_key": "nope"})
    assert bad.status_code == 401
    good = client.post("/api/video/upload-evidence", files={"file": ("v.webm", b"x" * 300, "video/webm")},
                       data={"driver_id": "../../evil", "api_key": "sk_test_smartcab_vault_9982"})
    assert good.status_code == 200, good.text
    import os, main as main_mod
    saved = good.json()["file_path"]
    assert os.path.dirname(os.path.abspath(saved)) == os.path.abspath(main_mod.EVIDENCE_VAULT_DIR)


@pytest.mark.parametrize("evil", ["%2e%2e", "..", "a%2Fb", "x" * 80])
def test_video_and_track_endpoints_reject_unsafe_link_ids(evil):
    for method, path in (("get", f"/api/video/stream/{evil}/meta"),
                         ("get", f"/api/location/track/{evil}")):
        res = getattr(client, method)(path)
        assert res.status_code in (400, 404), (path, res.status_code)


def test_share_links_need_unguessable_ids():
    base = {"bookingId": 1, "riderName": "R"}
    weak = client.post("/api/location/share", json={**base, "linkId": "RIDE_12_lx3k"})
    assert weak.status_code == 400
    minted = client.post("/api/location/share", json=base).json()
    assert len(minted["linkId"]) >= 24
    strong = "RIDE_" + "a1b2c3d4e5" * 3
    assert client.post("/api/location/share", json={**base, "linkId": strong}).json()["linkId"] == strong


def test_ping_rejects_out_of_range_coordinates():
    link = client.post("/api/location/share", json={"bookingId": 1}).json()["linkId"]
    res = client.post(f"/api/location/track/{link}/ping", json={"lat": 999, "lng": 10})
    assert res.status_code == 400


def test_agent_never_resolves_a_ride_the_caller_cannot_access():
    victim = _guest_trip()
    # Anonymous caller who merely knows the (sequential, guessable) ride code:
    res = client.post("/api/agent", json={"message": "where is the driver?", "rideCode": victim["rideCode"]})
    assert res.status_code == 200
    assert res.json()["activeRideCode"] is None
    # ...and no "newest active ride" fallback for anonymous callers either.
    res2 = client.post("/api/agent", json={"message": "where is my driver?"})
    assert res2.json()["activeRideCode"] is None


def test_agent_tools_are_pinned_to_the_authorised_ride_inside_a_request():
    import main as main_mod
    mine, other = _guest_trip(), _guest_trip()
    token = main_mod._AGENT_ALLOWED_RIDE.set(mine["rideCode"])
    try:
        # A prompt-injected model asking about someone else's ride gets MY ride.
        out = main_mod.agent_get_ride_status(ride_code=other["rideCode"])
        assert mine["rideCode"] in out and other["rideCode"] not in out
    finally:
        main_mod._AGENT_ALLOWED_RIDE.reset(token)
    token = main_mod._AGENT_ALLOWED_RIDE.set("")
    try:
        assert "No active ride" in main_mod.agent_get_ride_status(ride_code=other["rideCode"])
    finally:
        main_mod._AGENT_ALLOWED_RIDE.reset(token)


def test_wrong_admin_keys_get_throttled():
    codes = [client.get("/api/admin/stats", headers={"X-Admin-Key": f"guess-{i}"}).status_code for i in range(25)]
    assert codes[0] == 401 and codes[-1] == 429


# ===========================================================================
# 💳 PAYMENT GATEWAY (Razorpay) — provider calls are mocked, signatures are real
# ===========================================================================
import hashlib
import hmac as _hmac

RZP_SECRET = "test_key_secret_123"
RZP_WEBHOOK_SECRET = "whsec_test_456"


def _rzp_sig(order_id, payment_id, secret=RZP_SECRET):
    return _hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


@pytest.fixture
def razorpay(monkeypatch):
    import main as main_mod
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_abc123")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", RZP_SECRET)
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", RZP_WEBHOOK_SECRET)
    calls = []

    def fake(path, body):
        calls.append((path, body))
        return {"id": f"order_TEST{len(calls)}", "amount": body["amount"], "currency": body["currency"]}

    monkeypatch.setattr(main_mod, "_razorpay_request", fake)
    return calls


def _tok(trip):
    return {"X-Trip-Token": trip["accessToken"]}


def test_payments_report_disabled_and_refuse_without_keys():
    assert client.get("/api/payments/config").json() == {
        "enabled": False, "keyId": None, "currency": "INR", "provider": "razorpay"}
    trip = _guest_trip()
    res = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip))
    assert res.status_code == 503


def test_payment_config_exposes_only_the_public_key_id(razorpay):
    cfg = client.get("/api/payments/config").json()
    assert cfg["enabled"] is True and cfg["keyId"] == "rzp_test_abc123"
    assert RZP_SECRET not in str(cfg)


def test_order_amount_comes_from_server_fare_never_the_client(razorpay):
    trip = _guest_trip(fare=1)  # attacker-supplied ₹1 fare is ignored at booking...
    res = client.post("/api/payments/create-order",
                      json={"tripId": trip["id"], "amount": 100}, headers=_tok(trip))  # ...and here
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["amount"] == int(round(trip["fare"] * 100)) and body["amount"] > 100
    assert razorpay[0][0] == "/orders" and razorpay[0][1]["amount"] == body["amount"]
    assert body["keyId"] == "rzp_test_abc123" and body["currency"] == "INR"
    assert RZP_SECRET not in res.text


def test_guest_can_pay_but_strangers_cannot(razorpay):
    trip = _guest_trip()
    url = "/api/payments/create-order"
    assert client.post(url, json={"tripId": trip["id"]}).status_code in (401, 403)
    assert client.post(url, json={"tripId": trip["id"]}, headers={"X-Trip-Token": "nope"}).status_code in (401, 403)
    stranger = _signup()
    assert client.post(url, json={"tripId": trip["id"]},
                       headers={"Authorization": f"Bearer {stranger['token']}"}).status_code in (401, 403)
    assert client.post(url, json={"tripId": trip["id"]}, headers=_tok(trip)).status_code == 200
    assert client.post(url, json={"tripId": 99999}, headers=_tok(trip)).status_code == 404


def test_logged_in_owner_can_pay_without_a_ride_token(razorpay):
    user = _signup()
    auth = {"Authorization": f"Bearer {user['token']}"}
    trip = client.post("/api/trips", json={"pickupLocation": "A", "dropoffLocation": "B", "distanceKm": 6},
                       headers=auth).json()
    assert client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=auth).status_code == 200


def test_create_order_is_idempotent(razorpay):
    trip = _guest_trip()
    first = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    again = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    assert first["orderId"] == again["orderId"] and len(razorpay) == 1


def test_verified_payment_marks_ride_paid_and_blocks_double_payment(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    pay_id = "pay_ABC123"
    ok = client.post("/api/payments/verify", headers=_tok(trip), json={
        "tripId": trip["id"], "razorpay_order_id": order["orderId"], "razorpay_payment_id": pay_id,
        "razorpay_signature": _rzp_sig(order["orderId"], pay_id)})
    assert ok.status_code == 200 and ok.json()["status"] == "PAID"
    stored = next(t for t in TRIPS if t["id"] == trip["id"])
    assert stored["paymentStatus"] == "PAID" and stored["amountPaid"] == pytest.approx(trip["fare"])
    # Verifying again is harmless, paying again is refused.
    assert client.post("/api/payments/verify", headers=_tok(trip), json={
        "tripId": trip["id"], "razorpay_order_id": order["orderId"], "razorpay_payment_id": pay_id,
        "razorpay_signature": _rzp_sig(order["orderId"], pay_id)}).status_code == 200
    assert client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).status_code == 409


def test_forged_signature_never_marks_a_ride_paid(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    bad = client.post("/api/payments/verify", headers=_tok(trip), json={
        "tripId": trip["id"], "razorpay_order_id": order["orderId"], "razorpay_payment_id": "pay_X",
        "razorpay_signature": _rzp_sig(order["orderId"], "pay_X", secret="attacker-guess")})
    assert bad.status_code == 400
    assert next(t for t in TRIPS if t["id"] == trip["id"])["paymentStatus"] == "UNPAID"


def test_order_of_another_ride_cannot_be_used_to_pay_this_ride(razorpay):
    a, b = _guest_trip(), _guest_trip()
    order_b = client.post("/api/payments/create-order", json={"tripId": b["id"]}, headers=_tok(b)).json()
    res = client.post("/api/payments/verify", headers=_tok(a), json={
        "tripId": a["id"], "razorpay_order_id": order_b["orderId"], "razorpay_payment_id": "pay_Z",
        "razorpay_signature": _rzp_sig(order_b["orderId"], "pay_Z")})
    assert res.status_code == 404
    assert next(t for t in TRIPS if t["id"] == a["id"])["paymentStatus"] == "UNPAID"


def test_cancelled_ride_cannot_be_paid(razorpay):
    trip = _guest_trip()
    client.post(f"/api/trips/{trip['id']}/status", json={"status": "CANCELLED"}, headers=_tok(trip))
    assert client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).status_code == 400


def _webhook(event, secret=RZP_WEBHOOK_SECRET, signature=None):
    import json as _json
    raw = _json.dumps(event).encode()
    sig = signature if signature is not None else _hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/api/payments/webhook", content=raw,
                       headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"})


def _captured(order, amount=None, pay_id="pay_WH1"):
    return {"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": pay_id, "order_id": order["orderId"], "amount": amount if amount is not None else order["amount"],
        "status": "captured", "method": "upi"}}}}


def test_webhook_marks_paid_even_if_the_browser_never_verified(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    assert _webhook(_captured(order)).status_code == 200
    stored = next(t for t in TRIPS if t["id"] == trip["id"])
    assert stored["paymentStatus"] == "PAID" and stored["payments"][0]["method"] == "upi"
    assert _webhook(_captured(order)).status_code == 200  # replay is harmless


def test_webhook_rejects_bad_signature_and_wrong_amount(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    assert _webhook(_captured(order), signature="deadbeef").status_code == 400
    assert _webhook(_captured(order), secret="wrong-secret").status_code == 400
    assert _webhook(_captured(order, amount=100)).status_code == 200  # signed but underpaid
    assert next(t for t in TRIPS if t["id"] == trip["id"])["paymentStatus"] == "UNPAID"


def test_webhook_needs_a_configured_secret(monkeypatch):
    monkeypatch.delenv("RAZORPAY_WEBHOOK_SECRET", raising=False)
    assert client.post("/api/payments/webhook", content=b"{}",
                       headers={"X-Razorpay-Signature": "x"}).status_code == 503


def test_admin_payments_report_requires_admin_and_totals(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    _webhook(_captured(order))
    assert client.get("/api/admin/payments").status_code == 401
    rep = client.get("/api/admin/payments", headers={"X-Admin-Key": ADMIN_KEY}).json()
    assert rep["collectedInr"] == pytest.approx(trip["fare"]) and rep["payments"][0]["status"] == "PAID"
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": ADMIN_KEY}).json()["paymentsCollectedInr"] == pytest.approx(trip["fare"])


def test_razorpay_http_client_sends_basic_auth_json_and_fails_safely(monkeypatch):
    """Exercises the REAL _razorpay_request against a local fake Razorpay."""
    import base64, json as _json, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import main as main_mod

    seen = {}

    class Fake(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code = 400 if seen["body"].get("amount") == 1 else 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(_json.dumps({"id": "order_LIVE1", "amount": seen["body"]["amount"]}).encode())

        def log_message(self, *a):  # keep test output clean
            pass

    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_id")
        monkeypatch.setenv("RAZORPAY_KEY_SECRET", "rzp_secret")
        monkeypatch.setattr(main_mod, "RAZORPAY_API_BASE", f"http://127.0.0.1:{server.server_port}/v1")
        out = main_mod._razorpay_request("/orders", {"amount": 16500, "currency": "INR"})
        assert out["id"] == "order_LIVE1" and seen["path"] == "/v1/orders"
        assert seen["auth"] == "Basic " + base64.b64encode(b"rzp_test_id:rzp_secret").decode()
        assert seen["body"] == {"amount": 16500, "currency": "INR"}
        # Provider rejection -> a clean 502 for the rider, never a stack trace or leaked secret.
        with pytest.raises(main_mod.HTTPException) as exc:
            main_mod._razorpay_request("/orders", {"amount": 1, "currency": "INR"})
        assert exc.value.status_code == 502 and "rzp_secret" not in str(exc.value.detail)
    finally:
        server.shutdown()


# ===========================================================================
# 🔎 Fixes from the independent review
# ===========================================================================
def test_user_trips_never_leak_a_guests_ride_by_matching_the_name():
    guest = _guest_trip(riderName="Victim Vee")
    imposter = client.post("/api/auth/signup", json={
        "name": "Victim Vee", "email": "imposter@example.com", "phone": "+91 90000 11111",
        "password": "supersecure123"}).json()
    rows = client.get(f"/api/users/{imposter['id']}/trips",
                      headers={"Authorization": f"Bearer {imposter['token']}"}).json()
    assert all(r["id"] != guest["id"] for r in rows)
    assert all("accessToken" not in r for r in rows)


def test_surge_pricing_uses_server_time_not_a_client_chosen_time():
    import main as main_mod
    a = _guest_trip(bookingTime="2030-01-01T03:00:00+05:30")
    b = _guest_trip()
    assert a["surgeMultiplier"] == b["surgeMultiplier"] and a["fare"] == b["fare"]


def test_unverified_sos_alerts_admins_but_does_not_change_the_ride():
    trip = _guest_trip()
    client.put(f"/api/trips/{trip['id']}/sos")
    stored = next(t for t in TRIPS if t["id"] == trip["id"])
    assert stored["status"] == "DRIVER_ASSIGNED"
    assert EMERGENCIES[-1]["unverified"] is True and EMERGENCIES[-1]["contacts"] == []
    client.put(f"/api/trips/{trip['id']}/sos", headers={"X-Trip-Token": trip["accessToken"]})
    assert next(t for t in TRIPS if t["id"] == trip["id"])["status"] == "DANGER"


def test_paid_ride_cannot_be_cancelled(razorpay):
    trip = _guest_trip()
    order = client.post("/api/payments/create-order", json={"tripId": trip["id"]}, headers=_tok(trip)).json()
    _webhook(_captured(order))
    res = client.post(f"/api/trips/{trip['id']}/status", json={"status": "CANCELLED"}, headers=_tok(trip))
    assert res.status_code == 409


def test_driver_alert_endpoints_need_ride_access():
    trip = _guest_trip()
    url = f"/api/trips/{trip['id']}/driver-alert"
    assert client.post(url, json={"reason": "Suspicious bag"}).status_code in (401, 403)
    assert client.post(url, json={"reason": "Suspicious bag"}, headers=_tok(trip)).status_code == 200


def test_admin_key_guessing_is_throttled_on_every_endpoint_that_checks_it():
    for i in range(25):
        client.get("/api/trips", headers={"X-Admin-Key": f"guess-{i}"})
    # Even the CORRECT key is refused while this client is locked out.
    assert client.get("/api/admin/stats", headers={"X-Admin-Key": ADMIN_KEY}).status_code == 429
