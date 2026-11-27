"""
backend/core/storage.py
--------------------------
Tags & Notes persistence. Everything else in this app (sessions,
conversations, "recent" lists) lives only in memory -- fine for chat
history, but tags and notes are things a user expects to still be there
tomorrow, so this is the app's first real durable storage.

Single local user, modest data volume -- a plain JSON file on disk is
enough (no new dependency, easy to open and read/fix by hand if something
ever looks wrong), rather than reaching for SQLite for a handful of tags
and notes. Every write re-serializes the whole file; at this scale that's
instant and simpler than tracking partial writes.

Doc ids are globally unique across modules already (CW.../WS.../SR.../
AW.../PO... prefixes never collide), so a single flat dict keyed by the
uppercased doc id is safe -- no per-module namespacing needed.
"""
import json
import os
import uuid
import threading
from datetime import datetime, timezone

_LOCK = threading.Lock()
# This file lives at backend/core/storage.py -- one level up is backend/,
# so backend/data/ is a sibling of core/, not a re-descent from the repo root.
_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_STORE_PATH = os.path.join(_DATA_DIR, "tags_notes.json")


def _load() -> dict:
    if not os.path.exists(_STORE_PATH):
        return {"tags": {}, "notes": {}, "general_notes": []}
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        # A corrupt/partial file shouldn't take down the whole app -- start
        # fresh rather than crashing every request that touches tags/notes.
        return {"tags": {}, "notes": {}, "general_notes": []}
    data.setdefault("tags", {})
    data.setdefault("notes", {})
    data.setdefault("general_notes", [])
    return data


def _save(data: dict):
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp_path = _STORE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, _STORE_PATH)  # atomic on the same filesystem -- avoids a half-written file on crash


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(doc_id: str) -> str:
    return (doc_id or "").strip().upper()


# ---------------------------------------------------------------- Tags

def get_tags(doc_id: str) -> list:
    with _LOCK:
        data = _load()
        return list(data["tags"].get(_norm(doc_id), []))


def add_tag(doc_id: str, tag: str) -> list:
    tag = (tag or "").strip()
    if not tag:
        return get_tags(doc_id)
    # Store without a leading '#' -- the UI adds that back for display, so
    # "#Urgent" and "Urgent" typed in two different places don't become
    # two different tags.
    tag = tag.lstrip("#").strip()
    with _LOCK:
        data = _load()
        key = _norm(doc_id)
        existing = data["tags"].setdefault(key, [])
        if not any(t.lower() == tag.lower() for t in existing):
            existing.append(tag)
        _save(data)
        return list(existing)


def remove_tag(doc_id: str, tag: str) -> list:
    tag = (tag or "").strip().lstrip("#").strip().lower()
    with _LOCK:
        data = _load()
        key = _norm(doc_id)
        existing = data["tags"].get(key, [])
        data["tags"][key] = [t for t in existing if t.lower() != tag]
        if not data["tags"][key]:
            del data["tags"][key]
        _save(data)
        return list(data["tags"].get(key, []))


def all_tagged_docs() -> dict:
    """doc_id -> [tags] for every document that has at least one custom
    tag -- used to answer "show me everything tagged #Urgent" style
    questions without needing a separate index."""
    with _LOCK:
        return dict(_load()["tags"])


# ---------------------------------------------------------------- Notes (per document)

def get_notes(doc_id: str) -> list:
    with _LOCK:
        data = _load()
        return list(data["notes"].get(_norm(doc_id), []))


def add_note(doc_id: str, text: str) -> dict:
    text = (text or "").strip()
    note = {"id": uuid.uuid4().hex[:12], "text": text, "created_at": _now_iso(), "updated_at": _now_iso()}
    with _LOCK:
        data = _load()
        key = _norm(doc_id)
        data["notes"].setdefault(key, []).append(note)
        _save(data)
    return note


def edit_note(doc_id: str, note_id: str, text: str) -> bool:
    with _LOCK:
        data = _load()
        key = _norm(doc_id)
        for note in data["notes"].get(key, []):
            if note["id"] == note_id:
                note["text"] = (text or "").strip()
                note["updated_at"] = _now_iso()
                _save(data)
                return True
        return False


def delete_note(doc_id: str, note_id: str) -> bool:
    with _LOCK:
        data = _load()
        key = _norm(doc_id)
        before = data["notes"].get(key, [])
        after = [n for n in before if n["id"] != note_id]
        if len(after) == len(before):
            return False
        data["notes"][key] = after
        if not data["notes"][key]:
            del data["notes"][key]
        _save(data)
        return True


# ---------------------------------------------------------------- Notes (general / untethered)

def get_general_notes() -> list:
    with _LOCK:
        return list(_load()["general_notes"])


def add_general_note(text: str) -> dict:
    text = (text or "").strip()
    note = {"id": uuid.uuid4().hex[:12], "text": text, "created_at": _now_iso(), "updated_at": _now_iso()}
    with _LOCK:
        data = _load()
        data["general_notes"].append(note)
        _save(data)
    return note


def edit_general_note(note_id: str, text: str) -> bool:
    with _LOCK:
        data = _load()
        for note in data["general_notes"]:
            if note["id"] == note_id:
                note["text"] = (text or "").strip()
                note["updated_at"] = _now_iso()
                _save(data)
                return True
        return False


def delete_general_note(note_id: str) -> bool:
    with _LOCK:
        data = _load()
        before = data["general_notes"]
        after = [n for n in before if n["id"] != note_id]
        if len(after) == len(before):
            return False
        data["general_notes"] = after
        _save(data)
        return True
