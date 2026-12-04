from __future__ import annotations

import hashlib
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.api.deps import AdminUser, DbSession, StaffUser, require_roles
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.ratelimit import rate_limit
from app.models.property import Property
from app.schemas.booking import BlockedDatesResponse, BlockedRange, RefundRule, StayQuoteOut
from app.schemas.property import (
    PropertyCreate,
    PropertyListResponse,
    PropertyOut,
    PropertyUpdate,
)
from app.schemas.tour import AvailabilityResponse, ScheduleOut, ScheduleUpdate, SlotOut
from app.services import audit, booking_service, property_service, scheduling, staff_service
from app.services.property_service import PropertyFilters

router = APIRouter(prefix="/properties", tags=["properties"])

# POST/PUT/DELETE are restricted to staff.
_staff_only = [Depends(require_roles("admin", "agent"))]
_read_limit = [Depends(rate_limit("properties_read", settings.LIST_RATE_LIMIT))]

SortParam = Literal["id", "-id", "price", "-price", "newest", "oldest"]


def _cache_headers() -> dict[str, str]:
    if settings.PROPERTIES_CACHE_MAX_AGE <= 0:
        return {}
    return {"Cache-Control": f"public, max-age={settings.PROPERTIES_CACHE_MAX_AGE}"}


def _conditional(request: Request, body: str) -> Response:
    """304 if the client's If-None-Match matches, else a JSON response + ETag."""
    etag = '"' + hashlib.md5(body.encode()).hexdigest() + '"'  # noqa: S324 - not security
    headers = {"ETag": etag, **_cache_headers()}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("", response_model=PropertyListResponse, dependencies=_read_limit)
