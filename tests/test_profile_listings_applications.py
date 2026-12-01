"""Self-service profile, change password, avatars, payment history,
agent applications and listing status/ownership."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import date, timedelta

import pytest
from conftest import _register, _set_role, next_open_slot, sample_property

from app.core.config import settings
from app.services import media
from app.services.payment_providers import bachs

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _h(body: dict) -> dict:
    return {"Authorization": f"Bearer {body['token']}"}


# --- 1. PATCH /auth/me -------------------------------------------------------
async def test_update_me_name_and_phone(client, email_sender):
    body = await _register(client, email_sender, "p1@example.com")
    res = await client.patch(
        "/api/auth/me",
        json={"firstName": " Ada ", "lastName": "Obi", "phone": "+234 812 345 6789"},
        headers=_h(body),
    )
    assert res.status_code == 200, res.text
    out = res.json()
    assert (out["firstName"], out["lastName"], out["phone"]) == ("Ada", "Obi", "+234 812 345 6789")
    assert out["fullName"] == "Ada Obi"
    me = (await client.get("/api/auth/me", headers=_h(body))).json()
    assert me["phone"] == "+234 812 345 6789"


async def test_update_me_partial_and_clear_phone(client, email_sender):
    body = await _register(client, email_sender, "p2@example.com", first="Keep", last="Me")
    await client.patch("/api/auth/me", json={"phone": "08123456789"}, headers=_h(body))
    res = await client.patch("/api/auth/me", json={"phone": "  "}, headers=_h(body))
    assert res.status_code == 200
    assert res.json()["phone"] is None
    assert res.json()["firstName"] == "Keep"


@pytest.mark.parametrize(
    "payload",
    [{"phone": "abc"}, {"phone": "12"}, {"firstName": "  "}, {"firstName": None}],
)
async def test_update_me_rejects_bad_input(client, email_sender, payload):
    body = await _register(client, email_sender, "p3@example.com")
    res = await client.patch("/api/auth/me", json=payload, headers=_h(body))
    assert res.status_code == 422, res.text


async def test_update_me_requires_auth_and_ignores_role(client, email_sender):
    assert (await client.patch("/api/auth/me", json={"phone": "08123456789"})).status_code in (
        401,
        403,
    )
    body = await _register(client, email_sender, "p4@example.com")
    res = await client.patch(
        "/api/auth/me", json={"role": "admin", "email": "evil@example.com"}, headers=_h(body)
    )
    assert res.status_code == 200
    assert res.json()["role"] == "user"
    assert res.json()["email"] == "p4@example.com"


# --- 2. change password --------------------------------------------------------
async def test_change_password_flow(client, email_sender):
    body = await _register(client, email_sender, "cp@example.com")
    h = _h(body)

    wrong = await client.post(
        "/api/auth/change-password",
        json={"currentPassword": "nope-nope1", "newPassword": "BrandNew123"},
        headers=h,
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "wrong_password"

    missing = await client.post(
        "/api/auth/change-password", json={"newPassword": "BrandNew123"}, headers=h
    )
    assert missing.status_code == 400

    same = await client.post(
        "/api/auth/change-password",
        json={"currentPassword": "SecurePass123", "newPassword": "SecurePass123"},
        headers=h,
    )
    assert same.status_code == 422

    weak = await client.post(
        "/api/auth/change-password",
        json={"currentPassword": "SecurePass123", "newPassword": "onlyletters"},
        headers=h,
    )
    assert weak.status_code == 422

    ok = await client.post(
        "/api/auth/change-password",
        json={"currentPassword": "SecurePass123", "newPassword": "BrandNew123"},
        headers=h,
    )
    assert ok.status_code == 200, ok.text

    old = await client.post(
        "/api/auth/login", json={"email": "cp@example.com", "password": "SecurePass123"}
    )
    assert old.status_code == 401
    new = await client.post(
        "/api/auth/login", json={"email": "cp@example.com", "password": "BrandNew123"}
    )
    assert new.status_code == 200


async def test_me_reports_has_password(client, email_sender):
    body = await _register(client, email_sender, "hp@example.com")
    assert body["user"]["hasPassword"] is True


# --- 3. avatar -----------------------------------------------------------------
@pytest.fixture
def fake_media(monkeypatch):
    calls = {"uploaded": 0, "destroyed": []}

    async def upload(data, *, resource_type="image", folder=None):
        calls["uploaded"] += 1
        n = calls["uploaded"]
        return {
            "url": f"https://res.cloudinary.com/test/image/upload/avatar{n}.png",
            "public_id": f"zent/avatars/avatar{n}",
            "resource_type": "image",
        }

    async def destroy(public_id, *, resource_type="image"):
        calls["destroyed"].append(public_id)
        return True

    monkeypatch.setattr(media, "upload_bytes", upload)
    monkeypatch.setattr(media, "destroy", destroy)
    return calls


async def test_avatar_upload_replace_and_remove(client, email_sender, fake_media):
    body = await _register(client, email_sender, "av@example.com")  # plain user, not staff
    h = _h(body)

    res = await client.post(
        "/api/auth/me/avatar", files={"file": ("a.png", PNG, "image/png")}, headers=h
    )
    assert res.status_code == 200, res.text
    assert res.json()["avatarUrl"].endswith("avatar1.png")

    res = await client.post(
        "/api/auth/me/avatar", files={"file": ("b.png", PNG, "image/png")}, headers=h
    )
    assert res.json()["avatarUrl"].endswith("avatar2.png")
    assert fake_media["destroyed"] == ["zent/avatars/avatar1"]  # old asset cleaned up

    res = await client.delete("/api/auth/me/avatar", headers=h)
    assert res.status_code == 200
    assert res.json()["avatarUrl"] is None
    assert fake_media["destroyed"][-1] == "zent/avatars/avatar2"


async def test_avatar_rejects_non_images_and_oversize(client, email_sender, fake_media):
    body = await _register(client, email_sender, "av2@example.com")
    h = _h(body)
    bad = await client.post(
        "/api/auth/me/avatar",
        files={"file": ("x.png", b"<html>not an image</html>", "image/png")},
        headers=h,
    )
    assert bad.status_code == 422
    big = await client.post(
        "/api/auth/me/avatar",
        files={"file": ("x.png", PNG + b"0" * (5 * 1024 * 1024), "image/png")},
        headers=h,
    )
    assert big.status_code == 413
    assert fake_media["uploaded"] == 0
    assert (
        await client.post("/api/auth/me/avatar", files={"file": ("a.png", PNG)})
    ).status_code in (401, 403)


# --- 4. payment history --------------------------------------------------------
def _sign(body: dict) -> tuple[bytes, str]:
    raw = json.dumps(body).encode()
    ts = str(int(time.time()))
    sig = hmac.new(
        settings.BACHS_WEBHOOK_SECRET.encode(), ts.encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    return raw, f"t={ts},v1={sig}"


@pytest.fixture
def fake_bachs(monkeypatch):
    async def init(**kwargs):
        ref = kwargs["reference"]
        return {"authorization_url": f"https://pay/{ref}", "reference": ref, "provider_id": "c"}

    monkeypatch.setattr(bachs.provider, "initialize_payment", init)


async def _book(client, pid, headers=None, email="guest@example.com"):
    ci = date.today() + timedelta(days=5)
    res = await client.post(
        "/api/bookings",
        json={
            "propertyId": pid,
            "guestName": "G",
            "guestEmail": email,
            "guestPhone": "+2348000000000",
            "checkIn": ci.isoformat(),
            "checkOut": (ci + timedelta(days=2)).isoformat(),
        },
        headers=headers or {},
    )
    assert res.status_code == 201, res.text
    return res.json()


async def test_payment_history_lifecycle_and_isolation(
    client, email_sender, booking_property, fake_bachs
):
    me = await _register(client, email_sender, "buyer@example.com")
    other = await _register(client, email_sender, "other@example.com")

    empty = await client.get("/api/payments/me", headers=_h(me))
    assert empty.status_code == 200
    assert empty.json()["payments"] == [] and empty.json()["totalPaid"] == 0

    created = await _book(client, booking_property, headers=_h(me), email="buyer@example.com")
    rows = (await client.get("/api/payments/me", headers=_h(me))).json()
    assert rows["total"] == 1
    row = rows["payments"][0]
    assert row["status"] == "PENDING"
    assert row["propertyTitle"] == "The Obsidian Loft"
    assert row["confirmationCode"] == created["booking"]["confirmationCode"]
    assert rows["totalPaid"] == 0

    total = created["booking"]["totalAmount"]
    raw, sig = _sign(
        {
            "type": "collection.succeeded",
            "data": {
                "reference": created["payment"]["reference"],
                "status": "SUCCEEDED",
                "amount": f"{total}.00",
                "currency": "NGN",
            },
        }
    )
    hook = await client.post(
        "/api/payments/webhook/bachs",
        content=raw,
        headers={"content-type": "application/json", "x-bachs-signature-v2": sig},
    )
    assert hook.status_code == 200, hook.text
    paid = (await client.get("/api/payments/me", headers=_h(me))).json()
    assert paid["payments"][0]["status"] == "SUCCESS"
    assert paid["totalPaid"] == total

    # another account sees nothing of it
    theirs = (await client.get("/api/payments/me", headers=_h(other))).json()
    assert theirs["total"] == 0

    assert (await client.get("/api/payments/me")).status_code in (401, 403)


# --- 5. agent applications -----------------------------------------------------
APPLICATION = {
    "fullName": "Olawunmi Adeleke",
    "email": "Ola@Example.com",
    "phone": "+2348012345678",
    "experience": "3-5 years",
    "primaryMarket": "Lekki Phase 1",
    "licenseNumber": "REN-123",
    "message": "I manage 12 units.",
}


async def test_agent_application_submit_and_review(client, admin_auth, email_sender):
    res = await client.post("/api/agents/applications", json=APPLICATION)  # public, no auth
    assert res.status_code == 201, res.text
    app_id = res.json()["id"]

    # resubmitting while pending refreshes the same row
    again = await client.post(
        "/api/agents/applications", json={**APPLICATION, "message": "Updated note"}
    )
    assert again.json()["id"] == app_id

    listing = (await client.get("/api/admin/agent-applications", headers=admin_auth)).json()
    assert listing["total"] == 1
    entry = listing["applications"][0]
    assert entry["email"] == "ola@example.com" and entry["message"] == "Updated note"
    assert entry["status"] == "PENDING"

    reviewed = await client.patch(
        f"/api/admin/agent-applications/{app_id}", json={"status": "APPROVED"}, headers=admin_auth
    )
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "APPROVED"
    assert reviewed.json()["reviewedBy"]

    approved = (
        await client.get("/api/admin/agent-applications?status=APPROVED", headers=admin_auth)
    ).json()
    assert approved["total"] == 1

    # after review, a new submission from the same email opens a fresh application
    third = await client.post("/api/agents/applications", json=APPLICATION)
    assert third.json()["id"] != app_id


async def test_agent_application_validation_and_access(client, email_sender):
    bad = await client.post("/api/agents/applications", json={**APPLICATION, "email": "nope"})
    assert bad.status_code == 422
    bad = await client.post("/api/agents/applications", json={**APPLICATION, "phone": "1"})
    assert bad.status_code == 422

    user = await _register(client, email_sender, "plain@example.com")
    assert (await client.get("/api/admin/agent-applications", headers=_h(user))).status_code == 403
    assert (await client.get("/api/admin/agent-applications")).status_code in (401, 403)


# --- 6. listing status / ownership --------------------------------------------
async def test_agent_listing_lifecycle(client, email_sender, session_factory, fake_bachs):
    agent = await _register(client, email_sender, "lister@example.com", "Lis", "Ter")
    await _set_role(session_factory, "lister@example.com", "agent")
    ah = _h(agent)

    created = await client.post(
        "/api/properties", json=sample_property(category="Shortlet", period="Per Night"), headers=ah
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert created.json()["status"] == "ACTIVE"

    # the agent's own listing shows up in their dashboard list (auto-assigned)
    mine = (await client.get("/api/agent/properties", headers=ah)).json()
    assert [p["id"] for p in mine] == [pid]

    # publicly listed + bookable
    assert pid in [p["id"] for p in (await client.get("/api/properties")).json()["properties"]]

    # pause
    paused = await client.put(f"/api/properties/{pid}", json={"status": "PAUSED"}, headers=ah)
    assert paused.status_code == 200 and paused.json()["status"] == "PAUSED"
    assert pid not in [p["id"] for p in (await client.get("/api/properties")).json()["properties"]]
    assert (await client.get(f"/api/properties/{pid}")).json()[
        "status"
    ] == "PAUSED"  # direct link ok
    assert pid in [p["id"] for p in (await client.get("/api/agent/properties", headers=ah)).json()]

    # closed to new bookings and tours
    ci = date.today() + timedelta(days=5)
    blocked = await client.post(
        "/api/bookings",
        json={
            "propertyId": pid,
            "guestName": "G",
            "guestEmail": "g@example.com",
            "guestPhone": "+2348000000000",
            "checkIn": ci.isoformat(),
            "checkOut": (ci + timedelta(days=2)).isoformat(),
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "property_unavailable"
    d, t = next_open_slot()
    tour = await client.post(
        "/api/tours",
        json={
            "propertyId": pid,
            "visitorName": "V",
            "visitorEmail": "v@example.com",
            "visitorPhone": "+2348000000000",
            "scheduledDate": d,
            "scheduledTime": t,
        },
    )
    assert tour.status_code == 409

    # resume
    resumed = await client.put(f"/api/properties/{pid}", json={"status": "ACTIVE"}, headers=ah)
    assert resumed.json()["status"] == "ACTIVE"
    assert (await _book_raw(client, pid, ci)).status_code == 201

    # invalid status rejected; explicit null leaves it alone
    assert (
        await client.put(f"/api/properties/{pid}", json={"status": "BOGUS"}, headers=ah)
    ).status_code == 422
    kept = await client.put(
        f"/api/properties/{pid}", json={"status": None, "title": "T2"}, headers=ah
    )
    assert kept.json()["status"] == "ACTIVE" and kept.json()["title"] == "T2"


async def _book_raw(client, pid, ci):
    return await client.post(
        "/api/bookings",
        json={
            "propertyId": pid,
            "guestName": "G",
            "guestEmail": "g@example.com",
            "guestPhone": "+2348000000000",
            "checkIn": ci.isoformat(),
            "checkOut": (ci + timedelta(days=2)).isoformat(),
        },
    )


async def test_agents_cannot_manage_other_agents_listings(
    client, email_sender, session_factory, admin_auth
):
    owner = await _register(client, email_sender, "owner@example.com")
    await _set_role(session_factory, "owner@example.com", "agent")
    rival = await _register(client, email_sender, "rival@example.com")
    await _set_role(session_factory, "rival@example.com", "agent")

    pid = (await client.post("/api/properties", json=sample_property(), headers=_h(owner))).json()[
        "id"
    ]

    assert (
        await client.put(f"/api/properties/{pid}", json={"title": "Hijack"}, headers=_h(rival))
    ).status_code == 403
    assert (await client.delete(f"/api/properties/{pid}", headers=_h(rival))).status_code == 403

    # an admin can still assign the rival, after which they may manage it
    rival_id = (await client.get("/api/auth/me", headers=_h(rival))).json()["id"]
    await client.post(
        f"/api/admin/properties/{pid}/agents", json={"agent_id": rival_id}, headers=admin_auth
    )
    assert (
        await client.put(f"/api/properties/{pid}", json={"title": "Shared"}, headers=_h(rival))
    ).status_code == 200


async def test_agent_soft_delete_but_not_purge(client, email_sender, session_factory, admin_auth):
    agent = await _register(client, email_sender, "deleter@example.com")
    await _set_role(session_factory, "deleter@example.com", "agent")
    pid = (await client.post("/api/properties", json=sample_property(), headers=_h(agent))).json()[
        "id"
    ]

    assert (
        await client.delete(f"/api/properties/{pid}?purge=true", headers=_h(agent))
    ).status_code == 403
    assert (await client.delete(f"/api/properties/{pid}", headers=_h(agent))).status_code == 204
    assert (await client.get(f"/api/properties/{pid}")).status_code == 404
    assert (await client.get("/api/agent/properties", headers=_h(agent))).json() == []

    # a regular user can't delete at all
    user = await _register(client, email_sender, "nobody@example.com")
    pid2 = (
        await client.post("/api/properties", json=sample_property(), headers=admin_auth)
    ).json()["id"]
    assert (await client.delete(f"/api/properties/{pid2}", headers=_h(user))).status_code == 403


# --- bookings list is scoped to an agent's own properties -----------------------
async def test_agent_booking_list_scoped_to_assigned_properties(
    client, email_sender, session_factory, admin_auth, fake_bachs
):
    agent = await _register(client, email_sender, "scoped@example.com")
    await _set_role(session_factory, "scoped@example.com", "agent")
    mine = (
        await client.post(
            "/api/properties", json=sample_property(period="Per Night"), headers=_h(agent)
        )
    ).json()["id"]
    theirs = (
        await client.post(
            "/api/properties", json=sample_property(period="Per Night"), headers=admin_auth
        )
    ).json()["id"]

    await _book(client, mine)
    await _book(client, theirs, email="other-guest@example.com")

    seen = (await client.get("/api/bookings", headers=_h(agent))).json()
    assert {b["propertyId"] for b in seen["bookings"]} == {mine}
    # asking for someone else's property by id yields nothing, not their data
    assert (await client.get(f"/api/bookings?propertyId={theirs}", headers=_h(agent))).json()[
        "total"
    ] == 0
    # admins still see all
    assert (await client.get("/api/bookings", headers=admin_auth)).json()["total"] == 2
