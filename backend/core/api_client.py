"""
backend/core/api_client.py
-----------------------------
Generic authenticated GET with retry-on-401 (fresh token) and retry-on-429
(brief backoff), reused across every ERP product's client in this app.
Fresh implementation for the independent web application.
"""
import time
import logging
import requests

logger = logging.getLogger("edaa")


def friendly_status_message(status_code: int) -> str:
    if status_code == 404:
        return "No matching record found."
    if status_code == 429:
        return "ERP is temporarily limiting requests. Try again shortly."
    if status_code in (401, 403):
        return "ERP rejected the request even after refreshing credentials -- check API access."
    return f"ERP returned an unexpected error ({status_code})."


def _log_rate_limit_headers(name: str, resp) -> None:
    """Diagnostic only (added for the paper's Retry-After question): log any
    retry/rate-limit response headers on a 429 so we can tell whether the
    platform sends Retry-After. Look for 'RATE-LIMIT-HEADERS' in the log."""
    try:
        hits = {k: v for k, v in resp.headers.items()
                if any(t in k.lower() for t in ("retry", "ratelimit", "rate-limit", "limit", "remaining", "reset"))}
        logger.warning(f"[{name}] RATE-LIMIT-HEADERS on 429: {hits if hits else 'none present'} "
                        f"(all header names: {sorted(resp.headers.keys())})")
    except Exception:
        pass


def authenticated_get(url: str, params: dict, auth_profile, timeout: int = 30) -> dict:
    """Returns {"status": "ok", "response": requests.Response} or
    {"status": "error", "message": ...}."""
    try:
        token = auth_profile.get_token()
    except Exception as e:
        logger.error(f"[{auth_profile.name}] Could not obtain access token: {e}")
        return {"status": "error", "message": f"Could not obtain access token: {e}"}

    def _call(tok):
        return requests.get(url, params=params, headers=auth_profile.data_headers(tok), timeout=timeout)

    try:
        resp = _call(token)
    except requests.RequestException as e:
        logger.error(f"[{auth_profile.name}] Network error: {e}")
        return {"status": "error", "message": f"Network error reaching ERP: {e}"}

    if resp.status_code in (401, 403):
        logger.info(f"[{auth_profile.name}] Got {resp.status_code} -- refreshing token and retrying once.")
        try:
            token = auth_profile.get_token(force_refresh=True)
            resp = _call(token)
        except requests.RequestException as e:
            return {"status": "error", "message": f"Network error on retry: {e}"}

    # of back-to-back requests across modules (example_erp:proc_report hit a
    # 429 twice in a row while testing Purchase Orders + Requisitions
    # together) -- the previous single 3s retry-once meant the caller saw
    # a hard failure whenever the ERP's rate limit window outlasted 3
    # seconds, requiring the user to notice and manually retry. Now retries
    # up to 3 times with increasing backoff (3s/6s/12s, ~21s worst case)
    # before giving up -- self-heals through short rate-limit windows
    # without the user ever seeing an error, at the cost of a slower
    # response on the rare occasion ERP is actually rate-limiting.
    RETRY_BACKOFFS = (3, 6, 12)
    attempt = 0
    while resp.status_code == 429 and attempt < len(RETRY_BACKOFFS):
        wait = RETRY_BACKOFFS[attempt]
        logger.warning(f"[{auth_profile.name}] Rate-limited (429) -- waiting {wait}s and retrying "
                        f"(attempt {attempt + 1}/{len(RETRY_BACKOFFS)}).")
        _log_rate_limit_headers(auth_profile.name, resp)
        time.sleep(wait)
        try:
            resp = _call(token)
        except requests.RequestException as e:
            return {"status": "error", "message": f"Network error on retry: {e}"}
        attempt += 1

    if resp.status_code == 429:
        logger.error(f"[{auth_profile.name}] Still rate-limited (429) after {len(RETRY_BACKOFFS)} retries "
                      f"-- giving up and surfacing the error.")
        _log_rate_limit_headers(auth_profile.name, resp)

    return {"status": "ok", "response": resp}


def authenticated_post(url: str, params: dict, json_body: dict, auth_profile, timeout: int = 30) -> dict:
    """POST variant of authenticated_get -- same 401-refresh-and-retry-once and
    429 backoff-retry behavior. Added 2026-08-16 for the Operational Reporting
    API for Procurement's async Job Submission API (POST /jobs), which is the
    only endpoint in this app that needs a JSON request body."""
    try:
        token = auth_profile.get_token()
    except Exception as e:
        logger.error(f"[{auth_profile.name}] Could not obtain access token: {e}")
        return {"status": "error", "message": f"Could not obtain access token: {e}"}

    def _call(tok):
        return requests.post(url, params=params, json=json_body, headers=auth_profile.data_headers(tok), timeout=timeout)

    try:
        resp = _call(token)
    except requests.RequestException as e:
        logger.error(f"[{auth_profile.name}] Network error: {e}")
        return {"status": "error", "message": f"Network error reaching ERP: {e}"}

    if resp.status_code in (401, 403):
        logger.info(f"[{auth_profile.name}] Got {resp.status_code} on POST -- refreshing token and retrying once.")
        try:
            token = auth_profile.get_token(force_refresh=True)
            resp = _call(token)
        except requests.RequestException as e:
            return {"status": "error", "message": f"Network error on retry: {e}"}

    RETRY_BACKOFFS = (3, 6, 12)
    attempt = 0
    while resp.status_code == 429 and attempt < len(RETRY_BACKOFFS):
        wait = RETRY_BACKOFFS[attempt]
        logger.warning(f"[{auth_profile.name}] Rate-limited (429) on POST -- waiting {wait}s and retrying "
                        f"(attempt {attempt + 1}/{len(RETRY_BACKOFFS)}).")
        _log_rate_limit_headers(auth_profile.name, resp)
        time.sleep(wait)
        try:
            resp = _call(token)
        except requests.RequestException as e:
            return {"status": "error", "message": f"Network error on retry: {e}"}
        attempt += 1

    if resp.status_code == 429:
        logger.error(f"[{auth_profile.name}] Still rate-limited (429) after {len(RETRY_BACKOFFS)} retries on "
                      f"POST -- giving up and surfacing the error.")

    return {"status": "ok", "response": resp}
