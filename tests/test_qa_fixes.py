"""Regressions for the backend problems found in the December 2026 QA pass."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from conftest import next_open_slot, sample_property
from test_profile_listings_applications import _sign, fake_bachs  # noqa: F401

from app.models.booking import Booking
from app.services import nin_verification


async def _listing(client, headers, **over) -> int:
    res = await client.post("/api/properties", json=sample_property(**over), headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


async def _book(client, pid, nights, start=5):
    check_in = date.today() + timedelta(days=start)
    return await client.post(
        "/api/bookings",
        json={
            "propertyId": pid,
            "guestName": "G",
            "guestEmail": "g@example.com",
            "guestPhone": "+2348000000000",
            "checkIn": check_in.isoformat(),
            "checkOut": (check_in + timedelta(days=nights)).isoformat(),
        },
    )


@pytest.mark.parametrize(
    ("sent", "stored", "billing_type"),
    [("Per Day", "Per Night", "Nightly"), ("Per Year", "Per Year", "Yearly")],
)
async def test_listing_form_periods_are_accepted(client, admin_auth, sent, stored, billing_type):
    # the form also sends a building style in `type`; billing search must still work
    pid = await _listing(client, admin_auth, period=sent)
    other = await _listing(client, admin_auth, period=sent, type="Luxury Apartment")
    assert (await client.get(f"/api/properties/{pid}")).json()["period"] == stored
    found = (await client.get(f"/api/properties?type={billing_type}")).json()["properties"]
    assert {p["id"] for p in found} == {pid, other}


@pytest.mark.parametrize(
    ("period", "unit"), [("Per Night", 1), ("Per Month", 30), ("Per Year", 365)]
)
async def test_price_is_charged_per_its_period(
    client,
    admin_auth,
    fake_bachs,  # noqa: F811
    period,
    unit,
):
    pid = await _listing(client, admin_auth, period=period, price=365000 * 3)
    if unit > 1:
        short = await _book(client, pid, unit - 1)
        assert short.status_code == 409, short.text
        assert str(unit) in short.json()["error"]["message"]
    res = await _book(client, pid, unit)
    assert res.status_code == 201, res.text
    assert res.json()["booking"]["subtotal"] == 365000 * 3  # exactly one unit
    longer = await _book(client, pid, unit * 2, start=unit + 10)
    assert longer.json()["booking"]["subtotal"] == 365000 * 6


async def test_deposit_stays_out_of_the_split_and_full_refund_cancels(
    client,
    admin_auth,
    agent_auth,
    session_factory,
    fake_bachs,  # noqa: F811
):
    agent = agent_auth["headers"]
    pid = await _listing(
        client, agent, period="Per Night", price=45000, cleaningFee=5000, securityDeposit=10000
    )
    created = (await _book(client, pid, 3)).json()
    total = created["booking"]["totalAmount"]
    assert total == 153000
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

    async def get(path, headers):
        res = await client.get(path, headers=headers)
        assert res.status_code == 200, res.text
        return res.json()

    share = 98000  # 70% of (153000 - 3000 fee - 10000 deposit)
    assert (await get("/api/staff/wallet", agent))["balance"] == share
    row = (await get("/api/staff/wallet/escrow", agent))["allocations"][0]
    assert (row["agentAmount"], row["securityDeposit"]) == (share, 10000)
    finance = await get("/api/admin/dashboard", admin_auth)
    assert finance["depositsHeld"] == 10000
    assert finance["platformRevenue"] == total - 10000 - share

    payments = await get("/api/admin/payments", admin_auth)
    url = f"/api/admin/payments/{payments['payments'][0]['id']}/adjustments"

    async def adjust(kind, amount):
        body = {"type": kind, "amount": amount, "reason": "qa", "status": "COMPLETED"}
        return await client.post(url, json=body, headers=admin_auth)

    assert (await adjust("DEPOSIT_REFUND", 10001)).status_code == 409
    assert (await adjust("DEPOSIT_REFUND", 10000)).status_code == 201
    assert (await get("/api/staff/wallet", agent))["balance"] == share  # not the agent's money
    assert (await get("/api/admin/dashboard", admin_auth))["depositsHeld"] == 0
    assert (await get("/api/staff/wallet/escrow", agent))["allocations"][0]["status"] == "SETTLED"

    async def booking_status():
        async with session_factory() as db:
            return (await db.get(Booking, created["booking"]["id"])).status

    assert await booking_status() == "CONFIRMED"

    assert (await adjust("REFUND", total - 10000)).status_code == 201
    assert (await get("/api/staff/wallet", agent))["balance"] == 0
    dash = await get("/api/agent/dashboard", agent)
    assert (dash["totalEarnings"], dash["pendingPayouts"]) == (0, 0)
    assert await booking_status() == "CANCELLED"
    assert (await _book(client, pid, 3)).status_code == 201  # dates are free again


async def test_deactivated_agents_listings_are_hidden(client, admin_auth, agent_auth):
    mine = await _listing(client, agent_auth["headers"])
    platform = await _listing(client, admin_auth)

    async def public_ids():
        return {
            p["id"] for p in (await client.get("/api/properties?limit=50")).json()["properties"]
        }

    async def set_active(value):
        res = await client.patch(
            f"/api/admin/users/{agent_auth['id']}/status",
            json={"isActive": value},
            headers=admin_auth,
        )
        assert res.status_code == 200, res.text

    assert await public_ids() == {mine, platform}
    await set_active(False)
    assert await public_ids() == {platform}
    assert (await client.get(f"/api/properties/{mine}")).status_code == 404
    day, slot = next_open_slot()
    tour = await client.post(
        "/api/tours",
        json={
            "propertyId": mine,
            "visitorName": "V",
            "visitorEmail": "v@example.com",
            "visitorPhone": "+2348000000000",
            "scheduledDate": day,
            "scheduledTime": slot,
        },
    )
    assert tour.status_code == 409, tour.text
    assert (await _book(client, mine, 30)).status_code == 409
    await set_active(True)
    assert await public_ids() == {mine, platform}


async def test_agent_signup_keeps_the_phone_number(
    client, email_sender, session_factory, monkeypatch
):
    async def ok(nin, *, first_name, last_name):
        return nin_verification.NinResult(registered_name="Ada Obi", reference="r")

    monkeypatch.setattr(nin_verification, "verify_nin", ok)
    body = {
        "firstName": "Ada",
        "lastName": "Obi",
        "email": "ph@example.com",
        "password": "SecurePass123",
        "nin": "12345678901",
    }
    bad = await client.post("/api/auth/register-agent", json={**body, "phone": "abc"})
    assert bad.status_code == 422
    res = await client.post("/api/auth/register-agent", json={**body, "phone": "+2348012345678"})
    assert res.status_code == 201, res.text

    from sqlalchemy import select

    from app.models.user import User

    async with session_factory() as db:
        user = await db.scalar(select(User).where(User.email == "ph@example.com"))
        assert user.phone == "+2348012345678"
