"""All configuration comes from environment variables (see env.example)."""
import os

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


APP_NAME = os.getenv("APP_NAME") or "Cadre"
BASE_URL = (os.getenv("BASE_URL") or "http://localhost:8000").rstrip("/")

# Instagram API with Instagram Login (Meta app dashboard > Instagram > API setup with Instagram login)
# Newer Meta apps use "Unified login" (Facebook Login for Business). Use the main App ID/secret from
# App settings > Basic. IG_APP_ID / IG_APP_SECRET are still accepted as older names.
IG_APP_ID = os.getenv("FB_APP_ID") or os.getenv("IG_APP_ID", "")
IG_APP_SECRET = os.getenv("FB_APP_SECRET") or os.getenv("IG_APP_SECRET", "")
FB_CONFIG_ID = os.getenv("FB_CONFIG_ID", "")
IG_API_VERSION = os.getenv("IG_API_VERSION") or "v25.0"
REDIRECT_URI = BASE_URL + "/auth/instagram/callback"
FB_LIVE = bool(IG_APP_ID and IG_APP_SECRET)

# Preferred: Instagram API with Instagram Login. Creators sign in with Instagram itself, so no Facebook Page is
# needed. Use the *Instagram app* ID and secret (Meta dashboard > Instagram > API setup with Instagram login).
IG_LOGIN_APP_ID = os.getenv("IG_LOGIN_APP_ID", "")
IG_LOGIN_APP_SECRET = os.getenv("IG_LOGIN_APP_SECRET", "")
IG_LOGIN = bool(IG_LOGIN_APP_ID and IG_LOGIN_APP_SECRET)

LIVE = IG_LOGIN or FB_LIVE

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
