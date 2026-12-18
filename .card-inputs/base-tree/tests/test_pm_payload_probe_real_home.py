"""PM's payload probes must not reach into the real Hermes home.

``pm`` answers "is this tree a sealed payload?" by reading ``manifest.json``
beside the tree and on it (``pm.environments._payload_manifest``). A card
checkout lives inside the real Hermes home, so the parent probe names
``<real home>/…/manifest.json`` — a read the home-I/O guard refuses, which
failed the file-ops and interrupt-cleanup suites (84 files).

The autouse ``_pm_probes_stay_inside_the_test_isolation`` fixture answers those
probes locally. These tests pin the contract:

* the probe path computed for a checkout inside the guarded root resolves
  INSIDE that root (that is the bug, not an assumption about the host);
* with the fixture active, the probes never name a guarded path;
* the real reader still runs for a candidate outside the guarded root, so a
  test that plants its own manifest keeps exercising production code.

Every containment check below is lexical (``abspath``/``normcase``): calling
``Path.resolve()`` on a guarded path is itself a guarded stat and would raise
the very assertion under test.
"""

import os
from pathlib import Path

import pytest

import pm.environments as pm_environments
import pm.paths as pm_paths
import pm.runtime as pm_runtime

from tests.conftest import (
    _REAL_HERMES_ROOT_CANDIDATES,
    _guarded_real_roots_outside_checkout,
    _lexically_inside_guarded,
)


def _guarded_root_spelling(path) -> Path | None:
    """The guarded root whose prefix covers *path*, lexically, or ``None``."""
    candidate = os.path.normcase(os.path.abspath(os.fspath(path)))
    for root in _REAL_HERMES_ROOT_CANDIDATES:
        spelled = os.path.normcase(os.path.abspath(str(root)))
        if candidate == spelled or candidate.startswith(spelled + os.sep):
            return Path(root)
    return None


def test_checkout_inside_real_home_is_the_reported_layout():
    """The failing layout is real here: the checkout lives under the guarded root.

    On a CI checkout (outside any home) this test explains itself and skips:
    there is no guarded parent to probe, so there is nothing to isolate.
    """
    checkout = Path(pm_paths.repo_root())
    root = _guarded_root_spelling(checkout)
    if root is None:
        pytest.skip("checkout is not inside a guarded Hermes home; layout not reproducible here")
    assert _guarded_root_spelling(checkout.parent / "manifest.json") == root, (
        "the parent probe names a guarded path — this is the failure the fixture "
        "exists to prevent"
    )


def test_fixture_keeps_payload_probes_out_of_the_guarded_root():
    """With the fixture active, no PM probe names a path inside the guarded root."""
    guarded = _guarded_real_roots_outside_checkout()
    if not guarded:
        pytest.skip("checkout is not inside a guarded Hermes home; probes have nothing to redirect")

    def _inside(path) -> bool:
        return _lexically_inside_guarded(path, guarded)

    checkout = Path(pm_paths.repo_root())
    assert _inside(checkout.parent / "manifest.json"), (
        "the probe target itself is guarded — the fixture must be the reason the "
        "assertions below pass"
    )

    # store_root() walks the same probe; it must answer without the guard firing.
    store = pm_paths.store_root()
    assert isinstance(store, Path)
    assert not _inside(store)

    # is_runtime() reads `<payload>/pm-runtime/pm-runtime.json`; the probed parent
    # is guarded, so the fixture must short-circuit to "not a resident runtime".
    assert pm_runtime._resident_runtime() is None
    assert pm_runtime.is_runtime() is False

    # _payload_manifest on a tree whose probe would land in the guarded root.
    assert pm_environments._payload_manifest(checkout) is None


def test_real_reader_still_runs_outside_the_guarded_root(tmp_path):
    """A manifest planted outside the guarded root is still read by the real code."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    # _payload_manifest looks beside the tree first (root.parent/manifest.json) and
    # requires the manifest's "repo" to name the tree, relative to the manifest dir.
    (tmp_path / "manifest.json").write_text(
        '{"repo": "checkout", "venv": "venv", "store": "store", '
        '"runtime": {"commands": {"hermes": "bin/hermes"}}}',
        encoding="utf-8",
    )
    # tmp_path is never inside the guarded root under the hermetic conftest.
    assert _guarded_root_spelling(tmp_path) is None
    payload = pm_environments._payload_manifest(checkout)
    assert payload is not None
    assert payload[1] == tmp_path
