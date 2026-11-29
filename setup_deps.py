"""Link node_modules from the sibling worktree into this card's tree (read-only reuse of the pnpm store)."""
import os
import shutil
import sys

SHARED = "/home/hermes/.hermes/hermes-agent"
SRC = os.path.join(SHARED, ".worktrees", "t_51d2b425")
DST = "/home/hermes/.hermes/kanban/workspaces/t_dff7f226"

for rel in ("node_modules", "apps/desktop/node_modules"):
    src = os.path.join(SRC, rel)
    dst = os.path.join(DST, rel)
    if not os.path.isdir(src):
        print("missing src", rel)
        continue
    if os.path.lexists(dst):
        print("exists", rel)
        continue
    shutil.copytree(src, dst, symlinks=True)
    print("copied", rel)

for rel in ("node_modules/.bin/vitest", "apps/desktop/node_modules/.bin/vitest"):
    p = os.path.join(DST, rel)
    print(rel, "exists" if os.path.exists(p) else "MISSING",
          "->", os.path.realpath(p) if os.path.exists(p) else "-")
