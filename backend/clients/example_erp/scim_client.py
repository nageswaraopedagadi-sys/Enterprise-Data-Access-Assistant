"""
backend/clients/example_erp/scim_client.py
------------------------------------------
SCIM API for User and Group Master Data --  2026-07-28 via
the  working requests (Access Token, Users, and Groups, both
Upstream and Downstream tenant/site variants).

This is the identity backbone for the app's real login flow: given an
ERP User ID typed at login, this module resolves it to a real display
name and group memberships, replacing the old single static identity
(config.MY_IDENTITY_NAME/MY_IDENTITY_ID -- now removed).

Three confirmed quirks that make this module different from every other
one in this app:

1. Token endpoint takes ONLY the Basic Auth header -- no apikey header at
   all. Confirmed by ERP Support and by the  byte-for-byte
   Terminal test matching ERP's own example. TwoLeggedOAuthProfile
   (backend/core/auth.py) now tolerates a blank token_api_key for exactly
   this case.

2. Data calls need `accept: application/scim+json`, not the plain
   `application/json` every other module uses.

3. Data calls need an extra `x-network-id` header (tenant/site id) that no other
   module needs, and its value differs by realm side:
     - Upstream   (config.SCIM_UPSTREAM_NETWORK_ID,   "<network-id>-T")
     - Downstream (config.SCIM_DOWNSTREAM_NETWORK_ID, "<network-id>")
   Naming symmetry with this app's already-m constants
   (ERP_REALM="<realm>" for CW/SP/SR, PROC_REPORT_REALM="<realm>" for
   REQ/PO) suggests Upstream pairs with the Sourcing side and Downstream
   with the Procurement side -- but that's a hypothesis, not yet confirmed
   by a real lookup. login_lookup() tries Upstream first, then Downstream,
   and reports which one actually resolved the user so this can be
   confirmed or corrected once real logins happen.

Endpoint base confirmed 2026-07-28: https://erp.example.com/api/identity/v1/prod/scim/
-- note the extra /scim/ path segment.

No real Users/{id} or Groups response BODY has been seen yet (only the
request requests were confirmed) -- every extractor below is written
defensively (tries several candidate key names for display name / group
membership) and logs the full raw response shape either way, so the next
real login attempt + Logs panel can confirm or correct the field names,
same discipline as every other module in this app when it was first
wired up.
"""
import logging
import urllib.parse
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, friendly_status_message

logger = logging.getLogger("edaa")

SCIM_BASE_URL = "https://erp.example.com/api/identity/v1/prod/scim"
SCIM_USER_URL = SCIM_BASE_URL + "/Users/{user_id}"
SCIM_USERS_LIST_URL = SCIM_BASE_URL + "/Users"
SCIM_GROUPS_LIST_URL = SCIM_BASE_URL + "/Groups"
SCIM_GROUP_DETAIL_URL = SCIM_BASE_URL + "/Groups/{group_name}"

# anId label -> value, tried in this order at login. Kept as a list (not a
# dict) so the try-Upstream-then-Downstream order is explicit and stable.
NETWORK_ID_CANDIDATES = [
    ("upstream", config.SCIM_UPSTREAM_NETWORK_ID),
    ("downstream", config.SCIM_DOWNSTREAM_NETWORK_ID),
]

_scim_profiles: dict[str, TwoLeggedOAuthProfile] = {}


def get_scim_profile(anid: str) -> TwoLeggedOAuthProfile:
    """One profile per anId, cached -- each anId is really a different
    logical endpoint (different tenant/site), so each gets its own token
    cache rather than sharing one profile object across both."""
    if anid not in _scim_profiles:
        _scim_profiles[anid] = TwoLeggedOAuthProfile(
            name=f"example_erp:scim:{anid}",
            token_url=config.SCIM_TOKEN_URL,
            token_api_key=config.SCIM_TOKEN_API_KEY,  # deliberately blank -- see module docstring
            client_id=config.SCIM_CLIENT_ID,
            client_secret=config.SCIM_CLIENT_SECRET,
            data_api_key=config.SCIM_API_KEY,
            extra_headers={"accept": "application/scim+json", "x-network-id": anid},
        )
    return _scim_profiles[anid]


def credentials_configured() -> bool:
    return bool(config.SCIM_CLIENT_ID and config.SCIM_CLIENT_SECRET and config.SCIM_API_KEY
                and (config.SCIM_UPSTREAM_NETWORK_ID or config.SCIM_DOWNSTREAM_NETWORK_ID))


def _extract_display_name(user_record: dict, fallback_id: str) -> str:
    """SCIM's standard shape uses displayName, but this app hasn't seen a
    real response yet -- try the common candidates and fall back to the
    user id itself rather than crashing on an unfamiliar shape."""
    for key in ("displayName", "DisplayName", "name", "Name", "fullName", "userName", "UserName"):
        val = user_record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            # SCIM's core schema nests a "formatted" name under "name": {"formatted": "..."}
            nested = val.get("formatted") or val.get("givenName")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return fallback_id


