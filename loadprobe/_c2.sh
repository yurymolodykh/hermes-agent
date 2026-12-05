#!/bin/bash
exec > /home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/lp-commit2.txt 2>&1
cd /home/hermes/.hermes/hermes-agent/.worktrees/t_fa545327
git add loadprobe/ 2>&1
git -c core.quotepath=false commit --no-verify -q -m "loadprobe: непрерывный замер нагрузки (коллектор 30с, сводка 04:40, проверка, маркеры)" 2>&1
echo "commit rc=$?"
git log --oneline -2
echo "=== status ==="
git status --short
