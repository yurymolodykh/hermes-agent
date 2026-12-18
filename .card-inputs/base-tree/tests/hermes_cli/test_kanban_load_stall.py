"""Откладывание спавна по нагрузке — отдельный класс, счётчик и тревога владельцу.

Класс ``LoadStallTracker`` наблюдает load-откладывание тактов диспетчера отдельно от
насыщения мощностями. Эталонный случай 05.12: каждый такт откладывался по нагрузке
(load 15-23 против потолка 8.8) при нуле рабочих; класс должен выдать РОВНО одно
уведомление на 10-м такте, повтор не раньше 30 минут, и одно сообщение о
восстановлении при возврате в норму. Откладывание только по per-profile cap
(насыщение мощностями) тревоги по нагрузке давать не должно.
"""

from __future__ import annotations

from hermes_cli import kanban_db_load_stall as stall


def _load_reader_above(load1=15.0, ceiling=8.8):
    """Подменяемый ридер нагрузки: читает load выше потолка."""
    return load1, ceiling


def _tick(tracker, *, load_deferred, load1=15.0, ceiling=8.8, spawn=False,
          ready=5, running=0):
    return tracker.tick(
        load1=load1, ceiling=ceiling, load_deferred=load_deferred,
        spawn_occurred=spawn, ready_count=ready, running_count=running,
    )


def test_alert_exactly_once_on_tenth_tick_then_not_before_cooldown():
    """12 тактов откладывания по нагрузке -> ровно одно уведомление на 10-м такте."""
    tracker = stall.LoadStallTracker(warn_at=10, cooldown_s=1800.0, interval_s=60.0)
    actions = []
    for i in range(1, 13):
        load1, ceiling = _load_reader_above()
        act = _tick(tracker, load_deferred=True, load1=load1, ceiling=ceiling)
        if act is not None:
            actions.append((i, act))
    # Ровно одно на 10-м такте, и только на нём.
    assert len(actions) == 1
    i, act = actions[0]
    assert i == 10
    assert act["kind"] == "alert"
    assert act["minutes"] == 10

    # Повтор в том же инциденте позже (на 11-м такте) не шлётся.
    act = _tick(tracker, load_deferred=True, load1=15.0, ceiling=8.8)
    assert act is None


def test_second_alert_not_before_30_min_even_in_fresh_incident():
    """Второй инцидент раньше, чем через 30 минут, повторной тревоги не даёт."""
    clock = [1000.0]
    tracker = stall.LoadStallTracker(
        warn_at=10, cooldown_s=1800.0, interval_s=60.0, now=lambda: clock[0],
    )

    def incident(ticks=12, load1=15.0):
        out = []
        for _ in range(ticks):
            clock[0] += 60.0
            a = _tick(tracker, load_deferred=True, load1=load1, ceiling=8.8)
            if a is not None:
                out.append(a["kind"])
        return out

    # Первый инцидент: ровно одна тревога (на 10-м такте, ~1660).
    assert incident() == ["alert"]

    # Возврат в норму; следующий инцидент в пределах 30 минут после тревоги
    # (держим часы < 1660+1800) — повторной тревоги нет.
    _tick(tracker, load_deferred=False, load1=1.0, ceiling=8.8, spawn=True)
    clock[0] = 2000.0
    assert incident() == []

    # Через >= 30 минут после прошлой тревоги следующий инцидент тревожит снова.
    clock[0] = 4000.0
    assert incident() == ["alert"]


def test_recovery_sends_one_message_when_load_drops_below_ceiling():
    """Возврат в норму (нагрузка ниже потолка) -> одно сообщение о восстановлении."""
    tracker = stall.LoadStallTracker(warn_at=10, cooldown_s=1800.0, interval_s=60.0)
    for _ in range(12):
        _tick(tracker, load_deferred=True, load1=15.0, ceiling=8.8)
    act = _tick(tracker, load_deferred=False, load1=4.0, ceiling=8.8, spawn=False, running=0)
    assert act is not None and act["kind"] == "recovery"
    assert act["minutes"] == 12
    # Второго сообщения о восстановлении после этого нет.
    act = _tick(tracker, load_deferred=False, load1=3.0, ceiling=8.8, spawn=True)
    assert act is None


