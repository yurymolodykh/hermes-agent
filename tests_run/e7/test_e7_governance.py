"""E7 tests: governance — forget, export/import, provenance, veto, auto-confirm.

Проверяемые критерии приёмки (карточка t_0697e283):
  AC1  `forget <id>` → запись и вектор удалены, tombstone=1 в audit_log, rc=0;
  AC2  export → import в чистую БД → counts совпадают, sha256 сходится, rc=0
       (в т.ч. после forget: orphan-tombstone-аудит не ломает импорт);
  AC3  grep сетевых вызовов по коду плагина → 0;
  AC4  provenance (confirmed требует локатор, импорт это же проверяет),
       veto (ниже порога — молчание, выше — выдаёт, выключенный — прежнее поведение),
       auto-confirm (boolean, пишет подтверждение в audit_log, global-скоуп запрещён).

Прод не открывается: все прогоны на временных БД и изолированном профиле.
"""
from __future__ import annotations

import json
import re
import subprocess
import sqlite3
import sys
from pathlib import Path

import pytest

E7 = Path(__file__).resolve().parents[1]
PLUGIN = E7 / "plugin"
sys.path.insert(0, str(PLUGIN))
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

from store import MemoryStore  # noqa: E402

OPERATOR = [sys.executable, str(PLUGIN / "memory_operator.py")]
PROVENANCE = {
    "source_session_id": "test:e7",
    "source_message_id": "msg-1",
    "source_role": "user",
    "write_origin": "test",
    "platform": "pytest",
}
SCOPE = "profile:e7test:user:0123456789abcdef"


def _add_items(store: MemoryStore, n: int, *, scope: str = SCOPE) -> list[str]:
    ids = []
    for i in range(n):
        row = store.add(
            f"факт E7 номер {i}: проверяемое утверждение governance",
            kind="fact", scope=scope, status="confirmed",
            importance=0.6, provenance=dict(PROVENANCE, source_message_id=f"msg-{i}"),
        )
        ids.append(row["id"])
    return ids


def _seed_embedding(store: MemoryStore, memory_id: str) -> None:
    store._conn.execute(
        "INSERT OR REPLACE INTO memory_embeddings(memory_id, model, vector_json, created_at)"
        " VALUES(?,?,?,?)",
        (memory_id, "stub-model", json.dumps([0.1, 0.2, 0.3]), "2026-12-28T00:00:00+00:00"),
    )
    store._conn.commit()


def _op(*args: str, db: Path) -> subprocess.CompletedProcess:
    return subprocess.run([*OPERATOR, "--db", str(db), *args],
                          capture_output=True, text=True)


# --------------------------------------------------------------------------- #
# AC1 — forget
# --------------------------------------------------------------------------- #

def test_ac1_forget_cli(tmp_path):
    """Критерий 1: forget → searchable_items=0, embeddings=0, tombstone=1, rc=0."""
    db = tmp_path / "m.db"
    store = MemoryStore(db)
    ids = _add_items(store, 3)
    _seed_embedding(store, ids[1])
    store.close()

    proc = _op("forget", ids[1], "--actor", "owner:test", "--reason", "запрос владельца", db=db)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["forgotten"] is True and result["embeddings_removed"] == 1

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    items = conn.execute("SELECT COUNT(*) FROM memory_items WHERE id=?", (ids[1],)).fetchone()[0]
    embs = conn.execute("SELECT COUNT(*) FROM memory_embeddings WHERE memory_id=?", (ids[1],)).fetchone()[0]
    tomb = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE memory_id=? AND event='forgotten'", (ids[1],)
    ).fetchone()[0]
    assert (items, embs, tomb) == (0, 0, 1), (items, embs, tomb)
    # остальные записи не затронуты
    assert conn.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0] == 2
    # tombstone несёт снимок (sha текста), а не сам текст
    details = json.loads(conn.execute(
        "SELECT details_json FROM audit_log WHERE memory_id=? AND event='forgotten'", (ids[1],)
    ).fetchone()[0])
    assert re.fullmatch(r"[0-9a-f]{64}", details["canonical_text_sha256"])
    assert "canonical_text" not in details
    conn.close()

    store = MemoryStore(db)
    with pytest.raises(KeyError):
        store.get(ids[1])
    assert ids[1] not in {r["id"] for r in store.searchable_items_all()}
    store.close()


