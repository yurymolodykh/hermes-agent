"""Дверь активации кода: режим --check-start на путях СТАРТА юнита (не только reload).

Инcident t_a194aa9d: дверь согласования стояла только в ExecReload; start/restart/SIGUSR1
её минуют. Здесь новый режим --check-start (ExecStartPre) с двумя различимыми случаями:
  * плановый вход (свежая заявка)                      -> разрешён, заявка потреблена;
  * плановый вход без заявки (--require-claim)          -> отказ rc=9;
  * аварийный подъём / автозапуск (без --require-claim) -> разрешён rc=0 И СЛЕД в ledger.

Все три теста ПАДАЮТ на текущем гейте: он не знает флаг --check-start (argparse error).

След обязателен: на случай аварийного подъёма в code-activation-ledger.jsonl пишется
запись c claimed=false и пометкой «без заявки».
"""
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
def ledger(tmp_path) -> Path:
    return tmp_path / "code-activation-ledger.jsonl"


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


def read_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------- ПЛАНОВЫЙ ВХОД ----------

def test_check_start_planned_without_claim_refuses(gate, tmp_path, ledger, capsys):
    """Плановый вход без заявки -> отказ rc=9 и след в ledger. ПАДАЕТ на текущем гейте."""
    rc = gate.main(["--check-start", "--require-claim"])
    assert rc == gate.EXIT_REFUSED, "плановый вход без заявки обязан отказывать (rc=9)"
    err = capsys.readouterr().err
    assert "ОТКАЗ" in err
    recs = read_ledger(ledger)
    assert len(recs) == 1, "отказ планового входа тоже оставляет след"
    assert recs[0]["mode"] == "check-start"
    assert recs[0]["claimed"] is False


def test_check_start_planned_with_claim_allowed(gate, tmp_path, ledger):
    """Плановый вход со свежей заявкой -> разрешён rc=0, заявка потреблена, след claimed."""
    req = write_request(tmp_path, reason="owner-activation: aaa->bbb")
    rc = gate.main(["--check-start", "--require-claim"])
    assert rc == 0, "плановый вход со свежей заявкой обязан разрешить старт"
    assert not req.exists(), "заявка потреблена после планового входа"
    recs = read_ledger(ledger)
    claimed = [r for r in recs if r.get("mode") == "check-start"]
    assert any(r["claimed"] is True for r in claimed), "в ledger след планового входа claimed=true"


# ---------- АВАРИЙНЫЙ ПОДЪЁМ ----------

def test_check_start_emergency_without_claim_allows_and_traces(gate, tmp_path, ledger, capsys):
    """Аварийный подъём без заявки -> разрешён rc=0 И след «без заявки» в ledger."""
    rc = gate.main(["--check-start"])  # без --require-claim: ExecStartPre живого юнита
    assert rc == 0, "аварийный подъём/автозапуск НЕ должен блокироваться (rc=0)"
    recs = read_ledger(ledger)
    em = [r for r in recs if r.get("mode") == "check-start" and r.get("case") == "emergency"]
    assert len(em) == 1, "аварийный подъём обязан оставить след в ledger"
    assert em[0]["claimed"] is False
    assert "без заявки" in em[0].get("comment", "")
    err = capsys.readouterr().err
    assert "без заявки" in err or "подъём БЕЗ заявки" in err


def test_check_start_emergency_never_runs_systemd_run(gate, tmp_path, ledger, monkeypatch):
    """--check-start никогда не вызывает systemd-run: не ставит окно/дренаж само."""
    seen = []
    class Done:
        returncode = 0
        stdout = ""
        stderr = ""
    def fake_run(cmd, *a, **kw):
        seen.append(list(cmd))
        return Done()
    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = gate.main(["--check-start"])
    assert rc == 0
    assert seen == [], "--check-start аварийного подъёма не должен звать systemd-run"
