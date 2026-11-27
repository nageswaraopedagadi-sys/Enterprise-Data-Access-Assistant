"""
backend/main.py
------------------
FastAPI application for the independent web version. First slice: real
Contract lookups (bare-ID popup-equivalent + field questions),
served over a simple chat API with per-session conversation state.

Sessions are cookie-based, not just a JS variable -- a session created on
the chat page needs to still be recognized back on the home page (for
"Recent"), and a JS variable resets on every full page navigation.

Run: uvicorn backend.main:app --reload --port 8000
"""
import re
import os
import io
import csv as csv_module
import time
import uuid
import logging
import threading
from datetime import datetime, timedelta, timezone
from collections import deque
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from backend import config
from backend.core import matcher
from backend.core import storage
from backend.core import sso_auth
from backend.core import local_auth
from backend.core import identity_map
from backend.core import access_policy
from backend.core import voice_stt
from backend.clients.example_erp import scim_client
from backend.clients.example_erp import cw_client
if config.DEMO_MODE:  # fake contract data, no ERP required (see docs/CONNECTOR_GUIDE.md)
    from backend.clients.example_erp import mock_connector as cw_client  # noqa: F811
from backend.clients.example_erp import sp_client
from backend.clients.example_erp import sr_client
from backend.clients.example_erp import req_client
from backend.clients.example_erp import po_client
from starlette.concurrency import run_in_threadpool

# Voice is an optional add-on: if the voice/ package is missing, the rest of
# the app must keep working exactly as before.
try:
    from voice.formatter import to_speech as voice_to_speech
except Exception:  # pragma: no cover
    voice_to_speech = None

# Keep the last N log lines in memory so the web UI can show them, the
# same way the desktop app's Logs window shows its log file -- no separate
# log viewer existed for this web app until now.
_LOG_BUFFER = deque(maxlen=300)


class _BufferHandler(logging.Handler):
    def emit(self, record):
        _LOG_BUFFER.append(self.format(record))


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("edaa")
_buffer_handler = _BufferHandler()
_buffer_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_buffer_handler)

app = FastAPI(title="ERP Assistant (Web)")
app.mount("/static", StaticFiles(directory="frontend/static"), name="static")
templates = Jinja2Templates(directory="frontend/templates")


def asset_version(filename: str) -> str:
    """Cache-busting version string from the file's own modification time --
    forces browsers to fetch the fresh copy the instant a static file
    changes, instead of silently serving a stale cached version (which is
    very likely what's been happening: the Send button and input box,
    styled by CSS rules that existed before, rendered fine, while brand
    new rules added in the same file didn't take effect at all -- classic
    signature of the browser using a cached copy of the old file)."""
    try:
        path = os.path.join("frontend/static", filename)
        return str(int(os.path.getmtime(path)))
    except OSError:
        return "0"

CW_PATTERN = re.compile(r"\bCW[\s-]?(\d{4,})\b", re.IGNORECASE)
SP_PATTERN = re.compile(r"\bWS[\s-]?(\d{6,})\b", re.IGNORECASE)
SR_PATTERN = re.compile(r"\bSR[\s-]?(\d{6,})\b", re.IGNORECASE)
REQ_PATTERN = re.compile(r"\bAW\d{6,}(?:-V\d+)?\b", re.IGNORECASE)
# prefix -- unlike CW/WS/SR/AW, a bare number alone is too ambiguous to
# auto-detect safely, so this requires an explicit "PO" trigger word.
PO_PATTERN = re.compile(r"\bPO\s*#?\s*(\d{6,})\b", re.IGNORECASE)
MY_REQUISITIONS_PATTERN = re.compile(r"\bmy\s*requisitions?\b", re.I)
REQ_DATE_SEARCH_PATTERN = re.compile(r"\brequisitions?\s*(created\s*)?(in|for)\b", re.I)
# "requisitions between 06/01/2026 and 06/20/2026" -- a handful of common,
# unambiguous date formats (no new pip dependency for a full NLP date
# parser; each format is tried with strptime until one matches).
REQ_DATE_RANGE_PATTERN = re.compile(
    r"\brequisitions?\s*between\s+(.+?)\s+and\s+(.+?)\s*$", re.I
)
_DATE_FORMATS = ("%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y")
# "What's the spend against the Supplier 'Hudson Modeling Limited (W)' in
# 2026" / "spend on Requisitions where the supplier is Accenture" -- order-
# independent (either word can come first in the sentence).
SUPPLIER_SPEND_PATTERN = re.compile(r"\bspend\b.*\bsupplier\b|\bsupplier\b.*\bspend\b", re.I)


def _parse_flexible_date(text: str):
    text = text.strip().rstrip(".,")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None
TITLE_SEARCH_PATTERN = re.compile(r"\b(?:cws?|contracts?)\s+(about|containing|matching|with)\b", re.I)
SR_DATE_SEARCH_PATTERN = re.compile(r"\bsourcing\s*requests?\b", re.I)
TASK_LIST_PATTERN = re.compile(
    r"\ball\s*(?:the\s*)?tasks?\b|\blist\s*(?:the\s*)?tasks?\b|\bshow\s*(?:the\s*)?tasks?\b|\btasks?\s*(on|for|of|in)\b", re.I)
APPROVAL_TASK_PATTERN = re.compile(r"\bapprov\w*\b|\bcurrent\s*approver\b|\btask\s*status\b", re.I)
GENERIC_TASK_WORDS = {
    "task", "tasks", "approval", "approvals", "approve", "approved", "approving",
    "approver", "approvers", "status", "current", "cw", "contract", "workspace",
    "details", "detail", "the", "on",
}
NOT_ACTIONABLE_MARKERS = (
    "not started", "notstarted", "complete", "completed", "approved",
    "done", "closed", "cancelled", "canceled", "rejected", "skipped",
)

# Exact field order for CW's three real ERP tabs, confirmed directly
# against a real contract's full field list -- every field always shows,
# even blank, matching how the ERP's own screen behaves (it doesn't hide
# empty fields either). Candidate words are what locate each field's real
# value via the same fuzzy matcher used for free-text questions, so this
# is resilient to whatever the underlying JSON key actually is.
CW_OVERVIEW_FIELDS = [
    ("Contract ID", ["contract", "id"]),
    ("Contract Status", ["contract", "status"]),
    ("Version", ["version"]),
    ("Owner", ["owner"]),
    ("Test Project", ["test", "project"]),
    ("Combined Spend", ["combined", "spend"]),
    ("Commodity Code", ["commodity"]),
    ("Base Language", ["base", "language"]),
    ("Country Delivered To", ["region"]),
    ("Business Unit (Departments)", ["department"]),
    ("Access Control", ["access", "control"]),
    ("Allow Ad hoc Spend", ["adhoc", "spend"]),
    ("Description", ["description"]),
]

CW_CONTRACT_ATTRIBUTES_FIELDS = [
    ("Contract Amount", ["contract", "amount"]),
    ("Is this a Prepaid Engagement?", ["prepaid", "engagement"]),
    ("Process Status", ["process", "status"]),
    ("Related ID", ["related", "id"]),
    ("Last Published", ["last", "published"]),
    ("Date First Published", ["first", "published"]),
    ("Vendor Contracting Party", ["vendor", "contracting", "party"]),
    ("Vendor contact details", ["vendor", "contact"]),
    ("All Vendor Parties to the Agreement", ["vendor", "parties"]),
    ("Did you engage with Legal?", ["engage", "legal"]),
    ("No Legal, Justification Needed", ["legal", "justification"]),
    ("Contract Group", ["contract", "group"]),
    ("Hierarchical Type", ["hierarchical", "type"]),
    ("Agreement Type", ["agreement", "type"]),
    ("Material Group", ["material", "group"]),
    ("Agreement Date", ["agreement", "date"]),
    ("Mode of Payment", ["mode", "payment"]),
    ("GL Account", ["gl", "account"]),
    ("Cost Center", ["cost", "center"]),
    ("Spend Type", ["spend", "type"]),
    ("Does this engagement have any Price Protections?", ["has", "price", "protection"]),
    ("Price Protections", ["price", "protection"]),
    ("Contract Classification", ["contract", "classification"]),
    ("Contract Classification Sub-Category", ["classification", "sub", "category"]),
    ("Contract Classification Commercial Structure", ["classification", "commercial", "structure"]),
    ("Will this engagement be funded by the Business", ["funded", "business"]),
    ("Budget Confirmation", ["budget", "confirmation"]),
    ("On Behalf Of", ["behalf"]),
    ("Contract Stakeholder", ["contract", "stakeholder"]),
    ("Payment Mechanism Reference", ["payment", "mechanism"]),
    ("All Expiration Email Recipients", ["expiration", "email", "recipient"]),
    ("All Notice Email Recipients", ["notice", "email", "recipient"]),
    ("Vendor Signatory Email Address", ["vendor", "signatory", "email"]),
    ("Finance Approver", ["finance", "approver"]),
    ("User Level", ["user", "level"]),
]

CW_CONTRACT_TERM_FIELDS = [
    ("Contract Term Type", ["contract", "term", "type"]),
    ("Effective Date", ["effective", "date"]),
    ("Expiration Date", ["expiration", "date"]),
    ("Expiration Email Recipients", ["expiration", "email", "recipient"]),
    ("Email Notification", ["email", "notification"]),
    ("Notice Period(in days)", ["notice", "period"]),
]

# Single flat "Overview" section for Sourcing Projects, matching the exact
# field order shown on the real ERP SP Overview tab (per screenshots
# 2026-07-26). Candidate word-sets follow the same technique as the CW
# lists above -- most are educated guesses from the label text itself,
# same as most of CW_CONTRACT_ATTRIBUTES_FIELDS; a handful use the actual
# reference doc (internalId, state, status, origin, beginDate, dueDate,
# isTest, currency, contractEffectiveDate, contractMonths,
# plannedStartDate, executionStrategy, description) rather than the
# on-screen label text, since those are known real keys.
SP_OVERVIEW_FIELDS = [
    ("ID", ["internal", "id"]),
    ("Sourcing Request Status", ["sourcing", "request", "status"]),
    ("Project State", ["state"]),
    ("Sourcing Stage", ["sourcing", "stage"]),
    ("Version", ["version"]),
    ("Origin", ["origin"]),
    ("Project Status", ["status"]),
    ("Start Date", ["begin", "date"]),
    ("Due Date", ["due", "date"]),
    ("Test Project", ["is", "test"]),
    ("Base Language", ["base", "language"]),
    ("Preparer", ["owner"]),
    ("On Behalf Of", ["behalf"]),
    ("Currency", ["currency"]),
    ("Access Control", ["permission"]),
    ("Engagement Type", ["project", "reason"]),
    ("Contract Manager Review", ["contract", "manager", "review"]),
    ("Contract Type", ["contract", "type"]),
    ("Is onboarding / purchasing/ Enhancing or maintenance of software, hardware, "
     "network/telecom included as part of the professional services agreement?",
     ["network", "telecom"]),
    ("Location of Project or Goods Delivery", ["region"]),
    ("Business Unit", ["department"]),
    ("Estimated Monetary Value", ["baseline", "spend"]),
    ("Category/Commodity", ["commodity", "category"]),
    ("Commodity", ["commodity"]),
    ("Material Group", ["material", "group"]),
    ("Vendor", ["vendor"]),
    ("Target Contract Effective Date", ["target", "contract", "effective", "date"]),
    ("Spend Type", ["spend", "type"]),
    ("Does this engagement have any Price Protections?", ["has", "price", "protection"]),
    ("Price Protections", ["price", "protection"]),
    ("Contract Classification", ["contract", "classification"]),
    ("Contract Classification Sub-Category", ["classification", "sub", "category"]),
    ("Contract Classification Commercial Structure", ["classification", "commercial", "structure"]),
    ("Will this engagement be funded by the Business", ["funded", "business"]),
    ("Preparer Notes", ["preparer", "note"]),
    ("Project End Date", ["project", "end", "date"]),
    ("Contract Months", ["contract", "month"]),
    ("Project Start Date", ["contract", "effective", "date"]),
    ("Sourcing Strategy", ["execution", "strategy"]),
    ("Select Event Type", ["event", "type"]),
    ("Have you considered a diverse supplier for this event?", ["considered", "diverse", "supplier"]),
    ("Justification - Diverse Supplier", ["justification", "diverse", "supplier"]),
    ("Related Requisition ID", ["related", "requisition", "id"]),
    ("Related Requisition", ["related", "requisition"]),
    ("Related Sourcing Request ID for Sourcing Pipeline Project", ["sourcing", "pipeline"]),
    ("Related Supplier Request ID", ["supplier", "request", "id"]),
    ("Related Contract", ["contract", "workspace"]),
    ("Description", ["description"]),
    ("Results", ["result"]),
    ("Award Justification", ["award", "justification"]),
]
# Sourcing Request Overview fields, in the exact order shown on the real
# ERP SR Overview screen (per the user's screenshot, 2026-08-14).
#
# computed by running the app's own tokenize_key() against each field's
# real name (customFields entries use "cus_<Name>" -- most split cleanly
# on camelCase boundaries, but several don't, since tokenize_key only
# splits at a lowercase-then-uppercase transition. "GLAccount" has no such
# transition ("GL" is all-caps) so it stays fused into one token
# "glaccount", not "gl"+"account" -- same story for "EXAMPLEID" -> "exampleid",
# "CBDto" -> "cbdto", and the free-text-style boolean question fields
# (e.g. "Areyousubmittingonbehalfofsomeoneels") which have no internal caps
# at all past "cus_" and so tokenize into one long fused word. Candidates
# below match the REAL tokens, not a guess at "natural" word boundaries.
#
# A few fields (Project Status, Due Date, Access Control, Does this
# request relate to BAU..., Origin, Finance Approver) simply aren't
# present anywhere in this response at all -- left with an empty candidate
# list (always blank, honestly) rather than guessing a plausible-looking
# key that might silently pick up the wrong field.
#
# and Target Contract Effective Date both showed the SAME real-UI value
# (02/09/2022 / Wed, 9 Feb, 2022) for this record, and the only date-shaped
# field in the response is cus_ProjectStartDate (an epoch-millisecond
# timestamp, converted by translate_known_code above) -- both fields are
# mapped to it here on that basis. This is an inference from one record,
# not a confirmed distinct-fields case; if a future record shows genuinely
# different values for the two, they'd need separating.
SR_OVERVIEW_FIELDS = [
    ("ID", []),  # not in the response body -- filled in from the URL's own sr_id instead, see below.
    ("Version", ["version"]),
    ("Project Status", []),
    ("Start Date", ["cus", "project", "start", "date"]),
    ("Due Date", []),
    ("Test Project", ["test", "project"]),
    ("Base Language", ["base", "language"]),
    ("Currency", ["currency"]),
    ("Project State", ["project", "state"]),
    ("Sourcing Request Status", ["sourcing", "request", "status"]),
    ("Engagement Type", ["project", "reason"]),
    ("Are you submitting on behalf of someone else?", ["areyousubmittingonbehalfofsomeoneel"]),
    ("Preparer", ["owner"]),
    # cus_OnBehalfOf and cus_OnBehalfOfPhoneNumber (both contain "behalf"
    # as a subset, at the same tier/length) and comes back __AMBIGUOUS__ --
    # blank. Including the "cus" token forces an EXACT match against
    # cus_OnBehalfOf specifically (tier 2 beats the other field's tier 1
    # regardless of tie-breaking by length), same fix applied to Vendor and
    # Cost Center below for the identical reason (cus_ConsideredVendors /
    # cus_CostCenterID are the respective longer siblings).
    ("On Behalf Of", ["cus", "on", "behalf", "of"]),
    ("Location of Project or Goods Delivery", ["region"]),
    ("Business Unit", ["department"]),
    ("Estimated Monetary Value", ["baseline", "spend"]),
    ("Category/Commodity", ["commodity", "category"]),
    ("Vendor", ["cus", "vendor"]),
    ("Access Control", []),
    ("Target Contract Effective Date", ["cus", "project", "start", "date"]),
    ("GL Account", ["glaccount"]),
    ("Is onboarding / purchasing/ Enhancing or maintenance of software, hardware, "
     "network/telecom included as part of the professional services agreement?",
     ["isonboardingpurchasingofsoftwarehard"]),
    ("Cost Center", ["cus", "cost", "center"]),
    # Best-effort match to cus_Budgeted -- close in meaning to the real
    # label but not a confirmed exact match to this specific question.
    # "cus" included to force an exact match over the longer sibling field
    # cus_NotBudgetedJustification (same ambiguity issue as On Behalf
    # Of/Vendor/Cost Center above).
    ("Was this engagement included in the current year's budget?", ["cus", "budgeted"]),
    ("Preparer Notes", ["preparer", "note"]),
    ("Origin", []),
    ("Is this a Change Order or an Amendment to an existing agreement?", ["change"]),
    ("Finance Approver", []),
    ("Description", ["description"]),
]

# Requisition header fields, in the exact order shown on the real ERP
# Requisition "Summary" screen (per the user's screenshot, 2026-07-26).
# Everything NOT in this list belongs at the Line Item level instead (see
# build_req_line_item_rows below), per the user's explicit clarification:
# "1st Screenshot shows the Header Fields [Rest of the fields should be
# shown as Item Level Fields]".
#
# CONFIDENCE NOTE: unlike CW_OVERVIEW_FIELDS/SP_OVERVIEW_FIELDS above,
# these candidate word-sets have NOT been confirmed against a real
# Document Approval API JSON payload -- there's no sandbox available to
# execute the user's requests. They're an educated best-effort guess from the
# label text itself, written using the same word-matching technique so
# they'll still work once the real field names are confirmed, as long as
# the candidate words are adjusted rather than the whole approach.
REQ_OVERVIEW_FIELDS = [
    ("Title", ["title"]),
    # "ProcurementUnit" ("procurement", not "purchasing") -- confirmed
    # value "US" (real UI shows "US Purchasing Unit"; no separate
    # human-readable name for the code is present in either data source,
    # so this shows the bare code "US" until one is found).
    ("Purchasing Unit", ["procurement", "unit"]),
    ("Company Code", ["company", "code"]),
    ("Related Projects", ["related", "project"]),
    ("Processing Agent", ["processing", "agent"]),
    ("Related Sourcing Project ID", ["sourcing", "project", "id"]),
    ("Has the contract related to this purchase received approval through the CW workflow?",
     ["contract", "approval", "workflow"]),
    ("Total Expected Tax", ["total", "expected", "tax"]),
    # as its own field -- the real key is just "TotalCost"/"totalCost"
    # (confirmed value 110,745.38 PHP matches the real UI exactly for a
    # record with $0 tax), so the extra "expected"+"tax" words were
    # excluding the real match entirely.
    ("Total Cost Plus Expected Tax", ["total", "cost"]),
    # matched "activeApproverCount" (a real field on the list item, e.g.
    # value 0) via ordinary partial/subset word matching, showing
    # "Approver: 0" instead of the real approver's name. The real name
    # field is "firstActiveApproverName" -- requiring both "approver" AND
    # "name" excludes the count field (which has no "name" word) while
    # still matching this one (extra words "first"/"active" are fine for
    # a tier-1 partial match).
    ("Approver", ["approver", "name"]),
    ("Estimated Sales Tax", ["estimated", "sales", "tax"]),
    ("Note on Estimated Sales Tax", ["note", "sales", "tax"]),
    ("My Labels", ["label"]),
    ("Deliver To", ["deliver", "to"]),
    ("Need-by Date", ["need", "date"]),
    # via the generic matcher -- see _extract_req_ship_to_postal_address
    # below for why (ambiguous against BillingAddress.PostalCode) and how
    # it's actually sourced instead. Left in this list (with a permanently
    # unmatchable candidate) purely so the row still appears in the right
    # position/order; its value always comes from the override applied
    # right after build_fixed_order_rows runs.
    ("Ship-to Postal Address", ["ship", "postal", "address"]),
    ("Comments", ["comment"]),
    ("Attachments", ["attachment"]),
]


