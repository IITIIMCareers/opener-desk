"""All configuration comes from environment variables (see env.example)."""
import os

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


APP_NAME = os.getenv("APP_NAME") or "Cadre"
BASE_URL = (os.getenv("BASE_URL") or "http://localhost:8000").rstrip("/")

# Instagram API with Instagram Login (https://graph.instagram.com). Creators sign in with Instagram itself:
# no Facebook Login and no Facebook Page. Use the *Instagram app* ID and secret from the Meta dashboard
# (App Dashboard > Instagram > API setup with Instagram login > Business login settings).
IG_LOGIN_APP_ID = os.getenv("IG_LOGIN_APP_ID", "")
IG_LOGIN_APP_SECRET = os.getenv("IG_LOGIN_APP_SECRET", "")
IG_API_VERSION = os.getenv("IG_API_VERSION") or "v27.0"
# Must match one of the OAuth redirect URIs registered in the dashboard, character for character.
REDIRECT_URI = os.getenv("IG_REDIRECT_URI") or (BASE_URL + "/auth/instagram/callback")
LIVE = bool(IG_LOGIN_APP_ID and IG_LOGIN_APP_SECRET)

# Instagram access tokens are stored encrypted. Any long random string works (Render can generate one);
# changing it later makes stored tokens unreadable, so creators would have to reconnect.
TOKEN_ENCRYPTION_KEY = os.getenv("TOKEN_ENCRYPTION_KEY", "")

# Optional: lets the confirm step show the public name / followers / photo for a handle.
# Needs one of YOUR OWN professional accounts connected to the app.
IG_DISCOVERY_USER_ID = os.getenv("IG_DISCOVERY_USER_ID", "")
IG_DISCOVERY_TOKEN = os.getenv("IG_DISCOVERY_TOKEN", "")

ADMIN_KEY = os.getenv("ADMIN_KEY", "")
DEMO_MODE = _flag("DEMO_MODE")
DATABASE_PATH = os.getenv("DATABASE_PATH") or "data/cadre.db"

# Optional: lets creators upload Instagram screenshots and have the numbers read into the form for them to check.
# Without a key the upload box is hidden and creators type their numbers instead.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL") or "claude-haiku-4-5"

# --- Accounts (marketplace foundation) ---
# DATABASE_URL (Postgres) switches the account features on; without it they answer 503 and V Score keeps working.
APP_ENV = os.getenv("APP_ENV") or "development"
COOKIE_SECURE = BASE_URL.startswith("https://")
# "smtp"/provider backends are not built yet. "disabled" (default) makes sign-up refuse rather than create accounts
# nobody can verify; "console" prints links for local development only; "memory" is for tests.
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND") or "disabled"
CONSENT_VERSION = os.getenv("CONSENT_VERSION") or "draft-2026-12"
EXTRA_ORIGINS = [o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]

# SMTP works with any provider's SMTP login (many have free tiers). Used when EMAIL_BACKEND=smtp.
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT") or 587)
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
MAIL_FROM = os.getenv("MAIL_FROM", "")  # an address your SMTP account is allowed to send from

# HTTPS mail relay (works where outbound SMTP is blocked, e.g. Render's free plan). See tools/mail_relay.gs.
MAIL_WEBHOOK_URL = os.getenv("MAIL_WEBHOOK_URL", "")
MAIL_WEBHOOK_SECRET = os.getenv("MAIL_WEBHOOK_SECRET", "")

# One-time web setup of the FIRST admin (/app/setup). Choose 20+ random characters. The page only works while NO admin
# exists, so after the first admin is created this value does nothing and can be deleted.
ADMIN_SETUP_TOKEN = os.getenv("ADMIN_SETUP_TOKEN", "")

# --- Sign in with Google (creators and brands). Free: create an OAuth client in Google Cloud Console. ---
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI") or (BASE_URL + "/auth/google/callback")
# Email + password sign-up is OFF by default (Google sign-in replaces it). Existing accounts and admins can still use passwords.
PASSWORD_SIGNUP = _flag("PASSWORD_SIGNUP")
