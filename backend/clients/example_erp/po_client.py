"""
backend/clients/example_erp/po_client.py
------------------------------------------
Purchase Orders --  API as of 2026-07-27, via the 
working requests:

  Token:  POST https://erp.example.com/oauth/token
          (same mechanics as every other module -- apikey header +
          Basic client_id:client_secret)
  Header: GET  https://erp.example.com/api/purchase-orders/v1/prod/orders
  Items:  GET  https://erp.example.com/api/purchase-orders/v1/prod/items

Both data calls need FOUR headers (one more than every other module):
accept, apiKey, Authorization, and X-ERP-NETWORK-ID (an ERP network
participant id for  -- see config.PO_NETWORK_ID). This is
handled via TwoLeggedOAuthProfile's new extra_headers param.

CONFIDENCE NOTE (same discipline as every other module's first real pass):
the user's requests have no query params at all -- no realm, no filter, no
page token. That means, exactly like the Document Approval API's plain
/requisitions endpoint, /orders and /items likely return some default
window (recent/pinned items only), not a fully searchable list. Field
names for the order header and line items are NOT yet confirmed against
a real payload -- there's no working sandbox available to run the requests
directly. Everything below is written defensively (tries several
plausible key names, logs full response shape either way) so the first
real test (a user "PO <number> details" query + the Logs panel) tells us
exactly which candidate names are right, without needing to guess blind
across dozens of fields the way Requisitions almost was.
"""
import time
import logging
from backend import config
from backend.core.auth import TwoLeggedOAuthProfile
from backend.core.api_client import authenticated_get, friendly_status_message

logger = logging.getLogger("edaa")

PO_ORDERS_URL = "https://erp.example.com/api/purchase-orders/v1/prod/orders"
PO_ITEMS_URL = "https://erp.example.com/api/purchase-orders/v1/prod/items"

_po_profile = None

# Approval API, kept here as the first-tried guess -- plus a handful of
# other common ERP/REST wrapper names as fallbacks.
_LIST_WRAPPER_KEYS = ("value", "orders", "items", "content", "results", "data", "Records", "payload")

# response): the order header's own PO number lives under "documentNumber"
# -- checked first now; the rest are kept only as a fallback in case a
# differently-shaped record ever comes back without it.
_ORDER_NUMBER_CANDIDATE_KEYS = (
    "documentNumber", "orderId", "poNumber", "purchaseOrderNumber", "uniqueName",
    "orderNumber", "number", "id", "poId",
)

# Candidate keys an /items record might use to reference its parent
# order -- tried against both the human order number and the order
# record's own internal id (whichever candidate key matched above),
# since it's unconfirmed which one items actually key off of.
_ITEM_ORDER_REF_CANDIDATE_KEYS = (
    "orderId", "poNumber", "purchaseOrderNumber", "uniqueName", "documentNumber",
    "orderNumber", "parentOrderId", "poId",
)


def get_po_profile() -> TwoLeggedOAuthProfile:
    global _po_profile
    if _po_profile is None:
        _po_profile = TwoLeggedOAuthProfile(
            name="example_erp:po",
            token_url=config.PO_TOKEN_URL,
            token_api_key=config.PO_TOKEN_API_KEY,
            client_id=config.PO_CLIENT_ID,
            client_secret=config.PO_CLIENT_SECRET,
            data_api_key=config.PO_API_KEY,
            extra_headers={"X-ERP-NETWORK-ID": config.PO_NETWORK_ID} if config.PO_NETWORK_ID else {},
        )
    return _po_profile


def credentials_configured() -> bool:
    return get_po_profile().is_configured() and bool(config.PO_NETWORK_ID)


def _unwrap_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in _LIST_WRAPPER_KEYS:
            val = payload.get(key)
            if isinstance(val, list):
                return val
    return []


