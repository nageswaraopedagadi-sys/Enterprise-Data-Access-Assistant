"""
backend/core/matcher.py
--------------------------
Generic field-question matching engine. Fresh implementation for the
independent web application -- not shared code with the desktop app --
but deliberately carries forward the specific techniques proven out
during that project's development, since those were real, hard-won fixes
for real bugs:

  - Word-tokenized matching (camelCase-aware), so a compound field like
    "TemplateProjectTitle" doesn't look identical to "Title" just because
    one contains the other as a substring.
  - An exact-word-set match strictly outranks a partial/compound match,
    instead of the two tying and forcing an unnecessary disambiguation.
  - Requiring ALL candidate words to match (not just one) -- a lesson from
    a real false-positive: "current approver" partially matching "Currency".
  - Custom fields (e.g. {"fieldName": "GL Account", "fieldDataType": ...})
    aren't stored as normal key-value pairs and need their own search path,
    since they were previously invisible to key-based matching entirely.
"""
import re
import difflib
import datetime as _dt

QUESTION_STOPWORDS = {
    "a", "an", "the", "of", "for", "to", "in", "on", "at", "is", "are", "was", "were",
    "do", "does", "did", "can", "could", "would", "should", "will", "please", "tell",
    "give", "show", "get", "fetch", "pull", "find", "check", "know", "want", "need",
    "me", "my", "i", "you", "your", "this", "that", "it", "its", "whats", "what",
    "who", "when", "where", "how", "much", "many", "cw", "contract", "contracts",
    "workspace", "workspaces", "about", "and", "or",
}

SHORT_MEANINGFUL_WORDS = {"id", "gl"}

CUSTOM_FIELD_ARRAY_KEYS = {"customFields", "sourcingProjectCustomFields"}

# Expanded 2026-07-26 from the original ~25-word starter list to cover
# every real candidate word already used across CW/SP/SR/REQ's own field
# definitions (main.py's *_FIELDS lists) -- this pool is only ever a
# CORRECTION TARGET for a typo'd word (see extract_candidates below), so a
# broad pool is safe to grow; it can only help a misspelled word land on a
# real field, never cause a false match by itself (that still requires the
# corrected word's exact appearance in a real field's tokenized key).
FIELD_WORD_VOCAB = {
    "title", "description", "status", "owner", "supplier", "vendor", "department",
    "region", "commodity", "amount", "currency", "date", "effective", "expiration",
    "creation", "version", "template", "internal", "business", "system", "access",
    "control", "approver", "approval", "task", "preparer", "requester",
    "contract", "id", "combined", "spend", "language", "adhoc", "prepaid",
    "engagement", "process", "related", "published", "party", "parties", "contact",
    "legal", "group", "hierarchical", "type", "agreement", "material", "mode",
    "payment", "account", "cost", "center", "protection", "classification",
    "category", "commercial", "structure", "funded", "stakeholder", "attorney",
    "signer", "ticket", "url", "signed", "mechanism", "email", "recipient",
    "notice", "signatory", "manager", "finance", "level", "term", "notification",
    "period", "sourcing", "request", "state", "stage", "origin", "start", "end",
    "due", "permission", "reason", "review", "baseline", "app", "relate", "target",
    "note", "month", "execution", "strategy", "event", "considered", "diverse",
    "requisition", "pipeline", "workspace", "result", "award", "procurement",
    "unit", "company", "code", "processing", "agent", "total", "expected", "tax",
    "name", "estimated", "sales", "label", "deliver", "need", "ship", "postal",
    "address", "comment", "attachment", "quantity", "measure", "price", "discount",
    "part", "auxiliary", "number", "purchase", "org", "item", "text", "coverage",
    "remark", "billing", "ledger", "order", "floor", "suite", "phone", "line",
    "receipt", "history", "approver", "watcher", "pending", "receiver", "buyer",
    "requestor", "workflow", "line", "value", "budget", "confirmation", "risk",
}

