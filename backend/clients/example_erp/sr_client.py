"""
backend/clients/example_erp/sr_client.py
-----------------------------------------
Sourcing Request client. Replicates the desktop app's confirmed, real
working logic exactly (verified against clients/example_erp/handlers.py) --
this view genuinely has no single-record endpoint, unlike CW and SP. Every
lookup, including a single-ID one, means scanning by TimeUpdated (the only
server-side range filter this view supports) and matching client-side.

Real field names confirmed from the actual schema: no "Title" or
"InternalId" here -- the closest equivalents are Description and
ProjectId.
"""
import json
import time
import logging
from datetime import datetime, timezone, timedelta
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, friendly_status_message

logger = logging.getLogger("edaa")

SR_VIEW_URL = "https://erp.example.com/api/reporting-view/v1/prod/views/sourcing_request_view"

# Management API (POST /viewTemplates/{name}, documentType=DocumentTask),
# after ERP support confirmed no out-of-the-box task data exists for
# Sourcing Requests. Same base path/OAuth client as SR_VIEW_URL above (both
# are "reporting-view" views). Like SR_VIEW_URL, there's no
# server-side filter for "which project/SR this task belongs to" -- only a
# date range (TimeUpdated) -- so every task touched in the window has to be
# paged through and matched client-side against DocumentId.InternalId.
SR_TASKS_VIEW_URL = "https://erp.example.com/api/reporting-view/v1/prod/views/document_task_view"

# single-record endpoint, {sr_id} being the plain "SR<digits>" id, e.g.
# .../Workspace/SR5835258804. Its own separate OAuth client (SR_APPROVAL_*),
# not the same one as SR_VIEW_URL above.
SR_WORKSPACE_URL = "https://erp.example.com/api/sourcing/v2/prod/records/{sr_id}"

_sr_profile = None
_sr_approval_profile = None


def get_sr_profile() -> TwoLeggedOAuthProfile:
    global _sr_profile
    if _sr_profile is None:
        _sr_profile = TwoLeggedOAuthProfile(
            name="example_erp:sourcing_request",
            token_url=config.SR_TOKEN_URL,
            token_api_key=config.SR_TOKEN_API_KEY,
            client_id=config.SR_CLIENT_ID,
            client_secret=config.SR_CLIENT_SECRET,
            data_api_key=config.SR_API_KEY,
        )
    return _sr_profile


def get_sr_approval_profile() -> TwoLeggedOAuthProfile:
    global _sr_approval_profile
    if _sr_approval_profile is None:
        _sr_approval_profile = TwoLeggedOAuthProfile(
            name="example_erp:sourcing_request_approval",
            token_url=config.SR_APPROVAL_TOKEN_URL,
            token_api_key=config.SR_APPROVAL_TOKEN_API_KEY,
            client_id=config.SR_APPROVAL_CLIENT_ID,
            client_secret=config.SR_APPROVAL_CLIENT_SECRET,
            data_api_key=config.SR_APPROVAL_API_KEY,
        )
    return _sr_approval_profile


def approval_credentials_configured() -> bool:
    return get_sr_approval_profile().is_configured()


def get_sourcing_request_workspace(sr_id: str) -> dict:
    """Direct by-id lookup -- far simpler and faster than the year-scan
    fallback below, now that a real single-record endpoint is confirmed.
    Used as the primary path for a plain "SR<id> details" query; the older
    scan-based get_sourcing_request_by_id stays in place as a fallback (if
    these credentials aren't configured, or this returns anything other
    than ok) and for date-range search."""
    profile = get_sr_approval_profile()
    url = SR_WORKSPACE_URL.format(sr_id=sr_id)
    params = {"realm": config.ERP_REALM}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        logger.info(f"[{sr_id}] Workspace endpoint call-level failure (before a response came back): "
                    f"{result.get('message')}")
        return result
    resp = result["response"]
    # TEMP DIAGNOSTIC (2026-08-14): first real test came back non-ok and
    # silently fell through to the old scan-based fallback with no way to
    # tell why -- logging the actual status/body here until this endpoint's
    # behavior (e.g. whether it only covers certain SRs, not all of them)
    # is confirmed.
    if resp.status_code != 200:
        logger.info(f"[{sr_id}] Workspace endpoint returned {resp.status_code}: {resp.text[:300]!r}")
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No sourcing request matching {sr_id} found."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    body = resp.json()
    logger.info(f"[{sr_id}] Workspace endpoint returned 200; top-level keys: "
                f"{sorted(body.keys()) if isinstance(body, dict) else type(body).__name__}")
    return {"status": "ok", "data": body}


def credentials_configured() -> bool:
    return get_sr_profile().is_configured()


