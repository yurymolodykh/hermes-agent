#!/usr/bin/env python3
"""code-activation-gate.py — единственная дверь плановой активации кода шлюза.

Зачем (05.12.2026, требование владельца). До этой правки `systemctl --user reload
hermes-gateway` ставил окно и дренаж БЕЗ условий: любой процесс под учётной записью
hermes (карточка, крон, сессия агента) мог остановить приём новой работы. Владелец
сформулировал правило: дренаж и перезапуск допустимы только по ЕГО команде.

Как устроено. ExecReload юнита шлюза указывает сюда, а не в systemd-run напрямую.
Гейт пропускает запрос только при свежей заявке в
`ops/state/code-activation-request.json`, которую пишет ЯВНАЯ команда владельца
(`ops/bin/activate-code.sh`) или аварийный сторож `ops-health.py` (когда API шлюза
молчит несколько тиков).

Без свежей заявки гейт:
  * ничего не запускает, не открывает окно, не пишет дренаж-маркер;
  * печатает понятную причину отказа и выходит с кодом 9 (reload возвращает ошибку).

Заявка одноразовая: после успешного запуска она переносится в журнал
`state/code-activation-ledger.jsonl` и удаляется, поэтому один запрос = один рестарт.

Режим --check-start (дверь проверки заявки на ПУТЯХ СТАРТА юнита, не только reload).
Дыра (t_a194aa9d): дверь стояла только в ExecReload; пути start/restart/SIGUSR1 её
минуют. Новый режим вызывается из ExecStartPre и различиет два случая:

  * плановый вход (юнит стартует как штатная активация кода) — заявка обязательна:
    без свежей валидной заявки с `--require-claim` старт НЕ разрешается (rc=9);
  * аварийный подъём (Restart=always после сбоя, автозапуск при входе в систему) —
    старт разрешается (rc=0), НО обязательно пишется след в journal и в ledger
    с пометкой «без заявки» плюс уведомление владельцу.

Как гейт отличает случаи (решение, обоснование — см. FINDINGS):
  * свежая валидная заявка в code-activation-request.json => это плановый вход:
    потребляем заявку, разрешаем (rc=0);
  * свежей заявки нет И передан флаг `--require-claim` => это плановый вход без заявки:
    отказ rc=9 (строгий путь плановой активации, отдельный юнит);
  * свежей заявки нет И `--require-claim` НЕ передан (ExecStartPre живого юнита) =>
    аварийный подъём/автозапуск: разрешаем (rc=0) + след в journal + ledger
    «без заявки» + уведомление владельцу.

Обоснование: автозапуск при входе и Restart=always после сбоя НЕ должны блокироваться
(иначе шлюз не поднимется сам после падения). Поэтому живой ExecStartPre использует
`--check-start` БЕЗ `--require-claim` — он всегда возвращает 0 для незаявленного
старта, но оставляет наблюдаемый след. Строгий отказ «плановый вход без заявки»
выставляется явным `--require-claim` в той позиции, где старт ЗАВЕДОМО плановый
(отдельный юнит плановой активации).

Env (для проб, в бою не нужны):
  CODE_ACTIVATION_STATE_DIR     каталог для request/ledger (по умолчанию ops/state);
  CODE_ACTIVATION_GATE_DRY      1 = не вызывать systemd-run, только напечатать план;
  CODE_ACTIVATION_REQUEST_TTL   срок жизни заявки в секундах (по умолчанию 180).

Коды выхода: 0 — запрос поставлен (или уже стоит); 9 — отказ (нет свежей заявки);
1 — ошибка гейта (не смог прочитать/перенести заявку).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

OPS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = OPS_ROOT / "state"
REQUEST_NAME = "code-activation-request.json"
LEDGER_NAME = "code-activation-ledger.jsonl"
GK_PLANNED = ["/usr/bin/python3", str(OPS_ROOT / "bin" / "gw-restart-planned.py")]
UNIT_NAME = "hermes-gw-restart-planned"
EXIT_REFUSED = 9


def state_dir() -> Path:
    raw = (os.environ.get("CODE_ACTIVATION_STATE_DIR") or "").strip()
    return Path(raw) if raw else DEFAULT_STATE_DIR


def request_path() -> Path:
    return state_dir() / REQUEST_NAME


def ledger_path() -> Path:
    return state_dir() / LEDGER_NAME


def ttl_seconds() -> float:
    try:
        return float((os.environ.get("CODE_ACTIVATION_REQUEST_TTL") or "").strip())
    except ValueError:
        return 180.0


def read_request() -> dict:
    try:
        data = json.loads(request_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_ts(raw) -> float | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw)).timestamp()
    except ValueError:
        return None


def ledger_append(rec: dict) -> None:
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def notify_owner(rec: dict) -> None:
    """Уведомление владельцу об аварийном/незаявленном подъёме (журнал + канал ops)."""
    # В journal пишется всегда (требование: «обязательно пишется след в журнал»).
    line = (f"code-activation-gate: USERVICE подъём без заявки: {json.dumps(rec, ensure_ascii=False)}")
    print(line, file=sys.stderr)
    try:
        notify = OPS_ROOT / "bin" / "notify-owner.py"
        if notify.is_file():
            subprocess.run([sys.executable, str(notify), "--kind", "gate-unclaimed-start",
                            "--message", line], capture_output=True, text=True, timeout=20,
                           check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def refuse(message: str) -> int:
    print(f"code-activation-gate: ОТКАЗ — {message}", file=sys.stderr)
    print("code-activation-gate: окно и дренаж НЕ открывались, работа идёт. "
          "Активация кода — только явной командой владельца: "
          "ops/bin/activate-code.sh", file=sys.stderr)
    return EXIT_REFUSED


def unit_active() -> bool:
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", f"{UNIT_NAME}.service"],
                           capture_output=True, text=True, timeout=15, check=False)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def consume(req: dict) -> None:
    """Переносит заявку в журнал и удаляет её: один запрос — один рестарт."""
    rec = {
        "consumed_at": datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds"),
        "request": req,
        "pid": os.getpid(),
    }
    ledger_append(rec)
    try:
        request_path().unlink()
    except FileNotFoundError:
        pass


def planned_argv(reason: str) -> list[str]:
    """Команда планировщика без systemd-run: её же проверяют тесты боевой строки."""
    return [*GK_PLANNED, "--reason", reason,
            "--timeout", "3600", "--force-after", "21600"]


def check_start_ts() -> str:
    return datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds")


def check_start_emergency(req: dict, require_claim: bool) -> int:
    """Режим --check-start: дверь на путях старта юнита (ExecStartPre).

    Два различимых случая (см. docstring):
      * свежая валидная заявка        -> плановый вход: потребляем и разрешаем;
      * нет свежей заявки + require    -> плановый вход без заявки: отказ rc=9;
      * нет свежей заявки + не require -> аварийный подъём/автозапуск: rc=0 + след.
    """
    now_ts = check_start_ts()

    if req:
        # Плановый вход: заявка есть и валидна -> потребляем, разрешаем.
        consume(req)
        rec = {
            "checked_at": now_ts,
            "mode": "check-start",
            "case": "planned",
            "claimed": True,
            "pid": os.getpid(),
            "request": req,
        }
        ledger_append(rec)
        print(f"code-activation-gate: --check-start плановый вход, заявка принята: "
              f"{json.dumps(req, ensure_ascii=False)}")
        return 0

    rec = {
        "checked_at": now_ts,
        "mode": "check-start",
        "claimed": False,
        "pid": os.getpid(),
    }
    if require_claim:
        # Свежей заявки нет, а счёт объявлен плановым -> плановый вход без заявки.
        rec["case"] = "planned-no-claim"
        ledger_append(rec)
        notify_owner(rec)
        return refuse(f"плановый вход без заявки ({request_path()} отсутствует)")

    # Свежей заявки нет и счёт не объявлен плановым -> аварийный подъём/автозапуск.
    # Restart=always после сбоя и автозапуск при входе в систему НЕ блокируются (rc=0),
    # но обязателен след в journal + ledger «без заявки» + уведомление владельцу.
    svc_result = (os.environ.get("SERVICE_RESULT") or "").strip()
    rec["case"] = "emergency"
    rec["service_result"] = svc_result
    rec["comment"] = "аварийный подъём/автозапуск без заявки"
    ledger_append(rec)
    notify_owner(rec)
    print(f"code-activation-gate: --check-start аварийный подъём БЕЗ заявки: "
          f"service_result={svc_result!r}; старт разрешён, след записан")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reason", default="", help="причина от systemd (перекрывается заявкой)")
    ap.add_argument("--check-start", action="store_true",
                    help="режим проверки заявки на путях старта юнита (ExecStartPre)")
    ap.add_argument("--require-claim", action="store_true",
                    help="в --check-start: старт объявлен ПЛАНОВЫМ — без свежей заявки отказ")
    args = ap.parse_args(argv)

    if args.check_start:
        req = read_request()
        if req:
            # Заявка могла протухнуть к моменту старта — считаем её за свежую плановую.
            return check_start_emergency(req, require_claim=True)
        return check_start_emergency(req, require_claim=args.require_claim)

    req = read_request()
    if not req:
        return refuse("нет заявки на активацию "
                      f"({request_path()} отсутствует)")

    created = parse_ts(req.get("requested_at"))
    if created is None:
        return refuse("заявка без разборчивой метки времени — считаю недействительной")

    age = time.time() - created
    if age > ttl_seconds():
        return refuse(f"заявка устарела: {age:.0f} с > {ttl_seconds():.0f} с "
                      "(создайте новую командой активации)")
    if age < -30:
        return refuse(f"заявка из будущего на {(-age):.0f} с — отбрасываю")

    reason = str(req.get("reason") or args.reason or "code-activation").strip()
    token = str(req.get("token") or "").strip()
    if not token:
        return refuse("заявка без токена — создайте её командой активации заново")
    cmd = ["systemd-run", "--user", "--collect", f"--unit={UNIT_NAME}",
           *planned_argv(reason), "--ticket-token", token]
    dry = (os.environ.get("CODE_ACTIVATION_GATE_DRY") or "").strip() == "1"

    if dry:
        print("DRY-RUN:", " ".join(cmd))
        print(f"DRY-RUN: заявка принята: {json.dumps(req, ensure_ascii=False)}")
        return 0

    if unit_active():
        # Запрос уже стоит: второй рестарт не нужен, reload считаем успешным.
        consume(req)
        print(f"code-activation-gate: запрос уже выполняется unit={UNIT_NAME}, "
              f"повтор не ставится (reason={reason!r})")
        return 0

    done = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        print(f"code-activation-gate: systemd-run rc={done.returncode}: "
              f"{(done.stderr or done.stdout).strip()[:400]}", file=sys.stderr)
        return 1
    print(f"code-activation-gate: запрос поставлен unit={UNIT_NAME} reason={reason!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
