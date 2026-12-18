"""ONNX artifacts resolve from the profile's own models dir first, then the shared
host-level catalog (native Hermes installation home) — one model per host, not one copy
per profile. SHA-256 is verified in both places; nothing is downloaded. When HERMES_HOME
already IS the installation home the candidates unify into one (no false "available").

Only the pure path-resolution helpers are exercised here — the real binary artifacts live in
the live host catalog and are verified by the live-channel acceptance, not by a fixture.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from provider import _onnx_candidate_roots, _resolve_onnx_artifacts

MODEL_SHA = hashlib.sha256(b"model-bytes").hexdigest()
TOK_SHA = hashlib.sha256(b"tokenizer-bytes").hexdigest()


@pytest.fixture(autouse=True)
def _protect_real_home(monkeypatch, tmp_path):
    # Redirect the native/installation home so the tests never touch a real host catalog.
    import hermes_constants

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles" / "testbed"))
    from provider import _MODEL_SHA256, _TOKENIZER_SHA256  # deterministic override

    monkeypatch.setattr("provider._MODEL_SHA256", MODEL_SHA)
    monkeypatch.setattr("provider._TOKENIZER_SHA256", TOK_SHA)
    the_root = tmp_path / "profiles" / "testbed"

    def fake_root(*, home=None):
        # Model the <root>/profiles/<name> layout under tmp_path so the test owns the root.
        return tmp_path

    monkeypatch.setattr(hermes_constants, "get_default_hermes_root", fake_root)
    monkeypatch.setattr("provider._native_hermes_root", lambda p: tmp_path)
    return the_root


def _make_pair(d: Path) -> Path:
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    (p / "model_optimized.onnx").write_bytes(b"model-bytes")
    (p / "tokenizer.json").write_bytes(b"tokenizer-bytes")
    return p


def test_host_only_catalog_makes_available(tmp_path):
    """Criterion 1: a profile home without its own artifacts but with the host catalog
    resolves from the host root; the candidates list both paths, profile first."""
    host = _make_pair(tmp_path / "upgreat-memory" / "models")
    profile = tmp_path / "profiles" / "p01"
    candidates = _onnx_candidate_roots(profile)
    assert candidates[0] == profile / "upgreat-memory" / "models"
    assert candidates[1] == tmp_path / "upgreat-memory" / "models"
    resolved = _resolve_onnx_artifacts(profile)
    assert resolved is not None
    assert resolved[0] == host


def test_profile_copy_preferred_over_host(tmp_path):
    """A profile's own validated copy wins over the host catalog (first candidate wins)."""
    profile_dir = _make_pair(tmp_path / "profiles" / "p01" / "upgreat-memory" / "models")
    _make_pair(tmp_path / "upgreat-memory" / "models")
    resolved = _resolve_onnx_artifacts(tmp_path / "profiles" / "p01")
    assert resolved is not None
    assert resolved[0] == profile_dir


def test_missing_everywhere_is_none_with_paths(tmp_path):
    """Criterion 1 fallback: absent in both places -> None; the candidates still name paths
    (the unavailable_reason() built from them is never silent)."""
    profile = tmp_path / "profiles" / "p01"
    assert _resolve_onnx_artifacts(profile) is None
    assert len(_onnx_candidate_roots(profile)) == 2


def test_mismatched_sha_not_available(tmp_path):
    """Corrupted/mismatched artifacts resolve as missing in neither catalog."""
    _make_pair(tmp_path / "upgreat-memory" / "models")
    (tmp_path / "upgreat-memory" / "models" / "model_optimized.onnx").write_bytes(b"tampered")
    assert _resolve_onnx_artifacts(tmp_path / "profiles" / "p01") is None


def test_home_is_installation_home_unifies_catalog(tmp_path):
    """Criterion 2 note: when HERMES_HOME already is the installation home, the profile and
    host candidates unify into one (no false separate path / no false 'available')."""
    roots = _onnx_candidate_roots(tmp_path)
    assert len(roots) == 1
    assert roots[0] == tmp_path / "upgreat-memory" / "models"
