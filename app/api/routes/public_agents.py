from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select

from app.api.deps import DbSession
from app.core.exceptions import AppError
from app.core.ratelimit import rate_limit
from app.models.staff import AgentApplication, AgentProfile
from app.models.user import User
from app.schemas.staff import (
    AgentApplicationCreate,
    AgentApplicationReceipt,
    PublicAgentListResponse,
    PublicAgentOut,
)
from app.services import staff_service

router = APIRouter(prefix="/agents", tags=["agents"])


def _to_public(user: User, profile: AgentProfile) -> PublicAgentOut:
    return PublicAgentOut(
        id=user.id,
        full_name=user.full_name,
        avatar_url=user.avatar_url,
        title=profile.title,
        bio=profile.bio,
        linkedin_url=profile.linkedin_url,
        headshot_url=profile.headshot_url,
    )


@router.post(
    "/applications",
    response_model=AgentApplicationReceipt,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("agent_application", "5/300"))],
)
async def apply_to_be_agent(
    payload: AgentApplicationCreate, db: DbSession
) -> AgentApplicationReceipt:
    """Public "become an agent" enquiry. An admin reviews it from /admin/agent-applications."""
    email = str(payload.email).lower()
    data = payload.model_dump(exclude={"email"})
    data["full_name"] = payload.full_name.strip()
    # one open application per email: a resubmission refreshes it instead of duplicating
    existing = await db.scalar(
        select(AgentApplication).where(
            func.lower(AgentApplication.email) == email, AgentApplication.status == "PENDING"
        )
    )
    if existing is not None:
        for key, value in data.items():
            setattr(existing, key, value)
        row = existing
    else:
        row = AgentApplication(email=email, **data)
        db.add(row)
    await db.commit()
    return AgentApplicationReceipt(
        id=row.id,
        message="Application received. Our onboarding team will review it within 2 business days.",
    )


@router.get("", response_model=PublicAgentListResponse)
async def list_agents(db: DbSession) -> PublicAgentListResponse:
    pairs = await staff_service.list_published_agents(db)
    return PublicAgentListResponse(agents=[_to_public(u, p) for u, p in pairs])


@router.get("/{agent_id}", response_model=PublicAgentOut)
async def get_agent(agent_id: str, db: DbSession) -> PublicAgentOut:
    user = await db.get(User, agent_id)
    profile = await db.get(AgentProfile, agent_id)
    if (
        user is None
        or profile is None
        or not profile.published
        or not user.is_active
        or user.role not in ("agent", "admin")
    ):
        raise AppError(404, "agent_not_found", "Agent not found.")
    return _to_public(user, profile)
