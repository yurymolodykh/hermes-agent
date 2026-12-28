"""E5 tests: единый писатель памяти и контроль WAL (карточка t_17c2f60d).

Проверяемые критерии приёмки:
  1. promoter/gardener пишут через единый writer API (MemoryStore канон-копии),
     общее блокирование — WAL write-lock + busy_timeout=5000 (документировано);
  2. wal_checkpoint(TRUNCATE) держит -wal ≤ 1 МиБ;
  3. конкурентные писатели не дают «database is locked»;
  4. export/import проходит на E5-store.

Прод не открывается: все прогоны на временных БД и фейковом профиле.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

E5 = Path(__file__).resolve().parents[1]
PLUGIN = E5 / "plugin"
SCRIPTS = E5 / "scripts" / "memory_gardener"
sys.path.insert(0, str(PLUGIN))

from store import _WAL_SIZE_LIMIT_BYTES, MemoryStore  # noqa: E402

WAL_LIMIT_1MIB = 1024 * 1024
PROVENANCE = {
    "source_session_id": "test:e5",
    "source_message_id": "msg-1",
    "source_role": "user",
    "write_origin": "test",
    "platform": "pytest",
}
SCOPE = "profile:e5test:user:0123456789abcdef"


def _add_items(store: MemoryStore, n: int, *, prefix: str = "факт") -> None:
    for i in range(n):
        store.add(
            f"{prefix} номер {i}: тестовое утверждение E5 для наполнения журнала",
            kind="fact", scope=SCOPE, status="confirmed",
            importance=0.6, provenance=dict(PROVENANCE),
        )


# --------------------------------------------------------------------------- #
# 1. Прагмы единого writer-пути
# --------------------------------------------------------------------------- #

def test_store_sets_e5_wal_pragmas(tmp_path):
    """Каждое соединение writer-пути получает journal_size_limit и busy_timeout."""
    store = MemoryStore(tmp_path / "m.db")
    try:
        assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store._conn.execute("PRAGMA journal_size_limit").fetchone()[0] == _WAL_SIZE_LIMIT_BYTES
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert _WAL_SIZE_LIMIT_BYTES == 33554432  # 32 МиБ = ops-wal-truncate DEFAULT_LIMIT
    finally:
        store.close()


def test_writer_contract_documented():
    """Контракт единого писателя задокументирован в модуле store (критерий 1)."""
    doc = (PLUGIN / "store.py").read_text(encoding="utf-8")
    for needle in ("SINGLE writer API", "busy_timeout", "journal_size_limit",
                   "wal_checkpoint"):
        assert needle in doc, f"контракт не документирует: {needle}"


# --------------------------------------------------------------------------- #
# 2. checkpoint(TRUNCATE) ограничивает WAL
# --------------------------------------------------------------------------- #

def test_wal_checkpoint_truncate_bounds_wal(tmp_path):
    store = MemoryStore(tmp_path / "m.db")
    try:
        _add_items(store, 300)
        store._conn.commit()
        grown = store.wal_size_bytes()
        assert grown > 0, "WAL не рос при пакетной записи"
        report = store.wal_checkpoint("TRUNCATE")
        assert report["mode"] == "TRUNCATE"
        assert report["busy"] == 0
        assert report["wal_bytes_after"] <= WAL_LIMIT_1MIB
        assert store.wal_size_bytes() <= WAL_LIMIT_1MIB
    finally:
        store.close()


def test_wal_checkpoint_rejects_unknown_mode(tmp_path):
    store = MemoryStore(tmp_path / "m.db")
    try:
        with pytest.raises(ValueError):
            store.wal_checkpoint("NOPE")
    finally:
        store.close()


# --------------------------------------------------------------------------- #
# 3. Конкурентные писатели через единый writer API — без «database is locked»
# --------------------------------------------------------------------------- #

_CONCURRENT_WRITER = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from store import MemoryStore
store = MemoryStore(sys.argv[2])
scope = "profile:e5test:user:0123456789abcdef"
prov = {"source_session_id": "test:e5", "source_message_id": "m", "source_role": "user",
        "write_origin": "test", "platform": "pytest"}
for i in range(20):
    store.add(f"конкурсный факт {sys.argv[3]}-{i} уникальный маркер процесса",
              kind="fact", scope=scope, status="confirmed", importance=0.5,
              provenance=dict(prov))
store.close()
print("ok")
'''


def test_concurrent_writers_no_locked_errors(tmp_path):
    helper = tmp_path / "writer.py"
    helper.write_text(_CONCURRENT_WRITER, encoding="utf-8")
    db = tmp_path / "m.db"
    MemoryStore(db).close()  # схема создана заранее — конкуренты только пишут

    # параллельный запуск: 4 процесса одновременно пишут в одну БД
    popens = [subprocess.Popen(
        [sys.executable, str(helper), str(PLUGIN), str(db), f"c{n}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for n in range(4)]
    outs = [(p.wait(timeout=120), *p.communicate()) for p in popens]
    combined = "".join(out + err for rc, out, err in outs)
    assert all(rc == 0 for rc, _, _ in outs), combined
    assert "database is locked" not in combined
    assert "SQLITE_BUSY" not in combined
    conn = sqlite3.connect(db)
    count = conn.execute(
        "SELECT COUNT(*) FROM memory_items WHERE canonical_text LIKE '%уникальный маркер процесса%'"
    ).fetchone()[0]
    conn.close()
    assert count == 80  # 4 процесса × 20 записей, ни одна не потеряна


# --------------------------------------------------------------------------- #
# 4. promoter пишет через единый writer API (e2e на фейковом профиле)
# --------------------------------------------------------------------------- #

def _fake_home(tmp_path: Path) -> Path:
    """Фейковый профиль: plugins/upgreat-memory = E5-канон, scripts = E5-promoter."""
    home = tmp_path / "e5profile"
    (home / "plugins" / "upgreat-memory").mkdir(parents=True)
    (home / "scripts" / "memory_gardener").mkdir(parents=True)
    (home / "upgreat-memory").mkdir(parents=True)
    for name in ("store.py", "policy.py"):
        shutil.copy2(PLUGIN / name, home / "plugins" / "upgreat-memory" / name)
    shutil.copy2(SCRIPTS / "proposals.py", home / "scripts" / "memory_gardener" / "proposals.py")
    return home


def _proposal(text: str, scope: str) -> dict:
    return {
        "content": text, "kind": "fact", "importance": 0.7,
        "source_role": "cron", "durability": "durable", "authority": "confirmed",
        "access_scope": scope,
        "primary_locator": {"session_id": "cron:memory-gardener:run1", "message_id": "msg-1"},
    }


def test_promoter_single_writer_api_and_wal(tmp_path):
    home = _fake_home(tmp_path)
    db = home / "upgreat-memory" / "memory.db"
    store = MemoryStore(db)  # создаёт схему v6
    store.close()

    # scope считаем тем же кодом, что и promoter
    env = dict(os.environ, HERMES_HOME=str(home))
    scope = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); import proposals; print(proposals.user_scope())",
         str(home / "scripts" / "memory_gardener")],
        capture_output=True, text=True, env=env, check=True).stdout.strip()
    assert scope.startswith(f"profile:{home.name}:user:")

    inbox = home / "upgreat-memory" / "proposals" / "pending.jsonl"
    inbox.parent.mkdir(parents=True, exist_ok=True)
    payload = [_proposal(f"предложение E5 {i} проверяемое ночное", scope) for i in range(3)]
    add = subprocess.run(
        [sys.executable, str(home / "scripts" / "memory_gardener" / "proposals.py"),
         "add", "--from-stdin"],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True, text=True, env=env, check=True)
    assert json.loads(add.stdout)["added"] == 3

    promote = subprocess.run(
        [sys.executable, str(home / "scripts" / "memory_gardener" / "proposals.py"),
         "promote", "--auto", "--json"],
        capture_output=True, text=True, env=env, timeout=120)
    assert promote.returncode == 0, promote.stderr
    report = json.loads(promote.stdout)
    assert report["created"] == 3

    # верифицируемый след: promoter напечатал path+sha256 загруженного store.py
    canon_sha = hashlib.sha256((PLUGIN / "store.py").read_bytes()).hexdigest()
    assert f"writer=MemoryStore store.py={home / 'plugins' / 'upgreat-memory' / 'store.py'}" in promote.stderr
    assert canon_sha in promote.stderr  # профильная копия = канон (E1-синхрон)

    # запись прошла через единый writer API: строка confirmed с provenance promoter
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT status, write_origin FROM memory_items WHERE write_origin='memory_gardener_promoter'"
        " LIMIT 1").fetchone()
    assert row is not None and row[0] == "confirmed"
    # promoter после записи сам подрезал WAL (критерий 2 на прогоне)
    wal = db.with_name(db.name + "-wal")
    assert (wal.stat().st_size if wal.exists() else 0) <= WAL_LIMIT_1MIB
    conn.close()


# --------------------------------------------------------------------------- #
# 5. Операторская консоль: wal-truncate и status.wal
# --------------------------------------------------------------------------- #

def _operator(home: Path, db: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(PLUGIN))
    return subprocess.run(
        [sys.executable, str(PLUGIN / "memory_operator.py"), "--db", str(db), *args],
        capture_output=True, text=True, env=env, timeout=120)


def test_operator_wal_truncate_and_status(tmp_path):
    db = tmp_path / "m.db"
    store = MemoryStore(db)
    _add_items(store, 200)
    store._conn.commit()
    assert store.wal_size_bytes() > 0  # WAL растёт, пока соединение открыто
    store.close()  # последнее соединение закрывается чисто — -wal может исчезнуть

    trunc = _operator(tmp_path, db, "wal-truncate")
    assert trunc.returncode == 0, trunc.stderr
    rep = json.loads(trunc.stdout)
    assert rep["mode"] == "TRUNCATE"
    assert rep["wal_bytes_after"] <= WAL_LIMIT_1MIB

    status = _operator(tmp_path, db, "status")
    assert status.returncode == 0, status.stderr
    st = json.loads(status.stdout)
    assert st["wal"]["journal_size_limit"] == _WAL_SIZE_LIMIT_BYTES
    assert st["wal"]["size_bytes"] <= WAL_LIMIT_1MIB
    assert st["schema_version"] == 6


# --------------------------------------------------------------------------- #
# 6. export/import на E5-store (критерий 4 на копиях)
# --------------------------------------------------------------------------- #

def test_export_import_roundtrip(tmp_path):
    src = MemoryStore(tmp_path / "src.db")
    _add_items(src, 25)
    exp = src.export_jsonl(tmp_path / "export.jsonl")
    dst = MemoryStore(tmp_path / "dst.db")
    rep = dst.import_jsonl(exp["path"], expected_sha256=exp["sha256"])
    src_items = src._conn.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
    dst_items = dst._conn.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
    assert dst_items == src_items == 25
    src.close()
    dst.close()
