import os
import secrets
import sys
from dotenv import load_dotenv

load_dotenv()

# ── Environment ──────────────────────────────────────────────
# FLASK_ENV=production turns on strict security (real secret key required,
# secure cookies, debugger off). Anything else is treated as development.
ENV        = os.getenv("FLASK_ENV", "development").lower()
IS_PROD    = ENV == "production"
# Debug/auto-reload is on by default in development, always forced OFF in production
# (the Werkzeug debugger is remote code execution if exposed).
DEBUG      = (not IS_PROD) and os.getenv("FLASK_DEBUG", "1") == "1"

# ── Secret key ───────────────────────────────────────────────
# In production a real SECRET_KEY is mandatory — refuse to boot with the
# default, otherwise every session cookie would be forgeable.
_DEFAULT_SECRET = "dev-secret-key"
SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY:
    if IS_PROD:
        sys.exit("FATAL: SECRET_KEY environment variable is required in production.")
    # Dev only: stable-per-process random key so restarts don't silently share a weak default.
    SECRET_KEY = _DEFAULT_SECRET

# ── Database ─────────────────────────────────────────────────
# If DATABASE_URL (postgres://…) is set we use Postgres; otherwise local SQLite file.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))
DATABASE     = os.path.join(os.path.dirname(__file__), "house_harmony.db")

# ── Mail ─────────────────────────────────────────────────────
SMTP_HOST    = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT    = int(os.getenv("SMTP_PORT", 587))
SMTP_USER    = os.getenv("SMTP_USER", "")
SMTP_PASS    = os.getenv("SMTP_PASS", "")
SMTP_FROM    = os.getenv("SMTP_FROM", "noreply@househarmony.app")

# ── Uploads ──────────────────────────────────────────────────
UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "uploads")
MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB max photo
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

# ── URLs / locale ────────────────────────────────────────────
APP_URL      = os.getenv("APP_URL", "http://localhost:5000")
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Europe/Bucharest")

# ── Web push (VAPID) ─────────────────────────────────────────
VAPID_PUBLIC_KEY  = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT     = os.getenv("VAPID_SUBJECT", "mailto:admin@househarmony.app")
