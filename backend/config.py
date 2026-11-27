"""
backend/config.py
--------------------
Environment-based configuration. Fresh for this independent application --
loads its own env var names, separate from the desktop app's config.py.
"""
import os
from dotenv import load_dotenv

load_dotenv()

CW_TOKEN_URL = "https://erp.example.com/oauth/token"
CW_TOKEN_API_KEY = os.environ.get("EDAA_CW_TOKEN_API_KEY", "")
CW_CLIENT_ID = os.environ.get("EDAA_CW_CLIENT_ID", "")
CW_CLIENT_SECRET = os.environ.get("EDAA_CW_CLIENT_SECRET", "")
CW_API_KEY = os.environ.get("EDAA_CW_API_KEY", "")

SPM_TOKEN_URL = "https://erp.example.com/oauth/token"
SPM_TOKEN_API_KEY = os.environ.get("EDAA_SPM_TOKEN_API_KEY", "")
SPM_CLIENT_ID = os.environ.get("EDAA_SPM_CLIENT_ID", "")
SPM_CLIENT_SECRET = os.environ.get("EDAA_SPM_CLIENT_SECRET", "")
SPM_API_KEY = os.environ.get("EDAA_SPM_API_KEY", "")

SR_TOKEN_URL = "https://erp.example.com/oauth/token"
SR_TOKEN_API_KEY = os.environ.get("EDAA_SR_TOKEN_API_KEY", "")
SR_CLIENT_ID = os.environ.get("EDAA_SR_CLIENT_ID", "")
SR_CLIENT_SECRET = os.environ.get("EDAA_SR_CLIENT_SECRET", "")
SR_API_KEY = os.environ.get("EDAA_SR_API_KEY", "")

# single-record-by-id endpoint for Sourcing Requests --
# sourcing/v2/prod/records/{sr_id} -- with its own separate
# OAuth client, distinct from SR_* above (which is the older
# reporting-view flat export used by find_sourcing_requests_by_date;
# that view has no single-record endpoint at all, hence the old
# scan-and-match-client-side approach). This one replaces that scan as the
# primary path for a plain "SR<id> details" lookup; the old view stays in
# place as a fallback and for date-range search.
SR_APPROVAL_TOKEN_URL = "https://erp.example.com/oauth/token"
SR_APPROVAL_TOKEN_API_KEY = os.environ.get("EDAA_SR_APPROVAL_TOKEN_API_KEY", "")
SR_APPROVAL_CLIENT_ID = os.environ.get("EDAA_SR_APPROVAL_CLIENT_ID", "")
SR_APPROVAL_CLIENT_SECRET = os.environ.get("EDAA_SR_APPROVAL_CLIENT_SECRET", "")
SR_APPROVAL_API_KEY = os.environ.get("EDAA_SR_APPROVAL_API_KEY", "")

PROC_REPORT_TOKEN_URL = "https://erp.example.com/oauth/token"
PROC_REPORT_TOKEN_API_KEY = os.environ.get("EDAA_PROC_REPORT_TOKEN_API_KEY", "")
PROC_REPORT_CLIENT_ID = os.environ.get("EDAA_PROC_REPORT_CLIENT_ID", "")
PROC_REPORT_CLIENT_SECRET = os.environ.get("EDAA_PROC_REPORT_CLIENT_SECRET", "")
PROC_REPORT_API_KEY = os.environ.get("EDAA_PROC_REPORT_API_KEY", "")
# Confirmed different from EDAA_REALM -- Requisitions' Operational
# Reporting API uses its own separate realm value in the desktop project.
PROC_REPORT_REALM = os.environ.get("EDAA_PROC_REPORT_REALM", "")

# (credentials ARE entitled -- the request got past auth cleanly with no
# 401/403, only a business-logic "viewTemplateNotFound" once it reached
# ERP): the correct version segment is v2, not v1 as originally guessed
# This base URL is for JOB SUBMISSION (POST /jobs) only -- see
# PROC_REPORT_JOB_RESULT_BASE_URL below for the separate base Job Results
# uses.
PROC_REPORT_JOB_BASE_URL = os.environ.get(
    "EDAA_PROC_REPORT_JOB_BASE_URL",
    "https://erp.example.com/api/reporting-job/v2/prod",
)

# successfully returned a real job's status ("completed", real file names,
# real record counts): the Job Results API (status + file download) is
# reachable at a DIFFERENT base URL than Job Submission -- "-jobresult-"
# Management, Job Submission, Job Results, Synchronous, and Attachment
# Portal -- now confirmed concretely for this pair.
PROC_REPORT_JOB_RESULT_BASE_URL = os.environ.get(
    "EDAA_PROC_REPORT_JOB_RESULT_BASE_URL",
    "https://erp.example.com/api/reporting-job-result/v2/prod",
)

