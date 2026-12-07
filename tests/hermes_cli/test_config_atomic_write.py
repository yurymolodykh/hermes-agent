"""Config.yaml writes are atomic for parallel readers (atomic write for config).

Regression for the 2026-12-07 incident where a partial config.yaml write made
``pm.plugins_state.read_home_selection`` raise ``YAMLError`` for every process that
read the file mid-write, refusing their startup. The writer must:

* land the new document by temp-file-in-same-dir + fsync + ``os.replace``, so a
  reader (any process) sees only a whole old or a whole new file — never partial;
* fail the write (leaving the previous bytes untouched) when the new document
  cannot be dumped, so the error returns to the caller instead of corrupting config;
* survive concurrent readers with zero ``YAMLError``.
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import pytest

from pm.plugins_state import read_home_selection
from utils import atomic_roundtrip_yaml_save


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def cfg_home(tmp_path, monkeypatch) -> Path:
    """A temp home with a valid minimal config.yaml (never touches the live home)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(
        "model:\n  default: demo\nplugins:\n  enabled: []\n", encoding="utf-8")
    return home


class TestInterruptionBetweenTempAndReplace:
    """A fault at the replace point must leave the previous whole file in place."""

    def test_interrupted_replace_keeps_config_valid(self, cfg_home, monkeypatch):
        config = cfg_home / "config.yaml"
        before = _sha(config)

        import utils as U

        def failing_replace(tmp: str, dest):
            raise OSError("simulated interruption between temp file and replace")

        monkeypatch.setattr(U, "atomic_replace", failing_replace)
        with pytest.raises(OSError, match="simulated interruption"):
            atomic_roundtrip_yaml_save(config, {"model": {"default": "new"}})

        assert _sha(config) == before, "config.yaml must be byte-identical after a failed replace"
        assert not [p for p in cfg_home.iterdir()
                    if p.name.startswith(".config.yaml_") and p.suffix == ".tmp"]
        # The incident reader must not throw and must keep returning the old document.
        assert read_home_selection(cfg_home) == {
            "model": {"default": "demo"}, "plugins": {"enabled": []}}

    def test_dump_failure_leaves_config_unchanged(self, cfg_home, monkeypatch):
        config = cfg_home / "config.yaml"
        before = _sha(config)

        class Unserializable:
            def __repr__(self):  # pragma: no cover - never rendered
                return "<boom>"

        with pytest.raises(Exception):
            atomic_roundtrip_yaml_save(config, {"bad": Unserializable()})

        assert _sha(config) == before
        assert read_home_selection(cfg_home) == {
            "model": {"default": "demo"}, "plugins": {"enabled": []}}


class TestConcurrentReaders:
    def test_parallel_readers_never_see_yamlerror(self, cfg_home):
        config = cfg_home / "config.yaml"
        stop = threading.Event()
        errors: list[str] = []
        lock = threading.Lock()
        readers = [threading.Thread(target=self._reader, args=(cfg_home, stop, errors, lock))
                  for _ in range(20)]

        for t in readers:
            t.start()
        for i in range(20):
            atomic_roundtrip_yaml_save(config, {"model": {"default": f"m{i}"},
                                               "plugins": {"enabled": [f"p{i}"]}})
        stop.set()
        for t in readers:
            t.join()

        assert errors == [], f"readers observed a broken config ({len(errors)} errors)"
        final = read_home_selection(cfg_home)
        assert isinstance(final, dict) and "plugins" in final

    @staticmethod
    def _reader(home: Path, stop: threading.Event, errors: list[str], lock: threading.Lock):
        while not stop.is_set():
            try:
                read_home_selection(home)
            except Exception as exc:  # any broken-config sighting is a failure
                with lock:
                    errors.append(repr(exc))
