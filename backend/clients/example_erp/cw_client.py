"""
backend/clients/example_erp/cw_client.py
----------------------------------------
Contract API client -- the first module wired up in this
independent web application.

Endpoint confirmed 2026-07-23 against the desktop project's own real,
tested implementation (the two applications share no code, but there's no
reason to re-derive an already-proven endpoint shape from scratch): the
CW ID goes directly in the URL path, not a $filter query parameter --
an earlier version of this file guessed at $filter=ContractId eq '...'
without confirming it first, which produced a real 400 from ERP.
"""
import time
import logging
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, friendly_status_message

logger = logging.getLogger("edaa")

CW_DETAIL_URL = "https://erp.example.com/api/contracts/v1/prod/contracts/{cw_id}"

# Base endpoint (no ID) used for search/list-style calls, as opposed to
# CW_DETAIL_URL's single-record path fetch. Confirmed 2026-07-23 against
# the real, working desktop implementation -- $top/$skip/$count OData
# pagination, no owner filter server-side at all (the ERP's response
# already includes a real Owner display name, so filtering happens
# client-side instead -- see find_contracts_by_creator).
CW_LIST_URL = "https://erp.example.com/api/contracts/v1/prod/contracts"


def find_contracts_by_creator(name_substring: str, year: int = None, month: int = None,
                               max_records: int = 2000, page_size: int = 500) -> dict:
    """Matches the  desktop implementation exactly: no name-
    to-ID mapping needed at all for CW, since the ERP's response already
    includes a real Owner display name -- this pages through records (no
    owner filter server-side, since none is needed) and matches client-side
    by checking whether the typed name is a substring of owner.name, and
    filters by date the same way (creationDate starting with e.g. "2026-06").
    """
    profile = get_cw_profile()
    select_fields = ["Title", "ContractId", "Owner", "CreationDate", "ContractStatus"]

    date_prefix = None
    if year and month:
        date_prefix = f"{year:04d}-{month:02d}"
    elif year:
        date_prefix = str(year)

    PAGE_DELAY_SECONDS = 4.0
    matches, scanned, skip = [], 0, 0
    total_available = None
    hit_rate_limit, rate_limit_message = False, None
    name_lower = name_substring.strip().lower()
    first_page = True
    owner_names_seen = set()

    while scanned < max_records:
        if not first_page:
            time.sleep(PAGE_DELAY_SECONDS)
        first_page = False

        params = {
            "realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER,
            "$top": page_size, "$skip": skip, "$count": "true", "$select": ",".join(select_fields),
        }
        result = authenticated_get(CW_LIST_URL, params, profile, timeout=30)
        if result["status"] != "ok":
            hit_rate_limit = True
            rate_limit_message = result.get("message", "ERP stopped responding partway through the scan.")
            logger.warning(f"find_contracts_by_creator: stopped early after {scanned} records -- {rate_limit_message}")
            break
        resp = result["response"]
        if not resp.ok:
            hit_rate_limit = True
            rate_limit_message = friendly_status_message(resp.status_code)
            break

        body = resp.json()
        if total_available is None:
            total_available = body.get("count")
        page = body.get("value", [])
        if not page:
            break

        for record in page:
            scanned += 1
            owner_name = (record.get("owner") or {}).get("name") or ""
            if owner_name:
                owner_names_seen.add(owner_name)
            owner_lower = owner_name.lower()
            if name_lower not in owner_lower:
                continue
            if date_prefix and not record.get("creationDate", "").startswith(date_prefix):
                continue
            matches.append(record)

        skip += len(page)
        if total_available is not None and skip >= total_available:
            break

    partial = hit_rate_limit or scanned < (total_available or 0)
    if scanned == 0 and hit_rate_limit:
        # The very first page failed outright (auth, network, etc.) -- this
        # is a real error, not "the search ran and genuinely found zero
        # matches". Reporting it as "ok" here was actively misleading.
        return {"status": "error", "message": rate_limit_message}

    suggestions = []
    if not matches and owner_names_seen:
        import difflib
        close = difflib.get_close_matches(name_substring.strip(), list(owner_names_seen), n=5, cutoff=0.55)
        suggestions = close

    return {
        "status": "ok", "matches": matches, "total_scanned": scanned,
        "total_available": total_available, "partial": partial,
        "partial_reason": rate_limit_message if hit_rate_limit else ("hit max_records cap" if partial else None),
        "suggestions": suggestions,
    }

