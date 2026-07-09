import os
from dotenv import load_dotenv

load_dotenv()

SECRET_KEY   = os.getenv("SECRET_KEY", "dev-secret-key")
SMTP_HOST    = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT    = int(os.getenv("SMTP_PORT", 587))
SMTP_USER    = os.getenv("SMTP_USER", "")
SMTP_PASS    = os.getenv("SMTP_PASS", "")
SMTP_FROM    = os.getenv("SMTP_FROM", "noreply@househarmony.app")
UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "uploads")
MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB max foto
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
DATABASE     = os.path.join(os.path.dirname(__file__), "house_harmony.db")
APP_URL      = os.getenv("APP_URL", "http://localhost:5000")
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Europe/Bucharest")

VAPID_PUBLIC_KEY  = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT     = os.getenv("VAPID_SUBJECT", "mailto:admin@househarmony.app")
