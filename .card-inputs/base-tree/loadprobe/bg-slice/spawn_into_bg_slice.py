"""spawn_into_bg_slice.py — запуск фоновой рутины шлюза в срез hermes-bg.slice.

Карточка t_61c0c24c. Бюджетный срез `hermes-bg.slice` — СИСТЕМНЫЙ (cpu не делегирован
user-менеджеру). У hermes есть `NOPASSWD: ALL`, поэтому фоновый подпроцесс можно запустить
в целевой срез через `sudo systemd-run --system --scope --slice=hermes-bg.slice`.

Используется на spawn-сайтах периодических фоновых рутин (внешний cron-воркер, git
sweeps/checkpoint-prune, обходы ворктри, доставка артефактов). Хуки, обязанные ответить до
выполнения инструмента (страж деревьев / tree-guard / working_diff), НЕ проходят через этот
хелпер — они остаются синхронными в cgroup шлюза.

Почему `--scope`: создаёт transient scope в срезе и ждёт завершения команды, возвращая её
код выхода и пробрасывая stdout/stderr — семантика идентична прямому subprocess.run.
`--collect` убирает transient unit после выхода.

Вариант для тех мест, где нужен родной `Popen`-объект с `communicate()`: используем
`subprocess.run(command, capture_output=True)` поверх `systemd-run --scope`, что даёт CompletedProcess.
"""
from __future__ import annotations

import shlex
import subprocess
import os
import logging

logger = logging.getLogger("hermes.bg_slice")

SLICE = "hermes-bg.slice"
_RUN = ["sudo", "-n", "systemd-run", "--system", "--collect", "--quiet",
        "--slice", SLICE, "--scope", "--"]


def enabled() -> bool:
    """True, если срез доступен и включён (иначе фоновые рутины работают как раньше)."""
    if not os.environ.get("HERMES_BG_SLICE") == "1":
        return False
    try:
        return os.path.exists(f"/sys/fs/cgroup/hermes.slice/{SLICE}/cpu.max")
    except OSError:
        return False


def run_bg(command: list[str], **popen_kwargs) -> subprocess.CompletedProcess:
    """Запустить фоновую рутину в hermes-bg.slice; возвращает CompletedProcess (как subprocess.run)."""
    if not enabled():
        return subprocess.run(command, check=False, **popen_kwargs)
    cmd = _RUN + command
    # systemd-run --scope пробрасывает stderr родителя; capture по request
    capture = popen_kwargs.pop("capture_output", False)
    kw = {k: v for k, v in popen_kwargs.items() if k in (
        "cwd", "env", "timeout", "check", "encoding", "text")}
    if capture:
        kw["stdout"] = subprocess.PIPE
        kw["stderr"] = subprocess.PIPE
    else:
        kw["stdout"] = popen_kwargs.pop("stdout", None)
        kw["stderr"] = popen_kwargs.pop("stderr", None)
    logger.debug("bg_slice spawn: %s", " ".join(shlex.quote(x) for x in cmd))
    return subprocess.run(cmd, check=False, **kw)