# Known-safe word-form variants -- checked BEFORE fuzzy correction, since
# these are 100% confident (not a guess) and some don't clear the fuzzy
# cutoff at all. E.g. "create" vs "creation" scores 0.71 similarity, just
# under the 0.75 cutoff required elsewhere -- but lowering that cutoff
# globally would reopen a real, previously-fixed false-positive risk
# ("account" vs "amount" scores 0.77, which IS above 0.75 and would then
# wrongly "correct" a genuinely different word). An explicit, narrow list
# is safer than a looser global threshold.
WORD_SYNONYMS = {
    "create": "creation", "created": "creation", "creating": "creation",
    "expire": "expiration", "expired": "expiration", "expiring": "expiration",
    "effect": "effective",
    # "ProcurementUnit", but the real ERP UI's own label (and therefore
    # what a user naturally types) is "Purchasing Unit" -- these two words
    # aren't close enough for the fuzzy-typo corrector (cutoff 0.75) to
    # relate them, so without an explicit synonym a free-text "Purchasing
    # Unit" question would never match the real field.
    "purchasing": "procurement",
    # Plain spelling variant, zero ambiguity risk (unlike "vendor"/
    # "supplier" below, this isn't a different real word anywhere).
    "requestor": "requester",
}
# NOT added as global synonyms, despite being real confirmed mismatches,
# because the correct mapping is OPPOSITE depending on the module -- CW's
# own fields genuinely use the word "vendor" (Vendor Contracting Party,
# Vendor Contact Details), while REQ's line items use "supplier" for the
# the "supplier" key). A global "vendor" -> "supplier" synonym would fix
# free-text questions on REQ but silently BREAK matching CW's own real
# "vendor"-named fields. The fixed-order Overview views already resolve
# this correctly per module (each hardcodes its own real candidate word);
# only ad-hoc "what's the vendor on <id>" style questions are affected,
# and fixing that generically would need the matcher to know which module
# it's running in, which it deliberately doesn't today.


# Words that end in "s" but aren't plurals -- the naive "strip trailing s"
# rule would otherwise mangle these (e.g. "status" -> "statu"), a real bug
# caught by testing against an actual field named "status", not assumed
# correct just because the code ran without error.
NOT_PLURALS = {"status", "address", "business", "access", "progress", "process"}


def singularize(word: str) -> str:
    if word in NOT_PLURALS:
        return word
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss") and not word.endswith("us"):
        return word[:-1]
    return word


def tokenize_key(key: str):
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key)
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9]*|[0-9]+", spaced.lower())
    return [singularize(w) for w in words]


def build_dynamic_vocab(data, words=None, depth=0):
    """Words actually present in this specific record -- used as a second
    typo-correction pool alongside the static vocabulary, so a typo
    corrects even for fields with no fixed schema (e.g. custom fields)."""
    if words is None:
        words = set()
    if depth > 6:
        return words
    if isinstance(data, dict):
        for cf_key in CUSTOM_FIELD_ARRAY_KEYS:
            if isinstance(data.get(cf_key), list):
                for field in data[cf_key]:
                    if isinstance(field, dict) and "fieldName" in field:
                        words.update(tokenize_key(field["fieldName"]))
        for k, v in data.items():
            words.update(tokenize_key(k))
            if isinstance(v, (dict, list)):
                build_dynamic_vocab(v, words, depth + 1)
    elif isinstance(data, list):
        for item in data[:20]:
            build_dynamic_vocab(item, words, depth + 1)
    return words



# with the field name (e.g. "AW824148 Purchasing Unit", "CW48213 status")
# tokenizes the id itself ("aw824148") into the candidate word list, since
# QUESTION_STOPWORDS only lists bare words like "cw"/"contract"/"workspace"
# -- not id-plus-digits tokens for every possible prefix (CW/WS/SR/AW/PO/...).
# find_field then requires the WHOLE candidate set to be a subset of a
# field's tokenized words, so that one unmatchable id token silently broke
# EVERY field question asked this way ("Purchasing Unit", "Deliver To", etc
# all failed) even though the same fields resolve fine via "details". No
# real field key ever tokenizes into a single word mixing letters and 4+
# digits, so it's safe to drop any token shaped like a document id here,
# generically, instead of hardcoding each prefix or patching every call site.
DOC_ID_TOKEN_PATTERN = re.compile(r"^[a-z]{1,4}\d{4,}$")


