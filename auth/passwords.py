import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from core.errors import ApiError

_ph = PasswordHasher()  # argon2id with the library's current defaults
_DUMMY = _ph.hash("not-a-real-password-timing-equaliser")
_COMMON = {"password", "password1", "passw0rd", "qwerty123", "1234567890", "iloveyou123", "letmein123", "admin12345"}


def check_policy(password: str, email: str = "") -> None:
    if not (10 <= len(password) <= 128):
        raise ApiError("weak_password", "Use a password between 10 and 128 characters.", 422)
    low = password.lower()
    local = email.split("@")[0].lower() if email else ""
    if low in _COMMON or (len(local) >= 4 and local in low) or len(set(password)) < 5:
        raise ApiError("weak_password", "That password is too easy to guess. Try a longer, less predictable one.", 422)


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify(hashed: str | None, password: str) -> bool:
    """Always does one hash verification, so unknown accounts take as long as known ones."""
    try:
        return _ph.verify(hashed or _DUMMY, password) and hashed is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(hashed: str) -> bool:
    return _ph.check_needs_rehash(hashed)


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def clean_email(raw: str) -> str:
    e = (raw or "").strip().lower()
    if len(e) > 254 or not EMAIL_RE.match(e):
        raise ApiError("bad_email", "Enter a valid email address.", 422)
    return e