def _extract_group_names(user_record: dict) -> list:
    """SCIM's core schema often puts group membership under "groups": [{
    "value": ..., "display": "..."}], but this hasn't been confirmed
    against a real response from this API yet -- try the common shapes,
    log whatever's actually there, and return whatever names can be
    pulled out (possibly none)."""
    names = []
    for key in ("groups", "Groups", "memberOf", "MemberOf"):
        val = user_record.get(key)
        if isinstance(val, list):
            for entry in val:
                if isinstance(entry, dict):
                    name = entry.get("display") or entry.get("displayName") or entry.get("value")
                    if name:
                        names.append(str(name))
                elif isinstance(entry, str):
                    names.append(entry)
            if names:
                break
    return names


def login_lookup(user_id: str) -> dict:
    """Tries Upstream then Downstream anId to resolve a typed ERP User
    ID into a real identity. Returns:
      {"status": "ok", "user_id": ..., "display_name": ..., "groups": [...],
       "anid_label": "upstream"|"downstream", "raw": {...}}
      {"status": "not_found", "message": ...}
      {"status": "error", "message": ...}
    """
    if not credentials_configured():
        return {"status": "error", "message": "SCIM credentials aren't configured yet (EDAA_SCIM_* in .env)."}

    user_id = (user_id or "").strip()
    if not user_id:
        return {"status": "error", "message": "Enter an ERP User ID."}

    last_error = None
    for label, anid in NETWORK_ID_CANDIDATES:
        if not anid:
            continue
        profile = get_scim_profile(anid)
        url = SCIM_USER_URL.format(user_id=user_id)
        result = authenticated_get(url, {}, profile)
        if result["status"] != "ok":
            last_error = result.get("message", "Something went wrong.")
            logger.warning(f"[example_erp:scim:{anid}] Lookup for user {user_id} failed: {last_error}")
            continue

        resp = result["response"]
        if resp.status_code == 404:
            logger.info(f"[example_erp:scim:{label}/{anid}] User {user_id} not found on this anId, trying next if any.")
            continue
        if resp.status_code != 200:
            last_error = friendly_status_message(resp.status_code)
            logger.warning(f"[example_erp:scim:{label}/{anid}] Unexpected status {resp.status_code} for user {user_id}.")
            continue

        try:
            data = resp.json()
        except ValueError:
            last_error = "ERP returned a response that wasn't valid JSON."
            logger.error(f"[example_erp:scim:{label}/{anid}] Non-JSON response for user {user_id}: {resp.text[:500]}")
            continue

        logger.info(f"[example_erp:scim:{label}/{anid}] Raw user record for {user_id} -- top-level keys: "
                    f"{sorted(data.keys()) if isinstance(data, dict) else type(data)}")

        if not isinstance(data, dict) or not data:
            logger.info(f"[example_erp:scim:{label}/{anid}] Empty/unexpected body for user {user_id}, trying next if any.")
            continue

        display_name = _extract_display_name(data, user_id)
        groups = _extract_group_names(data)
        logger.info(f"[example_erp:scim:{label}/{anid}] Resolved user {user_id} -> display_name={display_name!r}, "
                    f"groups={groups}")
        return {
            "status": "ok", "user_id": user_id, "display_name": display_name,
            "groups": groups, "anid_label": label, "raw": data,
        }

    if last_error:
        return {"status": "error", "message": last_error}
    return {"status": "not_found", "message": f"No user found with ID {user_id} on either tenant."}


def get_group(group_name: str, anid_label: str = "upstream") -> dict:
    """Fetches a single group's detail (e.g. member list) -- used for any
    future role-based access-control work. anid_label picks which of the
    two confirmed anIds to query against."""
    anid = config.SCIM_UPSTREAM_NETWORK_ID if anid_label == "upstream" else config.SCIM_DOWNSTREAM_NETWORK_ID
    if not anid:
        return {"status": "error", "message": f"No {anid_label} anId is configured."}
    profile = get_scim_profile(anid)
    url = SCIM_GROUP_DETAIL_URL.format(group_name=urllib.parse.quote(group_name, safe=""))
    result = authenticated_get(url, {}, profile)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No group named {group_name!r} found."}
    if resp.status_code != 200:
        return {"status": "error", "message": friendly_status_message(resp.status_code)}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "error", "message": "ERP returned a response that wasn't valid JSON."}
    logger.info(f"[example_erp:scim:{anid}] Raw group record for {group_name!r} -- top-level keys: "
                f"{sorted(data.keys()) if isinstance(data, dict) else type(data)}")
    return {"status": "ok", "data": data}
