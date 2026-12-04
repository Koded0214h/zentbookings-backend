from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import EmailStr, Field, field_serializer

from app.schemas.common import CamelModel

Role = Literal["user", "agent", "admin"]
StaffRole = Literal["agent", "admin"]


def _iso_z(v: datetime | None) -> str | None:
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Admin: users -------------------------------------------------------------
class AdminUserOut(CamelModel):
    id: str
    email: EmailStr
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    avatar_url: str | None = None
    role: Role
    is_active: bool
    is_verified: bool
    last_login_at: datetime | None = None
    last_login_ip: str | None = None
    last_login_method: str | None = None
    last_seen_at: datetime | None = None
    created_at: datetime | None = None
    # live (not deleted) listings the person created or is assigned to; staff only
    listing_count: int | None = None

    @field_serializer("last_login_at", "last_seen_at", "created_at", when_used="json")
    def _ser_dt(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class AdminUserListResponse(CamelModel):
    users: list[AdminUserOut]
    total: int
    page: int
    limit: int
    total_pages: int


class RoleUpdate(CamelModel):
    role: Role


class StatusUpdate(CamelModel):
    is_active: bool


class AgentInvite(CamelModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    role: StaffRole = "agent"


# --- Attendance -------------------------------------------------------------
class ClockInRequest(CamelModel):
    source: Literal["web", "mobile", "api"] = "web"


class AttendanceOut(CamelModel):
    id: str
    user_id: str
    clock_in_at: datetime
    clock_out_at: datetime | None = None
    duration_minutes: int | None = None
    source: str
    ip: str | None = None
    auto_closed: bool
    note: str | None = None

    @field_serializer("clock_in_at", "clock_out_at", when_used="json")
    def _ser_dt(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class AttendanceListResponse(CamelModel):
    records: list[AttendanceOut]
    total: int
    page: int
    limit: int
    total_pages: int


class AttendanceStatusOut(CamelModel):
    clocked_in: bool
    since: datetime | None = None
    today_minutes: int

    @field_serializer("since", when_used="json")
    def _ser_since(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class AttendanceEdit(CamelModel):
    clock_in_at: datetime | None = None
    clock_out_at: datetime | None = None
    note: str | None = Field(default=None, max_length=2000)


class AttendanceSummaryRow(CamelModel):
    user_id: str
    sessions: int
    total_minutes: int


class AttendanceSummaryResponse(CamelModel):
    from_: str = Field(alias="from")
    to: str
    rows: list[AttendanceSummaryRow]


# --- Audit log ------------------------------------------------------------
class AuditEntryOut(CamelModel):
    id: str
    actor_user_id: str | None = None
    actor_email: str | None = None
    actor_name: str | None = None
    action: str
    target_type: str
    target_id: str
    target_label: str | None = None
    metadata: dict
    ip: str | None = None
    created_at: datetime | None = None

    @field_serializer("created_at", when_used="json")
    def _ser_dt(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class AuditListResponse(CamelModel):
    entries: list[AuditEntryOut]
    total: int
    page: int
    limit: int
    total_pages: int


# --- Agent assignment ---------------------------------------------------
class AssignAgentRequest(CamelModel):
    agent_id: str


class PropertyAgentsOut(CamelModel):
    property_id: int
    agent_ids: list[str]


# --- Agent public profile --------------------------------------------------
class AgentProfileUpdate(CamelModel):
    title: str | None = Field(default=None, max_length=120)
    bio: str | None = Field(default=None, max_length=4000)
    phone: str | None = Field(default=None, max_length=40)
    linkedin_url: str | None = Field(default=None, max_length=400)
    headshot_url: str | None = Field(default=None, max_length=1024)
    headshot_public_id: str | None = Field(default=None, max_length=255)
    published: bool | None = None


class AgentProfileOut(CamelModel):
    user_id: str
    title: str | None = None
    bio: str | None = None
    phone: str | None = None
    linkedin_url: str | None = None
    headshot_url: str | None = None
    published: bool


class PublicAgentOut(CamelModel):
    id: str
    full_name: str | None = None
    avatar_url: str | None = None
    title: str | None = None
    bio: str | None = None
    linkedin_url: str | None = None
    headshot_url: str | None = None


class PublicAgentListResponse(CamelModel):
    agents: list[PublicAgentOut]


# --- Agent settings (Module 5.6) -------------------------------------------
class StaffSettingsOut(CamelModel):
    notify_new_booking: bool
    notify_new_message: bool
    payout_bank_code: str | None = None
    payout_bank_name: str | None = None
    payout_account_number: str | None = None
    payout_account_name: str | None = None
    timezone: str


class StaffSettingsUpdate(CamelModel):
    notify_new_booking: bool | None = None
    notify_new_message: bool | None = None
    payout_bank_code: str | None = Field(default=None, max_length=20)
    payout_bank_name: str | None = Field(default=None, max_length=120)
    payout_account_number: str | None = Field(default=None, max_length=20)
    payout_account_name: str | None = Field(default=None, max_length=120)
    timezone: str | None = Field(default=None, max_length=60)


# --- Escrow and payouts ---------------------------------------------------
class PayoutCreate(CamelModel):
    amount: int = Field(gt=0)


class PayoutReview(CamelModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=500)


class PayoutOut(CamelModel):
    id: str
    agent_id: str
    amount: int
    currency: str
    status: Literal["PENDING", "APPROVED", "DISBURSED", "REJECTED", "FAILED"]
    bank_code: str
    bank_name: str
    account_number: str
    account_name: str
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    admin_note: str | None = None
    transfer_reference: str | None = None
    created_at: datetime

    @field_serializer("created_at", "reviewed_at", when_used="json")
    def _ser_payout_dt(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class EscrowAllocationOut(CamelModel):
    id: str
    payment_id: str
    booking_id: str
    agent_id: str
    gross_amount: int
    processing_fee: int
    security_deposit: int
    agent_amount: int
    platform_amount: int
    agent_percent: int
    currency: str
    created_at: datetime
    # refunds and chargebacks already completed on this payment, and the booking's state
    reversed_amount: int = 0
    booking_status: str | None = None


class AgentEscrowItem(CamelModel):
    """One of the caller's revenue splits. The agent share is credited to the wallet
    when the charge settles, so there is no held state. Completed refunds and
    chargebacks take it back: `reversed_amount` is how much of `agent_amount` has gone."""

    id: str
    booking_id: str
    confirmation_code: str
    property_id: int
    property_title: str
    guest_name: str
    check_in: date
    check_out: date
    gross_amount: int
    processing_fee: int
    security_deposit: int
    agent_amount: int
    agent_percent: int
    currency: str
    reversed_amount: int
    status: Literal["SETTLED", "PARTIALLY_REVERSED", "REVERSED"]
    created_at: datetime

    @field_serializer("created_at", when_used="json")
    def _ser_escrow_dt(self, v: datetime) -> str | None:
        return _iso_z(v)


class AgentEscrowListResponse(CamelModel):
    allocations: list[AgentEscrowItem]
    total: int
    page: int
    limit: int
    total_pages: int


class WalletCreditRequest(CamelModel):
    # whole naira; larger grants are refused rather than needing a second approver
    amount: int = Field(gt=0, le=10_000_000)
    note: str = Field(min_length=2, max_length=200)


class AdminWalletOut(CamelModel):
    user_id: str
    balance: int
    currency: str


class AdminWalletListResponse(CamelModel):
    wallets: list[AdminWalletOut]
    total: int
    page: int
    limit: int
    total_pages: int


class AdminEscrowListResponse(CamelModel):
    allocations: list[EscrowAllocationOut]
    total: int
    page: int
    limit: int
    total_pages: int


class AdminPayoutListResponse(CamelModel):
    payouts: list[PayoutOut]
    total: int
    page: int
    limit: int
    total_pages: int


class PageMeta(CamelModel):
    total: int
    page: int
    limit: int
    total_pages: int


class AdminDashboardOut(CamelModel):
    gross_collections: int
    booking_revenue: int
    processing_fees: int
    agent_share: int
    platform_revenue: int
    refunded_amount: int
    chargeback_amount: int
    deposits_held: int
    wallet_liability: int
    pending_payout_amount: int
    pending_payout_count: int
    completed_payout_amount: int
    successful_payments: int
    active_bookings: int
    total_users: int
    active_listings: int
    monthly_revenue: list[dict]


class AdminPaymentOut(CamelModel):
    id: str
    booking_id: str
    provider: str
    reference: str
    amount: int
    currency: str
    status: Literal["PENDING", "SUCCESS", "FAILED"]
    guest_email: EmailStr | None = None
    property_id: int | None = None
    created_at: datetime
    updated_at: datetime


class AdminPaymentListResponse(PageMeta):
    payments: list[AdminPaymentOut]


class PaymentAdjustmentCreate(CamelModel):
    type: Literal["REFUND", "CHARGEBACK", "DEPOSIT_REFUND"]
    amount: int = Field(gt=0)
    reason: str = Field(min_length=2, max_length=500)
    status: Literal["PENDING", "COMPLETED"] = "PENDING"
    provider_reference: str | None = Field(default=None, max_length=120)


class PaymentAdjustmentUpdate(CamelModel):
    status: Literal["PENDING", "COMPLETED", "FAILED", "CANCELLED"]
    provider_reference: str | None = Field(default=None, max_length=120)


class PaymentAdjustmentOut(CamelModel):
    id: str
    payment_id: str
    type: Literal["REFUND", "CHARGEBACK", "DEPOSIT_REFUND"]
    amount: int
    currency: str
    status: Literal["PENDING", "COMPLETED", "FAILED", "CANCELLED"]
    reason: str
    provider_reference: str | None = None
    created_by: str | None = None
    completed_at: datetime | None = None
    created_at: datetime


class PendingAdjustmentOut(PaymentAdjustmentOut):
    payment_reference: str
    guest_email: str
    confirmation_code: str


class AdminPaymentDetailOut(AdminPaymentOut):
    adjustments: list[PaymentAdjustmentOut]


class AdminBookingUpdate(CamelModel):
    status: Literal["ACTIVE", "COMPLETED", "CANCELLED"] | None = None
    notes: str | None = Field(default=None, max_length=2000)


class PlatformConfigOut(CamelModel):
    currency: str
    payment_provider: str
    agent_revenue_percent: int
    platform_revenue_percent: int
    processing_fee_percent: int
    payment_timeout_minutes: int
    bachs_configured: bool
    ninja_configured: bool
    smtp_configured: bool
    cloudinary_configured: bool


# --- "Become an agent" applications ------------------------------------------
class AgentApplicationCreate(CamelModel):
    full_name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=40)
    experience: str | None = Field(default=None, max_length=60)
    primary_market: str | None = Field(default=None, max_length=120)
    license_number: str | None = Field(default=None, max_length=80)
    message: str | None = Field(default=None, max_length=4000)


class AgentApplicationReceipt(CamelModel):
    id: str
    message: str


class AgentApplicationOut(CamelModel):
    id: str
    full_name: str
    email: EmailStr
    phone: str
    experience: str | None = None
    primary_market: str | None = None
    license_number: str | None = None
    message: str | None = None
    status: Literal["PENDING", "APPROVED", "REJECTED"]
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime

    @field_serializer("reviewed_at", "created_at", when_used="json")
    def _ser_dt(self, v: datetime | None) -> str | None:
        return _iso_z(v)


class AgentApplicationListResponse(CamelModel):
    applications: list[AgentApplicationOut]
    total: int
    page: int
    limit: int
    total_pages: int


class AgentApplicationReview(CamelModel):
    status: Literal["APPROVED", "REJECTED"]
