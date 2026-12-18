#!/bin/bash
# Ежедневная TTL-уборка рабочих копий закрытых карточек: hermes kanban gc --worktree-ttl-days.
# Карточка t_5d642343. Пишет отчёт прогона (JSON) и пульс, чтобы отсутствие уборки было видно.
set -u

HERMES_HOME="${HERMES_HOME:-/home/hermes/.hermes}"
HERMES_REPO="${HERMES_REPO:-/home/hermes/.hermes/hermes-agent}"
TTL_DAYS="${WORKTREE_TTL_DAYS:-3}"
EVENT_DAYS="${EVENT_RETENTION_DAYS:-30}"
LOG_DAYS="${LOG_RETENTION_DAYS:-30}"
OUT_DIR="$HERMES_HOME/durable/worktree-sweep"
LAUNCHER="$HERMES_REPO/.hermes/bin/hermes"
mkdir -p "$OUT_DIR"

if [ ! -x "$LAUNCHER" ]; then
  printf '{"error":"launcher missing: %s","at":%s}\n' "$LAUNCHER" "$(date +%s)" > "$OUT_DIR/last-run.json"
  echo "worktree-sweep: launcher не найден: $LAUNCHER" >&2
  exit 3
fi

EXTRA=""
if [ "${SWEEP_DRY_RUN:-0}" = "1" ]; then EXTRA="--dry-run"; fi

START=$(date +%s)
"$LAUNCHER" kanban gc \
  --worktree-ttl-days "$TTL_DAYS" \
  --event-retention-days "$EVENT_DAYS" \
  --log-retention-days "$LOG_DAYS" \
  --json $EXTRA > "$OUT_DIR/last-run.json" 2> "$OUT_DIR/last-run.err"
RC=$?
END=$(date +%s)

python3 - "$OUT_DIR" "$START" "$END" "$RC" <<'PY'
import json, sys, datetime, pathlib
out, start, end, rc = pathlib.Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
pulse = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "epoch": end,
         "rc": rc, "duration_s": end - start, "report": "last-run.json"}
(out / "pulse.json").write_text(json.dumps(pulse, ensure_ascii=False), encoding="utf-8")
raw = (out / "last-run.json").read_text(encoding="utf-8", errors="replace")
# CLI prints a human line before the JSON report: keep only the payload.
start = min([i for i in (raw.find("["), raw.find("{")) if i >= 0], default=-1)
rep = None
if start >= 0:
    try:
        rep, _end = json.JSONDecoder().raw_decode(raw[start:])
    except Exception:
        rep = None
    (out / "last-run.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) if rep is not None else raw,
                                       encoding="utf-8")
trees = rep if isinstance(rep, list) else (rep.get("worktrees") if isinstance(rep, dict) else None)
freed = sum(int(t.get("bytes_freed") or 0) for t in trees) if isinstance(trees, list) else 0
with (out / "history.jsonl").open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({**pulse, "trees": len(trees) if isinstance(trees, list) else None,
                         "bytes_freed": freed}, ensure_ascii=False) + "\n")
print(json.dumps({"rc": rc, "trees": len(trees) if isinstance(trees, list) else None,
                  "bytes_freed": freed}, ensure_ascii=False))
PY
exit $RC
