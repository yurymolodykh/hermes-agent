#!/usr/bin/env python3
"""Refuse to delete a module that something still imports.

The 22.11.2026 incident was not a copy-policy failure in the end: a cleanup
script selected files by name and deleted 28 *working* modules, leaving 21
dangling imports and a broken build. The rule that would have caught it is
cheap and mechanical, so it lives here as a tool rather than as a warning in a
document:

    python3 import_guard.py --repo PATH [--deleted f1 f2 ...] [--json]

Two modes:

  ``--deleted``  check the named paths; report every reference to them that
                 survives anywhere in the scanned trees (the pre-commit gate:
                 a module may only go when its references go with it).

  (no args)      scan the repository for references that point at paths which
                 do not exist on disk (a live dangling-import audit).

Exit code 1 when anything is dangling, 0 when clean — usable in CI and in a
worker's own self-check before it commits.

Scan mode accepts a baseline (``--baseline``, default
``scripts/import_guard_baseline.json``): the eval probes and build-time fixtures
listed there import modules that are generated at run time or live outside the
tree, so they are recorded with a reason instead of being re-reported on every
run — and anything NOT in the baseline still fails. ``--write-baseline``
rewrites the file, so accepting a new finding is a visible, reviewable commit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".jsx", ".py", ".css", ".json", ".yaml", ".yml"}
# Files that are not source but ARE imported by name: an asset in `src/assets/`
# is reached as `@/assets/x.webp`, and a stylesheet as `./styles.css`. Leaving
# them out of the index made every asset import look dangling.
ASSET_SUFFIXES = {".webp", ".png", ".svg", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".mp4", ".webm"}
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "out",
    ".worktrees", ".mypy_cache", ".pytest_cache", ".ruff_cache", "coverage",
}

# Import/require/reference shapes worth resolving. Kept deliberately narrow:
# a guard that cries on strings is worse than no guard.
_PATTERNS = (
    re.compile(r"""(?:from|import)\s+['"]([^'"]+)['"]"""),            # from '@/lib/x'
    re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)"""),             # require('./x')
    re.compile(r"""(?:import|require)\(\s*['"]([^'"]+)['"]\s*\)"""),  # dynamic import('@/lib/x')
)


def _stem(rel: str) -> str:
    """Strip a source extension, including the ``.d.ts`` declaration suffix."""
    return re.sub(r"(?:\.d)?\.(?:ts|tsx|js|mjs|cjs|jsx|py|css|webp|png|svg)$", "", rel)


def _aliases(rel: str) -> set[str]:
    """Every spelling a reference in the tree could plausibly use for ``rel``.

    ``@`` is the bundler alias for an app's ``src`` directory, so
    ``apps/desktop/src/lib/update-copy.ts`` answers to ``@/lib/update-copy`` and
    ``web/src/i18n/index.ts`` to ``@/i18n`` (a directory import resolves to its
    ``index``). ``~`` is the same alias in the web app, and a non-source asset
    keeps its extension (``@/assets/x.webp``). Both are emitted.
    """
    stem = _stem(rel)
    name = Path(stem).name
    out = {stem, "./" + stem, rel, name}
    if rel.endswith(".d.ts"):
        out.add(stem + ".d")          # a type-only import is written '@/global.d'
    if "/src/" in "/" + stem:
        tail = stem.split("/src/", 1)[1]
        for prefix in ("@/", "~/", "./"):
            out.add(prefix + tail)
            if tail.endswith("/index"):
                out.add(prefix + tail[: -len("/index")])
            if Path(rel).suffix not in (".ts", ".tsx", ".js", ".mjs", ".jsx", ".py"):
                out.add(prefix + rel.split("/src/", 1)[1])
            # `import type ... from '@/global.d'` names the declaration file with
            # its `.d` suffix: without this the alias reads as dangling.
            if rel.endswith(".d.ts"):
                out.add(prefix + tail + ".d")
    return {a for a in out if a}


def _iter_files(root: Path, suffixes: set[str] | None = None):
    wanted = suffixes or SOURCE_SUFFIXES
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if Path(name).suffix in wanted:
                yield Path(dirpath) / name