async def list_properties(
    request: Request,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 9,
    category: Annotated[str | None, Query()] = None,
    location: Annotated[str | None, Query()] = None,
    type: Annotated[str | None, Query()] = None,  # noqa: A002 - matches PRD param name
    q: Annotated[str | None, Query(description="free-text over title/location/description")] = None,
    amenities: Annotated[
        str | None, Query(description="comma-separated; matches properties having all of them")
    ] = None,
    sort: SortParam = "id",
    price_min: Annotated[int | None, Query(alias="priceMin", ge=0)] = None,
    price_max: Annotated[int | None, Query(alias="priceMax", ge=0)] = None,
) -> Response:
    filters = PropertyFilters(
        category=category,
        location=location,
        type=type,
        price_min=price_min,
        price_max=price_max,
        q=q,
        amenities=[a for a in (amenities or "").split(",") if a.strip()],
        status="ACTIVE",  # paused listings are hidden from the public catalogue
        public=True,
    )
    rows, total, total_pages = await property_service.list_properties(
        db, filters=filters, page=page, limit=limit, sort=sort
    )
    payload = PropertyListResponse(
        properties=[PropertyOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
    )
    return _conditional(request, payload.model_dump_json(by_alias=True))


@router.get("/{property_id}/quote", response_model=StayQuoteOut, dependencies=_read_limit)
async def quote_stay(
    db: DbSession,
    property_id: int,
    check_in: Annotated[date, Query(alias="checkIn")],
    check_out: Annotated[date, Query(alias="checkOut")],
    guests: Annotated[int, Query(ge=1, le=100)] = 1,
) -> StayQuoteOut:
    """The server's price for a stay and whether it can be booked, so the booking form
    shows exactly what will be charged (monthly and yearly listings are not per night)."""
    prop = property_service.ensure_bookable(await db.get(Property, property_id))
    await property_service.ensure_listed(db, prop)
    price, reason = await booking_service.quote(
        db, prop, check_in=check_in, check_out=check_out, guests=guests
    )
    if price is None:  # check-out not after check-in: nothing to price
        price = booking_service.price_stay(prop, 0)
    rules = [
        RefundRule(days_before=d, percent=p)
        for d, p in booking_service.REFUND_RULES.get(
            prop.cancellation_policy, booking_service.REFUND_RULES["Flexible"]
        )
    ]
    return StayQuoteOut(
        property_id=prop.id,
        period=prop.period,
        nights=price.nights,
        minimum_nights=booking_service.minimum_nights(prop),
        price_per_night=price.price_per_night,
        subtotal=price.subtotal,
        cleaning_fee=price.cleaning_fee,
        security_deposit=price.security_deposit,
        processing_fee=price.processing_fee,
        total=price.total,
        available=reason is None,
        reason=reason,
        cancellation_policy=prop.cancellation_policy,
        refund_rules=rules,
    )


@router.get("/{property_id}", response_model=PropertyOut, dependencies=_read_limit)
async def get_property(request: Request, db: DbSession, property_id: int) -> Response:
    row = await property_service.get_property(db, property_id)
    if await property_service.is_suspended(db, property_id):
        raise property_service.PropertyNotFound()
    body = PropertyOut.model_validate(row).model_dump_json(by_alias=True)
    return _conditional(request, body)


@router.get(
    "/{property_id}/availability",
    response_model=AvailabilityResponse,
    dependencies=_read_limit,
)
async def property_availability(
    property_id: int,
    db: DbSession,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    on: Annotated[date | None, Query(description="single date shortcut")] = None,
) -> AvailabilityResponse:
    await property_service.get_property(db, property_id)  # 404 if missing
    schedule = await scheduling.get_or_create_schedule(db, property_id)
    await db.commit()
    if on is not None:
        date_from = date_to = on
    slots = await scheduling.availability(db, schedule, from_date=date_from, to_date=date_to)
    return AvailabilityResponse(
        property_id=property_id,
        timezone=schedule.timezone,
        slots=[
            SlotOut(date=s.date, time=s.time, available=s.available, capacity=s.capacity)
            for s in slots
        ],
    )


@router.get(
    "/{property_id}/blocked-dates",
    response_model=BlockedDatesResponse,
    dependencies=_read_limit,
)
async def property_blocked_dates(
    property_id: int,
    db: DbSession,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
) -> BlockedDatesResponse:
    """Date ranges already booked (Module 5.2) — for a booking calendar UI."""
    await property_service.get_property(db, property_id)  # 404 if missing
    today = date.today()
    date_from = date_from or today
    date_to = date_to or (today + timedelta(days=365))
    ranges = await booking_service.blocked_ranges(
        db, property_id, from_date=date_from, to_date=date_to
    )
    return BlockedDatesResponse(
        property_id=property_id,
        ranges=[BlockedRange(check_in=ci, check_out=co) for ci, co in ranges],
    )


@router.get("/{property_id}/schedule", response_model=ScheduleOut, dependencies=_staff_only)
async def get_schedule(property_id: int, db: DbSession) -> ScheduleOut:
    await property_service.get_property(db, property_id)
    schedule = await scheduling.get_or_create_schedule(db, property_id)
    await db.commit()
    return ScheduleOut.model_validate(schedule)


@router.put("/{property_id}/schedule", response_model=ScheduleOut, dependencies=_staff_only)
async def update_schedule(property_id: int, payload: ScheduleUpdate, db: DbSession) -> ScheduleOut:
    await property_service.get_property(db, property_id)
    schedule = await scheduling.get_or_create_schedule(db, property_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(schedule, key, value)
    await db.commit()
    return ScheduleOut.model_validate(schedule)


@router.post("", response_model=PropertyOut, status_code=status.HTTP_201_CREATED)
async def create_property(payload: PropertyCreate, db: DbSession, user: StaffUser) -> PropertyOut:
    row = await property_service.create_property(db, payload, actor_id=user.id)
    if user.role == "agent":
        # an agent's own listing must show up in their /agent/properties
        await staff_service.assign_agent(db, property_id=row.id, agent_id=user.id, by=user.id)
    await db.commit()
    return PropertyOut.model_validate(row)


@router.put("/{property_id}", response_model=PropertyOut)
async def update_property(
    property_id: int, payload: PropertyUpdate, db: DbSession, user: StaffUser
) -> PropertyOut:
    await property_service.ensure_can_manage(db, user, property_id)
    row = await property_service.update_property(db, property_id, payload)
    await db.commit()
    return PropertyOut.model_validate(row)


@router.delete("/{property_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_property(
    property_id: int,
    db: DbSession,
    admin: StaffUser,
    request: Request,
    purge: Annotated[
        bool, Query(description="hard-delete + destroy media instead of soft")
    ] = False,
) -> None:
    if purge and admin.role != "admin":
        raise AppError(403, "forbidden", "Only admins can permanently delete a property.")
    await property_service.ensure_can_manage(db, admin, property_id)
    await property_service.delete_property(db, property_id, purge=purge)
    await audit.record(
        db,
        actor_id=admin.id,
        action="property.purge" if purge else "property.delete",
        target_type="property",
        target_id=property_id,
        ip=request.client.host if request.client else None,
    )
    await db.commit()


@router.post("/{property_id}/restore", response_model=PropertyOut)
async def restore_property(
    property_id: int, db: DbSession, admin: AdminUser, request: Request
) -> PropertyOut:
    row = await property_service.restore_property(db, property_id)
    await audit.record(
        db,
        actor_id=admin.id,
        action="property.restore",
        target_type="property",
        target_id=property_id,
        ip=request.client.host if request.client else None,
    )
    await db.commit()
    return PropertyOut.model_validate(row)
