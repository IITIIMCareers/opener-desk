"""Command line tool for admin accounts (admins are never created through the web API).

  python -m auth.cli create-admin you@company.com

Asks for a password (not echoed), then shows a two-step verification secret and only finishes once you
type a valid code from your authenticator app. Needs DATABASE_URL and TOKEN_ENCRYPTION_KEY.
"""
import getpass
import sys

import secrets_box
import settings
from auth import passwords, totp
from core import pg


def create_admin(email_raw: str) -> None:
    email = passwords.clean_email(email_raw)
    if not pg.configured() or not secrets_box.ready():
        sys.exit("Set DATABASE_URL and TOKEN_ENCRYPTION_KEY first.")
    pw = getpass.getpass("Password (10+ characters): ")
    if pw != getpass.getpass("Repeat password: "):
        sys.exit("Passwords did not match.")
    passwords.check_policy(pw, email)
    secret = totp.new_secret()
    print("\nAdd this to your authenticator app:\n  ", totp.uri(secret, email, settings.APP_NAME), "\n  secret:", secret)
    if not totp.verify(secret, input("Enter the 6-digit code it shows: ")):
        sys.exit("Code did not match. Nothing was created.")
    with pg.conn() as c:
        c.execute("INSERT INTO users (email, password_hash, role, status, email_verified_at, mfa_secret_enc, mfa_enabled_at) "
                  "VALUES (%s,%s,'admin','active',now(),%s,now())", (email, passwords.hash_password(pw), secrets_box.seal(secret)))
    print("Admin created.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "create-admin":
        create_admin(sys.argv[2])
    else:
        sys.exit(__doc__)
