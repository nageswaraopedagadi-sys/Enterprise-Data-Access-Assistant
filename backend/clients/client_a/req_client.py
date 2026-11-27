"""
backend/clients/client_a/req_client.py
------------------------------------------
Requisitions client. Replicates the desktop app's confirmed, real working
logic exactly (verified against clients/client_a/handlers.py) -- this one
turned out to be the most structurally different of the four modules:

  - Uses a separate realm (PROC_REPORT_REALM) from CW/SP/SR -- confirmed
    different value in the desktop project's manifest.
  - The Operational Reporting API here enforces a hard <=31-day window
    per call -- unlike SR's whole-year single scan, a full-year search
    means one call per month (up to 12), not one big scan.
  - Preparer/Requester fields only expose a login-style UniqueName, not a
    display name -- so unlike CW's client-side name substring matching,
    this genuinely needs a name-to-ID map (same file CW originally used,
    before that approach was replaced there) to resolve a typed name into
    the ID this data actually contains.
"""
import os
import re
import io
import csv
import json
import time
import zipfile
import logging
import threading
from datetime import datetime, timedelta, timezone
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, authenticated_post, friendly_status_message

logger = logging.getLogger("edaa")

PROC_REPORT_VIEWS_URL = "https://erp.example.com/api/reporting-details/v2/prod/views/{view_template_name}"
REQUISITION_VIEW_TEMPLATE = "Requisition_SAP_createdRange"

# that returned a genuine jobID (createdDate matched the actual real
# timestamp, not a canned doc example): the async Job Submission API needs
# the "_v2" variant of the template specifically -- Requisition_SAP_createdRange
# (no suffix, same template the synchronous path uses successfully) returned
# "invalidBodyFormat" every time it was tried against this same job endpoint,
# while Requisition_SAP_createdRange_v2 with the exact same createdDateFrom/
# createdDateTo filter keys worked immediately. Kept as a SEPARATE constant
# from REQUISITION_VIEW_TEMPLATE (used by the sync path) rather than
# overwriting it, since the non-"_v2" name is proven working for sync and
# there's no evidence sync needs to change.
REQUISITION_VIEW_TEMPLATE_ASYNC = "Requisition_SAP_createdRange_v2"

# Async Job Submission endpoint (POST /jobs) -- confirmed working base URL.
PROC_REPORT_JOB_SUBMIT_URL = config.PROC_REPORT_JOB_BASE_URL + "/jobs"
# DIFFERENT base URL than Job Submission -- see
# config.PROC_REPORT_JOB_RESULT_BASE_URL.
PROC_REPORT_JOB_STATUS_URL = config.PROC_REPORT_JOB_RESULT_BASE_URL + "/jobs/{job_id}"
PROC_REPORT_JOB_FILE_URL = config.PROC_REPORT_JOB_RESULT_BASE_URL + "/jobs/{job_id}/files/{file_id}"

# ---------------------------------------------------------------------------
# Shared, process-wide request throttle.
#
# per-request pacing, nearly EVERY request to the Synchronous API's
# /views/{viewTemplateName} endpoint came back 429 -- consistent with the
# ~3 requests/minute limit found earlier via ERP's own developer blog for
# now empirically confirmed by this app's own real traffic). The old
# per-page and per-window time.sleep() calls only paced requests *within
# their own loop* -- they didn't coordinate across a window boundary vs. a
# page boundary consistently, and couldn't coordinate across two requests
# running concurrently in this same process (e.g. two people asking spend
# questions at once). This throttle is a single shared "last call was at
# time T" timestamp per named bucket, guarded by a lock, so EVERY caller
# (any loop, any thread) waits its turn against the SAME clock -- pure
# stdlib (threading.Lock), no new package, no new AWS service. It only
# coordinates within one running process, though -- see the module note
# above the async Job section for the separate multi-instance caveat.
# ---------------------------------------------------------------------------
_rate_limit_lock = threading.Lock()
_last_call_at = {}  # bucket name -> monotonic timestamp reserved for that call

# ~3 requests/minute for the Synchronous API -> 20s + 1s buffer.
_SYNC_VIEW_MIN_INTERVAL_SECONDS = 21
# Job Submission API -- widened 2026-08-19 from 31s (~2/min) after a real
# live run showed EVERY SINGLE submission across an 8-window full-year scan
# getting an immediate 429, right after two earlier full scans had already
# each submitted up to 8 jobs within the same hour. That pattern (fails
# consistently even at 31s spacing, right after recent heavy usage) looks
# like a rolling/cumulative quota (something like N requests/hour), not a
# simple per-minute rate -- widening the per-call spacing alone won't undo
# quota already used up this hour, but it reduces how fast future runs
# burn through it.
_JOB_SUBMIT_MIN_INTERVAL_SECONDS = 65


def _throttle(bucket: str, min_interval_seconds: float):
    """Reserves the next available call slot for this bucket, at least
    min_interval_seconds after the previously reserved slot, and blocks
    the calling thread until that slot arrives. The slot is reserved
    while still holding the lock (before sleeping), so a second thread
    arriving mid-sleep queues up behind THIS reservation instead of both
    threads computing their wait against the same stale timestamp and
    firing together."""
    with _rate_limit_lock:
        now = time.monotonic()
        last_slot = _last_call_at.get(bucket)
        next_slot = now if last_slot is None else max(now, last_slot + min_interval_seconds)
        _last_call_at[bucket] = next_slot
        wait = next_slot - now
    if wait > 0:
        time.sleep(wait)


# Document Approval API -- separate, richer surface used for a single
# requisition's full header/line-item detail plus its approval workflow.
# The flat Operational Reporting export above is still used for date/
# preparer *searches* (its search semantics are proven); this new API is
# only used once we already know which single requisition to fetch.
DOC_APPROVAL_BASE_URL = "https://erp.example.com/api/approval/v2/prod"
DOC_APPROVAL_REQUISITIONS_URL = DOC_APPROVAL_BASE_URL + "/requisitions"
DOC_APPROVAL_REQUISITION_DETAIL_URL = DOC_APPROVAL_BASE_URL + "/requisitions/{approval_id}"
DOC_APPROVAL_GROUPS_URL = DOC_APPROVAL_BASE_URL + "/groups"
DOC_APPROVAL_GROUP_MEMBERS_URL = DOC_APPROVAL_BASE_URL + "/groups/{group_id}/members"