def extract_candidates(text: str, data=None):
    words = re.findall(r"[a-zA-Z'][a-zA-Z0-9']*|[0-9]+", text.lower())
    words = [w.replace("'", "") for w in words]
    dynamic_vocab = build_dynamic_vocab(data) if data is not None else set()
    pool = FIELD_WORD_VOCAB | dynamic_vocab
    candidates = []
    for w in words:
        if w in QUESTION_STOPWORDS:
            continue
        if DOC_ID_TOKEN_PATTERN.match(w):
            continue
        if len(w) <= 2 and w not in SHORT_MEANINGFUL_WORDS:
            continue
        if w in WORD_SYNONYMS:
            w = WORD_SYNONYMS[w]
        elif w not in pool and len(w) >= 4:
            close = difflib.get_close_matches(w, pool, n=1, cutoff=0.75)
            if close:
                w = close[0]
        candidates.append(singularize(w))
    return candidates or None


def extract_display_value(obj):
    """Resolves a nested value to a display string. ERP is inconsistent
    about which of name/uniqueName holds the fuller value across different
    object types (Department/Owner: name is full; Region: uniqueName is
    full) -- picking whichever is longer is the reliable signal across
    both confirmed real patterns, rather than a fixed guess."""
    if obj is None:
        return None
    if isinstance(obj, bool):
        return "Yes" if obj else "No"
    if isinstance(obj, (str, int, float)):
        return str(obj)
    if isinstance(obj, dict):
        # Reporting API uses PascalCase money objects like
        # {"Amount": 110745.382, "Currency": {"UniqueName": "PHP"}, ...}
        # -- unlike CW/SP/SR's camelCase {"amount": ..., "currency": "USD"}
        # (a plain string), this API's "Currency" is ITSELF a nested
        # object, not a string. Without unwrapping both the casing and the
        # nested currency, this always silently returned None for every
        # money field on this API (TaxAmount/ChargeAmount/DiscountAmount/
        # TotalCost/etc were all invisible until this fix).
        amount = obj.get("amount")
        if amount is None:
            amount = obj.get("Amount")
        currency_raw = obj.get("currency")
        if currency_raw is None:
            currency_raw = obj.get("Currency")
        if amount is not None and currency_raw is not None:
            if isinstance(currency_raw, dict):
                currency_raw = (currency_raw.get("uniqueName") or currency_raw.get("UniqueName")
                                or currency_raw.get("name") or currency_raw.get("Name"))
            return f"{amount} {currency_raw}" if currency_raw else str(amount)
        name_val = obj.get("name") if obj.get("name") not in (None, "", {}, []) else obj.get("Name")
        unique_val = obj.get("uniqueName") if obj.get("uniqueName") not in (None, "", {}, []) else obj.get("UniqueName")
        # Document/attachment references often carry a "title" instead of a
        # "name" (e.g. a task's related-document reference) -- included as a
        # fallback candidate, same tie-break-by-length rule as name/uniqueName.
        title_val = obj.get("title") if obj.get("title") not in (None, "", {}, []) else obj.get("Title")
        candidates_str = [str(v) for v in (name_val, unique_val, title_val) if v not in (None, "", {}, [])]
        if candidates_str:
            return max(candidates_str, key=len)
        for pref in ("value", "Value", "displayValue", "DisplayValue"):
            if pref in obj and obj[pref] not in (None, "", {}, []):
                return str(obj[pref])
        # Generic fallback for a map-shaped dict (arbitrary keys, simple
        # values) -- e.g. followOnProjectsMap: {"CW2190546": "Test Contract"}
        if obj and all(not isinstance(v, (dict, list)) for v in obj.values()):
            pairs = [f"{k} - {v}" for k, v in obj.items() if v not in (None, "")]
            if pairs:
                return ", ".join(pairs)
        return None
    if isinstance(obj, list):
        if not obj:
            return None
        if isinstance(obj[0], dict):
            names = [extract_display_value(o) for o in obj]
            names = [n for n in names if n]
            return ", ".join(names) if names else None
        vals = [v for v in obj if v not in (None, "")]
        return ", ".join(str(v) for v in vals) if vals else None
    return str(obj)


