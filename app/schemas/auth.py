from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer, field_validator
from pydantic.alias_generators import to_camel


def validate_password_strength(v: str) -> str:
    if not any(c.isalpha() for c in v) or not any(c.isdigit() for c in v):
        raise ValueError("Password must contain at least one letter and one number")
    return v


def non_blank(v: str) -> str:
    if not v.strip():
        raise ValueError("must not be blank")
    return v.strip()


def validate_phone(v: str | None) -> str | None:
    if v is None:
        return v
    v = v.strip()
    if not v:
        return None  # blank clears it
    digits = sum(c.isdigit() for c in v)
    if digits < 7 or any(not (c.isdigit() or c in "+-() .") for c in v):
        raise ValueError("Enter a valid phone number")
    return v


def validate_nin_format(v: str) -> str:
    if not v.isdigit():
        raise ValueError("NIN must be exactly 11 digits")
    return v


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


# --- Requests ---------------------------------------------------------------
class RegisterRequest(CamelModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    _pw = field_validator("password")(validate_password_strength)
    _names = field_validator("first_name", "last_name")(non_blank)


class RegisterAgentRequest(RegisterRequest):
    """Same as RegisterRequest, plus the NIN we verify before the account exists."""

    nin: str = Field(min_length=11, max_length=11)
    phone: str | None = Field(default=None, max_length=40)

    _phone = field_validator("phone")(validate_phone)
    _nin = field_validator("nin")(validate_nin_format)


class LoginRequest(CamelModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ForgotPasswordRequest(CamelModel):
    email: EmailStr


class ResetPasswordRequest(CamelModel):
    token: str = Field(min_length=1)
    password: str = Field(min_length=8, max_length=128)

    _pw = field_validator("password")(validate_password_strength)


class UpdateProfileRequest(CamelModel):
    """Partial update of the caller's own profile; only provided keys are applied.
    `avatarUrl: null` clears the photo (use POST /auth/me/avatar to upload one)."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, max_length=40)
    avatar_url: str | None = Field(default=None, max_length=1024)
    email_notifications: bool | None = None
    sms_notifications: bool | None = None

    _names = field_validator("first_name", "last_name")(
        lambda v: non_blank(v) if v is not None else v
    )

    _phone = field_validator("phone")(validate_phone)


class ChangePasswordRequest(CamelModel):
    # optional only for accounts that have no password yet (social sign-in)
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    _pw = field_validator("new_password")(validate_password_strength)


class VerifyOtpRequest(CamelModel):
    email: EmailStr
    code: str = Field(min_length=1, max_length=12)


class ResendOtpRequest(CamelModel):
    email: EmailStr


# --- Responses -------------------------------------------------------------
class UserOut(CamelModel):
    id: str
    email: EmailStr
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    avatar_url: str | None = None
    phone: str | None = None
    has_password: bool = False
    email_notifications: bool = True
    sms_notifications: bool = False
    role: str = "user"
    is_verified: bool = False
    created_at: datetime | None = None

    @field_serializer("created_at", when_used="json")
    def _ser_created_at(self, v: datetime | None) -> str | None:
        if v is None:
            return None
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        return v.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class AuthResponse(CamelModel):
    token: str
    user: UserOut


class RegisterResponse(CamelModel):
    """No token yet — the account is created but unverified until /auth/verify-otp."""

    message: str
    email: EmailStr
    expires_in_seconds: int


class MessageResponse(CamelModel):
    message: str