def test_ac1_forget_unknown_id_nonzero_rc(tmp_path):
    db = tmp_path / "m.db"
    MemoryStore(db).close()
    proc = _op("forget", "does-not-exist", "--actor", "owner", "--reason", "r", db=db)
    assert proc.returncode != 0


def test_ac1_forget_requires_reason(tmp_path):
    db = tmp_path / "m.db"
    store = MemoryStore(db)
    memory_id = _add_items(store, 1)[0]
    with pytest.raises(ValueError):
        store.forget(memory_id, actor="owner", reason="   ")
    store.close()


def test_ac1_forget_marks_dangling_supersession(tmp_path):
    """Каскадная пометка: у записи, ссылавшейся supersedes_id на забытую, — аудит reference_dangling."""
    db = tmp_path / "m.db"
    store = MemoryStore(db)
    old_id, new_id = _add_items(store, 2)
    store.supersede(old_id, new_id, reason="уточнение", actor="test")
    result = store.forget(new_id, actor="owner", reason="запрос владельца")
    assert result["dangling_references"] == [old_id]
    marks = store.audit_events(old_id)
    assert any(e["event"] == "reference_dangling" for e in marks)
    assert store.get(old_id)["status"] == "superseded"  # запись не тронута
    store.close()


# --------------------------------------------------------------------------- #
# AC2 — export → import в чистую БД
# --------------------------------------------------------------------------- #

def _counts(db: Path) -> tuple[int, int, int]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT (SELECT COUNT(*) FROM memory_items),"
            " (SELECT COUNT(*) FROM audit_log), (SELECT COUNT(*) FROM audit_rollup)").fetchone()
    finally:
        conn.close()


def _populate(store: MemoryStore) -> None:
    ids = _add_items(store, 5)
    store.record_retrieval(ids[:3], mode="hybrid", scores={ids[0]: 0.9})
    store._conn.execute(
        "INSERT OR REPLACE INTO audit_rollup(day,event,memory_id,count) VALUES(?,?,?,?)",
        ("2026-12-27", "recalled", ids[0], 4))
    store._conn.commit()


def test_ac2_export_import_counts_match(tmp_path):
    """Критерий 2: export → restore в чистую БД → counts совпадают, sha256 сходится, rc=0."""
    db = tmp_path / "src.db"
    store = MemoryStore(db)
    _populate(store)
    store.close()
    src_counts = _counts(db)

    export_path = tmp_path / "export.jsonl"
    proc = _op("export", str(export_path), db=db)
    assert proc.returncode == 0, proc.stderr
    export = json.loads(proc.stdout)
    import hashlib
    assert export["sha256"] == hashlib.sha256(export_path.read_bytes()).hexdigest()

    target = tmp_path / "clean.db"
    proc = _op("restore", str(export_path), "--sha256", export["sha256"],
               "--target-db", str(target), db=db)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["integrity"] == "ok"
    assert _counts(target) == src_counts


def test_ac2_import_survives_forget_tombstone(tmp_path):
    """После forget tombstone — orphan-аудит; import в чистую БД обязан пройти (store.py: audits_orphaned)."""
    db = tmp_path / "src.db"
    store = MemoryStore(db)
    ids = _add_items(store, 4)
    _seed_embedding(store, ids[0])
    store.forget(ids[0], actor="owner", reason="запрос владельца")
    store.close()
    items_before, audits_before, _ = _counts(db)

    export_path = tmp_path / "export.jsonl"
    proc = _op("export", str(export_path), db=db)
    assert proc.returncode == 0, proc.stderr
    export = json.loads(proc.stdout)

    target = tmp_path / "clean.db"
    proc = _op("restore", str(export_path), "--sha256", export["sha256"],
               "--target-db", str(target), db=db)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["audits_orphaned"] >= 1  # tombstone забытой записи
    assert _counts(target) == (items_before, audits_before, 0)
    conn = sqlite3.connect(target)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event='forgotten'").fetchone()[0] == 1
    conn.close()