def _fetch_by_updated_range(date_from: str, date_to: str, max_pages: int = 15, view_url: str = None,
                             page_delay_seconds: float = 2.5) -> dict:
    """view_url defaults to SR_VIEW_URL (the original caller) -- generalized
    2026-08-14 so the identical scan/paginate/retry logic can be reused for
    SR_TASKS_VIEW_URL too, since both are "reporting-view" views
    with the same date-range-only filter and PageToken pagination.
    page_delay_seconds made configurable the same day: SR_TASKS_VIEW_URL
    calls need a much longer delay (see get_sourcing_request_tasks) than
    SR_VIEW_URL has ever needed in practice --  that a real
    ERP rate limit (429 "API rate limit exceeded") kicks in well before
    the old flat 2.5s was safe for the tasks view specifically."""
    view_url = view_url or SR_VIEW_URL
    profile = get_sr_profile()
    base_params = {
        "realm": config.ERP_REALM,
        "filters": json.dumps({"updatedDateFrom": date_from, "updatedDateTo": date_to}),
    }

    all_records, page_token, pages_fetched = [], None, 0

    while pages_fetched < max_pages:
        if pages_fetched > 0:
            time.sleep(page_delay_seconds)
        params = dict(base_params)
        if page_token:
            params["pageToken"] = page_token

        result = authenticated_get(view_url, params, profile, timeout=60)
        if result["status"] != "ok":
            if all_records:
                break
            return result
        resp = result["response"]
        if not resp.ok:
            if all_records:
                break
            # 2026-08-14: was previously logging just the status code with no
            # body or which view_url it came from -- both are essential to
            # tell apart a SR_VIEW_URL failure from a SR_TASKS_VIEW_URL one,
            # and to see *why* (e.g. the custom view template no longer
            # exists/published) instead of guessing.
            logger.error(f"SR fetch returned {resp.status_code} from {view_url}: {resp.text[:500]!r}")
            return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}

        data = resp.json()
        page_records = data.get("Records", data.get("value", []))
        all_records.extend(page_records)
        pages_fetched += 1

        next_token = data.get("PageToken") or data.get("pageToken") or data.get("NextPageToken")
        if not next_token or not page_records:
            break
        page_token = next_token

    return {"status": "ok", "records": all_records}


def find_sourcing_requests_by_date(year: int = None, month: int = None) -> dict:
    if not year:
        year = datetime.now(timezone.utc).year
    if month:
        date_from = f"{year:04d}-{month:02d}-01T00:00:00Z"
        end_year, end_month = (year + 1, 1) if month == 12 else (year, month + 1)
        date_to = f"{end_year:04d}-{end_month:02d}-01T00:00:00Z"
    else:
        date_from = f"{year:04d}-01-01T00:00:00Z"
        date_to = f"{year + 1:04d}-01-01T00:00:00Z"

    result = _fetch_by_updated_range(date_from, date_to)
    if result["status"] != "ok":
        return result

    matches = [r for r in result["records"] if date_from < (r.get("LoadCreateTime") or "") <= date_to]
    return {"status": "ok", "matches": matches, "total_scanned": len(result["records"])}


def get_sourcing_request_by_id(sr_id: str, year: int = None) -> dict:
    """No confirmed single-record endpoint exists for this view -- this
    scans a year's worth of records (by TimeUpdated) and matches ProjectId
    client-side. Defaults to the current year if none given."""
    if not year:
        year = datetime.now(timezone.utc).year
    date_from = f"{year:04d}-01-01T00:00:00Z"
    date_to = f"{year + 1:04d}-01-01T00:00:00Z"

    result = _fetch_by_updated_range(date_from, date_to, max_pages=15)
    if result["status"] != "ok":
        return result

    target = sr_id.strip().upper()
    for record in result["records"]:
        if (record.get("ProjectId") or "").strip().upper() == target:
            return {"status": "ok", "data": record}

    return {
        "status": "not_found",
        "message": f"No sourcing request matching {sr_id} found in {year} (scanned up to 15 pages "
                    f"-- if it's a very old or very recently touched record in this year, "
                    f"it may be further out than that; try \"{sr_id} in {year - 1}\" if it's from a different year).",
    }


_TASK_WINDOW_FMT = "%Y-%m-%dT%H:%M:%SZ"
_TASK_WINDOW_FLOOR = timedelta(days=1)  # give up splitting below this; see docstring
# real 429 "API rate limit exceeded" responses (not just quotaExceeded) --
# even the built-in retry/backoff in authenticated_get couldn't keep up,
# because the other workers kept hammering the endpoint during each
# worker's backoff wait. the ERP's documented reporting-view sync
# limit (~3 requests/minute per the ERP blog cited when this view was
# first built) is apparently real and enforced. Back to strictly
# sequential, paced well under that limit.
_TASK_REQUEST_SPACING_SECONDS = 21