def _build_ship_to_address(ship_to):
    """Formats a flat-data ShipTo/BillingAddress-shaped dict ({Lines, City,
    State, PostalCode, Country: {UniqueName}}) into one display string.
    Shared by the header-level and line-item-level address overrides below
    -- same shape, same formatting, just a different source dict per call
    site."""
    if not isinstance(ship_to, dict):
        return None
    parts = []
    if ship_to.get("Lines"):
        parts.append(ship_to["Lines"])
    city_state = " ".join(p for p in [ship_to.get("City"), ship_to.get("State")] if p)
    if ship_to.get("PostalCode"):
        city_state = f"{city_state} {ship_to['PostalCode']}".strip()
    if city_state:
        parts.append(city_state)
    country = ship_to.get("Country")
    country_code = country.get("UniqueName") if isinstance(country, dict) else None
    if country_code:
        parts.append(country_code)
    return ", ".join(parts) if parts else None


def _extract_req_ship_to_postal_address(data):
    """ 2026-08-15 via AW824286's real payload: there's no
    single header-level "ship to" field in either data source -- it's a
    per-line-item attribute (LineItems[N].ShipTo in the flat Operational
    Reporting data; approval_detail's own lineItems[N].shipTo has only
    name/uniqueName, none of the actual address fields). The generic
    word-matcher can't safely find PostalCode alone either way: that leaf
    key also appears on BillingAddress, an equally-valid sibling match
    with the exact same leaf key, so any candidate word list came back
    "__AMBIGUOUS__" no matter how specific (matching is per-leaf-key, not
    path-aware). This builds the full address (street lines, city, state,
    postal code, country) from the first line item's ShipTo block instead
    of just the postal code, despite the field's real-UI label saying
    "Postal Address" -- for a multi-line requisition with different
    ship-to addresses per line, this only shows the first one, the same
    simplification the real single-value Overview field effectively
    makes."""
    if not isinstance(data, dict):
        return None
    line_items = data.get("LineItems")
    if not isinstance(line_items, list) or not line_items:
        return None
    first = line_items[0]
    ship_to = first.get("ShipTo") if isinstance(first, dict) else None
    return _build_ship_to_address(ship_to)

# Requisition Line Item fields, grouped into the same three sections shown
# on the real ERP "Requisition Details: View Line Item" screen (per the
# user's screenshots 3/4, 2026-07-26): Line Item Details, Accounting (by
# Line Item), Shipping (by Line Item). Charges/Taxes/Comments/Attachments
# are its own small sub-tables on that screen, not simple key-value pairs,
# so they're handled separately in build_req_line_item_rows rather than
# listed here.
#
# CONFIDENCE NOTE: most of these candidate word-sets are still educated
# guesses -- confirmed here is the exact set of fields and their on-screen
# labels/grouping (from the real screenshot). A handful are now CONFIRMED
# REAL 2026-07-26 from an actual line item's raw JSON (via the app's own
# Raw JSON tab / Logs panel): a line item's own "description" key holds a
# NESTED object ({"price": {...}, "shortName": ..., "supplierPartAuxiliaryID":
# ..., "unitOfMeasure": ..., "supplierPartNumber": ..., "description": ...})
# rather than a plain string -- Qty/UOM/Price/Commodity Code/Supplier Part
# Number/Auxiliary ID already resolve correctly through the matcher's
# automatic recursion into nested dicts; "Full Description" needed
# ["description"] (not ["full","description"], since no real key contains
# the word "full") to reach the nested description.description string one
# level down. "Vendor" needed ["supplier"] -- the real top-level key is
# literally "supplier", not "vendor". "Net Amount" dropped to the same
# ["amount"] candidate as "Amount" since no separate netAmount key was
# seen -- expect both rows to show the same value until proven otherwise.
REQ_LINE_ITEM_DETAIL_FIELDS = [
    ("Full Description", ["description"]),
    ("Supplier Part Number", ["supplier", "part", "number"]),
    ("Supplier Part Auxiliary ID", ["supplier", "part", "auxiliary", "id"]),
    ("Qty", ["quantity"]),
    ("UOM", ["unit", "measure"]),
    ("Price", ["price"]),
    ("Discount", ["discount"]),
    ("Net Amount", ["amount"]),
    ("Amount", ["amount"]),
    ("Commodity Code", ["commodity", "code"]),
    ("Material Group", ["material", "group"]),
    ("Vendor", ["supplier"]),
    ("Contact", ["contact"]),
    ("Payment Terms", ["payment", "term"]),
    ("Purch Org", ["purchase", "org"]),
    ("Line Item Text", ["item", "text"]),
    ("Contract", ["contract"]),
    ("Expected Tax Amount", ["expected", "tax", "amount"]),
    ("Coverage Start Date", ["coverage", "start", "date"]),
    ("Coverage End Date", ["coverage", "end", "date"]),
    ("Item Classification", ["item", "classification"]),
    ("Additional Remarks for ERP", ["additional", "remark"]),
]
# Raw JSON tab): a line item's real keys are "accountCategory" (NOT
# "accountAssignment" -- {"uniqueName": "K", "description": "Cost center"}),
# "generalLedger" (NOT "glAccount" -- {"uniqueName": ..., "generalLedgerDescription": ...}),
# "billingAddress" (NOT "billTo" -- {"uniqueName": ..., "name": ...}),
# "purchaseOrg" (NOT "purchasingOrg"), and "needBy" (NOT "needByDate").
# Each of these confirmed dict-shaped fields needs its code+description
# combined into the ERP's own "CODE (Description)" display format -- handled
# by refine_req_line_item_rows below, not by the generic matcher alone.
REQ_LINE_ITEM_ACCOUNTING_FIELDS = [
    ("Account Assignment", ["account", "category"]),
    ("Item Category", ["item", "category"]),
    ("Account Type", ["account", "type"]),
    ("Bill To", ["billing", "address"]),
    ("Cost Center", ["cost", "center"]),
    ("GL Account", ["general", "ledger"]),
    ("Internal Order", ["internal", "order"]),
]
REQ_LINE_ITEM_SHIPPING_FIELDS = [
    ("Ship To", ["ship", "to"]),
    ("Deliver To", ["deliver", "to"]),
    ("Need-by Date", ["need", "by"]),
    ("Deliver To Floor Suite", ["floor", "suite"]),
    ("Deliver To Phone Number", ["deliver", "phone", "number"]),
    ("Ship-to Postal Address", ["ship", "postal", "address"]),
    ("Purchase Group", ["purchase", "group"]),
]


def _req_line_item_money(flat_item, key):
    """flat_item's money fields ("Amount", "Description.Price", etc.) are
    each their own dict ({Amount, Currency: {UniqueName}}) -- and picking
    them via the generic recursive matcher is exactly what caused "Net
    Amount"/"Amount" to come back "__AMBIGUOUS__": both share the literal
    candidate word "amount", and the matcher finds it at MULTIPLE tied-score
    nesting depths (the top-level "Amount" key itself, plus the same word
    again one level inside "Description.Price.Amount", "OriginalPrice.Amount",
    "BasePrice.Amount", ...) with no way to know which one the label
    actually means. This reads the exact named top-level key directly
    instead, sidestepping the ambiguity entirely."""
    if not isinstance(flat_item, dict):
        return None
    money = flat_item.get(key)
    if not isinstance(money, dict):
        return None
    amount = money.get("Amount")
    if amount in (None, ""):
        return None
    currency = money.get("Currency")
    currency_code = currency.get("UniqueName") if isinstance(currency, dict) else None
    return f"{amount} {currency_code}".strip() if currency_code else str(amount)


# compared field-by-field against the real ERP UI's Line Item Details /
# Accounting / Shipping screenshots (per the user's report "Check the line
# item details on UI and Application, some fields are missing"):
#
# Approval detail's own lineItems[N] (camelCase, what build_req_line_item_rows
# was matching against exclusively before this fix) is far sparser than the
# flat Operational Reporting data's LineItems[N] (PascalCase) -- it has NO
# materialGroup, contact, paymentTerms, or address-level shipTo fields at
# all, and its lone "amount"/"description" keys collide with same-named keys
# nested deeper in the SAME object (item.description.price.amount vs
# item.amount; item.description.description vs item.accountCategory.description),
# which is what made the generic word-matcher return "__AMBIGUOUS__" (blank)
# for "Full Description", "Net Amount", and "Amount" even though a value
# technically existed.
#
# The flat item has real values for all of these except Deliver To Floor
# Suite and Deliver To Phone Number, which aren't present under any key in
# either source seen so far -- those two are left unfixed here rather than
# guessed; if the real UI's "10F" / "63123456789" live somewhere in the raw
# JSON that hasn't been pasted yet, they need to be found there first.
def _req_line_item_overrides(flat_item):
    """Returns {label: value} for line-item fields that need to be sourced
    from the flat data's LineItems[N] instead of (or in addition to) the
    generic matcher's pass over the Document Approval lineItems[N] object
    -- applied in build_req_line_item_rows only where the generic match
    came back blank, so any field that already works keeps working exactly
    as before."""
    if not isinstance(flat_item, dict):
        return {}
    overrides = {}

    full_desc = flat_item.get("Description.Description")
    if full_desc:
        overrides["Full Description"] = full_desc

    net_amount = _req_line_item_money(flat_item, "Amount")
    if net_amount:
        overrides["Net Amount"] = net_amount
        overrides["Amount"] = net_amount

    payment_terms = flat_item.get("PaymentTerms")
    if isinstance(payment_terms, dict) and payment_terms.get("UniqueName"):
        overrides["Payment Terms"] = payment_terms["UniqueName"]

    # Best-effort, not independently confirmed against a distinct source
    # field: neither API response has a literal "contact" field on the
    # line item -- the real UI's value ("MICROSOFT CORPORATION (A)") was
    # identical to the Vendor/Supplier name in the one real example seen,
    # so that's reused here. Flag to the user if a case ever shows Contact
    # differing from Vendor.
    supplier = flat_item.get("Supplier")
    if isinstance(supplier, dict) and supplier.get("Name"):
        overrides["Contact"] = supplier["Name"]

    # Best-effort, not independently confirmed: neither API response has a
    # literal "materialGroup"/"MaterialGroup" field -- the real UI's value
    # ("M410002 (REAL ESTATE & BIZ SVCS:FLEET MANAGEMENT)") lines up with
    # CommodityCode's own UniqueName + description in the one real example
    # seen, so that pairing is reused here.
    commodity_code = flat_item.get("CommodityCode")
    commodity_desc = flat_item.get("Description.CommonCommodityCode")
    code = commodity_code.get("UniqueName") if isinstance(commodity_code, dict) else None
    desc = commodity_desc.get("Name") if isinstance(commodity_desc, dict) else None
    if code:
        overrides["Material Group"] = f"{code} ({desc})" if desc and desc != code else code

    ship_to_address = _build_ship_to_address(flat_item.get("ShipTo"))
    if ship_to_address:
        overrides["Ship-to Postal Address"] = ship_to_address

    return overrides


# Cross-document link candidates, tried in priority order via
# matcher.find_linked_document -- multiple word-sets instead of a single
# guess, since the real underlying field name for these links hasn't been
# confirmed against raw JSON (unlike the task Document column, which was).
# A Contract's "Predecessor Project" points backward to the
# Sourcing Project it came from.
PREDECESSOR_CANDIDATE_SETS = [
    ["predecessor", "project"],
    ["predecessor"],
    ["source", "project"],
    ["originating", "project"],
    ["sourcing", "project"],
    ["project", "id"],
]
# A Sourcing Project's "Follow On Document" points forward to the CW (or
# key shape seen on at least one record (a map of {docId: title}).
FOLLOW_ON_CANDIDATE_SETS = [
    ["follow", "on", "project"],
    ["follow", "on", "document"],
    ["follow", "on"],
]
GENERIC_DETAILS_WORDS = re.compile(r"\bdetails?\b|\beverything\b|\bfull\s*record\b|\ball\s*fields?\b", re.I)
CREATOR_SEARCH_PATTERN = re.compile(
    r"\bcreated?\s*by\b|\bby\s+creator\b|\bsearch\s*by\s*creator\b|"
    r"\b(?:cws?|contracts?|sourcing\s*projects?|sps?|wss?|sourcing\s*requests?|srs?|requisitions?|aws?)\s+by\b",
    re.I)
SP_CONTEXT_WORDS = re.compile(r"\bsourcing\s*project(s)?\b|\bsp(s)?\b|\bws(s)?\b", re.I)
REQ_CONTEXT_WORDS = re.compile(r"\brequisitions?\b|\baws?\b", re.I)
YEAR_PATTERN = re.compile(r"\b(20\d{2})\b")
MONTH_NAMES = {
    1: "January", 2: "February", 3: "March", 4: "April", 5: "May", 6: "June",
    7: "July", 8: "August", 9: "September", 10: "October", 11: "November", 12: "December",
}
MONTH_PATTERN = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b", re.I)
MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

SESSION_COOKIE = "ERP_session"
MAX_RECENT = 5

# In-memory per-session state -- fine for a first slice; a real deployment
# would move this to Redis or similar so state survives a backend restart
# and works across multiple server processes.
SESSIONS: dict[str, dict] = {}


def _new_conversation() -> dict:
    now = time.time()
    return {"title": None, "history": [], "last_cw_id": None, "cw_cache": {},
            "last_sp_id": None, "sp_cache": {},
            "last_sr_id": None, "sr_cache": {},
            "last_req_id": None, "req_cache": {}, "req_approval_cache": {},
            "last_po_id": None, "po_cache": {}, "module": None,
            "last_search_ids": [], "last_search_type": None,
            # CONFIRMED 2026-08-14: a CW's own "Predecessor Project" field
            # doesn't reliably resolve via PREDECESSOR_CANDIDATE_SETS
            # against real data (guessed field names, never confirmed) --
            # a real user report showed a Sourcing Project's "Follow On
            # Document" correctly linking forward to its CW, but the CW
            # side showed no reciprocal link back. Rather than keep
            # guessing field names, this records the real, confirmed
            # relationship the moment it's seen from the SP side (SP's own
            # "Follow On Document" field naming a CW) -- keyed by cw_id, so
            # the CW panel can look itself up here as a fallback. Precise
            # by construction (only set from a real observed link, never
            # from "whatever was last viewed"), unlike reusing last_sp_id.
            "known_predecessors": {},
            "created_at": now, "updated_at": now}


def get_session(session_id: str) -> dict:
    if session_id not in SESSIONS:
        conv_id = str(uuid.uuid4())
        SESSIONS[session_id] = {
            "recent": [],  # document-lookup history (separate from conversation history)
            "conversations": {conv_id: _new_conversation()},
            "active_conversation_id": conv_id,
            # Real per-user login, on hold -- see config.AUTH_MODE. None
            # until a real login sets it (only possible when AUTH_MODE is
            # "sso" or "credentials"); get_identity() below is what
            # everything else should call, since it also handles the
            # AUTH_MODE="off" fallback to the static stub identity.
            "identity": None,
            # CSRF state for the SSO redirect round-trip -- set right
            # before redirecting to the identity provider, checked back on
            # /auth/callback, then discarded either way.
            "sso_state": None,
        }
    return SESSIONS[session_id]


def get_identity(session: dict):
    """The one place everything else should read the logged-in identity
    from. While config.AUTH_MODE is "off" (the default -- see config.py),
    this always returns the static MY_IDENTITY_* stub, so every caller
    behaves exactly as it did before real login existed. Once AUTH_MODE is
    "sso" or "credentials", this returns whatever the person actually
    logged in as (or None if they haven't yet -- callers on a page route
    should already be redirecting to /login in that case)."""
    identity = session.get("identity")
    if identity:
        return identity
    if config.AUTH_MODE == "off":
        return {"user_id": config.MY_IDENTITY_ID, "display_name": config.MY_IDENTITY_NAME}
    return None


def get_identity_with_groups(session: dict) -> dict:
    """Same identity get_identity() returns, plus real SCIM group
    membership attached under "groups" -- needed by access_policy's
    checks. Resolved once per session and cached (session["resolved_groups"]),
    not re-fetched on every message, since SCIM's own token/rate-limit
    costs are the same as every other module here.

    identity["groups"] is None if group membership couldn't be resolved
    at all (SCIM not configured, or the lookup failed) -- deliberately
    NOT an empty list, so access_policy can tell "confirmed zero groups"
    apart from "couldn't check" and fail closed only on the latter.

    DISABLED 2026-08-01: skips the SCIM call entirely while
    access_policy.ENFORCEMENT_ENABLED is False (see that file's comment --
    ERP's SCIM token endpoint is currently rejecting this application, a
     is pending). Without this early return, every single
    lookup would still pay for a doomed SCIM round-trip (both anIds,
    every message) even though nothing reads the result while enforcement
    is off -- this keeps every module's response time back to normal in
    the meantime."""
    if not access_policy.ENFORCEMENT_ENABLED:
        return get_identity(session)

    identity = get_identity(session)
    if not identity or not identity.get("user_id"):
        return identity

    identity = dict(identity)
    if session.get("resolved_groups_for") == identity["user_id"]:
        identity["groups"] = session.get("resolved_groups")
        return identity

    if not scim_client.credentials_configured():
        logger.warning("Access policy: SCIM isn't configured (EDAA_SCIM_* in .env) -- "
                        "access-controlled modules will deny by default until it is.")
        identity["groups"] = None
        return identity

    result = scim_client.login_lookup(identity["user_id"])
    if result["status"] == "ok":
        session["resolved_groups_for"] = identity["user_id"]
        session["resolved_groups"] = result["groups"]
        identity["groups"] = result["groups"]
        logger.info(f"Access policy: resolved groups for {identity['user_id']} -> {result['groups']}")
    else:
        logger.warning(f"Access policy: could not resolve groups for {identity['user_id']} -- "
                        f"{result.get('message')}")
        identity["groups"] = None
    return identity


def identity_first_name(session: dict) -> str:
    if config.AUTH_MODE == "off":
        # Preserves the EDAA_MY_DISPLAY_NAME override, same as before
        # real login existed, rather than always deriving from the full name.
        return config.MY_DISPLAY_NAME
    identity = get_identity(session)
    if not identity or not identity.get("display_name"):
        return ""
    return identity["display_name"].split()[0]


def get_active_conversation(session: dict) -> dict:
    return session["conversations"][session["active_conversation_id"]]


def record_turn(conv: dict, user_text: str, result: dict):
    if conv["title"] is None:
        conv["title"] = user_text[:80]
    conv["history"].append({"user_text": user_text, "result": result})
    conv["updated_at"] = time.time()


def get_or_create_session_id(request: Request):
    """Returns (session_id, cookie_to_set_or_None). Caller is responsible
    for setting the cookie on whatever response object it actually
    returns -- setting it on an injected Response parameter has no effect
    if the route then returns a different response object (e.g. a
    TemplateResponse), which is exactly the bug this signature avoids."""
    session_id = request.cookies.get(SESSION_COOKIE)
    new_session = not session_id or session_id not in SESSIONS
    if new_session:
        session_id = str(uuid.uuid4())
    get_session(session_id)
    return session_id, new_session


def apply_session_cookie(response, session_id: str, is_new: bool):
    if is_new:
        response.set_cookie(SESSION_COOKIE, session_id, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 7)
    return response


def record_recent(session: dict, doc_id: str, title: str):
    session["recent"] = [r for r in session["recent"] if r["id"] != doc_id]
    session["recent"].insert(0, {"id": doc_id, "title": title})
    session["recent"] = session["recent"][:MAX_RECENT]


def fetch_cw_cached(conv: dict, cw_id: str) -> dict:
    if cw_id in conv["cw_cache"]:
        return conv["cw_cache"][cw_id]
    result = cw_client.get_contract_workspace(cw_id)
    if result["status"] == "ok":
        conv["cw_cache"][cw_id] = result
    return result


def fetch_sp_cached(conv: dict, sp_id: str) -> dict:
    if sp_id in conv["sp_cache"]:
        return conv["sp_cache"][sp_id]
    result = sp_client.get_sourcing_project(sp_id)
    if result["status"] == "ok":
        conv["sp_cache"][sp_id] = result
    return result