def test_ac2_import_rejects_tampered_sha(tmp_path):
    db = tmp_path / "src.db"
    store = MemoryStore(db)
    _add_items(store, 2)
    store.close()
    export_path = tmp_path / "export.jsonl"
    export = json.loads(_op("export", str(export_path), db=db).stdout)
    data = export_path.read_bytes().replace(b"msg-0", b"msg-X")
    export_path.write_bytes(data)
    target = tmp_path / "clean.db"
    proc = _op("restore", str(export_path), "--sha256", export["sha256"],
               "--target-db", str(target), db=db)
    assert proc.returncode != 0


# --------------------------------------------------------------------------- #
# AC3 — отсутствие сетевых вызовов
# --------------------------------------------------------------------------- #

NETWORK_PATTERNS = [
    r"^\s*(import|from)\s+(requests|urllib|http|httpx|aiohttp|socket|smtplib|ftplib|xmlrpc|websocket)",
    r"\burlopen\s*\(", r"\bHTTPConnection\b", r"\brequests\.(get|post|put|delete|request)\b",
    r"\bsocket\.socket\b", r"\.connect\s*\(\s*['\"]",
]


def test_ac3_no_network_calls_in_plugin():
    """Критерий 3: grep сетевых вызовов по коду плагина → network_calls=0."""
    hits = []
    for path in sorted(PLUGIN.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pattern in NETWORK_PATTERNS:
            for m in re.finditer(pattern, text, re.MULTILINE):
                hits.append(f"{path.name}: {pattern} → {m.group(0)!r}")
    assert hits == [], "сетевые вызовы в коде плагина:\n" + "\n".join(hits)


# --------------------------------------------------------------------------- #
# AC4 — provenance / veto / auto-confirm
# --------------------------------------------------------------------------- #

def test_ac4_confirmed_requires_provenance_locator(tmp_path):
    """Provenance-контракт: confirmed без source_message_id невозможен (кроме core_import)."""
    store = MemoryStore(tmp_path / "m.db")
    row = store.add("факт без локатора E7", kind="fact", scope=SCOPE, status="candidate")
    with pytest.raises(ValueError):
        store.confirm(row["id"], reviewer="human")
    with_prov = store.add("факт с локатором E7", kind="fact", scope=SCOPE, status="candidate",
                          provenance=dict(PROVENANCE))
    assert store.confirm(with_prov["id"], reviewer="human")["status"] == "confirmed"
    store.close()


def test_ac4_import_rejects_confirmed_without_provenance(tmp_path):
    """Тот же контракт на границе импорта: confirmed без локатора → ValueError."""
    db = tmp_path / "src.db"
    store = MemoryStore(db)
    memory_id = _add_items(store, 1)[0]
    export_path = tmp_path / "export.jsonl"
    store.export_jsonl(export_path)
    store.close()
    records = [json.loads(line) for line in export_path.read_text(encoding="utf-8").splitlines()]
    for record in records:
        if record["type"] == "memory_item":
            record["data"]["source_message_id"] = None
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
    export_path.write_text(data, encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(export_path.read_bytes()).hexdigest()
    target = MemoryStore(tmp_path / "clean.db")
    with pytest.raises(ValueError):
        target.import_jsonl(export_path, expected_sha256=digest)
    target.close()


class _StubEmbedder:
    """Детерминированный эмбеддер: cos(query, doc) = заранее заданное число."""

    def __init__(self, query_vec, doc_vec):
        self._q = list(query_vec)
        self._d = list(doc_vec)

    def embed_query(self, text):
        return list(self._q)

    def embed_documents(self, texts):
        return [list(self._d) for _ in texts]


def _veto_search(doc_vec, *, veto_enabled=True, threshold=0.35):
    from retrieval import HybridRetriever
    item = {"id": "v1", "canonical_text": "Проект Зеркало описание", "scope": SCOPE,
            "status": "confirmed"}
    retriever = HybridRetriever(_StubEmbedder([1.0, 0.0], doc_vec))
    vectors = {"v1": list(doc_vec)}
    return retriever.search_v2(
        "Проект Зеркало описание", [item], top_k=3,
        document_vectors=vectors, sig="e7-veto-test",
        veto_enabled=veto_enabled, veto_threshold=threshold)


def test_ac4_veto_silences_below_threshold():
    """Veto: ниже порога (0.2 < 0.35) — молчание, даже если лексика/сущности прошли."""
    assert _veto_search([0.0, 1.0]) == []


def test_ac4_veto_passes_above_threshold():
    """Veto: выше порога (0.9 ≥ 0.35) — выдача есть."""
    rows = _veto_search([0.9, 0.1])
    assert [r["id"] for r in rows] == ["v1"]


def test_ac4_veto_disabled_restores_previous_behaviour():
    """veto_enabled=false — прежнее поведение (кандидат выдаётся несмотря на низкий cos)."""
    rows = _veto_search([0.0, 1.0], veto_enabled=False)
    assert [r["id"] for r in rows] == ["v1"]


def _provider(tmp_path, config):
    import provider as provider_mod
    prov = provider_mod.UpGreatMemoryProvider(dict(config))
    prov.initialize("e7-test", hermes_home=tmp_path, agent_identity="e7test",
                    user_id="local", agent_context="primary", platform="pytest")
    return prov


LSA_CFG = {"embedding_model": "upgreat-local-lsa", "veto_enabled": False}


def test_ac4_auto_confirm_true_confirms_and_audits(tmp_path):
    """auto_confirm=true: propose сразу становится confirmed, событие в audit_log."""
    prov = _provider(tmp_path, {**LSA_CFG, "auto_confirm": True})
    prov.on_turn_start(1, "сообщение пользователя E7")
    answer = json.loads(prov.handle_tool_call(
        "memory_extended", {"action": "propose", "content": "владелец любит тёмный roast кофе",
                            "kind": "preference"}))
    assert answer["status"] == "confirmed"
    trail = prov._store.audit_events(answer["id"])
    assert any(e["event"] == "confirmed" and e["actor"] == "auto_confirm" for e in trail)
    prov._store.close()


def test_ac4_auto_confirm_false_leaves_candidate(tmp_path):
    """auto_confirm=false (явный boolean): запись остаётся candidate — поведение не изменилось."""
    prov = _provider(tmp_path, {**LSA_CFG, "auto_confirm": False})
    prov.on_turn_start(1, "сообщение пользователя E7")
    answer = json.loads(prov.handle_tool_call(
        "memory_extended", {"action": "propose", "content": "владелец любит светлый фильтр кофе",
                            "kind": "preference"}))
    assert answer["status"] == "candidate"
    trail = prov._store.audit_events(answer["id"])
    assert not any(e["event"] == "confirmed" for e in trail)
    prov._store.close()


def test_ac4_auto_confirm_cannot_confirm_global_scope(tmp_path):
    """auto_confirm не вправе подтверждать profile-global память."""
    store = MemoryStore(tmp_path / "m.db")
    row = store.add("глобальное правило E7", kind="convention",
                    scope="profile:e7test:global", status="candidate",
                    provenance=dict(PROVENANCE))
    with pytest.raises(ValueError):
        store.confirm(row["id"], reviewer="auto_confirm")
    store.close()
