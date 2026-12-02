"""Run every reviewer probe in this card's tree and write one combined log."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path("/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
PY = "/home/hermes/.hermes/hermes-agent/.venv/bin/python3"
PROBES = [
    "reviewer_probe_local_extension_gate",
    "reviewer_probe_mirror_extension_bypass",
    "reviewer_probe_image_caption",
    "reviewer_probe_colleague_sub",
    "reviewer_probe_filter_drop",
    "reviewer_probe_refused_outcome",
]
env = {k: v for k, v in os.environ.items()
       if k not in ("HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_DB",
                    "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE")}
env["PYTHONPATH"] = str(ROOT)
env["PYTHONDONTWRITEBYTECODE"] = "1"
out = []
for name in PROBES:
    out.append(f"########## {name}")
    r = subprocess.run([PY, str(ROOT / "evidence" / f"{name}.py")], cwd=str(ROOT),
                       env=env, capture_output=True, text=True)
    out.append(r.stdout.strip())
    if r.stderr.strip():
        out.append("STDERR: " + r.stderr.strip()[-600:])
    out.append(f"rc={r.returncode}")
(ROOT / "evidence" / "probes_all.log").write_text("\n".join(out) + "\n", encoding="utf-8")
print("\n".join(out))