def fetch_sr_cached(conv: dict, sr_id: str, year=None) -> dict:
    """ 2026-08-14: tries the direct by-id Workspace endpoint
    first (fast, single call) -- falls back to the older date-range scan
    only if those credentials aren't configured or the direct lookup
    doesn't come back ok (e.g. this SR predates that endpoint's coverage,
    or the new credentials aren't set up yet)."""
    if sr_id in conv["sr_cache"]:
        return conv["sr_cache"][sr_id]
    result = None
    if sr_client.approval_credentials_configured():
        result = sr_client.get_sourcing_request_workspace(sr_id)
    if not result or result["status"] != "ok":
        logger.info(f"[{sr_id}] Workspace endpoint didn't return ok "
                    f"(status={result.get('status') if result else 'not attempted'}) -- falling back to the "
                    f"year-scan lookup.")
        result = sr_client.get_sourcing_request_by_id(sr_id, year)
    if result["status"] == "ok":
        conv["sr_cache"][sr_id] = result
    return result


def _extract_approval_detail_created_ms(approval_detail):
    """Best available proxy for a requisition's created date -- needed to
    retarget the flat Operational Reporting fetch's required <=31-day
    createdDate window when the requisition is older than
    get_requisition_by_id's default last-29-days lookup. 
    2026-08-15 via AW824138 (created 2026-07-10, well outside that
    window, so the flat fetch silently returned not_found and every
    field it normally supplies -- Purchasing Unit, Company Code, Spend
    ID, etc. -- came back blank even though the Document Approval detail
    fetched fine): submitDate is present and lines up almost exactly with
    the earliest "Copied" entry in records (24 seconds apart in that real
    example), so it's used first; the earliest records[].date is the
    fallback if submitDate is ever missing."""
    if not isinstance(approval_detail, dict):
        return None
    submit_date = approval_detail.get("submitDate")
    if isinstance(submit_date, (int, float)):
        return submit_date
    records = approval_detail.get("records")
    if isinstance(records, list):
        dates = [r.get("date") for r in records if isinstance(r, dict) and isinstance(r.get("date"), (int, float))]
        if dates:
            return min(dates)
    return None


