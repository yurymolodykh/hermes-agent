"""Дверь активации кода: оригинальный набор (reload-путь), прогнан против ПАТЧЕННОГО гейта."""
from __future__ import annotations

import importlib.util
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent / "ops" / "bin" / "code-activation-gate.py"
MSK = timezone(timedelta(hours=3))


@pytest.fixture()
def gate(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("code_activation_gate", BIN)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    monkeypatch.setenv("CODE_ACTIVATION_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("CODE_ACTIVATION_GATE_DRY", raising=False)
    return module


@pytest.fixture()
def calls(monkeypatch):
    seen: list[list[str]] = []

    class Done:
        returncode = 0
        stdout = "Running as unit: hermes-gw-restart-planned.service"
        stderr = ""

    def fake_run(cmd, *a, **kw):
        seen.append(list(cmd))
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def write_request(tmp_path: Path, *, age_seconds: float = 5, reason: str = "owner-activation",
                  token: str = "t" * 32) -> Path:
    path = tmp_path / "code-activation-request.json"
    ts = datetime.now(MSK) - timedelta(seconds=age_seconds)
    path.write_text(json.dumps({
        "requested_at": ts.isoformat(timespec="seconds"),
        "reason": reason,
        "by": "probe",
        "pid": 1,
        "token": token,
    }), encoding="utf-8")
    return path


def test_no_request_refuses_and_runs_nothing(gate, calls, tmp_path, capsys):
    rc = gate.main([])
    assert rc == gate.EXIT_REFUSED
    assert calls == [], "без заявки systemd-run вызываться не должен"
    err = capsys.readouterr().err
    assert "ОТКАЗ" in err
    assert "activate-code.sh" in err


def test_fresh_request_places_exactly_one_planned_restart(gate, calls, tmp_path):
    req = write_request(tmp_path, reason="owner-activation: aaa->bbb")
    rc = gate.main([])
    assert rc == 0
    planned = [c for c in calls if c[:1] == ["systemd-run"]]
    assert len(planned) == 1, "один запрос — один рестарт"
    cmd = planned[0]
    assert cmd[0] == "systemd-run"
    assert "--unit=hermes-gw-restart-planned" in cmd
    assert "gw-restart-planned.py" in " ".join(cmd)
    assert "owner-activation: aaa->bbb" in cmd
    assert "--ticket-token" in cmd
    assert cmd[cmd.index("--ticket-token") + 1] == "t" * 32
    assert req.exists(), "гасит заявку исполнитель (после проверки токена), не дверь"


def test_request_without_token_refuses(gate, calls, tmp_path):
    write_request(tmp_path, token="")
    rc = gate.main([])
    assert rc == gate.EXIT_REFUSED
    assert calls == [], "заявка без токена не даёт права на рестарт"


def test_stale_request_refuses(gate, calls, tmp_path):
    write_request(tmp_path, age_seconds=10_000)
    rc = gate.main([])
    assert rc == gate.EXIT_REFUSED
    assert calls == []


def test_dry_run_does_not_consume_or_run(gate, calls, tmp_path, monkeypatch):
    monkeypatch.setenv("CODE_ACTIVATION_GATE_DRY", "1")
    req = write_request(tmp_path)
    rc = gate.main([])
    assert rc == 0
    assert calls == []
    assert req.exists(), "сухой прогон не должен гасить заявку"
