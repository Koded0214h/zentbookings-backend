from __future__ import annotations

import secrets
from datetime import UTC, datetime
from html import escape
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, status
from fastapi.responses import HTMLResponse
from pydantic import EmailStr
from sqlalchemy import func, select

from app.api.deps import DbSession
from app.core.config import settings
from app.core.ratelimit import rate_limit
from app.models.engagement import NewsletterSubscriber
from app.schemas.common import CamelModel
from app.services.auth_service import normalize_email
from app.services.email import EmailSender, get_email_sender
from app.services.email import templates as tmpl

router = APIRouter(prefix="/newsletter", tags=["newsletter"])
SenderDep = Annotated[EmailSender, Depends(get_email_sender)]


class SubscribeRequest(CamelModel):
    email: EmailStr


class SubscribeResponse(CamelModel):
    message: str


async def _send(sender: EmailSender, to: str, rendered) -> None:
    try:
        await sender.send(to=to, subject=rendered.subject, html=rendered.html, text=rendered.text)
    except Exception:
        pass


@router.post(
    "/subscribe",
    response_model=SubscribeResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("newsletter", settings.NEWSLETTER_RATE_LIMIT))],
)
async def subscribe(
    payload: SubscribeRequest, db: DbSession, background: BackgroundTasks, sender: SenderDep
) -> SubscribeResponse:
    """Always answers the same way, so it can't be used to learn who is subscribed."""
    email = normalize_email(payload.email)
    row = await db.scalar(select(NewsletterSubscriber).where(NewsletterSubscriber.email == email))
    send_welcome = row is None or not row.is_active
    if row is None:
        row = NewsletterSubscriber(email=email, token=secrets.token_urlsafe(32))
        db.add(row)
    else:
        row.is_active = True
        row.unsubscribed_at = None
    await db.commit()
    if send_welcome:
        base = f"{settings.PUBLIC_API_URL}{settings.API_PREFIX}"
        url = f"{base}/newsletter/unsubscribe?token={row.token}"
        background.add_task(_send, sender, email, tmpl.newsletter_welcome(unsubscribe_url=url))
    return SubscribeResponse(message="Thanks! You're on the list.")


_PAGE = (
    "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
    "<title>Zent newsletter</title><body style=\"font-family:system-ui;max-width:420px;"
    "margin:15vh auto;padding:0 20px;text-align:center\">{body}</body>"
)


@router.get("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(token: Annotated[str, Query(max_length=64)]) -> str:
    # a button, not an action: mail scanners open links and must not unsubscribe people
    return _PAGE.format(
        body=(
            "<h2>Unsubscribe from Zent updates?</h2>"
            "<form method=post>"
            f"<input type=hidden name=token value=\"{escape(token)}\">"
            "<button style=\"padding:10px 20px;font-size:16px\">Yes, unsubscribe</button></form>"
        )
    )


@router.post("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe(token: Annotated[str, Form(max_length=64)], db: DbSession) -> str:
    row = await db.scalar(select(NewsletterSubscriber).where(NewsletterSubscriber.token == token))
    if row is not None and row.is_active:
        row.is_active = False
        row.unsubscribed_at = datetime.now(UTC)
        await db.commit()
    done = "<h2>You're unsubscribed.</h2><p>You won't get more emails from us.</p>"
    return _PAGE.format(body=done)


async def count_active(db) -> int:
    return int(
        await db.scalar(
            select(func.count()).select_from(NewsletterSubscriber).where(NewsletterSubscriber.is_active)
        )
        or 0
    )
