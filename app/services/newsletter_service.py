from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, not_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.engagement import NewsletterDigest, NewsletterSubscriber
from app.models.property import Property
from app.services import property_service
from app.services.email import templates as tmpl
from app.services.email.base import EmailSender

logger = logging.getLogger("zent.newsletter")
LAGOS = ZoneInfo("Africa/Lagos")


@dataclass(slots=True)
class DigestResult:
    sent: int = 0
    failed: int = 0
    listings: int = 0
    reason: str | None = None  # why nothing was sent


def week_key(now: datetime) -> str:
    year, week, _ = now.astimezone(LAGOS).isocalendar()
    return f"{year}-W{week:02d}"


def is_send_time(now: datetime) -> bool:
    local = now.astimezone(LAGOS)
    return local.weekday() == settings.NEWSLETTER_DIGEST_WEEKDAY and local.hour >= (
        settings.NEWSLETTER_DIGEST_HOUR
    )


def unsubscribe_url(token: str) -> str:
    return f"{settings.PUBLIC_API_URL}{settings.API_PREFIX}/newsletter/unsubscribe?token={token}"


async def new_listings(
    db: AsyncSession, *, since: datetime | None, limit: int | None = None
) -> list[Property]:
    """Newest listings visitors can actually open. With since=None, simply the newest."""
    stmt = select(Property).where(
        Property.deleted_at.is_(None),
        Property.status == "ACTIVE",
        not_(property_service.suspended_condition()),
    )
    if since is not None:
        stmt = stmt.where(Property.created_at >= since)
    stmt = stmt.order_by(Property.created_at.desc(), Property.id.desc()).limit(
        limit or settings.NEWSLETTER_DIGEST_MAX_LISTINGS
    )
    return list((await db.scalars(stmt)).all())


def _card(p: Property) -> dict:
    return {
        "id": p.id,
        "title": p.title,
        "location": p.location,
        "price": p.price,
        "period": p.period,
        "image": p.image,
    }


def render(
    listings: list[Property],
    *,
    unsubscribe: str,
    intro: str | None = None,
    subject: str | None = None,
):
    return tmpl.weekly_digest(
        listings=[_card(p) for p in listings],
        site_url=settings.FRONTEND_BASE_URL.rstrip("/"),
        unsubscribe_url=unsubscribe,
        intro=intro,
        subject=subject,
    )


async def last_digest(db: AsyncSession) -> NewsletterDigest | None:
    return await db.scalar(select(NewsletterDigest).order_by(NewsletterDigest.sent_at.desc()))


async def active_subscribers(db: AsyncSession) -> list[NewsletterSubscriber]:
    return list(
        (
            await db.scalars(
                select(NewsletterSubscriber)
                .where(NewsletterSubscriber.is_active)
                .order_by(NewsletterSubscriber.created_at)
            )
        ).all()
    )


async def send_digest(
    db: AsyncSession,
    sender: EmailSender,
    *,
    now: datetime | None = None,
    force: bool = False,
    test_to: str | None = None,
    subject: str | None = None,
    intro: str | None = None,
) -> DigestResult:
    """Email the newest listings to every active subscriber, at most once per week.

    Never sends an empty digest. `test_to` sends one copy to that address only, falls
    back to the newest listings overall (so the layout can be checked), and is not logged.
    """
    now = now or datetime.now(UTC)
    key = week_key(now)
    if (
        test_to is None
        and not force
        and await db.scalar(select(NewsletterDigest.id).where(NewsletterDigest.week_key == key))
    ):
        return DigestResult(reason="already sent this week")

    previous = await last_digest(db)
    last_sent = previous.sent_at if previous else None
    if last_sent is not None and last_sent.tzinfo is None:
        last_sent = last_sent.replace(tzinfo=UTC)
    # a forced resend repeats the week's digest, so it looks back a full week
    since = (
        None
        if test_to is not None
        else (now - timedelta(days=7) if force else (last_sent or now - timedelta(days=7)))
    )
    if since is not None and since < now - timedelta(days=14):
        since = now - timedelta(days=14)  # after a long gap, don't dump old listings
    listings = await new_listings(db, since=since)
    if not listings:
        return DigestResult(reason="no new listings")

    if test_to is not None:
        rendered = render(listings, unsubscribe="#", intro=intro, subject=subject)
        await sender.send(
            to=test_to, subject=rendered.subject, html=rendered.html, text=rendered.text
        )
        return DigestResult(sent=1, listings=len(listings))

    subscribers = await active_subscribers(db)
    if not subscribers:
        return DigestResult(listings=len(listings), reason="no subscribers")

    # claim the week first: a restart or a second instance can't send it again
    entry = NewsletterDigest(week_key=key, listing_count=len(listings), sent_at=now)
    if force:
        await db.execute(
            NewsletterDigest.__table__.delete().where(NewsletterDigest.week_key == key)
        )
    db.add(entry)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return DigestResult(reason="already sent this week")

    result = DigestResult(listings=len(listings))
    for sub in subscribers:
        rendered = render(
            listings, unsubscribe=unsubscribe_url(sub.token), intro=intro, subject=subject
        )
        try:
            await sender.send(
                to=sub.email, subject=rendered.subject, html=rendered.html, text=rendered.text
            )
            result.sent += 1
        except Exception:
            result.failed += 1
            logger.exception("[newsletter] could not send to %s", sub.email)
    entry.recipients, entry.failed = result.sent, result.failed
    await db.commit()
    logger.info("[newsletter] %s: %d sent, %d failed", key, result.sent, result.failed)
    return result


async def summary(db: AsyncSession) -> dict:
    last = await last_digest(db)
    active = int(
        await db.scalar(
            select(func.count())
            .select_from(NewsletterSubscriber)
            .where(NewsletterSubscriber.is_active)
        )
        or 0
    )
    total = int(await db.scalar(select(func.count()).select_from(NewsletterSubscriber)) or 0)
    since = last.sent_at if last else datetime.now(UTC) - timedelta(days=7)
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    recent = len(await new_listings(db, since=since, limit=100))
    return {
        "active": active,
        "subscriber_count": active,
        "active_subscribers": active,
        "total_subscribers": total,
        "count": active,
        "recent_listings_count": recent,
        "last_sent_at": last.sent_at if last else None,
        "last_recipients": last.recipients if last else None,
        "last_failed": last.failed if last else None,
        "last_listing_count": last.listing_count if last else None,
        "enabled": settings.NEWSLETTER_DIGEST_ENABLED,
    }
