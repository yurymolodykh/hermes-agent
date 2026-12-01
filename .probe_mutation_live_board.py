"""Mutation evidence: with prose parsing disabled, the live-board replay must let the
phantom card close (criterion 4 goes red, not just the unit test)."""

import sys

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db_code_guards as guards  # noqa: E402

guards.reported_prose_commits = lambda text, field="result": []  # MUTATION: prose off
print("mutation: reported_prose_commits -> [] always")
exec(compile(open(
    "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard/"
    "scratch_acceptance_prose_board_copy.py").read(),
    "scratch_acceptance_prose_board_copy.py", "exec"))