_req_profile = None
_approval_profile = None
_NAME_MAP_PATH = os.path.join(os.path.dirname(__file__), "name_id_map.json")
_name_map_cache = None


def get_req_profile() -> TwoLeggedOAuthProfile:
    global _req_profile
    if _req_profile is None:
        _req_profile = TwoLeggedOAuthProfile(
            name="client_a:proc_report",
            token_url=config.PROC_REPORT_TOKEN_URL,
            token_api_key=config.PROC_REPORT_TOKEN_API_KEY,
            client_id=config.PROC_REPORT_CLIENT_ID,
            client_secret=config.PROC_REPORT_CLIENT_SECRET,
            data_api_key=config.PROC_REPORT_API_KEY,
        )
    return _req_profile


def get_approval_profile() -> TwoLeggedOAuthProfile:
    global _approval_profile
    if _approval_profile is None:
        _approval_profile = TwoLeggedOAuthProfile(
            name="client_a:doc_approval",
            token_url=config.DOC_APPROVAL_TOKEN_URL,
            token_api_key=config.DOC_APPROVAL_TOKEN_API_KEY,
            client_id=config.DOC_APPROVAL_CLIENT_ID,
            client_secret=config.DOC_APPROVAL_CLIENT_SECRET,
            data_api_key=config.DOC_APPROVAL_API_KEY,
        )
    return _approval_profile


def credentials_configured() -> bool:
    return get_req_profile().is_configured() and bool(config.PROC_REPORT_REALM)


def approval_credentials_configured() -> bool:
    return get_approval_profile().is_configured() and bool(config.PROC_REPORT_REALM)


def _load_name_map() -> dict:
    global _name_map_cache
    if _name_map_cache is None:
        try:
            # Explicit UTF-8 -- without it, Python falls back to the OS's
            # default codec (e.g. cp1252 on Windows instead of UTF-8),
            # which would mangle any accented characters in a real name.
            with open(_NAME_MAP_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            _name_map_cache = {k: v for k, v in raw.items() if not k.startswith("_")}
        except (FileNotFoundError, json.JSONDecodeError):
            _name_map_cache = {}
    return _name_map_cache


def resolve_person_id(identifier: str):
    """Same partial-match logic proven out for Contract's
    creator search -- accepts an exact mapped name, a partial name
    matching exactly one mapped entry, or a raw ERP user ID directly."""
    name_map = _load_name_map()
    identifier_lower = identifier.strip().lower()

    for name, uid in name_map.items():
        if name.strip().lower() == identifier_lower:
            return uid, None

    partial_matches = [
        (name, uid) for name, uid in name_map.items()
        if re.search(rf"\b{re.escape(identifier_lower)}\b", name.strip().lower())
    ]
    if len(partial_matches) == 1:
        return partial_matches[0][1], None
    if len(partial_matches) > 1:
        options = ", ".join(name for name, _ in partial_matches)
        return None, f"\"{identifier}\" matches more than one person ({options}) -- try their full name."

    if identifier.strip().isdigit():
        return identifier.strip(), None
    return None, (
        f"No known ERP user ID for \"{identifier}\" -- this isn't in name_id_map.json yet. "
        f"Add their real user ID there, or provide the ID directly."
    )


def _get_view_data(date_from: str, date_to: str, max_pages: int = 15) -> dict:
    profile = get_req_profile()
    url = PROC_REPORT_VIEWS_URL.format(view_template_name=REQUISITION_VIEW_TEMPLATE)
    base_params = {"realm": config.PROC_REPORT_REALM, "displayStateString": "true"}
    if date_from and date_to:
        base_params["filters"] = json.dumps({"createdDateFrom": date_from, "createdDateTo": date_to})

    all_records, page_token, pages_fetched = [], None, 0

    while pages_fetched < max_pages:
        # FIXED 2026-08-16: was a flat 2.5s time.sleep() applied only
        # between pages WITHIN this one call -- far faster than the real
        # ~3/min limit (confirmed by a live Logs capture showing nearly
        # every request 429'ing), and didn't coordinate with any other
        # concurrent call to this same endpoint. _throttle enforces the
        # real cadence globally, across every window/page/thread that
        # calls it, using one shared clock.
        _throttle("sync_view", _SYNC_VIEW_MIN_INTERVAL_SECONDS)
        params = dict(base_params)
        if page_token:
            params["pageToken"] = page_token

        result = authenticated_get(url, params, profile, timeout=90)
        if result["status"] != "ok":
            if all_records:
                return {"status": "ok", "records": all_records, "partial": True}
            return result
        resp = result["response"]
        if not resp.ok:
            if all_records:
                return {"status": "ok", "records": all_records, "partial": True}
            return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}

        data = resp.json()
        page_records = data.get("Records", [])
        all_records.extend(page_records)
        pages_fetched += 1

        next_token = data.get("PageToken") or data.get("pageToken") or data.get("NextPageToken")
        if not next_token or not page_records:
            break
        page_token = next_token
    else:
        # < max_pages) went false WITHOUT hitting the `break` above -- i.e.
        # the last page fetched still had a next_token (more data exists on
        # the ERP's side) but the page cap was hit first. This used to fall
        # through and return a plain "ok" with no signal at all, silently
        # dropping every record past max_pages for whatever window this was
        # -- exactly the kind of gap that can make a spend total come back
        # far too low for a busy month with no indication anything was cut
        # off.
        logger.warning(f"_get_view_data({date_from}..{date_to}): hit the {max_pages}-page cap with a next-page "
                        f"token still present -- results are INCOMPLETE for this window.")
        return {"status": "ok", "records": all_records, "partial": True}

    return {"status": "ok", "records": all_records}


def get_requisition_by_id(req_id: str, date_from: str = None, date_to: str = None) -> dict:
    if not date_from and not date_to:
        now = datetime.now(timezone.utc)
        date_to = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        date_from = (now - timedelta(days=29)).strftime("%Y-%m-%dT%H:%M:%SZ")

    result = _get_view_data(date_from, date_to)
    if result["status"] != "ok":
        return result

    target = req_id.strip().upper()
    for record in result["records"]:
        if target in ((record.get("UniqueName") or "").upper(), (record.get("InitialUniqueName") or "").upper()):
            return {"status": "ok", "data": record}

    return {
        "status": "not_found",
        "message": f"No requisition matching {req_id} found in the last ~30 days. "
                    f"It may have been created outside this window -- Requisitions can only be "
                    f"searched in date ranges of 31 days or less, so a much older requisition "
                    f"may need a narrower, specific date range.",
    }