def fetch_req_cached(conv: dict, req_id: str, approval_detail=None) -> dict:
    if req_id in conv["req_cache"]:
        return conv["req_cache"][req_id]
    result = req_client.get_requisition_by_id(req_id)
    if result["status"] == "not_found" and approval_detail:
        # See _extract_approval_detail_created_ms docstring -- the default
        # window missed it; retry once around the requisition's real
        # created date instead of leaving all its business fields blank.
        created_ms = _extract_approval_detail_created_ms(approval_detail)
        if created_ms:
            created_dt = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)
            retry_from = (created_dt - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            retry_to = (created_dt + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            retry_result = req_client.get_requisition_by_id(req_id, retry_from, retry_to)
            logger.info(f"[{req_id}] Flat data not found in the default 29-day window -- retried around "
                        f"{created_dt.date()} (from the approval detail's own dates), "
                        f"got status={retry_result.get('status')}.")
            if retry_result.get("status") == "ok":
                result = retry_result
    if result["status"] == "ok":
        conv["req_cache"][req_id] = result
    return result


def fetch_po_cached(conv: dict, po_id: str) -> dict:
    if po_id in conv["po_cache"]:
        return conv["po_cache"][po_id]
    result = po_client.get_po_detail(po_id)
    if result["status"] == "ok":
        conv["po_cache"][po_id] = result
    return result


def fetch_req_approval_cached(conv: dict, req_id: str) -> dict:
    """Full header/line-item/approval-flow detail from the Document
    Approval API, cached per-conversation like fetch_req_cached. Kept
    entirely separate from req_cache (the flat Operational Reporting
    export) -- a lookup failure here (e.g. credentials not yet configured,
    or the AW-number not found in that API's own requisitions list)
    shouldn't prevent the older reporting-based data from still working."""
    if req_id in conv["req_approval_cache"]:
        return conv["req_approval_cache"][req_id]
    if not req_client.approval_credentials_configured():
        logger.warning(
            f"[{req_id}] Document Approval API not configured -- "
            f"EDAA_DOC_APPROVAL_CLIENT_ID/CLIENT_SECRET/TOKEN_API_KEY/API_KEY "
            f"(and EDAA_PROC_REPORT_REALM) must all be set for the richer "
            f"Overview/Line Items/Approval Flow view to appear -- falling back to "
            f"the flat Operational Reporting view for now."
        )
        return {"status": "not_configured",
                "message": "Document Approval lookups need EDAA_DOC_APPROVAL_* set in the environment."}
    result = req_client.get_full_requisition_detail(req_id)
    if result["status"] == "ok":
        conv["req_approval_cache"][req_id] = result
        logger.info(f"[{req_id}] Document Approval API detail fetched OK.")
    else:
        logger.warning(f"[{req_id}] Document Approval API lookup failed ({result.get('status')}): "
                        f"{result.get('message')}")
    return result


def extract_doc_title(data: dict, fallback: str) -> str:
    """Different ERP views use different field names for the same
    concept -- CW/SP call it 'title', Sourcing Request's view has no such
    field and uses 'Description' instead (confirmed: no Title or
    InternalId exists in that view's real schema)."""
    for key in ("title", "Description", "description"):
        val = matcher.extract_display_value(data.get(key))
        if val:
            return val
    return fallback


def parse_creator_and_period(text: str):
    """Extracts (creator_name, year, month) from something like 'CWs created
    by Jane Doe in June 2026' or 'contracts by Jane Doe in 2026'."""
    year_match = YEAR_PATTERN.search(text)
    year = int(year_match.group(1)) if year_match else None
    month_match = MONTH_PATTERN.search(text)
    month = MONTH_MAP.get(month_match.group(1)[:3].lower()) if month_match else None

    name_text = text
    name_text = re.sub(r"\bcws?\b|\bcontracts?\b|\bsourcing\s*project(s)?\b|\bsp(s)?\b|\bws(s)?\b|\brequisitions?\b|\baws?\b", " ", name_text, flags=re.I)
    name_text = re.sub(r"\bcreated?\s*by\b|\bby\s+creator\b|\bsearch\s*by\s*creator\b|\bby\b", " ", name_text, flags=re.I)
    if year_match:
        name_text = name_text.replace(year_match.group(1), " ")
    if month_match:
        name_text = name_text.replace(month_match.group(0), " ")
    name_text = re.sub(r"\bin\b", " ", name_text, flags=re.I)
    creator_name = re.sub(r"\s+", " ", name_text).strip()
    return creator_name, year, month


def parse_supplier_and_year(text: str):
    """Extracts (supplier_name, year) from something like "What's the spend
    against the Supplier 'Hudson Modeling Limited (W)' in 2026" or "spend on
    Requisitions where the supplier is Accenture in 2026". Quoted names
    (either quote style) are tried first since they're unambiguous even
    when the name itself contains punctuation like "(W)"; unquoted names
    fall back to a word-boundary heuristic that stops at "in/for <year>" or
    end of sentence."""
    year_match = YEAR_PATTERN.search(text)
    year = int(year_match.group(1)) if year_match else None

    quoted = re.search(r"supplier\b\s*(?:is|=|:)?\s*['‘’\"]([^'‘’\"]+)['‘’\"]", text, re.I)
    if quoted:
        return quoted.group(1).strip(), year

    m = re.search(
        r"\bsupplier\b\s*(?:is|=|:)?\s*([A-Za-z0-9&.,'()\-\s]+?)"
        r"(?:\s+in\s+\d{4}\b|\s+for\s+\d{4}\b|\s+for\s+the\s+year\b|[.?!]|$)",
        text, re.I,
    )
    if m:
        name = m.group(1).strip(" .,")
        if name:
            return name, year
    return None, year


def answer_creator_search(creator_name: str, year, month) -> dict:
    if not year:
        return {"type": "text", "text": "I can search Contracts by creator and year (e.g. \"CWs created by Jane Doe in June 2026\") -- a year is required."}
    if not creator_name:
        return {"type": "text", "text": "I didn't catch who to search for -- try \"CWs created by <name> in <year>\"."}

    result = cw_client.find_contracts_by_creator(creator_name, year, month)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    period_label = f"{MONTH_NAMES[month]} {year}" if month else str(year)
    if not matches:
        suggestions = result.get("suggestions") or []
        if suggestions:
            options = [f"Contracts created by {name} in {period_label}" for name in suggestions]
            return {
                "type": "disambiguation",
                "prompt": f"I didn't find an exact match for \"{creator_name}\" -- did you mean one of these?",
                "options": options,
            }
        msg = f"Found 0 contracts created by {creator_name} in {period_label}."
        if result.get("partial"):
            msg += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
        return {"type": "text", "text": msg}

    options = []
    for r in matches[:15]:
        cid = r.get("contractId") or r.get("ContractId") or "?"
        title = matcher.extract_display_value(r.get("title")) or ""
        options.append(f"{cid} \u2014 {title}")
    intro = f"Found {len(matches)} contract(s) created by {creator_name} in {period_label}."
    if result.get("partial"):
        intro += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def answer_sp_creator_search(creator_name: str, year, month) -> dict:
    if not year:
        return {"type": "text", "text": "I can search Sourcing Projects by creator and year (e.g. \"Sourcing Projects created by Jane Doe in June 2026\") -- a year is required."}
    if not creator_name:
        return {"type": "text", "text": "I didn't catch who to search for -- try \"Sourcing Projects created by <name> in <year>\"."}

    result = sp_client.find_sourcing_projects_by_creator(creator_name, year, month)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    period_label = f"{MONTH_NAMES[month]} {year}" if month else str(year)
    if not matches:
        msg = f"Found 0 sourcing projects created by {creator_name} in {period_label}."
        if result.get("partial"):
            msg += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
        return {"type": "text", "text": msg}

    options = []
    for r in matches[:15]:
        sid = r.get("_sp_id") or r.get("internalId") or "?"
        title = matcher.extract_display_value(r.get("title")) or ""
        options.append(f"{sid} \u2014 {title}")
    intro = f"Found {len(matches)} sourcing project(s) created by {creator_name} in {period_label}."
    if result.get("partial"):
        intro += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def answer_sr_date_search(year, month) -> dict:
    result = sr_client.find_sourcing_requests_by_date(year, month)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    actual_year = year or datetime.now(timezone.utc).year
    period_label = f"{MONTH_NAMES[month]} {actual_year}" if month else str(actual_year)
    if not matches:
        return {"type": "text", "text": f"Found 0 sourcing requests created in {period_label} (scanned {result['total_scanned']} updated records)."}

    options = []
    for r in matches[:15]:
        pid = r.get("ProjectId") or "?"
        desc = matcher.extract_display_value(r.get("Description")) or ""
        options.append(f"{pid} \u2014 {desc}")
    intro = f"Found {len(matches)} sourcing request(s) created in {period_label}."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def _req_options_from_matches(matches):
    options = []
    for r in matches[:15]:
        rid = r.get("UniqueName") or "?"
        # field is "Name" (already relied on for the Orders/Receipts tabs'
        # own title -- data.get("Name")) -- "Description"/"Title" are kept
        # as fallbacks but were the reason every requisition search result
        # showed a bare id with nothing after it.
        desc = matcher.extract_display_value(r.get("Name") or r.get("Description") or r.get("Title")) or ""
        options.append(f"{rid} \u2014 {desc}")
    return options


def answer_req_creator_search(conv: dict, creator_name: str, year, month) -> dict:
    if not creator_name:
        return {"type": "text", "text": "I didn't catch who to search for -- try \"Requisitions created by <name> in <year>\"."}

    result = req_client.find_requisitions_by_preparer(creator_name, year, month)
    if result["status"] == "ambiguous_name":
        conv["pending_name_search"] = {"kind": "req_creator", "year": year, "month": month}
        return {"type": "disambiguation", "prompt": f"\"{creator_name}\" matches more than one person -- which one did you mean?",
                "options": result["candidates"]}
    if result["status"] == "name_not_mapped":
        return {"type": "text", "text": result["message"]}
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    cache_req_matches(conv, matches)
    period_label = f"{MONTH_NAMES[month]} {year}" if (year and month) else (str(year) if year else "the last ~30 days")
    if not matches:
        return {"type": "text", "text": f"Found 0 requisitions for {creator_name} in {period_label}."}

    options = _req_options_from_matches(matches)
    intro = f"Found {len(matches)} requisition(s) for {creator_name} in {period_label}."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


# ---------------------------------------------------------------- Sidebar preset tags
# Clickable equivalents of the chat commands above, using the app's own
# configured identity (MY_IDENTITY_NAME/MY_IDENTITY_ID) instead of typed
# "My X" navigation, per their explicit spec (2026-07-26). Several of
# these are intentionally not wired up yet -- see run_tag_search's
# (Sourcing Requests) or a materially more expensive scan (approval-
# pending across every Contract) that shouldn't be built blind.
# moduleKey matches the sidebar nav's own data-module values (req/po/cw/
# sp/sr) so the frontend can nest each group directly under its module's
# nav item instead of a separate flat "Tags" section -- moved there
# 2026-07-26 per the user's request to reduce sidebar clutter.
TAG_DEFINITIONS = [
    ("req", "Requisition(s)", [
        ("my_reqs", "#MyReqs"),
        ("reqs_pending_approval", "#Reqs - Pending for my Approval"),
        ("my_reqs_ordered", "#MyReqs - Ordered"),
        ("my_reqs_received", "#MyReqs - Received"),
    ]),
    ("po", "Purchase Order(s)", [
        ("my_pos", "#MyPOs"),
    ]),
    ("cw", "Contract", [
        ("my_contracts", "#MyContracts"),
        ("contracts_pending_approval", "#Contracts - Pending for My Approval"),
    ]),
    ("sp", "Sourcing Project(s)", [
        ("my_sourcing_projects", "#MySourcingProjects"),
    ]),
    ("sr", "Sourcing Request(s)", [
        ("my_sourcing_requests", "#MySourcingRequest"),
    ]),
]
TAG_LABELS = {key: label for _, _, tags in TAG_DEFINITIONS for key, label in tags}

_NOT_WIRED_TAGS = {
    "reqs_pending_approval": "Needs a confirmed way to find requisitions awaiting your specific approval -- either "
                              "a server-side filter on the Document Approval API's list (untested) or a scan of "
                              "recent requisitions' approval steps.",
    "my_reqs_received": "Whether a requisition has a recorded goods receipt only shows up in its own Document "
                         "Approval detail (the History tab's records), which needs one extra API call PER "
                         "requisition to check -- with #MyReqs already returning 100+ matches, that's a slow, "
                         "rate-limit-risky scan to run on every click. Let me know if you want it built anyway "
                         "(it would need a cap on how many are checked), or if there's a cheaper bulk signal I'm "
                         "missing.",
    "my_pos": "No confirmed Purchase Order data source exists yet in this app -- see the 'PO <number>' command, "
              "which is still exploratory.",
    "contracts_pending_approval": "No server-side approver filter exists for Contracts -- this would mean "
                                   "scanning every CW in the org, then fetching each one's approval task "
                                   "individually, a much heavier operation worth confirming you want before it's built.",
    "my_sourcing_requests": "Needs the real field name that holds who created a Sourcing Request -- not yet "
                             "confirmed against a real record the way Requisitions' Preparer/Requester fields are.",
}


def _my_req_scan(identity: dict) -> dict:
    """Shared behind #MyReqs and its Ordered/Submitted refinements -- each
    sub-tag re-runs this same current-month preparer scan and filters
    further client-side, rather than needing a separate API call shape per
    refinement."""
    if not identity or not identity.get("user_id"):
        return {"status": "error", "message": "No identity is configured yet."}
    access = access_policy.check_module_access(identity, "req")
    if not access["allowed"]:
        return {"status": "error", "message": access_policy.denied_response("req", access["reason"])["text"]}
    now = datetime.now(timezone.utc)
    return req_client.find_requisitions_by_preparer(identity["user_id"], now.year, now.month)


def _req_creator_results(conv: dict, matches: list, description: str) -> dict:
    cache_req_matches(conv, matches)
    if not matches:
        return {"type": "text", "text": f"Found 0 {description}."}
    options = _req_options_from_matches(matches)
    intro = f"Found {len(matches)} {description}."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def _answer_my_reqs_ordered(conv: dict, identity: dict) -> dict:
    scan = _my_req_scan(identity)
    if scan.get("status") != "ok":
        return {"type": "text", "text": scan.get("message", "Something went wrong.")}
    # detail fetch (get_requisition_by_id, used by the Orders tab) -- NOT
    # yet confirmed on this BULK preparer-scan shape specifically, which
    # may return a slimmer per-record shape without nested LineItems at
    # all. Logging exactly what's seen here so a real "0 results" can be
    # told apart from this filter silently missing the field on this view.
    matches = scan["matches"]
    with_line_items = [r for r in matches if isinstance(r.get("LineItems"), list) and r["LineItems"]]
    logger.info(f"#MyReqs - Ordered: {len(matches)} requisition(s) scanned, {len(with_line_items)} have a "
                f"non-empty LineItems array"
                + (f"; first match's top-level keys: {sorted(matches[0].keys())}" if matches else "")
                + (f"; first LineItems entry's keys: {sorted(with_line_items[0]['LineItems'][0].keys())}"
                   if with_line_items and isinstance(with_line_items[0]["LineItems"][0], dict) else ""))
    filtered = [
        r for r in matches
        if isinstance(r.get("LineItems"), list)
        and any(isinstance(li, dict) and li.get("OrderID") for li in r["LineItems"])
    ]
    return _req_creator_results(conv, filtered, "of your requisitions with a Purchase Order already created")


def run_tag_search(conv: dict, tag_key: str, identity: dict = None) -> dict:
    if tag_key == "my_reqs":
        result = answer_my_requisitions(conv, identity)
    elif tag_key == "my_reqs_ordered":
        result = _answer_my_reqs_ordered(conv, identity)
    elif tag_key == "my_contracts":
        result = _answer_my_contracts(identity)
    elif tag_key == "my_sourcing_projects":
        result = _answer_my_sourcing_projects(identity)
    elif tag_key in _NOT_WIRED_TAGS:
        return {"type": "text", "text": f"{TAG_LABELS.get(tag_key, tag_key)} isn't wired up yet -- {_NOT_WIRED_TAGS[tag_key]}"}
    else:
        return {"type": "text", "text": "Unknown tag."}

    if result.get("type") == "creator_results":
        search_type = {"my_contracts": "cw", "my_sourcing_projects": "sp"}.get(tag_key, "req")
        conv["last_search_ids"] = [opt.split(" — ")[0].strip() for opt in result["options"]]
        conv["last_search_type"] = search_type
        conv["module"] = search_type
        conv["last_cw_id"] = None
        conv["last_sp_id"] = None
        conv["last_sr_id"] = None
        conv["last_req_id"] = None
    return result


def _answer_my_contracts(identity: dict) -> dict:
    if not identity or not identity.get("display_name"):
        return {"type": "text", "text": "No identity is configured yet."}
    access = access_policy.check_module_access(identity, "cw")
    if not access["allowed"]:
        return access_policy.denied_response("cw", access["reason"])
    my_name = identity["display_name"]
    if not cw_client.credentials_configured():
        return {"type": "text", "text": "Contract lookups need EDAA_CW_* set in the environment."}
    scan = cw_client.find_contracts_by_creator(my_name)
    if scan["status"] != "ok":
        return {"type": "text", "text": scan.get("message", "Something went wrong.")}
    matches = scan["matches"]
    if not matches:
        msg = f"Found 0 contracts for {my_name}."
        if scan.get("partial"):
            msg += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
        return {"type": "text", "text": msg}
    options = []
    for r in matches[:15]:
        cid = r.get("contractId") or r.get("ContractId") or "?"
        title = matcher.extract_display_value(r.get("title")) or ""
        options.append(f"{cid} — {title}")
    intro = f"Found {len(matches)} contract(s) for {my_name}."
    if scan.get("partial"):
        intro += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def _answer_my_sourcing_projects(identity: dict) -> dict:
    if not identity or not identity.get("display_name"):
        return {"type": "text", "text": "No identity is configured yet."}
    access = access_policy.check_module_access(identity, "sp")
    if not access["allowed"]:
        return access_policy.denied_response("sp", access["reason"])
    my_name = identity["display_name"]
    if not sp_client.credentials_configured():
        return {"type": "text", "text": "Sourcing Project lookups need EDAA_SPM_* set in the environment."}
    now = datetime.now(timezone.utc)
    scan = sp_client.find_sourcing_projects_by_creator(my_name, now.year)
    if scan["status"] != "ok":
        return {"type": "text", "text": scan.get("message", "Something went wrong.")}
    matches = scan["matches"]
    if not matches:
        msg = f"Found 0 sourcing projects for {my_name} in {now.year}."
        if scan.get("partial"):
            msg += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
        return {"type": "text", "text": msg}
    options = []
    for r in matches[:15]:
        sid = r.get("_sp_id") or r.get("internalId") or "?"
        title = matcher.extract_display_value(r.get("title")) or ""
        options.append(f"{sid} — {title}")
    intro = f"Found {len(matches)} sourcing project(s) for {my_name} in {now.year}."
    if scan.get("partial"):
        intro += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def answer_my_requisitions(conv: dict, identity: dict) -> dict:
    # NOTE 2026-07-26: this used to key off config.ERP_USER, but that's
    # the 2-legged-OAuth impersonation user for CW/SP/SR API calls (a
    # service/API concept), NOT the person's own ERP user ID -- those
    # are two different things and using the wrong one here would silently
    # match nothing (or the wrong person) against a document's own
    # Preparer/Requester field.
    # UPDATED 2026-07-31: reads whatever get_identity(session) resolves to
    # -- the static MY_IDENTITY_* stub while AUTH_MODE="off", or the real
    # logged-in person's own ERP User ID once real login is switched on.
    if not identity or not identity.get("user_id"):
        return {"type": "text", "text": "No identity is configured yet, so I don't know whose requisitions \"My Requisitions\" should mean."}
    access = access_policy.check_module_access(identity, "req")
    if not access["allowed"]:
        return access_policy.denied_response("req", access["reason"])
    now = datetime.now(timezone.utc)
    period_label = f"{MONTH_NAMES[now.month]} {now.year}"
    result = req_client.find_requisitions_by_preparer(identity["user_id"], now.year, now.month)
    if result["status"] not in ("ok", "name_not_mapped"):
        return {"type": "text", "text": result.get("message", "Something went wrong.")}
    if result["status"] == "name_not_mapped":
        return {"type": "text", "text": result["message"]}

    matches = result["matches"]
    cache_req_matches(conv, matches)
    if not matches:
        return {"type": "text", "text": f"Found 0 requisitions for you in {period_label}."}
    options = _req_options_from_matches(matches)
    intro = f"Found {len(matches)} requisition(s) for you in {period_label}."
    return {"type": "creator_results", "intro": intro, "options": options}


def answer_req_date_range_search(conv: dict, date_from_text: str, date_to_text: str) -> dict:
    date_from = _parse_flexible_date(date_from_text)
    date_to = _parse_flexible_date(date_to_text)
    if not date_from or not date_to:
        bad = date_from_text if not date_from else date_to_text
        return {"type": "text", "text": f"I couldn't understand the date \"{bad}\" -- try a format like "
                                          "06/01/2026, 2026-06-01, or June 1, 2026."}
    # Inclusive of the whole end day.
    date_to = date_to + timedelta(days=1)
    result = req_client.find_requisitions_between_smart(date_from, date_to)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    cache_req_matches(conv, matches)
    period_label = f"{date_from_text} to {date_to_text}"
    if not matches:
        return {"type": "text", "text": f"Found 0 requisitions created between {period_label}."}

    options = _req_options_from_matches(matches)
    intro = f"Found {len(matches)} requisition(s) created between {period_label}."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def fetch_req_year_scan(conv: dict, year: int, retry_failed_windows: bool = False) -> dict:
    """Runs a full calendar-year requisition scan against the ERP's live API.
    NOT cached, by explicit design decision 2026-08-16 -- an earlier version
    of this reused a previous scan's results for a second question about
    the same year within a conversation, but the intent here is that every
    command hits ERP live, every time, with no locally-stored data
    standing in for a fresh call -- so this always makes a real request.
    (conv is still accepted as a parameter for a consistent call signature
    with the rest of this file's fetch_*_cached functions, even though
    nothing is cached here.)

    UPDATED 2026-08-16: now goes through find_requisitions_between_smart,
    which tries the async Job Submission/Job Results pattern first (per the
    official "Operational Reporting API for Procurement" PDF -- far fewer
    round trips for a busy year than the old page-by-page sync scan, which
    is what was actually driving the sustained 429s) and transparently
    falls back to the proven synchronous find_requisitions_between if the
    async endpoints aren't reachable with the current credentials/URL. The
    result carries a "mode" key ("async" or "sync") so the Logs panel shows
    which path actually served the request.

    Does cap the scan's end date at "now" whenever the requested year is
    the current (or a future) year --  2026-08-16 via a live
    Logs panel capture: a run was seen scanning a December 2026 window that
    hadn't happened yet (today is August 16, 2026), burning real time and
    triggering a real rate-limit failure on a window that could only ever
    come back empty anyway. This isn't caching -- it's still a live call
    for every month that could actually have data, just not wasting a call
    on months that provably don't exist yet."""
    now = datetime.now(timezone.utc)
    year_start = datetime(year, 1, 1, tzinfo=timezone.utc)
    year_end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    if year_end > now:
        year_end = now
    if year_start >= year_end:
        return {"status": "ok", "matches": [], "total_scanned": 0}
    return req_client.find_requisitions_between_smart(year_start, year_end, retry_failed_windows=retry_failed_windows)


def answer_req_date_search(conv: dict, year, month) -> dict:
    if not year:
        year = datetime.now(timezone.utc).year

    if month:
        result = req_client.find_requisitions_by_date(year, month)
        period_label = f"{MONTH_NAMES[month]} {year}"
    else:
        # FIXED 2026-08-15: this previously silently defaulted a bare-year
        # search ("requisitions in 2026") to just the *current* month of
        # that year instead of actually scanning the whole year -- reusing
        # find_requisitions_between's already-proven 31-day-window
        # chunking (same logic the explicit date-range search uses) to
        # properly cover all 12 months instead.
        result = fetch_req_year_scan(conv, year)
        period_label = str(year)

    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    cache_req_matches(conv, matches)
    if not matches:
        return {"type": "text", "text": f"Found 0 requisitions created in {period_label}."}

    options = _req_options_from_matches(matches)
    intro = f"Found {len(matches)} requisition(s) created in {period_label}."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def answer_req_supplier_spend(conv: dict, supplier_name: str, year) -> dict:
    """ 2026-08-15 (via AW824286's real flat payload): the
    flat Operational Reporting view's LineItems already carry a per-line
    Supplier{Name, UniqueName} and money fields -- so unlike the Document
    Approval API (which the  confirms has NO server-side
    supplier filter at all), this can be computed entirely from what
    find_requisitions_between already fetches for the whole year, with
    ZERO extra per-requisition API calls -- no rate-limit risk like the SR
    Tasks scan had.

    FIXED 2026-08-16 (found by directly comparing against the real ERP
    UI's own "Requisition Spend (USD)" pivot report for the same supplier/
    year -- our first total, 1,589,496,547.92 "JPY", was wildly off from
    the real 3,572,502,244.73 USD): two real bugs, both now fixed --

    1. Each line item's money field (e.g. "Amount") carries BOTH a native-
       currency "Amount" (whatever currency that specific PO/line was
       raised in -- JPY, EUR, SGD, USD, all mixed across a real year's
       requisitions) AND an "AmountInReportingCurrency" already converted
       to the tenant's single reporting currency. The first version of
       this function summed the raw native "Amount" across every currency
       as if they were the same unit -- meaningless, and it's exactly why
       one matched line item showed "1,500,000,000.00 EUR" alone. Now uses
       AmountInReportingCurrency, and labels the total with the record's
       own "ReportingCurrency" field (: "USD" for this
       tenant) instead of whatever native currency happened to be seen
       first.
    2. find_requisitions_between's underlying page fetch was silently
       truncating at its page cap with no error or partial flag when a
       month had more matching records than the cap allowed -- see
       req_client._get_view_data's fix. This now asks for a much higher
       per-window page cap specifically for this query, since an
       understated spend total with no visible warning is a much worse
       failure mode here than it is for an ordinary "show me the list"
       search.

    Matching is a case-insensitive SUBSTRING match on the line item's
    Supplier.Name, not an exact match -- the ERP's own supplier name strings
    often carry trailing qualifiers like "(A)"/"(W)"/"(D05/20)" that
    someone typing a supplier name from memory may or may not include
    exactly. NOT YET CONFIRMED: whether this "Supplier" field is the same
    field the ERP's own UI pivot report labels "ERP Supplier" -- if a real
    comparison ever shows a requisition the UI counts that this search
    misses (or vice versa), that's the first thing to check against a
    real raw LineItem JSON."""
    if not req_client.credentials_configured():
        return {"type": "text", "text": "Requisition lookups need EDAA_PROC_REPORT_* set in the environment."}
    if not supplier_name:
        return {"type": "text", "text": "I didn't catch which supplier -- try \"What's the spend against the "
                                          "Supplier 'Acme Corp' in 2026\"."}
    if not year:
        year = datetime.now(timezone.utc).year

    # FIXED 2026-08-16: a real Logs panel capture showed whole MONTHS
    # (March, June, August, December) being dropped outright by sustained
    # 429 rate-limiting -- not page-cap truncation (no "hit the page cap"
    # log line ever appeared). The earlier max_pages_per_window=200 bump
    # was the wrong lever for that failure mode: firing off more page
    # requests per window before backing off only added to the rate-limit
    # pressure, without addressing why whole windows were being dropped.
    # Reverted to the normal page-cap default and opted into
    # retry_failed_windows instead, which re-queues a rate-limited window
    # (with a real cooldown) rather than losing that month's data outright
    # -- same fix pattern already proven for SR Tasks.
    #
    # Goes through fetch_req_year_scan -- always a live call to ERP, by
    # explicit design decision (no locally-stored data standing in for a
    # fresh request, even for a second spend question about the same
    # year). Months that haven't happened yet this year are still skipped
    # -- that's a live-call scope reduction, not caching.
    result = fetch_req_year_scan(conv, year, retry_failed_windows=True)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    # FIXED 2026-08-16: a record's own header-level "ReportingCurrency"
    # field does NOT describe the currency AmountInReportingCurrency is
    # own "ReportingCurrency" says "JPY", yet its line items' native
    # currency is EUR (750,000,000 EUR) and AmountInReportingCurrency
    # (892,237,500) divides out to ~1.19 -- a plausible EUR/USD rate, NOT
    # anything JPY-shaped. Cross-checked against AW824286 (USD-native, so
    # Amount == AmountInReportingCurrency trivially) and this same
    # record's own header TotalCost (275,273,113,500 JPY /
    # AmountInReportingCurrency 1,783,769,775.48 = ~154.3, a real JPY/USD
    # rate). AmountInReportingCurrency is consistently USD-denominated
    # tenant-wide regardless of what a given record's own
    # "ReportingCurrency" field says (that field means something else --
    # likely the requisition's own local functional currency) -- which
    # also matches the real ERP UI's pivot column being literally
    # labeled "Requisition Spend (USD)". The previous version of this
    # function picked its display label from whichever record's
    # ReportingCurrency happened to be scanned first, which could show a
    # completely wrong currency code next to a correctly-computed USD
    # number.
    REQ_SUPPLIER_SPEND_CURRENCY = "USD"
    target = supplier_name.strip().lower()
    matched_records, matched_totals = [], {}
    total = 0.0
    for record in result["matches"]:
        line_items = record.get("LineItems")
        if not isinstance(line_items, list):
            continue
        req_total = 0.0
        for li in line_items:
            if not isinstance(li, dict):
                continue
            supplier = li.get("Supplier")
            name = (supplier.get("Name") or "") if isinstance(supplier, dict) else ""
            if target not in name.strip().lower():
                continue
            amount_obj = li.get("Amount")
            if isinstance(amount_obj, dict) and amount_obj.get("AmountInReportingCurrency") not in (None, ""):
                req_total += float(amount_obj["AmountInReportingCurrency"])
        if req_total:
            req_id = record.get("UniqueName") or record.get("InitialUniqueName") or "?"
            matched_records.append(record)
            matched_totals[req_id] = req_total
            total += req_total

    scanned = result.get("total_scanned", 0)
    partial_note = (" This scan hit a page limit or a request failure partway through -- the total below "
                     "may be UNDERSTATED, check the Logs panel for exactly which window was incomplete."
                     ) if result.get("partial") else ""
    if not matched_records:
        return {"type": "text", "text": f"Found 0 requisitions with a line item for supplier "
                                          f"\"{supplier_name}\" in {year} (scanned {scanned} requisitions)."
                                          f"{partial_note}"}

    cache_req_matches(conv, matched_records)
    matched_records.sort(key=lambda r: -matched_totals[r.get("UniqueName") or r.get("InitialUniqueName") or "?"])
    options = []
    for r in matched_records[:15]:
        req_id = r.get("UniqueName") or r.get("InitialUniqueName") or "?"
        amount = matched_totals[req_id]
        options.append(f"{req_id} — {amount:,.2f} {REQ_SUPPLIER_SPEND_CURRENCY}")
    intro = (f"Total spend against supplier \"{supplier_name}\" in {year}: {total:,.2f} {REQ_SUPPLIER_SPEND_CURRENCY} "
             f"across {len(matched_records)} requisition(s) (scanned {scanned} total).{partial_note}")
    if len(matched_records) > 15:
        intro += " Showing the top 15 by amount."
    return {"type": "creator_results", "intro": intro, "options": options}


def cache_req_matches(conv: dict, matches: list):
    """Caches every record from a requisition search the moment it comes
    back -- clicking one of these later should be instant, not trigger a
    brand new ~30-day scan that might not even cover the record's actual
    date (the root cause of both the rate-limit pain and the false
    'not found' on records outside the default recency window)."""
    for r in matches:
        rid = r.get("UniqueName")
        if rid:
            conv["req_cache"][rid] = {"status": "ok", "data": r}


def format_simple_date(value):
    if not isinstance(value, str) or not value:
        return value
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", value)
    if m:
        year, month, day = m.groups()
        return f"{month}/{day}/{year}"
    return value


def build_task_rows(tasks: list):
    """Builds rows matching the ERP's own real task table columns (Name,
    Document, Owner, Status, Due Date), with phase/parent rows shown
    bold and their children indented -- matching the real UI's grouped
    layout. The phase-detection itself (isPhase / phase-like title
    prefix) is a best-effort guess.

    Document column: confirmed 2026-07-26 against real raw task JSON
    (CW2190262) -- the actual key is the flat string field "documentName"
    (e.g. "TEst CW", "Contract Documents for Execution"), not a nested
    "document"/"relatedDocument" object as previously guessed. Those two
    guessed keys don't exist on real task objects at all. Priority order
    matters here: the old generic tokenized fallback (matcher.find_field
    with ["document"]) actually made things worse for this shape, since a
    single task carries THREE different document-ish keys at once --
    documentName, documentId, and localizedDocumentName -- which all
    tokenize to a superset of {"document"} and all hold different values,
    so find_field returned "__AMBIGUOUS__" and silently left the column
    blank. documentName is checked first and explicitly now; the old
    guesses and the tokenized search remain only as a safety net for a
    task shape that doesn't carry documentName at all."""
    rows = []
    for task in tasks:
        title = task.get("title") or "(untitled)"
        is_phase = bool(task.get("isPhase")) or bool(re.match(r"^\d+\.\s", title))
        document = task.get("documentName") or ""
        if document:
            document = re.sub(r"\s+", " ", document).strip()
        if not document:
            document = matcher.extract_display_value(task.get("document") or task.get("relatedDocument")) or ""
        if not document:
            # Last-resort fallback for a task shape with none of the above --
            # a single unambiguous tokenized match still gets picked up
            # instead of silently staying blank.
            doc_found = matcher.find_field(task, ["document"])
            if doc_found and doc_found[0] != "__AMBIGUOUS__":
                document = doc_found[1]
        document = document or ""
        owner = matcher.extract_display_value(task.get("owner") or task.get("ownerGroup")) or ""
        status = task.get("altStatus") or task.get("status") or task.get("internalStatus") or "Unknown"
        due_date = format_simple_date(task.get("dueDate") or task.get("dateDue") or "")
        rows.append({
            "name": title, "document": document, "owner": owner,
            "status": status, "due_date": due_date, "is_phase": is_phase,
        })
    return rows


def build_sr_task_rows(tasks: list):
    """ 2026-08-14 against document_task_view (see
    sr_client.get_sourcing_request_tasks): a completely different task
    shape than CW/SP's SPM tasks (build_task_rows above) -- real keys are
    Title, Owner (a Principal object with .Name), AltStatus/Status,
    DueDate/CommittedDueDate, and IsMilestone (this view's real equivalent
    of CW/SP's isPhase, confirmed present as an actual boolean field here).
    Produces the exact same row shape as build_task_rows
    (name/document/owner/status/due_date/is_phase) so the frontend's
    existing task table/phase-collapse/export code works unchanged --
    "document" is left blank since there's no per-task related-document
    field in this shape (DocumentId here IS the parent SR itself, not a
    separate related document)."""
    rows = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        name = matcher.extract_display_value(task.get("Title")) or task.get("InternalId") or "(untitled)"
        owner = matcher.extract_display_value(task.get("Owner")) or ""
        status = task.get("AltStatus") or task.get("Status") or ""
        due_date = format_simple_date(task.get("DueDate") or task.get("CommittedDueDate") or "")
        is_phase = bool(task.get("IsMilestone"))
        rows.append({
            "name": name, "document": "", "owner": owner,
            "status": status, "due_date": due_date, "is_phase": is_phase,
        })
    return rows


def build_team_rows(teams: list):
    """One row per team group (e.g. "Project Owners", "Full Access"), using
    matcher.extract_name_and_id for the display-name/id extraction -- the
    same already-proven fallback logic used for cross-document links
    (uniqueName/name/id/title, since the real field names for a team
    group's display name haven't been separately confirmed against raw
    JSON). "id" is what get_team_users needs to fetch that group's members
    on click (e.g. "PG5770079088")."""
    rows = []
    for team in teams:
        if not isinstance(team, dict):
            continue
        name, group_id = matcher.extract_name_and_id(team)
        group_id = group_id or team.get("uniqueName") or team.get("id") or team.get("groupId")
        name = name or group_id or "(unnamed team)"
        rows.append({"name": name, "id": group_id})
    return rows


def build_document_rows(documents: list):
    """CONFIRMED 2026-08-14 against real raw Documents JSON (SP
    WS5780849705). Real keys: internalId (this document/folder's own id),
    parentId (its immediate parent's id -- either another document's
    internalId for a nested item, or the project's own id for a top-level
    item), title (display name), type / docType ("Folder" vs a real
    document type).

    CORRECTED 2026-08-14: docVersion (e.g. "v1 (editing)") was briefly used
    as a status fallback, but a side-by-side check against the real ERP
    UI showed folders there always show a blank Status column -- docVersion
    isn't a status at all, it just happened to be present on every folder
    row. Dropped; folders (and any document with no real status field) now
    correctly show blank, matching the real UI.

    parent_id is kept on every row (even though it's not displayed) so the
    frontend can build the actual nested tree the ERP's own UI shows: a row
    is top-level when its parent_id doesn't match any other row's id (i.e.
    it points at the project itself, not another document)."""
    rows = []
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        doc_id = doc.get("internalId") or doc.get("documentId") or doc.get("uniqueName") or doc.get("id")
        parent_id = doc.get("parentId")
        name = doc.get("title") or doc.get("documentName") or doc_id or "(untitled document)"
        status = (doc.get("status") or doc.get("documentStatus") or doc.get("altStatus")
                  or doc.get("internalStatus") or doc.get("state") or "")
        doc_type = doc.get("type") or doc.get("docType") or doc.get("documentType") or ""
        rows.append({
            "name": name, "id": doc_id, "parent_id": parent_id,
            "status": status, "type": doc_type, "is_folder": doc_type == "Folder",
        })
    return rows


def build_document_rows_from_nested(documents: list, parent_id: str = None) -> list:
    """ 2026-08-14 against an actual sourcing-approval
    Workspace response (SR): documents there come back already nested via
    a "children" list per node -- {id, name, type, children: [...]} --
    embedded directly in the same response, not a flat parentId-keyed list
    fetched from a separate SPM call the way SP/CW's documents are.
    Recursively flattened here into the exact same row shape
    build_document_rows already produces (name/id/parent_id/status/type/
    is_folder), so the same frontend tree renderer and exporter work
    completely unchanged regardless of which shape the data came from."""
    rows = []
    for doc in documents or []:
        if not isinstance(doc, dict):
            continue
        doc_id = doc.get("id")
        name = doc.get("name") or doc_id or "(untitled document)"
        doc_type = doc.get("type") or doc.get("entityType") or ""
        rows.append({
            "name": name, "id": doc_id, "parent_id": parent_id,
            "status": "", "type": doc_type, "is_folder": doc_type.lower() == "folder",
        })
        children = doc.get("children")
        if children:
            rows.extend(build_document_rows_from_nested(children, parent_id=doc_id))
    return rows


_LINE_ITEM_LIST_CANDIDATE_KEYS = ("lineItems", "items", "lines", "requisitionLineItems", "poLineItems")
_LINE_ITEM_SUBTABLE_CANDIDATE_KEYS = {
    "Charges": ("charges",),
    "Taxes": ("taxes",),
}

# fields are dicts holding a code under "uniqueName" plus a separate
# human-readable description under a DIFFERENT key name per field
# (costCenterDescription, generalLedgerDescription, or just "name"/
# "description") -- the generic matcher's extract_display_value doesn't
# know to combine these into the ERP's own "CODE (Description)" display
# format (same class of fix already proven out for Sourcing Project's
# region field). candidate_words locates the raw dict; desc_keys is tried
# in order to find the description to pair with its uniqueName.
_REQ_LINE_ITEM_CODE_DESC_OVERRIDES = {
    "Account Assignment": (["account", "category"], ["description"]),
    "Cost Center": (["cost", "center"], ["costCenterDescription"]),
    "GL Account": (["general", "ledger"], ["generalLedgerDescription"]),
    "Bill To": (["billing", "address"], ["name"]),
    "Ship To": (["ship", "to"], ["name"]),
    "Purchase Group": (["purchase", "group"], ["name"]),
    "Purch Org": (["purchase", "org"], ["name"]),
}


def _combine_code_and_desc(raw, desc_keys):
    if not isinstance(raw, dict):
        return None
    code = raw.get("uniqueName")
    desc = None
    for k in desc_keys:
        if raw.get(k):
            desc = raw.get(k)
            break
    if code and desc and code != desc:
        return f"{code} ({desc})"
    return desc or code


def refine_req_line_item_rows(item: dict, sections: list) -> list:
    """Applies the code+description combining fix above to whichever of
    the fixed-order rows matched one of _REQ_LINE_ITEM_CODE_DESC_OVERRIDES,
    using matcher.find_raw_field to get back the original dict (the
    display-value variant already flattened it to a single string, which
    is why the override re-fetches raw)."""
    refined = []
    for section_name, rows in sections:
        new_rows = []
        for label, value in rows:
            override = _REQ_LINE_ITEM_CODE_DESC_OVERRIDES.get(label)
            if override:
                candidate_words, desc_keys = override
                found = matcher.find_raw_field(item, candidate_words)
                if found:
                    combined = _combine_code_and_desc(found[1], desc_keys)
                    if combined:
                        value = combined
            new_rows.append((label, value))
        refined.append((section_name, new_rows))
    return refined


def build_req_line_item_rows(detail: dict, flat_data: dict = None):
    """One expandable block per requisition line item (collapsed by
    default, matching the Teams tab's accordion pattern per the user's
    explicit request), each containing the SAME section grouping as the
    real ERP "Requisition Details: View Line Item" screen (screenshots
    3/4, 2026-07-26): Line Item Details, Accounting (by Line Item),
    Shipping (by Line Item), plus small Charges/Taxes sub-tables when
    present. Anything not recognized by any of those fixed field lists
    still falls into an "Other Fields" section (via build_summary_rows
    minus the already-placed keys) so nothing real is silently dropped --
    only mis-sectioned -- while the exact JSON key names are unconfirmed.

    Per the user's clarification, everything that ISN'T one of the fixed
    REQ_OVERVIEW_FIELDS header fields belongs here at the Item level.

    flat_data (the flat Operational Reporting view, same source as the
    Overview section) is optional and only used to fill in the specific
    fields _req_line_item_overrides covers --  2026-08-15,
    the Document Approval detail's own lineItems[N] is missing or
    ambiguous for those, see that function's docstring. Matched to the
    approval item at the same list index (both sources describe the same
    requisition's line items in the same order in every case seen so
    far)."""
    if not isinstance(detail, dict):
        return []
    items = None
    for key in _LINE_ITEM_LIST_CANDIDATE_KEYS:
        val = detail.get(key)
        if isinstance(val, list) and val:
            items = val
            break
    if not items:
        return []

    flat_items = flat_data.get("LineItems") if isinstance(flat_data, dict) else None
    if not isinstance(flat_items, list):
        flat_items = []

    blocks = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        flat_item = flat_items[idx - 1] if idx - 1 < len(flat_items) else None
        overrides = _req_line_item_overrides(flat_item)
        # holds a NESTED object, not a plain string (see CONFIDENCE NOTE
        # above REQ_LINE_ITEM_DETAIL_FIELDS) -- using it directly as a
        # label used to dump the raw dict as text. Pull the actual
        # description string out of it instead.
        desc_field = item.get("description")
        if isinstance(desc_field, dict):
            label = desc_field.get("description") or desc_field.get("shortName")
        elif isinstance(desc_field, str):
            label = desc_field
        else:
            label = None
        label = label or item.get("lineDescription") or item.get("title") or item.get("commodity") or f"Line {idx}"
        display_label = f"Line {idx} — {label}" if label != f"Line {idx}" else label

        sections = [
            ("Line Item Details", matcher.build_fixed_order_rows(item, REQ_LINE_ITEM_DETAIL_FIELDS)),
            ("Accounting", matcher.build_fixed_order_rows(item, REQ_LINE_ITEM_ACCOUNTING_FIELDS)),
            ("Shipping", matcher.build_fixed_order_rows(item, REQ_LINE_ITEM_SHIPPING_FIELDS)),
        ]
        sections = refine_req_line_item_rows(item, sections)
        if overrides:
            sections = [(section_name, [(label, overrides.get(label, value) if value in (None, "") else value)
                                         for label, value in rows])
                        for section_name, rows in sections]

        for sub_label, candidate_keys in _LINE_ITEM_SUBTABLE_CANDIDATE_KEYS.items():
            sub_rows = []
            for ck in candidate_keys:
                val = item.get(ck)
                if isinstance(val, list) and val:
                    for sub in val:
                        if isinstance(sub, dict):
                            sub_rows.extend(matcher.build_summary_rows(sub))
                    break
            if sub_rows:
                sections.append((sub_label, sub_rows))

        # Safety net, not a normal-path fallback: only kicks in if NONE of
        # the fixed sections above found a single non-blank value, which
        # would mean the candidate-word guesses (see CONFIDENCE NOTE above
        # real JSON keys. Showing the raw fields here means a wrong guess
        # still surfaces the real data (just unsectioned) instead of a
        # blank line item -- and doesn't duplicate fields in the common
        # case where the guesses DO work.
        has_any_value = any(value not in (None, "") for _, rows in sections for _, value in rows)
        if not has_any_value:
            other_rows = matcher.build_summary_rows(item)
            if other_rows:
                sections.append(("Other Fields (fixed-section field names didn't match -- showing raw fields)", other_rows))

        blocks.append({"label": display_label, "sections": sections})
    return blocks


def _format_epoch_ms(date_ms) -> str:
    if not isinstance(date_ms, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(date_ms / 1000, tz=timezone.utc).strftime("%a, %d %b %Y %I:%M %p")
    except (ValueError, OSError, OverflowError):
        return ""


def _format_epoch_ms_short(date_ms) -> str:
    """Short MM/DD/YYYY form -- used for Receipts, matching the same
    short-date style already used elsewhere in this app (format_simple_date)."""
    if not isinstance(date_ms, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(date_ms / 1000, tz=timezone.utc).strftime("%m/%d/%Y")
    except (ValueError, OSError, OverflowError):
        return ""


def build_req_history_rows(approval_detail: dict):
    """ 2026-07-26: approval_detail's own "records" array IS
    the real ERP UI's History tab data (Date / User / Real User / Action
    / Summary columns, per the  screenshot) -- the fields line
    up directly: summary, date (epoch milliseconds), user.name, realUser,
    action. Shown most-recent-first, matching the real UI's default sort."""
    if not isinstance(approval_detail, dict):
        return []
    records = approval_detail.get("records")
    if not isinstance(records, list):
        return []
    rows = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        user_obj = rec.get("user")
        user_name = user_obj.get("name") if isinstance(user_obj, dict) else ""
        rows.append({
            "date": _format_epoch_ms(rec.get("date")),
            "user": user_name or "",
            "real_user": rec.get("realUser") or "",
            "action": rec.get("action") or "",
            "summary": rec.get("summary") or "",
        })
    rows.reverse()
    return rows


def build_req_order_rows(data: dict):
    """BEST-EFFORT, not from a dedicated Orders endpoint (none integrated
    yet): the flat report's LineItems each carry a real "OrderID" -- this
    groups line items by that id and pulls Supplier/Total from them, but
    Version/Date Created/Status/Service Order are requisition-level
    fields used as an approximation for the per-order value shown on the
    real UI's Orders tab, since no order-specific version of those fields
    has been confirmed. Matches the real UI's column layout (Order ID /
    Version / Service Order / Date Created / Status / Title / Supplier /
    Total) even where a value is an approximation rather than confirmed."""
    if not isinstance(data, dict):
        return []
    line_items = data.get("LineItems")
    if not isinstance(line_items, list) or not line_items:
        return []

    orders = {}
    for li in line_items:
        if not isinstance(li, dict):
            continue
        order_id = li.get("OrderID")
        if not order_id:
            continue
        entry = orders.setdefault(order_id, {
            "order_id": order_id,
            "version": "1",
            "service_order": "Yes" if data.get("IsServiceOrder") else "No",
            "date_created": format_simple_date(data.get("CreateDate") or ""),
            "status": data.get("StatusString") or "",
            "title": data.get("Name") or "",
            "supplier": matcher.extract_display_value(li.get("Supplier")) or "",
            "_total_amount": 0.0,
            "_currency": None,
        })
        amount_obj = li.get("Amount")
        if isinstance(amount_obj, dict):
            amt = amount_obj.get("Amount")
            cur = amount_obj.get("Currency")
            cur_code = cur.get("UniqueName") if isinstance(cur, dict) else cur
            if isinstance(amt, (int, float)):
                entry["_total_amount"] += amt
                entry["_currency"] = entry["_currency"] or cur_code

    rows = []
    for entry in orders.values():
        total_amount = entry.pop("_total_amount")
        currency = entry.pop("_currency")
        entry["total"] = f"${total_amount:,.2f} {currency}" if currency else f"{total_amount:,.2f}"
        rows.append(entry)
    return rows


def _po_panel_from_requisition_fallback(conv: dict, po_id: str):
    """CONFIRMED 2026-08-01: the standalone Purchase Orders API only
    exposes a small, apparently-recent window of orders (~138 total at
    last check) -- an older order tied to a requisition from a while back
    (e.g. AW823869's PO 4500433071, created June 2026) can fall outside
    that window entirely, even though the *requisition* still references
    it fine via its own LineItems (see build_req_order_rows). That's why
    clicking a PO from a Requisition's Orders tab used to always show
    something with a working Back button: it's the same approximated
    Orders-tab row, not a live PO API call. Restoring that here -- when the
    live PO lookup comes back not_found, fall back to the matching row
    from the source requisition's own data instead of a dead end.

    Returns a po_panel dict, or None if there's no requisition context to
    fall back to (e.g. "PO <number> details" typed with no requisition
    open first) or that requisition doesn't reference this order number."""
    source_req_id = conv.get("last_req_id")
    if not source_req_id or not req_client.credentials_configured():
        return None

    flat_result = fetch_req_cached(conv, source_req_id)
    if flat_result.get("status") != "ok":
        return None

    target = po_id.strip().upper()
    match = next((row for row in build_req_order_rows(flat_result["data"])
                  if str(row.get("order_id", "")).strip().upper() == target), None)
    if not match:
        return None

    overview_rows = [
        ("Order ID", match["order_id"]),
        ("Version", match["version"]),
        ("Service Order", match["service_order"]),
        ("Date Created", match["date_created"]),
        ("Status", match["status"]),
        ("Title", match["title"]),
        ("Supplier", match["supplier"]),
        ("Total", match["total"]),
        ("Data source", f"Requisition {source_req_id}'s own Orders tab (approximated) -- the ERP's Purchase "
                         f"Order API doesn't currently have this order in its live window, so full order/line "
                         f"item detail isn't available here."),
    ]
    return {
        "type": "po_panel",
        "title": f"Purchase Order — {po_id}",
        "overview_rows": overview_rows,
        "line_items": [],
        "raw_data": {"header": match, "items": []},
        "doc_id": po_id,
        "tags": storage.get_tags(po_id),
        "smart_tags": matcher.compute_smart_tags(match),
        "predecessor_id": source_req_id,
        "link_label": f"Back to Requisition {source_req_id}",
    }


def build_req_receipt_rows(data: dict, approval_detail: dict):
    """BEST-EFFORT, not from a dedicated Receipts endpoint (none
    integrated yet): inferred from History records whose action is
    "Received" (the same confirmed-real records used for the History
    tab). "Receipt ID" isn't present in either confirmed data source, so
    it's left blank rather than invented; "Status" shows the record's own
    summary/action text as the closest confirmed stand-in for the real
    UI's per-receipt approval status."""
    if not isinstance(approval_detail, dict):
        return []
    records = approval_detail.get("records")
    if not isinstance(records, list):
        return []

    order_id = ""
    line_items = data.get("LineItems") if isinstance(data, dict) else None
    if isinstance(line_items, list) and line_items and isinstance(line_items[0], dict):
        order_id = line_items[0].get("OrderID") or ""
    order_title = (data.get("Name") if isinstance(data, dict) else "") or ""

    rows = []
    for rec in records:
        if not isinstance(rec, dict) or rec.get("action") != "Received":
            continue
        rows.append({
            "receipt_id": "",
            "title": order_title,
            "order_id": order_id,
            "order_title": order_title,
            "date": _format_epoch_ms_short(rec.get("date")),
            "status": rec.get("summary") or rec.get("action") or "",
        })
    rows.reverse()
    return rows


NUMERIC_TRAILING_ZERO = re.compile(r"^-?\d+\.0$")


def refine_sp_overview_rows(rows: list, data: dict) -> list:
    """A handful of Sourcing Project Overview rows need formatting beyond
    what the generic word-matcher produces, confirmed against a real raw
    JSON record (WS5728937827, 2026-07-26):
      - Estimated Monetary Value lives in the  "baselineSpend"
        key ({"amount": 4000.0, "currency": "USD"}) -- shown here as
        "$4,000 USD" to match the real ERP UI, not the generic matcher's
        plain "4000.0 USD".
      - Location of Project or Goods Delivery lives in the 
        "regions" key (a list of {"uniqueName": "Japan", "name": "JP"}) --
        shown as "Japan JP" (both the full name and the code), matching the
        real UI, rather than the generic matcher's single longest-string
        pick ("Japan" alone).
      - Any purely-numeric value ending in ".0" (e.g. Contract Months'
        12.0) is shown without the trailing ".0", matching how the ERP's own
        UI displays whole numbers.
    """
    money_found = matcher.find_raw_field(data, ["baseline", "spend"])
    money_display = None
    if money_found:
        raw = money_found[1]
        if isinstance(raw, dict) and raw.get("amount") is not None:
            try:
                amount_str = f"${float(raw['amount']):,.0f}"
            except (TypeError, ValueError):
                amount_str = f"${raw['amount']}"
            currency = raw.get("currency")
            money_display = f"{amount_str} {currency}" if currency else amount_str

    region_found = matcher.find_raw_field(data, ["region"])
    region_display = None
    if region_found and isinstance(region_found[1], list):
        parts = []
        for item in region_found[1]:
            if isinstance(item, dict):
                combined = " ".join(p for p in (item.get("uniqueName"), item.get("name")) if p)
                if combined:
                    parts.append(combined)
        if parts:
            region_display = ", ".join(parts)

    refined = []
    for label, value in rows:
        if label == "Estimated Monetary Value" and money_display:
            value = money_display
        elif label == "Location of Project or Goods Delivery" and region_display:
            value = region_display
        elif isinstance(value, str) and NUMERIC_TRAILING_ZERO.match(value):
            value = value[:-2]
        refined.append((label, value))
    return refined


def extract_users_list(detail):
    """ 2026-07-26 against a live get_team_users response
    (CW2190262, group PG5770079088):
        {"payload": {"id": "PG5770079088", "name": "Chief Procurement
         Officer", "type": "ProjectGroup", "groups": [{"id": ...,
         "name": "Chief Procurement Officer", "type": "GlobalGroup"}]}}
    "payload" is a single group descriptor object here, NOT a list (unlike
    tasks/project-list, where "payload" wraps a list) -- that mismatch was
    the actual bug: the old code only accepted "payload" if it was already
    a list, so it silently returned []. The assigned members -- other
    role-groups or individually assigned people -- live nested under
    payload["groups"], each a small {id, name, type} object; "name" is
    what's shown (a role-group name like "Chief Procurement Officer" or a
    person's name like "Jane Doe", per the real ERP Team
    Members page). Other key names kept as a fallback only, in case a
    differently-shaped group ever comes back without "groups"."""
    if isinstance(detail, dict) and isinstance(detail.get("payload"), dict):
        detail = detail["payload"]
    if isinstance(detail, dict) and isinstance(detail.get("groups"), list):
        return detail["groups"]
    if isinstance(detail, list):
        return detail
    if not isinstance(detail, dict):
        return []
    for key in ("users", "members", "teamMembers", "groupMembers"):
        val = detail.get(key)
        if isinstance(val, list):
            return val
    return []


def build_user_rows(users: list):
    rows = []
    for user in users:
        if isinstance(user, str):
            rows.append({"name": user, "email": ""})
            continue
        if not isinstance(user, dict):
            continue
        name, uid = matcher.extract_name_and_id(user)
        email = user.get("email") or user.get("Email") or user.get("emailAddress") or ""
        label = name or email or uid or "(unnamed user)"
        rows.append({"name": label, "email": email})
    return rows


def answer_task_list_question(doc_id: str) -> dict:
    """: this data lives under the Sourcing Project
    Management API's tasks endpoint, using the document's own ID as the
    project_id -- true for CW as well as SP, confirmed in the desktop
    project. Uses SPM credentials, not CW's."""
    if not sp_client.get_sp_profile().is_configured():
        return {"type": "text", "text": "Task lookups need EDAA_SPM_* set in the environment."}
    result = sp_client.get_project_tasks(doc_id)
    if result["status"] == "not_found":
        return {"type": "text", "text": result.get("message", f"No tasks found for {doc_id}.")}
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    tasks = result["tasks"]
    if not tasks:
        return {"type": "text", "text": f"No tasks found for {doc_id}."}

    return {"type": "tasks_panel", "title": f"Tasks \u2014 {doc_id}", "rows": build_task_rows(tasks), "raw_tasks": tasks}


def answer_approval_task_question(doc_id: str, text: str,
                                   default_query: str = "contract workspace approval task",
                                   default_query_display: str = "Contract Approval Task") -> dict:
    """ logic from the desktop project: suppresses a stale
    'current approver' list on tasks that haven't started or are already
    finished (activeApproverUsers can stay populated even then), and
    detects group-routed approvals rather than ever showing individual
    names once it's clearly routed to a group."""
    if not sp_client.get_sp_profile().is_configured():
        return {"type": "text", "text": "Approval task lookups need EDAA_SPM_* set in the environment."}
    result = sp_client.get_project_tasks(doc_id)
    if result["status"] == "not_found":
        return {"type": "text", "text": result.get("message", f"No tasks found for {doc_id}.")}
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    tasks = result["tasks"]

    cleaned = CW_PATTERN.sub(" ", SP_PATTERN.sub(" ", text))
    words = re.findall(r"[a-zA-Z']+", cleaned.lower())
    custom_words = [w for w in words if w not in GENERIC_TASK_WORDS and len(w) > 2]

    if custom_words:
        custom_query = " ".join(custom_words)
        task = sp_client.find_approval_task(tasks, custom_query)
        if not task:
            return {"type": "text", "text": f"Couldn't find a task matching \"{custom_query}\" for {doc_id}. "
                                              f"Try just \"approval task status\" for the {default_query_display} itself."}
    else:
        task = sp_client.find_approval_task(tasks, default_query)
        if not task:
            return {"type": "text", "text": f"No \"{default_query_display}\" found for {doc_id} -- it may not have "
                                              f"that step in its template, or this template names it differently."}

    title = task.get("title") or "Approval Task"
    status = task.get("altStatus") or task.get("status") or task.get("internalStatus") or "Unknown"
    status_norm = status.lower()
    is_actionable = not any(marker in status_norm for marker in NOT_ACTIONABLE_MARKERS)

    if not is_actionable:
        return {"type": "text", "text": f"Task: {title}\nStatus: {status}"}

    approver_names, total_approvers = sp_client.extract_approver_names(task)
    if not approver_names:
        lines = [f"Task: {title}", f"Status: {status}",
                 "Current Approver: None listed -- this step may be awaiting a prior task or a routing condition not yet resolved."]
    elif total_approvers > len(approver_names):
        owner_group_name = sp_client.extract_active_owner_group_name(task)
        if owner_group_name:
            lines = [f"Task: {title}", f"Status: {status}", f"Approval Pending with: {owner_group_name}"]
        else:
            group_names = [g.get("name") for g in (task.get("approverGroups") or []) if g.get("name")]
            if group_names:
                lines = [f"Task: {title}", f"Status: {status}",
                         f"Approval likely pending with: {group_names[-1]} (best guess -- this task's approval "
                         f"chain isn't fully exposed by this API; not confirmed which step is truly active)"]
            else:
                lines = [f"Task: {title}", f"Status: {status}",
                         f"Approval Pending with: a group ({total_approvers} members -- group name unavailable)"]
    else:
        lines = [f"Task: {title}", f"Status: {status}", f"Current Approver(s): {', '.join(approver_names)}"]

    return {"type": "text", "text": "\n".join(lines)}


def answer_req_approval_question(conv: dict, req_id: str) -> dict:
    """The Document Approval API's approval flow (Submitted -> Active/
    Pending/Watcher steps -> Approved), matching the  screenshot
    of AW824222's Approval Flow. 'Current Approver' is the step(s) whose
    status is Active -- falling back to the next Pending step if nothing
    is currently Active, since that's the most useful answer in that case
    rather than a flat 'not found'."""
    result = fetch_req_approval_cached(conv, req_id)
    if result["status"] == "not_configured":
        return {"type": "text", "text": result["message"]}
    if result["status"] == "not_found":
        return {"type": "text", "text": result.get("message", f"No approval flow found for {req_id}.")}
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong fetching the approval flow.")}

    steps = req_client.build_approval_flow(result["data"])
    if not steps:
        return {"type": "text", "text": f"No approval flow steps found for {req_id} -- the Document Approval "
                                          f"API's response shape for this hasn't been confirmed against real data "
                                          f"yet, so this may need a field-name fix once you can share the raw JSON."}

    active = [s for s in steps if (s.get("status") or "").lower() == "active"]
    if active:
        names = ", ".join(s["name"] for s in active)
        return {"type": "text", "text": f"Current Approver on {req_id}: {names}"}

    pending = [s for s in steps if (s.get("status") or "").lower() == "pending"]
    if pending:
        names = ", ".join(s["name"] for s in pending)
        return {"type": "text", "text": f"No step is currently marked Active for {req_id}. Next Pending: {names}"}

    return {"type": "text", "text": f"No Active or Pending approver found for {req_id} -- it may already be fully Approved."}


def parse_title_search(text: str):
    """Extracts the keyword and optional year/month from something like
    'Contracts about Docusign' or 'Contracts with renewal in the title in 2026'."""
    year_match = YEAR_PATTERN.search(text)
    year = int(year_match.group(1)) if year_match else None
    month_match = MONTH_PATTERN.search(text)
    month = MONTH_MAP.get(month_match.group(1)[:3].lower()) if month_match else None

    trigger_match = TITLE_SEARCH_PATTERN.search(text)
    keyword_text = text[trigger_match.end():] if trigger_match else text
    if year_match:
        keyword_text = keyword_text.replace(year_match.group(1), " ")
    if month_match:
        keyword_text = keyword_text.replace(month_match.group(0), " ")
    keyword_text = re.sub(r"\bin\s*the\s*(title|description|name)\b|\bin\b", " ", keyword_text, flags=re.I)
    keyword = re.sub(r"\s+", " ", keyword_text).strip()
    return keyword, year, month


def answer_cw_title_search(keyword: str, year, month) -> dict:
    if not keyword:
        return {"type": "text", "text": "I didn't catch what to search for -- try \"Contracts about Docusign\" or \"Contracts with renewal in the title\"."}

    result = cw_client.find_contracts_by_keyword(keyword, year, month)
    if result["status"] != "ok":
        return {"type": "text", "text": result.get("message", "Something went wrong.")}

    matches = result["matches"]
    period_label = f"{MONTH_NAMES[month]} {year}" if (year and month) else (str(year) if year else "any date")
    if not matches:
        return {"type": "text", "text": f"Found 0 contracts with \"{keyword}\" in the title or description ({period_label})."}

    options = []
    for r in matches[:15]:
        cid = r.get("contractId") or r.get("ContractId") or "?"
        title = matcher.extract_display_value(r.get("title")) or ""
        options.append(f"{cid} \u2014 {title}")
    intro = f"Found {len(matches)} contract(s) with \"{keyword}\" in the title or description."
    if result.get("partial"):
        intro += " There may be more -- this search stopped partway through to stay within the ERP's usage limits."
    if len(matches) > 15:
        intro += " Showing the first 15."
    return {"type": "creator_results", "intro": intro, "options": options}


def handle_message(session: dict, conv: dict, text: str) -> dict:
    """Returns a structured response the frontend renders:
    {"type": "text", "text": ...}
    {"type": "panel", "title": ..., "rows": [(label, value), ...]}
    {"type": "disambiguation", "prompt": ..., "options": [label, ...]}
    """
    if MY_REQUISITIONS_PATTERN.search(text):
        result = answer_my_requisitions(conv, get_identity_with_groups(session))
        if result.get("type") == "creator_results":
            conv["last_search_ids"] = [opt.split(" \u2014 ")[0].strip() for opt in result["options"]]
            conv["last_search_type"] = "req"
            conv["module"] = "req"
            conv["last_cw_id"] = None
            conv["last_sp_id"] = None
            conv["last_sr_id"] = None
            conv["last_req_id"] = None
        return result

    if SUPPLIER_SPEND_PATTERN.search(text):
        supplier_name, year = parse_supplier_and_year(text)
        return _start_req_scan_job(conv, answer_req_supplier_spend, args=(conv, supplier_name, year),
                                    on_complete=lambda r: _apply_req_creator_result_state(conv, r),
                                    question=text)

    if TITLE_SEARCH_PATTERN.search(text):
        keyword, year, month = parse_title_search(text)
        result = answer_cw_title_search(keyword, year, month)
        if result.get("type") == "creator_results":
            conv["last_search_ids"] = [opt.split(" \u2014 ")[0].strip() for opt in result["options"]]
            conv["last_search_type"] = "cw"
            conv["module"] = "cw"
            conv["last_cw_id"] = None
            conv["last_sp_id"] = None
            conv["last_req_id"] = None
        return result

    if CREATOR_SEARCH_PATTERN.search(text):
        creator_name, year, month = parse_creator_and_period(text)
        is_sp_search = bool(SP_CONTEXT_WORDS.search(text))
        is_req_search = bool(REQ_CONTEXT_WORDS.search(text)) and not is_sp_search
        if is_req_search:
            result = answer_req_creator_search(conv, creator_name, year, month)
            search_type = "req"
        elif is_sp_search:
            result = answer_sp_creator_search(creator_name, year, month)
            search_type = "sp"
        else:
            result = answer_creator_search(creator_name, year, month)
            search_type = "cw"
        if result.get("type") == "creator_results":
            conv["last_search_ids"] = [opt.split(" \u2014 ")[0].strip() for opt in result["options"]]
            conv["last_search_type"] = search_type
            conv["module"] = search_type
            conv["last_cw_id"] = None  # a fresh list means "which one?" is now ambiguous again
            conv["last_sp_id"] = None
            conv["last_req_id"] = None
        return result

    if SR_DATE_SEARCH_PATTERN.search(text):
        year_match = YEAR_PATTERN.search(text)
        year = int(year_match.group(1)) if year_match else None
        month_match = MONTH_PATTERN.search(text)
        month = MONTH_MAP.get(month_match.group(1)[:3].lower()) if month_match else None
        result = answer_sr_date_search(year, month)
        if result.get("type") == "creator_results":
            conv["last_search_ids"] = [opt.split(" \u2014 ")[0].strip() for opt in result["options"]]
            conv["last_search_type"] = "sr"
            conv["module"] = "sr"
            conv["last_cw_id"] = None
            conv["last_sp_id"] = None
            conv["last_sr_id"] = None
        return result

    range_match = REQ_DATE_RANGE_PATTERN.search(text)
    if range_match:
        return _start_req_scan_job(conv, answer_req_date_range_search,
                                    args=(conv, range_match.group(1), range_match.group(2)),
                                    on_complete=lambda r: _apply_req_creator_result_state(conv, r),
                                    question=text)

    if REQ_DATE_SEARCH_PATTERN.search(text):
        year_match = YEAR_PATTERN.search(text)
        year = int(year_match.group(1)) if year_match else None
        month_match = MONTH_PATTERN.search(text)
        month = MONTH_MAP.get(month_match.group(1)[:3].lower()) if month_match else None
        return _start_req_scan_job(conv, answer_req_date_search, args=(conv, year, month),
                                    on_complete=lambda r: _apply_req_creator_result_state(conv, r),
                                    question=text)

    match = CW_PATTERN.search(text)
    if match:
        cw_id = "CW" + match.group(1)
        conv["last_cw_id"] = cw_id
        conv["module"] = "cw"
        access = access_policy.check_module_access(get_identity_with_groups(session), "cw")
        if not access["allowed"]:
            return access_policy.denied_response("cw", access["reason"])
        seg_candidates = matcher.extract_candidates(text)
        is_bare_number = not seg_candidates
        if not cw_client.credentials_configured():
            return {"type": "text", "text": "Contract lookups need EDAA_CW_* set in the environment."}

        result = fetch_cw_cached(conv, cw_id)
        if result["status"] == "not_found":
            return {"type": "text", "text": result["message"]}
        if result["status"] != "ok":
            return {"type": "text", "text": result.get("message", "Something went wrong.")}

        data = result["data"]
        doc_title = extract_doc_title(data, cw_id)
        record_recent(session, cw_id, doc_title)

        pending_q = conv.pop("pending_field_question", None)
        if is_bare_number and pending_q:
            return answer_field_question(cw_id, data, pending_q)

        if TASK_LIST_PATTERN.search(text):
            return answer_task_list_question(cw_id)

        if APPROVAL_TASK_PATTERN.search(text):
            return answer_approval_task_question(cw_id, text)

        if GENERIC_DETAILS_WORDS.search(text) or is_bare_number:
            sections = [
                ("Overview", matcher.build_fixed_order_rows(data, CW_OVERVIEW_FIELDS)),
                ("Contract Attributes", matcher.build_fixed_order_rows(data, CW_CONTRACT_ATTRIBUTES_FIELDS)),
                ("Contract Term Attributes", matcher.build_fixed_order_rows(data, CW_CONTRACT_TERM_FIELDS)),
            ]
            task_rows = []
            raw_tasks = []
            team_rows = []
            raw_teams = []
            document_rows = []
            raw_documents = []
            if sp_client.get_sp_profile().is_configured():
                tasks_result = sp_client.get_project_tasks(cw_id)
                if tasks_result.get("status") == "ok":
                    raw_tasks = tasks_result["tasks"]
                    task_rows = build_task_rows(raw_tasks)
                teams_result = sp_client.get_project_teams(cw_id)
                if teams_result.get("status") == "ok":
                    raw_teams = teams_result["teams"]
                    team_rows = build_team_rows(raw_teams)
                # CONFIRMED 2026-08-14: same SPM API, same example_erp:spm
                # credentials, and same "pass the CW's own ID as project_id"
                # convention already proven out for tasks/teams above --
                # tried the same way here rather than assuming it works
                # without checking. If a real CW record doesn't actually
                # have a document tree under this endpoint, get_project_documents
                # returns not_found/empty and document_rows just stays [].
                documents_result = sp_client.get_project_documents(cw_id)
                if documents_result.get("status") == "ok":
                    raw_documents = documents_result["documents"]
                    document_rows = build_document_rows(raw_documents)
            combined_raw = dict(data)
            if raw_tasks:
                combined_raw["_tasks (fetched separately, not part of the CW record itself)"] = raw_tasks
            if raw_teams:
                combined_raw["_teams (fetched separately, not part of the CW record itself)"] = raw_teams
            if raw_documents:
                combined_raw["_documents (fetched separately, not part of the CW record itself)"] = raw_documents

            predecessor_name, predecessor_id = matcher.find_linked_document(data, PREDECESSOR_CANDIDATE_SETS)
            if not predecessor_id:
                # Real CW data hasn't matched any guessed field name so far
                # -- fall back to a real, previously-observed relationship
                # recorded from the SP side (see known_predecessors).
                known = conv.get("known_predecessors", {}).get(cw_id)
                if known:
                    predecessor_name, predecessor_id = known["name"], known["id"]

            return {"type": "sectioned_panel", "title": f"Contract \u2014 {cw_id}", "sections": sections,
                    "raw_data": combined_raw, "task_rows": task_rows, "team_rows": team_rows,
                    "document_rows": document_rows, "doc_id": cw_id,
                    "link_label": "Predecessor Project",
                    "predecessor_name": predecessor_name, "predecessor_id": predecessor_id,
                    "tags": storage.get_tags(cw_id), "smart_tags": matcher.compute_smart_tags(data)}

        return answer_field_question(cw_id, data, text)

    match = SP_PATTERN.search(text)
    if match:
        sp_id = "WS" + match.group(1)
        conv["last_sp_id"] = sp_id
        conv["module"] = "sp"
        access = access_policy.check_module_access(get_identity_with_groups(session), "sp")
        if not access["allowed"]:
            return access_policy.denied_response("sp", access["reason"])
        seg_candidates = matcher.extract_candidates(text)
        is_bare_number = not seg_candidates
        if not sp_client.credentials_configured():
            return {"type": "text", "text": "Sourcing Project lookups need EDAA_SPM_* set in the environment."}

        result = fetch_sp_cached(conv, sp_id)
        if result["status"] == "not_found":
            return {"type": "text", "text": result["message"]}
        if result["status"] != "ok":
            return {"type": "text", "text": result.get("message", "Something went wrong.")}

        data = result["data"]
        doc_title = extract_doc_title(data, sp_id)
        record_recent(session, sp_id, doc_title)

        pending_q = conv.pop("pending_field_question", None)
        if is_bare_number and pending_q:
            return answer_field_question(sp_id, data, pending_q)

        if GENERIC_DETAILS_WORDS.search(text) or is_bare_number:
            rows = matcher.build_fixed_order_rows(data, SP_OVERVIEW_FIELDS)
            rows = refine_sp_overview_rows(rows, data)
            task_rows = []
            raw_tasks = []
            team_rows = []
            raw_teams = []
            document_rows = []
            raw_documents = []
            if sp_client.get_sp_profile().is_configured():
                tasks_result = sp_client.get_project_tasks(sp_id)
                if tasks_result.get("status") == "ok":
                    raw_tasks = tasks_result["tasks"]
                    task_rows = build_task_rows(raw_tasks)
                teams_result = sp_client.get_project_teams(sp_id)
                if teams_result.get("status") == "ok":
                    raw_teams = teams_result["teams"]
                    team_rows = build_team_rows(raw_teams)
                documents_result = sp_client.get_project_documents(sp_id)
                if documents_result.get("status") == "ok":
                    raw_documents = documents_result["documents"]
                    document_rows = build_document_rows(raw_documents)
            combined_raw = dict(data)
            if raw_tasks:
                combined_raw["_tasks (fetched separately, not part of the SP record itself)"] = raw_tasks
            if raw_teams:
                combined_raw["_teams (fetched separately, not part of the SP record itself)"] = raw_teams
            if raw_documents:
                combined_raw["_documents (fetched separately, not part of the SP record itself)"] = raw_documents

            follow_on_name, follow_on_id = matcher.find_linked_document(data, FOLLOW_ON_CANDIDATE_SETS)
            if follow_on_id:
                # Record this real, confirmed relationship so the CW side
                # can find its way back even if its own "Predecessor
                # Project" field never resolves (see known_predecessors'
                # docstring in _new_conversation).
                conv["known_predecessors"][follow_on_id] = {"name": doc_title, "id": sp_id}

            return {"type": "sectioned_panel", "title": f"Sourcing Project \u2014 {sp_id}",
                    "sections": [("Overview", rows)], "raw_data": combined_raw, "task_rows": task_rows,
                    "team_rows": team_rows, "document_rows": document_rows, "doc_id": sp_id,
                    "link_label": "Follow On Document",
                    "predecessor_name": follow_on_name, "predecessor_id": follow_on_id,
                    "tags": storage.get_tags(sp_id), "smart_tags": matcher.compute_smart_tags(data)}

        return answer_field_question(sp_id, data, text)

    match = SR_PATTERN.search(text)
    if match:
        sr_id = "SR" + match.group(1)
        conv["last_sr_id"] = sr_id
        conv["module"] = "sr"
        access = access_policy.check_module_access(get_identity_with_groups(session), "sr")
        if not access["allowed"]:
            return access_policy.denied_response("sr", access["reason"])
        seg_candidates = matcher.extract_candidates(text)
        is_bare_number = not seg_candidates
        if not (sr_client.credentials_configured() or sr_client.approval_credentials_configured()):
            return {"type": "text", "text": "Sourcing Request lookups need EDAA_SR_* set in the environment."}

        year_match = YEAR_PATTERN.search(text)
        lookup_year = int(year_match.group(1)) if year_match else None
        result = fetch_sr_cached(conv, sr_id, lookup_year)
        if result["status"] == "not_found":
            return {"type": "text", "text": result["message"]}
        if result["status"] != "ok":
            return {"type": "text", "text": result.get("message", "Something went wrong.")}

        data = result["data"]
        doc_title = extract_doc_title(data, sr_id)
        record_recent(session, sr_id, doc_title)

        pending_q = conv.pop("pending_field_question", None)
        if is_bare_number and pending_q:
            return answer_field_question(sr_id, data, pending_q)

        if GENERIC_DETAILS_WORDS.search(text) or is_bare_number:
            rows = matcher.build_fixed_order_rows(data, SR_OVERVIEW_FIELDS)
            # "ID" isn't in the Workspace response body at all (confirmed
            # 2026-08-14) -- it's only ever known from the URL/lookup itself,
            # so it's filled in here directly rather than via find_field.
            rows = [(label, sr_id if label == "ID" and not value else value) for label, value in rows]

            # these come back embedded directly in the same Workspace
            # response, already nested via "children" (not a separate SPM
            # call keyed off the SR's own id, which returned nothing useful
            # in testing -- SR is a different underlying platform surface
            # than SP/CW's Sourcing Project Management API).
            document_rows = []
            if isinstance(data, dict) and data.get("documents"):
                document_rows = build_document_rows_from_nested(data["documents"])

            # Tasks: DROPPED 2026-08-14, per explicit user decision, after
            # confirming there's no way to make this fast. The only real
            # data source (a custom Operational Reporting view,
            # document_task_view) has no server-side filter by SR id at
            # all (confirmed via its own metadata) and ERP enforces both
            # a low per-request record cap (quotaExceeded) and a real
            # ~3/min rate limit on it -- so any per-SR lookup means a slow,
            # paced, multi-minute date-window scan with no way to make it
            # "click the tab and see it" like CW/SP's Tasks (one fast
            # single-id SPM call). The old scan/background-job code
            # (sr_client.get_sourcing_request_tasks, /api/sr_tasks/*) is
            # left in place unused rather than deleted, in case a real
            # per-id endpoint or filter surfaces later.
            #
            # Teams: no real data source found for this at all (the SPM
            # endpoint doesn't recognize SR ids -- confirmed via the
            # sourcing-approval API's own docs stating Sourcing Requests
            # aren't exposed as an object in the Sourcing Project
            # Management API's object model -- and the Workspace response
            # itself has no team roster, only a flat history log). Left
            # empty; revisit if a real source turns up.
            combined_raw = dict(data) if isinstance(data, dict) else {"data": data}

            return {"type": "sectioned_panel", "title": f"Sourcing Request \u2014 {sr_id}",
                    "sections": [("Overview", rows)], "raw_data": combined_raw, "task_rows": [],
                    "tasks_unavailable": "Tasks aren't available for Sourcing Requests -- the ERP's API has no "
                                          "fast per-record lookup for this data (unlike Sourcing Projects and "
                                          "Contracts).",
                    "team_rows": [], "document_rows": document_rows, "doc_id": sr_id,
                    "tags": storage.get_tags(sr_id), "smart_tags": matcher.compute_smart_tags(data)}

        return answer_field_question(sr_id, data, text)

    match = REQ_PATTERN.search(text)
    if match:
        req_id = match.group(0).upper()
        conv["last_req_id"] = req_id
        conv["module"] = "req"
        access = access_policy.check_module_access(get_identity_with_groups(session), "req")
        if not access["allowed"]:
            return access_policy.denied_response("req", access["reason"])
        seg_candidates = matcher.extract_candidates(text)
        is_bare_number = not seg_candidates

        # Try the richer Document Approval API FIRST. This deliberately
        # doesn't gate on (or wait for) the flat Operational Reporting
        # fetch below, because that API enforces a hard 31-day createdDate
        # case: AW824222) would otherwise fail here before ever getting a
        # chance to be found by the newer, non-date-windowed API.
        approval_result = fetch_req_approval_cached(conv, req_id)
        approval_detail = approval_result["data"] if approval_result.get("status") == "ok" else None

        flat_result = fetch_req_cached(conv, req_id, approval_detail) if req_client.credentials_configured() else {"status": "not_configured"}
        flat_data = flat_result["data"] if flat_result.get("status") == "ok" else None

        if not approval_detail and not flat_data:
            if flat_result.get("status") == "not_configured" and approval_result.get("status") == "not_configured":
                return {"type": "text", "text": "Requisition lookups need either EDAA_PROC_REPORT_* "
                                                  "or EDAA_DOC_APPROVAL_* set in the environment."}
            # uniqueName-filtered lookup is NOT date-limited (finds
            # requisitions from any year), unlike the flat view's 31-day
            # cap -- so it's the authoritative "does this exist" check.
            # If IT failed for a reason other than a confirmed not_found
            # (e.g. a transient network/auth hiccup), that's very
            # different from the requisition genuinely not existing, and
            # showing the flat view's plain "not found in the last ~30
            # days" message here would be actively misleading -- that
            # message was only ever meant for when the flat view itself
            # is the one being consulted directly, not as a stand-in for
            # "doesn't exist anywhere."
            if approval_result.get("status") == "not_found":
                return {"type": "text", "text": approval_result["message"]}
            if approval_result.get("status") not in ("ok", "not_configured"):
                return {"type": "text", "text": f"Couldn't confirm whether {req_id} exists -- the Document "
                                                  f"Approval API lookup failed ({approval_result.get('message', 'unknown error')}). "
                                                  f"This is usually transient -- try again in a moment."}
            if flat_result.get("status") == "not_found":
                return {"type": "text", "text": flat_result["message"]}
            return {"type": "text", "text": flat_result.get("message") or approval_result.get("message")
                                              or "Something went wrong looking up that requisition."}

        combined_data = dict(flat_data) if flat_data else {}
        if approval_detail:
            combined_data["_document_approval_detail (fetched separately, full header/line-item detail)"] = approval_detail

        doc_title = extract_doc_title(approval_detail or flat_data, req_id)
        record_recent(session, req_id, doc_title)

        pending_q = conv.pop("pending_field_question", None)
        if is_bare_number and pending_q:
            return answer_field_question(req_id, combined_data, pending_q)

        if APPROVAL_TASK_PATTERN.search(text):
            return answer_req_approval_question(conv, req_id)

        if GENERIC_DETAILS_WORDS.search(text) or is_bare_number:
            if approval_detail:
                # endpoint's response is much sparser than expected --
                # mostly missing the rich header business fields (Company
                # Code, Purchasing Unit, etc.). Those live in the flat
                # Operational Reporting data instead, which is why Overview
                # sources from combined_data (both merged) rather than
                # approval_detail alone.
                overview_rows = matcher.build_fixed_order_rows(combined_data, REQ_OVERVIEW_FIELDS)
                ship_to_postal = _extract_req_ship_to_postal_address(combined_data)
                if ship_to_postal:
                    overview_rows = [(label, ship_to_postal if label == "Ship-to Postal Address" and not value else value)
                                      for label, value in overview_rows]
                line_items = build_req_line_item_rows(approval_detail, flat_data)
                approval_flow = req_client.build_approval_flow(approval_detail)
                # Orders/Receipts/History, matching the real ERP UI's own
                # Summary/Orders/Receipts/History tab structure -- History
                # is confirmed-real (approval_detail's own "records"),
                # Orders/Receipts are best-effort (see each builder's
                # docstring for exactly which fields are approximated).
                history_rows = build_req_history_rows(approval_detail)
                order_rows = build_req_order_rows(flat_data or {})
                receipt_rows = build_req_receipt_rows(flat_data or {}, approval_detail)
                return {
                    "type": "requisition_panel",
                    "title": f"Requisition \u2014 {req_id}",
                    "sections": [("Overview", overview_rows)],
                    "line_items": line_items,
                    "approval_flow": approval_flow,
                    "history_rows": history_rows,
                    "order_rows": order_rows,
                    "receipt_rows": receipt_rows,
                    "raw_data": combined_data,
                    "doc_id": req_id,
                    "tags": storage.get_tags(req_id),
                    "smart_tags": matcher.compute_smart_tags(combined_data),
                }
            # Fall back to the flat view if the Document Approval API
            # isn't configured/available for this record yet -- keeps
            # "<requisition> Details" working either way.
            rows = matcher.build_summary_rows(flat_data or {})
            return {"type": "panel", "title": f"Requisition \u2014 {req_id}", "rows": rows, "doc_id": req_id,
                    "tags": storage.get_tags(req_id), "smart_tags": matcher.compute_smart_tags(flat_data or {})}

        return answer_field_question(req_id, combined_data, text)

    match = PO_PATTERN.search(text)
    if match:
        po_id = match.group(1)
        conv["last_po_id"] = po_id
        conv["module"] = "po"
        access = access_policy.check_module_access(get_identity_with_groups(session), "po")
        if not access["allowed"]:
            return access_policy.denied_response("po", access["reason"])
        if not po_client.credentials_configured():
            return {"type": "text", "text": "Purchase Order lookups need EDAA_PO_* (and EDAA_PO_NETWORK_ID) set in the environment."}

        result = fetch_po_cached(conv, po_id)
        if result["status"] == "not_found":
            fallback = _po_panel_from_requisition_fallback(conv, po_id)
            if fallback:
                return fallback
            return {"type": "text", "text": result["message"]}
        if result["status"] != "ok":
            return {"type": "text", "text": result.get("message", "Something went wrong looking up that purchase order.")}

        header = result["header"]
        items = result["items"]
        doc_title = extract_doc_title(header, po_id)
        record_recent(session, po_id, doc_title)

        pending_q = conv.pop("pending_field_question", None)
        is_bare_number = not matcher.extract_candidates(text)
        if is_bare_number and pending_q:
            return answer_field_question(po_id, header, pending_q)

        if not (GENERIC_DETAILS_WORDS.search(text) or is_bare_number):
            return answer_field_question(po_id, header, text)

        # Field names for this API are not yet confirmed against a real
        # payload (see po_client.py's module docstring) -- Overview uses
        # the same generic key-value dump (build_summary_rows) already
        # proven out for every other module's own first pass, rather than
        # a fixed field list guessed blind. Same for each line item block.
        # Once the user's first real test confirms the actual field names
        # (via the Logs panel), these can be tightened into fixed-order
        # sections the same way Requisitions' line items were.
        overview_rows = matcher.build_summary_rows(header)
        item_blocks = []
        for idx, item in enumerate(items, start=1):
            item_rows = matcher.build_summary_rows(item)
            label = (item.get("description") if isinstance(item.get("description"), str) else None) \
                or item.get("lineDescription") or item.get("title") or item.get("commodity") or f"Line {idx}"
            display_label = f"Line {idx} — {label}" if label != f"Line {idx}" else label
            item_blocks.append({"label": display_label, "sections": [("Item Details", item_rows)]})

        # "Back to Requisition" -- conv["last_req_id"] is set whenever a
        # requisition detail view was opened (and never cleared on
        # switching modules), so the normal flow of "open a requisition ->
        # click a PO on its Orders tab" always has the right id here. If a
        # PO is looked up directly without visiting a requisition first,
        # this is simply absent -- same "last viewed X" convention already
        # used for last_cw_id/last_sp_id/last_sr_id elsewhere.
        source_req_id = conv.get("last_req_id")

        return {
            "type": "po_panel",
            "title": f"Purchase Order — {po_id}",
            "overview_rows": overview_rows,
            "line_items": item_blocks,
            "raw_data": {"header": header, "items": items},
            "doc_id": po_id,
            "tags": storage.get_tags(po_id),
            "smart_tags": matcher.compute_smart_tags(header),
            "predecessor_id": source_req_id,
            "link_label": f"Back to Requisition {source_req_id}" if source_req_id else None,
        }

    if conv.get("last_cw_id"):
        cw_id = conv["last_cw_id"]
        result = fetch_cw_cached(conv, cw_id)
        if result["status"] == "ok":
            if TASK_LIST_PATTERN.search(text):
                return answer_task_list_question(cw_id)
            if APPROVAL_TASK_PATTERN.search(text):
                return answer_approval_task_question(cw_id, text)
            return answer_field_question(cw_id, result["data"], text)

    if conv.get("last_sp_id"):
        sp_id = conv["last_sp_id"]
        result = fetch_sp_cached(conv, sp_id)
        if result["status"] == "ok":
            return answer_field_question(sp_id, result["data"], text)

    if conv.get("last_sr_id"):
        sr_id = conv["last_sr_id"]
        result = fetch_sr_cached(conv, sr_id)
        if result["status"] == "ok":
            return answer_field_question(sr_id, result["data"], text)

    if conv.get("last_po_id"):
        po_id = conv["last_po_id"]
        result = fetch_po_cached(conv, po_id)
        if result["status"] == "ok":
            return answer_field_question(po_id, result["header"], text)

    if conv.get("last_req_id"):
        req_id = conv["last_req_id"]
        if APPROVAL_TASK_PATTERN.search(text):
            return answer_req_approval_question(conv, req_id)
        approval_result = fetch_req_approval_cached(conv, req_id)
        approval_detail = approval_result["data"] if approval_result.get("status") == "ok" else None
        flat_result = fetch_req_cached(conv, req_id, approval_detail) if req_client.credentials_configured() else {"status": "not_configured"}
        data = dict(flat_result["data"]) if flat_result.get("status") == "ok" else {}
        if approval_result.get("status") == "ok":
            data["_document_approval_detail (fetched separately, full header/line-item detail)"] = approval_result["data"]
        if data:
            return answer_field_question(req_id, data, text)

    if conv.get("last_search_ids"):
        options = conv["last_search_ids"][:15]
        conv["pending_field_question"] = text
        doc_labels = {"sp": "Sourcing Project", "sr": "Sourcing Request", "cw": "Contract", "req": "Requisition"}
        doc_label = doc_labels.get(conv.get("last_search_type"), "Contract")
        return {
            "type": "disambiguation",
            "prompt": f"Which {doc_label} did you mean?",
            "options": options,
        }

    return {"type": "text", "text": "I couldn't find a document number in that message. Try including a CW, WS, SR, or AW number, e.g. \"CW48213 details\", \"WS5780609956 details\", \"SR5564419349 details\", or \"AW824148 details\"."}


def answer_field_question(cw_id: str, data: dict, text: str) -> dict:
    candidates = matcher.extract_candidates(text, data)
    if not candidates:
        return {"type": "text", "text": f"I couldn't find that field for {cw_id}."}

    found = matcher.find_field(data, candidates)
    if not found:
        return {"type": "text", "text": f"I couldn't find that field for {cw_id}. Try \"details\" for the full record."}

    if found[0] == "__AMBIGUOUS__":
        options = [label for label, value in found[1]]
        return {"type": "disambiguation", "prompt": "Which field did you mean?", "options": options}

    label, value = found
    return {"type": "text", "text": f"{label}: {value}"}


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE == "off" or get_identity(session):
        # Nothing to log into, or already logged in -- either way there's
        # no reason to show this page.
        resp = RedirectResponse(url="/", status_code=303)
        return apply_session_cookie(resp, session_id, is_new)
    resp = templates.TemplateResponse(request, "login.html", {
        "css_v": asset_version("style.css"), "auth_mode": config.AUTH_MODE,
    })
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/auth/sso/start")
async def auth_sso_start(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE != "sso" or not sso_auth.is_sso_configured():
        return JSONResponse({"status": "error", "message": "SSO isn't configured yet."}, status_code=400)
    state = sso_auth.new_state()
    session["sso_state"] = state
    resp = RedirectResponse(url=sso_auth.build_authorization_url(state), status_code=303)
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    error_resp = RedirectResponse(url="/login?error=sso_failed", status_code=303)

    if config.AUTH_MODE != "sso":
        return apply_session_cookie(RedirectResponse(url="/", status_code=303), session_id, is_new)

    params = request.query_params
    code = params.get("code")
    state = params.get("state")
    expected_state = session.pop("sso_state", None)
    if not code or not state or not expected_state or state != expected_state:
        logger.warning("SSO callback rejected -- missing or mismatched state (possible CSRF or a stale/replayed link).")
        return apply_session_cookie(error_resp, session_id, is_new)

    try:
        result = sso_auth.exchange_code_for_identity(code)
    except Exception:
        logger.exception("Unhandled error during SSO code exchange")
        return apply_session_cookie(error_resp, session_id, is_new)
    if result["status"] != "ok":
        logger.warning(f"SSO login failed: {result.get('message')}")
        return apply_session_cookie(error_resp, session_id, is_new)

    mapping = identity_map.resolve(result["email"])
    if not mapping.get("ERP_user_id"):
        logger.warning(f"SSO login succeeded for {result['email']!r} but no ERP User ID mapping exists yet "
                        f"in backend/data/sso_identity_map.json -- \"My X\" lookups won't work for this person "
                        f"until one is added.")
    session["identity"] = {
        "user_id": mapping.get("ERP_user_id") or "",
        "display_name": mapping.get("display_name") or result["display_name"],
        "email": result["email"], "source": "sso",
    }
    logger.info(f"Login (SSO): {result['email']} signed in -- mapped ERP User ID: "
                f"{mapping.get('ERP_user_id') or 'NONE (needs a sso_identity_map.json entry)'}")
    resp = RedirectResponse(url="/", status_code=303)
    return apply_session_cookie(resp, session_id, is_new)


@app.post("/api/login")
async def api_login(request: Request):
    body = await request.json()
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE != "credentials":
        return JSONResponse({"status": "error", "message": "Credential login isn't enabled."}, status_code=400)
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    result = local_auth.verify_credentials(username, password)
    if result["status"] != "ok":
        return JSONResponse(result)
    session["identity"] = {
        "user_id": result["ERP_user_id"], "display_name": result["display_name"], "source": "local",
    }
    logger.info(f"Login (credentials): {username} signed in as {result['display_name']} "
                f"(ERP User ID: {result['ERP_user_id'] or 'NONE set on this local account'})")
    resp = JSONResponse({"status": "ok", "display_name": result["display_name"]})
    return apply_session_cookie(resp, session_id, is_new)


@app.post("/api/logout")
async def api_logout(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    session["identity"] = None
    resp = JSONResponse({"status": "ok"})
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE != "off" and not get_identity(session):
        resp = RedirectResponse(url="/login", status_code=303)
        return apply_session_cookie(resp, session_id, is_new)
    resp = templates.TemplateResponse(request, "home.html", {
        "css_v": asset_version("style.css"), "display_name": identity_first_name(session),
    })
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE != "off" and not get_identity(session):
        resp = RedirectResponse(url="/login", status_code=303)
        return apply_session_cookie(resp, session_id, is_new)
    identity = get_identity(session)
    resp = templates.TemplateResponse(request, "chat.html", {
        "css_v": asset_version("style.css"), "js_v": asset_version("app.js"),
        "voice_v": asset_version("voice.js"),
        "identity_name": (identity or {}).get("display_name", ""),
        "auth_mode": config.AUTH_MODE,
    })
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/api/logs")
async def get_logs():
    return {"lines": list(_LOG_BUFFER)}


@app.get("/api/team_users/{doc_id}/{group_id}")
async def get_team_users_endpoint(doc_id: str, group_id: str):
    """Fetched on demand when a team group is clicked in the Teams tab --
    not prefetched for every group up front, since a CW/SP can have several
    groups and this is a separate API call per group."""
    if not sp_client.get_sp_profile().is_configured():
        return JSONResponse({"status": "error", "message": "Sourcing Project Management credentials not configured."},
                             status_code=400)
    result = sp_client.get_team_users(doc_id, group_id)
    if result.get("status") == "not_found":
        return JSONResponse({"status": "ok", "users": []})
    if result.get("status") != "ok":
        return JSONResponse({"status": "error", "message": result.get("message", "Something went wrong.")},
                             status_code=502)
    users = build_user_rows(extract_users_list(result["data"]))
    return JSONResponse({"status": "ok", "users": users, "raw": result["data"]})


# can genuinely take several minutes now that it's correctly paced to avoid
# the ERP's real rate limit (see sr_client's v3 docstring) -- too long to hold
# open a single synchronous HTTP request/browser fetch. Run as a background
# job instead: POST .../start kicks it off in a thread and returns
# immediately with a job_id; the frontend polls .../poll for live progress
# and the final result. In-memory only (fine for a single-user app; a
# restart just means an in-flight job has to be started again).
_sr_task_jobs = {}
_SR_TASK_JOB_TTL_SECONDS = 30 * 60  # prune finished jobs after 30 min so this dict can't grow forever


def _prune_sr_task_jobs():
    cutoff = time.time() - _SR_TASK_JOB_TTL_SECONDS
    for jid in [j for j, job in _sr_task_jobs.items() if job.get("finished_at", time.time()) < cutoff]:
        del _sr_task_jobs[jid]


def _run_sr_tasks_job(job_id: str, sr_id: str, year: int = None):
    job = _sr_task_jobs[job_id]

    def on_progress(done, total, note):
        job["done_calls"] = done
        job["total_calls_estimate"] = total
        job["note"] = note

    try:
        result = sr_client.get_sourcing_request_tasks(sr_id, year, on_progress=on_progress)
        if result.get("status") != "ok":
            job["status"] = "error"
            job["message"] = result.get("message", "Something went wrong.")
        else:
            raw_tasks = result["tasks"]
            job["status"] = "done"
            job["tasks"] = build_sr_task_rows(raw_tasks)
            job["raw"] = raw_tasks
            job["truncated"] = result.get("truncated", False)
    except Exception as e:
        logger.exception(f"[{sr_id}] SR tasks background job {job_id} crashed")
        job["status"] = "error"
        job["message"] = f"Unexpected error: {e}"
    finally:
        job["finished_at"] = time.time()


@app.post("/api/sr_tasks/{sr_id}/start")
async def start_sr_tasks_job(sr_id: str, year: int = None):
    """Kicks off the background scan and returns a job_id immediately;
    poll /api/sr_tasks/{sr_id}/poll?job_id=... for progress/results."""
    if not sr_client.credentials_configured():
        return JSONResponse({"status": "error", "message": "Sourcing Request credentials not configured."},
                             status_code=400)
    _prune_sr_task_jobs()
    job_id = uuid.uuid4().hex
    _sr_task_jobs[job_id] = {
        "status": "running", "sr_id": sr_id, "done_calls": 0, "total_calls_estimate": 1,
        "note": "Starting…", "started_at": time.time(),
    }
    threading.Thread(target=_run_sr_tasks_job, args=(job_id, sr_id, year), daemon=True).start()
    return JSONResponse({"status": "ok", "job_id": job_id})


@app.get("/api/sr_tasks/{sr_id}/poll")
async def poll_sr_tasks_job(sr_id: str, job_id: str):
    job = _sr_task_jobs.get(job_id)
    if not job:
        return JSONResponse({"status": "error", "message": "Unknown or expired job."}, status_code=404)
    if job["status"] == "running":
        return JSONResponse({
            "status": "running", "done_calls": job["done_calls"],
            "total_calls_estimate": job["total_calls_estimate"], "note": job["note"],
        })
    if job["status"] == "error":
        return JSONResponse({"status": "error", "message": job.get("message", "Something went wrong.")},
                             status_code=502)
    return JSONResponse({"status": "ok", "tasks": job["tasks"], "raw": job["raw"], "truncated": job["truncated"]})


# 2026-08-19: same background-job pattern as _sr_task_jobs above, applied to
# the requisition Operational Reporting queries (date-range search, year
# scan, supplier spend). Added after a live session showed a SINGLE async
# job window can now legitimately take anywhere from under a minute to over
# 15 minutes depending on the ERP's own backend queue congestion -- far too
# long, and far too unpredictable, to hold open a single synchronous
# /api/message request/browser fetch (that's what was causing the
# frontend's "Could not reach the server" errors even on real eventual
# successes). Every req query that can hit the Reporting API now goes
# through this instead: /api/message returns a "pending" placeholder
# immediately with a job_id, the actual ERP work happens in a background
# thread, and the frontend polls /api/req_scan/poll until it's done, then
# swaps the placeholder bubble for the real answer. In-memory only (fine
# for a single-user app; a restart just means an in-flight job has to be
# re-asked).
_req_scan_jobs = {}
_REQ_SCAN_JOB_TTL_SECONDS = 30 * 60


def _prune_req_scan_jobs():
    cutoff = time.time() - _REQ_SCAN_JOB_TTL_SECONDS
    for jid in [j for j, job in _req_scan_jobs.items() if job.get("finished_at", time.time()) < cutoff]:
        del _req_scan_jobs[jid]


def _apply_req_creator_result_state(conv: dict, result: dict):
    """Same conv-state bookkeeping every req creator_results call site did
    inline before backgrounding -- factored out so it can run from
    _run_req_scan_job once the real result is ready, instead of at kickoff
    time when only the "pending" placeholder exists."""
    if result.get("type") == "creator_results":
        conv["last_search_ids"] = [opt.split(" — ")[0].strip() for opt in result["options"]]
        conv["last_search_type"] = "req"
        conv["module"] = "req"
        conv["last_cw_id"] = None
        conv["last_sp_id"] = None
        conv["last_sr_id"] = None
        conv["last_req_id"] = None


def _run_req_scan_job(job_id: str, conv: dict, fn, args: tuple, kwargs: dict, on_complete):
    job = _req_scan_jobs[job_id]
    try:
        result = fn(*args, **kwargs)
        if on_complete:
            on_complete(result)
        job["status"] = "done"
        job["result"] = result
    except Exception as e:
        logger.exception(f"req scan background job {job_id} crashed")
        result = {"type": "text", "text": f"Something went wrong while working on that in the background: {e}"}
        job["status"] = "error"
        job["message"] = str(e)
        job["result"] = result
    finally:
        job["finished_at"] = time.time()
    # Patch the matching conv["history"] entry (found by job_id, set on the
    # placeholder result below) in place, so a later page reload/history
    # replay shows the finished answer instead of "still working on it"
    # forever -- record_turn already appended that placeholder right after
    # this job was kicked off, before this background thread could
    # possibly have finished.
    for turn in conv["history"]:
        turn_result = turn.get("result")
        if isinstance(turn_result, dict) and turn_result.get("job_id") == job_id:
            turn["result"] = result
            break


def _start_req_scan_job(conv: dict, fn, args: tuple = (), kwargs: dict = None, on_complete=None,
                         question: str = None) -> dict:
    _prune_req_scan_jobs()
    job_id = uuid.uuid4().hex
    # "question" is stored so the eventual poll response can remind the
    # frontend what this delayed answer is actually answering -- without
    # it, the real result just appears as a new bubble wherever the chat
    # happens to be by the time the background job finishes, which could
    # be several messages away from the question that triggered it.
    _req_scan_jobs[job_id] = {"status": "running", "started_at": time.time(), "question": question}
    threading.Thread(target=_run_req_scan_job, args=(job_id, conv, fn, args, kwargs or {}, on_complete),
                      daemon=True).start()
    return {"type": "pending", "job_id": job_id,
            "text": "Got it -- this needs live ERP data and can take a few minutes (sometimes longer if "
                    "the ERP's backend is busy right now). I'll fill in the real answer here automatically once "
                    "it's ready -- no need to ask again."}


@app.get("/api/req_scan/poll")
async def poll_req_scan_job(job_id: str):
    job = _req_scan_jobs.get(job_id)
    if not job:
        return JSONResponse({"status": "error", "message": "Unknown or expired job."}, status_code=404)
    if job["status"] == "running":
        return JSONResponse({"status": "running"})
    if job["status"] == "error":
        return JSONResponse({"status": "error", "message": job.get("message", "Something went wrong.")},
                             status_code=502)
    return JSONResponse({"status": "ok", "result": job["result"], "question": job.get("question")})


_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _formula_safe_cell(value):
    """CONFIRMED 2026-08-14: a cell whose text starts with =, +, -, or @
    gets auto-evaluated as a formula by Excel/Numbers/Sheets on CSV import
    (this is what broke the "=== Sheet Name ===" divider rows -- they all
    start with "="). openpyxl does the same thing for .xlsx cells assigned
    a string starting with "=". A real ERP field can just as easily start
    with one of these (a phone number "+1 415...", a negative amount
    "-250.00", an "@mention", an ID) so every cell -- not just the
    dividers -- gets this safeguard, not only the divider text. Prefixing
    with a leading apostrophe is the standard, widely-used defense: it
    forces text interpretation and is the same convention Excel itself
    uses for "stored as text" cells."""
    if value is None:
        return ""
    text = str(value)
    if text[:1] in _FORMULA_TRIGGER_CHARS:
        return "'" + text
    return text


def _formula_safe_row(row):
    return [_formula_safe_cell(v) for v in row]


_INVALID_XLSX_SHEET_CHARS = re.compile(r'[\[\]:*?/\\]')


def _safe_sheet_name(name: str, used: set) -> str:
    """Excel worksheet names: max 31 chars, no [ ] : * ? / \\, must be
    unique within the workbook. Used to turn whatever sheet name the
    frontend sends (Overview / Tasks / Teams / Documents / Line Items /
    Orders / Receipts / History) into something openpyxl will accept."""
    cleaned = _INVALID_XLSX_SHEET_CHARS.sub('', name or 'Sheet')[:31].strip() or 'Sheet'
    candidate = cleaned
    i = 2
    while candidate in used:
        suffix = f' ({i})'
        candidate = cleaned[: 31 - len(suffix)] + suffix
        i += 1
    used.add(candidate)
    return candidate


@app.post("/api/export/{fmt}")
async def export_document(fmt: str, request: Request):
    """Whole-record export (per the user's explicit scope choice: one file
    per document, not a separate export per tab). The frontend already has
    every tab's data sitting in memory at render time -- Overview, Tasks,
    Teams, Documents, Line Items, and (for Requisitions) Orders/Receipts/
    History, whichever ones actually apply to the open document -- so it
    POSTs that straight over as a list of {name, headers, rows} sheets
    rather than this endpoint re-fetching anything from ERP itself.

    .xlsx gets one real worksheet per sheet (bold header row, auto-sized
    columns). .csv can't hold multiple sheets, so sheets are concatenated
    one after another with a "=== Sheet Name ===" divider line."""
    if fmt not in ("xlsx", "csv"):
        return JSONResponse({"status": "error", "message": "Unsupported export format."}, status_code=400)

    body = await request.json()
    filename = (body.get("filename") or "export").strip() or "export"
    filename = re.sub(r'[^\w\-. ]', '_', filename)
    sheets = [s for s in (body.get("sheets") or []) if isinstance(s, dict) and s.get("rows")]
    if not sheets:
        return JSONResponse({"status": "error", "message": "Nothing to export."}, status_code=400)

    if fmt == "xlsx":
        wb = Workbook()
        wb.remove(wb.active)
        used_names = set()
        for sheet in sheets:
            ws = wb.create_sheet(_safe_sheet_name(sheet.get("name") or "Sheet", used_names))
            headers = sheet.get("headers") or []
            rows = [_formula_safe_row(r) for r in (sheet.get("rows") or [])]
            if headers:
                ws.append(headers)
                for cell in ws[1]:
                    cell.font = Font(bold=True)
            for row in rows:
                ws.append(row)
            for col_idx, header in enumerate(headers, start=1):
                lengths = [len(str(header))]
                for row in rows:
                    if col_idx - 1 < len(row) and row[col_idx - 1] is not None:
                        lengths.append(len(str(row[col_idx - 1])))
                ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max(lengths) + 2, 10), 60)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
        )

    out = io.StringIO()
    writer = csv_module.writer(out)
    for i, sheet in enumerate(sheets):
        if i > 0:
            writer.writerow([])
        # "---" instead of the original "===" -- a leading "=" is exactly
        # what triggered Excel/Numbers to treat this divider as a broken
        # formula (see _formula_safe_cell above); "-" alone doesn't trigger
        # formula mode for non-numeric text like this.
        writer.writerow([f"--- {sheet.get('name') or 'Sheet'} ---"])
        headers = sheet.get("headers") or []
        if headers:
            writer.writerow(headers)
        for row in sheet.get("rows") or []:
            writer.writerow(_formula_safe_row(row))
    csv_bytes = ("﻿" + out.getvalue()).encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
    )


@app.post("/api/open_module")
async def open_module(request: Request):
    """Gives each module its own dedicated conversation thread, rather than
    mixing CW/SP/SR lookups into whatever conversation happened to be
    active -- reopens the most recently active existing conversation for
    this module if one exists, otherwise starts a genuinely fresh one,
    pre-tagged with the module so its quick-actions bar shows correctly
    even before any message has been sent."""
    body = await request.json()
    module_key = body.get("module")
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)

    existing = [
        (cid, c) for cid, c in session["conversations"].items()
        if c.get("module") == module_key and c["history"]
    ]
    if existing:
        existing.sort(key=lambda item: item[1]["updated_at"], reverse=True)
        conv_id = existing[0][0]
    else:
        conv_id = str(uuid.uuid4())
        new_conv = _new_conversation()
        new_conv["module"] = module_key
        session["conversations"][conv_id] = new_conv

    session["active_conversation_id"] = conv_id
    resp = JSONResponse({"conversation_id": conv_id, "is_existing": bool(existing)})
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/api/recent")
async def get_recent(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    resp = JSONResponse({"recent": get_session(session_id)["recent"]})
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/api/tag_definitions")
async def api_tag_definitions():
    return JSONResponse({
        "groups": [
            {"module": module_key, "section": section, "tags": [{"key": k, "label": l} for k, l in tags]}
            for module_key, section, tags in TAG_DEFINITIONS
        ]
    })


@app.post("/api/tag_search")
async def api_tag_search(request: Request):
    body = await request.json()
    tag_key = body.get("tag") or ""
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    conv = get_active_conversation(session)
    try:
        result = run_tag_search(conv, tag_key, get_identity_with_groups(session))
    except Exception:
        logger.exception(f"Unhandled error running tag search for {tag_key!r}")
        result = {"type": "text", "text": "Something went wrong on my end -- check the Logs panel for details."}
    record_turn(conv, TAG_LABELS.get(tag_key, f"#{tag_key}"), result)
    resp = JSONResponse(result)
    return apply_session_cookie(resp, session_id, is_new)


@app.post("/api/message")
async def post_message(request: Request):
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "Empty message."}, status_code=400)

    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    conv = get_active_conversation(session)
    try:
        result = handle_message(session, conv, text)
        if result.get("type") == "text" and not (result.get("text") or "").strip():
            logger.warning(f"handle_message produced an empty text response for: {text!r}")
            result = {"type": "text", "text": "I didn't get a usable result for that -- check the Logs panel for details."}
    except Exception:
        logger.exception("Unhandled error processing message")
        result = {"type": "text", "text": "Something went wrong on my end -- check the Logs panel for details."}
    record_turn(conv, text, result)
    resp = JSONResponse(result)
    return apply_session_cookie(resp, session_id, is_new)


