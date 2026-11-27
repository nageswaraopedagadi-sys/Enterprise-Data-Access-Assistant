"""
backend/core/sso_auth.py
---------------------------
Generic OpenID Connect (Authorization Code flow) client for real human
login -- deliberately provider-agnostic. Written 2026-07-31 to sit ready
but INERT until config.AUTH_MODE is switched to "sso" (see config.py's
"Real login (on hold)" section for why and how).

Why generic rather than tied to one provider: this app is deployed
separately per client (one .env per install), and different clients use
different identity providers in production -- ERP Cloud Identity Services
(IAS), Okta, Ping, Azure AD, whatever that client's IT already runs.
Every one of those speaks standard OpenID Connect, so one implementation
here covers all of them -- only the three SSO_* values in config.py
(issuer, client id, client secret) change per deployment, never this code.

Design choice worth flagging: this validates the logged-in person by
calling the IdP's own UserInfo endpoint with the access token we just
received (a server-to-server call, authenticated by the bearer token,
answered by the IdP itself over TLS) rather than manually decoding and
verifying the id_token's JWT signature ourselves. That's a legitimate,
commonly used simplification for a confidential (server-side) client like
this one -- the code exchange itself already happens server-to-server
using the client secret, so the UserInfo call is equally trustworthy
without needing a JWT/JWKS library as an extra dependency. If a
deployment later wants defense-in-depth (verifying the id_token's
signature directly too), that would be an addition here, not a rewrite.

Nothing in this file has been tested against a real IdP yet -- there's no
confirmed tenant to point it at as of 2026-07-31. It's built strictly to
the OpenID Connect Discovery + Authorization Code Flow standard
(https://openid.net/specs/openid-connect-discovery-1_0.html and
https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowAuth), so it
should work unmodified once real SSO_* values exist -- but treat the first
real login attempt with the same "confirm via Logs panel" discipline used
for every other integration in this app, since no real IdP response shape
has been seen yet.
"""
import logging
import secrets
import time
import urllib.parse
import requests
from backend import config

logger = logging.getLogger("edaa")

_discovery_cache = {"doc": None, "fetched_at": 0}
_DISCOVERY_CACHE_SECONDS = 3600  # re-fetch at most once an hour


def is_sso_configured() -> bool:
    return bool(config.SSO_ISSUER and config.SSO_CLIENT_ID and config.SSO_CLIENT_SECRET)


def _discovery_document() -> dict:
    """Fetches and caches {issuer}/.well-known/openid-configuration. Every
    standards-compliant OIDC provider (IAS, Okta, Ping, Azure AD, ...)
    serves this, which is exactly why nothing provider-specific needs to
    live in this file."""
    now = time.monotonic()
    if _discovery_cache["doc"] and (now - _discovery_cache["fetched_at"]) < _DISCOVERY_CACHE_SECONDS:
        return _discovery_cache["doc"]

    issuer = config.SSO_ISSUER.rstrip("/")
    url = f"{issuer}/.well-known/openid-configuration"
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    doc = resp.json()
    logger.info(f"[sso_auth] Fetched OIDC discovery document from {url} -- top-level keys: {sorted(doc.keys())}")
    _discovery_cache["doc"] = doc
    _discovery_cache["fetched_at"] = now
    return doc


def build_authorization_url(state: str) -> str:
    """state should be a random value the caller has already stored on the
    session, so the callback can confirm this response corresponds to a
    request WE actually made (CSRF protection for the redirect flow)."""
    doc = _discovery_document()
    params = {
        "response_type": "code",
        "client_id": config.SSO_CLIENT_ID,
        "redirect_uri": config.SSO_REDIRECT_URI,
        "scope": "openid profile email",
        "state": state,
    }
    return doc["authorization_endpoint"] + "?" + urllib.parse.urlencode(params)


def new_state() -> str:
    return secrets.token_urlsafe(24)


def exchange_code_for_identity(code: str) -> dict:
    """Exchanges an authorization code for tokens, then calls the UserInfo
    endpoint to get the person's verified claims. Returns:
      {"status": "ok", "email": ..., "display_name": ..., "subject": ...,
       "raw": {...}}
      {"status": "error", "message": ...}
    No real IdP has confirmed this shape yet -- see module docstring."""
    if not is_sso_configured():
        return {"status": "error", "message": "SSO isn't configured yet (EDAA_SSO_* in .env)."}

    try:
        doc = _discovery_document()
    except requests.RequestException as e:
        logger.error(f"[sso_auth] Could not fetch OIDC discovery document: {e}")
        return {"status": "error", "message": f"Could not reach the identity provider: {e}"}

    token_resp = requests.post(
        doc["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": config.SSO_REDIRECT_URI,
            "client_id": config.SSO_CLIENT_ID,
            "client_secret": config.SSO_CLIENT_SECRET,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
    if token_resp.status_code != 200:
        logger.warning(f"[sso_auth] Token exchange failed: {token_resp.status_code} {token_resp.text[:500]}")
        return {"status": "error", "message": "The identity provider rejected the login attempt."}

    token_data = token_resp.json()
    access_token = token_data.get("access_token")
    if not access_token:
        logger.error(f"[sso_auth] Token response had no access_token -- keys: {sorted(token_data.keys())}")
        return {"status": "error", "message": "The identity provider's response didn't include an access token."}

    userinfo_resp = requests.get(
        doc["userinfo_endpoint"],
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15,
    )
    if userinfo_resp.status_code != 200:
        logger.warning(f"[sso_auth] UserInfo call failed: {userinfo_resp.status_code} {userinfo_resp.text[:500]}")
        return {"status": "error", "message": "Could not retrieve your identity from the identity provider."}

    claims = userinfo_resp.json()
    logger.info(f"[sso_auth] Raw UserInfo claims -- top-level keys: {sorted(claims.keys())}")

    email = claims.get("email") or claims.get("preferred_username") or claims.get("upn")
    display_name = claims.get("name") or claims.get("given_name") or email or claims.get("sub")
    subject = claims.get("sub")

    return {
        "status": "ok", "email": email, "display_name": display_name,
        "subject": subject, "raw": claims,
    }