def find_requisitions_by_date(year: int, month: int) -> dict:
    """Date-only search, no preparer/requester filter. Requires a specific
    month, not a whole year -- the 31-day-per-call constraint means a
    full year would need 12 separate calls, a scan pattern never
    confirmed or tested against this view."""
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end_year, end_month = (year + 1, 1) if month == 12 else (year, month + 1)
    end = datetime(end_year, end_month, 1, tzinfo=timezone.utc)
    date_from = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_to = end.strftime("%Y-%m-%dT%H:%M:%SZ")

    result = _get_view_data(date_from, date_to)
    if result["status"] != "ok":
        return result
    return {"status": "ok", "matches": result["records"], "total_scanned": len(result["records"])}


_WINDOW_RETRY_COOLDOWN_SECONDS = 20
_WINDOW_MAX_ATTEMPTS = 3

# Async-specific retry tuning -- deliberately separate from the sync
# constants above. Added 2026-08-19 after a real live full-year async scan
# went into a retry storm: all 8 windows got rate-limited, all got
# re-queued, and the retry loop just kept hammering the same exhausted
# quota every ~20-30s across ~24 total resubmission attempts. Fewer max
# attempts and a longer cooldown give the ERP's quota more real time to
# recover between tries instead of re-testing it almost immediately.
_ASYNC_WINDOW_RETRY_COOLDOWN_SECONDS = 90
_ASYNC_WINDOW_MAX_ATTEMPTS = 2


def find_requisitions_between(date_from: datetime, date_to: datetime, max_pages_per_window: int = 15,
                               retry_failed_windows: bool = False) -> dict:
    """Arbitrary date range search, no preparer/requester filter -- unlike
    find_requisitions_by_date, the caller supplies literal from/to dates
    instead of a whole calendar month. the ERP's API still caps each call at
    31 days, so a wider request is automatically split into sequential
    windows and the results merged -- the same chunking approach already
    proven out in find_requisitions_by_preparer's whole-year path, applied
    here to an arbitrary explicit range instead of calendar months.

    max_pages_per_window defaults to _get_view_data's own default (15) for
    every existing caller, but a caller that needs a COMPLETE count for a
    busy period (e.g. a full-year supplier spend total, where an
    undercounted window means an understated total with no visible error)
    can raise it explicitly.

    FIXED 2026-08-16 (found via a real Logs panel capture during a
    supplier-spend scan): a window that got rate-limited (429) on EVERY one
    of _get_view_data's own 3 page-level retry attempts used to be dropped
    permanently after a single pass -- this is the exact same failure
    pattern that caused real data loss in the earlier SR Tasks feature
    (concurrent/fast requests -> sustained 429s -> silently missing real
    records), fixed there by slowing down and re-queuing on rate-limit
    instead of giving up. Applied here the same way: retry_failed_windows=
    True re-queues a rate-limited window to the END of the list (giving
    other windows a chance to go through first) with a much longer cooldown
    before retrying, up to _WINDOW_MAX_ATTEMPTS total tries, instead of
    dropping it on the first failure. Defaults to False (the old
    single-pass behavior) for every existing caller except the
    supplier-spend scan, which explicitly opts in since an understated
    total with no visible error is a worse failure mode there than a
    slower scan.

    Also (separately FIXED 2026-08-16): this used to report `partial` only
    when a window failed outright, never when a window succeeded but was
    itself truncated by _get_view_data's own page cap -- so a busy month
    could silently drop records past page 15 with the caller having no way
    to know. Now ORs every window's own `partial` flag into the final
    result too."""
    if date_to < date_from:
        return {"status": "error", "message": "The end date needs to be on or after the start date."}

    windows = []
    cursor = date_from
    while cursor < date_to:
        window_end = min(cursor + timedelta(days=31), date_to)
        windows.append((cursor, window_end))
        cursor = window_end

    pending = [(w_start, w_end, 1) for w_start, w_end in windows]
    all_records, total_scanned = [], 0
    any_ok = False
    any_partial = False
    last_error = None

    # NOTE 2026-08-16: no manual inter-window sleep here anymore -- every
    # real call inside _get_view_data now goes through the shared
    # "sync_view" _throttle bucket, which already paces globally across
    # window AND page boundaries against the same clock. A separate sleep
    # here would just add extra, redundant delay on top of that.
    while pending:
        w_start, w_end, attempt = pending.pop(0)
        date_from_str = w_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        date_to_str = w_end.strftime("%Y-%m-%dT%H:%M:%SZ")
        result = _get_view_data(date_from_str, date_to_str, max_pages=max_pages_per_window)
        if result["status"] != "ok":
            last_error = result
            is_rate_limit = "limiting requests" in (result.get("message") or "").lower()
            if retry_failed_windows and is_rate_limit and attempt < _WINDOW_MAX_ATTEMPTS:
                logger.warning(f"find_requisitions_between: window {date_from_str}..{date_to_str} was "
                                f"rate-limited (attempt {attempt}/{_WINDOW_MAX_ATTEMPTS}) -- re-queuing it "
                                f"to retry after other windows, with a {_WINDOW_RETRY_COOLDOWN_SECONDS}s cooldown.")
                time.sleep(_WINDOW_RETRY_COOLDOWN_SECONDS)
                pending.append((w_start, w_end, attempt + 1))
                continue
            any_partial = True
            logger.warning(f"find_requisitions_between: window {date_from_str}..{date_to_str} failed after "
                            f"{attempt} attempt(s) -- {result.get('message')}")
            continue
        any_ok = True
        if result.get("partial"):
            any_partial = True
        all_records.extend(result["records"])
        total_scanned += len(result["records"])

    if not any_ok and last_error:
        return last_error
    out = {"status": "ok", "matches": all_records, "total_scanned": total_scanned}
    if any_partial:
        out["partial"] = True
    return out


