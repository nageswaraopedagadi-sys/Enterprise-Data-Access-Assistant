# Supporting another ERP: connector guide

The chat layer, matcher and job handling never call a backend directly; they call a connector module
in `backend/clients/<your_system>/`. To support a different ERP, write connectors that follow the
same contract.

## The contract
Every connector function returns a plain dict:

- Success: `{"status": "ok", "data": {...}}` (single record) or `{"status": "ok", "matches": [...], ...}` (search).
- Missing record: `{"status": "not_found", "message": "..."}`.
- Failure: `{"status": "error", "message": "..."}` (a user-readable message; put raw detail in `"detail"`).

Each module also exposes `credentials_configured() -> bool`, so the chat layer can say "not configured"
instead of failing.

Search functions return `matches`, `total_scanned`, `total_available`, `partial` (True if a cap or rate
limit stopped the scan), `partial_reason` and optional `suggestions` (close spellings for a disambiguation prompt).

## Steps
1. Copy `backend/clients/example_erp/mock_connector.py` as a starting point; it runs on fake data
   (`python3 backend/clients/example_erp/mock_connector.py`).
2. Replace the fake data with real calls. Reuse `backend/core/api_client.py` (authenticated requests,
   friendly status messages) and `backend/core/auth.py` (two-legged OAuth profile).
3. Put endpoint URLs and credentials in `.env` (names in `.env.example`, read in `backend/config.py`);
   never commit real values.
4. For slow or rate-limited reports, follow the background-job pattern in `req_client.py`
   (submit, poll, resolve) and the waiting policy described in `docs/ALGORITHMS.md`.
5. Map your record fields to the label/keyword lists in `backend/main.py` (for example `CW_OVERVIEW_FIELDS`)
   so the matcher can resolve plain-English questions to your fields.

## Current status
The reference connectors were developed against one procurement platform. The architecture is designed
to be system-agnostic, but only that one platform has been tested; treat other systems as untested
until you validate them.
