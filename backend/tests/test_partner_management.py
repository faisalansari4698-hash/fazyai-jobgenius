from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.db import calculate_commission_cents, get_user_by_email


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "JOBGENIUS_SESSION_SECRET",
        "test-session-secret-with-more-than-32-characters",
    )
    monkeypatch.setenv("JOBGENIUS_DB_PATH", str(tmp_path / "partners.db"))
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("JOBGENIUS_ADMIN_EMAILS", "admin@example.com")
    auth._attempts.clear()
    with TestClient(main.app) as test_client:
        yield test_client
    auth._attempts.clear()


def register(client, email, referral_code=None):
    return client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "a-unique-test-password",
            "privacy_acknowledged": True,
            "referral_code": referral_code,
        },
    )


def test_commission_rounds_minor_units_half_up():
    assert calculate_commission_cents(12_345, Decimal("20")) == 2_469
    assert calculate_commission_cents(2, Decimal("25")) == 1
    assert calculate_commission_cents(1, Decimal("15")) == 0


def test_partner_referral_commission_and_payout_lifecycle(client):
    assert register(client, "partner@example.com").status_code == 200
    partner_cookie = client.cookies.get(auth.SESSION_COOKIE)

    application = client.post(
        "/api/v1/partners/apply",
        json={
            "partner_type": "college",
            "organization_name": "Example College",
            "contact_name": "Partner Contact",
        },
    )
    assert application.status_code == 201
    partner_id = application.json()["id"]
    referral_code = application.json()["referral_code"]
    assert application.json()["status"] == "pending"
    assert client.get("/api/v1/admin/partners").status_code == 403

    client.cookies.clear()
    assert register(client, "admin@example.com").status_code == 200
    admin_cookie = client.cookies.get(auth.SESSION_COOKIE)
    approval = client.patch(
        f"/api/v1/admin/partners/{partner_id}",
        json={"status": "approved", "commission_rate": 20},
    )
    assert approval.status_code == 200

    client.cookies.set(auth.SESSION_COOKIE, partner_cookie)
    assert client.get("/api/v1/partners/me").json()["referral_link"].endswith(
        f"?ref={referral_code}"
    )
    client.cookies.clear()
    referred_registration = register(client, "referred@example.com", referral_code)
    assert referred_registration.status_code == 200
    referred_user = get_user_by_email(
        client.app.state.session_factory, "referred@example.com"
    )
    assert referred_user is not None
    referred_user_id = referred_user.id

    invalid_referral = register(
        client, "invalid-referral@example.com", "NOT-A-REAL-CODE"
    )
    assert invalid_referral.status_code == 400

    client.cookies.set(auth.SESSION_COOKIE, admin_cookie)
    payment_payload = {
        "user_id": referred_user_id,
        "external_reference": "provider-payment-001",
        "amount_cents": 12_345,
        "currency": "INR",
    }
    recorded = client.post(
        "/api/v1/admin/subscription-payments", json=payment_payload
    )
    assert recorded.status_code == 201
    assert recorded.json()["commission_cents"] == 2_469
    assert client.post(
        "/api/v1/admin/subscription-payments", json=payment_payload
    ).status_code == 409

    client.cookies.set(auth.SESSION_COOKIE, partner_cookie)
    dashboard = client.get("/api/v1/partners/me").json()
    assert dashboard["registrations"] == 1
    assert dashboard["paid_subscriptions"] == 1
    assert dashboard["earnings_cents"] == 2_469
    assert dashboard["available_earnings_cents"] == 2_469
    assert dashboard["referrals"][0]["paid_subscriptions"] == 1

    payout = client.post("/api/v1/partners/payouts")
    assert payout.status_code == 201
    payout_id = payout.json()["id"]
    assert payout.json()["amount_cents"] == 2_469
    assert client.post("/api/v1/partners/payouts").status_code == 409

    client.cookies.set(auth.SESSION_COOKIE, admin_cookie)
    payout_update = client.patch(
        f"/api/v1/admin/payouts/{payout_id}",
        json={"status": "paid", "admin_note": "Transfer confirmed"},
    )
    assert payout_update.status_code == 200
    assert payout_update.json()["status"] == "paid"

    client.cookies.set(auth.SESSION_COOKIE, partner_cookie)
    final_dashboard = client.get("/api/v1/partners/me").json()
    assert final_dashboard["paid_earnings_cents"] == 2_469
    assert final_dashboard["available_earnings_cents"] == 0
    assert final_dashboard["in_payout_cents"] == 0