# ---------------------------------------------------------------------------
# Operational Reporting API for Procurement -- ASYNC Job pattern.
#
# Added 2026-08-16 per the official ERP "Operational Reporting API for
# Procurement" PDF (uploaded by the user, doc version 2608 -- 2026-08). This
# is the SAME API product as the synchronous _get_view_data above -- same
# view templates, same hard 31-day-window-per-request and 10,000-record
# ceiling (both confirmed to apply to sync AND async in the PDF). The real
# difference is round-trip count: sync paginates at 40 records/page (up to
# ~250 calls to pull 10,000 records for a busy month), while async batches
# output into ZIP files of 1,000 records each (at most 10 file-download
# calls per window, plus one job submission and a handful of status polls).
# Same data, same limits, far fewer requests -- which is the real fix for
# the sustained 429s the sync-only supplier-spend scan kept hitting, not
# the requeue/cooldown band-aid alone (find_requisitions_between still
# keeps that band-aid as a fallback for when async isn't reachable).
#
# credentials have scope for the Job Submission/Job Results endpoints, and
# whether PROC_REPORT_JOB_BASE_URL (config.py) is the right runtime URL.
# _submit_job below treats a 404 on POST /jobs as an unambiguous "this
# credential/URL combo doesn't have async access" signal (status
# "async_unavailable") so callers can fall back to the proven synchronous
# path instead of masking a real config problem as a generic error. The
# PDF also doesn't document the exact file format inside each ZIP (JSON vs
# CSV) -- _parse_job_zip_records tries JSON first (matching the
# synchronous endpoint's own shape), falls back to CSV, and logs a clear
# warning with the actual bytes seen if neither parses.
# ---------------------------------------------------------------------------

_JOB_POLL_INTERVAL_SECONDS = 5
_JOB_POLL_MAX_ATTEMPTS = 180  # ~15 minutes before giving up on one job --
# raised from 60 (~5 min) 2026-08-19 after a real live job (a trivial
# 2-record result) took 8m10s (490s) to complete -- well past the previous
# (a 167-record job earlier completed in 146s, faster than this 2-record
# one) -- it looks like it tracks the ERP's backend queue congestion instead,
# which is unpredictable from the client side. 15 minutes gives real margin
# given that variability; a window that's actually still processing should
# now be caught by this instead of timing out and (even with the retry
# fix) burning another full resubmission for no reason.
_JOB_ERROR_STATUSES = ("errormaxreached", "errorinternal", "errorinvaliddaterange")

# unentitled async job URL doesn't necessarily come back as a clean 404 --
# it came back 401/403 ("rejected even after refreshing credentials"),
# which authenticated_post already retries once (fresh token) before
# giving up, meaning a PERSISTENT 401/403 here is just as strong a signal
# that this credential/URL doesn't have async access as a 404 is. Originally
# only 404 was treated as "async_unavailable" -- that bug meant a real 403
# fell through as a raw error shown to the user instead of triggering the
# silent fallback to the proven sync path. Fixed by treating all three as
# the same signal.
_ASYNC_UNAVAILABLE_STATUS_CODES = (401, 403, 404)


