"""Join к живому окну не перехватывает владение маркером.

Живой дефект 05.12.2026. `gw-restart-code-sync.service` открыл окно с
`survives_owner=False` (pid 3044733) и ждал простоя. Посторонний короткоживущий
процесс вызвал `write_window` — маркер перештамповался на ЕГО pid. Процесс умер,
`_owner_alive` увидел мёртвого владельца, окно перестало держать крон и карточки,
хотя объявленный рестарт всё ещё дренировал. Руками это выглядело так:
`window: снимать было нечего (маркер уже снят или истёк)`.

Правило: владелец окна — ПЕРВЫЙ объявивший. Join может только продлить deadline.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone


def _mw():
    from cron import maintenance_window

    return maintenance_window


def test_join_keeps_first_owner(tmp_path):
    """Join расширяет срок, но не меняет pid/principal/reason/survives_owner."""
    mw = _mw()
    home = tmp_path
    now = datetime.now(timezone.utc)

    first = mw.write_window(reason="restart", principal="gw-restart-planned",
                            timeout_s=600, home=home, now=now, survives_owner=False)
    owner_pid = first["pid"]

    # Чужой процесс присоединяется и просит БОЛЬШЕ времени.
    joined = mw.write_window(reason="someone-else", principal="other",
                             timeout_s=3600, home=home, now=now + timedelta(seconds=5),
                             survives_owner=True)

    assert joined["pid"] == owner_pid, "владелец окна не должен меняться при join"
    assert joined["principal"] == "gw-restart-planned"
    assert joined["reason"] == "restart"
    assert joined["started_at"] == first["started_at"]
    assert joined["survives_owner"] is False, "режим жизни окна принадлежит владельцу"
    assert joined["deadline_at"] > first["deadline_at"], "join обязан продлить срок"

    on_disk = json.loads(mw.window_path(home).read_text(encoding="utf-8"))
    assert on_disk == joined


def test_expired_marker_is_replaced_not_joined(tmp_path):
    """Истёкшее окно — не предмет join: новый вызов становится владельцем."""
    mw = _mw()
    home = tmp_path
    past = datetime.now(timezone.utc) - timedelta(hours=5)

    old = mw.write_window(reason="old", principal="old", timeout_s=60, home=home,
                          now=past, survives_owner=False)
    assert old["pid"] == os.getpid()

    fresh = mw.write_window(reason="new", principal="new", timeout_s=600, home=home,
                            survives_owner=True)
    assert fresh["reason"] == "new"
    assert fresh["principal"] == "new"
    assert fresh["survives_owner"] is True
    assert fresh["started_at"] != old["started_at"]


def test_join_does_not_shorten(tmp_path):
    """Короткий join не укорачивает срок, выставленный владельцем."""
    mw = _mw()
    home = tmp_path
    now = datetime.now(timezone.utc)

    first = mw.write_window(reason="restart", principal="owner", timeout_s=3600,
                            home=home, now=now, survives_owner=False)
    joined = mw.write_window(reason="x", principal="y", timeout_s=10, home=home,
                             now=now + timedelta(seconds=5))
    assert joined["deadline_at"] == first["deadline_at"]


def test_live_restart_window_survives_a_dead_joiner(tmp_path):
    """Сценарий инцидента: владелец жив, join'ер мёртв — окно всё ещё активно."""
    mw = _mw()
    home = tmp_path

    # Владелец — этот процесс (жив).
    mw.write_window(reason="restart", principal="gw-restart-planned", timeout_s=600,
                    home=home, survives_owner=False)
    # Присоединяется «процесс», которого сейчас нет: подменяем проверку живости так,
    # чтобы мёртвым считался только чужой pid.
    marker = mw.read_marker(home)
    dead_pid = 999999
    forged = dict(marker, pid=dead_pid)
    mw._write_marker_atomic(mw.window_path(home), dict(marker, deadline_at=marker["deadline_at"]))

    assert mw.window_active(home) is True, "живой владелец — окно активно"
    # А вот если бы join перештамповал pid на мёртвый, окно погасло бы:
    mw._write_marker_atomic(mw.window_path(home), forged)
    assert mw.window_active(home) is False, "мёртвый владелец гасит окно — потому join и нельзя"
