#!/usr/bin/env python3
"""reindex.py — пересборка семантического индекса памяти ОДНОГО профиля (крон).

Стабильная точка входа ежедневной пересборки (заменяет вызов внутренних методов
провайдера из ``memory_index_daily.sh``). По правилу владельца 05.12.2026 индекс
строится ТОЛЬКО здесь и ТОЛЬКО по расписанию; горячий путь (prefetch/_search)
индекс не строит, а только читает готовое поколение.

Запуск::

    python3 /home/hermes/.hermes/plugins/upgreat-memory/reindex.py --once --profile <имя>

Команда строит индекс по содержимому профиля (content-addressed, инкрементальный
fold), СОХРАНЯЕТ новое поколение на диск и удаляет прежнее поколение. Записи в
память она не делает: счётчики выдачи (``retrieval_count``) и события recall не
трогаются — провайдер и retrieve не вызываются, только ``MemoryStore`` (чтение
searchable-набора) и ``LocalLsaSemantic.index_searchable`` (построение).

Кулдаун пересборки — НЕ только по часам, а по содержимому (правило владельца
05.12.2026, стык t_7a6531a4): пропуск возможен лишь когда выполнен интервал
(24 ч) И содержимое корпуса не изменилось относительно готового поколения.
Смена содержимого → пересборка на ближайшем ночном запуске даже внутри окна.
Отметка лежит в ``profiles/<имя>/state/memory-index-last-rebuild.json``.

Выход: строка вида
    прогрев: <имя>: построено поколение <sig12> за <s> с, индекс: поколение <sig12>, корпус <N> записей, семантика вкл
или
    прогрев: <имя>: пропуск — прошлый прогрев <h> ч назад; индекс: поколение <sig12>, корпус <N> записей, семантика вкл/выкл
Ошибки — строка ``ОШИБКА: <имя>: ...`` (ненулевой код).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone, UTC
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_ROOT") or "/home/hermes/.hermes")
PLUGIN_DIR = Path(__file__).resolve().parent
# Верхняя граница кулдауна — ровно 24 ч: дневное расписание не «съедает» ночь.
MIN_INTERVAL = timedelta(hours=24)
STAMP_NAME = "memory-index-last-rebuild.json"

# Решения кулдауна (для тестов и читаемости).
REBUILD = "rebuild"
SKIP = "skip"


def _add_paths() -> None:
    for path in (str(PLUGIN_DIR), str(HERMES_HOME / "hermes-agent")):
        if path not in sys.path:
            sys.path.insert(0, path)


def _profile_state_dir(name: str) -> Path:
    return HERMES_HOME / "profiles" / name / "state"


def _profile_data_dir(name: str) -> Path:
    return HERMES_HOME / "profiles" / name / "upgreat-memory"


def _last_rebuild(name: str) -> datetime | None:
    stamp = _profile_state_dir(name) / STAMP_NAME
    if not stamp.is_file():
        return None
    try:
        data = json.loads(stamp.read_text(encoding="utf-8"))
        return datetime.fromisoformat(data["at"])
    except Exception:
        return None


def _read_corpus(name: str):
    """Прочитать searchable-набор профиля и его подпись содержимого.

    Возвращает (items, content_sig, gen_sig, error). ``gen_sig`` — подпись готового
    поколения (``current_index.sig``), или None, когда поколения нет.
    """
    data_dir = _profile_data_dir(name)
    if not data_dir.is_dir():
        return None, None, None, f"{name}: нет каталога памяти {data_dir}"

    from lsa_semantic import LocalLsaSemantic, content_signature
    from provider import _search_text_of
    from store import MemoryStore

    store = MemoryStore(data_dir / "memory.db")
    try:
        items = store.searchable_items_all()
    finally:
        store.close()
    content_sig = content_signature(items, _search_text_of)
    embedder = LocalLsaSemantic("upgreat-local-lsa", data_dir)
    gen_sig = embedder.current_signature()
    # A pointer alone is not a ready generation: the content-addressed set lives in the
    # shared host-level cache and may be gone (pruned/never written). Treat a dangling
    # pointer as «поколения нет», so the next run rebuilds instead of reporting a SKIP.
    if gen_sig is not None and embedder.generation_age(gen_sig) is None:
        gen_sig = None
    return items, content_sig, gen_sig, None


def decide(name: str, previous: datetime | None, force: bool = False,
           snapshot: tuple | None = None) -> str:
    """Кулдаун пересборки: пересборка обязана происходить по СОДЕРЖИМОМУ.

    Правило (владелец 05.12.2026, стык t_7a6531a4): пропуск только если
    (прошло < 24 ч) И (подпись содержимого == подпись текущего поколения).
    Смена содержимого либо истечение интервала → пересборка, даже если часы
    ночного расписания ещё не подошли с прошлой пересборки.

    ``snapshot`` — уже прочитанный ``(content_sig, gen_sig)`` из ``_read_corpus``,
    чтобы не читать корпус повторно, когда вызывающий уже его прочитал.
    """
    if force or previous is None:
        return REBUILD
    if datetime.now(UTC) - previous >= MIN_INTERVAL:
        return REBUILD
    if snapshot is None:
        _items, content_sig, gen_sig, error = _read_corpus(name)
        if error is not None:
            # Нет корпуса — нечего сравнивать; ведём себя консервативно как «содержимое
            # изменилось», чтобы отсутствие поколения тянуло пересборку, а не молчаливый
            # откат на лексику.
            return REBUILD
    else:
        content_sig, gen_sig = snapshot
    # Внутри окна: пересборка нужна, только если готовое поколение устарело по
    # содержимому (подпись корпуса != подпись поколения) либо поколения нет.
    if gen_sig is None or content_sig != gen_sig:
        return REBUILD
    return SKIP


def _build_one(name: str) -> str:
    """Собрать индекс профиля через штатные модули, без записи в память.

    Возвращает строку доставки, несущую строку состояния индекса:
    ``индекс: поколение <sig12>, корпус <N> записей, семантика вкл/выкл``.
    """
    items, content_sig, _gen_sig, error = _read_corpus(name)
    if error is not None:
        return error
    assert items is not None  # error==None guarantees a non-empty read
    if not items:
        return f"{name}: пропуск — корпус пуст (0 записей), индекс не строится"

    from lsa_semantic import LocalLsaSemantic
    from provider import _search_text_of

    embedder = LocalLsaSemantic("upgreat-local-lsa", _profile_data_dir(name))
    shared_hit = bool(content_sig) and embedder.existing_set_paths(content_sig) is not None
    started = time.monotonic()
    ok = embedder.index_searchable(items, _search_text_of)
    elapsed = time.monotonic() - started
    if not ok:
        return f"{name}: ОШИБКА: построение индекса вернуло False"
    new_sig = embedder.current_signature() or content_sig or "нет"
    semantic = "вкл" if (embedder.current_signature() == content_sig) else "выкл"
    source = "общий кэш" if shared_hit else "сборка"
    return (f"{name}: построено поколение {str(new_sig)[:12]} за {elapsed:.1f} с, "
            f"индекс: поколение {str(new_sig)[:12]}, корпус {len(items)} записей, "
            f"семантика {semantic}, источник {source}")


def _mark(name: str, line: str, content_sig: str | None = None, count: int | None = None) -> None:
    state_dir = _profile_state_dir(name)
    state_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "at": datetime.now(UTC).isoformat(),
        "details": [line],
    }
    if content_sig is not None:
        payload["sig"] = content_sig
    if count is not None:
        payload["count"] = count
    (state_dir / STAMP_NAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="выполнить пересборку и выйти")
    parser.add_argument("--profile", required=True, help="имя профиля")
    parser.add_argument("--force", action="store_true", help="игнорировать суточный интервал")
    pargs = parser.parse_args(argv)
    name = pargs.profile

    _add_paths()
    if not pargs.once and not pargs.force:
        # --once обязателен для пересборки; безопасное поведение — не делать ничего.
        print(f"прогрев: {name}: пропуск — требуется --once")
        return 0

    previous = _last_rebuild(name)
    items, content_sig, gen_sig, error = _read_corpus(name)
    if error is not None:
        print("прогрев: " + error)
        return 1
    assert items is not None and content_sig is not None  # error==None guarantees the read

    if not items:
        # Пустой корпус профиля — строить нечего. Это не ошибка: у профиля просто нет
        # памяти. Раньше здесь падал LSA («empty vocabulary») и ночная доставка
        # показывала ОШИБКУ для каждого пустого профиля.
        print(f"прогрев: {name}: пропуск — корпус пуст (0 записей), индекс не строится")
        return 0

    if decide(name, previous, pargs.force, snapshot=(content_sig, gen_sig)) == SKIP:
        assert previous is not None  # SKIP implies a stamp existed
        age_h = (datetime.now(UTC) - previous).total_seconds() / 3600
        semantic = "вкл" if (gen_sig == content_sig) else "выкл"
        print(f"прогрев: {name}: пропуск — прошлый прогрев {age_h:.1f} ч назад; "
              f"индекс: поколение {str(gen_sig)[:12] if gen_sig else 'нет'}, "
              f"корпус {len(items)} записей, семантика {semantic}")
        return 0

    line = _build_one(name)
    if line.startswith("ОШИБКА") or f"{name}: ОШИБКА" in line:
        print("прогрев: " + line)
        return 1
    _mark(name, line, content_sig=content_sig, count=len(items))
    print("прогрев: " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
