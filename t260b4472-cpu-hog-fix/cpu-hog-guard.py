#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cpu-hog-guard.py — сторож ядра: находит процесс, жгущий одно ядро ≥30 мин.

Правила (общие с ops/README.md и opslib.py):
  * порог по умолчанию — 90% ОДНОГО ядра в течение 30 мин (1800 с);
  * как меряем (НЕ мгновенный %CPU): читаем `utime+stime` из /proc через окно
    sample_seconds и делим на длину окна; 1.0 = одно ядро целиком;
  * порог БЕРНУТ: процесс должен держать этот расход ПОДРЯД не короче
    min_burn; непрерывность за счёт истории (first/last): между соседними
    прогонами сторож молчит 5 мин, и при каждом такте непрерывное горение
    протягивается;
  * правила снятия: убиваем ТОЛЬКО сирот (cwd удалён, скрипт из
    cache/scratch под systemd --user, нет живого владельца). Живой управляемый
    (воркер карточки, известная служба, cgroup живого .service) НЕ трогаем —
    только уведомляем;
  * для «живых управляемых» (явно перечисленные cgroup/юниты в manageable,
    включая hermes-gateway.service) действует ОТДЕЛЬНЫЙ, более высокий порог
    managed_cpu_percent: процесс шлюза Hermes мультиплексирует много сессий и
    в норме держит 1–2+ ядра (замер 17.12.2026: медиана 1.23, до 3.39 ядра),
    поэтому порог 90% одного ядра для него — ложная тревога, а не хог.
    ИСКЛЮЧЕНИЙ из снятия это не меняет: управляемый всё равно не снимается;
    managed_cpu_percent лишь поднимает УВЕДОМЛЕНИЕ о «CPU-хог» до уровня,
    выше нормального конверта эксплуатации.

Боевой прогон: ops-job@cpu-hog-guard.service (таймер 5 мин). Пульс —
state/cpu-hog-guard.pulse.json, журнал — state/cpu-hog-guard.jsonl.
Для приёмочного теста есть test_cpu_hog_guard.py (герметичный, порог 1 с).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time

BIN_DIR = os.path.dirname(os.path.abspath(__file__))
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import opslib  # noqa: E402

from pathlib import Path  # noqa: E402

JOB = "cpu-hog-guard"
CONFIG_PATH = opslib.OPS_ROOT / "etc" / "cpu-hog-guard.yaml"

# Пределы по умолчанию (переопределяются конфигом/аргументами/окружением).
DEFAULT_CPU_PERCENT = 90.0
DEFAULT_MANAGED_CPU_PERCENT = 200.0   # живые управляемые (шлюз Hermes и др.)
DEFAULT_MIN_BURN = 1800          # 30 мин
DEFAULT_SAMPLE_SECONDS = 2.0
DEFAULT_SIGNAL_INTERVAL = 1800    # 30 мин
KILL_GRACE_AFTER_TERM = 30.0      # 30 с между SIGTERM и SIGKILL

# Алерт — единая точка доставки, как у orphan-watch.
ALERT = Path(BIN_DIR) / "ops-alert.py"


# ---------------------------------------------------------------- чтение

class GuardConfig:
    def __init__(self, raw: dict):
        self.cpu_percent = float(raw.get("cpu_percent", DEFAULT_CPU_PERCENT))
        self.managed_cpu_percent = float(
            raw.get("managed_cpu_percent", DEFAULT_MANAGED_CPU_PERCENT))
        self.min_burn = float(raw.get("min_burn_seconds", DEFAULT_MIN_BURN))
        self.sample_seconds = float(raw.get("sample_seconds", DEFAULT_SAMPLE_SECONDS))
        self.signal_interval = float(raw.get("min_signal_interval_seconds",
                                            DEFAULT_SIGNAL_INTERVAL))
        m = raw.get("manageable") or {}
        self.cgroup_patterns = list(m.get("cgroup_patterns") or [])
        self.unit_patterns = list(m.get("unit_patterns") or [])
        self.cmdline_patterns = list(m.get("cmdline_patterns") or [])
        o = raw.get("orphan") or {}
        self.treat_deleted_cwd = bool(o.get("treat_deleted_cwd", True))
        self.treat_scratch_under_systemd = bool(o.get("treat_scratch_under_systemd", True))
        self.treat_no_live_owner = bool(o.get("treat_no_live_owner", True))
        base = raw.get("log_path", "state/cpu-hog-guard.jsonl")
        self.log_path = opslib.OPS_ROOT / base
        hist = raw.get("history_path", "state/cpu-hog-guard.history.json")
        self.history_path = opslib.OPS_ROOT / hist

    @classmethod
    def load(cls, path: Path | None = None) -> "GuardConfig":
        path = path or CONFIG_PATH
        raw: dict = {}
        if path.is_file():
            try:
                import yaml  # noqa: PLC0415
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except Exception as exc:  # noqa: BLE001
                print(f"{JOB}: не смог прочитать конфиг {path}: {exc}",
                      file=sys.stderr)
                raw = {}
        return cls(raw)


