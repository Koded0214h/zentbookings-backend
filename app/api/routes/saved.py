from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.models.engagement import SavedProperty
from app.models.property import Property
from app.schemas.common import CamelModel
from app.schemas.property import PropertyOut
from app.services import property_service

router = APIRouter(prefix="/saved", tags=["saved"])


class SavedResponse(CamelModel):
    property_ids: list[int]
    properties: list[PropertyOut]


async def _saved_ids(db, user_id: str) -> list[int]:
    rows = await db.scalars(
        select(SavedProperty.property_id)
        .where(SavedProperty.user_id == user_id)
        .order_by(SavedProperty.created_at.desc())
    )
    return list(rows.all())


@router.get("", response_model=SavedResponse)
async def list_saved(db: DbSession, user: CurrentUser) -> SavedResponse:
    """Saved listings that are still on the public site (deleted or paused ones drop out)."""
    ids = await _saved_ids(db, user.id)
    if not ids:
        return SavedResponse(property_ids=[], properties=[])
    rows, _total, _pages = await property_service.list_properties(
        db,
        filters=property_service.PropertyFilters(ids=ids, status="ACTIVE", public=True),
        page=1,
        limit=100,
    )
    order = {pid: i for i, pid in enumerate(ids)}
    rows.sort(key=lambda p: order[p.id])
    return SavedResponse(
        property_ids=[p.id for p in rows], properties=[PropertyOut.model_validate(p) for p in rows]
    )


@router.put("/{property_id}", status_code=status.HTTP_204_NO_CONTENT)
async def save_property(property_id: int, db: DbSession, user: CurrentUser) -> None:
    property_service.ensure_bookable(await db.get(Property, property_id))
    if await db.get(SavedProperty, (user.id, property_id)) is None:
        db.add(SavedProperty(user_id=user.id, property_id=property_id))
        await db.commit()


@router.delete("/{property_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unsave_property(property_id: int, db: DbSession, user: CurrentUser) -> None:
    row = await db.get(SavedProperty, (user.id, property_id))
    if row is not None:
        await db.delete(row)
        await db.commit()