def _resolve_enum_codes(field: dict, raw):
    """A flexMasterDataType field's stored value is sometimes a raw lookup
    code (e.g. "5450") rather than the human-readable label -- confirmed
    real on the Sourcing Project "an example custom field" field,
    whose enumerationValues dict maps that exact code to "Microsoft
    PowerApps  - Application". Other flexMasterDataType fields (e.g.
    Contract Classification Commercial Structure) already store the human
    text directly as the value, so this is a safe no-op for them --
    enum_map.get(code, code) only changes anything when the stored value is
    itself a literal key in the field's own enumerationValues map."""
    enum_map = field.get("enumerationValues")
    if not isinstance(enum_map, dict):
        return raw
    if isinstance(raw, list):
        return [enum_map.get(item, item) if isinstance(item, str) else item for item in raw]
    if isinstance(raw, str):
        return enum_map.get(raw, raw)
    return raw


def extract_custom_field_value(field: dict):
    dtype = field.get("fieldDataType")
    value_key = dtype if dtype in field else f"{dtype}Value"
    raw = field.get(value_key)
    if raw is None and "fieldValue" in field:
        # shape is flat -- {"fieldName", "fieldValue", "fieldType"} -- with
        # no "fieldDataType" key at all, so the dtype-based guess above
        # always misses here. Checked directly, before the generic scan
        # below, since that scan previously didn't exclude "fieldType" --
        # meaning a genuinely empty fieldValue (a real, common case) fell
        # through to the scan and silently picked up "java.lang.String"
        # (the type descriptor) as if it were the actual value.
        raw = field.get("fieldValue")
    if raw is None:
        # The dtype-based key guess (e.g. "stringValue") doesn't cover every
        # real custom field shape -- a reference-type field (like a
        # Predecessor Project link) may store its value under a differently
        # named key entirely. Fall back to scanning every other key on the
        # field dict (excluding known metadata keys) for whatever actually
        # holds the value, rather than leaving a real value undetected just
        # because its key name wasn't anticipated.
        meta_keys = {"fieldName", "fieldId", "fieldDataType", "fieldType", "fieldValue"}
        for k, v in field.items():
            if k in meta_keys:
                continue
            if v not in (None, "", [], {}):
                raw = v
                break
    if raw is None:
        return None
    # shape can have fieldType == "boolean" with fieldValue as the literal
    # STRING "true"/"false" -- not an actual JSON boolean -- so
    # extract_display_value's own bool-to-Yes/No conversion (which only
    # fires for a real Python bool) never catches it; these were showing up
    # unconverted ("Test Project: false" instead of the real UI's "No").
    # Converted here using fieldType as the real signal.
    if field.get("fieldType") == "boolean" and isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
        return "Yes" if raw.strip().lower() == "true" else "No"
    raw = _resolve_enum_codes(field, raw)
    return extract_display_value(raw)


def extract_raw_custom_field_value(field: dict):
    """Same key-discovery logic as extract_custom_field_value, but returns
    the raw (unprocessed) value instead of a flattened display string --
    needed when the caller must pull structured data (e.g. both a name AND
    a linkable id) out of a reference-shaped custom field value."""
    dtype = field.get("fieldDataType")
    value_key = dtype if dtype in field else f"{dtype}Value"
    raw = field.get(value_key)
    if raw is None and "fieldValue" in field:
        raw = field.get("fieldValue")
    if raw is None:
        meta_keys = {"fieldName", "fieldId", "fieldDataType", "fieldType", "fieldValue"}
        for k, v in field.items():
            if k in meta_keys:
                continue
            if v not in (None, "", [], {}):
                raw = v
                break
    return raw


DOC_ID_PATTERN = re.compile(r"^(CW|WS|SR|AW)\d{4,}", re.IGNORECASE)


