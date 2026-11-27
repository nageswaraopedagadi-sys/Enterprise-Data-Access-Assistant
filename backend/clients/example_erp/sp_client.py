"""
backend/clients/example_erp/sp_client.py
-----------------------------------------
Sourcing Project API client. Replicates the desktop app's confirmed, real
working logic exactly (verified against clients/example_erp/handlers.py in
that separate project) -- not re-derived from scratch, since it's already
proven:

  - Single lookup: ID goes directly in the URL path, same convention as
    CW's confirmed endpoint.
  - Creator search is structurally DIFFERENT from CW's: this API supports
    server-side date filtering (unlike CW's), which narrows the list
    first. Owner/creator is NOT server-side filterable, so each candidate
    then needs its own detail fetch, done concurrently (3 workers -- the
    same number desktop settled on after real 429s at 5).
"""
import logging
import concurrent.futures
from datetime import datetime, timezone
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, friendly_status_message

logger = logging.getLogger("edaa")

SPM_PROJECT_URL = "https://erp.example.com/api/project-management/v2/prod/projects/{project_id}"
SPM_PROJECT_LIST_URL = "https://erp.example.com/api/project-management/v2/prod/projects"
SPM_PROJECT_TASKS_URL = "https://erp.example.com/api/project-management/v2/prod/projects/{project_id}/tasks"
SPM_PROJECT_TEAMS_URL = "https://erp.example.com/api/project-management/v2/prod/projects/{project_id}/teams"
SPM_PROJECT_TEAM_URL = "https://erp.example.com/api/project-management/v2/prod/projects/{project_id}/teams/{group_id}"
# no new config needed). "Gets IDs and header information for all
# documents in a specified sourcing project" per the ERP's own API docs.
# The exact JSON field names for each document's name/id/status are NOT
# yet confirmed against a real response body (only the endpoint + a docs
# screenshot were provided, not sample output) -- get_project_documents
# logs the first record's raw keys so the Logs panel shows exactly what
# came back on the first real test, same discipline as every other
# module's first pass.
SPM_PROJECT_DOCUMENTS_URL = "https://erp.example.com/api/project-management/v2/prod/projects/{project_id}/documents"

_sp_profile = None


def get_sp_profile() -> TwoLeggedOAuthProfile:
    global _sp_profile
    if _sp_profile is None:
        _sp_profile = TwoLeggedOAuthProfile(
            name="example_erp:spm",
            token_url=config.SPM_TOKEN_URL,
            token_api_key=config.SPM_TOKEN_API_KEY,
            client_id=config.SPM_CLIENT_ID,
            client_secret=config.SPM_CLIENT_SECRET,
            data_api_key=config.SPM_API_KEY,
        )
    return _sp_profile


def credentials_configured() -> bool:
    return get_sp_profile().is_configured()


def get_sourcing_project(sp_id: str) -> dict:
    profile = get_sp_profile()
    url = SPM_PROJECT_URL.format(project_id=sp_id)
    params = {"realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No sourcing project found with ID {sp_id}."}
    if not resp.ok:
        logger.error(f"get_sourcing_project returned {resp.status_code}.")
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "data": resp.json()}