def test_recovery_when_spawn_appears_while_load_still_high():
    """Восстановление наступает и при появившемся спавне, даже если load выше потолка."""
    tracker = stall.LoadStallTracker(warn_at=10, cooldown_s=60.0, interval_s=60.0)
    for _ in range(10):
        _tick(tracker, load_deferred=True, load1=15.0, ceiling=8.8)
    act = _tick(tracker, load_deferred=False, load1=16.0, ceiling=8.8, spawn=True, running=1)
    assert act is not None and act["kind"] == "recovery"


def test_recovery_only_after_an_incident_started():
    """Без достижения порога возврата к норме тревоги нет и восстановления тоже нет."""
    tracker = stall.LoadStallTracker(warn_at=10, cooldown_s=60.0, interval_s=60.0)
    _tick(tracker, load_deferred=True, load1=15.0, ceiling=8.8)  # всего 1 такт
    act = _tick(tracker, load_deferred=False, load1=4.0, ceiling=8.8, spawn=False)
    assert act is None


def test_per_profile_cap_only_deferral_never_alerts_by_load():
    """Откладывание только по per-profile cap (насыщение мощностями) тревоги по
    нагрузке не даёт: счётчик load растёт только от load_deferred, а не от cap."""
    tracker = stall.LoadStallTracker(warn_at=10, cooldown_s=60.0, interval_s=60.0)
    for _ in range(30):
        # Много тактов «насыщения» (per-profile cap): load_deferred=False, спавна нет.
        act = _tick(tracker, load_deferred=False, load1=2.0, ceiling=8.8, spawn=False, running=4)
        assert act is None
    assert tracker._load_ticks == 0


def test_top_consumers_returns_name_pid_and_pct():
    """Топ потребителей из /proc: имя и pid в сообщении, без полной командной строки."""
    consumers = stall.top_consumers(limit=3)
    # На реальном хосте всегда есть процессы; поля целостны.
    assert isinstance(consumers, list)
    for c in consumers:
        assert "name" in c and "pid" in c and "pct" in c
        assert isinstance(c["name"], str) and c["name"]
        assert isinstance(c["pid"], int)
    # Сортировка по убыванию %CPU.
    pcts = [c["pct"] for c in consumers]
    assert pcts == sorted(pcts, reverse=True)


def test_alert_text_contains_the_required_numbers():
    text = stall.build_alert_text(
        10, load1=17.3, ceiling=8.8, ready_count=5, running_count=0,
        consumers=[{"name": "stress-ng", "pid": 1234, "pct": 87.5}],
    )
    assert "доска стоит по нагрузке 10 мин" in text
    assert "load 17.30 > потолок 8.80" in text
    assert "готовых карточек 5" in text
    assert "в работе 0" in text
    assert "топ-3 потребителя: stress-ng pid=1234 87.5%" in text


def test_recovery_text_short():
    text = stall.build_recovery_text(12, ready_count=3, running_count=1)
    assert "доска снова идёт, простой 12 мин" in text


def test_alert_delivery_assembles_message_with_name_pid_not_cmdline(monkeypatch):
    """Доставка тревоги собирает сообщение с именем+pid потребителей и вызывает
    существующий путь --chat; полная командная строка не попадает в текст."""
    captured = {}
    monkeypatch.setattr(stall, "deliver_via_ops_alert",
                        lambda **kw: captured.update(kw) or None)
    action = {"kind": "alert", "minutes": 10, "load1": 17.3, "ceiling": 8.8,
             "ready_count": 5, "running_count": 0}
    monkeypatch.setattr(stall, "top_consumers",
                        lambda limit: [{"name": "stress-ng", "pid": 999, "pct": 80.0},
                                       {"name": "node", "pid": 888, "pct": 60.0}])
    err = stall.deliver_load_stall_action(action)
    assert err is None
    assert captured["severity"] == "critical"
    assert captured["source"] == "kanban-load-stall"
    assert "stress-ng pid=999 80.0%" in captured["message"]
    assert "node pid=888 60.0%" in captured["message"]
    # Никакой полной командной строки/путей/секретов: только имя и pid.
    assert "/" not in captured["message"]
    assert captured["message"].count("pid=") == 2


def test_recovery_delivery_sends_one_as_info(monkeypatch):
    captured = {}
    monkeypatch.setattr(stall, "deliver_via_ops_alert",
                        lambda **kw: captured.update(kw) or None)
    action = {"kind": "recovery", "minutes": 12, "load1": 3.0, "ceiling": 8.8,
             "ready_count": 3, "running_count": 1}
    err = stall.deliver_load_stall_action(action)
    assert err is None
    assert captured["severity"] == "info"
    assert "доска снова идёт, простой 12 мин" in captured["message"]
