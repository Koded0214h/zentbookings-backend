"""Agent escrow view, notification preferences and the required tour phone number."""

from __future__ import annotations

from conftest import _register, next_open_slot
from sqlalchemy import select
from test_profile_listings_applications import _book, _h, _sign, fake_bachs  # noqa: F401

from app.models.booking import Payment
from app.models.staff import PropertyAgent


async def test_agent_escrow_is_scoped_and_reflects_refunds(
    client,
    email_sender,
    session_factory,
    agent_auth,
    admin_auth,
    booking_property,
    fake_bachs,  # noqa: F811
):
    async with session_factory() as db:
        db.add(PropertyAgent(property_id=booking_property, agent_id=agent_auth["id"]))
        await db.commit()

    empty = await client.get("/api/staff/wallet/escrow", headers=agent_auth["headers"])
    assert empty.status_code == 200, empty.text
    assert empty.json()["allocations"] == [] and empty.json()["total"] == 0

    created = await _book(client, booking_property)
    reference = created["payment"]["reference"]
    raw, sig = _sign(
        {
            "type": "collection.succeeded",
            "data": {
                "reference": reference,
                "status": "SUCCEEDED",
                "amount": f"{created['booking']['totalAmount']}.00",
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

    res = (await client.get("/api/staff/wallet/escrow", headers=agent_auth["headers"])).json()
    assert res["total"] == 1
    row = res["allocations"][0]
    assert row["status"] == "SETTLED"
    assert row["guestName"] == "G"
    assert row["propertyTitle"] == "The Obsidian Loft"
    assert row["confirmationCode"] == created["booking"]["confirmationCode"]
    assert row["grossAmount"] == created["booking"]["totalAmount"]
    assert "platformAmount" not in row

    # another staff member sees none of it; customers and guests are refused
    other = (await client.get("/api/staff/wallet/escrow", headers=admin_auth)).json()
    assert other["total"] == 0
    customer = await _register(client, email_sender, "cust@example.com")
    assert (await client.get("/api/staff/wallet/escrow", headers=_h(customer))).status_code == 403
    assert (await client.get("/api/staff/wallet/escrow")).status_code in (401, 403)

    # --- refunds and chargebacks take the share back -------------------------
    agent = agent_auth["headers"]

    async def balance() -> int:
        return (await client.get("/api/staff/wallet", headers=agent)).json()["balance"]

    async def escrow_row() -> dict:
        res = await client.get("/api/staff/wallet/escrow", headers=agent)
        return res.json()["allocations"][0]

    share = row["agentAmount"]
    total = row["grossAmount"]
    assert await balance() == share

    # the agent reserves the whole share for withdrawal before any refund happens
    await client.put(
        "/api/staff/settings",
        json={
            "payoutBankCode": "044",
            "payoutBankName": "Access",
            "payoutAccountNumber": "0123456789",
            "payoutAccountName": "Ada Agent",
        },
        headers=agent,
    )
    payout = await client.post("/api/staff/wallet/payouts", json={"amount": share}, headers=agent)
    assert payout.status_code == 201, payout.text
    assert await balance() == 0

    async with session_factory() as db:
        payment_id = await db.scalar(select(Payment.id).where(Payment.reference == reference))
    url = f"/api/admin/payments/{payment_id}/adjustments"
    first = total // 3

    pending = await client.post(
        url, json={"type": "REFUND", "amount": first, "reason": "partial"}, headers=admin_auth
    )
    assert pending.status_code == 201, pending.text
    assert await balance() == 0  # nothing moves until it completes

    patch_url = f"/api/admin/payment-adjustments/{pending.json()['id']}"
    for _ in range(2):  # repeating the completion must not debit twice
        done = await client.patch(patch_url, json={"status": "COMPLETED"}, headers=admin_auth)
        assert done.status_code == 200, done.text
    partial = await escrow_row()
    assert partial["status"] == "PARTIALLY_REVERSED"
    assert 0 < partial["reversedAmount"] < share
    assert await balance() == -partial["reversedAmount"]

    blocked = await client.patch(
        f"/api/admin/payouts/{payout.json()['id']}",
        json={"decision": "approve"},
        headers=admin_auth,
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "wallet_in_deficit"

    rest = await client.post(
        url,
        json={
            "type": "CHARGEBACK",
            "amount": total - first,
            "reason": "rest",
            "status": "COMPLETED",
        },
        headers=admin_auth,
    )
    assert rest.status_code == 201, rest.text
    final = await escrow_row()
    assert (final["status"], final["reversedAmount"]) == ("REVERSED", share)
    assert await balance() == -share  # exact: no rounding drift across the two parts

    rejected = await client.patch(
        f"/api/admin/payouts/{payout.json()['id']}",
        json={"decision": "reject"},
        headers=admin_auth,
    )
    assert rejected.status_code == 200, rejected.text
    assert await balance() == 0


async def test_notification_preferences(client, email_sender):
    body = await _register(client, email_sender, "np@example.com")
    assert body["user"]["emailNotifications"] is True
    assert body["user"]["smsNotifications"] is False

    res = await client.patch(
        "/api/auth/me",
        json={"emailNotifications": False, "smsNotifications": True},
        headers=_h(body),
    )
    assert res.status_code == 200, res.text
    me = (await client.get("/api/auth/me", headers=_h(body))).json()
    assert (me["emailNotifications"], me["smsNotifications"]) == (False, True)

    null = await client.patch("/api/auth/me", json={"smsNotifications": None}, headers=_h(body))
    assert null.status_code == 422


async def test_tour_requires_phone(client, booking_property):
    d, t = next_open_slot()
    base = {
        "propertyId": booking_property,
        "visitorName": "V",
        "visitorEmail": "v@example.com",
        "scheduledDate": d,
        "scheduledTime": t,
    }
    for extra in ({}, {"visitorPhone": "   "}, {"visitorPhone": None}):
        res = await client.post("/api/tours", json={**base, **extra})
        assert res.status_code == 422, res.text
    ok = await client.post("/api/tours", json={**base, "visitorPhone": "+2348000000000"})
    assert ok.status_code == 201, ok.text