_cw_profile = None


def find_contracts_by_keyword(keyword: str, year: int = None, month: int = None,
                               max_records: int = 2000, page_size: int = 500) -> dict:
    """Same scan-and-match mechanism as find_contracts_by_creator, but
    matching the document's own Title/Description text instead of a
    person's name -- so a user who only remembers a word or two from the
    contract's name can still find it."""
    profile = get_cw_profile()
    select_fields = ["Title", "Description", "ContractId", "Owner", "CreationDate", "ContractStatus"]

    date_prefix = None
    if year and month:
        date_prefix = f"{year:04d}-{month:02d}"
    elif year:
        date_prefix = str(year)

    PAGE_DELAY_SECONDS = 4.0
    matches, scanned, skip = [], 0, 0
    total_available = None
    hit_rate_limit, rate_limit_message = False, None
    keyword_lower = keyword.strip().lower()
    first_page = True

    while scanned < max_records:
        if not first_page:
            time.sleep(PAGE_DELAY_SECONDS)
        first_page = False

        params = {
            "realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER,
            "$top": page_size, "$skip": skip, "$count": "true", "$select": ",".join(select_fields),
        }
        result = authenticated_get(CW_LIST_URL, params, profile, timeout=30)
        if result["status"] != "ok":
            hit_rate_limit = True
            rate_limit_message = result.get("message", "ERP stopped responding partway through the scan.")
            break
        resp = result["response"]
        if not resp.ok:
            hit_rate_limit = True
            rate_limit_message = friendly_status_message(resp.status_code)
            break

        body = resp.json()
        if total_available is None:
            total_available = body.get("count")
        page = body.get("value", [])
        if not page:
            break

        for record in page:
            scanned += 1
            title = (record.get("title") or "").lower()
            description = (record.get("description") or "").lower()
            if keyword_lower not in title and keyword_lower not in description:
                continue
            if date_prefix and not record.get("creationDate", "").startswith(date_prefix):
                continue
            matches.append(record)

        skip += len(page)
        if total_available is not None and skip >= total_available:
            break

    partial = hit_rate_limit or scanned < (total_available or 0)
    if scanned == 0 and hit_rate_limit:
        return {"status": "error", "message": rate_limit_message}
    return {
        "status": "ok", "matches": matches, "total_scanned": scanned,
        "total_available": total_available, "partial": partial,
        "partial_reason": rate_limit_message if hit_rate_limit else ("hit max_records cap" if partial else None),
    }


def get_cw_profile() -> TwoLeggedOAuthProfile:
    global _cw_profile
    if _cw_profile is None:
        _cw_profile = TwoLeggedOAuthProfile(
            name="example_erp:cw",
            token_url=config.CW_TOKEN_URL,
            token_api_key=config.CW_TOKEN_API_KEY,
            client_id=config.CW_CLIENT_ID,
            client_secret=config.CW_CLIENT_SECRET,
            data_api_key=config.CW_API_KEY,
        )
    return _cw_profile


def credentials_configured() -> bool:
    return get_cw_profile().is_configured()


def get_contract_workspace(cw_id: str) -> dict:
    """Returns {"status": "ok", "data": {...}} | {"status": "not_found", ...}
    | {"status": "error", "message": ...}."""
    profile = get_cw_profile()
    url = CW_DETAIL_URL.format(cw_id=cw_id)
    params = {
        "realm": config.ERP_REALM,
        "user": config.ERP_USER,
        "passwordAdapter": config.ERP_AUTH_ADAPTER,
    }
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result

    resp = result["response"]
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No CW found with ID {cw_id}."}
    if not resp.ok:
        logger.error(f"get_contract_workspace returned {resp.status_code}: {resp.text[:300]}")
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:300]}

    body = resp.json()
    # A single-record-by-path fetch returns the object directly -- but
    # fall back to unwrapping a {"value": [...]} shape too, in case this
    # endpoint turns out to wrap responses the way the search-style
    # endpoints do; safer than assuming only one shape is ever possible.
    if isinstance(body, dict) and "value" in body and isinstance(body["value"], list):
        records = body["value"]
        if not records:
            return {"status": "not_found", "message": f"No CW found with ID {cw_id}."}
        return {"status": "ok", "data": records[0]}
    return {"status": "ok", "data": body}
