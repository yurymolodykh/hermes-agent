"""Mutation probe on the live-board copy: turn prose parsing off, criterion 4.a must flip.

Runs the same acceptance script with ``reported_prose_commits`` replaced by "always empty".
Expected: the phantom card closes (CRIT4a: False) — proving the new prose path is what
refuses it.
"""

import runpy
import sys

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db_code_guards as guards

guards.reported_prose_commits = lambda text, field="result": []

runpy.run_path(
    "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard/scratch_acceptance_prose_board_copy.py",
    run_name="__main__",
)
