"""Prove the worker spawn scope really carries a lower scheduling priority.

Runs the production argv builder from this worktree against the real user systemd,
then reads the child's own ``Nice`` back — cgroup properties are not trusted here
(the user manager has no ``cpu`` controller, so CPUWeight is inert).
"""
import os
import subprocess
import sys

sys.path.insert(0, ".")

import tools.process_registry as pr

print("TERMINAL_LOCAL_CPU_NICE override:", os.environ.get("TERMINAL_LOCAL_CPU_NICE"))
print("_worker_cpu_nice():", pr._worker_cpu_nice())

argv = pr._systemd_scope_argv(
    "/usr/bin/systemd-run", "hermes-worker-probe-t_f1ae9429",
    "/bin/sh", "-c", "grep -E '^(Name|Pid):' /proc/self/status; python3 -c 'import os;print(\"child nice =\", os.nice(0))'",
)
print("argv:", " ".join(argv))
check = subprocess.run(argv, capture_output=True, text=True, timeout=60)
print("rc:", check.returncode)
print("stdout:", check.stdout.strip())
print("stderr:", check.stderr.strip()[:400])

parent_nice = os.nice(0)
print("parent (gateway-equivalent) nice:", parent_nice)
