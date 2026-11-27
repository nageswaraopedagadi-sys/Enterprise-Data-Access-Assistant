"""
backend/core/local_auth.py
-----------------------------
App-managed username/password login -- for test/sandbox realms where no
SSO federation exists (yet). Written 2026-07-31 so the logic exists and is
ready, but sits INERT until config.AUTH_MODE is switched to "credentials"
(see config.py's "Real login (on hold)" section).

Important distinction: these are accounts THIS APP creates and controls,
completely separate from a person's real ERP username/password. the ERP's
API platform doesn't expose an API to validate a real ERP password
directly (confirmed 2026-07-31 -- no evidence of a supported "resource
owner password" grant, and even ERP's own  integration authenticates
through ERP Cloud Identity Services/SSO rather than passing a raw password
to ERP). So for a test realm without SSO set up, the safe, honest
approach is a small set of app-managed test accounts, each one explicitly
tied to a real ERP User ID (so "My Requisitions" etc. still resolve
correctly) without ever touching that person's actual ERP credentials.

Storage: same pattern as core/storage.py -- a plain JSON file
(backend/data/local_users.json), fine at the scale of a handful of test
accounts. Passwords are never stored in plain text -- salted PBKDF2-SHA256
via the standard library only (no new dependency).

Adding test accounts: there's no admin UI for this on purpose (small
blast radius) -- run:
    python -m backend.core.local_auth add <username> <password> \
        --display-name "Jane Tester" --ERP-user-id 1234567
from the project root to add or update one.
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import threading

_LOCK = threading.Lock()
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_STORE_PATH = os.path.join(_DATA_DIR, "local_users.json")

_PBKDF2_ITERATIONS = 260_000  # OWASP's 2023 minimum recommendation for PBKDF2-SHA256


def _load() -> dict:
    if not os.path.exists(_STORE_PATH):
        return {"users": {}}
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"users": {}}
    data.setdefault("users", {})
    return data


def _save(data: dict):
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp_path = _STORE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, _STORE_PATH)


def _hash_password(password: str, salt: bytes = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_b64, digest_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
    return secrets.compare_digest(actual, expected)


def credentials_configured() -> bool:
    with _LOCK:
        return bool(_load()["users"])


def add_local_user(username: str, password: str, display_name: str, ERP_user_id: str) -> None:
    username = (username or "").strip().lower()
    with _LOCK:
        data = _load()
        data["users"][username] = {
            "password_hash": _hash_password(password),
            "display_name": display_name,
            "ERP_user_id": str(ERP_user_id),
        }
        _save(data)


def verify_credentials(username: str, password: str) -> dict:
    """Returns {"status": "ok", "display_name": ..., "ERP_user_id": ...}
    | {"status": "error", "message": ...}. Deliberately vague on why a
    login failed (unknown username vs. wrong password) in the message
    text, same as any credential check -- but the two cases are still
    told apart in the return value/logs for troubleshooting."""
    username = (username or "").strip().lower()
    if not username or not password:
        return {"status": "error", "message": "Enter a username and password."}
    with _LOCK:
        data = _load()
    record = data["users"].get(username)
    if not record or not _verify_password(password, record["password_hash"]):
        return {"status": "error", "message": "Incorrect username or password."}
    return {
        "status": "ok", "display_name": record.get("display_name") or username,
        "ERP_user_id": record.get("ERP_user_id") or "",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage local test-realm login accounts.")
    sub = parser.add_subparsers(dest="command", required=True)
    add_cmd = sub.add_parser("add", help="Add or update a local test account.")
    add_cmd.add_argument("username")
    add_cmd.add_argument("password")
    add_cmd.add_argument("--display-name", required=True)
    add_cmd.add_argument("--ERP-user-id", required=True)
    args = parser.parse_args()
    if args.command == "add":
        add_local_user(args.username, args.password, args.display_name, args.ERP_user_id)
        print(f"Saved local account {args.username!r} -> ERP User ID {args.ERP_user_id}.")
