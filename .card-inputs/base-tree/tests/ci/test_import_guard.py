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


def test_an_imported_asset_is_tracked_like_any_module(tmp_path):
    """`@/assets/x.webp` and `./styles.css` are imports too.

    Scanning only source suffixes put assets outside the index, so deleting a
    referenced image or stylesheet answered SAFE. Both spellings must resolve.
    """
    root = _tree(tmp_path)
    assets = root / "apps" / "desktop" / "src" / "assets"
    assets.mkdir(parents=True)
    (assets / "feature.webp").write_bytes(b"RIFF")
    (root / "apps" / "desktop" / "src" / "styles.css").write_text("body{}", encoding="utf-8")
    (root / "apps" / "desktop" / "src" / "components" / "art.tsx").write_text(
        "import art from '@/assets/feature.webp'\nimport '@/styles.css'\n", encoding="utf-8")

    for target in ("apps/desktop/src/assets/feature.webp", "apps/desktop/src/styles.css"):
        code, out = _run("--repo", str(root), "--deleted", target)
        assert out["verdict"] == "DO_NOT_DELETE", (target, out)
        assert code == 1


def test_a_type_only_alias_to_a_declaration_file_resolves(tmp_path):
    """`import type … from '@/global.d'` names global.d.ts — not a dangling ref."""
    root = _tree(tmp_path)
    (root / "apps" / "desktop" / "src" / "global.d.ts").write_text(
        "declare global { interface Window { x: 1 } }\n", encoding="utf-8")
    (root / "apps" / "desktop" / "src" / "components" / "dlg.tsx").write_text(
        "import type { P } from '@/global.d'\n", encoding="utf-8")
    code, out = _run("--repo", str(root))
    assert out["verdict"] == "OK_NO_DANGLING_IMPORTS", out
    assert code == 0


def test_the_baseline_accepts_recorded_findings_only(tmp_path):
    """A baseline is a written exception list, not an off switch."""
    root = _tree(tmp_path)
    (root / "apps" / "desktop" / "src" / "components" / "gone.tsx").write_text(
        "import { a } from '@/lib/removed'\n", encoding="utf-8")
    baseline = root / "scripts" / "import_guard_baseline.json"
    baseline.parent.mkdir()

    code, out = _run("--repo", str(root))
    assert (out["verdict"], code) == ("DANGLING_IMPORTS", 1)

    _run("--repo", str(root), "--write-baseline")
    code, out = _run("--repo", str(root))
    assert (out["verdict"], out["accepted_known"], code) == ("OK_NO_DANGLING_IMPORTS", 1, 0)

    # A NEW dangling import still fails even with the baseline present.
    (root / "apps" / "desktop" / "src" / "components" / "newbad.tsx").write_text(
        "import { b } from '@/lib/never-existed'\n", encoding="utf-8")
    code, out = _run("--repo", str(root))
    assert out["verdict"] == "DANGLING_IMPORTS"
    assert [h["import"] for h in out["dangling"]] == ["@/lib/never-existed"]


def test_every_baseline_entry_carries_a_reason():
    """An accepted finding without a reason is a silent permission slip."""
    baseline = json.loads((REPO / "scripts" / "import_guard_baseline.json").read_text(encoding="utf-8"))
    accepted = baseline["accepted"]
    assert accepted, "the baseline must not be empty by accident"
    unexplained = [k for k, why in accepted.items() if not why.strip() or why.startswith("TODO")]
    assert unexplained == []