# Document Approval API -- a separate, richer Requisitions surface (full
# header/line-item detail + the approval workflow steps) than the flat
# Operational Reporting export above, which doesn't carry either of those.
# https://erp.example.com/api/approval/v2/prod/requisitions(/{id}),
# .../groups, and .../groups/{id}/members -- same realm as
DOC_APPROVAL_TOKEN_URL = "https://erp.example.com/oauth/token"
DOC_APPROVAL_TOKEN_API_KEY = os.environ.get("EDAA_DOC_APPROVAL_TOKEN_API_KEY", "")
DOC_APPROVAL_CLIENT_ID = os.environ.get("EDAA_DOC_APPROVAL_CLIENT_ID", "")
DOC_APPROVAL_CLIENT_SECRET = os.environ.get("EDAA_DOC_APPROVAL_CLIENT_SECRET", "")
DOC_APPROVAL_API_KEY = os.environ.get("EDAA_DOC_APPROVAL_API_KEY", "")

# against https://erp.example.com/api/purchase-orders/v1/prod/orders
# (header data) and .../items (line-item data). This is the only module so
# far that needs an extra static header beyond apiKey/Authorization --
PO_TOKEN_URL = "https://erp.example.com/oauth/token"
PO_TOKEN_API_KEY = os.environ.get("EDAA_PO_TOKEN_API_KEY", "")
PO_CLIENT_ID = os.environ.get("EDAA_PO_CLIENT_ID", "")
PO_CLIENT_SECRET = os.environ.get("EDAA_PO_CLIENT_SECRET", "")
PO_API_KEY = os.environ.get("EDAA_PO_API_KEY", "")
PO_NETWORK_ID = os.environ.get("EDAA_PO_NETWORK_ID", "")

ERP_REALM = os.environ.get("EDAA_REALM", "")
ERP_USER = os.environ.get("EDAA_USER", "")
# Demo mode: serve fake contract data from the mock connector (no ERP needed).
DEMO_MODE = os.environ.get("EDAA_DEMO_MODE", "").strip().lower() in ("1", "true", "yes")
# Authentication adapter name expected by your ERP (system-specific; leave empty if not required)
ERP_AUTH_ADAPTER = os.environ.get("EDAA_AUTH_ADAPTER", "")

SESSION_SECRET = os.environ.get("EDAA_SESSION_SECRET", "dev-only-change-me")

# TEMPORARY STUB (2026-07-26) for ownership/role tags (#My Reqs, #My
# Contracts, #Reqs Where I'm Approver, etc.) -- there's no real SSO/Users
# API wired up yet to resolve "who is the logged-in user" against the ERP's
# own user records, so this is a single static identity used everywhere
# instead. Once the real Users/SSO API lands, swap these two lines for
# whatever it returns for the logged-in user -- nothing else in the
# ownership-tag matching logic should need to change, since it only ever
# reads MY_IDENTITY_NAME/MY_IDENTITY_ID from here.
# REINSTATED 2026-07-31: the real SCIM-backed login was built and wired
# in, but the ERP's SCIM token endpoint is returning 401 for everything --
# plain Terminal too), so login is blocked on ERP's side. Reverted back
# to this static stub so the app keeps working in the meantime. The SCIM
# client (backend/clients/example_erp/scim_client.py) and its config below
# are left in place, unused, ready to wire back in once the token 401 is
# resolved -- see main.py's git-free backup notes for what to restore.
#
# Reporting API support Data Access Control?"): the ERP's API
# platform does NOT apply per-user data access control inside the API
# itself -- every application's calls are treated as admin-level,
# regardless of which credential set makes them. "User permissions" in
# the ERP's own world (S-user authorizations) govern ERP Connect/
# into Contracts, Requisitions, etc. Practical implication:
# ERP itself will never return a permission-denied response scoped to a
# specific person for any of this app's modules, no matter what
# credential or identity is used. Any "does this person have access"
# check has to be a policy THIS APP defines and enforces itself (e.g.
# using SCIM group membership as an input, once its token 401 is
# resolved) -- never something the ERP's API will do on our behalf.
MY_IDENTITY_NAME = os.environ.get("EDAA_MY_NAME", "Jane Doe")
MY_IDENTITY_ID = os.environ.get("EDAA_MY_USER_ID", "1000001")
# Short form used for the home screen greeting ("Good evening, Nag") --
# defaults to the first word of MY_IDENTITY_NAME, but that's a formal full
# name, not necessarily how someone wants to be greeted, so this is a
# separate, easy override rather than always deriving it.
MY_DISPLAY_NAME = os.environ.get("EDAA_MY_DISPLAY_NAME") or (MY_IDENTITY_NAME.split()[0] if MY_IDENTITY_NAME else "")

