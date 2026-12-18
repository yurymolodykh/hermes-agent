"""``body_path`` — long card/comment bodies passed by file reference (t_3397fc12).

The output-token budget is why this exists: an inline ``body`` is re-generated token by
token as a JSON string, while the same text usually already exists on disk. These tests
pin the contract: file contents land in the board row, inline still wins, and every
unusable path is a structured rejection rather than a silently empty body.
"""
import json
import os
import sqlite3

import pytest

import tools.kanban_tools as kt


@pytest.fixture
def create_card(tmp_path, monkeypatch):
    """Isolated board; returns ``create_card(**args) -> task_id``."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban.db"))
    # The worker-ownership gate is orthogonal to argument handling under test.
    monkeypatch.setattr(kt, "_reject_delegated_child_mutation", lambda *a, **k: None)
    import agent.delegation_context as dc
    monkeypatch.setattr(dc, "kanban_path_is_fenced", lambda path: False)

    def _create(**extra):
        args = {"title": "body_path probe", "assignee": "03-software-engineer"}
        args.update(extra)
        return json.loads(kt._handle_create(args))["task_id"]

    return _create


def test_comment_body_path_reads_file(tmp_path, create_card):
    tid = create_card()
    body = tmp_path / "comment.md"
    body.write_text("# Заголовок\n\n- пункт один\n", encoding="utf-8")
    res = json.loads(kt._handle_comment({"task_id": tid, "body_path": str(body)}))
    assert res["ok"] is True
    # The board trims trailing whitespace off comments; the text itself must survive.
    assert _comment(res["comment_id"])["body"].strip() == "# Заголовок\n\n- пункт один"


def test_create_body_path_reads_file(tmp_path, create_card):
    body = tmp_path / "card.md"
    body.write_text("## Цель\n\nПолное ТЗ карточки.\n", encoding="utf-8")
    tid = create_card(body_path=str(body))
    assert _task(tid)["body"] == "## Цель\n\nПолное ТЗ карточки.\n"


def test_inline_body_wins_over_path(tmp_path, create_card):
    tid = create_card()
    body = tmp_path / "comment.md"
    body.write_text("from file\n", encoding="utf-8")
    res = json.loads(kt._handle_comment(
        {"task_id": tid, "body": "inline", "body_path": str(body)}))
    assert _comment(res["comment_id"])["body"] == "inline"


@pytest.mark.parametrize("path,expected", [
    ("relative/body.md", "absolute path"),
    ("/nonexistent/body.md", "does not exist"),
])
def test_bad_body_path_is_rejected(create_card, path, expected):
    tid = create_card()
    res = json.loads(kt._handle_comment({"task_id": tid, "body_path": path}))
    assert expected in res["error"]


def test_directory_and_empty_file_are_rejected(tmp_path, create_card):
    tid = create_card()
    assert "not a regular file" in json.loads(
        kt._handle_comment({"task_id": tid, "body_path": str(tmp_path)}))["error"]
    empty = tmp_path / "empty.md"
    empty.write_text("   \n", encoding="utf-8")
    assert "empty" in json.loads(
        kt._handle_comment({"task_id": tid, "body_path": str(empty)}))["error"]


def test_neither_body_nor_path_is_rejected(create_card):
    tid = create_card()
    assert "body or body_path is required" in json.loads(
        kt._handle_comment({"task_id": tid}))["error"]


def test_oversized_body_path_is_rejected(tmp_path, create_card, monkeypatch):
    tid = create_card()
    monkeypatch.setattr(kt, "BODY_PATH_MAX_BYTES", 16)
    body = tmp_path / "big.md"
    body.write_text("x" * 64, encoding="utf-8")
    assert "larger than 16 bytes" in json.loads(
        kt._handle_comment({"task_id": tid, "body_path": str(body)}))["error"]


def _row(sql, key):
    con = sqlite3.connect(os.environ["HERMES_KANBAN_DB"])
    con.row_factory = sqlite3.Row
    try:
        return dict(con.execute(sql, (key,)).fetchone())
    finally:
        con.close()


def _task(tid):
    return _row("select * from tasks where id=?", tid)


def _comment(cid):
    return _row("select * from task_comments where id=?", cid)
