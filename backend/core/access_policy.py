"""
backend/core/access_policy.py
---------------------------------
Self-enforced module access control.

Most ERP/enterprise APIs authenticate a *credential set*, not an end user: every
request made with that credential sees the same data. If per-user restrictions are
wanted, the application itself has to check and enforce them, using whatever
per-user information the backend exposes (here: SCIM group membership, resolved by
backend/clients/example_erp/scim_client.py).

MODULE_GROUPS below maps each module to the group names allowed to use it. The
entries are EXAMPLES ONLY -- replace them with your own groups. Matching is
case-insensitive on the exact group name.

Design choices:
- A module NOT listed in MODULE_GROUPS is unrestricted.
- A module that IS listed fails CLOSED if group membership could not be resolved at
  all, so being unable to prove access never silently grants it. check_module_access()
  distinguishes "confirmed denied" from "could not verify" so the two can show
  different messages.
- ENFORCEMENT_ENABLED is a single switch. It ships as False so a fresh install works
  without a configured identity source; turn it on once group resolution works.
"""
import logging

logger = logging.getLogger("edaa")

# Single switch -- see "DISABLED" note above. When False, check_module_access()
# allows everything and main.py's get_identity_with_groups() skips the SCIM
# lookup entirely (so lookups aren't slowed down by doomed retries against a
# token endpoint that's currently rejecting this application).
ENFORCEMENT_ENABLED = False

MODULE_LABELS = {
    "cw": "Contracts", "sp": "Sourcing Projects", "sr": "Sourcing Requests",
    "req": "Requisitions", "po": "Purchase Orders",
}

# Procurement groups (example names).
_PROCUREMENT_GROUPS = [
    "Procurement Analyst",
    "Procurement Admin",
    "Procurement Approver",
]

# Sourcing groups (example names).
_SOURCING_GROUPS = [
    "Sourcing Reporting Access",
]

# "Observer" groups (each one scoped to a specific business unit/region),
# plus a couple of broader "Full Reporting"/"Global Observer" groups.
_CONTRACTS_GROUPS = [
    "Contract Administrator",
    "Contract Observer - Business Unit A",
    "Contract Observer - Business Unit B",
    "Contract Global Observer",
    "Contracts Full Reporting Access",
]

MODULE_GROUPS = {
    "cw": _CONTRACTS_GROUPS,
    "req": _PROCUREMENT_GROUPS,
    "po": _PROCUREMENT_GROUPS,
    "sp": _SOURCING_GROUPS,
    "sr": _SOURCING_GROUPS,
}


def check_module_access(identity: dict, module_key: str) -> dict:
    """Returns {"allowed": True} | {"allowed": False, "reason": "denied"}
    | {"allowed": False, "reason": "unresolved"}."""
    if not ENFORCEMENT_ENABLED:
        return {"allowed": True}
    if module_key not in MODULE_GROUPS:
        return {"allowed": True}

    groups = (identity or {}).get("groups")
    if groups is None:
        logger.warning(f"Access check for module {module_key!r} could not run -- no group data resolved "
                        f"for identity {((identity or {}).get('user_id'))!r}. Denying by default.")
        return {"allowed": False, "reason": "unresolved"}

    allowed = {g.lower() for g in MODULE_GROUPS[module_key]}
    if any((g or "").lower() in allowed for g in groups):
        return {"allowed": True}

    logger.info(f"Access denied: identity {((identity or {}).get('user_id'))!r} (groups={groups}) "
                f"is not in any of {MODULE_GROUPS[module_key]} required for module {module_key!r}.")
    return {"allowed": False, "reason": "denied"}


def denied_response(module_key: str, reason: str) -> dict:
    label = MODULE_LABELS.get(module_key, module_key)
    if reason == "unresolved":
        return {"type": "text",
                "text": f"Couldn't verify your ERP permissions for {label} right now -- check the Logs "
                        f"panel for details, or try again in a moment."}
    return {"type": "text",
            "text": f"You don't have permission to view {label} -- your ERP account isn't in a group "
                    f"that grants access to this."}