def _fetch_one_task_window(date_from_dt, date_to_dt) -> dict:
    date_from = date_from_dt.strftime(_TASK_WINDOW_FMT)
    date_to = date_to_dt.strftime(_TASK_WINDOW_FMT)
    return _fetch_by_updated_range(date_from, date_to, max_pages=4, view_url=SR_TASKS_VIEW_URL,
                                    page_delay_seconds=_TASK_REQUEST_SPACING_SECONDS)


def get_sourcing_request_tasks(sr_id: str, year: int = None, max_calls: int = 60, on_progress=None) -> dict:
    """ 2026-08-14 against SR_TASKS_VIEW_URL (see its own
    docstring above for background). Deliberately NOT called as part of
    the eager SR overview lookup -- unlike CW/SP's Tasks (one fast
    single-id SPM call), this is the same slow scan-and-match-client-side
    pattern as get_sourcing_request_by_id above, so it's wired up as a
    lazy, on-demand fetch (triggered only when the Tasks tab is actually
    opened) to keep a plain SR lookup fast.

     2026-08-14: a whole-year window against this view
    reliably 400s with {"code":"quotaExceeded", "message":"...Max records
    reached for sync request."} -- this view (DocumentTask) apparently
    holds far more org-wide records per unit time than
    sourcing_request_view does, and ERP doesn't document a safe
    window size, so this halves the window on quotaExceeded, down to a
    1-day floor, same idea as v2.

    Rewritten 2026-08-14 (v3): v2 tried to speed this up with 3 concurrent
    workers -- CONFIRMED WRONG, that triggered real 429s (see
    _TASK_REQUEST_SPACING_SECONDS docstring above) and actually lost data
    (3 of 4 real tasks came back missing on a real test SR, because the
    windows that hit 429 got treated as "give up" just like quotaExceeded).
    v3 goes back to fully sequential requests, paced well under the ERP's
    real rate limit. This is inherently slow when quotaExceeded forces a
    lot of splitting -- potentially several minutes for a whole year --
    so it's meant to be run as a background job (see /api/sr_tasks/*
    endpoints in main.py) rather than blocking one HTTP request.
    on_progress(calls_made, calls_made_plus_pending, note), if given, is
    called after every request so the job can report live progress instead
    of a plain spinner. max_calls hard-caps total requests as a safety net
    against runaway splitting on a pathologically busy year."""
    if not year:
        year = datetime.now(timezone.utc).year

    now = datetime.now(timezone.utc)
    pending = []
    for month in range(1, 13):
        start = datetime(year, month, 1, tzinfo=timezone.utc)
        if start > now:
            break
        end_year, end_month = (year + 1, 1) if month == 12 else (year, month + 1)
        end = datetime(end_year, end_month, 1, tzinfo=timezone.utc)
        pending.append((start, min(end, now + timedelta(days=1))))

    all_records = []
    calls_made = 0
    truncated = False

    while pending and calls_made < max_calls:
        s, e = pending.pop(0)
        if calls_made > 0:
            time.sleep(_TASK_REQUEST_SPACING_SECONDS)
        calls_made += 1
        if on_progress:
            on_progress(calls_made, calls_made + len(pending), f"Scanning {s.date()} to {e.date()}...")

        result = _fetch_one_task_window(s, e)

        if result["status"] == "ok":
            all_records.extend(result["records"])
            continue

        if result["status"] == "error" and "quotaExceeded" in (result.get("detail") or ""):
            span = e - s
            if span <= _TASK_WINDOW_FLOOR:
                logger.info(f"quotaExceeded on a window too small to split further "
                            f"({s} to {e}) -- giving up on this slice.")
                truncated = True
                continue
            mid = s + span / 2
            logger.info(f"quotaExceeded for {s}..{e} -- splitting at {mid} and re-queuing both halves.")
            pending.append((s, mid))
            pending.append((mid, e))
            continue

        if result["status"] == "error" and "temporarily limiting requests" in str(result.get("message", "")):
            # Still got rate-limited despite the pacing above (e.g. some
            # other process also hitting this API) -- re-queue the same
            # window rather than silently dropping it, but don't loop
            # forever; max_calls still bounds total attempts.
            logger.info(f"Rate-limited on {s}..{e} despite pacing -- re-queuing for another attempt.")
            pending.append((s, e))
            continue

        # Any other error (auth, network, non-quota/non-429 4xx/5xx) -- log
        # and skip this slice rather than failing the whole request.
        logger.error(f"Task window fetch {s}..{e} failed: {result.get('message')}")
        truncated = True

    if pending:
        truncated = True

    target = sr_id.strip().upper()
    matches = []
    for record in all_records:
        if not isinstance(record, dict):
            continue
        doc_id = (record.get("DocumentId") or {}).get("InternalId", "")
        if str(doc_id).strip().upper() == target:
            matches.append(record)

    return {
        "status": "ok", "tasks": matches, "total_scanned": len(all_records),
        "truncated": truncated,
    }
