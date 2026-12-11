"""Application configuration.

Values are read from environment variables (optionally via a .env file) so that
secrets never live in source control. See .env.example for the full list.
"""
import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


class Config:
    # development | production. Production refuses weak secrets and insecure cookies at start-up.
    APP_ENV = os.environ.get("APP_ENV", "development")
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
    # Number of reverse proxies (nginx, a load balancer) in front of the app. Needed so the
    # client IP used for rate limiting and login records is the visitor's, not the proxy's.
    TRUST_PROXY_HOPS = int(os.environ.get("TRUST_PROXY_HOPS", "0"))
    RATE_LIMITS_ENABLED = _bool("RATE_LIMITS_ENABLED", True)
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-insecure-change-me")
    DATABASE = os.environ.get("DATABASE_PATH", str(BASE_DIR / "instance" / "sumanai.sqlite3"))
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", str(BASE_DIR / "instance" / "uploads"))
    VIDEO_MAX_MB = int(os.environ.get("VIDEO_MAX_MB", "500"))    # self-hosted lesson videos & recordings
    MAX_CONTENT_LENGTH = max(int(os.environ.get("MAX_UPLOAD_MB", "50")), VIDEO_MAX_MB) * 1024 * 1024
    ALLOWED_UPLOAD_EXTENSIONS = {"pdf", "zip", "py", "ipynb", "pptx", "docx", "csv", "txt", "md", "mp4"}

    SITE_NAME = "SumanAI Academy"
    # Public base URL, used to build links in emails sent from background jobs.
    SITE_URL = os.environ.get("SITE_URL", "http://127.0.0.1:5000")
    INSTRUCTOR_NAME = "Suman Karki"
    SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "hello@sumanai.academy")
    DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "Europe/London")
    CURRENCY = os.environ.get("CURRENCY", "GBP")

    # Payments: "test" (built-in sandbox, no real money) or "stripe".
    PAYMENT_GATEWAY = os.environ.get("PAYMENT_GATEWAY", "test")
    STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
    STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    # PayPal (Orders v2). Enable with PAYMENT_GATEWAY=paypal or e.g. "stripe,paypal".
    PAYPAL_CLIENT_ID = os.environ.get("PAYPAL_CLIENT_ID", "")
    PAYPAL_CLIENT_SECRET = os.environ.get("PAYPAL_CLIENT_SECRET", "")
    PAYPAL_MODE = os.environ.get("PAYPAL_MODE", "sandbox")  # sandbox | live

    # Zoom Server-to-Server OAuth (optional; without it, paste links by hand).
    ZOOM_ACCOUNT_ID = os.environ.get("ZOOM_ACCOUNT_ID", "")
    ZOOM_CLIENT_ID = os.environ.get("ZOOM_CLIENT_ID", "")
    ZOOM_CLIENT_SECRET = os.environ.get("ZOOM_CLIENT_SECRET", "")
    ZOOM_HOST_USER = os.environ.get("ZOOM_HOST_USER", "me")
    ZOOM_CLIENT = None  # tests inject a fake client here

    # Outgoing email via SMTP (e.g. SendGrid, Amazon SES, Mailgun SMTP relays).
    # Without MAIL_SERVER, emails stay in the admin Email log and are not delivered.
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_USE_TLS = _bool("MAIL_USE_TLS", True)
    MAIL_FROM = os.environ.get("MAIL_FROM", "SumanAI Academy <hello@sumanai.academy>")

    # Affiliate programme (Phase 4).
    AFFILIATE_DEFAULT_PERCENT = int(os.environ.get("AFFILIATE_DEFAULT_PERCENT", "20"))
    AFFILIATE_COOKIE_DAYS = int(os.environ.get("AFFILIATE_COOKIE_DAYS", "30"))
    AFFILIATE_HOLD_DAYS = int(os.environ.get("AFFILIATE_HOLD_DAYS", "14"))  # refund window before commission is approved

    # Email marketing (Phase 4). Mailchimp audience sync is optional; blank = off.
    MAILCHIMP_API_KEY = os.environ.get("MAILCHIMP_API_KEY", "")          # ends in -usNN (data centre)
    MAILCHIMP_AUDIENCE_ID = os.environ.get("MAILCHIMP_AUDIENCE_ID", "")
    MAILCHIMP_CLIENT = None  # tests inject a fake client here
    # CRM / automation webhook (Zapier, HubSpot, Make…). Events are signed with the secret.
    CRM_WEBHOOK_URL = os.environ.get("CRM_WEBHOOK_URL", "")
    CRM_WEBHOOK_SECRET = os.environ.get("CRM_WEBHOOK_SECRET", "")
    CRM_POST = None  # tests inject a fake sender here
    # Abandoned-checkout reminder: hours after an unfinished checkout (opted-in students only).
    CART_REMINDER_HOURS = int(os.environ.get("CART_REMINDER_HOURS", "3"))

    # How many minutes before a live class the "Join Live Class" button unlocks.
    JOIN_WINDOW_MINUTES = int(os.environ.get("JOIN_WINDOW_MINUTES", "15"))
    PASSWORD_RESET_MAX_AGE = 60 * 60  # seconds

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = timedelta(days=int(os.environ.get("SESSION_DAYS", "14")))
    TESTING = False


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    PAYMENT_GATEWAY = "test"
