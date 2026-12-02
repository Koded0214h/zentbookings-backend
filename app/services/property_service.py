from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import ceil

from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError
from app.models.property import TYPE_TO_PERIOD, Property, derive_type
from app.models.staff import PropertyAgent
from app.models.user import User
from app.schemas.property import PropertyCreate, PropertyUpdate

_SORTS = {
    "id": (Property.id.asc(),),
    "-id": (Property.id.desc(),),
    "price": (Property.price.asc(), Property.id.asc()),
    "-price": (Property.price.desc(), Property.id.asc()),
    "newest": (Property.created_at.desc(), Property.id.desc()),
    "oldest": (Property.created_at.asc(), Property.id.asc()),
}
SORT_OPTIONS = tuple(_SORTS)


class PropertyNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(404, "property_not_found", "Property not found.")


class PropertyUnavailable(AppError):
    def __init__(self) -> None:
        super().__init__(
            409,
            "property_unavailable",
            "This property is not accepting new bookings or tours right now.",
        )


def ensure_bookable(prop: Property | None) -> Property:
    """404 for missing/soft-deleted properties, 409 for paused ones."""
    if prop is None or prop.deleted_at is not None:
        raise PropertyNotFound()
    if prop.status != "ACTIVE":
        raise PropertyUnavailable()
    return prop


def _suspended():
    """SQL condition: the listing has agents behind it and every one is deactivated.
    Listings with no agent (admin-managed) are never affected."""

    def managed(*extra):
        assigned = (
            select(PropertyAgent.property_id)
            .join(User, User.id == PropertyAgent.agent_id)
            .where(PropertyAgent.property_id == Property.id, User.role == "agent", *extra)
            .correlate(Property)
        )
        created = (
            select(User.id)
            .where(User.id == Property.created_by_id, User.role == "agent", *extra)
            .correlate(Property)
        )
        return or_(assigned.exists(), created.exists())

    return and_(managed(), not_(managed(User.is_active.is_(True))))


def suspended_condition():
    """SQL: the listing's agents are all deactivated (see list filters)."""
    return _suspended()


async def is_suspended(db: AsyncSession, property_id: int) -> bool:
    found = await db.scalar(select(Property.id).where(Property.id == property_id, _suspended()))
    return found is not None


async def ensure_listed(db: AsyncSession, prop: Property) -> None:
    if await is_suspended(db, prop.id):
        raise PropertyUnavailable()


class PropertyForbidden(AppError):
    def __init__(self) -> None:
        super().__init__(403, "forbidden", "You are not assigned to this property.")


async def ensure_can_manage(db: AsyncSession, user, property_id: int) -> None:
    """Admins manage anything; agents only properties they created or are assigned to."""
    if user.role == "admin":
        return
    from app.models.staff import PropertyAgent

    row = await db.get(Property, property_id)
    if row is None:
        raise PropertyNotFound()
    if row.created_by_id == user.id:
        return
    if await db.get(PropertyAgent, (property_id, user.id)) is None:
        raise PropertyForbidden()


def _like(term: str) -> str:
    """Escape LIKE wildcards so a search for '%' or '_' is literal."""
    escaped = term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(slots=True)
class PropertyFilters:
    category: str | None = None
    location: str | None = None
    type: str | None = None
    price_min: int | None = None
    price_max: int | None = None
    q: str | None = None
    amenities: list[str] = field(default_factory=list)
    include_deleted: bool = False
    status: str | None = None  # None = every status (staff views); public passes "ACTIVE"
    ids: list[int] | None = None  # restrict to these ids (agent's own listings)
    public: bool = False  # also hide listings whose agents are all deactivated