def extract_name_and_id(obj):
    """Pulls a (display_name, linkable_id) pair out of a reference-shaped
    value -- used for cross-document links like Predecessor Project /
    Follow On Document. Tries every reference shape  so far,
    since ERP isn't consistent about which one a given field uses:
      - a documentId/documentName pair ( on a task's
        related-document reference)
      - a plain uniqueName/name (or id/title) reference object
      - a map-shaped dict like {"WS5780609956": "Some Project Title"}
        (: followOnProjectsMap)
      - a bare string that's itself a recognizable document id (CW/WS/SR/AW)
    Returns (None, None) if nothing recognizable is found -- callers should
    treat that as "no link available" rather than guessing further."""
    if isinstance(obj, str):
        stripped = obj.strip()
        if DOC_ID_PATTERN.match(stripped):
            return stripped, stripped
        return (stripped or None), None
    if not isinstance(obj, dict):
        return None, None

    doc_id = obj.get("documentId") or obj.get("DocumentId")
    doc_name = obj.get("documentName") or obj.get("DocumentName")
    if doc_id or doc_name:
        return (doc_name or doc_id), doc_id

    ref_id = (obj.get("uniqueName") or obj.get("UniqueName") or obj.get("id") or obj.get("Id")
              or obj.get("contractId") or obj.get("ContractId")
              or obj.get("projectId") or obj.get("ProjectId")
              or obj.get("internalId") or obj.get("InternalId"))
    ref_name = obj.get("name") or obj.get("Name") or obj.get("title") or obj.get("Title")
    if ref_id or ref_name:
        return (ref_name or ref_id), ref_id

    # Map-shaped dict: single entry's key is the id, value is the title.
    if obj and all(not isinstance(v, (dict, list)) for v in obj.values()):
        for k, v in obj.items():
            return (v or k), k
    return None, None


def prettify_key(key: str) -> str:
    words = tokenize_key(key)
    return " ".join(w.capitalize() for w in words)


def collect_matches(data, candidates, results, depth=0):
    """Walks the record collecting every (score, key, value, is_pretty)
    tuple whose key's words are a superset of the candidate words. score =
    (tier, len(candidates)) where tier 2 = exact word-set match, tier 1 =
    the key contains extra words beyond what was asked (a compound field).
    is_pretty marks custom-field names (already human-readable, e.g. "GL
    Account") so they're never re-formatted by prettify_key, which is only
    correct for raw JSON keys like "contractId"."""
    if depth > 10:
        return
    cand_set = set(candidates)
    if not cand_set:
        return
    if isinstance(data, dict):
        for cf_key in CUSTOM_FIELD_ARRAY_KEYS:
            if isinstance(data.get(cf_key), list):
                for field in data[cf_key]:
                    if not isinstance(field, dict) or "fieldName" not in field:
                        continue
                    field_words = set(tokenize_key(field["fieldName"]))
                    if cand_set.issubset(field_words):
                        tier = 2 if cand_set == field_words else 1
                        value = extract_custom_field_value(field)
                        results.append(((tier, len(cand_set)), field["fieldName"], value, True))
        for k, v in data.items():
            if k in CUSTOM_FIELD_ARRAY_KEYS:
                continue
            key_words = set(tokenize_key(k))
            if cand_set.issubset(key_words):
                tier = 2 if cand_set == key_words else 1
                score = (tier, len(cand_set))
                if not isinstance(v, (dict, list)):
                    results.append((score, k, v, False))
                else:
                    display = extract_display_value(v)
                    if display is not None:
                        results.append((score, k, display, False))
                    collect_matches(v, candidates, results, depth + 1)
            elif isinstance(v, (dict, list)):
                collect_matches(v, candidates, results, depth + 1)
    elif isinstance(data, list):
        for item in data:
            collect_matches(item, candidates, results, depth + 1)


def find_field(data, candidates):
    """Returns (label, value), ("__AMBIGUOUS__", [(label, value), ...]), or
    None. Labels are already correctly formatted -- prettified for raw
    keys, left as-is for custom field names."""
    if not candidates:
        return None
    results = []
    collect_matches(data, candidates, results)
    if not results:
        return None
    max_score = max(r[0] for r in results)
    top = [r for r in results if r[0] == max_score]
    non_empty = [r for r in top if r[2] not in (None, "", [], {})]
    pool = non_empty if non_empty else top

    def label_of(r):
        _, k, _, is_pretty = r
        return k if is_pretty else prettify_key(k)

    distinct = {(label_of(r), r[2]) for r in pool}
    if len(distinct) > 1:
        return ("__AMBIGUOUS__", list(distinct))
    chosen = pool[0]
    return label_of(chosen), chosen[2]


