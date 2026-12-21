#!/usr/bin/env python3
"""ops-gw-restart-ledger.py — машиночитаемый учёт стартов/остановок шлюза с инициатором.

Зачем (t_92123fe9). Инцидент 15.12: перезапусков было минимум три, а учёт
(ops/state/restart-ledger.jsonl) показал только плановые активации — эпизод
19:55 (остановка systemd после истечения 420-секундного дренажа, живых работ —
четыре) не попал ни в один реестр: его никто не «запрашивал», остановка пришла
из systemd. Плановая активация пишет в restart-ledger сама; аварийный подъём,
дренажный стоп и ручная команда — нет. Этот генератор читает журнал systemd и
доводит учёт до полноты: СОБЫТИЕ уже произошло в журнале, его нужно только
объяснить и записать, никаких правок юнита шлюза.

Формат записи (JSONL, state/gw-restart-ledger.jsonl), по одной на событие:

  {"ts": "...", "event": "stop|start|exit|start-limit", "unit": "hermes-gateway",
   "initiator": "<кто/что>", "evidence": "<строка журнала>",
   "restart_counter": N|null, "journal_cursor": "...", "source": "journalctl:hermes-gateway"}

Инициаторы (стоп):
  planned-activation   — перед остановкой в журнале `code-activation-gate: запрос поставлен`
                         (плановая активация кода, окно 180 с);
  drain-timeout        — перед остановкой `kanban gate timeout ... after Ns` (окно 600 с):
                         дренаж истёк, systemd дожал остановкой;
  external-client-stop — SIGTERM «on client request» без признаков выше (ручная команда
                         или внешний вызывающий);
  crash                — `Main process exited` без предшествующей остановки (60 с).
Инициаторы (старт):
  systemd-autorestart        — перед стартом `Scheduled restart job`;
  emergency-unclaimed        — автозапуск, который code-activation-gate пометил
                               case=emergency («аварийный подъём/автозапуск без заявки»);
  manual-after-start-limit   — старт после `Start request repeated too quickly`
                               (кто-то сделал reset-failed/start вручную);
  planned-activation         — старт сразу после `запрос поставлен`;
  manual-or-unknown          — остальное.

Идемпотентность: курсор журнала в state/gw-restart-ledger.cursor — каждый тик
дочитывает журнал от последнего курсора и дописывает только новые события.
`--backfill-since "<journalctl --since>"` игнорирует курсор (разовая догрузка
прошлого); `--dry-run` печатает записи, ничего не пишет.

Запускается как ops-задание gw-restart-ledger (ops-run.py оборачивает: пульс,
failstreak, алерт по ненулевому коду). stdlib-only.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone, UTC
from pathlib import Path

OPS_ROOT = Path(__file__).resolve().parents[1]
STATE = OPS_ROOT / "state"
LEDGER = STATE / "gw-restart-ledger.jsonl"
CURSOR_FILE = STATE / "gw-restart-ledger.cursor"
UNIT = "hermes-gateway"

# Окна атрибуции (секунды): насколько далеко назад во журнале ищем признак инициатора.
WINDOW_ACTIVATION = 180
WINDOW_DRAIN = 600
WINDOW_CRASH_VS_STOP = 60
WINDOW_AUTORESTART = 60
WINDOW_EMERGENCY_AFTER_START = 30

RE_SIGTERM_CLIENT = re.compile(r"Sent signal SIGTERM to main process (\d+)")
RE_MAIN_EXITED = re.compile(r"Main process exited, code=(\S+), status=([^\s,]+)")
RE_SCHEDULED = re.compile(r"Scheduled restart job, restart counter is at (\d+)")
RE_STARTING = re.compile(r"^Starting Hermes Agent Gateway")
RE_STOPPED = re.compile(r"^Stopped Hermes Agent Gateway")
RE_GATE_TIMEOUT = re.compile(r"kanban gate timeout: .*after (\d+)s")
RE_GATE_REQUEST = re.compile(r"code-activation-gate: запрос поставлен (.*)")
RE_EMERGENCY = re.compile(r'"case":\s*"emergency"')
RE_START_LIMIT = re.compile(r"Start request repeated too quickly")


def _ts(micro: str) -> datetime:
    return datetime.fromtimestamp(int(micro) / 1_000_000, tz=UTC).astimezone()


def _as_text(v) -> str:
    """Строковид сообщения журнала; None и не-строки не должны рушить разбор."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    try:
        return str(v)
    except Exception:
        return ""


def read_journal(since=None, after_cursor=None):
    cmd = ["journalctl", "--user", "-u", UNIT, "-o", "json", "--no-pager"]
    if after_cursor:
        cmd += ["--after-cursor", after_cursor]
    if since:
        cmd += ["--since", since]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"journalctl rc={proc.returncode}: {proc.stderr.strip()[:200]}")
    entries = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


