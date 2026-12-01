from __future__ import annotations

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import (
    ACTIVE_BOOKING_STATUSES,
    Booking,
    PayoutRequest,
    WalletTransaction,
)
from app.models.property import Property


async def agent_dashboard(
    db: AsyncSession, *, user_id: str, property_ids: list[int] | None, admin_wide: bool
) -> dict:
    """`property_ids=None` + `admin_wide=True` means "all properties, platform-wide
    totals" (the admin view); otherwise scoped to the caller's own wallet and
    assigned properties (the agent view)."""
    listings_stmt = select(func.count()).select_from(Property).where(Property.deleted_at.is_(None))
    bookings_stmt = select(func.count()).select_from(Booking).where(
        Booking.status.in_(ACTIVE_BOOKING_STATUSES)
    )
    if property_ids is not None:
        ids = property_ids or [-1]
        listings_stmt = listings_stmt.where(Property.id.in_(ids))
        bookings_stmt = bookings_stmt.where(Booking.property_id.in_(ids))

    total_listings = int(await db.scalar(listings_stmt) or 0)
    active_bookings = int(await db.scalar(bookings_stmt) or 0)

    # earnings are booking credits less what refunds took back; payout debits and
    # returned payouts carry no booking_id or aren't CREDIT/booking DEBIT rows
    earning_stmt = select(
        WalletTransaction.created_at, WalletTransaction.amount, WalletTransaction.type
    ).where(
        or_(
            WalletTransaction.type == "CREDIT",
            and_(WalletTransaction.type == "DEBIT", WalletTransaction.booking_id.is_not(None)),
        )
    )
    payout_stmt = select(func.coalesce(func.sum(PayoutRequest.amount), 0)).where(
        PayoutRequest.status.in_(("PENDING", "APPROVED"))
    )
    if not admin_wide:
        earning_stmt = earning_stmt.where(WalletTransaction.user_id == user_id)
        payout_stmt = payout_stmt.where(PayoutRequest.agent_id == user_id)

    rows = [
        (created_at, amount if kind == "CREDIT" else -amount)
        for created_at, amount, kind in (await db.execute(earning_stmt)).all()
    ]
    total_earnings = sum(amount for _created_at, amount in rows)
    pending_payouts = int(await db.scalar(payout_stmt) or 0)

    buckets: dict[str, int] = {}
    for created_at, amount in rows:
        key = created_at.strftime("%Y-%m")
        buckets[key] = buckets.get(key, 0) + amount
    monthly_revenue = [{"month": k, "amount": v} for k, v in sorted(buckets.items())][-6:]

    return {
        "total_listings": total_listings,
        "active_bookings": active_bookings,
        "total_earnings": total_earnings,
        "pending_payouts": pending_payouts,
        "monthly_revenue": monthly_revenue,
    }
