"""Класс «откладывание спавна по нагрузке» — отдельно от насыщения мощностями.

Проблема (живой случай 05.12): такт, придержавший все готовые карточки из-за
нагрузки, попадал в общий класс «насыщение» — счётчик проблемных тактов
обнулялся и писалась строка INFO «workers are running, this is not a stall»,
которая при нуле рабочих была ложной. Тревоги владельцу не было — простой 22
минуты заметил человек.

Здесь живёт отдельный счётчик load-откладывания и правило тревоги:

  * такт считается «отложенным по нагрузке», когда есть готовая работа, ни один
    воркер не заспавнен и причиной было ``load_deferred`` (гейт нагрузки
    отказал). Такой такт НЕ трогает счётчик «застревания» и НЕ считается
    насыщением мощностями;
  * при счётчике >= ``warn_at`` (10 тактов, 10 минут при минутном такте) — ровно
    одно уведомление владельцу; повтор не чаще ``cooldown_s`` (30 минут);
  * когда появился спавн ИЛИ нагрузка опустилась ниже потолка — одно короткое
    сообщение о восстановлении.

Класс содержит только логику и возвращает «действие» (словарь); доставку делает
вызывающий (воркер гейтвея) существующим путём уведомлений оркестратора
(``ops/bin/ops-alert.py --chat``). ``tick`` принимает явные сигналы такта, поэтому
в тестах «подменяемый ридер нагрузки» просто подаёт их — гейт и порог нагрузки не
меняются.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Optional

__all__ = [
    "LoadStallTracker",
    "build_alert_text",
    "build_recovery_text",
    "deliver_load_stall_action",
    "deliver_via_ops_alert",
    "ops_alert_script",
    "top_consumers",
]


class LoadStallTracker:
    """Счётчик подряд идущих тактов откладывания по нагрузке и тревога владельцу.

    Состояние живёт между тактами в одном процессе (гейтвей). Порог и семантика
    гейта нагрузки не трогаются — класс лишь наблюдает сигнал ``load_deferred``.
    """

    def __init__(
        self,
        *,
        warn_at: int = 10,
        cooldown_s: float = 1800.0,
        interval_s: float = 60.0,
        now: Optional[Callable[[], float]] = None,
    ) -> None:
        self.warn_at = warn_at
        self.cooldown_s = cooldown_s
        self.interval_s = interval_s
        self._now = now or time.time
        self._load_ticks = 0       # подряд идущих тактов откладывания по нагрузке
        # Время последней тревоги. Сначала -inf: первый инцидент тревожит всегда,
        # повтор не раньше shutdown cooldown_s.
        self._last_alert_at = float("-inf")

    def tick(
        self,
        *,
        load1: Optional[float],
        ceiling: Optional[float],
        load_deferred: bool,
        spawn_occurred: bool,
        ready_count: int,
        running_count: int,
    ) -> Optional[dict]:
        """Один такт диспетчера. Возвращает ``{"kind": "alert"|"recovery", ...}`` или None.

        ``alert`` — тревога владельцу: при счётчике >= ``warn_at``, повтор не чаще
        ``cooldown_s`` (30 минут). ``recovery`` — одно сообщение о восстановлении
        при возврате в норму (появился спавн ЛИБО нагрузка ниже потолка). Во всех
        остальных тактах — ``None``.
        """
        if load_deferred:
            self._load_ticks += 1
            if self._load_ticks >= self.warn_at and self._now() - self._last_alert_at >= self.cooldown_s:
                self._last_alert_at = self._now()
                return {
                    "kind": "alert",
                    "minutes": self._minutes(),
                    "load1": load1,
                    "ceiling": ceiling,
                    "spawn_occurred": spawn_occurred,
                    "ready_count": ready_count,
                    "running_count": running_count,
                }
            return None

        # Не load-откладывание. Восстановление: появился спавн ЛИБО нагрузка ниже
        # потолка. Ровно одно за вышедший простой (счётчик сбрасывается).
        if self._load_ticks >= self.warn_at:
            restored = spawn_occurred or (
                load1 is not None and ceiling is not None and load1 <= ceiling
            )
            minutes = self._minutes()
            self._load_ticks = 0
            if restored:
                return {
                    "kind": "recovery",
                    "minutes": minutes,
                    "load1": load1,
                    "ceiling": ceiling,
                    "ready_count": ready_count,
                    "running_count": running_count,
                }
            return None

        self._load_ticks = 0
        return None

    def reset(self) -> None:
        """Сброс наблюдения (старт/перезапуск)."""
        self._load_ticks = 0

    def _minutes(self) -> int:
        return round(self._load_ticks * self.interval_s / 60.0)


def _clk_ticks_per_second() -> float:
    """Частота CLK_TCK (обычно 100): сколько единиц utime/stime в одной секунде CPU."""
    try:
        value = float(os.sysconf("SC_CLK_TCK") or 100.0)
    except (ValueError, OSError, AttributeError):
        value = 100.0
    return value if value > 0 else 100.0


def top_consumers(limit: int = 3) -> list[dict]:
    """Топ ``limit`` процессов по потреблённому CPU (utime+stime) из /proc.

    Возвращает ``[{"name": <имя>, "pid": <int>, "pct": <% CPU за секундное окно>}, ...]``
    по убыванию. Только имя и pid попадают в сообщение; полная командная строка
    (пути/секреты) не тащится.
    """
    rows: list[tuple[float, int, str]] = []
    try:
        pids = os.listdir("/proc")
    except OSError:
        return []
    for entry in pids:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "r", encoding="ascii", errors="replace") as fh:
                header = fh.read()
        except OSError:
            continue
        rparen = header.rfind(")")
        if rparen < 0:
            continue
        tail = header[rparen + 2:].split()
        if len(tail) < 15:
            continue
        try:
            utime = float(tail[11])
            stime = float(tail[12])
            pid = int(entry)
        except (ValueError, TypeError):
            continue
        name = header[header.find("(") + 1:rparen]
        rows.append((utime + stime, pid, name))
    rows.sort(key=lambda r: r[0], reverse=True)
    hz = _clk_ticks_per_second()
    return [
        {"name": name, "pid": pid, "pct": round(cpu / hz * 100.0, 1)}
        for cpu, pid, name in rows[:limit]
    ]


def build_alert_text(
    minutes: int,
    *,
    load1: Optional[float],
    ceiling: Optional[float],
    ready_count: int,
    running_count: int,
    consumers: Optional[list[dict]] = None,
) -> str:
    """Текст тревоги по шаблону задачи. ``consumers`` — результат :func:`top_consumers`;
    в сообщении имя и pid, без полной командной строки."""
    load_txt = f"{load1:.2f}" if load1 is not None else "н/д"
    ceil_txt = f"{ceiling:.2f}" if ceiling is not None else "н/д"
    parts = [
        f"доска стоит по нагрузке {minutes} мин, "
        f"load {load_txt} > потолок {ceil_txt}, "
        f"готовых карточек {ready_count}, в работе {running_count}"
    ]
    if consumers:
        top = ", ".join(f"{c['name']} pid={c['pid']} {c['pct']}%" for c in consumers)
        parts.append(f"топ-3 потребителя: {top}")
    return "\n".join(parts)


def build_recovery_text(minutes: int, **_) -> str:
    """Короткое сообщение о восстановлении: «доска снова идёт, простой N мин»."""
    return f"доска снова идёт, простой {minutes} мин"


def ops_alert_script() -> Optional[str]:
    """Путь к существующей точке доставки алертов оркестратора (``ops/bin/ops-alert.py``).

    Настраивается ``OPS_ALERT_PATH``; по умолчанию — общий путь оркестратора. Возврат
    ``None`` — доставка недоступна, вызывающий логирует, но не падает.
    """
    path = os.environ.get("OPS_ALERT_PATH", "").strip()
    if path:
        return path
    candidate = "/home/hermes/workspaces/01-orchestrator/ops/bin/ops-alert.py"
    return candidate if os.path.isfile(candidate) else None


def deliver_via_ops_alert(
    *,
    severity: str,
    source: str,
    message: str,
    executable: Optional[str] = None,
) -> Optional[str]:
    """Вызывает существующий ``ops/bin/ops-alert.py --chat`` (адресат — живая локальная
    сессия владельца по правилу ``ops_chat_delivery``). Возвращает ``None`` при успехе,
    иначе строку-причину (доставка недоступна — но алерт всё равно был засчитан)."""
    import subprocess

    script = ops_alert_script()
    if not script:
        return "ops-alert не найден (нет файла)"
    interpreter = executable or sys.executable
    try:
        done = subprocess.run(
            [interpreter, script, "--severity", severity,
             "--source", source, "--chat", "--message", message],
            capture_output=True, text=True, timeout=120, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"ops-alert не выполнился: {exc}"
    out = ((done.stdout or "") + (done.stderr or "")).strip()
    if done.returncode != 0:
        return f"ops-alert rc={done.returncode}: {out[-300:]}"
    return None


def deliver_load_stall_action(action: dict) -> Optional[str]:
    """Доставляет действие трекера (``alert``/``recovery``) в чат владельца.

    Возвращает ``None`` при успехе либо строку-причину недоставки для журнала; сам
    факт инцидента засчитан счётчиком в любом случае."""
    if action is None:
        return None
    if action["kind"] == "alert":
        severity, source = "critical", "kanban-load-stall"
        message = build_alert_text(
            action["minutes"],
            load1=action["load1"], ceiling=action["ceiling"],
            ready_count=action["ready_count"], running_count=action["running_count"],
            consumers=top_consumers(3),
        )
    elif action["kind"] == "recovery":
        severity, source = "info", "kanban-load-stall"
        message = build_recovery_text(
            action["minutes"],
            ready_count=action["ready_count"], running_count=action["running_count"],
        )
    else:  # pragma: no cover — защита от рассинхрона контракта
        return None
    return deliver_via_ops_alert(severity=severity, source=source, message=message)
