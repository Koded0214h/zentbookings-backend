"""Cancellation refunds, stay lifecycle, payout checks, email preferences,
newsletter and saved listings."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import _register, next_open_slot, sample_property
from test_profile_listings_applications import _h, _sign, fake_bachs  # noqa: F401

from app.models.booking import Booking
from app.models.property import Property
from app.services import maintenance

GUEST = "g@example.com"


async def _listing(client, headers, **over) -> int:
    body = sample_property(
        period="Per Night", price=45000, cleaningFee=5000, securityDeposit=10000, **over
    )
    res = await client.post("/api/properties", json=body, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


async def _book(client, pid, *, start=10, nights=3, headers=None):
    check_in = date.today() + timedelta(days=start)
    res = await client.post(
        "/api/bookings",
        json={
            "propertyId": pid,
            "guestName": "G",
            "guestEmail": GUEST,
            "guestPhone": "+2348000000000",
            "checkIn": check_in.isoformat(),
            "checkOut": (check_in + timedelta(days=nights)).isoformat(),
        },
        headers=headers or {},
    )
    assert res.status_code == 201, res.text
    return res.json()


async def _pay(client, created) -> None:
    raw, sig = _sign(
        {
            "type": "collection.succeeded",
            "data": {
                "reference": created["payment"]["reference"],
                "status": "SUCCEEDED",
                "amount": f"{created['booking']['totalAmount']}.00",
                "currency": "NGN",
            },
        }
    )
    res = await client.post(
        "/api/payments/webhook/bachs",
        content=raw,
        headers={"content-type": "application/json", "x-bachs-signature-v2": sig},
    )
    assert res.status_code == 200, res.text


async def _guest_cancel(client, created):
    return await client.post(
        "/api/bookings/cancel",
        json={"confirmationCode": created["booking"]["confirmationCode"], "email": GUEST},
    )


async def _pending(client, admin_auth):
    res = await client.get("/api/admin/payment-adjustments", headers=admin_auth)
    assert res.status_code == 200, res.text
    return {r["type"]: r for r in res.json()}


# --- refunds on cancellation ---------------------------------------------------
async def test_guest_cancellation_follows_the_listing_policy(
    client,
    admin_auth,
    agent_auth,
    email_sender,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"], cancellationPolicy="Flexible")
    created = await _book(client, pid, start=10)  # 3 nights: 135000 rent + 5000 cleaning
    await _pay(client, created)
    wallet = lambda: client.get("/api/staff/wallet", headers=agent_auth["headers"])  # noqa: E731
    credited = (await wallet()).json()["balance"]

    res = await _guest_cancel(client, created)
    assert res.status_code == 200 and res.json()["status"] == "CANCELLED"
    pending = await _pending(client, admin_auth)
    assert pending["REFUND"]["amount"] == 140000  # 100%: more than 2 days out
    assert pending["DEPOSIT_REFUND"]["amount"] == 10000
    assert all(r["status"] == "PENDING" for r in pending.values())
    assert (await wallet()).json()["balance"] == credited  # nothing moves until sent
    assert "140,000" in email_sender.sent[-1]["text"]

    done = await client.patch(
        f"/api/admin/payment-adjustments/{pending['REFUND']['id']}",
        json={"status": "COMPLETED"},
        headers=admin_auth,
    )
    assert done.status_code == 200, done.text
    assert (await wallet()).json()["balance"] < credited  # agent share taken back

    again = await _guest_cancel(client, created)  # idempotent
    assert again.status_code == 200
    assert len(await _pending(client, admin_auth)) == 1  # only the deposit is left


async def test_strict_policy_inside_two_weeks_returns_only_the_deposit(
    client,
    admin_auth,
    agent_auth,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"], cancellationPolicy="Strict")
    created = await _book(client, pid, start=5)
    await _pay(client, created)
    assert (await _guest_cancel(client, created)).status_code == 200
    assert set(await _pending(client, admin_auth)) == {"DEPOSIT_REFUND"}


async def test_staff_cancellation_refunds_everything_but_the_deposit_goes_separately(
    client,
    admin_auth,
    agent_auth,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"], cancellationPolicy="Strict")
    created = await _book(client, pid, start=5)
    await _pay(client, created)
    bid = created["booking"]["id"]
    res = await client.patch(
        f"/api/admin/bookings/{bid}", json={"status": "CANCELLED"}, headers=admin_auth
    )
    assert res.status_code == 200, res.text
    pending = await _pending(client, admin_auth)
    booking = created["booking"]
    assert pending["REFUND"]["amount"] == (
        booking["subtotal"] + booking["cleaningFee"] + booking["processingFee"]
    )
    assert pending["DEPOSIT_REFUND"]["amount"] == 10000


async def test_unpaid_booking_cancels_with_no_refund(client, admin_auth, agent_auth, fake_bachs):  # noqa: F811
    pid = await _listing(client, agent_auth["headers"])
    created = await _book(client, pid)
    assert (await _guest_cancel(client, created)).status_code == 200
    assert await _pending(client, admin_auth) == {}


async def test_payment_after_cancellation_is_queued_for_refund(
    client,
    admin_auth,
    agent_auth,
    session_factory,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"])
    created = await _book(client, pid)
    assert (await _guest_cancel(client, created)).status_code == 200
    await _pay(client, created)  # the guest paid anyway
    async with session_factory() as db:
        assert (await db.get(Booking, created["booking"]["id"])).status == "CANCELLED"
    pending = await _pending(client, admin_auth)
    assert pending["REFUND"]["amount"] == created["booking"]["totalAmount"]
    assert (await client.get("/api/staff/wallet", headers=agent_auth["headers"])).json()[
        "balance"
    ] == 0


# --- stays move on by themselves -------------------------------------------------
async def test_stays_advance_with_the_calendar(
    client,
    agent_auth,
    session_factory,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"])
    created = await _book(client, pid, start=0, nights=2)
    await _pay(client, created)

    async def run(day):
        async with session_factory() as db:
            changed = await maintenance.advance_stays(db, today=day)
            await db.commit()
            return changed, (await db.get(Booking, created["booking"]["id"])).status

    today = date.today()
    assert await run(today - timedelta(days=1)) == (0, "CONFIRMED")
    assert await run(today) == (1, "ACTIVE")
    assert await run(today + timedelta(days=1)) == (0, "ACTIVE")
    assert await run(today + timedelta(days=2)) == (1, "COMPLETED")


# --- payouts -------------------------------------------------------------------
async def test_payout_account_must_be_in_the_agents_own_name(client, agent_auth, admin_auth):
    def put(name):
        return client.put(
            "/api/staff/settings",
            json={
                "payoutBankCode": "044",
                "payoutBankName": "Access",
                "payoutAccountNumber": "0123456789",
                "payoutAccountName": name,
            },
            headers=agent_auth["headers"],
        )

    bad = await put("Somebody Else")
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "payout_name_mismatch"
    assert (await put("AGENT ADA")).status_code == 200  # order and case don't matter
    assert (await put("Ada Agent Ventures Ltd")).status_code == 200


async def test_payout_for_a_deactivated_agent_cannot_be_approved(
    client,
    agent_auth,
    admin_auth,
    session_factory,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"])
    await _pay(client, await _book(client, pid))
    await client.put(
        "/api/staff/settings",
        json={
            "payoutBankCode": "044",
            "payoutBankName": "Access",
            "payoutAccountNumber": "0123456789",
            "payoutAccountName": "Ada Agent",
        },
        headers=agent_auth["headers"],
    )
    payout = await client.post(
        "/api/staff/wallet/payouts", json={"amount": 1000}, headers=agent_auth["headers"]
    )
    assert payout.status_code == 201, payout.text
    await client.patch(
        f"/api/admin/users/{agent_auth['id']}/status", json={"isActive": False}, headers=admin_auth
    )
    url = f"/api/admin/payouts/{payout.json()['id']}"
    blocked = await client.patch(url, json={"decision": "approve"}, headers=admin_auth)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "agent_inactive"
    assert (
        await client.patch(url, json={"decision": "reject"}, headers=admin_auth)
    ).status_code == 200


# --- email preferences -----------------------------------------------------------
async def test_opting_out_stops_viewing_emails_but_not_sign_in_emails(
    client, admin_auth, email_sender
):
    pid = (await client.post("/api/properties", json=sample_property(), headers=admin_auth)).json()[
        "id"
    ]
    me = await _register(client, email_sender, "quiet@example.com")
    await client.patch("/api/auth/me", json={"emailNotifications": False}, headers=_h(me))
    day, slot = next_open_slot()
    body = {
        "propertyId": pid,
        "visitorName": "Q",
        "visitorEmail": "quiet@example.com",
        "visitorPhone": "+2348000000000",
        "scheduledDate": day,
        "scheduledTime": slot,
    }
    before = len(email_sender.sent)
    assert (await client.post("/api/tours", json=body, headers=_h(me))).status_code == 201
    assert len(email_sender.sent) == before  # no viewing email

    other = {**body, "visitorEmail": "loud@example.com"}
    day2, slot2 = next_open_slot(days_ahead=4, hhmm="11:00")
    other.update(scheduledDate=day2, scheduledTime=slot2)
    assert (await client.post("/api/tours", json=other)).status_code == 201
    assert len(email_sender.sent) == before + 1  # non-members and opted-in users still get it

    forgot = await client.post("/api/auth/forgot-password", json={"email": "quiet@example.com"})
    assert forgot.status_code == 202
    assert email_sender.sent[-1]["to"] == "quiet@example.com"  # account mail ignores the setting


# --- newsletter --------------------------------------------------------------------
async def test_newsletter_subscribe_and_unsubscribe(client, admin_auth, email_sender):
    url = "/api/newsletter/subscribe"
    assert (await client.post(url, json={"email": "not-an-email"})).status_code == 422
    first = await client.post(url, json={"email": "Reader@Example.com"})
    assert first.status_code == 202 and email_sender.sent[-1]["to"] == "reader@example.com"
    sent = len(email_sender.sent)
    again = await client.post(url, json={"email": "reader@example.com"})
    assert again.json() == first.json() and len(email_sender.sent) == sent  # no second welcome

    link = email_sender.sent[-1]["text"].split("Unsubscribe any time: ")[1].strip()
    path = link.split(".com", 1)[1]
    assert (await client.get(path)).status_code == 200  # a page with a button; changes nothing
    subs = (await client.get("/api/admin/newsletter/subscribers", headers=admin_auth)).json()
    assert subs == {"active": 1, "emails": ["reader@example.com"]}

    token = path.split("token=")[1]
    done = await client.post("/api/newsletter/unsubscribe", data={"token": token})
    assert done.status_code == 200 and "unsubscribed" in done.text
    subs = (await client.get("/api/admin/newsletter/subscribers", headers=admin_auth)).json()
    assert subs["active"] == 0

    await client.post(url, json={"email": "reader@example.com"})
    assert len(email_sender.sent) == sent + 1  # coming back gets a fresh welcome
    assert (await client.get("/api/admin/newsletter/subscribers", headers=admin_auth)).json()[
        "active"
    ] == 1


# --- saved listings --------------------------------------------------------------------
async def test_saved_listings(client, admin_auth, email_sender, session_factory):
    a = (
        await client.post("/api/properties", json=sample_property(title="A"), headers=admin_auth)
    ).json()["id"]
    b = (
        await client.post("/api/properties", json=sample_property(title="B"), headers=admin_auth)
    ).json()["id"]
    me = _h(await _register(client, email_sender, "saver@example.com"))

    assert (await client.get("/api/saved")).status_code in (401, 403)
    assert (await client.put("/api/saved/99999", headers=me)).status_code == 404
    for pid in (a, b, a):  # saving twice is fine
        assert (await client.put(f"/api/saved/{pid}", headers=me)).status_code == 204
    saved = (await client.get("/api/saved", headers=me)).json()
    assert saved["propertyIds"] == [b, a]  # newest first
    assert [p["title"] for p in saved["properties"]] == ["B", "A"]

    other = _h(await _register(client, email_sender, "other-saver@example.com"))
    assert (await client.get("/api/saved", headers=other)).json()["propertyIds"] == []

    async with session_factory() as db:
        (await db.get(Property, b)).status = "PAUSED"
        await db.commit()
    assert (await client.get("/api/saved", headers=me)).json()["propertyIds"] == [a]
    assert (await client.delete(f"/api/saved/{a}", headers=me)).status_code == 204
    assert (await client.get("/api/saved", headers=me)).json()["propertyIds"] == []


# --- admin console data ----------------------------------------------------------------
async def test_audit_log_names_the_actor_and_users_report_listing_counts(
    client, admin_auth, agent_auth
):
    await _listing(client, agent_auth["headers"])
    await _listing(client, agent_auth["headers"])
    await client.patch(
        f"/api/admin/users/{agent_auth['id']}/status", json={"isActive": True}, headers=admin_auth
    )
    entries = (await client.get("/api/admin/audit", headers=admin_auth)).json()["entries"]
    assert entries and entries[0]["actorEmail"] == "admin@example.com"
    assert entries[0]["actorName"]

    users = (await client.get("/api/admin/users?role=agent", headers=admin_auth)).json()["users"]
    assert [u["listingCount"] for u in users if u["id"] == agent_auth["id"]] == [2]
    everyone = (await client.get("/api/admin/users", headers=admin_auth)).json()["users"]
    assert all(u["listingCount"] is None for u in everyone if u["role"] == "user")


async def test_an_unaccepted_invite_does_not_count_as_another_admin(client, admin_auth):
    invite = await client.post(
        "/api/admin/agents/invite",
        json={
            "firstName": "New",
            "lastName": "Admin",
            "email": "pending@example.com",
            "role": "admin",
        },
        headers=admin_auth,
    )
    assert invite.status_code == 201, invite.text
    me = (await client.get("/api/auth/me", headers=admin_auth)).json()
    res = await client.patch(
        f"/api/admin/users/{me['id']}/status", json={"isActive": False}, headers=admin_auth
    )
    assert res.status_code == 409, res.text  # still the last admin who can sign in