def get_project_tasks(project_id: str) -> dict:
    """: CW's own approval task / current-approver data lives
    here too, under the Sourcing Project Management API's tasks endpoint --
    not in the Contract record itself. Confirmed absent from
    get_contract_workspace's response; confirmed present via a real 
    against this exact endpoint, using the CW's own ID as the project_id."""
    profile = get_sp_profile()
    url = SPM_PROJECT_TASKS_URL.format(project_id=project_id)
    params = {"realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    # TEMP DIAGNOSTIC (2026-08-14): checking whether this SPM endpoint
    # recognizes non-CW/SP ids (e.g. an SR's own id) the same way -- not
    # yet confirmed either way.
    if resp.status_code != 200:
        logger.info(f"[{project_id}] Tasks endpoint returned {resp.status_code}: {resp.text[:300]!r}")
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No tasks found for {project_id}."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    body = resp.json()
    tasks = body.get("payload", [])
    # TEMP DIAGNOSTIC (2026-08-14): our own sandbox can't reach the ERP's API
    # directly to inspect this, and the full task objects are too big
    # (flattenedOwnerUsers) to paste by hand -- so log just the phase-link
    # signal for the first few non-phase tasks here instead. Safe to remove
    # once the real parent/phase-linking field is confirmed and wired up.
    non_phase_sample = [t for t in tasks if isinstance(t, dict) and not t.get("isPhase")][:3]
    for t in non_phase_sample:
        logger.info(
            f"[{project_id}] non-phase task diagnostic -- title={t.get('title')!r} "
            f"parentIdsTitlesMap={t.get('parentIdsTitlesMap')} "
            f"processId={t.get('processId')!r}"
        )
    return {"status": "ok", "tasks": tasks}


def get_project_teams(project_id: str) -> dict:
    """Team groups (e.g. "PG5770079088") for a CW or SP, 
    against this exact endpoint via a direct  -- same SPM API, same
    project_id-as-CW-id convention already proven out for
    get_project_tasks. Each entry in the returned list is a group; its own
    users are fetched separately via get_team_users, one group at a time,
    since the teams list endpoint doesn't expand members inline."""
    profile = get_sp_profile()
    url = SPM_PROJECT_TEAMS_URL.format(project_id=project_id)
    params = {"realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code != 200:
        logger.info(f"[{project_id}] Teams endpoint returned {resp.status_code}: {resp.text[:300]!r}")
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No teams found for {project_id}."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    body = resp.json()
    if isinstance(body, list):
        teams = body
    elif isinstance(body, dict):
        teams = body.get("payload", [])
    else:
        teams = []
    return {"status": "ok", "teams": teams}


def get_project_documents(project_id: str) -> dict:
    """Document list (IDs + header info) for a Sourcing Project -- endpoint
     via the  ; the response's exact field
    shape is not yet confirmed (see module-level note above), so this
    unwraps defensively (bare list, or dict with a "payload"/"value" list,
    same as get_project_teams) and logs the first record's raw keys so the
    first real test tells us the exact field names, the same way PO's and
    every other module's first pass did."""
    profile = get_sp_profile()
    url = SPM_PROJECT_DOCUMENTS_URL.format(project_id=project_id)
    params = {"realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code != 200:
        logger.info(f"[{project_id}] Documents endpoint returned {resp.status_code}: {resp.text[:300]!r}")
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No documents found for {project_id}."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    body = resp.json()
    if isinstance(body, list):
        documents = body
    elif isinstance(body, dict):
        documents = body.get("payload") or body.get("value") or []
    else:
        documents = []
    if documents and isinstance(documents[0], dict):
        logger.info(f"[{project_id}] SP documents endpoint returned {len(documents)} record(s); "
                    f"first record keys: {sorted(documents[0].keys())}")
    else:
        logger.info(f"[{project_id}] SP documents endpoint returned {len(documents)} record(s) "
                    f"(raw body top-level: {sorted(body.keys()) if isinstance(body, dict) else type(body).__name__}).")
    return {"status": "ok", "documents": documents}


def get_team_users(project_id: str, group_id: str) -> dict:
    """A single team group's detail (including its member users), fetched
    on demand when a group is clicked --  against this exact
    endpoint via a direct , using a group id straight from a
    get_project_teams entry."""
    profile = get_sp_profile()
    url = SPM_PROJECT_TEAM_URL.format(project_id=project_id, group_id=group_id)
    params = {"realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER}
    result = authenticated_get(url, params, profile, timeout=30)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if resp.status_code == 404:
        return {"status": "not_found", "message": f"No team found with ID {group_id}."}
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}
    return {"status": "ok", "data": resp.json()}


def _normalize_ws(s: str) -> str:
    return " ".join((s or "").split())


def find_approval_task(tasks: list, title_substring: str = "approval"):
    """Same matching logic proven out in the desktop project: prefer an
    exact 'type == approval' task among title matches, then prefer a
    non-structural (not a phase/milestone) match, falling back to the
    first title match otherwise."""
    needle = _normalize_ws(title_substring).lower()
    title_matches = [t for t in tasks if needle in _normalize_ws(t.get("title") or "").lower()]
    if not title_matches:
        return None
    approval_typed = [t for t in title_matches if (t.get("type") or "").lower() == "approval"]
    if approval_typed:
        return approval_typed[0]
    non_structural = [t for t in title_matches if not t.get("isPhase") and not t.get("isMilestone")]
    return non_structural[0] if non_structural else title_matches[0]


def _month_range_ms(year: int, month: int = None):
    if month:
        start = datetime(year, month, 1, tzinfo=timezone.utc)
        end_year, end_month = (year + 1, 1) if month == 12 else (year, month + 1)
        end = datetime(end_year, end_month, 1, tzinfo=timezone.utc)
    else:
        start = datetime(year, 1, 1, tzinfo=timezone.utc)
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def find_sourcing_projects_by_creator(name_substring: str, year: int, month: int = None,
                                       max_records: int = 2000) -> dict:
    profile = get_sp_profile()
    date_from_ms, date_to_ms = _month_range_ms(year, month)

    list_params = {
        "realm": config.ERP_REALM, "user": config.ERP_USER, "passwordAdapter": config.ERP_AUTH_ADAPTER,
        "$filter": f"createDate gt {date_from_ms}L and createDate lt {date_to_ms}L",
    }
    list_result = authenticated_get(SPM_PROJECT_LIST_URL, list_params, profile, timeout=30)
    if list_result["status"] != "ok":
        return list_result
    resp = list_result["response"]
    if not resp.ok:
        logger.error(f"find_sourcing_projects_by_creator list call returned {resp.status_code}.")
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}

    payload = resp.json().get("payload", [])
    ws_ids = [e["internalId"] for e in payload if e.get("internalId", "").upper().startswith("WS")][:max_records]
    total_available = len(ws_ids)

    matches, scanned = [], 0
    hit_rate_limit, rate_limit_message = False, None
    name_lower = name_substring.lower()

    try:
        profile.get_token()  # warm the token once before dispatching workers
    except Exception as e:
        return {"status": "error", "message": f"Could not obtain access token: {e}"}

    def fetch_one(ws_id):
        return ws_id, get_sourcing_project(ws_id)

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        for ws_id, detail in executor.map(fetch_one, ws_ids):
            scanned += 1
            if detail["status"] == "not_found":
                continue
            if detail["status"] != "ok":
                hit_rate_limit = True
                rate_limit_message = detail.get("message")
                continue
            data = detail["data"]
            owner_field = data.get("Owner", data.get("owner"))
            owner_name = ((owner_field.get("Name") or owner_field.get("name") or "") if isinstance(owner_field, dict)
                          else (owner_field or "")).lower()
            if name_lower in owner_name:
                record = dict(data)
                record["_sp_id"] = ws_id
                matches.append(record)

    partial = hit_rate_limit or scanned < total_available
    return {
        "status": "ok", "matches": matches, "total_scanned": scanned,
        "total_available": total_available, "partial": partial,
        "partial_reason": rate_limit_message if hit_rate_limit else ("hit max_records cap" if partial else None),
    }
