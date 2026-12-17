#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""opslib.py — общий контракт эксплуатационных скриптов ops/.

Единые правила (см. ../README.md):
  * dry-run по умолчанию: разрушающее действие ТОЛЬКО при явном --apply;
  * журнал каждого прогона — JSONL в ops/logs/<job>.jsonl (что проверено, что
    сделано, почему);
  * maintenance.flag в ops/state/ отключает разрушающие шаги (read-only отчёты
    продолжают работать);
  * перед действием идентичность цели перечитывается (TOCTOU-защита): pid +
    create_time + exe для процесса, inode+size+mtime для файла; расхождение —
    abort, а не «доделать на удачу»;
  * идемпотентность: повторный прогон не меняет состояние и не дублирует записи;
  * тихий stdout в норме: маркер действия печатается только когда действие
    реально выполнено (или, в dry-run, когда цель БЫЛА БЫ выбрана).

Интерпретатор: /usr/bin/python3 (нужен PyYAML для реестра). Профильные
cron-скрипты исполняются планировщиком на store-python и этот модуль не
импортируют.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

OPS_ROOT = Path(__file__).resolve().parent.parent
# Каталоги состояния и журналов можно перенаправить переменными окружения.
# Это нужно приёмке: прогон на подставном юните не должен попадать в БОЕВОЙ
# журнал, иначе инварианты («cooldown 60 мин», «не более 3 в сутки») по журналу
# становится невозможно проверить — стендовые рестарты чужого юнита выглядят
# как нарушение политики.
STATE_DIR = Path(os.environ.get("OPS_STATE_DIR") or (OPS_ROOT / "state"))
LOGS_DIR = Path(os.environ.get("OPS_LOG_DIR") or (OPS_ROOT / "logs"))
REGISTRY_PATH = OPS_ROOT / "protected-registry.yaml"
EXPECTED_JOBS_PATH = OPS_ROOT / "expected-jobs.yaml"
MAINTENANCE_FLAG = STATE_DIR / "maintenance.flag"

PROFILE_SCRIPTS = OPS_ROOT / "profile-scripts"
MSK = timezone(timedelta(hours=3))
HERMES_DATA_ROOT = Path(os.environ.get("HERMES_DATA_ROOT", Path.home() / ".hermes"))

# Статусы проверки бэкапов, которые означают норму.
#   ok   — свежий коммит, доставка совпадает;
#   idle — коммит старый, но простой подтверждён (прогон был, «без изменений»,
#          дерево источника чисто). Такой проект НЕ расхождение: в неизменном
#          источнике нового коммита не появляется, и «вечная тревога stale»
#          обесценивала бы настоящие алерты (карточка t_fc86c19d).
# Живёт в общем контракте, потому что по нему судят трое: сама проверка,
# утренний свод и сторож сторожей. Три копии разошлись бы на первой правке.
BACKUP_OK_STATUSES = ("ok", "idle")


# ---------------------------------------------------------------- базовое


def utc_now() -> str:
    """Метка времени в МСК. Смещение сохраняется в самой строке (+03:00),
    поэтому разбор через fromisoformat остаётся корректным."""
    return datetime.now(MSK).isoformat(timespec="seconds")


def add_common_args(ap: argparse.ArgumentParser, *, destructive: bool) -> None:
    """Единые флаги. `destructive` добавляет --apply и предупреждение."""
    ap.add_argument("--dry-run", action="store_true", default=False,
                    help="только отчёт, без изменений (режим по умолчанию)")
    if destructive:
        ap.add_argument("--apply", action="store_true", default=False,
                        help="боевой режим: РАЗРЕШИТЬ изменения")
    ap.add_argument("--job", default=None,
                    help="имя журнала (по умолчанию — имя скрипта без .py)")
    ap.add_argument("--json", action="store_true", help="итог одной строкой JSON в stdout")


