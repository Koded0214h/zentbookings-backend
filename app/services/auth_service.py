from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    EmailAlreadyExists,
    InvalidCredentials,
    InvalidToken,
)
from app.core.security import (
    generate_url_token,
    hash_password,
    hash_url_token,
    verify_password,
)
from app.models.user import (
    EmailOtp,
    OAuthAccount,
    PasswordResetToken,
    TokenDenylist,
    User,
)
from app.schemas.auth import RegisterAgentRequest, RegisterRequest


class EmailNotVerified(AppError):
    def __init__(self) -> None:
        super().__init__(403, "email_unverified", "Please verify your email before signing in.")


class NinAlreadyUsed(AppError):
    def __init__(self) -> None:
        super().__init__(409, "nin_exists", "This NIN is already associated with an account.")


class OtpInvalid(AppError):
    def __init__(self) -> None:
        super().__init__(400, "otp_invalid", "That code is incorrect or has expired.")


class OtpLocked(AppError):
    def __init__(self) -> None:
        super().__init__(
            429, "otp_locked", "Too many incorrect attempts. Request a new code."
        )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def normalize_email(email: str) -> str:
    return email.strip().lower()


# --- Users -------------------------------------------------------------------
async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    res = await db.execute(select(User).where(User.email == normalize_email(email)))
    return res.scalar_one_or_none()


async def wants_email(db: AsyncSession, email: str) -> bool:
    """False only if the address belongs to an account that opted out of booking and
    viewing emails. Sign-in, verification and password emails ignore this."""
    wanted = await db.scalar(
        select(User.email_notifications).where(User.email == normalize_email(email))
    )
    return wanted is not False


async def register_user(db: AsyncSession, data: RegisterRequest) -> User:
    if await get_user_by_email(db, data.email):
        raise EmailAlreadyExists()
    user = User(
        email=normalize_email(data.email),
        hashed_password=hash_password(data.password),
        first_name=data.first_name.strip(),
        last_name=data.last_name.strip(),
        is_verified=False,  # PRD open item 9.2, decision: OTP verification required
    )
    db.add(user)
    await db.flush()
    return user


async def register_agent_user(
    db: AsyncSession, data: RegisterAgentRequest, *, nin_verified_name: str
) -> User:
    """Same contract as register_user, but the caller must have already
    verified the NIN (see app.services.nin_verification) before calling this
    — a failed verification should never reach here."""
    if await get_user_by_email(db, data.email):
        raise EmailAlreadyExists()
    if await db.scalar(select(User).where(User.nin == data.nin)):
        raise NinAlreadyUsed()
    user = User(
        email=normalize_email(data.email),
        hashed_password=hash_password(data.password),
        first_name=data.first_name.strip(),
        last_name=data.last_name.strip(),
        role="agent",
        is_verified=False,  # still gated by the same OTP flow as everyone else
        phone=data.phone,
        nin=data.nin,
        nin_verified=True,
        nin_verified_name=nin_verified_name,
    )
    db.add(user)
    await db.flush()
    return user


async def authenticate_user(db: AsyncSession, email: str, password: str) -> User:
    user = await get_user_by_email(db, email)
    if not user or not user.hashed_password:
        raise InvalidCredentials()
    if not verify_password(password, user.hashed_password):
        raise InvalidCredentials()
    if not user.is_active:
        raise InvalidCredentials()
    if not user.is_verified:
        raise EmailNotVerified()
    return user


async def upsert_oauth_user(
    db: AsyncSession,
    *,
    provider: str,
    account_id: str,
    email: str | None,
    first_name: str | None = None,
    last_name: str | None = None,
    avatar_url: str | None = None,
) -> User:
    res = await db.execute(
        select(OAuthAccount).where(
            OAuthAccount.provider == provider,
            OAuthAccount.provider_account_id == account_id,
        )
    )
    account = res.scalar_one_or_none()
    if account is not None:
        user = await db.get(User, account.user_id)
        if user and avatar_url and not user.avatar_url:
            user.avatar_url = avatar_url
        return user

    user = await get_user_by_email(db, email) if email else None
    if user is None:
        if not email:
            raise InvalidToken("The identity provider did not return an email address.")
        user = User(
            email=normalize_email(email),
            first_name=first_name,
            last_name=last_name,
            avatar_url=avatar_url,
            is_verified=True,  # provider-verified identity
        )
        db.add(user)
        await db.flush()

    db.add(
        OAuthAccount(user_id=user.id, provider=provider, provider_account_id=account_id)
    )
    await db.flush()
    return user


# --- Email verification (OTP) -----------------------------------------------
def _generate_otp() -> str:
    n = settings.OTP_LENGTH
    return f"{secrets.randbelow(10**n):0{n}d}"


async def issue_otp(db: AsyncSession, user: User) -> str:
    """(Re)issue the user's verification code, replacing any existing one."""
    raw = _generate_otp()
    row = await db.get(EmailOtp, user.id)
    expires_at = _utcnow() + timedelta(seconds=settings.OTP_TTL_SECONDS)
    if row is None:
        db.add(EmailOtp(user_id=user.id, code_hash=hash_url_token(raw), expires_at=expires_at))
    else:
        row.code_hash = hash_url_token(raw)
        row.expires_at = expires_at
        row.attempts = 0
    await db.flush()
    return raw


