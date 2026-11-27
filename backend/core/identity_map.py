"""
backend/core/identity_map.py
--------------------------------
Bridges an SSO-verified identity (email, from backend/core/sso_auth.py) to
a real ERP User ID. Written 2026-07-31 alongside the rest of the
on-hold login logic.

Why this exists as its own small file rather than folding into sso_auth.py
or scim_client.py: SSO tells us WHO the person is (a verified email), but
that's a different system's identity than the ERP's own User ID -- there's
no confirmed automatic way to derive one from the other yet. the ERP's own
SCIM API (backend/clients/example_erp/scim_client.py) only confirmed a
lookup BY User ID (GET .../scim/Users/{id}), not a search by email --
using an unconfirmed $filter=email eq '...' query against it would be
building blind, against this project's own established discipline of
never guessing at an unconfirmed endpoint shape.

So until that automatic mapping is confirmed (either ERP SCIM supports
searching by email, or ERP Cloud Identity Services' own user sync data
exposes the ERP User ID directly), this is a small manually-maintained
JSON file (backend/data/sso_identity_map.json): email -> {ERP_user_id,
display_name override}. Whoever administers logins adds one line per
person. Not glamorous, but honest about what's actually confirmed to work
today, and trivial to replace with a real lookup later without touching
anything that calls resolve().
"""
import json
import os
import threading

_LOCK = threading.Lock()
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_STORE_PATH = os.path.join(_DATA_DIR, "sso_identity_map.json")


def _load() -> dict:
    if not os.path.exists(_STORE_PATH):
        return {}
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def resolve(email: str) -> dict:
    """Returns {"ERP_user_id": ..., "display_name": ...} if a mapping
    exists for this email, else {} (empty, not an error -- the caller
    decides how to handle an SSO login with no known ERP mapping yet,
    e.g. showing a "your account isn't linked to ERP yet" message
    rather than silently guessing)."""
    if not email:
        return {}
    with _LOCK:
        data = _load()
    return data.get(email.strip().lower(), {})