def _submit_job(view_template: str, filters: dict, request_id: str = None, page_token: str = None) -> dict:
    """ 2026-08-19: a live POST /jobs against <realm> that
    OMITTED "requestID" entirely returned a genuine jobID (the response's own
    "requestId" field came back null, confirming it's optional). Every prior
    attempt that included "requestID" alongside otherwise-correct template/
    filter values returned "invalidBodyFormat" -- so requestID is no longer
    included in the body at all here, despite the PDF listing it as part of
    the documented request shape. request_id is still accepted as a
    parameter (kept for call-site compatibility / possible future use) but
    is deliberately NOT sent."""
    _throttle("job_submit", _JOB_SUBMIT_MIN_INTERVAL_SECONDS)
    profile = get_req_profile()
    params = {"realm": config.PROC_REPORT_REALM}
    if page_token:
        params["pageToken"] = page_token
    body = {"viewTemplateName": view_template, "filters": filters}

    result = authenticated_post(PROC_REPORT_JOB_SUBMIT_URL, params, body, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code in _ASYNC_UNAVAILABLE_STATUS_CODES:
        return {"status": "async_unavailable",
                "message": f"POST /jobs returned {resp.status_code} at {PROC_REPORT_JOB_SUBMIT_URL} -- the "
                           f"async Job Submission endpoint isn't reachable with the configured URL/credentials."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "error", "message": "Job submitted but the response wasn't valid JSON.",
                "detail": resp.text[:500]}
    job_id = data.get("jobID") or data.get("jobId") or data.get("JobID")
    if not job_id:
        return {"status": "error", "message": "Job submitted but no jobID came back in the response.",
                "detail": str(data)[:500]}
    return {"status": "ok", "job_id": job_id}


def _get_job_status(job_id: str) -> dict:
    profile = get_req_profile()
    url = PROC_REPORT_JOB_STATUS_URL.format(job_id=job_id)
    params = {"realm": config.PROC_REPORT_REALM}
    result = authenticated_get(url, params, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code in _ASYNC_UNAVAILABLE_STATUS_CODES:
        return {"status": "async_unavailable",
                "message": f"GET /jobs/{{jobId}} returned {resp.status_code} -- the async Job Results "
                           f"endpoint isn't reachable with the configured URL/credentials."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    try:
        return {"status": "ok", "data": resp.json()}
    except ValueError:
        return {"status": "error", "message": "Job status response wasn't valid JSON.", "detail": resp.text[:500]}


def _download_job_file(job_id: str, file_id: str) -> dict:
    profile = get_req_profile()
    url = PROC_REPORT_JOB_FILE_URL.format(job_id=job_id, file_id=file_id)
    params = {"realm": config.PROC_REPORT_REALM}
    result = authenticated_get(url, params, profile, timeout=90)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "content": resp.content}


def _parse_json_records(raw: bytes):
    parsed = json.loads(raw.decode("utf-8"))
    inner = parsed.get("Records") if isinstance(parsed, dict) else parsed
    return inner if isinstance(inner, list) else None


def _parse_csv_records(raw: bytes):
    text = raw.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    return rows if rows else None


def _parse_job_zip_records(zip_bytes: bytes, job_id: str, file_id: str) -> list:
    records = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        logger.warning(f"Job {job_id} file {file_id}: response wasn't a valid ZIP -- "
                        f"first 200 bytes: {zip_bytes[:200]!r}")
        return records

    for name in zf.namelist():
        raw = zf.read(name)
        parsed_list = None
        for parser in (_parse_json_records, _parse_csv_records):
            try:
                parsed_list = parser(raw)
            except (json.JSONDecodeError, UnicodeDecodeError, csv.Error):
                parsed_list = None
            if parsed_list is not None:
                break
        if parsed_list is not None:
            records.extend(parsed_list)
        else:
            logger.warning(f"Job {job_id} file {file_id}: couldn't parse entry '{name}' as JSON or CSV -- "
                            f"first 200 bytes: {raw[:200]!r}")
    return records


def _fetch_window_via_async_job(date_from_str: str, date_to_str: str, request_id: str,
                                 view_template: str = REQUISITION_VIEW_TEMPLATE_ASYNC) -> dict:
    """Runs the full async job cycle (submit -> poll -> download every file
    -> follow pageToken for more pages) for ONE <=31-day window, returning
    the same {"status": "ok", "records": [...], "partial": bool} shape
    _get_view_data returns, so callers don't need to know which mode
    fetched the data. Returns {"status": "async_unavailable", ...} instead
    if POST /jobs came back 404 -- see module note above."""
    filters = {"createdDateFrom": date_from_str, "createdDateTo": date_to_str}
    all_records = []
    page_token = None

    while True:
        submit = _submit_job(view_template, filters, request_id, page_token=page_token)
        if submit["status"] == "async_unavailable":
            return submit
        if submit["status"] != "ok":
            if all_records:
                return {"status": "ok", "records": all_records, "partial": True}
            return submit
        job_id = submit["job_id"]

        status_data = None
        unavailable = None
        for _ in range(_JOB_POLL_MAX_ATTEMPTS):
            time.sleep(_JOB_POLL_INTERVAL_SECONDS)
            status_result = _get_job_status(job_id)
            if status_result["status"] == "async_unavailable":
                unavailable = status_result
                break
            if status_result["status"] != "ok":
                logger.warning(f"Job {job_id}: status check failed -- {status_result.get('message')}")
                continue
            status_data = status_result["data"]
            job_status = (status_data.get("status") or status_data.get("Status") or "").lower()
            if job_status in ("completed", "completedzerorecords") or job_status in _JOB_ERROR_STATUSES:
                break
        else:
            logger.warning(f"Job {job_id}: still not complete after "
                            f"{_JOB_POLL_MAX_ATTEMPTS * _JOB_POLL_INTERVAL_SECONDS}s -- giving up on this window.")
            if all_records:
                return {"status": "ok", "records": all_records, "partial": True}
            return {"status": "error", "message": f"Job {job_id} timed out waiting for completion."}

        if unavailable is not None:
            return unavailable

        job_status = (status_data.get("status") or status_data.get("Status") or "").lower() if status_data else ""
        if job_status in _JOB_ERROR_STATUSES:
            logger.warning(f"Job {job_id}: ended with status '{job_status}' for window "
                            f"{date_from_str}..{date_to_str}.")
            if all_records:
                return {"status": "ok", "records": all_records, "partial": True}
            return {"status": "error", "message": f"Job ended with status: {job_status}"}
        if job_status == "completedzerorecords":
            return {"status": "ok", "records": all_records}

        file_ids = status_data.get("files") or status_data.get("Files") or []
        for file_id in file_ids:
            dl = _download_job_file(job_id, file_id)
            if dl["status"] != "ok":
                logger.warning(f"Job {job_id} file {file_id}: download failed -- {dl.get('message')}")
                continue
            all_records.extend(_parse_job_zip_records(dl["content"], job_id, file_id))

        next_page_token = status_data.get("pageToken") or status_data.get("PageToken")
        if not next_page_token:
            break
        page_token = next_page_token

    return {"status": "ok", "records": all_records}


def find_requisitions_between_async(date_from: datetime, date_to: datetime,
                                     retry_failed_windows: bool = True) -> dict:
    """Async-job version of find_requisitions_between -- same 31-day window
    chunking and same retry-with-cooldown-on-rate-limit behavior, but each
    window is fetched via the Job Submission/Job Results pattern instead of
    paginated GET /views calls. If the FIRST window hits an unambiguous
    "async_unavailable" (404 on POST /jobs) before anything else has
    succeeded, the whole call returns that status immediately so the caller
    can fall back to find_requisitions_between (sync) for the entire
    request rather than silently mixing sync and async results. If async
    becomes unavailable only partway through (some windows already
    succeeded), the rest are reported as a partial result instead."""
    if date_to < date_from:
        return {"status": "error", "message": "The end date needs to be on or after the start date."}

    windows = []
    cursor = date_from
    while cursor < date_to:
        window_end = min(cursor + timedelta(days=31), date_to)
        windows.append((cursor, window_end))
        cursor = window_end

    pending = [(w_start, w_end, 1) for w_start, w_end in windows]
    all_records, total_scanned = [], 0
    any_ok = False
    any_partial = False
    last_error = None

    # NOTE 2026-08-16: no manual inter-window sleep here -- every real
    # POST /jobs call goes through _submit_job, which throttles itself via
    # the shared "job_submit" bucket (see module note above).
    while pending:
        w_start, w_end, attempt = pending.pop(0)
        date_from_str = w_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        date_to_str = w_end.strftime("%Y-%m-%dT%H:%M:%SZ")
        request_id = f"spend-scan-{w_start.strftime('%Y%m%d')}-{w_end.strftime('%Y%m%d')}"
        result = _fetch_window_via_async_job(date_from_str, date_to_str, request_id)

        if result["status"] == "async_unavailable":
            if not any_ok:
                return result
            any_partial = True
            last_error = result
            logger.warning(f"find_requisitions_between_async: window {date_from_str}..{date_to_str} -- "
                            f"async became unavailable mid-scan.")
            continue

        if result["status"] != "ok":
            last_error = result
            msg = (result.get("message") or "").lower()
            # NOTE 2026-08-19: originally only rate-limit messages were
            # retried here -- a job poll timeout ("timed out waiting for
            # completion") fell straight through to "give up on this
            # window", silently dropping that window's data even though
            # retrying often just needs the job to be resubmitted (a real
            # live scan showed exactly this on the Jan/Feb 2026 windows).
            # Both cases now retry the same way.
            is_retryable = "limiting requests" in msg or "timed out waiting for completion" in msg
            if retry_failed_windows and is_retryable and attempt < _ASYNC_WINDOW_MAX_ATTEMPTS:
                reason = "rate-limited" if "limiting requests" in msg else "timed out"
                logger.warning(f"find_requisitions_between_async: window {date_from_str}..{date_to_str} was "
                                f"{reason} (attempt {attempt}/{_ASYNC_WINDOW_MAX_ATTEMPTS}) -- re-queuing it "
                                f"to retry after other windows, with a {_ASYNC_WINDOW_RETRY_COOLDOWN_SECONDS}s cooldown.")
                time.sleep(_ASYNC_WINDOW_RETRY_COOLDOWN_SECONDS)
                pending.append((w_start, w_end, attempt + 1))
                continue
            any_partial = True
            logger.warning(f"find_requisitions_between_async: window {date_from_str}..{date_to_str} failed after "
                            f"{attempt} attempt(s) -- {result.get('message')}")
            continue

        any_ok = True
        if result.get("partial"):
            any_partial = True
        all_records.extend(result["records"])
        total_scanned += len(result["records"])

    if not any_ok and last_error:
        return last_error
    out = {"status": "ok", "matches": all_records, "total_scanned": total_scanned}
    if any_partial:
        out["partial"] = True
    return out


def find_requisitions_between_smart(date_from: datetime, date_to: datetime, max_pages_per_window: int = 15,
                                     retry_failed_windows: bool = False) -> dict:
    """Preferred entry point for a date-range requisition scan: tries the
    async Job pattern first (far fewer round trips for a large scan -- see
    module note above), and transparently falls back to the proven
    synchronous find_requisitions_between if the async endpoints aren't
    reachable with the current credentials/URL. Adds a "mode" key ("async"
    or "sync") to the result so the Logs panel shows which path actually
    served the request."""
    async_result = find_requisitions_between_async(date_from, date_to, retry_failed_windows=retry_failed_windows)
    if async_result["status"] == "async_unavailable":
        logger.warning(f"find_requisitions_between_smart: async job endpoint unavailable "
                        f"({async_result.get('message')}) -- falling back to the synchronous scan.")
        sync_result = find_requisitions_between(date_from, date_to, max_pages_per_window=max_pages_per_window,
                                                  retry_failed_windows=retry_failed_windows)
        if isinstance(sync_result, dict):
            sync_result["mode"] = "sync"
        return sync_result
    if isinstance(async_result, dict):
        async_result["mode"] = "async"
    return async_result


def find_requisitions_by_preparer(identifier: str, year: int = None, month: int = None) -> dict:
    user_id, err = resolve_person_id(identifier)
    if err:
        return {"status": "name_not_mapped", "message": err}

    if year:
        months = [month] if month else range(1, 13)
        windows = []
        for m in months:
            start = datetime(year, m, 1, tzinfo=timezone.utc)
            end_year, end_month = (year + 1, 1) if m == 12 else (year, m + 1)
            end = datetime(end_year, end_month, 1, tzinfo=timezone.utc)
            windows.append((start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")))
    else:
        now = datetime.now(timezone.utc)
        windows = [((now - timedelta(days=29)).strftime("%Y-%m-%dT%H:%M:%SZ"), now.strftime("%Y-%m-%dT%H:%M:%SZ"))]

    matches, total_scanned = [], 0
    target = user_id.strip().lower()
    for date_from, date_to in windows:
        result = _get_view_data(date_from, date_to)
        if result["status"] != "ok":
            logger.warning(f"find_requisitions_by_preparer: window {date_from}..{date_to} failed -- {result.get('message')}")
            continue
        records = result["records"]
        total_scanned += len(records)
        for record in records:
            preparer = (record.get("Preparer") or {}).get("UniqueName", "")
            requester = (record.get("Requester") or {}).get("UniqueName", "")
            if target in (preparer.lower(), requester.lower()):
                matches.append(record)

    return {"status": "ok", "matches": matches, "total_scanned": total_scanned}


# ---------------------------------------------------------------------------
# Document Approval API -- full requisition detail + approval workflow.
#
# NOTE ON CONFIDENCE: unlike the Operational Reporting fields above (and
# unlike CW/SP's fixed field lists, which were built and refined against
# four endpoints have NOT yet been confirmed against a real payload from
# myself. The candidate key names below are my best-effort guess based on
# how the ERP's Document Approval API is typically shaped (an "items" or
# "requisitions" list wrapper; a detail object split into header fields +
# a lineItems array + an approvalFlow/approvers array). Everything here is
# written defensively (falls back through several plausible key names,
# never raises on an unexpected shape) specifically so that once the user
# runs this and pastes back the real JSON, only the candidate key lists
# need adjusting -- not the overall structure.
# ---------------------------------------------------------------------------

# app's own Logs panel): the list is wrapped under "value" -- e.g.
# {"value": [{"approvableId": "QUNSZUFPVkhjakdHcUk", "totalCost": {...},
# "fullURL": "...", "attachments": [], "lineItems": [...]}, ...]}.
# "value" is OData's standard list-wrapper convention, which checks out
# since the ERP's newer the ERP API gateway surfaces lean on OData patterns.
# The older guessed keys are kept as a fallback only, in case a
# differently-shaped Document Approval response ever comes back (e.g. a
# future API version) without "value".
_LIST_WRAPPER_KEYS = ("value", "items", "requisitions", "content", "results", "data", "Records", "payload")
# "QUNSZUFPVkhjakdHcUk") -- checked first; the rest are fallback guesses.
_ID_CANDIDATE_KEYS = ("approvableId", "id", "documentId", "processId", "approvalId")
# /requisitions list item at all -- these top-level candidates are kept
# only as a fallback for a differently-shaped item. What IS confirmed
# real is that each of the item's own nested lineItems[] repeats its
# parent requisition's AW-number under "requisitionId" (e.g. "AW103") --
# see _item_matches_number below, which checks that first.
_NUMBER_CANDIDATE_KEYS = (
    "documentNumber", "uniqueName", "title", "name", "requisitionNumber",
    "displayName", "docNumber",
)


def _item_matches_number(item: dict, target: str) -> bool:
    """target is already .strip().upper()'d by the caller."""
    line_items = item.get("lineItems")
    if isinstance(line_items, list):
        for li in line_items:
            if isinstance(li, dict):
                val = li.get("requisitionId")
                if isinstance(val, str) and val.strip().upper() == target:
                    return True
    for key in _NUMBER_CANDIDATE_KEYS:
        val = item.get(key)
        if isinstance(val, str) and val.strip().upper() == target:
            return True
    return False


def _unwrap_list(payload):
    """ERP list endpoints are usually wrapped under one of a few common
    keys; fall back to treating the payload itself as the list."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in _LIST_WRAPPER_KEYS:
            val = payload.get(key)
            if isinstance(val, list):
                return val
    return []


def _try_filtered_lookup(req_id: str, target: str, profile) -> dict:
    """ 2026-07-26: the plain, unfiltered /requisitions call
    only ever returns 10 items, all recent/pinned-looking (the item shape
    includes an "isPinned" field) -- not a full searchable list of every
    requisition. An arbitrary older record like AW824148 simply isn't in
    that small set, confirmed by seeing its real uniqueName values (AW103,
    AW1036, ... AW1209) and none matching. Since the list wraps under
    "value" (an OData convention), this tries OData-style server-side
    filtering to search for the target directly rather than relying on
    client-side scanning of whatever small set comes back by default.
    Tries a couple of plausible filter query-param conventions in
    sequence; returns {"status": "ok", "approval_id": ...} on the first
    one that actually contains a matching item, or {"status": "not_found"}
    if none of them do (NOT necessarily a hard failure -- the caller falls
    back to the plain scan either way)."""
    attempts = [
        {"realm": config.PROC_REPORT_REALM, "$filter": f"uniqueName eq '{target}'"},
        {"realm": config.PROC_REPORT_REALM, "uniqueName": target},
    ]
    for params in attempts:
        result = authenticated_get(DOC_APPROVAL_REQUISITIONS_URL, params, profile, timeout=60)
        if result["status"] != "ok" or not result["response"].ok:
            logger.info(f"[{req_id}] Filtered lookup attempt with params={params} did not succeed "
                        f"(status={result.get('status')}, http={getattr(result.get('response'), 'status_code', None)}).")
            continue
        filtered_items = _unwrap_list(result["response"].json())
        logger.info(f"[{req_id}] Filtered lookup attempt with params={params} returned {len(filtered_items)} item(s).")
        for item in filtered_items:
            if isinstance(item, dict) and _item_matches_number(item, target):
                for id_key in _ID_CANDIDATE_KEYS:
                    approval_id = item.get(id_key)
                    if approval_id:
                        return {"status": "ok", "approval_id": approval_id, "list_item": item}
    return {"status": "not_found"}


def find_approval_id_by_number(req_id: str) -> dict:
    """Look up the Document Approval API's own opaque id (e.g.
    'QUNSZUFPVkhjakdHcUk') for a human requisition number like 'AW824222'.
    Tries server-side filtering first (see _try_filtered_lookup), then
    falls back to scanning the plain /requisitions list (:
    only ~10 recent/pinned items) in case filtering isn't actually
    supported by this endpoint."""
    target = req_id.strip().upper()
    profile = get_approval_profile()

    filtered = _try_filtered_lookup(req_id, target, profile)
    if filtered["status"] == "ok":
        logger.info(f"[{req_id}] Found via server-side filtered lookup.")
        return filtered

    params = {"realm": config.PROC_REPORT_REALM}
    result = authenticated_get(DOC_APPROVAL_REQUISITIONS_URL, params, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}

    raw_json = resp.json()
    items = _unwrap_list(raw_json)
    if items:
        logger.info(f"[{req_id}] Document Approval /requisitions list returned {len(items)} item(s)"
                    + (f"; first item keys: {sorted(items[0].keys())}" if isinstance(items[0], dict) else ""))
    else:
        # 0 items after unwrapping is ambiguous: either the endpoint
        # genuinely returned nothing, or _unwrap_list's guessed wrapper key
        # (_LIST_WRAPPER_KEYS) doesn't match this response's real shape.
        # Logging the actual top-level shape + a truncated body dump here
        # means the next Logs panel capture tells us which, without
        # needing another round-trip to ask for raw JSON separately.
        if isinstance(raw_json, dict):
            shape_desc = f"a dict with top-level keys {sorted(raw_json.keys())}"
        elif isinstance(raw_json, list):
            shape_desc = f"a list of length {len(raw_json)}"
        else:
            shape_desc = f"type {type(raw_json).__name__}"
        logger.warning(f"[{req_id}] Document Approval /requisitions returned 0 usable items after "
                        f"unwrapping -- raw response body was {shape_desc}. Body (truncated): "
                        f"{str(raw_json)[:1500]}")
    for item in items:
        if not isinstance(item, dict):
            continue
        if _item_matches_number(item, target):
            for id_key in _ID_CANDIDATE_KEYS:
                approval_id = item.get(id_key)
                if approval_id:
                    return {"status": "ok", "approval_id": approval_id, "list_item": item}
            logger.warning(f"[{req_id}] Matched a list item's requisition number but found no usable id "
                            f"field among {_ID_CANDIDATE_KEYS} -- item keys were {sorted(item.keys())}.")

    # Not found among the items scanned -- log the actual identifying
    # values (not just key names) for every item, plus any OData
    # pagination hint at the top level, so the Logs panel shows directly
    # whether AW824148 is simply on a different page vs. stored under yet
    # another field/format than expected -- without needing another
    # round-trip just to ask for this.
    seen = []
    for item in items:
        if not isinstance(item, dict):
            continue
        li_reqids = [li.get("requisitionId") for li in (item.get("lineItems") or []) if isinstance(li, dict)]
        seen.append({"uniqueName": item.get("uniqueName"), "title": item.get("title"),
                      "lineItem_requisitionIds": li_reqids})
    pagination_hint = {k: v for k, v in raw_json.items() if isinstance(raw_json, dict) and "link" in k.lower()} \
        if isinstance(raw_json, dict) else {}
    logger.warning(f"[{req_id}] Not matched among {len(items)} item(s). Identifying values seen: {seen}. "
                    f"Pagination-looking top-level keys: {pagination_hint or '(none found)'}")
    return {
        "status": "not_found",
        "message": f"No requisition matching {req_id} found via the Document Approval API. "
                    f"Confirmed real: the plain requisitions list only returns ~10 recent/pinned "
                    f"items (not a full searchable list), and neither server-side filter attempt "
                    f"({req_id} not among them either) turned it up -- check the Logs panel for "
                    f"exactly which filter query params were tried and what came back.",
    }


def get_requisition_approval_detail(approval_id: str) -> dict:
    """Full header + line-item detail for a single requisition, keyed by
    the Document Approval API's own opaque id (see find_approval_id_by_number)."""
    profile = get_approval_profile()
    url = DOC_APPROVAL_REQUISITION_DETAIL_URL.format(approval_id=approval_id)
    params = {"realm": config.PROC_REPORT_REALM}
    result = authenticated_get(url, params, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "data": resp.json()}


def get_approval_groups() -> dict:
    profile = get_approval_profile()
    params = {"realm": config.PROC_REPORT_REALM}
    result = authenticated_get(DOC_APPROVAL_GROUPS_URL, params, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "groups": _unwrap_list(resp.json())}


def get_group_members(group_id: str) -> dict:
    """The   for this endpoint used /sandbox/ rather than
    /prod/ (every other Document Approval  they gave used /prod/) --
    unresolved whether that's intentional or a copy/paste slip while
    testing. Tries /prod/ first (consistent with the rest of this API),
    and falls back to /sandbox/ automatically on a 404 so a real mismatch
    surfaces as data rather than a hard failure."""
    profile = get_approval_profile()
    params = {"realm": config.PROC_REPORT_REALM}
    url = DOC_APPROVAL_GROUP_MEMBERS_URL.format(group_id=group_id)
    result = authenticated_get(url, params, profile, timeout=60)
    if result["status"] == "ok" and result["response"].ok:
        return {"status": "ok", "members": _unwrap_list(result["response"].json())}

    sandbox_url = url.replace("/api/approval/v2/prod/", "/api/approval/v2/sandbox/")
    fallback = authenticated_get(sandbox_url, params, profile, timeout=60)
    if fallback["status"] != "ok":
        return fallback
    resp = fallback["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "members": _unwrap_list(resp.json())}


def get_full_requisition_detail(req_id: str) -> dict:
    """End-to-end: AW-number -> opaque approval id -> full detail."""
    lookup = find_approval_id_by_number(req_id)
    if lookup["status"] != "ok":
        return lookup
    return get_requisition_approval_detail(lookup["approval_id"])


# Approval Flow screenshot (Submitted -> Active: Test User RU -> Pending:
# GS&PS Purchasing Agent (US) -> Watcher: Ryan Acosta -> Watcher: Eric
# Andersen -> Approved):
#   - "approvalRequests" is the real list (checked first).
#   - Each entry has a plain STRING "approver" field holding the display
#     name directly (e.g. "Test User RU") -- not nested under a "name"/
#     "uniqueName" key the way most other ERP objects are.
#   - "approvalRequired": false means the entry is a WATCHER (Eric
#     Andersen and Ryan Acosta both had this, with reason strings like
#     "Supervisor as watcher" / "Cost Center Owner Review") regardless of
#     whatever its own "approvalState" string says.
#   - "approvalState": "Ready for approval" is the one currently-Active
#     step; a real approvalRequired=true entry that's blocked on something
#     earlier just says "Pending".
#   - CRITICAL: the array's own order does NOT match the real display
#     order at all (confirmed: JSON gave [PA-agent, Test User RU, Eric,
#     Ryan] while the real UI shows Test User RU first) -- the true order
#     is encoded via "dependencyApprovalRequestsUID" (a list of the "id"(s)
#     of step(s) that must come before this one) and each entry's own
#     "id". Reconstructed by starting from the entry(ies) with an empty
#     dependency list and following the chain forward. This matched the
#     real screenshot's order exactly once decoded.
_APPROVER_LIST_CANDIDATE_KEYS = ("approvalRequests", "approvalFlow", "approvers", "workflow", "steps", "approvalSteps")
_APPROVER_NAME_CANDIDATE_KEYS = ("approver", "name", "displayName", "approverName", "fullName", "uniqueName")
_APPROVER_STATUS_CANDIDATE_KEYS = ("approvalState", "status", "state", "approvalStatus")


def _order_approval_steps(steps_raw: list) -> list:
    """Reorders approvalRequests entries into real display order using
    each entry's own "id" and its "dependencyApprovalRequestsUID" list
    (the id(s) of the step(s) that must precede it) -- see module note
    above. Falls back to the original array order for any entry that
    isn't cleanly reachable (e.g. a differently-shaped response, or a
    dependency id that doesn't resolve to anything in this list), so a
    parsing surprise degrades to "probably-wrong order" rather than
    dropping steps entirely."""
    entries_with_id = [s for s in steps_raw if isinstance(s, dict) and s.get("id")]
    if not entries_with_id:
        return steps_raw

    dependents_of = {}
    roots = []
    for s in entries_with_id:
        deps = s.get("dependencyApprovalRequestsUID") or []
        if not deps:
            roots.append(s)
        else:
            for d in deps:
                dependents_of.setdefault(d, []).append(s)

    ordered, seen_ids, queue = [], set(), list(roots)
    while queue:
        current = queue.pop(0)
        cid = current.get("id")
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        ordered.append(current)
        queue.extend(dependents_of.get(cid, []))

    # Anything not reached by the dependency walk (broken/partial chain,
    # or an entry with no "id" at all) is appended at the end rather than
    # silently dropped.
    for s in steps_raw:
        s_id = s.get("id") if isinstance(s, dict) else None
        if s_id not in seen_ids:
            ordered.append(s)
            if s_id:
                seen_ids.add(s_id)
    return ordered


def build_approval_flow(detail: dict) -> list:
    """Extract an ordered list of {"name": ..., "status": ...} steps from a
    requisition detail object, for the Submitted -> Active/Pending/Watcher
    -> Approved step-diagram. Defensive/best-effort -- returns [] rather
    than raising if the shape doesn't match any candidate key, so a blank
    Approval Flow tab is the worst case rather than a crash."""
    if not isinstance(detail, dict):
        return []

    steps_raw = None
    for key in _APPROVER_LIST_CANDIDATE_KEYS:
        val = detail.get(key)
        if isinstance(val, list) and val:
            steps_raw = val
            break
    if steps_raw is None:
        return []

    if key == "approvalRequests":
        steps_raw = _order_approval_steps(steps_raw)

    steps = []
    for step in steps_raw:
        if not isinstance(step, dict):
            continue
        name = None
        for name_key in _APPROVER_NAME_CANDIDATE_KEYS:
            val = step.get(name_key)
            if isinstance(val, str) and val.strip():
                name = val.strip()
                break
        if not name:
            continue

        # overriding whatever the raw approvalState string says.
        if step.get("approvalRequired") is False:
            status = "Watcher"
        else:
            raw_status = None
            for status_key in _APPROVER_STATUS_CANDIDATE_KEYS:
                val = step.get(status_key)
                if isinstance(val, str) and val.strip():
                    raw_status = val.strip()
                    break
            if raw_status and raw_status.lower() == "ready for approval":
                status = "Active"
            else:
                status = raw_status or "Pending"

        steps.append({"name": name, "status": status})
    return steps
