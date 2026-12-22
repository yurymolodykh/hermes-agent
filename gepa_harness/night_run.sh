#!/usr/bin/env bash
# Ночной прогон GEPA по всей библиотеке навыков на t480s (letovo deepseek-v4-flash).
# Запуск: GEPA_WORKERS=4 bash /home/hermes/gepa-library-harness/night_run.sh
#
# 1) Датасеты: генерация на всю библиотеку (готовые пропускаются — докатка).
# 2) Прогон run_library.py по полному CSV с --skip-done (докатка после обрыва).
# 3) Gate-стадия кандидатов штатным валидатором на t480s (gate_stage.py).
#
# Библиотека навыков (/home/hermes/.hermes/shared-skills) читается только на
# чтение; шлюз и локальный инференс не затрагиваются.
set -uo pipefail
HARNESS="${GEPA_HARNESS:-/home/hermes/gepa-library-harness}"
SKILLS="${GEPA_SKILLS:-/home/hermes/.hermes/shared-skills}"
PY="$HARNESS/venv/bin/python3.14"
N_WORKERS="${GEPA_WORKERS:-4}"          # 2–4 параллельных воркера (429/5xx — пауза внутри)
MAX_METRIC_CALLS="${GEPA_MAX_METRIC_CALLS:-24}"
TIME_CAP="${GEPA_TIME_CAP:-600}"        # лимит секунд на навык
TOKEN_CAP="${GEPA_TOKEN_CAP:-150000}"   # лимит токенов на навык
export GEPA_MODEL_URL="${GEPA_MODEL_URL:-https://llm.letovo.site/openai/chat/completions}"
export GEPA_MODEL="${GEPA_MODEL:-deepseek-v4-flash}"
# ключ LETOVO_LLM_API_KEY каркас читает из окружения или /home/hermes/.hermes/.env

cd "$HARNESS"
mkdir -p datasets runs logs

# --- полный список всех навыков (без .archive) ---
ALL_CSV="$HARNESS/all_skills.csv"
(
  echo "id,path,dataset_json"
  find "$SKILLS" -name SKILL.md -print0 2>/dev/null | grep -zv '/\.archive/' | \
  while IFS= read -r -d '' f; do
    d="$(dirname "$f")"
    sid="${d#"$SKILLS"/}"
    sid="${sid//\//__}"
    echo "$sid,$d,$HARNESS/datasets/$sid.json"
  done
) > "$ALL_CSV"
echo "[night] all-skills CSV: $(($(wc -l < "$ALL_CSV") - 1)) навыков"

# --- 1) датасеты на всю библиотеку (докатка) ---
"$PY" gen_all.py "$ALL_CSV" --workers "$N_WORKERS" --tasks 12 \
  | tee "logs/gen_all_$(date +%Y%m%d_%H%M).log"

# --- 2) прогон GEPA (докатка --skip-done) ---
GEPA_RUNS="$HARNESS/runs" GEPA_DATASETS="$HARNESS/datasets" \
  "$PY" run_library.py "$ALL_CSV" \
    --workers "$N_WORKERS" \
    --max-metric-calls "$MAX_METRIC_CALLS" \
    --time-cap "$TIME_CAP" \
    --token-cap "$TOKEN_CAP" \
    --skip-done \
    | tee "logs/night_$(date +%Y%m%d_%H%M).log"

# --- 3) gate-стадия кандидатов штатным валидатором (только принятые кандидаты) ---
"$PY" - "$HARNESS" <<'EOF'
import json, os, subprocess, sys
H = sys.argv[1]
ids = []
for sid in sorted(os.listdir(os.path.join(H, "runs"))):
    rp = os.path.join(H, "runs", sid, "report.json")
    if os.path.exists(rp):
        r = json.load(open(rp))
        if r.get("verdict") == "принят":
            ids.append(sid)
if ids:
    subprocess.run([sys.executable, os.path.join(H, "gate_stage.py"),
                    os.path.join(H, "runs"), "--mapper",
                    os.environ.get("GEPA_SKILLS", "/home/hermes/.hermes/shared-skills"),
                    "--ids", *ids])
EOF

echo "[night] сводка:"
cat logs/pilot_summary.json 2>/dev/null || true