def _fetch_list(url: str, po_id: str, label: str) -> dict:
    """Single unfiltered call -- no query params, matching the 
    confirmed-working  exactly. Returns {"status": "ok", "items": [...]}
    or an error dict."""
    profile = get_po_profile()
    result = authenticated_get(url, {}, profile, timeout=60)
    if result["status"] != "ok":
        return result
    resp = result["response"]
    if not resp.ok:
        return {"status": "error", "message": friendly_status_message(resp.status_code), "detail": resp.text[:500]}

    raw_json = resp.json()
    items = _unwrap_list(raw_json)
    if items:
        logger.info(f"[{po_id}] PO {label} endpoint returned {len(items)} item(s)"
                    + (f"; first item keys: {sorted(items[0].keys())}" if isinstance(items[0], dict) else ""))
    else:
        shape_desc = (f"a dict with top-level keys {sorted(raw_json.keys())}" if isinstance(raw_json, dict)
                      else f"a list of length {len(raw_json)}" if isinstance(raw_json, list)
                      else f"type {type(raw_json).__name__}")
        logger.warning(f"[{po_id}] PO {label} endpoint returned 0 usable items after unwrapping -- "
                        f"raw response body was {shape_desc}. Body (truncated): {str(raw_json)[:1500]}")
    return {"status": "ok", "items": items}


def _find_number_on_record(record: dict, target: str):
    """Returns the candidate key name that matched, or None."""
    for key in _ORDER_NUMBER_CANDIDATE_KEYS:
        val = record.get(key)
        if isinstance(val, (str, int)) and str(val).strip().upper() == target:
            return key
    return None


# returns 10 items (same "recent/pinned only" shape already confirmed for
# the Document Approval API's plain /requisitions call) -- not a full
# searchable list. An older PO like 4500440130 simply isn't in that small
# set (confirmed by seeing its real documentNumber values: 4500440079,
# ...4500440111, none matching). Tries OData-style server-side filtering
# on the confirmed-real "documentNumber" field first (same trick that
# worked for Document Approval's /requisitions) -- a couple of plausible
# param conventions, in sequence.
def _try_filtered_order_lookup(po_id: str, target: str) -> dict:
    profile = get_po_profile()
    attempts = [
        {"$filter": f"documentNumber eq '{target}'"},
        {"documentNumber": target},
    ]
    for params in attempts:
        result = authenticated_get(PO_ORDERS_URL, params, profile, timeout=60)
        if result["status"] != "ok" or not result["response"].ok:
            logger.info(f"[{po_id}] Filtered /orders attempt with params={params} did not succeed "
                        f"(status={result.get('status')}, http={getattr(result.get('response'), 'status_code', None)}).")
            continue
        items = _unwrap_list(result["response"].json())
        logger.info(f"[{po_id}] Filtered /orders attempt with params={params} returned {len(items)} item(s).")
        for item in items:
            if isinstance(item, dict) and str(item.get("documentNumber", "")).strip().upper() == target:
                return item
    return None


# CONFIRMED 2026-08-01: an older PO (4500433071) that used to resolve fine
# stopped being found -- turned out /orders' "recent window" isn't fixed
# content, it's a moving window of the ~10 MOST RECENT orders, so any order
# ages out over time as newer ones are created. Neither $filter nor a plain
# documentNumber= param actually filters server-side (confirmed via the
# Logs panel: the plain param attempt silently ignored it and returned the
# same default window). But Contracts' list endpoint (same ERP
# (see cw_client.py) -- untested here until now, but worth trying before
# giving up, since it's the only way to reach an order older than the
# default window. Same rate-limit-aware pacing CW uses between pages.
_PAGE_DELAY_SECONDS = 4.0


