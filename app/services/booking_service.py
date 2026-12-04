from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError
from app.models.booking import ACTIVE_BOOKING_STATUSES, Booking, Payment
from app.models.property import PERIOD_NIGHTS, Property
from app.models.user import User
from app.schemas.booking import BookingCreate
from app.services import admin_finance_service, property_service

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


class BookingNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(404, "booking_not_found", "Booking not found.")


class BookingForbidden(AppError):
    def __init__(self) -> None:
        super().__init__(403, "forbidden", "You cannot access this booking.")


class DatesUnavailable(AppError):
    def __init__(self, message: str = "Those dates are not available.") -> None:
        super().__init__(409, "dates_unavailable", message)


class BookingStateError(AppError):
    def __init__(self, message: str) -> None:
        super().__init__(409, "booking_state", message)


@dataclass(slots=True)
class BookingFilters:
    status: str | None = None
    property_id: int | None = None
    property_ids: list[int] | None = None


async def _unique_code(db: AsyncSession) -> str:
    for _ in range(10):
        code = "ZBK-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
        if not await db.scalar(select(Booking.id).where(Booking.confirmation_code == code)):
            return code
    raise AppError(500, "code_generation", "Could not allocate a confirmation code.")


async def _has_overlap(db: AsyncSession, property_id: int, check_in: date, check_out: date) -> bool:
    # standard interval overlap: existing.check_in < new.check_out AND
    # existing.check_out > new.check_in
    stmt = select(Booking.id).where(
        Booking.property_id == property_id,
        Booking.status.in_(ACTIVE_BOOKING_STATUSES),
        Booking.check_in < check_out,
        Booking.check_out > check_in,
    )
    return (await db.scalar(stmt)) is not None


@dataclass(slots=True)
class StayPrice:
    nights: int
    price_per_night: int
    subtotal: int
    cleaning_fee: int
    security_deposit: int
    processing_fee: int
    total: int


def minimum_nights(prop: Property) -> int:
    """`price` is per night, month or year; a stay can't be shorter than one unit."""
    return max(prop.minimum_stay_nights, PERIOD_NIGHTS.get(prop.period, 1))