# ---------------------------------------------------------------------------
# Voice (optional add-on). The browser records audio and POSTs it here; it is
# transcribed locally by backend/core/voice_stt.py. The transcript is then
# sent through the normal /api/message path by the browser, so every existing
# behaviour (sessions, access policy, rendering) is unchanged.
# These routes apply the same login rule as the pages: when AUTH_MODE is not
# "off", you must be signed in.
# ---------------------------------------------------------------------------
def _voice_gate(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if config.AUTH_MODE != "off" and not get_identity(session):
        return None, JSONResponse({"status": "error", "message": "Please sign in first."}, status_code=401)
    return (session_id, is_new), None


@app.get("/api/voice/status")
async def voice_status(request: Request):
    ok, err = _voice_gate(request)
    if err:
        return err
    voice_stt.warm_up()   # start loading the speech model in the background
    info = voice_stt.status()
    info["speech_formatter"] = voice_to_speech is not None
    return apply_session_cookie(JSONResponse(info), *ok)


@app.post("/api/voice/transcribe")
async def voice_transcribe(request: Request):
    ok, err = _voice_gate(request)
    if err:
        return err
    audio = await request.body()
    result = await run_in_threadpool(voice_stt.transcribe_bytes, audio)
    if result.get("status") == "ok":
        logger.info(f"[voice] heard: {result.get('raw')!r} -> sending as: {result.get('text')!r}")
    return apply_session_cookie(JSONResponse(result), *ok)


@app.post("/api/voice/speak")
async def voice_speak(request: Request):
    """Turns a result (as returned by /api/message) into a short sentence
    suitable for reading aloud. Pure formatting -- reads no ERP data."""
    ok, err = _voice_gate(request)
    if err:
        return err
    if voice_to_speech is None:
        return JSONResponse({"status": "error", "message": "The voice/ package isn't installed."}, status_code=501)
    body = await request.json()
    return apply_session_cookie(JSONResponse({"status": "ok", "text": voice_to_speech(body.get("result"))}), *ok)


@app.post("/api/clear")
async def clear_session(request: Request):
    """Starts a genuinely NEW conversation -- the previous one (if it has
    any messages) remains listed in /api/conversations, reopenable later,
    the same way Claude's own Recents keeps past chats around after you
    start a new one.

    BUGFIX 2026-08-02: the old conversation used to keep its module tag
    (e.g. "cw") after being cleared. open_module() -- used every time a
    sidebar module nav item is clicked -- reopens the most recently
    updated EXISTING conversation for that module if one has any history,
    which is exactly what you want when switching between modules
    mid-conversation. But it meant the just-cleared conversation (still
    tagged "cw", still full of history) was exactly what got reopened the
    next time the Contract nav item was clicked -- "Clear Chat"
    looked like it worked until you switched modules and came back.
    Untagging the old conversation's module here (it stays fully intact
    and still shows up in Recents -- it just no longer answers to "the
    current conversation for module X") is what actually fixes it."""
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    old_conv = get_active_conversation(session)
    old_conv["module"] = None
    new_id = str(uuid.uuid4())
    session["conversations"][new_id] = _new_conversation()
    session["active_conversation_id"] = new_id
    resp = JSONResponse({"status": "ok"})
    return apply_session_cookie(resp, session_id, is_new)


@app.post("/api/switch_conversation")
async def switch_conversation(request: Request):
    """Makes a past conversation the active one again -- so continuing to
    chat appends to that same conversation, matching how reopening an old
    Claude chat lets you keep talking in it, not just view it read-only."""
    body = await request.json()
    conv_id = body.get("conversation_id")
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    if conv_id in session["conversations"]:
        session["active_conversation_id"] = conv_id
    resp = JSONResponse({"status": "ok"})
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/api/conversations")
async def get_conversations(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    convs = [
        {"id": cid, "title": c["title"], "updated_at": c["updated_at"]}
        for cid, c in session["conversations"].items() if c["history"]
    ]
    convs.sort(key=lambda c: c["updated_at"], reverse=True)
    resp = JSONResponse({"conversations": convs})
    return apply_session_cookie(resp, session_id, is_new)


@app.get("/api/history")
async def get_history(request: Request):
    session_id, is_new = get_or_create_session_id(request)
    session = get_session(session_id)
    conv = get_active_conversation(session)
    resp = JSONResponse({"history": conv["history"], "conversation_id": session["active_conversation_id"], "module": conv.get("module")})
    return apply_session_cookie(resp, session_id, is_new)


# ---------------------------------------------------------------- Tags & Notes
# Local-only feature: not tied to any ERP API, not scoped to a browser
# session either -- tags/notes on a document should be there the next time
# you look it up, from any session, since they describe the document
# itself rather than a particular chat. Backed by storage.py's JSON file.

@app.get("/api/tags/{doc_id}")
async def api_get_tags(doc_id: str):
    return JSONResponse({"tags": storage.get_tags(doc_id)})


@app.post("/api/tags/{doc_id}")
async def api_add_tag(doc_id: str, request: Request):
    body = await request.json()
    tag = (body.get("tag") or "").strip()
    if not tag:
        return JSONResponse({"error": "Tag text is required."}, status_code=400)
    return JSONResponse({"tags": storage.add_tag(doc_id, tag)})


@app.delete("/api/tags/{doc_id}/{tag}")
async def api_remove_tag(doc_id: str, tag: str):
    return JSONResponse({"tags": storage.remove_tag(doc_id, tag)})


@app.get("/api/notes/general")
async def api_get_general_notes():
    return JSONResponse({"notes": storage.get_general_notes()})


@app.post("/api/notes/general")
async def api_add_general_note(request: Request):
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "Note text is required."}, status_code=400)
    return JSONResponse({"note": storage.add_general_note(text)})


