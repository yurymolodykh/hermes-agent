"""The progress anchor must not lie to the idle guard.

Regression for the 12.12.2026 overnight stall: ``maybe_record_progress`` wrote the
anchor once at run start (``last_tool`` empty) and then honoured a 600 s cadence,
while the idle guard read that same anchor and ended the run as ``no_progress`` at
600 s. Every run longer than ten minutes died, including the card tasked with
fixing it.
"""

from __future__ import annotations

import json

import pytest

from agent import kanban_progress as kp


@pytest.fixture(autouse=True)
def _clean_state():
    kp._LAST.clear()
    kp._LAST_HAD_TOOL.clear()
    yield
    kp._LAST.clear()
    kp._LAST_HAD_TOOL.clear()


def _state(workspace):
    return json.loads((workspace / kp.STATE_REL).read_text(encoding="utf-8"))


def test_first_tool_round_reaches_the_anchor_immediately(tmp_path):
    """Run start writes ``last_tool: null``; the first tool round must land at once."""
    first = kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=1, step=0, last_tool=None
    )
    assert first is not None, "run start still writes the anchor"

    second = kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=1, step=1, last_tool="terminal"
    )
    assert second is not None, "the first tool round bypasses the 600 s cadence"
    assert _state(tmp_path)["last_tool"] == "terminal"

    # With a tool round recorded, the ordinary cadence is back in force.
    assert kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=1, step=2, last_tool="terminal"
    ) is None


def test_resumed_card_counts_steps_from_this_attempt(tmp_path):
    """A resumed card inherits step 191; five more raw steps must still trigger a write."""
    # Anchor left behind by the previous attempt.
    kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=1, step=191, last_tool="terminal"
    )
    kp._LAST.clear()
    kp._LAST_HAD_TOOL.clear()

    first = kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=2, step=0, last_tool=None
    )
    assert first is not None
    assert _state(tmp_path)["step"] == 191, "the effective step still continues the numbering"

    assert kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=2, step=1, last_tool="terminal"
    ) is not None

    for step in range(2, 6):
        assert kp.maybe_record_progress(
            workspace=tmp_path, task_id="t_x", run_id=2, step=step, last_tool="terminal"
        ) is None, f"step {step} is inside the cadence"

    assert kp.maybe_record_progress(
        workspace=tmp_path, task_id="t_x", run_id=2, step=6, last_tool="terminal"
    ) is not None, "five raw steps after the last write is a checkpoint on a resumed card"


def test_guard_reads_the_written_tool_round(tmp_path):
    """End to end: the anchor the writer leaves makes the guard say 'working'."""
    from hermes_cli.kanban_run_progress import had_tool_progress

    kp.maybe_record_progress(workspace=tmp_path, task_id="t_y", run_id=7, step=0, last_tool=None)
    assert had_tool_progress(tmp_path, 7) is False

    kp.maybe_record_progress(workspace=tmp_path, task_id="t_y", run_id=7, step=1, last_tool="terminal")
    assert had_tool_progress(tmp_path, 7) is True