class Classifier:
    """Последние признаки инициаторов; события классифицируются по предшествующим."""

    def __init__(self):
        self.gate_timeout: tuple[datetime, str] | None = None
        self.gate_request: tuple[datetime, str] | None = None
        self.emergency: tuple[datetime, str] | None = None
        self.start_limit: datetime | None = None
        # После `Start request repeated too quickly` юнит в failed: следующий
        # старт возможен только вручную (reset-failed + start) — помечаем, пока
        # не появился успешный `Started`.
        self.start_limit_pending = False
        self.scheduled: tuple[datetime, int] | None = None
        self.last_stop: datetime | None = None

    def observe(self, ev: dict) -> None:
        msg, ts = _as_text(ev.get("msg")), ev.get("ts")
        if not msg:
            return
        if RE_GATE_TIMEOUT.search(msg):
            self.gate_timeout = (ts, msg)
        if m := RE_GATE_REQUEST.search(msg):
            self.gate_request = (ts, m.group(1).strip()[:200])
        if RE_EMERGENCY.search(msg):
            self.emergency = (ts, msg[:200])
        if RE_START_LIMIT.search(msg):
            self.start_limit = ts
            self.start_limit_pending = True
        if msg.startswith("Started Hermes Agent Gateway"):
            self.start_limit_pending = False
        if m := RE_SCHEDULED.search(msg):
            self.scheduled = (ts, int(m.group(1)))

    def fresh(self, mark, window, now):
        return mark is not None and (now - mark[0] if isinstance(mark, tuple) else now - mark) <= timedelta(seconds=window)

    def classify_stop(self, ev: dict) -> str:
        if self.fresh(self.gate_request, WINDOW_ACTIVATION, ev["ts"]):
            return "planned-activation"
        if self.fresh(self.gate_timeout, WINDOW_DRAIN, ev["ts"]):
            return "drain-timeout"
        return "external-client-stop"

    def classify_start(self, ev: dict) -> str:
        if self.fresh(self.scheduled, WINDOW_AUTORESTART, ev["ts"]):
            return "systemd-autorestart"
        if self.start_limit_pending:
            return "manual-after-start-limit"
        if self.fresh(self.gate_request, WINDOW_ACTIVATION, ev["ts"]):
            return "planned-activation"
        return "manual-or-unknown"


def build_records(entries, classifier: Classifier):
    """Одна запись на значимое событие; emergency дописывает уточнение к старту."""
    records = []
    pending_start: dict | None = None

    def emit(ev, event, initiator, counter=None):
        rec = {
            "ts": ev["ts"].isoformat(timespec="seconds"),
            "event": event,
            "unit": UNIT,
            "initiator": initiator,
            "evidence": ev["msg"][:300],
            "restart_counter": counter,
            "journal_cursor": ev["cursor"],
            "source": f"journalctl:{UNIT}",
        }
        records.append(rec)
        return rec

    for ev in entries:
        msg = _as_text(ev.get("msg"))
        if not msg:
            continue
        classifier.observe(ev)

        if RE_SIGTERM_CLIENT.search(msg) and "main process" in msg:
            classifier.last_stop = ev["ts"]
            emit(ev, "stop", classifier.classify_stop(ev))
        elif RE_MAIN_EXITED.search(msg):
            if classifier.last_stop and ev["ts"] - classifier.last_stop <= timedelta(seconds=WINDOW_CRASH_VS_STOP):
                continue  # штатное завершение уже остановленного — не краш
            emit(ev, "exit", "crash")
        elif RE_START_LIMIT.search(msg):
            emit(ev, "start-limit", "start-limit-reached")
        elif RE_STARTING.search(msg):
            counter = classifier.scheduled[1] if classifier.fresh(classifier.scheduled, WINDOW_AUTORESTART, ev["ts"]) else None
            pending_start = emit(ev, "start", classifier.classify_start(ev), counter)
        elif RE_EMERGENCY.search(msg) and pending_start and pending_start["initiator"] in ("systemd-autorestart", "manual-or-unknown") and ev["ts"] - pending_start_dt(pending_start) <= timedelta(seconds=WINDOW_EMERGENCY_AFTER_START):
            pending_start["initiator"] = "emergency-unclaimed"
            pending_start["evidence"] += " || " + msg[:200]
            pending_start = None
        elif RE_STOPPED.search(msg):
            pass  # факт остановки уже записан по SIGTERM/exit
    return records


def pending_start_dt(rec):
    return datetime.fromisoformat(rec["ts"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backfill-since", help="разовая догрузка журнала с этой метки (формат journalctl --since)")
    ap.add_argument("--dry-run", action="store_true", help="печатать записи, не писать ledger/курсор")
    args = ap.parse_args()

    after_cursor = None
    since = args.backfill_since
    if not since and CURSOR_FILE.exists():
        after_cursor = CURSOR_FILE.read_text(encoding="utf-8").strip() or None
    if not since and not after_cursor:
        since = "today"  # первый прогон без курсора: не переписываем всю историю

    entries = []
    for e in read_journal(since=since, after_cursor=after_cursor):
        try:
            entries.append({
                "ts": _ts(e["__REALTIME_TIMESTAMP"]),
                "msg": e.get("MESSAGE", ""),
                "cursor": e.get("__CURSOR", ""),
            })
        except (KeyError, ValueError):
            continue

    records = build_records(entries, Classifier())

    if args.dry_run:
        for r in records:
            print(json.dumps(r, ensure_ascii=False))
        print(f"# dry-run: событий={len(records)} из записей журнала={len(entries)}")
        return 0

    STATE.mkdir(parents=True, exist_ok=True)
    if records:
        with LEDGER.open("a", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    if entries and entries[-1]["cursor"]:
        CURSOR_FILE.write_text(entries[-1]["cursor"], encoding="utf-8")
    print(f"событий записано={len(records)} (журнал: {len(entries)} записей, ledger={LEDGER.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
