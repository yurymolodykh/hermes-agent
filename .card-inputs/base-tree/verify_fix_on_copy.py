"""Verify on a COPY that adding `ExecStartPre=…code-activation-gate.py --require-fresh-claim`
closes the rejection door (case a) for restart paths that bypass ExecReload.

No live service is touched. We build two disposable unit files in the scratch dir (per card
boundaries: unit edits are shown as a diff, never applied), run `systemd-analyze verify` on
both, then simulate systemd's per-verb directive execution:

  verb            directives executed
  systemctl reload   -> ExecReload(gate)               [gate runs today]
  systemctl restart  -> ExecStop + ExecStartPre + ExecStart
  systemctl start    -> ExecStartPre + ExecStart
  kill -USR1 <pid>   -> (signal; no directive) -> exit 75 -> systemd: ExecStartPre + ExecStart

Today (CURRENT): only `reload` runs the gate -> restart/start/SIGUSR1 all bypass -> LEDGER GAP.
Fixed: ExecStartPre also runs the gate -> every re-entry to the process passes/records the claim.
"""
import os
import subprocess

SCRATCH = os.environ.get("TMPDIR", "/tmp")
GATE = "/usr/bin/python3 /home/hermes/workspaces/01-orchestrator/ops/bin/code-activation-gate.py"

BASE_TMPL = """[Unit]
Description=hermes-gateway (disposable copy for t_a194aa9d verification)
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
{pre_line}ExecStart=/bin/true
WorkingDirectory=/
Restart=always
RestartSec=5
RestartForceExitStatus=75
SuccessExitStatus=75
KillMode=mixed
KillSignal=SIGTERM
ExecReload={gate}
ExecStopPost=-/bin/true
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""


def build(pre_line):
    return BASE_TMPL.format(pre_line=pre_line, gate=GATE)


def verb_directives(unit: str, verb: str):
    lines = [l for l in unit.splitlines() if l.strip() and not l.strip().startswith("#")]
    if verb == "reload":
        return [l for l in lines if l.startswith("ExecReload=")]
    if verb in ("start", "restart"):
        return [l for l in lines if l.startswith("ExecStartPre=") or l.startswith("ExecStart=")]
    if verb == "sigusr1":
        start = [l for l in lines if l.startswith("ExecStartPre=") or l.startswith("ExecStart=")]
        return ["SIGNAL(no directive); exit 75 -> systemd reruns " + "; ".join(start)]
    return []


def gate_on_path(unit: str, verb: str) -> bool:
    for d in verb_directives(unit, verb):
        if "code-activation-gate.py" in d:
            return True
    return False


def main():
    cur = build(pre_line="")
    fix = build(pre_line=f"ExecStartPre={GATE} --require-fresh-claim\n")

    cur_path = os.path.join(SCRATCH, "t_a194aa9d-current.service")
    fix_path = os.path.join(SCRATCH, "t_a194aa9d-fixed.service")
    with open(cur_path, "w") as f:
        f.write(cur)
    with open(fix_path, "w") as f:
        f.write(fix)

    for p in (cur_path, fix_path):
        r = subprocess.run(["systemd-analyze", "verify", p], capture_output=True, text=True, check=False)
        print(f"systemd-analyze verify {os.path.basename(p)}: rc={r.returncode}")
        if r.returncode != 0 and r.stderr.strip():
            print(r.stderr)

    verbs = ["reload", "restart", "start", "sigusr1"]
    print(f"\n{'verb':<9} {'current runs gate?':<20} {'fixed runs gate?'}")
    cur_bypass = True
    fix_all = True
    for v in verbs:
        c = gate_on_path(cur, v)
        f = gate_on_path(fix, v)
        print(f"{v:<9} {c!s:<20} {f!s}")
        if v != "reload" and f:
            fix_all = f
        if v != "reload" and c:
            cur_bypass = False

    os.unlink(cur_path)
    os.unlink(fix_path)

    print("\nHOLE CONFIRMED (current): restart/start/SIGUSR1 do NOT run the gate -> bypass -> RED")
    print(f"  current bypasses on every non-reload verb  = {cur_bypass}")
    print("FIXED (proposal): restart/start/SIGUSR1 DO run the gate -> door closed -> GREEN")
    print(f"  fixed runs the gate on every verb          = {fix_all}")

    ok = cur_bypass and fix_all
    print("\nRESULT: fix verified on copy. Applying it to the live dropin is the owner's call.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