def price_stay(prop: Property, nights: int) -> StayPrice:
    """What a stay costs, pro rata beyond one billing unit. The single source of truth:
    bookings are charged with it and quotes show it."""
    unit = PERIOD_NIGHTS.get(prop.period, 1)
    subtotal = (prop.price * nights + unit // 2) // unit
    base = subtotal + prop.cleaning_fee + prop.security_deposit
    fee = (base * settings.PROCESSING_FEE_PERCENT + 50) // 100
    return StayPrice(
        nights=nights,
        price_per_night=(prop.price + unit // 2) // unit,
        subtotal=subtotal,
        cleaning_fee=prop.cleaning_fee,
        security_deposit=prop.security_deposit,
        processing_fee=fee,
        total=base + fee,
    )


async def quote(
    db: AsyncSession, prop: Property, *, check_in: date, check_out: date, guests: int
) -> tuple[StayPrice | None, str | None]:
    """Price a stay and say whether it could be booked right now (without booking it)."""
    nights = (check_out - check_in).days
    if nights <= 0:
        return None, "Check-out must be after check-in."
    price = price_stay(prop, nights)
    if check_in < date.today():
        return price, "Check-in cannot be in the past."
    if nights < minimum_nights(prop):
        return price, f"This listing requires a minimum stay of {minimum_nights(prop)} night(s)."
    if guests > prop.max_guests:
        return price, f"This listing allows at most {prop.max_guests} guest(s)."
    if await _has_overlap(db, prop.id, check_in, check_out):
        return price, "Those dates are not available."
    return price, None


async def create_booking(
    db: AsyncSession, data: BookingCreate, *, user: User | None
) -> tuple[Booking, Property]:
    prop = property_service.ensure_bookable(await db.get(Property, data.property_id))
    await property_service.ensure_listed(db, prop)

    name = data.guest_name or (user.full_name if user else None)
    email = data.guest_email or (user.email if user else None)
    phone = data.guest_phone
    missing = [
        f for f, v in (("guestName", name), ("guestEmail", email), ("guestPhone", phone)) if not v
    ]
    if missing:
        raise AppError(
            422, "validation_error", f"Missing required guest fields: {', '.join(missing)}"
        )

    if data.check_out <= data.check_in:
        raise AppError(422, "validation_error", "checkOut must be after checkIn.")
    if data.check_in < date.today():
        raise DatesUnavailable("checkIn cannot be in the past.")

    nights = (data.check_out - data.check_in).days
    unit = PERIOD_NIGHTS.get(prop.period, 1)
    minimum = minimum_nights(prop)
    if nights < minimum:
        raise DatesUnavailable(f"This listing requires a minimum stay of {minimum} night(s).")
    if data.guests > prop.max_guests:
        raise AppError(
            422, "validation_error", f"This listing allows at most {prop.max_guests} guest(s)."
        )

    if await _has_overlap(db, prop.id, data.check_in, data.check_out):
        raise DatesUnavailable()

    price = price_stay(prop, nights)
    subtotal, processing_fee, total = price.subtotal, price.processing_fee, price.total

    booking = Booking(
        property_id=prop.id,
        user_id=user.id if user else None,
        guest_name=name,
        guest_email=str(email).lower(),
        guest_phone=phone,
        check_in=data.check_in,
        check_out=data.check_out,
        nights=nights,
        guests=data.guests,
        price_per_night=(prop.price + unit // 2) // unit,
        cleaning_fee=prop.cleaning_fee,
        security_deposit=prop.security_deposit,
        subtotal=subtotal,
        processing_fee=processing_fee,
        total_amount=total,
        currency="NGN",
        status="PENDING_PAYMENT",
        notes=data.notes,
        confirmation_code=await _unique_code(db),
    )
    db.add(booking)
    await db.flush()
    return booking, prop


async def get_booking(db: AsyncSession, booking_id: str) -> Booking:
    booking = await db.get(Booking, booking_id)
    if booking is None:
        raise BookingNotFound()
    return booking


async def get_booking_for_guest(db: AsyncSession, *, code: str, email: str) -> Booking:
    booking = await db.scalar(
        select(Booking).where(
            Booking.confirmation_code == code.strip().upper(),
            func.lower(Booking.guest_email) == email.strip().lower(),
        )
    )
    if booking is None:
        raise BookingNotFound()
    return booking


async def list_bookings(
    db: AsyncSession,
    *,
    filters: BookingFilters,
    owner: User | None,
    staff: bool,
    page: int,
    limit: int,
) -> tuple[list[Booking], int, int]:
    stmt = select(Booking)
    count_stmt = select(func.count()).select_from(Booking)
    if not staff:
        uid = owner.id if owner else "\x00none"
        stmt = stmt.where(Booking.user_id == uid)
        count_stmt = count_stmt.where(Booking.user_id == uid)
    if filters.status:
        stmt = stmt.where(Booking.status == filters.status.upper())
        count_stmt = count_stmt.where(Booking.status == filters.status.upper())
    if filters.property_id is not None:
        stmt = stmt.where(Booking.property_id == filters.property_id)
        count_stmt = count_stmt.where(Booking.property_id == filters.property_id)
    if filters.property_ids is not None:
        stmt = stmt.where(Booking.property_id.in_(filters.property_ids or [-1]))
        count_stmt = count_stmt.where(Booking.property_id.in_(filters.property_ids or [-1]))

    total = int(await db.scalar(count_stmt) or 0)
    rows = (
        (
            await db.execute(
                stmt.order_by(Booking.created_at.desc()).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, ceil(total / limit) if limit else 0


# (days before check-in at least, share of rent+cleaning returned). The deposit always
# goes back; the processing fee is kept unless staff cancel.
REFUND_RULES: dict[str, tuple[tuple[int, int], ...]] = {
    "Flexible": ((2, 100),),
    "Moderate": ((7, 100), (2, 50)),
    "Strict": ((14, 50),),
}


def refund_percent(policy: str, days_before: int) -> int:
    for min_days, percent in REFUND_RULES.get(policy, REFUND_RULES["Flexible"]):
        if days_before >= min_days:
            return percent
    return 0


@dataclass(slots=True)
class CancelOutcome:
    booking: Booking
    refund_amount: int = 0
    deposit_returned: int = 0
    percent: int = 0
    policy: str = "Flexible"
    days_before: int = 0


def refund_plan(
    booking: Booking, prop: Property | None, *, by_staff: bool, today: date | None = None
) -> CancelOutcome:
    """What cancelling a paid booking would return, without changing anything."""
    days_before = (booking.check_in - (today or date.today())).days
    policy = prop.cancellation_policy if prop else "Flexible"
    percent = 100 if by_staff else refund_percent(policy, days_before)
    base = booking.subtotal + booking.cleaning_fee + (booking.processing_fee if by_staff else 0)
    return CancelOutcome(
        booking, base * percent // 100, booking.security_deposit, percent, policy, days_before
    )


async def cancellation_quote(
    db: AsyncSession, booking: Booking, *, by_staff: bool = False, today: date | None = None
) -> CancelOutcome:
    """The refund a cancellation would give right now (nothing is cancelled)."""
    if booking.status not in ("CONFIRMED", "ACTIVE"):
        return CancelOutcome(booking)  # unpaid or already over: nothing to return
    paid = await db.scalar(
        select(Payment.id).where(Payment.booking_id == booking.id, Payment.status == "SUCCESS")
    )
    if paid is None:
        return CancelOutcome(booking)
    return refund_plan(
        booking, await db.get(Property, booking.property_id), by_staff=by_staff, today=today
    )


async def cancel_booking(
    db: AsyncSession, booking: Booking, *, by_staff: bool = False, today: date | None = None
) -> CancelOutcome:
    """Cancel a booking. If it was paid, queue the money to go back as PENDING
    adjustments (an admin completes them once the provider refund is done)."""
    if booking.status == "CANCELLED":
        return CancelOutcome(booking)
    if booking.status == "COMPLETED":
        raise BookingStateError("A completed booking cannot be cancelled.")
    outcome = await cancellation_quote(db, booking, by_staff=by_staff, today=today)
    booking.status = "CANCELLED"
    await db.flush()
    if not outcome.refund_amount and not outcome.deposit_returned:
        return outcome  # unpaid, or nothing is returnable
    payment = await db.scalar(
        select(Payment).where(Payment.booking_id == booking.id, Payment.status == "SUCCESS")
    )
    if payment is None:
        return outcome
    who = (
        "cancelled by staff"
        if by_staff
        else f"{outcome.policy} policy, {outcome.days_before} day(s) before check-in"
    )
    if outcome.refund_amount > 0:
        await admin_finance_service.create_adjustment(
            db,
            payment=payment,
            adjustment_type="REFUND",
            amount=outcome.refund_amount,
            reason=f"Booking cancelled ({who}): {outcome.percent}% returned",
            status="PENDING",
            provider_reference=None,
            admin_id=None,
        )
    if outcome.deposit_returned > 0:
        await admin_finance_service.create_adjustment(
            db,
            payment=payment,
            adjustment_type="DEPOSIT_REFUND",
            amount=outcome.deposit_returned,
            reason="Booking cancelled: security deposit returned",
            status="PENDING",
            provider_reference=None,
            admin_id=None,
        )
    return outcome


async def expire_unpaid(db: AsyncSession, *, older_than_minutes: int) -> int:
    from datetime import UTC, datetime

    cutoff = datetime.now(UTC) - timedelta(minutes=older_than_minutes)
    rows = (
        (
            await db.execute(
                select(Booking).where(
                    Booking.status == "PENDING_PAYMENT", Booking.created_at < cutoff
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.status = "CANCELLED"
    if rows:
        await db.flush()
    return len(rows)


async def blocked_ranges(
    db: AsyncSession, property_id: int, *, from_date: date, to_date: date
) -> list[tuple[date, date]]:
    rows = (
        await db.execute(
            select(Booking.check_in, Booking.check_out).where(
                Booking.property_id == property_id,
                Booking.status.in_(ACTIVE_BOOKING_STATUSES),
                Booking.check_in < to_date,
                Booking.check_out > from_date,
            )
        )
    ).all()
    return [(r[0], r[1]) for r in rows]