def _strip_self(rel: str) -> str:
    return _stem(rel)


def check_deleted(repo: Path, deleted: list[str]) -> list[dict]:
    """Every surviving reference to a path that is going away."""
    keys: dict[str, str] = {}
    for rel in deleted:
        for spelling in _aliases(rel):
            keys[spelling] = rel
    hits: list[dict] = []
    for path in _iter_files(repo):
        rel_self = str(path.relative_to(repo))
        if _strip_self(rel_self) in {_strip_self(d) for d in deleted}:
            continue  # the file itself is being removed
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern in _PATTERNS:
                for match in pattern.finditer(line):
                    target = match.group(1)
                    for key, rel in keys.items():
                        if target == key or target.startswith(key + "/") or _stem(target) == key:
                            hits.append({
                                "ref_file": rel_self, "line": lineno,
                                "import": target, "resolves_to": rel,
                            })
    return hits


_LOCAL_PREFIXES = ("@/", "~/", "./", "../", ".")


def _is_local(target: str) -> bool:
    """``@/lib/x`` is an alias; ``@hermes/shared`` is a workspace package.

    Treating a scoped package as a path produces hundreds of "dangling" hits
    that resolve through node_modules — noise that would get the guard switched
    off. Only the three alias forms and relative paths are resolved here.
    """
    return target.startswith("@/") or target.startswith("~/") or target.startswith(".")


def _resolve_relative(base: Path) -> bool:
    """Resolve a relative specifier the way TypeScript/Node do."""
    candidates = [base]
    # TS lets a source file import its sibling with the emitted extension:
    # ``./gateway-events.js`` in a .ts file means gateway-events.ts.
    for emitted, source in ((".js", ".ts"), (".js", ".tsx"), (".mjs", ".mts"),
                            (".jsx", ".tsx"), (".cjs", ".cts")):
        if base.suffix == emitted:
            candidates.append(base.with_suffix(source))
    for cand in candidates:
        if cand.exists():
            return True
        for ext in (".ts", ".tsx", ".d.ts", ".js", ".mjs", ".cjs", ".jsx", ".py",
                    ".css", ".json", ".jsonl", ".yaml", ".md", ".webp", ".png", ".svg"):
            if (cand.parent / (cand.name + ext)).exists():
                return True
            if cand.is_dir() and (cand / ("index" + ext)).exists():
                return True
    return False


def _resolves(target: str, importer: Path, repo: Path, live_aliases: set[str]) -> bool:
    """Does ``target`` resolve to a file that exists?

    Two mechanisms, matching what the bundlers actually do:

    * relative specifiers resolve against the importing file (and, because tests
      often write a repo-root-relative path as a string, against the repo root);
    * ``@/`` and ``~/`` are aliases for some app's ``src``. A monorepo has several
      such roots and a probe may live outside all of them, so the alias is matched
      against aliases generated from every real file instead of one guessed root.
    """
    target = target.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if target.startswith("."):
        return (_resolve_relative((importer.parent / target).resolve())
                or _resolve_relative((repo / target).resolve()))
    if target.startswith(("@/", "~/")):
        return target in live_aliases or _stem(target) in live_aliases
    return True


_JS_SUFFIXES = {".ts", ".tsx", ".js", ".mjs", ".cjs", ".jsx"}


def check_dangling(repo: Path) -> list[dict]:
    """References in the tree that point at a file nobody has.

    Only JS/TS importers are examined: in a ``.py`` file the same words are
    usually a string literal (a test asserting on a path), and counting those
    would bury the real danglers. ``--deleted`` mode still scans every source
    type, because a deletion has to be checked wherever a reference can live.
    """
    live_aliases: set[str] = set()
    for path in _iter_files(repo, SOURCE_SUFFIXES | ASSET_SUFFIXES):
        live_aliases |= _aliases(str(path.relative_to(repo)))
    dangling: list[dict] = []
    for path in _iter_files(repo):
        if path.suffix not in _JS_SUFFIXES:
            continue
        rel_self = str(path.relative_to(repo))
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            # Only lines that are actually imports: a path inside a
            # writeFileSync string is data, not a dependency, and counting those
            # buries the real findings under noise.
            if not (stripped.startswith(("import ", "import{", "} from ", "require(",
                                         "const ", "let ", "var ", "export "))
                    or " require(" in line):
                continue
            for pattern in _PATTERNS:
                for match in pattern.finditer(line):
                    target = match.group(1)
                    if not _is_local(target):
                        continue  # bare or scoped package: resolves through node_modules
                    if _resolves(target, path, repo, live_aliases):
                        continue
                    dangling.append({"ref_file": rel_self, "line": lineno, "import": target})
    return dangling


