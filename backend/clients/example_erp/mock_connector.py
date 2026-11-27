"""
backend/clients/example_erp/mock_connector.py
---------------------------------------------
A self-contained example connector with FAKE data. It shows the contract the chat layer
expects from a connector (see docs/CONNECTOR_GUIDE.md) without calling any external system.

It is used automatically when EDAA_DEMO_MODE=1 (see README) in place of cw_client for the contract
module, and is the starting point for writing a connector for your own ERP. Only contract lookups are
mocked; other modules report that they are not configured.
"""
from datetime import date

def _rec(cid, title, owner, created, status, amount, commodity, dept, vendor, region="United States"):
    return {"contractId": cid, "title": title, "description": title + " (demo record)",
            "contractStatus": status, "version": "1", "owner": {"name": owner},
            "creationDate": created, "contractAmount": amount, "commodityCode": commodity,
            "baseLanguage": "English", "region": region, "department": dept,
            "vendorContractingParty": vendor, "agreementType": "Master Agreement",
            "agreementDate": created}


_FAKE_CONTRACTS = [
    _rec("CW10001", "Office supplies framework agreement", "Jane Doe", "2026-05-12", "Published", "120000 USD", "44100000", "Facilities", "Acme Supplies Inc."),
    _rec("CW10002", "Cloud hosting services", "John Smith", "2026-06-03", "Draft", "480000 USD", "81112000", "IT", "Northwind Cloud"),
    _rec("CW10003", "Facilities maintenance", "Jane Doe", "2026-06-21", "Expired", "75000 USD", "72100000", "Facilities", "BrightFix Ltd."),
    _rec("CW10004", "Logistics and freight services", "Maria Garcia", "2026-07-08", "Published", "310000 USD", "78100000", "Operations", "Globex Logistics"),
    _rec("CW10005", "Software licensing renewal", "John Smith", "2026-08-14", "Published", "95000 USD", "43232300", "IT", "Contoso Software"),
]


def credentials_configured() -> bool:
    """A real connector returns True only when its credentials/settings are present."""
    return True


def get_contract_workspace(cw_id: str) -> dict:
    """Return {"status": "ok", "data": {...}} | {"status": "not_found", "message": ...}
    | {"status": "error", "message": ...}."""
    for rec in _FAKE_CONTRACTS:
        if rec["contractId"].lower() == cw_id.strip().lower():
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
               if needle in r["owner"]["name"].lower()
               and (not prefix or r["creationDate"].startswith(prefix))]
    return {"status": "ok", "matches": matches, "total_scanned": len(_FAKE_CONTRACTS),
            "total_available": len(_FAKE_CONTRACTS), "partial": False,
            "partial_reason": None, "suggestions": []}


def find_contracts_by_keyword(keyword: str, year: int = None, month: int = None, **kwargs) -> dict:
    prefix = _date_prefix(year, month)
    needle = keyword.strip().lower()
    matches = [r for r in _FAKE_CONTRACTS
               if needle in r["title"].lower()
               and (not prefix or r["creationDate"].startswith(prefix))]
    return {"status": "ok", "matches": matches, "total_scanned": len(_FAKE_CONTRACTS),
            "total_available": len(_FAKE_CONTRACTS), "partial": False, "partial_reason": None}


if __name__ == "__main__":
    print(get_contract_workspace("CW10001"))
    print(find_contracts_by_creator("jane", 2026, 6)["matches"])