def collect_raw_matches(data, candidates, results, depth=0):
    """Same key-matching semantics as collect_matches, but stashes the RAW
    (unprocessed) value instead of a flattened display string -- needed
    when the caller must pull structured data (e.g. an id AND a name) out
    of a matched value via extract_name_and_id, which a single display
    string can't carry."""
    if depth > 10:
        return
    cand_set = set(candidates)
    if not cand_set:
        return
    if isinstance(data, dict):
        for cf_key in CUSTOM_FIELD_ARRAY_KEYS:
            if isinstance(data.get(cf_key), list):
                for field in data[cf_key]:
                    if not isinstance(field, dict) or "fieldName" not in field:
                        continue
                    field_words = set(tokenize_key(field["fieldName"]))
                    if cand_set.issubset(field_words):
                        tier = 2 if cand_set == field_words else 1
                        raw_val = extract_raw_custom_field_value(field)
                        results.append(((tier, len(cand_set)), field["fieldName"], raw_val))
        for k, v in data.items():
            if k in CUSTOM_FIELD_ARRAY_KEYS:
                continue
            key_words = set(tokenize_key(k))
            if cand_set.issubset(key_words):
                tier = 2 if cand_set == key_words else 1
                results.append(((tier, len(cand_set)), k, v))
            elif isinstance(v, (dict, list)):
                collect_raw_matches(v, candidates, results, depth + 1)
    elif isinstance(data, list):
        for item in data:
            collect_raw_matches(item, candidates, results, depth + 1)


def find_raw_field(data, candidates):
    """Same matching semantics as find_field, but returns the RAW,
    unprocessed matched value -- (label, raw_value) -- instead of a
    flattened display string. Returns None if there's no match, or if
    multiple distinct raw values tie for the top score (ambiguous;
    deliberately doesn't guess which one is right)."""
    if not candidates:
        return None
    results = []
    collect_raw_matches(data, candidates, results)
    if not results:
        return None
    max_score = max(r[0] for r in results)
    top = [r for r in results if r[0] == max_score]
    non_empty = [r for r in top if r[2] not in (None, "", [], {})]
    pool = non_empty if non_empty else top
    distinct_values = {id(r[2]) if isinstance(r[2], (dict, list)) else r[2] for r in pool}
    if len(distinct_values) > 1:
        return None
    _, label, raw_val = pool[0]
    return label, raw_val


def find_linked_document(data, candidate_sets):
    """Tries each word-set in candidate_sets (in priority order) against
    find_raw_field, stopping at the first one that resolves to a usable
    (name, id) pair via extract_name_and_id. Used for cross-document links
    (Predecessor Project, Follow On Document) where the exact real field
    name can vary and isn't worth guessing at with only one attempt."""
    for words in candidate_sets:
        found = find_raw_field(data, words)
        if not found:
            continue
        _, raw_val = found
        name, doc_id = extract_name_and_id(raw_val)
        if name or doc_id:
            return name, doc_id
    return None, None


LANGUAGE_CODE_NAMES = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
    "pt": "Portuguese", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "ru": "Russian",
    "ar": "Arabic", "hi": "Hindi", "nl": "Dutch", "pl": "Polish", "tr": "Turkish", "sv": "Swedish",
}


def translate_known_code(key_label: str, value):
    """A handful of fields return a bare code with no inline description to
    prefer -- Base Language is the  case ("en" instead of
    "English"), matching the same fix already proven out in the desktop
    project. Explicit lookup for this one known case, not a general-purpose
    guess."""
    if key_label.lower() in ("base language", "language") and isinstance(value, str):
        name = LANGUAGE_CODE_NAMES.get(value.strip().lower())
        if name:
            return f"{name} ({value})"
    # (not a JSON boolean) issue as extract_custom_field_value's fix above,
    # but for a TOP-LEVEL field (testProject) rather than a customFields
    # entry, so that fix doesn't cover it -- handled here too for the one
    if key_label == "Test Project" and isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return "Yes" if value.strip().lower() == "true" else "No"
    # fields (e.g. cus_ProjectStartDate) store an epoch-millisecond
    # timestamp as a plain string ("1644382800000"), not an ISO date --
    # converted here for the specific date-labeled fields routed through
    # it, rather than guessing at every numeric-looking string globally.
    if key_label in ("Start Date", "Due Date", "Target Contract Effective Date") \
            and isinstance(value, str) and value.strip().isdigit() and len(value.strip()) >= 12:
        try:
            dt = _dt.datetime.fromtimestamp(int(value.strip()) / 1000, tz=_dt.timezone.utc)
            return dt.strftime("%m/%d/%Y")
        except (ValueError, OSError, OverflowError):
            return value
    return value


