from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_SECRET = "dev-insecure-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Runtime -------------------------------------------------------------
    PROD: bool = False
    API_PREFIX: str = "/api"

    # --- Logging & observability -----------------------------------------
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "text"                  # "text" or "json"
    OBSERVABILITY_ENABLED: bool = True
    # optional gate: if set, /observability* needs ?token= or X-Observability-Token
    OBSERVABILITY_TOKEN: str | None = None
    METRICS_SAMPLE_SIZE: int = 2000          # latency samples kept for percentiles
    METRICS_RECENT_SIZE: int = 100           # recent request/error ring buffer

    # --- Database ----------------------------------------------------------------
    DATABASE_URL: str = "postgresql+asyncpg://zent:zent@localhost:5432/zent"

    # --- Auth / JWT ------------------------------------------------------------
    SECRET_KEY: str = _DEV_SECRET
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_DAYS: int = 7
    BCRYPT_ROUNDS: int = 12  # PRD 6.2 requires >= 10
    # PRD 6.2 "refresh on activity": once a token is this far through its life, an
    # authenticated response carries a fresh one in the X-Renewed-Token header.
    TOKEN_RENEW_THRESHOLD_RATIO: float = 0.5

    # --- Rate limiting (per client IP, sliding window) ---------------------
    RATE_LIMIT_ENABLED: bool = True
    LOGIN_RATE_LIMIT: str = "10/60"           # 10 attempts / 60s
    REGISTER_RATE_LIMIT: str = "5/60"
    FORGOT_PASSWORD_RATE_LIMIT: str = "5/300"
    LIST_RATE_LIMIT: str = "300/60"           # public catalogue reads
    TOUR_CREATE_RATE_LIMIT: str = "5/300"     # tour bookings per IP
    TOUR_LOOKUP_RATE_LIMIT: str = "10/300"    # guest booking lookups per IP

    # --- Catalogue response caching ---------------------------------------
    PROPERTIES_CACHE_MAX_AGE: int = 60        # seconds; 0 disables Cache-Control

    # --- Staff / attendance / audit --------------------------------------
    ATTENDANCE_AUTO_CLOSE_HOURS: int = 16     # force-close sessions left open
    LAST_SEEN_THROTTLE_SECONDS: int = 900     # min gap between last_seen writes
    AUDIT_RETENTION_DAYS: int = 0             # 0 = keep audit log forever

    # --- Background maintenance ---------------------------------------------
    CLEANUP_ENABLED: bool = True
    CLEANUP_INTERVAL_SECONDS: int = 3600
    # Sweep Cloudinary for assets no property references (grace period protects
    # freshly-uploaded-but-not-yet-attached files).
    MEDIA_SWEEP_ENABLED: bool = True
    MEDIA_SWEEP_GRACE_SECONDS: int = 86400

    # --- Frontend / CORS -----------------------------------------------------
    FRONTEND_BASE_URL: str = "https://zentbookings.com"
    # where the API is reachable from outside; used for links inside emails
    PUBLIC_API_URL: str = "https://api.zentbookings.com"
    NEWSLETTER_RATE_LIMIT: str = "5/300"
    # weekly "new listings" email: Monday (0) at 09:00 Lagos time by default
    NEWSLETTER_DIGEST_ENABLED: bool = True
    NEWSLETTER_DIGEST_WEEKDAY: int = 0
    NEWSLETTER_DIGEST_HOUR: int = 9
    NEWSLETTER_DIGEST_MAX_LISTINGS: int = 6
    CORS_ORIGINS: str = (
        "https://zentbookings.com,https://www.zentbookings.com,"
        "http://localhost:5173,http://localhost:3000"
    )
    ALLOWED_OAUTH_REDIRECT_HOSTS: str = (
        "zentbookings.com,www.zentbookings.com,localhost,127.0.0.1"
    )

    # --- Token TTLs (seconds) ---------------------------------------------------
    OAUTH_STATE_TTL_SECONDS: int = 600
    PASSWORD_RESET_TTL_SECONDS: int = 60 * 60  # 1h

    # --- Email verification (OTP) -----------------------------------------
    OTP_LENGTH: int = 6
    OTP_TTL_SECONDS: int = 60 * 10  # 10 minutes
    OTP_MAX_ATTEMPTS: int = 5
    OTP_RESEND_RATE_LIMIT: str = "3/300"  # per client IP
    OTP_VERIFY_RATE_LIMIT: str = "10/300"  # per client IP

    # --- Google OAuth ------------------------------------------------------------
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    # Backend callback registered in GCP, e.g. https://api.zentbookings.com/api/auth/google/callback
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/api/auth/google/callback"
    # Google `prompt` param. "select_account consent" forces the consent (branding)
    # screen every time — handy while verifying branding. Use "select_account" in prod.
    GOOGLE_OAUTH_PROMPT: str = "select_account consent"

    # --- Apple OAuth -----------------------------------------------------------
    APPLE_CLIENT_ID: str | None = None  # Services ID
    APPLE_TEAM_ID: str | None = None
    APPLE_KEY_ID: str | None = None
    APPLE_PRIVATE_KEY: str | None = None  # contents of the .p8 file
    APPLE_REDIRECT_URI: str = "http://localhost:8000/api/auth/apple/callback"

    # --- SMTP (used when PROD is true) --------------------------------------
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM: str = "Zent <no-reply@zentbookings.com>"
    # "starttls" -> port 587, "ssl" -> port 465 (implicit TLS), "none" -> plaintext
    SMTP_SECURITY: str = "starttls"

    # Optional second provider: tried only if the primary SMTP_* send raises.
    # Guards against one provider's transient outages/timeouts (e.g. Hostinger)
    # taking down all outbound mail.
    SMTP_FALLBACK_HOST: str | None = None
    SMTP_FALLBACK_PORT: int = 587
    SMTP_FALLBACK_USER: str | None = None
    SMTP_FALLBACK_PASSWORD: str | None = None
    SMTP_FALLBACK_FROM: str | None = None  # defaults to SMTP_FROM if unset
    SMTP_FALLBACK_SECURITY: str = "starttls"

    # --- Cloudinary (property media) --------------------------------------
    CLOUDINARY_CLOUD_NAME: str | None = None
    CLOUDINARY_API_KEY: str | None = None
    CLOUDINARY_API_SECRET: str | None = None
    CLOUDINARY_UPLOAD_FOLDER: str = "zent/properties"

    # --- Payment provider (bookings + payouts) -------------------------------
    PAYMENT_PROVIDER: str = "bachs"
    BACHS_API_KEY: str | None = None
    BACHS_WEBHOOK_SECRET: str | None = None
    # Normally inferred from the key prefix; override only for a proxy/test server.
    BACHS_BASE_URL: str | None = None
    # Agent receives this share; the remainder is retained in platform escrow/revenue.
    AGENT_REVENUE_PERCENT: int = 70
    # Added to the guest's charge; excluded from the base used for the 70/30 split.
    PROCESSING_FEE_PERCENT: int = 2
    PLATFORM_FEE_PERCENT: float = 30.0  # deprecated compatibility setting
    BOOKING_CREATE_RATE_LIMIT: str = "5/300"      # bookings per client IP
    BOOKING_LOOKUP_RATE_LIMIT: str = "10/300"
    BOOKING_PAYMENT_TIMEOUT_MINUTES: int = 30     # unpaid bookings auto-cancel after this

    # --- Messaging (Redis-backed) -------------------------------------------
    REDIS_URL: str | None = "redis://localhost:6379/0"
    MESSAGE_SEND_RATE_LIMIT: str = "30/60"
    CONVERSATION_CREATE_RATE_LIMIT: str = "10/300"

    # --- NIN verification (Ninja) — agent sign-up ---------------------------
    NINJA_SECRET_KEY: str | None = None
    # Inferred from the key prefix when unset; override only for a test proxy.
    NINJA_BASE_URL: str | None = None
    AGENT_REGISTER_RATE_LIMIT: str = "5/300"

    # --- Derived helpers -----------------------------------------------------
    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def allowed_oauth_redirect_hosts(self) -> set[str]:
        raw = self.ALLOWED_OAUTH_REDIRECT_HOSTS.split(",")
        return {h.strip().lower() for h in raw if h.strip()}

    @property
    def google_configured(self) -> bool:
        return bool(self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_SECRET)

    @property
    def cloudinary_configured(self) -> bool:
        return bool(
            self.CLOUDINARY_CLOUD_NAME
            and self.CLOUDINARY_API_KEY
            and self.CLOUDINARY_API_SECRET
        )

    @property
    def bachs_configured(self) -> bool:
        return bool(self.BACHS_API_KEY)

    @property
    def ninja_configured(self) -> bool:
        return bool(self.NINJA_SECRET_KEY)

    @property
    def smtp_fallback_configured(self) -> bool:
        return bool(
            self.SMTP_FALLBACK_HOST and self.SMTP_FALLBACK_USER and self.SMTP_FALLBACK_PASSWORD
        )

    @property
    def apple_configured(self) -> bool:
        return bool(
            self.APPLE_CLIENT_ID
            and self.APPLE_TEAM_ID
            and self.APPLE_KEY_ID
            and self.APPLE_PRIVATE_KEY
        )

    @model_validator(mode="after")
    def _guard_prod(self) -> Settings:
        if self.PAYMENT_PROVIDER not in {"bachs"}:
            raise ValueError("PAYMENT_PROVIDER must be 'bachs'")
        if not 0 <= self.AGENT_REVENUE_PERCENT <= 100:
            raise ValueError("AGENT_REVENUE_PERCENT must be between 0 and 100")
        if not 0 <= self.PROCESSING_FEE_PERCENT <= 100:
            raise ValueError("PROCESSING_FEE_PERCENT must be between 0 and 100")
        if self.PROD:
            if self.SECRET_KEY == _DEV_SECRET:
                raise ValueError("SECRET_KEY must be set to a strong value when PROD=true")
            if not self.SMTP_HOST:
                raise ValueError("SMTP_HOST is required when PROD=true")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
