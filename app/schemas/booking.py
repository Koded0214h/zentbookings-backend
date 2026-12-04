from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import EmailStr, Field, field_serializer

from app.schemas.common import CamelModel

Status = Literal["PENDING_PAYMENT", "CONFIRMED", "ACTIVE", "COMPLETED", "CANCELLED"]


def _iso_z(v: datetime | None) -> str | None:
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class BookingCreate(CamelModel):
    property_id: int
    guest_name: str | None = Field(default=None, max_length=200)
    guest_email: EmailStr | None = None
    guest_phone: str | None = Field(default=None, max_length=40)
    check_in: date
    check_out: date
    guests: int = Field(default=1, ge=1, le=100)
    notes: str | None = Field(default=None, max_length=2000)
    # where the hosted provider sends the browser after checkout; defaults to FRONTEND_BASE_URL
    redirect_url: str | None = None


class BookingOut(CamelModel):
    id: str
    property_id: int
    user_id: str | None = None
    guest_name: str
    guest_email: EmailStr
    guest_phone: str
    check_in: date
    check_out: date
    nights: int
    guests: int
    price_per_night: int
    cleaning_fee: int
    security_deposit: int
    subtotal: int
    processing_fee: int
    total_amount: int
    currency: str
    status: Status
    confirmation_code: str
    notes: str | None = None
    created_at: datetime | None = None

    @field_serializer("created_at", when_used="json")
    def _ser_created(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class RefundSummary(CamelModel):
    """What a cancellation returns (or would return) to the guest."""

    refund_amount: int  # share of the stay and cleaning fee
    deposit_returned: int  # the security deposit always goes back
    percent: int
    policy: str
    days_before_check_in: int
    note: str


class BookingCancelOut(BookingOut):
    refund: RefundSummary | None = None


class CancellationQuoteRequest(CamelModel):
    confirmation_code: str = Field(min_length=1)
    email: EmailStr


class RefundRule(CamelModel):
    days_before: int
    percent: int


class StayQuoteOut(CamelModel):
    """The server's price for a stay: show this instead of doing the sums in the browser."""

    property_id: int
    period: str  # what `price` is quoted per: Per Night | Per Month | Per Year
    nights: int
    minimum_nights: int
    price_per_night: int
    subtotal: int
    cleaning_fee: int
    security_deposit: int
    processing_fee: int
    total: int
    currency: str = "NGN"
    available: bool
    reason: str | None = None
    cancellation_policy: str
    refund_rules: list[RefundRule]


class PaymentInit(CamelModel):
    authorization_url: str
    reference: str


class BookingCreateResponse(CamelModel):
    booking: BookingOut
    payment: PaymentInit


class BookingListResponse(CamelModel):
    bookings: list[BookingOut]
    total: int
    page: int
    limit: int
    total_pages: int


class GuestBookingAction(CamelModel):
    confirmation_code: str = Field(min_length=1)
    email: EmailStr


class BlockedRange(CamelModel):
    check_in: date
    check_out: date


class BlockedDatesResponse(CamelModel):
    property_id: int
    ranges: list[BlockedRange]


class WalletTransactionOut(CamelModel):
    id: str
    type: Literal["CREDIT", "DEBIT", "REFUND"]
    amount: int
    balance_after: int
    booking_id: str | None = None
    note: str | None = None
    created_at: datetime | None = None

    @field_serializer("created_at", when_used="json")
    def _ser_created(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class WalletOut(CamelModel):
    balance: int
    currency: str
    transactions: list[WalletTransactionOut]


class PaymentHistoryItem(CamelModel):
    """One row of a customer's own payment ledger."""

    id: str
    reference: str
    booking_id: str
    confirmation_code: str
    property_id: int
    property_title: str
    category: str
    check_in: date
    check_out: date
    amount: int
    currency: str
    # SUCCESS | PENDING | FAILED | REFUNDED (money sent back) | REFUND_PENDING (booking
    # cancelled, refund queued)
    status: Literal["SUCCESS", "PENDING", "FAILED", "REFUNDED", "REFUND_PENDING"]
    booking_status: Status | None = None
    provider: str
    created_at: datetime | None = None

    @field_serializer("created_at", when_used="json")
    def _ser_created(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class PaymentHistoryResponse(CamelModel):
    payments: list[PaymentHistoryItem]
    total: int
    page: int
    limit: int
    total_pages: int
    # money the guest currently has paid: SUCCESS payments on bookings that are still
    # standing (cancelled or refunded ones excluded), in whole Naira
    total_paid: int
