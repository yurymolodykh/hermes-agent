"""Gate: a module may not be deleted while something still imports it.

The 22.11.2026 incident deleted 28 working modules named ``*-copy.ts`` by
pattern and left 21 imports pointing at nothing; the tree no longer built.
``scripts/import_guard.py`` is the mechanical check that would have stopped it,
wired into the pre-commit hook (``lefthook.yml``) so the next deletion is
checked before it lands rather than after.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GUARD = REPO / "scripts" / "import_guard.py"


def _run(*args: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, str(GUARD), "--json", *args],
                          capture_output=True, text=True, check=False)
    return proc.returncode, json.loads(proc.stdout or "{}")


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "apps" / "desktop" / "src" / "lib").mkdir(parents=True)
    (root / "apps" / "desktop" / "src" / "components").mkdir(parents=True)
    (root / "apps" / "desktop" / "src" / "lib" / "error-surface-copy.ts").write_text(
        "export const errorCardText = 1\n", encoding="utf-8")
    (root / "apps" / "desktop" / "src" / "components" / "msg.tsx").write_text(
        "import { errorCardText } from '@/lib/error-surface-copy'\n", encoding="utf-8")
    return root


def test_deleting_an_imported_module_is_refused(tmp_path):
    root = _tree(tmp_path)
    code, out = _run("--repo", str(root), "--deleted",
                     "apps/desktop/src/lib/error-surface-copy.ts")
    assert out["verdict"] == "DO_NOT_DELETE"
    assert code == 1
    assert {row["resolves_to"] for row in out["dangling"]} == {
        "apps/desktop/src/lib/error-surface-copy.ts"}


def test_the_referrer_is_named_with_its_line(tmp_path):
    root = _tree(tmp_path)
    _code, out = _run("--repo", str(root), "--deleted",
                      "apps/desktop/src/lib/error-surface-copy.ts")
    assert [(r["ref_file"], r["line"]) for r in out["dangling"]] == [
        ("apps/desktop/src/components/msg.tsx", 1)]


def test_an_unimported_module_may_go(tmp_path):
    root = _tree(tmp_path)
    (root / "apps" / "desktop" / "src" / "lib" / "unused-copy.ts").write_text(
        "export const x = 1\n", encoding="utf-8")
    code, out = _run("--repo", str(root), "--deleted",
                     "apps/desktop/src/lib/unused-copy.ts")
    assert (out["verdict"], code) == ("SAFE", 0)


def test_the_incident_modules_are_still_referenced_in_the_real_tree():
    """The regression sensor: these are the modules the cleanup deleted.

    They are imported by the desktop and web apps, so the guard must refuse to
    let them go. If this ever returns SAFE, either the modules were removed
    together with their references (fine, but then this test should be updated
    deliberately) or the resolver silently stopped working.
    """
    modules = [
        "apps/desktop/src/lib/error-surface-copy.ts",
        "apps/desktop/src/lib/update-copy.ts",
        "web/src/lib/chat-copy-last.ts",
        "web/src/lib/pty-close-copy.ts",
    ]
    code, out = _run("--repo", str(REPO), "--deleted", *modules)
    assert out["verdict"] == "DO_NOT_DELETE", out
    assert code == 1
    referenced = {row["resolves_to"] for row in out["dangling"]}
    assert "apps/desktop/src/lib/error-surface-copy.ts" in referenced
    assert "apps/desktop/src/lib/update-copy.ts" in referenced


def test_staged_mode_reports_safe_when_nothing_is_staged(tmp_path):
    import subprocess as sp

    root = _tree(tmp_path)
    sp.run(["git", "init", "-q"], cwd=root, check=True)
    sp.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
    sp.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    sp.run(["git", "add", "-A"], cwd=root, check=True)
    sp.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    code, out = _run("--repo", str(root), "--staged")
    assert (out["verdict"], code) == ("SAFE", 0)

    sp.run(["git", "rm", "-q", "apps/desktop/src/lib/error-surface-copy.ts"], cwd=root, check=True)
    code, out = _run("--repo", str(root), "--staged")
    assert out["verdict"] == "DO_NOT_DELETE"
    assert out["deleted"] == ["apps/desktop/src/lib/error-surface-copy.ts"]