async def verify_otp(db: AsyncSession, email: str, code: str) -> User:
    user = await get_user_by_email(db, email)
    if user is None:
        raise OtpInvalid()
    if user.is_verified:
        return user  # idempotent: already done, nothing to check

    row = await db.get(EmailOtp, user.id)
    if row is None:
        raise OtpInvalid()
    if row.attempts >= settings.OTP_MAX_ATTEMPTS:
        raise OtpLocked()
    if _aware(row.expires_at) < _utcnow():
        raise OtpInvalid()
    if row.code_hash != hash_url_token(code.strip()):
        row.attempts += 1
        # commit now: the route's own commit never runs once this raises, and the
        # get_db dependency rolls back on exception, so this would otherwise be lost
        await db.commit()
        raise OtpInvalid()

    user.is_verified = True
    await db.delete(row)
    await db.flush()
    return user


async def resend_otp(db: AsyncSession, email: str) -> tuple[User, str] | None:
    """None when there's nothing to do (unknown email, or already verified) —
    the route always replies the same way either way, to avoid leaking which."""
    user = await get_user_by_email(db, email)
    if user is None or user.is_verified:
        return None
    return user, await issue_otp(db, user)


# --- Password reset --------------------------------------------------------
async def issue_password_reset_token(db: AsyncSession, user: User) -> str:
    raw, token_hash = generate_url_token()
    db.add(
        PasswordResetToken(
            token_hash=token_hash,
            user_id=user.id,
            expires_at=_utcnow() + timedelta(seconds=settings.PASSWORD_RESET_TTL_SECONDS),
        )
    )
    await db.flush()
    return raw


async def reset_password(db: AsyncSession, raw_token: str, new_password: str) -> User:
    row = await db.get(PasswordResetToken, hash_url_token(raw_token))
    if row is None or row.used_at is not None or _aware(row.expires_at) < _utcnow():
        raise InvalidToken()
    user = await db.get(User, row.user_id)
    if user is None:
        raise InvalidToken()
    user.hashed_password = hash_password(new_password)
    row.used_at = _utcnow()
    await db.flush()
    return user


# --- Self-service profile --------------------------------------------------
class WrongPassword(AppError):
    def __init__(self) -> None:
        super().__init__(400, "wrong_password", "Current password is incorrect.")


async def update_profile(db: AsyncSession, user: User, changes: dict) -> User:
    """Apply a partial update of the caller's own profile. `changes` is the
    exclude_unset dump of UpdateProfileRequest; names can't be cleared."""
    for key in ("first_name", "last_name", "email_notifications", "sms_notifications"):
        if key in changes and changes[key] is None:
            raise AppError(422, "validation_error", f"{key} cannot be empty.")
    for key, value in changes.items():
        setattr(user, key, value)
    if "avatar_url" in changes:
        # URL set/cleared directly: we no longer own a Cloudinary asset for it
        user.avatar_public_id = None
    await db.flush()
    return user


async def change_password(
    db: AsyncSession, user: User, *, current_password: str | None, new_password: str
) -> None:
    if user.hashed_password:
        if not current_password or not verify_password(current_password, user.hashed_password):
            raise WrongPassword()
        if verify_password(new_password, user.hashed_password):
            raise AppError(
                422, "validation_error", "New password must differ from the current one."
            )
    user.hashed_password = hash_password(new_password)
    await db.flush()


# --- JWT denylist (logout) -----------------------------------------------
async def revoke_token(db: AsyncSession, jti: str, expires_at: datetime) -> None:
    if await db.get(TokenDenylist, jti) is None:
        db.add(TokenDenylist(jti=jti, expires_at=expires_at))
        await db.flush()


async def is_token_revoked(db: AsyncSession, jti: str) -> bool:
    return await db.get(TokenDenylist, jti) is not None


# --- Login & presence (Module 4.5) ---------------------------------------
async def record_login(
    db: AsyncSession, user: User, *, method: str, ip: str | None
) -> None:
    now = _utcnow()
    user.last_login_at = now
    user.last_login_method = method
    user.last_login_ip = ip
    user.last_seen_at = now
    await db.flush()


async def touch_last_seen(db: AsyncSession, user: User) -> None:
    """Bump last_seen_at at most once per throttle window, on the request session.

    Runs in the auth dependency (before the handler), so committing here is safe
    and independent of whether the handler itself commits.
    """
    last = user.last_seen_at
    if last is not None:
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if (_utcnow() - last).total_seconds() < settings.LAST_SEEN_THROTTLE_SECONDS:
            return
    try:
        now = _utcnow()
        await db.execute(update(User).where(User.id == user.id).values(last_seen_at=now))
        await db.commit()
        user.last_seen_at = now
    except Exception:  # never break a request over presence tracking
        await db.rollback()
