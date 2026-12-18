#!/usr/bin/env bash
# Публикация правки «один индекс памяти на общее содержимое» ПОСЛЕ приёмки карточки.
#
# Что делает (идемпотентно):
#   1. Кладёт изменённые файлы плагина из рабочей копии карточки в канонический
#      ~/.hermes/plugins/upgreat-memory/ (lsa_semantic.py, reindex.py, RELEASE-MANIFEST.json).
#   2. Синхронизирует канонический плагин во все профили: upgreat-memory-sync.sh --apply.
#   3. Удаляет профильные копии набора индекса, перенесённые в общий кэш ранее
#      (memdev/migrate_shared_index.py без --copy-only; перед удалением снова делает бэкап).
#   4. Контроль: инвентарь (профильных наборов индекса 0, общий кэш N) и контрольные
#      поиски (controls_after_publish.json) + sha256 config.yaml до/после.
#
# Откат:
#   - наборы индекса возвращаются из ~/.hermes/backups/t_0ab9f308-shared-index-*/
#     (manifest.json: <profile>/<файл> → sha256) обратно в profiles/<name>/upgreat-memory/;
#   - код плагина: git revert коммита t_0ab9f308 в hermes-agent, затем sync --apply.
set -euo pipefail

WT=/home/hermes/.hermes/hermes-agent/.worktrees/t_0ab9f308
PLUGIN_SRC="$WT/memdev/upgreat-memory"
PLUGIN_CANON=/home/hermes/.hermes/plugins/upgreat-memory
SYNC=/home/hermes/.hermes/durable/plugins/upgreat-memory-sync.sh
PY=/home/hermes/.hermes/hermes-agent/scripts/hermes-python

for f in lsa_semantic.py reindex.py RELEASE-MANIFEST.json; do
    install -m 664 "$PLUGIN_SRC/$f" "$PLUGIN_CANON/$f"
done
bash "$SYNC" --apply

# Только теперь, когда новый код в профилях, можно убрать профильные копии набора.
"$PY" "$WT/memdev/migrate_shared_index.py" /home/hermes/.hermes | "$PY" -c '
import json,sys
r=json.load(sys.stdin)
print("просрочки: backup="+r["backup_dir"])
print("до:   профильных файлов индекса", r["before"]["index_files_total"], "МБ", r["before"]["index_MB_total"])
print("после: профильных файлов индекса", r["after"]["index_files_total"], "МБ", r["after"]["index_MB_total"],
      "| общий кэш", len(r["after"]["shared_cache_files"]), "файлов", r["after"]["shared_cache_MB"], "МБ")
'

"$PY" "$WT/memdev/inventory_memory_index.py" "$WT/memdev/inventory_after_publish.json" >/dev/null
"$PY" "$WT/memdev/probe_memory_controls.py" "$WT/memdev/controls_after_publish.json"
sha256sum /home/hermes/.hermes/profiles/01-orchestrator/config.yaml \
          /home/hermes/.hermes/profiles/01-aleksei-tumanov/config.yaml
