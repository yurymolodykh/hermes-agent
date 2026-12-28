"""Speed journal: fail-open writing, rotation, and the turn_usage call site."""

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS

import pytest


def _fresh(monkeypatch, tmp_path, env=None):
    for key, val in (env or {}).items():
        monkeypatch.setenv(key, str(val))
    import agent.call_speed_log as csl

    csl._close_fd()
    csl._pending = None
    return importlib.reload(csl)


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_log_call_writes_numbers_only(monkeypatch, tmp_path):
    journal = tmp_path / "speed.jsonl"
    csl = _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": journal,
                                         "HERMES_CALL_SPEED_SAMPLE": "1"})
    csl.log_call(session_id="s-1", iteration=3, out_tokens=120, latency_s=2.5,
                 ctx_tokens=40000, model="m", provider="p", task_id="t_none")
    rows = _lines(journal)
    assert len(rows) == 1
    row = rows[0]
    for key in ("ts", "session_id", "iteration", "out_tokens", "latency_s", "ctx_tokens"):
        assert key in row
    assert row["out_tokens"] == 120 and row["ctx_tokens"] == 40000
    assert row["iteration"] == 3 and row["latency_s"] == 2.5
    assert set(row) <= {"ts", "session_id", "iteration", "out_tokens", "latency_s",
                        "ctx_tokens", "cache_read", "model", "provider", "task_id", "run_age_s",
                        "calls", "iter_from", "iter_to"}


def test_log_call_never_raises_when_path_unwritable(monkeypatch, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    csl = _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": blocker / "speed.jsonl"})
    csl.log_call(session_id="s", iteration=1, out_tokens=1, latency_s=1.0, ctx_tokens=1)


def test_rotation_rolls_generation_and_keeps_two(monkeypatch, tmp_path):
    journal = tmp_path / "speed.jsonl"
    csl = _fresh(monkeypatch, tmp_path, {
        "HERMES_CALL_SPEED_LOG": journal,
        "HERMES_CALL_SPEED_SAMPLE": "1",
        "HERMES_CALL_SPEED_MAX_BYTES": "2000",
        "HERMES_CALL_SPEED_KEEP": "2",
    })
    log = csl._journal_path()
    for i in range(200):
        csl.log_call(session_id="s", iteration=i, out_tokens=i, latency_s=0.1, ctx_tokens=100)
        csl.rotate_if_needed(log)  # force the same code path, no size guessing
        if len(list(tmp_path.glob("speed.jsonl.*.gz"))) >= 3:
            break
    gens = sorted(tmp_path.glob("speed.jsonl.*.gz"))
    assert gens, "no generation produced"
    assert len(gens) <= 2, gens
    assert journal.stat().st_size < 2000
    # The surviving generations are the newest two, still readable.
    import gzip

    newest = max(gens)
    assert gzip.open(newest, "rb").read()


def test_turn_usage_records_one_line_per_call(monkeypatch, tmp_path):
    journal = tmp_path / "speed.jsonl"
    _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": journal,
                                   "HERMES_CALL_SPEED_SAMPLE": "1"})
    import agent.turn_usage as tu

    tu = importlib.reload(tu)
    # conversation_loop import is heavy and does repo bootstrap I/O; the journal
    # path under test only needs its rearm decision stubbed.
    tu._loop_mod = lambda: NS(_should_rearm_compression_budget=lambda *a, **k: False)

    class Compressor:
        context_length = 200000

        def update_from_response(self, usage):
            pass

    agent = NS(context_compressor=Compressor(), provider="openai-compat", api_mode="chat_completions",
               model="offline", base_url="", client=None, session_id="offline-1",
               _session_db=None, quiet_mode=True, verbose_logging=False, log_prefix="",
               session_api_calls=0)
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens",
                "cache_read_tokens", "cache_write_tokens", "reasoning_tokens", "estimated_cost_usd"):
        setattr(agent, "session_" + key, 0)
    tu.estimate_usage_cost = lambda *a, **k: NS(amount_usd=None, status="unknown", source="offline")
    usage = NS(prompt_tokens=5000, completion_tokens=42, total_tokens=5042,
               prompt_tokens_details=None, completion_tokens_details=None)
    tu.record_response_usage(agent, NS(usage=usage), messages=[{"role": "user", "content": "hi"}],
                             api_call_count=1, api_duration=1.5, compression_attempts=0,
                             max_compression_attempts=3)
    # A response without usage is still an observed call: out_tokens 0, latency kept.
    tu.record_response_usage(agent, NS(usage=None), messages=[],
                             api_call_count=2, api_duration=0.7, compression_attempts=0,
                             max_compression_attempts=3)
    rows = _lines(journal)
    assert len(rows) == 2
    assert rows[0]["iteration"] == 1 and rows[0]["out_tokens"] == 42
    assert rows[0]["ctx_tokens"] == 5000 and rows[0]["latency_s"] == 1.5
    assert rows[1]["iteration"] == 2 and rows[1]["out_tokens"] == 0
    assert rows[1]["latency_s"] == 0.7


def test_50_calls_fold_into_sampled_rows_under_10_percent(monkeypatch, tmp_path):
    """t_e4effed2: 50 вызовов укладываются в ≤10 % объёма прежней построчной записи."""
    journal = tmp_path / "speed.jsonl"
    csl = _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": journal,
                                         "HERMES_CALL_SPEED_SAMPLE": "1"})
    for i in range(1, 51):
        csl.log_call(session_id="s-1", iteration=i, out_tokens=100 + i, latency_s=1.0,
                     ctx_tokens=40000, model="m", provider="p", task_id="t_x",
                     cache_read_tokens=30000)
    # baseline: per-call rows from the old code path (sample=1 writes every call)
    baseline = journal.stat().st_size
    assert baseline > 0
    journal.unlink()
    csl = _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": journal,
                                         "HERMES_CALL_SPEED_SAMPLE": "20"})
    for i in range(1, 51):
        csl.log_call(session_id="s-1", iteration=i, out_tokens=100 + i, latency_s=1.0,
                     ctx_tokens=40000, model="m", provider="p", task_id="t_x",
                     cache_read_tokens=30000)
    csl.flush_pending()
    after = journal.stat().st_size
    rows = _lines(journal)
    assert len(rows) == 3  # 50 // 20 = 2 полных блока + хвост 10
    assert sum(r["calls"] for r in rows) == 50
    assert sum(r["out_tokens"] for r in rows) == sum(100 + i for i in range(1, 51))
    assert after <= baseline * 0.10, (after, baseline)
    assert rows[0]["calls"] == 20 and rows[0]["iter_from"] == 1 and rows[0]["iter_to"] == 20
    assert rows[-1]["calls"] == 10 and rows[-1]["iter_to"] == 50


def test_pending_block_flushes_on_session_switch(monkeypatch, tmp_path):
    journal = tmp_path / "speed.jsonl"
    csl = _fresh(monkeypatch, tmp_path, {"HERMES_CALL_SPEED_LOG": journal})
    csl.log_call(session_id="s-1", iteration=1, out_tokens=5, latency_s=0.5, ctx_tokens=10)
    assert not journal.exists()
    csl.log_call(session_id="s-2", iteration=1, out_tokens=7, latency_s=0.5, ctx_tokens=10)
    rows = _lines(journal)
    assert len(rows) == 1 and rows[0]["session_id"] == "s-1" and rows[0]["calls"] == 1
