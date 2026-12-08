#!/bin/bash
# Ежемесячное обслуживание истории переписки: записи старше 60 суток уходят в архив.
#
# Точка входа таймера (см. message-archive-maintenance.timer рядом). Один экземпляр
# благодаря flock. В отличие от `sessions prune`, ничего не УДАЛЯЕТСЯ: старые сообщения
# переносятся в сжатые блоки профиля (`<profile>/messages-archive/`) и восстанавливаются
# одной командой. Журнал — на карточке архива (`hermes sessions archive-status`) и в
# текстовом логе ниже.
#
# Активация — по слову владельца: таймер в этом дереве лишь подготовлен, не установлен.
set -u

PY="${HERMES_PYTHON:-/home/hermes/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3}"
REPO="${HERMES_REPO:-/home/hermes/.hermes/hermes-agent}"
HOME_ROOT="${HERMES_HOME:-/home/hermes/.hermes}"
LOCK="$HOME_ROOT/logs/message-archive-maintenance.lock"
LOG="$HOME_ROOT/logs/message-archive-maintenance.log"
DAYS="${ARCHIVE_DAYS:-60}"

mkdir -p "$HOME_ROOT/logs"

exec 9>"$LOCK"
if ! flock -n 9; then
    echo "$(date -Iseconds) [INFO] прогон пропущен: лок занят" >>"$LOG"
    exit 0
fi

# Профили — те, у кого есть рабочая база. Пропускаем отсутствующие.
shopt -s nullglob
for db in "$HOME_ROOT"/profiles/*/state.db; do
    profile_dir="$(dirname "$db")"
    profile="$(basename "$profile_dir")"
    echo "$(date -Iseconds) [INFO] архив: профиль $profile (>${DAYS} сут)" >>"$LOG"
    # Сериализуем команду через тот же дерево-независимый CLI: `hermes sessions archive-maintenance`.
    if PYTHONPATH="$REPO" "$PY" -m hermes_cli.main -p "$profile" \
            sessions archive-maintenance --days "$DAYS" --apply >>"$LOG" 2>&1; then
        echo "$(date -Iseconds) [OK] $profile" >>"$LOG"
    else
        rc=$?
        # «Профиль работает» — это не сбой: архивация идёт через живой писатель и ждёт окна.
        echo "$(date -Iseconds) [WARN] $profile rc=$rc" >>"$LOG"
    fi
done
echo "$(date -Iseconds) [INFO] прогон завершён" >>"$LOG"
