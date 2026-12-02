from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.user import TimestampMixin, gen_id


class NewsletterSubscriber(TimestampMixin, Base):
    __tablename__ = "newsletter_subscribers"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: gen_id("nws"))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    # secret in the unsubscribe link
    token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SavedProperty(TimestampMixin, Base):
    """A customer's saved (hearted) listing."""

    __tablename__ = "saved_properties"

    user_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    property_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("properties.id", ondelete="CASCADE"), primary_key=True
    )


class NewsletterDigest(Base):
    """One row per weekly send. The unique week key stops a restart or a second
    instance from emailing everyone twice."""

    __tablename__ = "newsletter_digests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: gen_id("dgs"))
    week_key: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    listing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    recipients: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
