"""Price quotes, refund summaries, payment history after a cancellation, and the
newsletter fields the admin console reads."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import _register, sample_property
from test_followups import _book, _guest_cancel, _pay
from test_profile_listings_applications import _h, fake_bachs  # noqa: F401


async def _listing(client, headers, title="Loft", **over) -> int:
    fields = {"period": "Per Night", "price": 45000, "cleaningFee": 5000, "securityDeposit": 10000}
    res = await client.post(
        "/api/properties", json=sample_property(title=title, **{**fields, **over}), headers=headers
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _quote(client, pid, start, nights, guests=1):
    ci = date.today() + timedelta(days=start)
    return client.get(
        f"/api/properties/{pid}/quote",
        params={
            "checkIn": ci.isoformat(),
            "checkOut": (ci + timedelta(days=nights)).isoformat(),
            "guests": guests,
        },
    )


async def test_quote_matches_what_a_booking_is_charged(client, admin_auth, fake_bachs):  # noqa: F811
    for period, price, nights in (
        ("Per Night", 45000, 3),
        ("Per Month", 300000, 45),
        ("Per Year", 1800000, 400),
    ):
        pid = await _listing(client, admin_auth, period=period, price=price)
        quote = (await _quote(client, pid, 10, nights)).json()
        assert quote["available"] is True and quote["reason"] is None, quote
        booked = (await _book(client, pid, start=10, nights=nights))["booking"]
        assert quote["total"] == booked["totalAmount"]
        assert (quote["subtotal"], quote["processingFee"]) == (
            booked["subtotal"],
            booked["processingFee"],
        )
        assert quote["period"] == period and quote["nights"] == nights


async def test_quote_explains_why_a_stay_cannot_be_booked(client, admin_auth, fake_bachs):  # noqa: F811
    monthly = await _listing(client, admin_auth, period="Per Month", price=300000)
    short = (await _quote(client, monthly, 10, 3)).json()
    assert short["available"] is False and "30" in short["reason"]
    assert short["minimumNights"] == 30 and short["subtotal"] == 30000  # priced, just not bookable
    assert (await _quote(client, monthly, 10, 30)).json()["available"] is True

    nightly = await _listing(client, admin_auth, period="Per Night", maxGuests=2)
    assert "at most 2" in (await _quote(client, nightly, 10, 2, guests=3)).json()["reason"]
    assert "past" in (await _quote(client, nightly, -3, 2)).json()["reason"]
    backwards = (await _quote(client, nightly, 10, -2)).json()
    assert backwards["available"] is False and "after" in backwards["reason"]
    await _pay(client, await _book(client, nightly, start=10, nights=3))  # paid stays block dates
    assert "not available" in (await _quote(client, nightly, 11, 2)).json()["reason"]
    assert (await _quote(client, 99999, 10, 2)).status_code == 404
    first = (await _quote(client, nightly, 20, 2)).json()
    assert [r["percent"] for r in first["refundRules"]] == [100] and first[
        "cancellationPolicy"
    ] == "Flexible"


async def test_cancellation_quote_matches_the_actual_cancellation(
    client,
    admin_auth,
    agent_auth,
    email_sender,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"], cancellationPolicy="Strict")
    owner = _h(await _register(client, email_sender, "cust@example.com"))
    created = await _book(client, pid, start=5, headers=owner)  # inside the 14-day window
    code = created["booking"]["confirmationCode"]
    unpaid = (
        await client.get(
            f"/api/bookings/{created['booking']['id']}/cancellation-quote", headers=owner
        )
    ).json()
    assert unpaid["refundAmount"] == 0 and "nothing to refund" in unpaid["note"]

    await _pay(client, created)
    url = f"/api/bookings/{created['booking']['id']}/cancellation-quote"
    assert (await client.get(url)).status_code in (401, 403)
    stranger = _h(await _register(client, email_sender, "stranger@example.com"))
    assert (await client.get(url, headers=stranger)).status_code == 403
    mine = (await client.get(url, headers=owner)).json()
    assert (mine["refundAmount"], mine["depositReturned"], mine["percent"]) == (0, 10000, 0)
    assert "Strict" in mine["note"] and "deposit" in mine["note"]
    staff = (await client.get(url, headers=admin_auth)).json()
    assert (
        staff["percent"] == 100 and staff["refundAmount"] > 0
    )  # staff cancellations refund in full
    guest = await client.post(
        "/api/bookings/cancellation-quote",
        json={"confirmationCode": code, "email": "g@example.com"},
    )
    assert guest.json() == mine
    assert (
        await client.post(
            "/api/bookings/cancellation-quote",
            json={"confirmationCode": code, "email": "x@example.com"},
        )
    ).status_code == 404

    cancelled = (await _guest_cancel(client, created)).json()
    assert (
        cancelled["status"] == "CANCELLED" and cancelled["refund"] == mine
    )  # what was quoted is what happens
    again = (await _guest_cancel(client, created)).json()
    assert again["status"] == "CANCELLED" and again["refund"] is None  # already done: no new refund


async def test_cancelling_an_unpaid_booking_reports_no_refund(client, admin_auth, fake_bachs):  # noqa: F811
    pid = await _listing(client, admin_auth)
    created = await _book(client, pid)
    assert (await _guest_cancel(client, created)).json()["refund"] is None


async def test_payment_history_after_a_cancellation(
    client,
    admin_auth,
    agent_auth,
    email_sender,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"], cancellationPolicy="Flexible")
    me = _h(await _register(client, email_sender, "payer@example.com"))
    first = await _book(client, pid, start=10, headers=me)
    second = await _book(client, pid, start=40, headers=me)
    await _pay(client, first)
    await _pay(client, second)

    def rows():
        return client.get("/api/payments/me", headers=me)

    both = (await rows()).json()
    assert both["totalPaid"] == first["booking"]["totalAmount"] + second["booking"]["totalAmount"]
    assert {p["status"] for p in both["payments"]} == {"SUCCESS"}

    await client.request("DELETE", f"/api/bookings/{second['booking']['id']}", headers=me)
    after = (await rows()).json()
    by_code = {p["confirmationCode"]: p for p in after["payments"]}
    cancelled = by_code[second["booking"]["confirmationCode"]]
    assert (cancelled["status"], cancelled["bookingStatus"]) == ("REFUND_PENDING", "CANCELLED")
    assert by_code[first["booking"]["confirmationCode"]]["status"] == "SUCCESS"
    assert after["totalPaid"] == first["booking"]["totalAmount"]  # the cancelled one isn't "paid"

    pending = (await client.get("/api/admin/payment-adjustments", headers=admin_auth)).json()
    refund = next(r for r in pending if r["type"] == "REFUND")
    await client.patch(
        f"/api/admin/payment-adjustments/{refund['id']}",
        json={"status": "COMPLETED"},
        headers=admin_auth,
    )
    done = {p["confirmationCode"]: p for p in (await rows()).json()["payments"]}
    assert done[second["booking"]["confirmationCode"]]["status"] == "REFUNDED"


# --- newsletter: what the admin console sends and reads --------------------------
async def test_newsletter_console_contract(client, admin_auth, email_sender):
    await _listing(client, admin_auth, "Contract Loft")
    for email in ("a@example.com", "b@example.com"):
        await client.post("/api/newsletter/subscribe", json={"email": email})
    summary = (await client.get("/api/admin/newsletter/summary", headers=admin_auth)).json()
    assert {summary[k] for k in ("active", "subscriberCount", "activeSubscribers", "count")} == {2}
    assert summary["totalSubscribers"] == 2 and summary["recentListingsCount"] == 1

    get = (await client.get("/api/admin/newsletter/preview", headers=admin_auth)).json()
    assert (
        get["recipientCount"] == 2
        and "Contract Loft" in get["html"]
        and get["subject"].startswith("New on Zent")
    )
    custom = (
        await client.post(
            "/api/admin/newsletter/preview",
            json={"subject": "Big news", "body": "Hello <b>friends</b>\nSecond line"},
            headers=admin_auth,
        )
    ).json()
    assert (
        custom["subject"] == "Big news"
        and "&lt;b&gt;friends" in custom["html"]
        and "<b>friends" not in custom["html"]
    )
    assert "Second line" in custom["text"]

    email_sender.sent.clear()
    test = (
        await client.post(
            "/api/admin/newsletter/send",
            json={"testEmail": "me@example.com", "subject": "Test subject", "body": "A note"},
            headers=admin_auth,
        )
    ).json()
    assert (test["sentCount"], test["recipientCount"]) == (1, 1) and "test address" in test[
        "message"
    ]
    assert (
        email_sender.sent[-1]["subject"] == "Test subject"
        and "A note" in email_sender.sent[-1]["html"]
    )

    live = (
        await client.post(
            "/api/admin/newsletter/send", json={"subject": "Live one"}, headers=admin_auth
        )
    ).json()
    assert (live["sentCount"], live["recipientCount"]) == (2, 2) and "2 subscriber" in live[
        "message"
    ]
    assert {m["subject"] for m in email_sender.sent[1:]} == {"Live one"}
    tooLong = await client.post(
        "/api/admin/newsletter/send", json={"subject": "x" * 151}, headers=admin_auth
    )
    assert tooLong.status_code == 422
    nothing = (await client.post("/api/admin/newsletter/send", json={}, headers=admin_auth)).json()
    assert nothing["sentCount"] == 0 and "already sent" in nothing["message"]


async def test_admin_escrow_list_shows_refund_state(
    client,
    admin_auth,
    agent_auth,
    fake_bachs,  # noqa: F811
):
    pid = await _listing(client, agent_auth["headers"])
    kept = await _book(client, pid, start=10)
    gone = await _book(client, pid, start=40)
    await _pay(client, kept)
    await _pay(client, gone)
    await _guest_cancel(client, gone)

    def by_booking(rows):
        return {r["bookingId"]: r for r in rows}

    rows = by_booking((await client.get("/api/admin/escrow", headers=admin_auth)).json())
    assert (
        rows[kept["booking"]["id"]]["reversedAmount"],
        rows[kept["booking"]["id"]]["bookingStatus"],
    ) == (0, "CONFIRMED")
    assert rows[gone["booking"]["id"]]["bookingStatus"] == "CANCELLED"
    assert rows[gone["booking"]["id"]]["reversedAmount"] == 0  # refund queued, not yet sent

    pending = (await client.get("/api/admin/payment-adjustments", headers=admin_auth)).json()
    refund = next(r for r in pending if r["type"] == "REFUND")
    await client.patch(
        f"/api/admin/payment-adjustments/{refund['id']}",
        json={"status": "COMPLETED", "providerReference": "BACHS-1"},
        headers=admin_auth,
    )
    paged = (await client.get("/api/admin/finance/escrow", headers=admin_auth)).json()[
        "allocations"
    ]
    assert by_booking(paged)[gone["booking"]["id"]]["reversedAmount"] == refund["amount"]
    done = (
        await client.get(f"/api/admin/payments/{refund['paymentId']}", headers=admin_auth)
    ).json()
    assert any(a["providerReference"] == "BACHS-1" for a in done["adjustments"])
