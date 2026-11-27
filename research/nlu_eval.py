"""
Real evaluation of backend/core/matcher.py against a labeled query set built
from an example record field schema (see CW_FIELDS below).
Not a mock -- this imports and runs the actual deployed matching engine.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root
from backend.core import matcher

# Example contract-record field schema (labels and match keywords).
CW_FIELDS = [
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
    ("Contract Amount", ["contract", "amount"]),
    ("Is this a Prepaid Engagement?", ["prepaid", "engagement"]),
    ("Process Status", ["process", "status"]),
    ("Related ID", ["related", "id"]),
    ("Last Published", ["last", "published"]),
    ("Date First Published", ["first", "published"]),
    ("Vendor Contracting Party", ["vendor", "contracting", "party"]),
    ("Vendor contact details", ["vendor", "contact"]),
    ("Contract Group", ["contract", "group"]),
    ("Hierarchical Type", ["hierarchical", "type"]),
    ("Agreement Type", ["agreement", "type"]),
    ("Material Group", ["material", "group"]),
    ("Agreement Date", ["agreement", "date"]),
    ("Mode of Payment", ["mode", "payment"]),
    ("GL Account", ["gl", "account"]),
    ("Cost Center", ["cost", "center"]),
    ("Spend Type", ["spend", "type"]),
    ("Price Protections", ["price", "protection"]),
    ("Contract Classification", ["contract", "classification"]),
    ("Budget Confirmation", ["budget", "confirmation"]),
    ("Contract Stakeholder", ["contract", "stakeholder"]),
    ("Payment Mechanism Reference", ["payment", "mechanism"]),
    ("Finance Approver", ["finance", "approver"]),
    ("Contract Term Type", ["contract", "term", "type"]),
    ("Effective Date", ["effective", "date"]),
    ("Expiration Date", ["expiration", "date"]),
    ("Email Notification", ["email", "notification"]),
    ("Notice Period(in days)", ["notice", "period"]),
]

# Build a synthetic record whose keys are derived from each field's own
# candidate words (camelCase), i.e. the same shape find_field expects.
def camel(words):
    return words[0] + "".join(w.capitalize() for w in words[1:])

RECORD = {}
for label, words in CW_FIELDS:
    if not words:
        continue
    key = camel(words)
    RECORD[key] = f"<value of {label}>"

# Labeled test set: (question, expected_label or "__AMBIGUOUS__" or None)
# Mix of natural phrasing, typos, and deliberately ambiguous/unanswerable
# queries, built independently of the matcher's own code (not tuned to it).
TESTS = [
    ("what's the contract status", "Contract Status"),
    ("who is the owner", "Owner"),
    ("what's the contract amount", "Contract Amount"),
    ("show me the effective date", "Effective Date"),
    ("when does it expire", "Expiration Date"),
    ("what's the expiration date", "Expiration Date"),
    ("what's the GL account", "GL Account"),
    ("what's the cost center", "Cost Center"),
    ("what's the spend type", "Spend Type"),
    ("who is the finance approver", "Finance Approver"),
    ("what's the agreement type", "Agreement Type"),
    ("what's the agreement date", "Agreement Date"),
    ("what's the mode of payment", "Mode of Payment"),
    ("what's the material group", "Material Group"),
    ("what's the hierarchical type", "Hierarchical Type"),
    ("what's the contract group", "Contract Group"),
    ("who is the vendor contracting party", "Vendor Contracting Party"),
    ("what's the vendor contact details", "Vendor contact details"),
    ("what's the process status", "Process Status"),
    ("what's the related id", "Related ID"),
    ("when was it last published", "Last Published"),
    ("what's the base language", "Base Language"),
    ("what's the commodity code", "Commodity Code"),
    ("which department", "Business Unit (Departments)"),
    ("what's the access control", "Access Control"),
    ("is ad hoc spend allowed", "Allow Ad hoc Spend"),
    ("what's the description", "Description"),
    ("is this a prepaid engagement", "Is this a Prepaid Engagement?"),
    ("what's the price protection", "Price Protections"),
    ("what's the contract classification", "Contract Classification"),
    ("what's the budget confirmation", "Budget Confirmation"),
    ("who is the contract stakeholder", "Contract Stakeholder"),
    ("what's the payment mechanism reference", "Payment Mechanism Reference"),
    ("what's the contract term type", "Contract Term Type"),
    ("what's the notice period", "Notice Period(in days)"),
    ("what's the email notification setting", "Email Notification"),
    ("what's the version", "Version"),
    ("what's the combined spend", "Combined Spend"),
    ("what's the contract id", "Contract ID"),
    ("is this a test project", "Test Project"),
    # typo-correction cases
    ("what's the contarct amount", "Contract Amount"),
    ("what's the experation date", "Expiration Date"),
    ("whats the efective date", "Effective Date"),
    ("what's the comodity code", "Commodity Code"),
    ("what's the vendor contrcting party", "Vendor Contracting Party"),
    ("what's the finace approver", "Finance Approver"),
    ("what's the hirearchical type", "Hierarchical Type"),
    ("what's the stakholder", "Contract Stakeholder"),
    ("what's the paymant mechanism reference", "Payment Mechanism Reference"),
    ("what's the classifcation", "Contract Classification"),
    # id-plus-digits inline (document-id token stripping)
    ("CW48213 status", "Contract Status"),
    ("CW102933 owner", "Owner"),
    ("CW778214 expiration date", "Expiration Date"),
    # compound vs exact field-name disambiguation (status alone should
    # resolve to the single exact "status" field, not tie across every
    # field whose key happens to contain "status")
    ("what's the status", "Contract Status"),
    ("what's the date", "__AMBIGUOUS__"),  # matches both Effective Date and Expiration Date
    ("what's the type", "__AMBIGUOUS__"),  # matches Agreement Type, Hierarchical Type, Contract Term Type
    ("what's the party", "Vendor Contracting Party"),
    # out-of-vocabulary / genuinely unanswerable
    ("what's the weather today", None),
    ("tell me a joke", None),
    ("what's the shipping address", None),
    ("what's the invoice number", None),
]

def run():
    correct = 0
    ambiguous_correct = 0
    ambiguous_total = sum(1 for _, exp in TESTS if exp == "__AMBIGUOUS__")
    none_correct = 0
    none_total = sum(1 for _, exp in TESTS if exp is None)
    wrong = []
    for question, expected in TESTS:
        candidates = matcher.extract_candidates(question, RECORD)
        result = matcher.find_field(RECORD, candidates) if candidates else None
        if result is None:
            got = None
        elif result[0] == "__AMBIGUOUS__":
            got = "__AMBIGUOUS__"
        else:
            got = result[0]

        if expected == "__AMBIGUOUS__":
            if got == "__AMBIGUOUS__":
                ambiguous_correct += 1
                correct += 1
            else:
                wrong.append((question, expected, got))
        elif expected is None:
            if got is None:
                none_correct += 1
                correct += 1
            else:
                wrong.append((question, expected, got))
        else:
            if got == expected:
                correct += 1
            else:
                wrong.append((question, expected, got))

    n = len(TESTS)
    print(f"N = {n}")
    print(f"Overall accuracy: {correct}/{n} = {correct/n:.1%}")
    print(f"Ambiguous-case detection: {ambiguous_correct}/{ambiguous_total}")
    print(f"Out-of-vocabulary correct rejection: {none_correct}/{none_total}")
    print(f"Typo-correction subset accuracy: ", end="")
    typo_tests = TESTS[39:49]
    typo_correct = sum(1 for q, exp in typo_tests
                        if (lambda c: (matcher.find_field(RECORD, c) or [None])[0])(matcher.extract_candidates(q, RECORD)) == exp)
    print(f"{typo_correct}/{len(typo_tests)}")
    print()
    print("Misses:")
    for q, exp, got in wrong:
        print(f"  Q: {q!r:55s} expected={exp!r:30s} got={got!r}")

if __name__ == "__main__":
    run()
