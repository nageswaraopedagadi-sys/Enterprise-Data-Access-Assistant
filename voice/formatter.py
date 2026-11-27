"""
voice/formatter.py
-------------------
Turns the structured responses from the Enterprise Data Access Assistant app's POST /api/message
into short sentences that sound natural when read aloud.

The app returns results meant for a screen (record panels, tables,
disambiguation lists). Reading those verbatim would be unusable by ear, so
this module picks the few fields a listener actually wants, trims them,
and spells out IDs so a text-to-speech engine reads them digit by digit.

Pure functions, no network, no dependencies -- easy to test.

Handled response types (from backend/main.py):
    text, pending, panel, sectioned_panel, requisition_panel, po_panel,
    tasks_panel, creator_results, disambiguation, plus {"error": ...}.
Anything unrecognized falls back to a safe generic sentence instead of
reading raw JSON aloud.
"""
import re

MAX_FIELDS_SPOKEN = 5
MAX_OPTIONS_SPOKEN = 3
MAX_VALUE_CHARS = 120

# Labels worth saying first, in this order. Matched case-insensitively as
# substrings of the row label, so "Contract Status" and "Status" both hit.
PRIORITY_LABELS = [
    "status", "title", "owner", "requester", "preparer", "supplier", "vendor",
    "total", "amount", "value", "expir", "due", "end date", "effective",
    "approver", "department",
]

# IDs like CW48213, WS5780609956, AW824148, PO12345 -> "C W 4 8 2 1 3"
_ID_RE = re.compile(r"\b([A-Z]{2,3})(\d{4,})\b")


def spell_ids(text: str) -> str:
    """Space out letters and digits of ERP-style IDs so TTS reads them
    one character at a time instead of as a garbled word or huge number."""
    def _spell(m):
        return " ".join(m.group(1)) + " " + " ".join(m.group(2))
    return _ID_RE.sub(_spell, text)


def _clean(text) -> str:
    """Make a value or message comfortable to hear."""
    s = str(text if text is not None else "").strip()
    s = re.sub(r"\s*(—|--)\s*", ", ", s)   # em dash / double hyphen -> a spoken pause
    s = re.sub(r"[*_`#]+", "", s)          # markdown
    s = re.sub(r"\s+", " ", s)
    if len(s) > MAX_VALUE_CHARS:
        s = s[:MAX_VALUE_CHARS].rsplit(" ", 1)[0] + "..."
    return s


def _normalize_rows(rows):
    """Rows arrive as [label, value] pairs (tuples become lists in JSON) or
    sometimes as dicts. Return a clean list of (label, value) strings,
    dropping empty values and divider rows."""
    out = []
    for r in rows or []:
        label = value = None
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            label, value = r[0], r[1]
        elif isinstance(r, dict):
            label = r.get("label") or r.get("name") or r.get("field")
            value = r.get("value")
        if label is None:
            continue
        label, value = _clean(label), _clean(value)
        if not value or value in ("-", "N/A", "None", "null"):
            continue
        out.append((label, value))
    return out


def _flatten_sections(sections):
    """sections is a list of [section_name, rows] pairs (or dicts)."""
    rows = []
    for sec in sections or []:
        if isinstance(sec, (list, tuple)) and len(sec) >= 2:
            rows.extend(_normalize_rows(sec[1]))
        elif isinstance(sec, dict):
            rows.extend(_normalize_rows(sec.get("rows")))
    return rows


def _pick_rows(rows, limit=MAX_FIELDS_SPOKEN):
    """Choose up to `limit` rows, favouring the priority labels, then
    falling back to the first remaining rows so something is always said."""
    chosen, used = [], set()
    for want in PRIORITY_LABELS:
        for i, (label, value) in enumerate(rows):
            if i not in used and want in label.lower():
                chosen.append((label, value))
                used.add(i)
                break
        if len(chosen) >= limit:
            return chosen
    for i, (label, value) in enumerate(rows):
        if len(chosen) >= limit:
            break
        if i not in used:
            chosen.append((label, value))
            used.add(i)
    return chosen


def _title(result) -> str:
    return _clean(result.get("title") or "That record")


def _say_fields(title: str, rows) -> str:
    picked = _pick_rows(rows)
    if not picked:
        return f"I found {title}, but it has no details I can read out."
    parts = [f"{label} is {value}" for label, value in picked]
    return f"{title}. " + ". ".join(parts) + "."


def _count_phrase(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def to_speech(result) -> str:
    """Main entry point. Takes the JSON dict from /api/message (or from the
    pending-job poll) and returns one speakable string."""
    if not isinstance(result, dict):
        return "I got a response I couldn't read out."

    if result.get("error") and not result.get("type"):
        return spell_ids(_clean(result["error"]))
    if result.get("status") == "error" and result.get("message"):
        return spell_ids(_clean(result["message"]))

    rtype = result.get("type")

    if rtype in ("text", "pending"):
        return spell_ids(_clean(result.get("text")) or "I didn't get an answer for that.")

    if rtype == "panel":
        return spell_ids(_say_fields(_title(result), _normalize_rows(result.get("rows"))))

    if rtype == "sectioned_panel":
        text = _say_fields(_title(result), _flatten_sections(result.get("sections")))
        extras = []
        n_tasks = len(result.get("task_rows") or [])
        if n_tasks:
            extras.append(f"It has {_count_phrase(n_tasks, 'task')}")
        n_docs = len(result.get("document_rows") or [])
        if n_docs:
            extras.append(f"{_count_phrase(n_docs, 'document')}")
        if extras:
            text += " " + " and ".join(extras) + "."
        return spell_ids(text)

    if rtype == "requisition_panel":
        text = _say_fields(_title(result), _flatten_sections(result.get("sections")))
        n_items = len(result.get("line_items") or [])
        if n_items:
            text += f" It has {_count_phrase(n_items, 'line item')}."
        return spell_ids(text)

    if rtype == "po_panel":
        text = _say_fields(_title(result), _normalize_rows(result.get("overview_rows")))
        n_items = len(result.get("line_items") or [])
        if n_items:
            text += f" It has {_count_phrase(n_items, 'line item')}."
        return spell_ids(text)

    if rtype == "tasks_panel":
        n = len(result.get("rows") or result.get("raw_tasks") or [])
        if n == 0:
            return spell_ids(f"{_title(result)}: no tasks found.")
        return spell_ids(f"{_title(result)}: {_count_phrase(n, 'task')}. "
                         f"Ask about a specific task for more.")

    if rtype == "creator_results":
        intro = _clean(result.get("intro")) or "I found some results."
        options = result.get("options") or []
        if not options:
            return spell_ids(intro)
        shown = [_clean(o) for o in options[:MAX_OPTIONS_SPOKEN]]
        text = f"{intro} The first {'one is' if len(shown) == 1 else f'{len(shown)} are'}: " + "; ".join(shown) + "."
        if len(options) > len(shown):
            text += f" Plus {len(options) - len(shown)} more on screen."
        return spell_ids(text)

    if rtype == "disambiguation":
        prompt = _clean(result.get("prompt")) or "Which one did you mean?"
        options = [_clean(o) for o in (result.get("options") or [])[:4]]
        if not options:
            return spell_ids(prompt)
        listed = ". ".join(f"Option {i}: {o}" for i, o in enumerate(options, 1))
        return spell_ids(f"{prompt} {listed}. Say the option number.")

    return "I got an answer, but I don't know how to read that kind of result out loud yet."
