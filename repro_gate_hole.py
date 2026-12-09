"""
Reproduction: does the *signal-initiated service-restart* path carry any owner-consent check?

The SIGUSR1 handler (`gateway.run._start_gateway_make_restart_signal_handler`) calls
`runner.request_restart(detached=False, via_service=True, initiator="SIGUSR1 ...")`
unconditionally. `request_restart` (`gateway.run_shutdown.GatewayRunner`) announces
"restart requested (service-relaunched)" and exits `SystemExit(GATEWAY_SERVICE_RESTART_EXIT_CODE=75)`
so systemd's `Restart=always`/`RestartForceExitStatus=75` relaunches it. There is NO
owner-consent (code-activation) application consulted on this path.

We reproduce the exact exit-75 handoff from `gateway.run_shutdown` with a minimal double to
show the reference path, then assert the MISSING consent guarantee. If the guard existed, the
assert fails-safe; today it is simply absent (structural hole).
"""

import asyncio

from gateway.run_shutdown import GATEWAY_SERVICE_RESTART_EXIT_CODE
import gateway.restart


def _make_signal_restart(runner):
    """Mirror of gateway.run._start_gateway_make_restart_signal_handler decision: when a
    SIGUSR1 arrives the service-restart path is chosen with via_service=True."""
    def restart_signal_handler():
        runner.requested.append(
            runner.request_restart(detached=False, via_service=True,
                                   initiator="SIGUSR1 (systemctl reload / hermes gateway restart)"))
    return restart_signal_handler


class _Runner:
    """Tracks what the service-restart path DOES and whether it EVER consulted consent."""

    def __init__(self):
        self.requested = []
        self.consent_consulted = False  # the code-activation ledger / owner application

    def request_restart(self, *, detached=False, via_service=False, initiator=""):
        # NOTE: current signature has NO consent/ledger/authorization slot. A raw `kill -USR1`
        # and a gated `systemctl reload` both land here identically.
        return {"detached": detached, "via_service": via_service, "initiator": initiator}

    # The guarantee the owner rule demands: before a service restart may proceed, a fresh owner
    # application (code-activation ledger) must be verified. The real runner has no such hook —
    # this probe is what the fix must add on the *_un*sanctioned* entry points.
    def owner_sanction_present(self):
        self.consent_consulted = True
        return False  # owner did NOT sanction (this restart)

    def check(self):
        if self.consent_consulted:
            return "consent consulted"
        return "consent NOT consulted (signal restart proceeds regardless)"


def main():
    # Exit code the service-restart handoff uses (Q4) — the designed systemd-relaunch path.
    assert GATEWAY_SERVICE_RESTART_EXIT_CODE == 75, GATEWAY_SERVICE_RESTART_EXIT_CODE

    runner = _Runner()
    handler = _make_signal_restart(runner)
    handler()

    assert runner.requested, "SIGUSR1 must trigger the service-restart request"
    call = runner.requested[0]
    print("request_restart(via_service=", call["via_service"], ")  ->  service relaunch (exit",
          GATEWAY_SERVICE_RESTART_EXIT_CODE, ")  ; consent consulted =",
          runner.consent_consulted)

    # The HOLE (red expectation): the path must consult owner consent before announcing
    # service-relaunch. It does not -> reproduction FAILS on current behaviour.
    assert runner.consent_consulted, (
        "\nRED (structural hole): the signal/service-restart path exits 75 -> systemd relaunch "
        "WITHOUT consulting any owner-consent application. `kill -USR1` and `systemctl restart` "
        "are indistinguishable from a gated `systemctl reload` (whose consent lives only in the "
        "ops ExecReload hook). Fix: gate/detect every restart entry that is NOT `systemctl reload`."
    )


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(str(exc))
        try:
            import sys
            sys.exit(1)
        except SystemExit:
            raise