# NOT currently wired into login (see note above) -- kept configured and
# ready for when the ERP's token 401 is resolved.
#
# Two confirmed quirks specific to this module:
# 1. The token endpoint takes ONLY the Basic Auth header -- no apikey
#    header at all -- unlike every other module in this app. So
#    SCIM_TOKEN_API_KEY is intentionally left unset; TwoLeggedOAuthProfile
#    now tolerates a blank token_api_key for exactly this case.
# 2. Data calls need an extra x-network-id header (tenant/site id) that no other
#    module needs, and it differs by realm side -- see SCIM_UPSTREAM_NETWORK_ID
#    naming-symmetry hypothesis, not yet confirmed by a real lookup against
#    both -- login tries Upstream first, then Downstream, and logs which
#    one actually resolved the user so this can be confirmed or corrected.
SCIM_TOKEN_URL = "https://erp.example.com/oauth/token"
SCIM_TOKEN_API_KEY = os.environ.get("EDAA_SCIM_TOKEN_API_KEY", "")
SCIM_CLIENT_ID = os.environ.get("EDAA_SCIM_CLIENT_ID", "")
SCIM_CLIENT_SECRET = os.environ.get("EDAA_SCIM_CLIENT_SECRET", "")
SCIM_API_KEY = os.environ.get("EDAA_SCIM_API_KEY", "")
SCIM_UPSTREAM_NETWORK_ID = os.environ.get("EDAA_SCIM_UPSTREAM_NETWORK_ID", "")
SCIM_DOWNSTREAM_NETWORK_ID = os.environ.get("EDAA_SCIM_DOWNSTREAM_NETWORK_ID", "")

# ---------------------------------------------------------------- Real login (on hold)
# Written 2026-07-31 so the logic exists and is ready, but sits completely
# inert until there's something real to point it at -- neither a working
# SSO tenant (IAS/Okta/Ping -- whichever a given deployment's client uses)
# nor confirmed test-realm accounts exist yet for this org. AUTH_MODE is
# the single switch: as long as it's "off" (the default), nothing below
# this point changes the app's behavior at all -- home()/chat_page() never
# redirect to /login, and every "My X" lookup keeps using the static
# MY_IDENTITY_NAME/MY_IDENTITY_ID stub above, exactly like today.
#
# Flipping this on later is a .env change, not a code change:
#   AUTH_MODE=sso          -> real SSO login via backend/core/sso_auth.py
#                              (generic OpenID Connect -- works against any
#                              standards-compliant IdP: ERP Cloud Identity
#                              Services/IAS, Okta, Ping, Azure AD, etc. --
#                              only the SSO_* values below change per client)
#   AUTH_MODE=credentials  -> app-managed username/password login via
#                              backend/core/local_auth.py, for test realms
#                              where no SSO federation exists yet. These are
#                              OUR OWN accounts (backend/data/local_users.json),
#                              never a person's real ERP password -- see
#                              the 2026-07-31 conversation for why ERP
#                              doesn't expose an API to validate that
#                              directly (no confirmed "resource owner
#                              password" grant for the ERP's API platform).
AUTH_MODE = os.environ.get("EDAA_AUTH_MODE", "off").strip().lower()

# Generic OIDC config -- deliberately provider-agnostic. SSO_ISSUER should
# be the bare issuer URL (e.g. https://<tenant>.accounts.ondemand.com for
# ERP Cloud Identity Services, or https://<org>.okta.com for Okta) --
# sso_auth.py appends /.well-known/openid-configuration itself to discover
# the actual authorize/token/userinfo endpoints, so nothing provider-
# specific is hardcoded here.
SSO_ISSUER = os.environ.get("EDAA_SSO_ISSUER", "")
SSO_CLIENT_ID = os.environ.get("EDAA_SSO_CLIENT_ID", "")
SSO_CLIENT_SECRET = os.environ.get("EDAA_SSO_CLIENT_SECRET", "")
SSO_REDIRECT_URI = os.environ.get("EDAA_SSO_REDIRECT_URI", "http://localhost:8000/auth/callback")