@app.put("/api/notes/general/{note_id}")
async def api_edit_general_note(note_id: str, request: Request):
    body = await request.json()
    ok = storage.edit_general_note(note_id, body.get("text") or "")
    if not ok:
        return JSONResponse({"error": "Note not found."}, status_code=404)
    return JSONResponse({"status": "ok"})


@app.delete("/api/notes/general/{note_id}")
async def api_delete_general_note(note_id: str):
    ok = storage.delete_general_note(note_id)
    if not ok:
        return JSONResponse({"error": "Note not found."}, status_code=404)
    return JSONResponse({"status": "ok"})


# NOTE: this catch-all per-document route is declared AFTER the "general"
# routes above on purpose -- FastAPI matches routes in declaration order,
# and "/api/notes/general" would otherwise never be reached because
# "/api/notes/{doc_id}" (with doc_id="general") would match first.
@app.get("/api/notes/{doc_id}")
async def api_get_notes(doc_id: str):
    return JSONResponse({"notes": storage.get_notes(doc_id)})


@app.post("/api/notes/{doc_id}")
async def api_add_note(doc_id: str, request: Request):
    body = await request.json()
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "Note text is required."}, status_code=400)
    return JSONResponse({"note": storage.add_note(doc_id, text)})


@app.put("/api/notes/{doc_id}/{note_id}")
async def api_edit_note(doc_id: str, note_id: str, request: Request):
    body = await request.json()
    ok = storage.edit_note(doc_id, note_id, body.get("text") or "")
    if not ok:
        return JSONResponse({"error": "Note not found."}, status_code=404)
    return JSONResponse({"status": "ok"})


@app.delete("/api/notes/{doc_id}/{note_id}")
async def api_delete_note(doc_id: str, note_id: str):
    ok = storage.delete_note(doc_id, note_id)
    if not ok:
        return JSONResponse({"error": "Note not found."}, status_code=404)
    return JSONResponse({"status": "ok"})