# ------------------------------------------------------- /proc-пробы

def read_ticks(pid: int) -> float:
    """Суммарное CPU-время (utime+stime) процесса в СЕКУНДАХ по /proc."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return 0.0
    # cmdline в скобках может содержать пробелы — ищем последнюю закрывающую.
    rp = data.rfind(b")")
    if rp < 0:
        return 0.0
    fields = data[rp + 1:].split()
    # после ')' поля сдвинуты: fields[0]=state(3), fields[1]=ppid(4),
    # fields[11]=utime(14), fields[12]=stime(15).
    try:
        hz = float(os.sysconf(os.sysconf_names["SC_CLK_TCK"]))  # обычно 100
    except (KeyError, OSError, ValueError):
        hz = 100.0
    return (float(fields[11]) + float(fields[12])) / hz


def proc_cwd(pid: int) -> str:
    """Возвращает путь cwd или '' если оно недоступно/удалено."""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def proc_cwd_deleted(pid: int) -> bool:
    """cwd удалено: readlink падает ENOENT/ESRCH или возвращает «(deleted)»."""
    try:
        p = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return True
    return p.endswith("(deleted)")


def proc_ppid(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
        rp = data.rfind(b")")
        if rp < 0:
            return 0
        fields = data[rp + 1:].split()
        try:
            return int(fields[1])
        except (IndexError, ValueError):
            return 0
    except OSError:
        return 0


def proc_starttime(pid: int) -> float:
    """Время старта процесса в секундах от загрузки (для TOCTOU-идентичности)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
        rp = data.rfind(b")")
        if rp < 0:
            return 0.0
        fields = data[rp + 1:].split()
        return float(fields[19])
    except (OSError, IndexError, ValueError):
        return 0.0


