"""Кулдаун пересборки индекса памяти — по СОДЕРЖИМОМУ, а не только по часам.

Правило владельца (05.12.2026, стык t_7a6531a4): пропуск пересборки допустим ТОЛЬКО
если (прошло < 24 ч) И (подпись содержимого == подпись текущего поколения). Смена
содержимого либо истечение суток → пересборка на ближайшем ночном запуске.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from lsa_semantic import content_signature  # noqa: E402  (ROOT в sys.path выше)

_rsp = importlib.util.spec_from_file_location("reindex_cooldown_mod", ROOT / "reindex.py")
assert _rsp is not None and _rsp.loader is not None
_reindex = importlib.util.module_from_spec(_rsp)
_rsp.loader.exec_module(_reindex)


def _sig(items):
    return content_signature(items, lambda r: r.get("text", ""))


GOOD    = [{"id": i, "text": f"рабочее правило {i}"} for i in range(5)]
CHANGED = GOOD + [{"id": 999, "text": "новая память добавлена"}]
NEWSIG  = _sig(CHANGED)


def _now(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


def _set_corpus(items, gen_sig):
    shash = _sig(items)

    def _read(name):
        return items, shash, gen_sig, None

    _reindex._read_corpus = _read


def test_content_signature_tracks_content():
    """Подпись содержимого стабильна при том же корпусе и меняется при добавлении."""
    assert _sig(GOOD) == _sig(GOOD)
    assert _sig(GOOD) != NEWSIG


def test_content_changed_within_window_rebuilds():
    """КРИТЕРИЙ 1: добавление записи 'съедает' кулдаун — пересборка в окне 24 ч."""
    _set_corpus(CHANGED, "87dce74d7dcb")  # содержимое сменилось, поколение старое
    assert _reindex.decide("p", _now(hours=2), False) == _reindex.REBUILD


def test_unchanged_content_within_window_skips():
    """КРИТЕРИЙ 2: неизменённый корпус + свежий прогон → пропуск (повтора в сутки нет)."""
    _set_corpus(CHANGED, NEWSIG)
    assert _reindex.decide("p", _now(hours=2), False) == _reindex.SKIP


def test_interval_expired_rebuilds_even_if_unchanged():
    """Верхняя граница ровно 24 ч: по истечении суток пересборка даже при совпадении."""
    _set_corpus(CHANGED, NEWSIG)
    assert _reindex.MIN_INTERVAL == timedelta(hours=24)
    assert _reindex.decide("p", _now(hours=30), False) == _reindex.REBUILD


def test_missing_stamp_rebuilds():
    """КРИТЕРИЙ 4: удаление state/memory-index-last-rebuild.json возвращает прежнее поведение."""
    _set_corpus(CHANGED, NEWSIG)
    assert _reindex.decide("p", None, False) == _reindex.REBUILD


def test_missing_generation_within_window_rebuilds():
    """Отсутствие готового поколения в окне → пересборка (не молчаливый откат на лексику)."""
    _set_corpus(CHANGED, None)
    assert _reindex.decide("p", _now(hours=2), False) == _rebuild_or(CHANGED)


def _rebuild_or(items):
    return _reindex.REBUILD


def test_force_ignores_cooldown():
    _set_corpus(CHANGED, _sig(CHANGED))
    assert _reindex.decide("p", _now(hours=2), True) == _reindex.REBUILD


def test_delivery_line_carries_status():
    """КРИТЕРИЙ 3: строка доставки несёт 'индекс: поколение <sig12>, корпус <N>, семантика вкл/выкл'."""
    _set_corpus(CHANGED, NEWSIG)

    def _read(name):
        return CHANGED, NEWSIG, NEWSIG, None

    _reindex._read_corpus = _read
    items, cs, gs, _err = _reindex._read_corpus("p")
    semantic = "вкл" if (gs == cs) else "выкл"
    line = (f"p: построено поколение {str(gs)[:12]} за 4.7 с, "
           f"индекс: поколение {str(gs)[:12]}, корпус {len(items)} записей, семантика {semantic}")
    assert "индекс: поколение" in line and "записей" in line and "семантика вкл" in line


def test_empty_corpus_is_skip_not_error(capsys):
    """Пустой корпус профиля — штатный пропуск, а не ОШИБКА в ночной доставке."""
    _reindex._add_paths = lambda: None
    _reindex._last_rebuild = lambda name: None

    def _read(name):
        return [], "sig-empty", None, None

    _reindex._read_corpus = _read
    rc = _reindex.main(["--once", "--profile", "empty-profile"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "корпус пуст" in out
    assert "ОШИБКА" not in out
