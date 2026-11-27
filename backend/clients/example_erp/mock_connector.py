"""
backend/clients/example_erp/mock_connector.py
---------------------------------------------
A self-contained example connector with FAKE data. It shows the contract the chat layer
expects from a connector (see docs/CONNECTOR_GUIDE.md) without calling any external system.

Status: reference/template. It mirrors the function names and return shapes of cw_client.py
(contract records) but is not yet wired into main.py; to try it, import it in place of
cw_client for the contract module, or copy it as the starting point for your own ERP.
"""
from datetime import date

_FAKE_CONTRACTS = [
    {"ContractId": "CW10001", "Title": "Office supplies framework agreement",
     "Owner": {"name": "Jane Doe"}, "CreationDate": "2026-05-12", "ContractStatus": "Published"},
    {"ContractId": "CW10002", "Title": "Cloud hosting services",
     "Owner": {"name": "John Smith"}, "CreationDate": "2026-06-03", "ContractStatus": "Draft"},
    {"ContractId": "CW10003", "Title": "Facilities maintenance",
     "Owner": {"name": "Jane Doe"}, "CreationDate": "2026-06-21", "ContractStatus": "Expired"},
]


def credentials_configured() -> bool:
    """A real connector returns True only when its credentials/settings are present."""
    return True


def get_contract_workspace(cw_id: str) -> dict:
    """Return {"status": "ok", "data": {...}} | {"status": "not_found", "message": ...}
    | {"status": "error", "message": ...}."""
    for rec in _FAKE_CONTRACTS:
        if rec["ContractId"].lower() == cw_id.strip().lower():
            return {"status": "ok", "data": rec}
    return {"status": "not_found", "message": f"No contract found with ID {cw_id}."}


def _date_prefix(year, month):
    if year and month:
        return f"{year:04d}-{month:02d}"
    return str(year) if year else None


def find_contracts_by_creator(name_substring: str, year: int = None, month: int = None,
                              max_records: int = 2000, page_size: int = 500) -> dict:
    prefix = _date_prefix(year, month)
    needle = name_substring.strip().lower()
    matches = [r for r in _FAKE_CONTRACTS
               if needle in r["Owner"]["name"].lower()
               and (not prefix or r["CreationDate"].startswith(prefix))]
    return {"status": "ok", "matches": matches, "total_scanned": len(_FAKE_CONTRACTS),
            "total_available": len(_FAKE_CONTRACTS), "partial": False,
            "partial_reason": None, "suggestions": []}


def find_contracts_by_keyword(keyword: str, year: int = None, month: int = None, **kwargs) -> dict:
    prefix = _date_prefix(year, month)
    needle = keyword.strip().lower()
    matches = [r for r in _FAKE_CONTRACTS
               if needle in r["Title"].lower()
               and (not prefix or r["CreationDate"].startswith(prefix))]
    return {"status": "ok", "matches": matches, "total_scanned": len(_FAKE_CONTRACTS),
            "total_available": len(_FAKE_CONTRACTS), "partial": False, "partial_reason": None}


if __name__ == "__main__":
    print(get_contract_workspace("CW10001"))
    print(find_contracts_by_creator("jane", 2026, 6)["matches"])