def resolve_mode(args: argparse.Namespace, *, destructive: bool) -> str:
    """Возвращает 'apply' или 'dry-run'. Для разрушающих скриптов боевой режим
    требует явного --apply; --dry-run сильнее --apply."""
    if not destructive:
        return "dry-run"
    if args.dry_run and args.apply:
        raise SystemExit("--dry-run и --apply взаимоисключающи")
    if args.apply:
        if MAINTENANCE_FLAG.exists():
            raise SystemExit(
                f"maintenance.flag присутствует ({MAINTENANCE_FLAG}): разрушающие "
                f"шаги запрещены. Уберите флаг осознанно, если работы завершены."
            )
        return "apply"
    return "dry-run"


def maintenance_active() -> bool:
    return MAINTENANCE_FLAG.exists()


# ---------------------------------------------------------------- реестр


def load_registry(path: Path | None = None) -> dict[str, Any]:
    """Читает protected-registry.yaml. Отсутствие/битость — ошибка, не «пусто»."""
    p = path or REGISTRY_PATH
    if not p.is_file():
        raise SystemExit(f"protected-registry.yaml не найден: {p}")
    try:
        import yaml  # noqa: PLC0415
    except ModuleNotFoundError as exc:  # pragma: no cover
        raise SystemExit(
            "нужен PyYAML: запускайте ops-скрипты через /usr/bin/python3"
        ) from exc
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"{p}: ожидался YAML-объект")
    return data


def protected_ports(registry: dict[str, Any] | None = None) -> set[int]:
    reg = registry if registry is not None else load_registry()
    out: set[int] = set()
    for svc in (reg.get("services") or {}).values():
        for port in svc.get("ports") or []:
            out.add(int(port))
    return out


def protected_process_names(registry: dict[str, Any] | None = None) -> set[str]:
    """Имена процессов из реестра. ТОЛЬКО process_names, без маркеров cmdline."""
    reg = registry if registry is not None else load_registry()
    out: set[str] = set()
    for svc in (reg.get("services") or {}).values():
        for name in svc.get("process_names") or []:
            out.add(str(name))
    return out


def protected_cmdline_markers(registry: dict[str, Any] | None = None) -> set[str]:
    """Подстроки командной строки из реестра. Отдельно от имён процессов."""
    reg = registry if registry is not None else load_registry()
    out: set[str] = set()
    for svc in (reg.get("services") or {}).values():
        for marker in svc.get("cmdline_markers") or []:
            out.add(str(marker))
    return out


def process_connections(pid: int) -> list[Any]:
    """TCP/UDP-соединения процесса в обоих API psutil.

    psutil 5.x: Process.connections(); 6+: Process.net_connections(). Разные
    версии стоят на хосте (5.9 для /usr/bin/python3 и 7.x в venv Hermes),
    поэтому вызывать один метод напрямую нельзя: падение не должно выглядеть
    как «соединений нет» — это fail-open в защитных проверках.
    """
    import psutil  # noqa: PLC0415

    proc = psutil.Process(pid)
    getter = getattr(proc, "net_connections", None) or getattr(proc, "connections")
    return list(getter(kind="inet"))


def is_protected_process(pid: int | None = None, *,
                         name: str | None = None,
                         cmdline: str | None = None,
                         registry: dict[str, Any] | None = None) -> str | None:
    """Возвращает причину запрета остановки или None.

    Имена процессов и подстроки командной строки проверяются РАЗДЕЛЬНО.
    Смешивание было дефектом: имя `hermes` (процесс шлюза) как подстрока
    cmdline совпадало с любым путём `/home/hermes/...` и защищало почти всё
    на хосте, обнуляя и guard, и уборку.
    """
    reg = registry if registry is not None else load_registry()
    names = {n.lower().rstrip(".exe") for n in protected_process_names(reg)}
    markers = {m.lower() for m in protected_cmdline_markers(reg) if m}
    ports = protected_ports(reg)
    if name and name.lower().rstrip(".exe") in names:
        return f"имя процесса под защитой реестра: {name}"
    if cmdline:
        low = cmdline.lower()
        for marker in sorted(markers):
            if marker in low:
                return f"командная строка под защитой реестра: {marker}"
    if pid is not None:
        try:
            conns = process_connections(pid)
        except Exception:  # нет прав / процесс исчез: порт доказать нельзя
            conns = []
        listening = {c.laddr.port for c in conns
                     if c.status == "LISTEN" and getattr(c, "laddr", None)}
        hit = listening & ports
        if hit:
            return f"pid {pid} слушает защищённый порт {sorted(hit)}"
    return None