def _paginated_order_lookup(po_id: str, target: str, max_records: int = 2000, page_size: int = 500) -> dict:
    """Pages through /orders via $top/$skip looking for documentNumber ==
    target. Returns the matching order dict, or None if not found within
    max_records (or if /orders doesn't actually support this pagination --
    logged either way so the Logs panel shows which case happened).

    CONFIRMED 2026-08-01 (real test against PO 4500433071): /orders caps a
    single response at 100 records even when $top=500 is requested -- a
    short page is NOT proof there's no more data, just proof of that
    server-side cap. The original version here treated "page shorter than
    requested" as end-of-data and stopped after exactly one 100-record
    page, silently giving up without ever advancing $skip. Fixed by only
    stopping on a genuinely empty page, hitting max_records, or detecting
    that $skip isn't actually moving the window (see page_ids check below
    -- if a page comes back identical to the previous one, the server is
    ignoring $skip and paging further would just repeat forever)."""
    profile = get_po_profile()
    scanned, skip, first_page = 0, 0, True
    previous_page_ids = None

    while scanned < max_records:
        if not first_page:
            time.sleep(_PAGE_DELAY_SECONDS)
        first_page = False

        params = {"$top": page_size, "$skip": skip}
        result = authenticated_get(PO_ORDERS_URL, params, profile, timeout=60)
        if result["status"] != "ok" or not result["response"].ok:
            logger.info(f"[{po_id}] Paginated /orders scan stopped at skip={skip} "
                        f"(status={result.get('status')}, http={getattr(result.get('response'), 'status_code', None)}).")
            break

        page = _unwrap_list(result["response"].json())
        if not page:
            logger.info(f"[{po_id}] Paginated /orders scan: empty page at skip={skip} after {scanned} scanned -- stopping.")
            break

        page_ids = tuple(str(r.get("documentNumber")) for r in page if isinstance(r, dict))
        if page_ids and page_ids == previous_page_ids:
            logger.info(f"[{po_id}] Paginated /orders scan: page at skip={skip} is identical to the previous "
                        f"page -- /orders isn't honoring $skip, so the real result set is capped at "
                        f"{scanned} record(s). Stopping rather than repeating forever.")
            break
        previous_page_ids = page_ids

        for record in page:
            scanned += 1
            if isinstance(record, dict) and str(record.get("documentNumber", "")).strip().upper() == target:
                logger.info(f"[{po_id}] Found via paginated /orders scan (skip={skip}, {scanned} record(s) scanned).")
                return record

        skip += len(page)

    logger.info(f"[{po_id}] Paginated /orders scan exhausted after {scanned} record(s) without a match.")
    return None


def _paginated_items_lookup(po_id: str, target: str, header_id_value: str,
                             max_records: int = 2000, page_size: int = 500) -> list:
    """Same idea as _paginated_order_lookup but for /items -- in case an
    older order's line items have also aged out of /items' own default
    window. Same fix applied: a short page isn't treated as end-of-data by
    itself (see _paginated_order_lookup's 2026-08-01 note) -- only an
    empty page, hitting max_records, or an unchanged page (server ignoring
    $skip) stops the scan."""
    profile = get_po_profile()
    matches, scanned, skip, first_page = [], 0, 0, True
    previous_page_ids = None

    def _item_id(item):
        for ref_key in _ITEM_ORDER_REF_CANDIDATE_KEYS:
            if item.get(ref_key) is not None:
                return f"{ref_key}={item.get(ref_key)}"
        return id(item)

    while scanned < max_records:
        if not first_page:
            time.sleep(_PAGE_DELAY_SECONDS)
        first_page = False

        params = {"$top": page_size, "$skip": skip}
        result = authenticated_get(PO_ITEMS_URL, params, profile, timeout=60)
        if result["status"] != "ok" or not result["response"].ok:
            logger.info(f"[{po_id}] Paginated /items scan stopped at skip={skip} "
                        f"(status={result.get('status')}, http={getattr(result.get('response'), 'status_code', None)}).")
            break

        page = _unwrap_list(result["response"].json())
        if not page:
            break

        page_ids = tuple(_item_id(item) for item in page if isinstance(item, dict))
        if page_ids and page_ids == previous_page_ids:
            logger.info(f"[{po_id}] Paginated /items scan: page at skip={skip} is identical to the previous "
                        f"page -- /items isn't honoring $skip, so the real result set is capped at "
                        f"{scanned} record(s). Stopping rather than repeating forever.")
            break
        previous_page_ids = page_ids

        for item in page:
            scanned += 1
            if not isinstance(item, dict):
                continue
            for ref_key in _ITEM_ORDER_REF_CANDIDATE_KEYS:
                val = item.get(ref_key)
                if isinstance(val, (str, int)) and str(val).strip().upper() in (target, header_id_value):
                    matches.append(item)
                    break

        if matches:
            logger.info(f"[{po_id}] Found {len(matches)} item(s) via paginated /items scan "
                        f"(skip={skip + len(page)}, {scanned} record(s) scanned).")
            return matches

        skip += len(page)

    logger.info(f"[{po_id}] Paginated /items scan exhausted after {scanned} record(s) without a match.")
    return matches


