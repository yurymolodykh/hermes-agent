"""Гейт манифеста миссии не должен принимать за план приложение-доказательство (t_33ea8c73).

Живой случай 29.12: карточка-родитель t_6bb57caf приложила ``manifest.json`` — карту
доказательств «ключ → {path, sha256, size}» без ``requirements``/``items``. Гейт
``kanban_md_enforcement`` считал её манифестом миссии, и каждый потомок получал
``claim_rejected md_enforcement_missing_plan`` (12 отказов за 11 минут
(03:09:45–03:20:47) и ``claim_loop_detected`` в 03:14:14 у t_2c88e615).

Случаи:
(а) родитель с ``manifest.json`` без ``requirements`` → потомок создаётся и стартует;
(б) настоящий манифест с ``requirements`` → отказы ``missing_key``/``uncovered_key`` сохранены;
(в) пустой/битый JSON под тем же именем → не манифест, старт не отклонён;
(г) битый (старший) ``mission-manifest.json`` + валидный ``manifest.json`` того же корня →
    план берётся из валидного второго (Н-2, t_9c70aff5);
(д) два ВАЛИДНЫХ манифеста на одном корне (``mission-manifest.json`` и ``manifest.json``) →
    побеждает named ``mission-manifest.json`` (приоритет имён, а не свежесть; Н-1 вердикта
    ``VERDICT-md-enforcement-shadow-corner.md``, t_fdf3daf8).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _attach(conn, task_id: str, tmp_path: Path, filename: str, text: str) -> None:
    blob = tmp_path / f"blob-{filename}-{task_id}"
    blob.write_text(text, encoding="utf-8")
    kb.add_attachment(
        conn, task_id, filename=filename, stored_path=str(blob),
        content_type="application/json", size=blob.stat().st_size, uploaded_by="test",
    )


def _evidence_map() -> str:
    """Карта доказательств приёмки: ключ → {path, sha256, size}, без requirements."""
    return json.dumps({
        "verdict": {"path": "/tmp/VERDICT.md", "sha256": "d3fa" * 16, "size": 21939},
        "d1_att_report": {"path": "/tmp/REPORT.md", "sha256": "8eb1" * 16, "size": 8377},
    }, ensure_ascii=False)


def test_evidence_manifest_json_does_not_block_mission_child(kanban_home, tmp_path):
    """(а) Родитель с manifest.json-доказательством → потомок создаётся и стартует."""
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="приёмка", assignee="worker")
        _attach(conn, parent, tmp_path, "manifest.json", _evidence_map())
        assert kb.complete_task(conn, parent, summary="приёмка закрыта")
        child = kb.create_task(conn, title="сводка", assignee="worker", parents=[parent])
        task = kb.claim_task(conn, child)
        assert task is not None
        assert task.status == "running"
        rejected = [e for e in kb.list_events(conn, child)
                    if e.kind == "claim_rejected" and (e.payload or {}).get("reason") == "md_enforcement_missing_plan"]
        assert rejected == []


def test_real_mission_manifest_still_refuses_missing_and_uncovered_key(kanban_home, tmp_path):
    """(б) Настоящий mission-manifest.json с requirements — прежние отказы сохранены."""
    manifest = json.dumps({"requirements": [{"key": "ДП-14", "title": "Требование"}]}, ensure_ascii=False)
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="миссия", assignee="worker", idempotency_key="MISSION")
        _attach(conn, parent, tmp_path, "mission-manifest.json", manifest)
        assert kb.complete_task(conn, parent, summary="миссия готова")

        # без ключа — отказ на создании (md_enforcement_missing_key), в triage — создаётся,
        # но старт отклоняется тем же кодом
        with pytest.raises(ValueError) as excinfo:
            kb.create_task(conn, title="без ключа", assignee="worker", parents=[parent])
        assert "без ключа требования" in str(excinfo.value)

        child = kb.create_task(conn, title="без ключа в triage", assignee="worker",
                               parents=[parent], triage=True, idempotency_key="ЧУЖОЙ-КЛЮЧ")
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (child,))
        conn.commit()
        assert kb.claim_task(conn, child) is None
        reasons = [(e.payload or {}).get("reason") for e in kb.list_events(conn, child) if e.kind == "claim_rejected"]
        assert "md_enforcement_uncovered_key" in reasons

        keyless = kb.create_task(conn, title="без ключа 2", assignee="worker",
                                 parents=[parent], triage=True)
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (keyless,))
        conn.commit()
        assert kb.claim_task(conn, keyless) is None
        reasons = [(e.payload or {}).get("reason") for e in kb.list_events(conn, keyless) if e.kind == "claim_rejected"]
        assert "md_enforcement_missing_key" in reasons


def test_broken_or_empty_manifest_json_is_not_a_mission_manifest(kanban_home, tmp_path):
    """(в) Пустой/битый/не-объектный JSON под именем manifest.json — не манифест."""
    for name, text in (
        ("empty", ""),
        ("broken", "{not json"),
        ("list", "[1, 2, 3]"),
        ("empty-requirements", json.dumps({"requirements": []})),
    ):
        with kbc.connect() as conn:
            parent = kb.create_task(conn, title=f"родитель {name}", assignee="worker")
            _attach(conn, parent, tmp_path, "manifest.json", text)
            assert kb.complete_task(conn, parent, summary="готово")
            child = kb.create_task(conn, title=f"потомок {name}", assignee="worker", parents=[parent])
            task = kb.claim_task(conn, child)
            assert task is not None, name
            assert task.status == "running", name


def test_named_mission_manifest_wins_over_evidence_manifest(kanban_home, tmp_path):
    """Явный mission-manifest.json не маскируется более свежим manifest.json-доказательством."""
    manifest = json.dumps({"items": [{"key": "К-7"}]}, ensure_ascii=False)
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="миссия 2", assignee="worker", idempotency_key="MISSION")
        _attach(conn, parent, tmp_path, "mission-manifest.json", manifest)
        conn.execute("UPDATE task_attachments SET created_at = created_at - 60 WHERE task_id = ?", (parent,))
        conn.commit()
        _attach(conn, parent, tmp_path, "manifest.json", _evidence_map())
        with pytest.raises(ValueError):
            kb.create_task(conn, title="без ключа", assignee="worker", parents=[parent])


def test_two_valid_manifests_named_mission_manifest_wins_by_name_priority(kanban_home, tmp_path):
    """(д) Н-1: оба манифеста валидны — решает порядок имён, а не свежесть.

    ``mission-manifest.json`` (requirements с ключом К-А) и ``manifest.json`` (requirements
    с ключом К-Б) на одном корне; generic-файл приложен ПОЗЖЕ, чтобы «свежесть» не могла
    подменить приоритет имён. Возвращать надо документ из ``mission-manifest.json``.
    """
    from hermes_cli import kanban_md_enforcement as m

    named = json.dumps({"requirements": [{"key": "К-А", "title": "Named"}]}, ensure_ascii=False)
    generic = json.dumps({"requirements": [{"key": "К-Б", "title": "Generic"}]}, ensure_ascii=False)
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="два валидных манифеста", assignee="worker")
        _attach(conn, parent, tmp_path, "mission-manifest.json", named)
        conn.execute("UPDATE task_attachments SET created_at = created_at - 600 WHERE task_id = ?", (parent,))
        conn.commit()
        _attach(conn, parent, tmp_path, "manifest.json", generic)

        result = m._manifest_for_root(conn, parent)
        assert result is not None, result
        assert result == json.loads(named), result
        assert [r["key"] for r in result["requirements"]] == ["К-А"]


def test_broken_mission_manifest_does_not_shadow_valid_manifest_json(kanban_home, tmp_path):
    """Н-2: битый (старший) mission-manifest.json не гасит валидный manifest.json того же корня."""
    from hermes_cli import kanban_md_enforcement as m

    manifest = json.dumps({"requirements": [{"key": "К-1", "title": "T"}]}, ensure_ascii=False)
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="теневой угол", assignee="worker")
        _attach(conn, parent, tmp_path, "mission-manifest.json", "{not json")
        conn.execute("UPDATE task_attachments SET created_at = created_at - 600 WHERE task_id = ?", (parent,))
        conn.commit()
        _attach(conn, parent, tmp_path, "manifest.json", manifest)
        assert m._manifest_for_root(conn, parent) == json.loads(manifest)
        assert kb.complete_task(conn, parent, summary="готово")
        # fail-closed: ребёнок без ключа отклоняется по плану из валидного manifest.json
        with pytest.raises(ValueError) as excinfo:
            kb.create_task(conn, title="без ключа", assignee="worker", parents=[parent])
        assert "без ключа требования" in str(excinfo.value)
        # в triage создаётся, но старт отклоняется по ключу
        keyless = kb.create_task(conn, title="без ключа в triage", assignee="worker",
                                 parents=[parent], triage=True)
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (keyless,))
        conn.commit()
        assert kb.claim_task(conn, keyless) is None
        reasons = [(e.payload or {}).get("reason") for e in kb.list_events(conn, keyless)
                   if e.kind == "claim_rejected"]
        assert "md_enforcement_missing_key" in reasons
