"""
backend/core/auth.py
-----------------------
Two-legged OAuth profile for the ERP's API. Written fresh for this
independent web application -- deliberately not shared with the desktop
app's core/auth.py, per the decision to keep these two applications fully
separate.

Handles token acquisition, caching, and refresh-on-401 the same way the
desktop app's version does (same underlying ERP OAuth mechanics), but
this is new code, not an import.
"""
import time
import logging
import requests

logger = logging.getLogger("edaa")


class TwoLeggedOAuthProfile:
    def __init__(self, name: str, token_url: str, token_api_key: str,
                 client_id: str, client_secret: str, data_api_key: str,
                 extra_headers: dict = None):
        self.name = name
        self.token_url = token_url
        self.token_api_key = token_api_key
        self.client_id = client_id
        self.client_secret = client_secret
        self.data_api_key = data_api_key
        # Static headers beyond apiKey/Authorization that some APIs require
        # (e.g. Purchase Order's X-ERP-NETWORK-ID). Empty for every other
        # module so far.
        self.extra_headers = extra_headers or {}
        self._token = None
        self._token_expiry = 0

    def is_configured(self) -> bool:
        # token_api_key is deliberately NOT required -- SCIM's token
        # endpoint takes only the Basic Auth header, no apikey header at
        # all (confirmed 2026-07-28, reconfirmed working 2026-08 now that
        # SCIM is actually being wired in for real). Every other module
        # still passes a real token_api_key, so this doesn't change
        # anything for them.
        return all([self.token_url, self.client_id, self.client_secret, self.data_api_key])

    def get_token(self, force_refresh: bool = False) -> str:
        if not force_refresh and self._token and time.monotonic() < self._token_expiry:
            return self._token
        return self._fetch_new_token()

    def _fetch_new_token(self) -> str:
        logger.info(f"[{self.name}] Requesting a fresh access token...")
        # Content-Type/apikey are only sent when token_api_key is set --
        # confirmed 2026-08 via a real Logs panel 401 that SCIM's token
        # endpoint (blank token_api_key, by design -- see is_configured())
        # rejects requests carrying EITHER of these, wanting nothing but
        # the bare Authorization: Basic header, exactly like the
        # headers exactly as before -- this only changes SCIM's request.
        headers = {}
        if self.token_api_key:
            headers["apikey"] = self.token_api_key
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        # NOTE: the verbose request/response diagnostic logging added
        # 2026-08 while troubleshooting SCIM's 401 has been removed
        # (2026-08-01) -- it was firing on every token refresh for every
        # module (CW/SP/SR/PROC_REPORT/PO/DOC_APPROVAL), not just SCIM,
        # which is noisier than this app was before that troubleshooting.
        # The finding it helped confirm (the ERP's SCIM app specifically
        # rejects this Python HTTP client -- a ERP-side issue, ticket
        # pending) is written up in access_policy.py; if that ever needs
        # re-diagnosing, the removed block is preserved in this file's
        # git/version history.
        resp = requests.post(
            self.token_url, headers=headers, auth=(self.client_id, self.client_secret), timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = data["access_token"]
        # Refresh a little early (60s buffer) rather than exactly at expiry
        self._token_expiry = time.monotonic() + max(data.get("expires_in", 1200) - 60, 30)
        return self._token

    def data_headers(self, token: str) -> dict:
        headers = {"accept": "application/json", "apiKey": self.data_api_key,
                   "Authorization": f"Bearer {token}"}
        headers.update(self.extra_headers)
        return headers
