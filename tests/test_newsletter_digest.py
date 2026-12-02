"""The weekly 'new listings' email."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import sample_property
from sqlalchemy import select

from app.models.engagement import NewsletterDigest, NewsletterSubscriber
from app.models.property import Property
from app.services import newsletter_service
from app.services.email.base import EmailSender

# Monday 7 Dec 2026, 10:00 in Lagos (UTC+1)
MONDAY = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


async def _subscribe(client, *emails):
    for email in emails:
        assert (
            await client.post("/api/newsletter/subscribe", json={"email": email})
        ).status_code == 202


async def _listing(client, headers, title="Fresh Flat", **over) -> int:
    res = await client.post(
        "/api/properties", json=sample_property(title=title, **over), headers=headers
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


async def _age(session_factory, pid, **delta):
    async with session_factory() as db:
        (await db.get(Property, pid)).created_at = datetime.now(UTC) - timedelta(**delta)
        await db.commit()


class FailsFor(EmailSender):
    def __init__(self, bad: str) -> None:
        self.bad, self.sent = bad, []

    async def send(self, *, to, subject, html, text=None):
        if to == self.bad:
            raise RuntimeError("smtp down")
        self.sent.append(to)


def _digests(email_sender):
    return [m for m in email_sender.sent if m["subject"].startswith("New on Zent")]


async def test_digest_goes_to_active_subscribers_once_a_week(
    client, admin_auth, email_sender, session_factory
):
    await _listing(client, admin_auth, "Lekki Loft")
    await _subscribe(client, "a@example.com", "b@example.com", "gone@example.com")
    async with session_factory() as db:
        (
            await db.scalar(
                select(NewsletterSubscriber).where(NewsletterSubscriber.email == "gone@example.com")
            )
        ).is_active = False
        await db.commit()
    email_sender.sent.clear()

    async with session_factory() as db:
        first = await newsletter_service.send_digest(db, email_sender, now=MONDAY)
    assert (first.sent, first.failed, first.listings) == (2, 0, 1)
    sent = _digests(email_sender)
    assert sorted(m["to"] for m in sent) == ["a@example.com", "b@example.com"]
    assert sent[0]["subject"] == "New on Zent: 1 new listing this week"
    assert "Lekki Loft" in sent[0]["html"] and "/properties/" in sent[0]["text"]
    tokens = {m["text"].split("Unsubscribe: ")[1].strip() for m in sent}
    assert len(tokens) == 2  # every email carries its own unsubscribe link

    async with session_factory() as db:
        again = await newsletter_service.send_digest(
            db, email_sender, now=MONDAY + timedelta(hours=3)
        )
    assert again.reason == "already sent this week" and len(_digests(email_sender)) == 2
    async with session_factory() as db:
        row = await db.scalar(select(NewsletterDigest))
        assert (row.week_key, row.recipients, row.failed) == ("2026-W50", 2, 0)


async def test_next_week_only_carries_listings_added_since(
    client, admin_auth, email_sender, session_factory
):
    old = await _listing(client, admin_auth, "Old Place")
    await _subscribe(client, "a@example.com")
    async with session_factory() as db:
        await newsletter_service.send_digest(db, email_sender, now=MONDAY)
    email_sender.sent.clear()

    async with session_factory() as db:
        quiet = await newsletter_service.send_digest(
            db, email_sender, now=MONDAY + timedelta(days=7)
        )
    assert quiet.reason == "no new listings" and _digests(email_sender) == []

    newer = await _listing(client, admin_auth, "Newer Place")
    async with session_factory() as db:
        (await db.get(Property, newer)).created_at = MONDAY + timedelta(days=8)
        await db.commit()
    async with session_factory() as db:
        week2 = await newsletter_service.send_digest(
            db, email_sender, now=MONDAY + timedelta(days=14)
        )
    assert week2.sent == 1 and "Newer Place" in _digests(email_sender)[0]["html"]
    assert "Old Place" not in _digests(email_sender)[0]["html"] and old


async def test_only_listings_visitors_can_open_are_included(
    client, admin_auth, agent_auth, email_sender, session_factory
):
    ok = await _listing(client, admin_auth, "Visible")
    paused = await _listing(client, admin_auth, "Paused")
    deleted = await _listing(client, admin_auth, "Deleted")
    suspended = await _listing(client, agent_auth["headers"], "Suspended Agents")
    stale = await _listing(client, admin_auth, "Last Month")
    await _age(session_factory, stale, days=20)
    await client.put(f"/api/properties/{paused}", json={"status": "PAUSED"}, headers=admin_auth)
    await client.delete(f"/api/properties/{deleted}", headers=admin_auth)
    await client.patch(
        f"/api/admin/users/{agent_auth['id']}/status", json={"isActive": False}, headers=admin_auth
    )
    await _subscribe(client, "a@example.com")
    email_sender.sent.clear()
    async with session_factory() as db:
        result = await newsletter_service.send_digest(db, email_sender, now=datetime.now(UTC))
    html = _digests(email_sender)[0]["html"]
    assert result.listings == 1 and "Visible" in html
    for hidden in ("Paused", "Deleted", "Suspended Agents", "Last Month"):
        assert hidden not in html
    assert ok and suspended


async def test_agent_supplied_text_cannot_inject_markup(
    client, admin_auth, email_sender, session_factory
):
    await _listing(client, admin_auth, '<script>alert(1)</script> "Loft"', location="<b>Ikeja</b>")
    await _subscribe(client, "a@example.com")
    email_sender.sent.clear()
    async with session_factory() as db:
        await newsletter_service.send_digest(db, email_sender, now=MONDAY)
    html = _digests(email_sender)[0]["html"]
    assert "<script>" not in html and "&lt;script&gt;" in html and "<b>Ikeja" not in html


async def test_a_failed_recipient_does_not_stop_the_rest(client, admin_auth, session_factory):
    await _listing(client, admin_auth)
    await _subscribe(client, "a@example.com", "broken@example.com", "c@example.com")
    sender = FailsFor("broken@example.com")
    async with session_factory() as db:
        result = await newsletter_service.send_digest(db, sender, now=MONDAY)
    assert (result.sent, result.failed) == (2, 1) and sorted(sender.sent) == [
        "a@example.com",
        "c@example.com",
    ]
    async with session_factory() as db:
        row = await db.scalar(select(NewsletterDigest))
        assert (row.recipients, row.failed) == (2, 1)


async def test_nothing_is_sent_without_listings_or_subscribers(
    client, admin_auth, email_sender, session_factory
):
    await _subscribe(client, "a@example.com")
    async with session_factory() as db:
        none = await newsletter_service.send_digest(db, email_sender, now=MONDAY)
    assert none.reason == "no new listings"
    await _listing(client, admin_auth)
    async with session_factory() as db:
        await db.execute(NewsletterSubscriber.__table__.delete())
        await db.commit()
        nobody = await newsletter_service.send_digest(db, email_sender, now=MONDAY)
    assert nobody.reason == "no subscribers"
    async with session_factory() as db:
        assert await db.scalar(select(NewsletterDigest.id)) is None  # nothing recorded


def test_send_time_is_monday_morning_in_lagos():
    at = lambda *a: newsletter_service.is_send_time(datetime(*a, tzinfo=UTC))  # noqa: E731
    assert not at(2026, 12, 7, 7, 59)  # 08:59 Lagos
    assert at(2026, 12, 7, 8, 0)  # 09:00 Lagos
    assert at(2026, 12, 7, 21, 0)  # still Monday evening: catches a missed morning
    assert not at(2026, 12, 8, 9, 0)  # Tuesday
    assert not at(2026, 12, 6, 9, 0)  # Sunday


async def test_admin_can_preview_test_and_force_send(
    client, admin_auth, email_sender, customer_headers=None
):
    assert (await client.get("/api/admin/newsletter/preview")).status_code in (401, 403)
    assert (
        "no public listings"
        in (await client.get("/api/admin/newsletter/preview", headers=admin_auth)).text
    )
    await _listing(client, admin_auth, "Preview Me")
    preview = await client.get("/api/admin/newsletter/preview", headers=admin_auth)
    assert preview.status_code == 200 and "Preview Me" in preview.text

    email_sender.sent.clear()
    test = await client.post(
        "/api/admin/newsletter/send", json={"testEmail": "me@example.com"}, headers=admin_auth
    )
    assert test.json()["sent"] == 1 and [m["to"] for m in _digests(email_sender)] == [
        "me@example.com"
    ]
    summary = (await client.get("/api/admin/newsletter/summary", headers=admin_auth)).json()
    assert summary["lastSentAt"] is None  # a test send isn't a weekly send

    await _subscribe(client, "a@example.com")
    first = await client.post("/api/admin/newsletter/send", json={}, headers=admin_auth)
    assert first.json()["sent"] == 1
    again = await client.post("/api/admin/newsletter/send", json={}, headers=admin_auth)
    assert again.json()["reason"] == "already sent this week"
    forced = await client.post(
        "/api/admin/newsletter/send", json={"force": True}, headers=admin_auth
    )
    assert forced.json()["sent"] == 1
    summary = (await client.get("/api/admin/newsletter/summary", headers=admin_auth)).json()
    assert summary["active"] == 1 and summary["lastRecipients"] == 1 and summary["lastSentAt"]