# itself be a raw HTML anchor tag (e.g. cus_CBDtoCostCenterMapping ->
# "<a href='...'>Click here to lookup CBD to Cost Center Mapping</a>"),
# meant to render as a clickable link in the ERP's own UI. This app has no
# rich-text rendering for field values, so showing the raw tag would just
# look broken -- stripped down to the link's own visible text instead,
# which is what a plain-text table can actually display.
_SIMPLE_ANCHOR_RE = re.compile(r"^\s*<a\b[^>]*>(.*?)</a>\s*$", re.IGNORECASE | re.DOTALL)


def _strip_simple_anchor(value):
    if isinstance(value, str):
        m = _SIMPLE_ANCHOR_RE.match(value)
        if m:
            return m.group(1).strip()
    return value


def build_fixed_order_rows(data: dict, ordered_fields: list):
    """Renders fields in an exact prescribed order (matching the ERP's own
    real UI layout), always showing every field even if blank -- unlike
    build_grouped_rows, this never omits a field just because it has no
    value, since that's how the real ERP screen behaves too.

    ordered_fields is a list of (display_label, candidate_words) tuples.
    Each field's value is located via the same word-matching logic used
    for free-text field questions, so it's resilient to whatever the
    underlying JSON key is actually called (standard field or custom
    field, camelCase or PascalCase)."""
    if not isinstance(data, dict):
        return []
    rows = []
    for label, candidate_words in ordered_fields:
        found = find_field(data, list(candidate_words))
        if found and found[0] != "__AMBIGUOUS__":
            _, value = found
            value = translate_known_code(label, value) if value not in (None, "") else ""
            value = _strip_simple_anchor(value)
            rows.append((label, value))
        else:
            rows.append((label, ""))
    return rows


