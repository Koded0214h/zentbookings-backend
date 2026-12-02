from __future__ import annotations

from dataclasses import dataclass
from math import ceil

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.models.property import Property
from app.models.staff import AgentProfile, PropertyAgent, StaffSettings
from app.models.user import OAuthAccount, User
from app.services import auth_service

ROLES = ("user", "agent", "admin")
STAFF_ROLES = ("agent", "admin")


class UserNotFound(AppError):
    def __init__(self) -> None:
        super().__init__(404, "user_not_found", "User not found.")


class LastAdmin(AppError):
    def __init__(self) -> None:
        super().__init__(409, "last_admin", "Cannot remove the last active admin.")


@dataclass(slots=True)
class UserFilters:
    role: str | None = None
    is_active: bool | None = None
    q: str | None = None


def _apply(stmt, f: UserFilters):
    if f.role:
        stmt = stmt.where(User.role == f.role)
    if f.is_active is not None:
        stmt = stmt.where(User.is_active.is_(f.is_active))
    if f.q:
        term = f"%{f.q.strip()}%"
        stmt = stmt.where(
            or_(User.email.ilike(term), User.first_name.ilike(term), User.last_name.ilike(term))
        )
    return stmt


async def list_users(
    db: AsyncSession, *, filters: UserFilters, page: int, limit: int
) -> tuple[list[User], int, int]:
    total = int(await db.scalar(_apply(select(func.count()).select_from(User), filters)) or 0)
    rows = (
        (
            await db.execute(
                _apply(select(User), filters)
                .order_by(User.created_at.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, ceil(total / limit) if limit else 0


async def get_user(db: AsyncSession, user_id: str) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise UserNotFound()
    return user


async def _other_active_admins(db: AsyncSession, exclude_id: str) -> int:
    """Admins who can actually sign in: an invite nobody has accepted yet doesn't count."""
    can_sign_in = or_(
        User.hashed_password.is_not(None),
        select(OAuthAccount.id).where(OAuthAccount.user_id == User.id).exists(),
    )
    return int(
        await db.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.role == "admin", User.is_active.is_(True), User.id != exclude_id, can_sign_in
            )
        )
        or 0
    )


async def listing_counts(db: AsyncSession, user_ids: list[int | str]) -> dict[str, int]:
    """Live listings each staff member created or is assigned to."""
    if not user_ids:
        return {}
    pairs = set(
        (
            await db.execute(
                select(Property.created_by_id, Property.id).where(
                    Property.created_by_id.in_(user_ids), Property.deleted_at.is_(None)
                )
            )
        ).all()
    ) | set(
        (
            await db.execute(
                select(PropertyAgent.agent_id, PropertyAgent.property_id)
                .join(Property, Property.id == PropertyAgent.property_id)
                .where(PropertyAgent.agent_id.in_(user_ids), Property.deleted_at.is_(None))
            )
        ).all()
    )
    counts: dict[str, int] = {uid: 0 for uid in user_ids}
    for uid, _pid in pairs:
        counts[uid] += 1
    return counts


async def set_role(db: AsyncSession, user: User, new_role: str) -> User:
    if new_role not in ROLES:
        raise AppError(422, "validation_error", f"role must be one of {ROLES}")
    if (
        user.role == "admin"
        and user.is_active
        and new_role != "admin"
        and await _other_active_admins(db, user.id) == 0
    ):
        raise LastAdmin()
    user.role = new_role
    await db.flush()
    return user


async def set_status(db: AsyncSession, user: User, is_active: bool) -> User:
    if (
        user.role == "admin"
        and user.is_active
        and not is_active
        and await _other_active_admins(db, user.id) == 0
    ):
        raise LastAdmin()
    user.is_active = is_active
    await db.flush()
    return user


async def invite_staff(
    db: AsyncSession, *, first_name: str, last_name: str, email: str, role: str
) -> tuple[User, str]:
    if role not in STAFF_ROLES:
        raise AppError(422, "validation_error", f"role must be one of {STAFF_ROLES}")
    if await auth_service.get_user_by_email(db, email):
        from app.core.exceptions import EmailAlreadyExists

        raise EmailAlreadyExists()
    user = User(
        email=auth_service.normalize_email(email),
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        role=role,
        is_verified=True,
        hashed_password=None,
    )
    db.add(user)
    await db.flush()
    raw_token = await auth_service.issue_password_reset_token(db, user)
    return user, raw_token


# --- Agent <-> property assignment (soft) -------------------------------
async def assign_agent(db: AsyncSession, *, property_id: int, agent_id: str, by: str) -> None:
    if await db.get(Property, property_id) is None:
        raise AppError(404, "property_not_found", "Property not found.")
    agent = await db.get(User, agent_id)
    if agent is None or agent.role not in STAFF_ROLES:
        raise AppError(422, "validation_error", "Target user is not a staff member.")
    if await db.get(PropertyAgent, (property_id, agent_id)) is None:
        db.add(PropertyAgent(property_id=property_id, agent_id=agent_id, assigned_by=by))
        await db.flush()


async def unassign_agent(db: AsyncSession, *, property_id: int, agent_id: str) -> None:
    row = await db.get(PropertyAgent, (property_id, agent_id))
    if row is not None:
        await db.delete(row)
        await db.flush()


async def assigned_property_ids(db: AsyncSession, agent_id: str) -> list[int]:
    rows = await db.execute(
        select(PropertyAgent.property_id).where(PropertyAgent.agent_id == agent_id)
    )
    return [r[0] for r in rows.all()]


async def property_agent_ids(db: AsyncSession, property_id: int) -> list[str]:
    rows = await db.execute(
        select(PropertyAgent.agent_id).where(PropertyAgent.property_id == property_id)
    )
    return [r[0] for r in rows.all()]


# --- Agent public profile --------------------------------------------------
async def get_or_create_profile(db: AsyncSession, user_id: str) -> AgentProfile:
    profile = await db.get(AgentProfile, user_id)
    if profile is None:
        profile = AgentProfile(user_id=user_id)
        db.add(profile)
        await db.flush()
    return profile


async def update_profile(db: AsyncSession, user_id: str, changes: dict) -> AgentProfile:
    profile = await get_or_create_profile(db, user_id)
    for key, value in changes.items():
        setattr(profile, key, value)
    await db.flush()
    return profile


async def get_or_create_settings(db: AsyncSession, user_id: str) -> StaffSettings:
    settings_row = await db.get(StaffSettings, user_id)
    if settings_row is None:
        settings_row = StaffSettings(user_id=user_id)
        db.add(settings_row)
        await db.flush()
    return settings_row


def _name_tokens(value: str | None) -> set[str]:
    import re

    return {t for t in re.split(r"[^a-z]+", (value or "").lower()) if len(t) > 1}


def check_payout_name(user: User, account_name: str | None) -> None:
    """We can't resolve a bank account with the provider, so at least make sure the
    account is in the agent's own verified name: money must not go to a third party."""
    if not account_name or user.role == "admin":
        return
    mine = _name_tokens(user.nin_verified_name) or _name_tokens(user.full_name)
    shared = mine & _name_tokens(account_name)
    if mine and len(shared) < min(2, len(mine)):
        raise AppError(
            422,
            "payout_name_mismatch",
            "The account name must match your verified name; payouts to others are not allowed.",
        )


async def update_settings(db: AsyncSession, user_id: str, changes: dict) -> StaffSettings:
    settings_row = await get_or_create_settings(db, user_id)
    for key, value in changes.items():
        setattr(settings_row, key, value)
    await db.flush()
    return settings_row


async def list_published_agents(db: AsyncSession) -> list[tuple[User, AgentProfile]]:
    rows = await db.execute(
        select(User, AgentProfile)
        .join(AgentProfile, AgentProfile.user_id == User.id)
        .where(
            AgentProfile.published.is_(True),
            User.is_active.is_(True),
            User.role.in_(STAFF_ROLES),
        )
        .order_by(User.first_name)
    )
    return [(u, p) for u, p in rows.all()]
