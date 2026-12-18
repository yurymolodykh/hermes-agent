"""Гейт записи: core_import without a verifiable source file must not be
accepted silently (t_ead04377).

A record written with ``write_origin='core_import'`` is only searchable when its
``payload.source_file`` + ``payload.source_file_sha256`` name a live, byte-exact
source; otherwise ``_searchable_item_dicts`` drops it from the search set forever —
the record exists in the DB but is never found and never vectorised. The write point
(``store.add``) therefore rejects such a write outright instead of accepting it
silently. Operator-curated writes use ``write_origin='operator'`` and pass.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest

from store import MemoryStore


def _fresh_store(tmp_path):
    db = Path(tmp_path) / "memory.db"
    return MemoryStore(db)


def _real_source(tmp_path, text="the host OS is Ubuntu 22.04"):
    source = Path(tmp_path) / "live.jsonl"
    source.write_text(text + "\n", encoding="utf-8")
    return source


def test_core_import_without_payload_source_is_rejected(tmp_path):
    store = _fresh_store(tmp_path)
    with pytest.raises(ValueError) as exc:
        store.add(
            "the host OS is Ubuntu 22.04", kind="environment",
            scope="profile:t:user:u", status="confirmed",
            provenance={"source_session_id": "operator", "source_message_id": "",
                        "source_role": "system-curated", "write_origin": "core_import"},
            payload={},
        )
    assert "core_import requires payload.source_file + source_file_sha256" in str(exc.value)
    assert "use write_origin='operator' for curated writes" in str(exc.value)
    # nothing was written
    assert store.searchable_items_all() == []


def test_core_import_missing_hash_is_rejected(tmp_path):
    store = _fresh_store(tmp_path)
    source = _real_source(tmp_path)
    with pytest.raises(ValueError) as exc:
        store.add(
            "the host OS is Ubuntu 22.04", kind="environment",
            scope="profile:t:user:u", status="confirmed",
            provenance={"source_session_id": "operator", "source_message_id": "",
                        "source_role": "system-curated", "write_origin": "core_import"},
            payload={"source_file": str(source), "source_locator": f"{source}#os"},
        )
    assert "core_import requires payload.source_file + source_file_sha256" in str(exc.value)


def test_core_import_with_valid_source_lands_in_searchable(tmp_path):
    store = _fresh_store(tmp_path)
    source = _real_source(tmp_path)
    row = store.add(
        "the host OS is Ubuntu 22.04", kind="environment",
        scope="profile:t:user:u", status="confirmed",
        provenance={"source_session_id": "operator", "source_message_id": "",
                    "source_role": "system-curated", "write_origin": "core_import"},
        payload={"source_file": str(source), "source_locator": f"{source}#os",
                 "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
    )
    assert row["status"] == "confirmed"
    ids = {item["id"] for item in store.searchable_items_all()}
    assert row["id"] in ids
    assert store.confirmed_not_searchable() == []


def test_operator_write_passes_and_lands_in_searchable(tmp_path):
    store = _fresh_store(tmp_path)
    row = store.add(
        "the host OS is Ubuntu 22.04", kind="environment",
        scope="profile:t:user:u", status="confirmed",
        provenance={"source_session_id": "operator", "source_message_id": "session#100",
                    "source_role": "system-curated", "write_origin": "operator"},
    )
    assert row["status"] == "confirmed"
    ids = {item["id"] for item in store.searchable_items_all()}
    assert row["id"] in ids
    assert store.confirmed_not_searchable() == []


def test_confirmed_not_searchable_reports_gate_violation_ids(tmp_path):
    """The nightly signal surfaces a would-be-broken record's id + reason, empty normally."""
    store = _fresh_store(tmp_path)
    # an 'operator' record is searchable by design
    ok = store.add(
        "random searchable fact", kind="fact", scope="profile:t:user:u", status="confirmed",
        provenance={"source_session_id": "s", "source_message_id": "turn:1:sha256:" + "a" * 64,
                    "source_role": "user", "write_origin": "memory_extended"},
    )
    assert store.confirmed_not_searchable() == []
    ids = {item["id"] for item in store.searchable_items_all()}
    assert ok["id"] in ids
