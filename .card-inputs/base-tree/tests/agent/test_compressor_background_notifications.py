"""Active-task vs background separation in the compaction summary.

A compacted conversation that receives automatic kanban/board notifications, background-process
completions or service notices during the owner's active work must keep the *active task* (the last
real owner request) as the Historical Task Snapshot and put the automatic events in a dedicated
``## Background Notifications`` section — never fold a card event into the active task.

Two fixtures:
  1. disk-work conversation that receives kanban card events mid-way (the reported regression);
  2. a disk-work conversation with no board events (board-free, background still carried / "None.").

The compressor must extract the active task from the last *owner* request, not the last-in-time
message from any source.
"""

from unittest.mock import patch

from agent.context_compressor import (
    ContextCompressor,
    HISTORICAL_TASK_HEADING,
    _BACKGROUND_NOTIFICATION_HEADING,
    _build_background_notifications_section,
)

_KANBAN_GUIDANCE = (
    "This is an automatic task-status notification, not a request to decompose the task again. "
    "Inspect the current board before creating follow-up tasks; do not recreate tasks or graphs "
    "that already exist."
)


def _kanban_event(task_id: str, title: str) -> dict:
    return {
        "role": "user",
        "content": (
            f"[kanban] Task {task_id} completed.\nTitle: {title}\n\n"
            "Check the result or decide the next step.\n" + _KANBAN_GUIDANCE
        ),
    }


def _disk_work_fixture_with_board_events():
    """Owner asks about disk cleanup; kanban card events arrive after the real request."""
    return [
        {"role": "user", "content": "найди какие файлы реально ненужные, но наши кроны по очистке диска их упускают"},
        {"role": "assistant", "content": "сейчас проверю кроны и найду упущенные файлы"},
        _kanban_event("t_1", "Уборка: закрыть классы мусора вне покрытия"),
        _kanban_event("t_2", "Ретривал-only по умолчанию: граф сущностей"),
    ]


def _disk_work_fixture_without_board_events():
    """Owner asks about disk cleanup and nothing else arrives from the board."""
    return [
        {"role": "user", "content": "найди какие файлы реально ненужные, но наши кроны по очистке диска их упускают"},
        {"role": "assistant", "content": "сейчас проверю кроны и найду упущенные файлы"},
    ]


def _snapshot(messages):
    return ContextCompressor._latest_user_task_snapshot.__func__(ContextCompressor, messages)


def test_active_task_stays_disk_work_when_board_events_follow():
    """The latest kanban event must not hijack the active task; it lands in the background section."""
    snap = _snapshot(_disk_work_fixture_with_board_events())
    assert snap is not None
    assert "кроны по очистке диска" in snap
    assert "[kanban] Task t_" not in snap
    assert "очистке диска" in snap


def test_background_section_carries_board_events_not_active_task():
    """Board events arrive as a populated background section, quoted, clearly marked as machine notices."""
    section = _build_background_notifications_section(_disk_work_fixture_with_board_events())
    assert _BACKGROUND_NOTIFICATION_HEADING in section
    assert "[kanban] Task t_1 completed." in section
    assert "[kanban] Task t_2 completed." in section
    assert "not the user's active request" in section


def test_background_section_present_nonempty_without_board_events():
    """A board-free conversation yields a present, non-empty background section while still anchoring the active task."""
    section = _build_background_notifications_section(_disk_work_fixture_without_board_events())
    assert _BACKGROUND_NOTIFICATION_HEADING in section
    assert "None." in section
    snap = _snapshot(_disk_work_fixture_without_board_events())
    assert snap is not None
    assert "кроны по очистке диска" in snap


def test_fallback_summary_separates_active_task_and_background():
    """The deterministic fallback keeps the disk ask as active and card events in the background heading."""
    with patch("agent.context_compressor.get_model_context_length", return_value=100000):
        c = ContextCompressor(model="test", quiet_mode=True)
    summary = c._build_static_fallback_summary(_disk_work_fixture_with_board_events())
    assert HISTORICAL_TASK_HEADING in summary
    assert "кроны по очистке диска" in summary
    assert "[kanban] Task t_2 completed." in summary
    assert _BACKGROUND_NOTIFICATION_HEADING in summary
    # The active-task line names the disk work, not a kanban event.
    task_line = next(
        line for line in summary.splitlines()
        if line.startswith("## Historical")
    )
    assert "kanban" not in task_line


def test_grounded_snapshot_uses_owner_request_not_latest_notification():
    """Grounding pins the Historical Task Snapshot to the owner request when events follow it."""
    grounded = ContextCompressor._ground_historical_task_snapshot(
        f"{HISTORICAL_TASK_HEADING}\nUser asked: x\n\n",
        _disk_work_fixture_with_board_events(),
    )
    assert "кроны по очистке диска" in grounded