def _apply_filters(stmt, f: PropertyFilters):
    if not f.include_deleted:
        stmt = stmt.where(Property.deleted_at.is_(None))
    if f.public:
        stmt = stmt.where(not_(_suspended()))
    if f.status:
        stmt = stmt.where(Property.status == f.status)
    if f.ids is not None:
        stmt = stmt.where(Property.id.in_(f.ids))
    if f.category:
        stmt = stmt.where(func.lower(Property.category) == f.category.lower())
    if f.location:
        stmt = stmt.where(Property.location.ilike(_like(f.location), escape="\\"))
    if f.type:
        wanted = f.type.strip().lower()
        match = func.lower(Property.type) == wanted
        # "Monthly" / "Yearly" / "Nightly" describe billing, whatever `type` holds
        if wanted in TYPE_TO_PERIOD:
            match = or_(match, Property.period == TYPE_TO_PERIOD[wanted])
        stmt = stmt.where(match)
    if f.price_min is not None:
        stmt = stmt.where(Property.price >= f.price_min)
    if f.price_max is not None:
        stmt = stmt.where(Property.price <= f.price_max)
    if f.q:
        term = _like(f.q)
        stmt = stmt.where(
            or_(
                Property.title.ilike(term, escape="\\"),
                Property.location.ilike(term, escape="\\"),
                Property.description.ilike(term, escape="\\"),
            )
        )
    if f.amenities:
        stmt = stmt.where(
            and_(
                *[
                    Property.amenities_text.ilike(_like(a.lower()), escape="\\")
                    for a in f.amenities
                ]
            )
        )
    return stmt


async def list_properties(
    db: AsyncSession,
    *,
    filters: PropertyFilters,
    page: int,
    limit: int,
    sort: str = "id",
) -> tuple[list[Property], int, int]:
    total = int(
        await db.scalar(_apply_filters(select(func.count()).select_from(Property), filters)) or 0
    )
    rows = (
        (
            await db.execute(
                _apply_filters(select(Property), filters)
                .order_by(*_SORTS.get(sort, _SORTS["id"]))
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, ceil(total / limit) if limit else 0


async def get_property(
    db: AsyncSession, property_id: int, *, include_deleted: bool = False
) -> Property:
    row = await db.get(Property, property_id)
    if row is None or (row.deleted_at is not None and not include_deleted):
        raise PropertyNotFound()
    return row


async def create_property(
    db: AsyncSession, data: PropertyCreate, *, actor_id: str | None = None
) -> Property:
    values = data.model_dump()
    if not values.get("type"):
        values["type"] = derive_type(values["period"])
    row = Property(**values, created_by_id=actor_id)
    db.add(row)
    await db.flush()

    # create the tour schedule up front so the booking path always has a row to
    # lock (removes the first-booking capacity race)
    from app.models.tour import PropertySchedule

    db.add(PropertySchedule(property_id=row.id))
    await db.flush()
    return row


async def update_property(
    db: AsyncSession, property_id: int, data: PropertyUpdate
) -> Property:
    row = await get_property(db, property_id)
    changes = data.model_dump(exclude_unset=True)
    if changes.get("status") is None:
        changes.pop("status", None)  # status is NOT NULL; an explicit null means "leave it"

    old_image_pid = row.image_public_id
    old_gallery_pids = set(row.gallery_public_ids or [])

    for key, value in changes.items():
        setattr(row, key, value)
    if "period" in changes and "type" not in changes:
        row.type = derive_type(row.period)
    await db.flush()

    orphans: set[str] = set()
    if "image_public_id" in changes and old_image_pid and old_image_pid != row.image_public_id:
        orphans.add(old_image_pid)
    if "gallery_public_ids" in changes:
        orphans |= old_gallery_pids - set(row.gallery_public_ids or [])
    orphans.discard(row.image_public_id or "")
    await _cleanup_assets(orphans - set(row.gallery_public_ids or []))
    return row


async def delete_property(db: AsyncSession, property_id: int, *, purge: bool = False) -> None:
    """Soft delete by default (recoverable, keeps Cloudinary assets).
    purge=True hard-deletes the row (cascades tours/schedule) and destroys assets."""
    row = await get_property(db, property_id, include_deleted=True)
    if purge:
        public_ids = set(row.gallery_public_ids or [])
        if row.image_public_id:
            public_ids.add(row.image_public_id)
        await db.delete(row)
        await db.flush()
        await _cleanup_assets(public_ids)
    elif row.deleted_at is None:
        row.deleted_at = datetime.now(UTC)
        await db.flush()


async def restore_property(db: AsyncSession, property_id: int) -> Property:
    row = await get_property(db, property_id, include_deleted=True)
    if row.deleted_at is not None:
        row.deleted_at = None
        await db.flush()
    return row


async def _cleanup_assets(public_ids) -> None:
    ids = [p for p in public_ids if p]
    if not ids or not settings.cloudinary_configured:
        return
    from app.services import media

    for pid in ids:
        await media.destroy(pid)  # best-effort; never blocks the write