def get_po_detail(po_id: str) -> dict:
    """End-to-end: try a server-side filtered /orders lookup first (see
    _try_filtered_order_lookup); if that doesn't turn it up, fall back to
    scanning the plain /orders list (: only ~10 recent
    items) in case filtering isn't actually supported. Then fetch /items,
    collect every item that references that order (tried against both the
    human PO number and the header's own matched-key value, since it's
    unconfirmed which one items key off of). Returns
    {"status": "ok", "header": {...}, "items": [...]}"""
    target = str(po_id).strip().upper()

    header = _try_filtered_order_lookup(po_id, target)
    matched_key = "documentNumber" if header else None

    if header is None:
        orders_result = _fetch_list(PO_ORDERS_URL, po_id, "/orders")
        if orders_result["status"] != "ok":
            return orders_result
        orders = orders_result["items"]

        for record in orders:
            if not isinstance(record, dict):
                continue
            key = _find_number_on_record(record, target)
            if key:
                header = record
                matched_key = key
                break

        if header is None:
            # Not in the default recent window -- try a real paginated scan
            # before giving up (see _paginated_order_lookup's note above).
            header = _paginated_order_lookup(po_id, target)
            matched_key = "documentNumber" if header else None

        if header is None:
            seen = []
            for record in orders:
                if isinstance(record, dict):
                    seen.append({k: record.get(k) for k in _ORDER_NUMBER_CANDIDATE_KEYS if k in record})
            logger.warning(f"[{po_id}] Not matched among {len(orders)} order(s) from /orders, nor via a "
                            f"paginated scan (filtered lookup also came up empty). Identifying values seen "
                            f"in the default window: {seen}")
            return {
                "status": "not_found",
                "message": f"No purchase order matching {po_id} found. Checked a filtered lookup, the "
                            f"plain /orders scan ({len(orders)} record(s), 'recent items only'), and a wider "
                            f"paginated scan -- check the Logs panel for exactly what came back.",
            }

    logger.info(f"[{po_id}] Matched order header via key '{matched_key}'.")
    header_id_value = str(header.get(matched_key, "")).strip().upper()

    # Same "recent items only" risk as /orders -- try a filtered lookup on
    # /items first (guessing it keys off "documentNumber" too, since
    # that's the one confirmed-real field name so far on this API), then
    # fall back to a plain scan against every candidate reference key.
    matching_items = []
    profile = get_po_profile()
    for params in ({"$filter": f"documentNumber eq '{target}'"}, {"documentNumber": target}):
        result = authenticated_get(PO_ITEMS_URL, params, profile, timeout=60)
        if result["status"] != "ok" or not result["response"].ok:
            logger.info(f"[{po_id}] Filtered /items attempt with params={params} did not succeed "
                        f"(status={result.get('status')}, http={getattr(result.get('response'), 'status_code', None)}).")
            continue
        filtered_items = _unwrap_list(result["response"].json())
        logger.info(f"[{po_id}] Filtered /items attempt with params={params} returned {len(filtered_items)} item(s)"
                    + (f"; first item keys: {sorted(filtered_items[0].keys())}" if filtered_items and isinstance(filtered_items[0], dict) else ""))
        matches = [it for it in filtered_items if isinstance(it, dict)
                   and str(it.get("documentNumber", "")).strip().upper() in (target, header_id_value)]
        if matches:
            matching_items = matches
            break

    if not matching_items:
        items_result = _fetch_list(PO_ITEMS_URL, po_id, "/items")
        if items_result["status"] == "ok":
            for item in items_result["items"]:
                if not isinstance(item, dict):
                    continue
                for ref_key in _ITEM_ORDER_REF_CANDIDATE_KEYS:
                    val = item.get(ref_key)
                    if isinstance(val, (str, int)) and str(val).strip().upper() in (target, header_id_value):
                        matching_items.append(item)
                        break
            if not matching_items and items_result["items"]:
                logger.warning(f"[{po_id}] /items returned {len(items_result['items'])} item(s) but none "
                                f"matched order {po_id} against any of {_ITEM_ORDER_REF_CANDIDATE_KEYS} -- "
                                f"first item keys were {sorted(items_result['items'][0].keys())}.")
        else:
            logger.warning(f"[{po_id}] /items fetch failed: {items_result.get('message')}")

        if not matching_items:
            # Same "aged out of the default window" risk as /orders -- try
            # a real paginated scan before settling for zero items.
            matching_items = _paginated_items_lookup(po_id, target, header_id_value)

    return {"status": "ok", "header": header, "items": matching_items}