def build_grouped_rows(data: dict, section_map: list, fallback_section: str = "Other Details"):
    """Groups a record's fields into named sections (e.g. the ERP's own
    Overview / Contract Attributes / Contract Term Attributes tabs),
    instead of one flat list. section_map is an ordered list of
    (section_name, [keyword_word_sets]) -- each word set is itself a list
    of words that must ALL appear in a field's tokenized key for it to
    belong to that section (matching by meaning, not exact key string, so
    it's resilient to camelCase vs PascalCase naming differences across
    ERP products).

    Every field is guaranteed to appear somewhere -- unmatched fields go
    into fallback_section rather than silently disappearing, the same
    discipline already applied to custom fields."""
    if not isinstance(data, dict):
        return []

    sections = {name: [] for name, _ in section_map}
    sections[fallback_section] = []
    custom_rows = []
    assigned_keys = set()

    for k, v in data.items():
        if k in CUSTOM_FIELD_ARRAY_KEYS:
            continue
        key_words = set(tokenize_key(k))
        display = extract_display_value(v)
        if display is None:
            continue
        placed = False
        for section_name, keyword_sets in section_map:
            for word_set in keyword_sets:
                if set(word_set).issubset(key_words):
                    sections[section_name].append((prettify_key(k), display))
                    assigned_keys.add(k)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            sections[fallback_section].append((prettify_key(k), display))

    # Custom fields (any depth, any known array key name) get their own section
    seen_ids = set()

    def collect_custom(node, depth=0):
        if depth > 8:
            return
        if isinstance(node, dict):
            for cf_key in CUSTOM_FIELD_ARRAY_KEYS:
                if isinstance(node.get(cf_key), list):
                    for field in node[cf_key]:
                        if not isinstance(field, dict) or "fieldName" not in field:
                            continue
                        fid = field.get("fieldId", field["fieldName"])
                        if fid in seen_ids:
                            continue
                        seen_ids.add(fid)
                        display = extract_custom_field_value(field)
                        if display is not None:
                            custom_rows.append((field["fieldName"], display))
            for v in node.values():
                if isinstance(v, (dict, list)):
                    collect_custom(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                collect_custom(item, depth + 1)

    collect_custom(data)

    result = [(name, sections[name]) for name, _ in section_map if sections[name]]
    if custom_rows:
        result.append(("Custom Fields", custom_rows))
    if sections[fallback_section]:
        result.append((fallback_section, sections[fallback_section]))
    return result


def build_summary_rows(data):
    """Flattens a record into (label, value) rows for a detail-panel view,
    unpacking custom fields regardless of which key name wraps them."""
    rows = []
    if not isinstance(data, dict):
        return rows
    for k, v in data.items():
        if k in CUSTOM_FIELD_ARRAY_KEYS:
            continue
        display = extract_display_value(v)
        if display is not None:
            rows.append((prettify_key(k), display))
    seen_ids = set()

    def collect_custom(node, depth=0):
        if depth > 8:
            return
        if isinstance(node, dict):
            for cf_key in CUSTOM_FIELD_ARRAY_KEYS:
                if isinstance(node.get(cf_key), list):
                    for field in node[cf_key]:
                        if not isinstance(field, dict) or "fieldName" not in field:
                            continue
                        fid = field.get("fieldId", field["fieldName"])
                        if fid in seen_ids:
                            continue
                        seen_ids.add(fid)
                        display = extract_custom_field_value(field)
                        if display is not None:
                            rows.append((field["fieldName"], display))
            for v in node.values():
                if isinstance(v, (dict, list)):
                    collect_custom(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                collect_custom(item, depth + 1)

    collect_custom(data)
    return rows


# ---------------------------------------------------------------- Smart tags
# Chip-style tags derived purely from a record's OWN already-fetched data --
# no storage, no extra API calls, so these show up automatically the moment
# a document is opened. Deliberately generic across CW/SP/SR/REQ rather than
# hardcoded per module: both the status word and the expiration date are
# located with the same word-matching engine used for ad-hoc field
# questions, so this is resilient to camelCase vs PascalCase naming
# differences across products, the same discipline used everywhere else in
# this file. Best-effort: an ambiguous or missing field just means that
# particular tag is skipped, never a crash.

_STATUS_TAG_RULES = [
    ("draft", "Draft"),
    ("in review", "Pending Approval"),
    ("in approval", "Pending Approval"),
    ("pending", "Pending Approval"),
    ("submitted", "Pending Approval"),
    ("ready for approval", "Pending Approval"),
    ("approved", "Approved"),
    ("completed", "Completed"),
    ("closed", "Completed"),
    ("reject", "Rejected"),
    ("denied", "Rejected"),
    ("cancel", "Cancelled"),
    ("in progress", "In Progress"),
    ("active", "In Progress"),
]


def _parse_any_date(value):
    """Best-effort parse of whatever date shape a given API happens to use
    -- epoch milliseconds ( on REQ/SP) or an ISO-8601 string,
    with or without a trailing Z ( on CW/SR). Returns a
    timezone-aware datetime, or None if the value isn't recognizably a
    date at all."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
        try:
            ms = float(value)
        except (TypeError, ValueError):
            return None
        # A plausible epoch-ms timestamp for any date since ~2001 is above
        # 10^12 -- guards against treating an unrelated small integer field
        # (a count, a code) as a date just because it happens to be numeric.
        if abs(ms) > 10 ** 11:
            try:
                return _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
        return None
    if isinstance(value, str):
        for candidate in (value.strip(), value.strip().replace("Z", "+00:00")):
            try:
                dt = _dt.datetime.fromisoformat(candidate)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_dt.timezone.utc)
                return dt
            except ValueError:
                continue
    return None


def compute_smart_tags(data: dict, expiring_soon_days: int = 30) -> list:
    if not isinstance(data, dict):
        return []
    tags = []

    status_found = find_field(data, ["status"])
    if status_found and status_found[0] != "__AMBIGUOUS__":
        _, status_val = status_found
        status_lower = str(status_val or "").lower()
        for needle, tag in _STATUS_TAG_RULES:
            if needle in status_lower:
                tags.append(tag)
                break

    exp_found = find_field(data, ["expiration", "date"])
    if exp_found and exp_found[0] != "__AMBIGUOUS__":
        _, exp_val = exp_found
        exp_dt = _parse_any_date(exp_val)
        if exp_dt:
            days_left = (exp_dt - _dt.datetime.now(_dt.timezone.utc)).days
            if days_left < 0:
                tags.append("Expired")
            elif days_left <= expiring_soon_days:
                tags.append("Expiring Soon")

    return tags