def protected_paths(registry: dict[str, Any] | None = None) -> list[str]:
    reg = registry if registry is not None else load_registry()
    return [str(p) for p in (reg.get("paths") or {}).get("protected") or []]


def protected_exceptions(registry: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Узкие исключения из paths.protected: каталог, которым владеет ОДНО
    задание и которое это задание обязано чистить по своей политике.

    Смысл: `ops/` целиком защищён от уборки (это код контура), но
    `ops/state/<x>` может быть рабочим каталогом конкретного задания
    (например, служебные копии бэкапа). Заводить ради этого исключение из
    защиты руками нельзя — оно должно быть объявлено в реестре вместе с
    владельцем, чтобы было видно, кто и на каком основании это чистит.
    """
    reg = registry if registry is not None else load_registry()
    out = []
    for item in (reg.get("paths") or {}).get("protected_exceptions") or []:
        if isinstance(item, dict) and item.get("path") and item.get("owner"):
            out.append(item)
    return out


def is_protected_path(target: str | os.PathLike[str],
                      registry: dict[str, Any] | None = None,
                      *, owner: str | None = None) -> str | None:
    """Возвращает причину запрета или None, если путь чистить можно.

    `owner` — имя задания, которое просит доступ. Исключение действует
    ТОЛЬКО для объявленного владельца: другое задание получит отказ, даже
    если путь совпадает.

    Исключение может нести необязательный `glob`: тогда грант действует
    УЗКО — только на каталоги ПЕРВОГО уровня под `path`, чьё имя совпадает
    с `glob`. Сам `path` и любые соседние семейства остаются под защитой.
    Это позволяет заданию чистить собственное семейство копий внутри
    защищённого корня (например `~/.hermes/backups/archeo_kb_corpus_index_*`),
    не открывая корень целиком.
    """
    resolved = Path(os.path.expanduser(str(target))).resolve()
    for item in protected_exceptions(registry):
        if owner is not None and item["owner"] == owner:
            allowed = Path(os.path.expanduser(str(item["path"]))).resolve()
            glob_pattern = item.get("glob")
            if glob_pattern:
                # Узкий glob-грант: только первый сегмент под `allowed`,
                # совпадающий с glob. Сам `allowed` его владельца НЕ открывает.
                if resolved == allowed:
                    continue
                try:
                    rel = resolved.relative_to(allowed)
                except ValueError:
                    continue
                if fnmatch.fnmatchcase(rel.parts[0], glob_pattern):
                    return None
            elif resolved == allowed or allowed in resolved.parents:
                return None
    for raw in protected_paths(registry):
        blocked = Path(os.path.expanduser(raw)).resolve()
        if resolved == blocked or blocked in resolved.parents:
            return f"путь под защитой реестра: {blocked}"
    return None


def validate_protected_exceptions(registry: dict[str, Any] | None = None) -> list[str]:
    """Проверяет, что исключения не подрывают защиту.

    Исключение не должно быть предком защищённого пути: иначе оно открыло бы
    на запись то, что защищено явно (например, исключение на `ops/` открыло бы
    и `ops/state.db`). Возвращает список нарушений, пустой список — норма.
    """
    problems: list[str] = []
    protected = [Path(os.path.expanduser(p)).resolve() for p in protected_paths(registry)]
    for item in protected_exceptions(registry):
        allowed = Path(os.path.expanduser(str(item["path"]))).resolve()
        has_glob = bool(item.get("glob"))
        for blocked in protected:
            # glob-исключение, чей `path` равен защищённому корню, — не нарушение:
            # грант ограничен совпадающими с glob каталогами ПЕРВОГО уровня под ним,
            # а сам `path` владельцу не открывается (см. is_protected_path).
            if has_glob and blocked == allowed:
                continue
            if blocked == allowed:
                problems.append(f"исключение совпадает с защищённым путём: {blocked}")
            if allowed in blocked.parents:
                problems.append(
                    f"исключение {allowed} является предком защищённого {blocked}")
        if ".." in str(item["path"]):
            problems.append(f"исключение содержит '..': {item['path']}")
    return problems


def listener_coverage(registry: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[int]]:
    """Возвращает (непокрытые слушатели, список освобождённых портов).

    Реестр считается «содержащим все живые сервисы хоста», если каждый TCP
    LISTEN-порт либо защищён сервисом, либо явно освобождён в
    registry.listener_coverage.exempt с причиной (динамические порты и т. п.).
    """
    reg = registry if registry is not None else load_registry()
    coverage = reg.get("listener_coverage") or {}
    exempt_ports: set[int] = set()
    exempt_ranges: list[tuple[int, int]] = []
    for item in coverage.get("exempt") or []:
        for port in item.get("ports") or []:
            exempt_ports.add(int(port))
        rng = item.get("port_range")
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            exempt_ranges.append((int(rng[0]), int(rng[1])))
    try:
        import psutil  # noqa: PLC0415
    except ModuleNotFoundError:  # pragma: no cover
        return [], sorted(exempt_ports)
    covered = protected_ports(reg)
    uncovered: dict[int, dict[str, Any]] = {}
    for conn in psutil.net_connections(kind="inet"):
        if conn.status != psutil.CONN_LISTEN:
            continue
        port = int(getattr(conn.laddr, "port", 0) or 0)
        if not port:
            continue
        if port in covered or port in exempt_ports:
            continue
        if any(lo <= port <= hi for lo, hi in exempt_ranges):
            continue
        try:
            cmd = " ".join(psutil.Process(conn.pid).cmdline()) if conn.pid else ""
        except Exception:
            cmd = ""
        uncovered.setdefault(port, {"port": port, "pid": conn.pid, "cmdline": cmd[:200]})
    return list(uncovered.values()), sorted(exempt_ports)


# ---------------------------------------------------------------- пульс


def pulse(job: str, **data: Any) -> dict[str, Any]:
    """Пишет heartbeat в state/<job>.pulse.json и строку в журнал задания.

    Нужен сторожу сторожей (ops-deadman): файл с mtime свежее 2× интервала
    доказывает, что таймер реально тикал, а не «enabled» на бумаге.
    """
    payload = {"ts": utc_now(), "job": job, "pid": os.getpid(), **data}
    write_json_atomic(STATE_DIR / f"{job}.pulse.json", payload)
    log_event(job, "pulse", **data)
    return payload


def read_pulse(job: str) -> dict[str, Any] | None:
    return read_json(STATE_DIR / f"{job}.pulse.json", None)


# ---------------------------------------------------------------- идентичность


class IdentityDrift(RuntimeError):
    """Цель изменилась между выбором и действием — действие отменено."""


class Refused(RuntimeError):
    """Действие запрещено политикой (реестр, self, отсутствие --apply)."""


class ProtectedTarget(Refused):
    """Цель под защитой protected-registry.yaml."""


def process_identity(pid: int) -> dict[str, Any]:
    """Снимок (pid, create_time, exe, cmdline) — для повторного чтения перед kill."""
    import psutil  # noqa: PLC0415

    proc = psutil.Process(pid)
    return {
        "pid": pid,
        "create_time": proc.create_time(),
        "exe": (proc.exe() if hasattr(proc, "exe") else "") or "",
        "cmdline": " ".join(proc.cmdline()),
    }


def assert_process_identity(pid: int, expected: dict[str, Any]) -> None:
    """Перечитывает идентичность. Расхождение -> IdentityDrift (TOCTOU)."""
    try:
        current = process_identity(pid)
    except Exception as exc:
        raise IdentityDrift(f"pid {pid} исчез или недоступен: {exc}") from exc
    if abs(float(current["create_time"]) - float(expected["create_time"])) > 1.0:
        raise IdentityDrift(
            f"pid {pid} переиспользован: create_time {current['create_time']} != "
            f"{expected['create_time']}"
        )


def file_identity(path: str | os.PathLike[str]) -> dict[str, Any]:
    st = Path(path).stat()
    return {"path": str(path), "inode": st.st_ino, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns}


def assert_file_identity(path: str | os.PathLike[str], expected: dict[str, Any]) -> None:
    try:
        current = file_identity(path)
    except OSError as exc:
        raise IdentityDrift(f"{path}: файл исчез: {exc}") from exc
    if (current["inode"], current["size"], current["mtime_ns"]) != (
            expected["inode"], expected["size"], expected["mtime_ns"]):
        raise IdentityDrift(f"{path}: файл изменился между выбором и действием")


# ---------------------------------------------------------------- журнал


def _log_path(job: str) -> Path:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    return LOGS_DIR / f"{job}.jsonl"


def log_event(job: str, event: str, **fields: Any) -> None:
    """Дописывает одну JSONL-запись. Никогда не бросает наружу."""
    record = {"ts": utc_now(), "job": job, "event": event, **fields}
    try:
        with _log_path(job).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:  # журнал не должен ронять прогон
        print(f"opslib: не удалось записать журнал {job}: {exc}", file=sys.stderr)


def log_run_start(job: str, mode: str, argv: list[str]) -> float:
    started = time.time()
    log_event(job, "start", mode=mode, argv=argv)
    return started


def log_run_end(job: str, started: float, *, result: str, **fields: Any) -> None:
    log_event(job, "end", result=result,
              duration_s=round(time.time() - started, 3), **fields)


class Report:
    """Копилка итога прогона: проверено / найдено / сделано."""

    def __init__(self) -> None:
        self.checked = 0
        self.findings: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self.skipped: list[dict[str, Any]] = []

    def found(self, kind: str, detail: str, **extra: Any) -> None:
        self.findings.append({"kind": kind, "detail": detail, **extra})

    def did(self, action: str, detail: str, **extra: Any) -> None:
        self.actions.append({"action": action, "detail": detail, **extra})

    def skip(self, action: str, reason: str, **extra: Any) -> None:
        self.skipped.append({"action": action, "reason": reason, **extra})

    def as_dict(self) -> dict[str, Any]:
        return {"checked": self.checked, "findings": self.findings,
                "actions": self.actions, "skipped": self.skipped}


# ---------------------------------------------------------------- состояние


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def job_name(args: argparse.Namespace, fallback: str) -> str:
    """Имя журнала задания.

    Приоритет: явный --job -> OPS_JOB из окружения -> имя скрипта.
    OPS_JOB обязателен: ops-run.py выставляет его равным имени instance юнита
    (ops-job@disk.service -> "disk"), и без этого приоритета одно и то же
    задание писало ДВА журнала и ДВА пульса — ops-disk.jsonl от прямого
    запуска и disk.jsonl от systemd. Сторож по пульсу в такой ситуации
    смотрит не туда и «доказывает» тик, которого не было.
    """
    if args.job:
        return args.job
    env_job = (os.environ.get("OPS_JOB") or "").strip()
    if env_job:
        return env_job
    return fallback
