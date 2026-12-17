"""Один индекс на общее содержимое: content-addressed набор файлов в общем кэше.

Профиль хранит только указатель ``current_index.sig``; сам набор
``lsa_index_<sig>.{npz,json,pkl}`` лежит в ``<root>/upgreat-memory/lsa-cache`` и
переиспользуется любым профилем с той же подписью содержимого — второй профиль не
пересобирает индекс.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from lsa_semantic import LocalLsaSemantic, content_signature, shared_cache_dir_for

ITEMS = [
    {
        "id": f"m{i}",
        "canonical_text": (
            f"Правило памяти номер {i}: карточка {i} проверяется замером и логом, "
            + " ".join(f"слово{i}_{j} токен{i * 31 + j}" for j in range(12))
        ),
    }
    for i in range(12)
]


def _text(row):
    return row.get("canonical_text") or ""


def _layout(tmp_path: Path):
    p1 = tmp_path / "profiles" / "p1" / "upgreat-memory"
    p2 = tmp_path / "profiles" / "p2" / "upgreat-memory"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)
    return p1, p2, tmp_path / "upgreat-memory" / "lsa-cache"


def test_shared_cache_dir_resolves_from_profiles_layout(tmp_path):
    p1, _p2, shared = _layout(tmp_path)
    assert shared_cache_dir_for(p1) == shared


def test_standalone_data_dir_keeps_local_layout(tmp_path):
    """Каталог вне <root>/profiles/<name> не имеет общего кэша — индекс остаётся локальным."""
    standalone = tmp_path / "something" / "upgreat-memory"
    standalone.mkdir(parents=True)
    assert shared_cache_dir_for(standalone) is None
    emb = LocalLsaSemantic("upgreat-local-lsa", standalone)
    assert emb.cache_dir == standalone


def test_same_content_two_profiles_one_index_set_and_no_second_build(tmp_path, monkeypatch):
    """КРИТЕРИЙ 2: одинаковое содержимое у двух профилей → ОДИН набор файлов индекса,
    и второй профиль не запускает построение."""
    p1, p2, shared = _layout(tmp_path)
    sig = content_signature(ITEMS, _text)

    first = LocalLsaSemantic("upgreat-local-lsa", p1)
    assert first.index_searchable(ITEMS, _text) is True
    files_after_first = sorted(p.name for p in shared.glob("lsa_index_*"))
    assert files_after_first == sorted(f"lsa_index_{sig}.{e}" for e in ("json", "npz", "pkl"))

    second = LocalLsaSemantic("upgreat-local-lsa", p2)
    # Второй профиль не должен ни строить, ни переписывать набор.
    import lsa_semantic as mod

    def _forbid(*_a, **_kw):
        raise AssertionError("второй профиль запустил построение индекса")

    monkeypatch.setattr(second, "_fit_full", _forbid)
    monkeypatch.setattr(second, "_fold", _forbid)
    monkeypatch.setattr(second, "save", _forbid)
    assert second.index_searchable(ITEMS, _text) is True

    assert sorted(p.name for p in shared.glob("lsa_index_*")) == files_after_first
    assert (p1 / "current_index.sig").read_text("utf-8").strip() == sig
    assert (p2 / "current_index.sig").read_text("utf-8").strip() == sig
    # В каталогах профилей файлов индекса нет — только указатель.
    assert not list(p1.glob("lsa_index_*"))
    assert not list(p2.glob("lsa_index_*"))
    _ = mod


def test_different_content_adds_a_second_set(tmp_path):
    p1, p2, shared = _layout(tmp_path)
    other = ITEMS + [{"id": "m99", "canonical_text": "Новая запись про резервное копирование"}]
    LocalLsaSemantic("upgreat-local-lsa", p1).index_searchable(ITEMS, _text)
    LocalLsaSemantic("upgreat-local-lsa", p2).index_searchable(other, _text)
    sigs = {p.name[len("lsa_index_"):].split(".", 1)[0] for p in shared.glob("lsa_index_*")}
    assert sigs == {content_signature(ITEMS, _text), content_signature(other, _text)}


def test_new_generation_for_one_profile_keeps_set_referenced_by_another(tmp_path):
    """Уборка в общем кэше не удаляет набор, на который указывает другой профиль."""
    p1, p2, shared = _layout(tmp_path)
    LocalLsaSemantic("upgreat-local-lsa", p1).index_searchable(ITEMS, _text)
    LocalLsaSemantic("upgreat-local-lsa", p2).index_searchable(ITEMS, _text)
    sig_old = content_signature(ITEMS, _text)

    other = ITEMS + [{"id": "m99", "canonical_text": "Новая запись про резервное копирование"}]
    LocalLsaSemantic("upgreat-local-lsa", p1).index_searchable(other, _text)
    # Набор старой подписи всё ещё нужен профилю p2.
    assert all((shared / f"lsa_index_{sig_old}.{e}").is_file() for e in ("json", "npz", "pkl"))


def test_legacy_profile_local_set_still_readable_before_migration(tmp_path):
    """До миграции код читает прежний профильный набор без пересборки (back-compat)."""
    p1, _p2, shared = _layout(tmp_path)
    sig = content_signature(ITEMS, _text)
    # имитируем раскладку «до»: набор лежит в каталоге профиля, общего кэша нет
    old = LocalLsaSemantic("upgreat-local-lsa", p1)
    old._shared_cache = False
    old._cache_dir = p1
    assert old.index_searchable(ITEMS, _text) is True
    assert (p1 / f"lsa_index_{sig}.npz").is_file()
    assert not shared.exists()

    fresh = LocalLsaSemantic("upgreat-local-lsa", p1)
    assert fresh.existing_set_paths(sig) is not None
    assert fresh.load_current() is True
    assert fresh.doc_ids[0] == "m0"


def test_dangling_pointer_without_set_is_not_a_ready_generation(tmp_path):
    p1, _p2, _shared = _layout(tmp_path)
    sig = content_signature(ITEMS, _text)
    (p1 / "current_index.sig").write_text(sig, "utf-8")
    emb = LocalLsaSemantic("upgreat-local-lsa", p1)
    assert emb.current_signature() == sig
    assert emb.generation_age(sig) is None  # нет набора → не готовое поколение
    assert emb.load_current() is False


def test_shared_hit_marks_profile_pointer_and_is_readable(tmp_path):
    p1, p2, _shared = _layout(tmp_path)
    LocalLsaSemantic("upgreat-local-lsa", p1).index_searchable(ITEMS, _text)
    second = LocalLsaSemantic("upgreat-local-lsa", p2)
    assert second.index_searchable(ITEMS, _text) is True
    fresh = LocalLsaSemantic("upgreat-local-lsa", p2)
    assert fresh.current_signature() == content_signature(ITEMS, _text)
    assert fresh.load_current() is True
    assert fresh.doc_ids[0] == "m0"