def staged_deletions(repo: Path) -> list[str]:
    """Paths staged for deletion, as git sees them (pre-commit gate)."""
    import subprocess

    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "diff", "--cached", "--diff-filter=D",
             "--name-only", "--no-renames"],
            capture_output=True, text=True, check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def _baseline_key(hit: dict) -> str:
    """A finding's identity, line-independent: the file moved, the coupling did not."""
    return f"{hit['ref_file']} {hit['import']}"


def read_baseline(path: Path) -> dict[str, str]:
    """``{key: reason}`` of findings that are known and accepted."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    entries = raw.get("accepted", raw) if isinstance(raw, dict) else {}
    return {str(k): str(v) for k, v in entries.items()} if isinstance(entries, dict) else {}


def write_baseline(path: Path, hits: list[dict], previous: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    accepted = {}
    for hit in hits:
        key = _baseline_key(hit)
        # Keep a written reason; a NEW finding needs one added by hand, which is
        # the point — accepting it has to be a deliberate, reviewable act.
        accepted[key] = previous.get(key, "TODO: say why this reference has no file on disk")
    path.write_text(json.dumps({"accepted": dict(sorted(accepted.items()))},
                               ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--deleted", nargs="*", default=None,
                    help="repository-relative paths about to be removed")
    ap.add_argument("--staged", action="store_true",
                    help="check the deletions staged in the index (pre-commit gate)")
    ap.add_argument("--baseline", default=None,
                    help="scan-mode baseline of accepted findings (default: "
                         "<repo>/scripts/import_guard_baseline.json)")
    ap.add_argument("--write-baseline", action="store_true",
                    help="record the current scan findings as accepted")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"not a directory: {repo}", file=sys.stderr)
        return 2

    baseline_path = Path(args.baseline) if args.baseline else (
        repo / "scripts" / "import_guard_baseline.json")

    deleted = list(args.deleted or [])
    if args.staged:
        staged = staged_deletions(repo)
        if not staged:
            payload = {"mode": "staged", "repo": str(repo), "deleted": [],
                       "dangling": [], "verdict": "SAFE", "note": "no staged deletions"}
            print(json.dumps(payload, ensure_ascii=False, indent=1) if args.json else payload["verdict"])
            return 0
        deleted = staged

    if deleted:
        hits = check_deleted(repo, deleted)
        payload = {"mode": "deleted", "repo": str(repo), "deleted": deleted,
                   "dangling": hits, "verdict": "SAFE" if not hits else "DO_NOT_DELETE"}
    else:
        hits = check_dangling(repo)
        if args.write_baseline:
            write_baseline(baseline_path, hits, read_baseline(baseline_path))
        accepted = read_baseline(baseline_path)
        known = [h for h in hits if _baseline_key(h) in accepted]
        hits = [h for h in hits if _baseline_key(h) not in accepted]
        payload = {"mode": "scan", "repo": str(repo), "dangling": hits,
                   "baseline": str(baseline_path), "accepted_known": len(known),
                   "verdict": "OK_NO_DANGLING_IMPORTS" if not hits else "DANGLING_IMPORTS"}

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        print(payload["verdict"])
        for h in hits[:50]:
            print(f'  {h["ref_file"]}:{h["line"]}  ->  {h["import"]}')
        if len(hits) > 50:
            print(f"  … {len(hits) - 50} more")
        if payload.get("accepted_known"):
            print(f"  ({payload['accepted_known']} known-and-accepted in {payload['baseline']})")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