def proc_cgroup(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def proc_cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
        return " ".join(raw.replace(b"\x00", b" ").decode("utf-8", "replace").split())
    except OSError:
        return ""


def proc_is_alive(pid: int) -> bool:
    return os.path.isdir(f"/proc/{pid}")


def user_systemd_pid() -> int:
    """PID systemd --user текущей сессии (subreaper), 0 если не найден."""
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            exe = os.readlink(f"{p}/exe")
        except OSError:
            continue
        if not exe.endswith("/systemd"):
            continue
        try:
            cl = (p / "cmdline").read_bytes()
        except OSError:
            continue
        if b"--user" in cl:
            return int(p.name)
    return 0


def active_running_units() -> set[str]:
    """Имена запущенных user+system юнитов .service/.scope (как в ops-reap)."""
    names: set[str] = set()
    for scope in (["--user"], []):
        try:
            listed = subprocess.run(
                ["systemctl", *scope, "list-units", "--type=service", "--type=scope",
                 "--state=running", "--no-legend", "--plain", "--no-pager"],
                capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if listed.returncode != 0:
            continue
        for line in listed.stdout.splitlines():
            fields = line.split()
            if fields:
                names.add(fields[0])
    return names


def owning_live_unit(cgroup_path: str, active_units: set[str]) -> str | None:
    """Первый сегмент cgroup, являющийся живым .service юнитом (кроме user@…)."""
    for part in reversed([p for p in cgroup_path.split("/") if p]):
        if part in active_units and part.endswith(".service") and not part.startswith("user@"):
            return part
    return None


def matches_any(text: str, patterns: list[str]) -> bool:
    import fnmatch  # noqa: PLC0415

    text_l = text.lower()
    for pat in patterns:
        p = pat.lower()
        if "*" in p or "?" in p:
            try:
                if fnmatch.fnmatch(text_l, p) or fnmatch.fnmatch(text_l.rsplit("/", 1)[-1], p):
                    return True
            except Exception:  # noqa: BLE001
                pass
        elif p in text_l:
            return True
    return False


# ------------------------------------------------------- классификация

def classify(pid: int, cfg: GuardConfig, *, active_units: set[str],
             user_systemd: int, ppid: int | None = None,
             cwd_deleted: bool | None = None,
             cgroup: str | None = None, cmdline: str | None = None,
             ) -> tuple[str, str]:
    """Вердикт процесса: 'orphan' (можно снимать) | 'live' (не снимать).

    Возвращает (класс, причина). Сирота-признаки имеют приоритет, потому что
    именно их доказывает удалённый cwd/отсутствие живого владельца — и это
    тот случай инцидента, ради которого сторож писался.
    """
    ppid = proc_ppid(pid) if ppid is None else ppid
    cwd_deleted = proc_cwd_deleted(pid) if cwd_deleted is None else cwd_deleted
    cgroup = proc_cgroup(pid) if cgroup is None else cgroup
    cmdline = proc_cmdline(pid) if cmdline is None else cmdline

    # Исключения-«живой управляемый» — НЕ снимать. Проверяем сначала через
    # признаки управляемости (cgroup/команда/живой .service), кроме случая
    # удалённого cwd: удалённый cwd у процесса живого .service невозможен в
    # норме, но инцидент показал, что «живой» не всегда правда. Поэтому
    # удалённый cwd остаётся признаком сироты, если включено.
    unit = owning_live_unit(cgroup, active_units)

    if cwd_deleted and cfg.treat_deleted_cwd:
        return "orphan", "cwd удалён"

    if cmdline and "cache/scratch" in cmdline and cfg.treat_scratch_under_systemd \
            and (ppid in (1, user_systemd)):
        return "orphan", "скрипт из cache/scratch под systemd --user/PID 1"

    if unit:
        return "live", f"cgroup живого юнита {unit}"

    if owning_manageable(cgroup, cmdline, cfg):
        return "live", "в списке исключений (воркер/служба)"

    if cfg.treat_no_live_owner and ppid in (1, user_systemd):
        return "orphan", f"нет живого владельца (родитель PID {ppid})"

    return "live", f"родитель PID {ppid} жив — не сирота"


def owning_manageable(cgroup: str, cmdline: str, cfg: GuardConfig) -> bool:
    if matches_any(cgroup, cfg.cgroup_patterns):
        return True
    if matches_any(cgroup, cfg.unit_patterns):
        return True
    if cmdline and matches_any(cmdline, cfg.cmdline_patterns):
        return True
    return False


def effective_cpu_percent(pid: int, cfg: GuardConfig,
                         *, cgroup: str | None = None,
                         cmdline: str | None = None) -> float:
    """Порог «жжёт ядро» для данного процесса в %.

    Для явно управляемых (cgroup/юниты manageable, включая hermes-gateway
    .service) — managed_cpu_percent (по умолчанию 200 %, выше нормального
    конверта мультиплексирующего шлюза). Для остальных — cpu_percent (90 %).
    Чтение cgroup/cmdline при необходимости — совпадает с классификацией;
    лишние чтения для сирот/обычных процессов не выполняются.
    """
    cgroup = proc_cgroup(pid) if cgroup is None else cgroup
    if matches_any(cgroup, cfg.cgroup_patterns) or matches_any(cgroup, cfg.unit_patterns):
        return cfg.managed_cpu_percent
    cmdline = proc_cmdline(pid) if cmdline is None else cmdline
    if cmdline and matches_any(cmdline, cfg.cmdline_patterns):
        return cfg.managed_cpu_percent
    return cfg.cpu_percent


# ------------------------------------------------- результат-структура

def make_hog(pid: int, cfg: GuardConfig) -> dict | None:
    """Собрать описание процесса, если он ещё жив; иначе None."""
    if not proc_is_alive(pid):
        return None
    return {
        "pid": pid,
        "ppid": proc_ppid(pid),
        "starttime": proc_starttime(pid),
        "cmdline": proc_cmdline(pid),
        "cgroup": proc_cgroup(pid),
        "cwd_deleted": proc_cwd_deleted(pid),
        "cpu_percent": round(cfg.cpu_percent, 1),
        "min_burn": cfg.min_burn,
    }


# --------------------------------------------------------- история горения

def load_history(cfg: GuardConfig) -> dict:
    try:
        return json.loads(cfg.history_path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def save_history(cfg: GuardConfig, hist: dict) -> None:
    cfg.history_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.history_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(hist, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, cfg.history_path)


def append_log(cfg: GuardConfig, entry: dict) -> None:
    cfg.log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg.log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


# -------------------------------------------------------------- сигналы

def alert(severity: str, message: str, *, chat: bool = True) -> tuple[bool, str]:
    """Один вызов ops-alert.py --chat (единая точка доставки). OPS_CPU_HOG_NO_CHAT=1."""
    if not ALERT.is_file():
        return False, f"нет {ALERT}"
    cmd = [sys.executable, str(ALERT), "--severity", severity,
           "--source", JOB, "--message", message, "--json"]
    if chat and os.environ.get("OPS_CPU_HOG_NO_CHAT") != "1":
        cmd.append("--chat")
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"ops-alert: {exc}"
    out = ((done.stdout or "") + (done.stderr or "")).strip()
    record: dict = {}
    for line in reversed(out.splitlines()):
        if line.strip().startswith("{"):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                record = {}
            break
    if done.returncode == 0 and record:
        return True, str(record.get("channel") or "ok")
    return False, f"ops-alert rc={done.returncode}: {out[-300:]}"


def send_signal(pid: int, sig: int) -> tuple[bool, str]:
    try:
        os.kill(pid, sig)
        return True, signal.Signals(sig).name
    except ProcessLookupError:
        return False, "уже мёртв"
    except PermissionError as exc:
        return False, f"нет прав: {exc}"


def term_then_kill(pid: int, grace: float) -> dict:
    """SIGTERM, через grace — SIGKILL, с повтором проверки живости."""
    term_ok, term_info = send_signal(pid, signal.SIGTERM)
    if not term_ok:
        return {"term": term_info, "final": "already_gone"}
    time.sleep(grace)
    alive = proc_is_alive(pid)
    if not alive:
        return {"term": term_info, "final": "exited_after_term"}
    kill_ok, kill_info = send_signal(pid, signal.SIGKILL)
    return {"term": term_info, "final": kill_info if kill_ok else "kill_failed"}


def run(*, apply: bool, cfg: GuardConfig, user_systemd: int,
        active_units: set[str], now: float | None = None,
        pids: list[int] | None = None, now_wall: float | None = None) -> tuple[int, dict]:
    """Один такт сторожа. `pids` — если задан, сканировать ТОЛЬКО эти pid-ы
    (герметичный тест), иначе все читаемые из /proc."""
    if now_wall is None:
        now_wall = time.time()
    now = time.time() if now is None else now
    result = {"candidates": [], "state": {}}
    hist = load_history(cfg)
    active_units = active_units or active_running_units()
    user_systemd = user_systemd or user_systemd_pid()

    # 1. Проба: кто читается из /proc и сколько CPU-времени.
    scan = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()] \
        if pids is None else list(pids)
    ticks1 = {}
    for pid in scan:
        t = read_ticks(pid)
        if t > 0:
            ticks1[pid] = t

    # 2. Пауза окна наблюдения, повторная проба.
    time.sleep(cfg.sample_seconds)
    ticks2 = {pid: read_ticks(pid) for pid in scan}

    # 3. Считаем загрузку одного ядра и протягиваем историю горения.
    #    Ключи истории — СТРОКИ (JSON держит ключи строками): всегда str(pid),
    #    чтобы не было мешанины int/str при перезагрузке файла.
    #    Порог по процессу — effective_cpu_percent: для живых управляемых
    #    (шлюз Hermes и др.) выше cpu_percent, чтобы нормальный конверт
    #    мультиплексирующего шлюза не давал ложную «CPU-хог».
    util = {}
    for pid in ticks1:
        if pid not in ticks2:
            continue
        key = str(pid)
        d_cpu = ticks2[pid] - ticks1[pid]
        if d_cpu <= 0:
            continue
        d_wall = cfg.sample_seconds
        per_core = d_cpu / d_wall          # 1.0 = одно ядро целиком
        util[pid] = per_core * 100.0       # %
        thr = effective_cpu_percent(pid, cfg)
        if per_core >= thr / 100.0:
            if key in hist:
                hist[key]["last"] = now
            else:
                hist[key] = {"first": now - cfg.sample_seconds, "last": now,
                            "starttime": proc_starttime(pid),
                            "cmdline": proc_cmdline(pid)}
        else:
            # сейчас не жжёт — сбрасываем накопленное непрерывное горение
            hist.pop(key, None)

    # 4. Чистим историю от мёртвых процессов.
    for key in [k for k in hist if not proc_is_alive(int(k))]:
        hist.pop(key, None)

    # 5. Кандидаты: непрерывное горение ≥ min_burn.
    now_wall = time.time()
    candidates = []
    for key, rec in hist.items():
        if not proc_is_alive(int(key)):
            continue
        burn = now_wall - rec.get("first", now_wall)
        if burn < cfg.min_burn:
            continue
        candidates.append(int(key))

    # 6. Классификация и действие по каждому кандидату.
    findings = []
    for pid in sorted(candidates):
        hog = make_hog(pid, cfg)
        if hog is None:
            hist.pop(str(pid), None)
            continue
        verdict, reason = classify(
            pid, cfg, active_units=active_units, user_systemd=user_systemd)
        hog["burn_seconds"] = round(now_wall - hist[str(pid)].get("first", now_wall), 1)
        hog["verdict"] = verdict
        hog["reason"] = reason
        last_sig = hist[str(pid)].get("last_signal_at", 0.0)
        throttled = (now_wall - last_sig) < cfg.signal_interval
        hog["throttled"] = throttled

        entry = {
            "ts": opslib.utc_now(),
            "pid": pid,
            "cmdline": hog["cmdline"][:400],
            "cwd_deleted": hog["cwd_deleted"],
            "ppid": hog["ppid"],
            "burn_seconds": hog["burn_seconds"],
            "cpu_percent": round(effective_cpu_percent(pid, cfg), 1),
            "action": None,
        }
        if verdict == "orphan" and not throttled:
            outcome = term_then_kill(pid, KILL_GRACE_AFTER_TERM) if apply else {}
            action = (outcome.get("final") if apply else "dry-run: SIGTERM→SIGKILL")
            entry.update({"action": action, "detail": (
                outcome.get("detail") if apply else None)})
            hist[str(pid)]["last_signal_at"] = now_wall
            append_log(cfg, entry)
            findings.append(hog)
        else:
            # живой управляемый ИЛИ троттлинг: не убиваем, только пишем сигнал.
            entry["action"] = ("throttled" if throttled else "notify")
            entry["reason"] = reason
            if not throttled:
                hist[str(pid)]["last_signal_at"] = now_wall
            append_log(cfg, entry)
            findings.append(hog)
            if verdict == "live" and not throttled:
                text = (f"CPU-хог (живой управляемый, не убиваю): pid {pid}, "
                        f"команда {hog['cmdline'][:160]!r}, горит "
                        f"{int(hog['burn_seconds'])} с ≥{cfg.cpu_percent:g}% ядра. "
                        f"{reason}.")
                sent, channel = alert("warning", text)
                hog["alert"] = {"sent": sent, "channel": channel,
                               "reason": reason}

    result["state"] = hist
    result["candidates"] = findings
    save_history(cfg, hist)
    return (3 if findings else 0), result


# ----------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="боевой режим: снимать сирот")
    ap.add_argument("--dry-run", action="store_true", default=False)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-burn", type=float,
                    default=float(os.environ.get("OPS_CPU_HOG_MIN_BURN", 0)))
    ap.add_argument("--cpu-percent", type=float,
                    default=float(os.environ.get("OPS_CPU_HOG_CPU_PERCENT", 0)))
    ap.add_argument("--sample-seconds", type=float,
                    default=float(os.environ.get("OPS_CPU_HOG_SAMPLE_SECONDS", 0)))
    args = ap.parse_args(argv)

    cfg = GuardConfig.load()
    if args.min_burn:
        cfg.min_burn = args.min_burn
    if args.cpu_percent:
        cfg.cpu_percent = args.cpu_percent
    if args.sample_seconds:
        cfg.sample_seconds = args.sample_seconds

    apply = args.apply and not args.dry_run
    started = opslib.log_run_start(JOB, "apply" if apply else "dry-run", sys.argv[1:])
    try:
        rc, result = run(apply=apply, cfg=cfg, user_systemd=0, active_units=set())
    except Exception as exc:  # noqa: BLE001
        opslib.log_event(JOB, "error", error=str(exc))
        opslib.log_run_end(JOB, started, result="error", error=str(exc))
        print(f"{JOB}: ОШИБКА: {exc}", file=sys.stderr)
        return 1

    n_cand = len(result["candidates"])
    n_orphan = len([c for c in result["candidates"] if c.get("verdict") == "orphan"])
    n_live = n_cand - n_orphan
    opslib.pulse(JOB,
                 result="finding" if n_cand else "ok",
                 candidates=n_cand, orphan=n_orphan, live=n_live,
                 min_burn=cfg.min_burn,
                 started_utc=opslib.utc_now())
    opslib.log_run_end(JOB, started,
                      result="finding" if n_cand else "ok",
                      candidates=n_cand, orphan=n_orphan, live=n_live)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    print(f"{JOB}: mode={'apply' if apply else 'dry-run'} "
          f"candidates={n_cand} orphan={n_orphan} live={n_live}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
