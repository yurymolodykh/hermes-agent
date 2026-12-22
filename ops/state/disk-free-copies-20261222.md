# Отчёт: освобождение диска — удаление отработавших копий state.db ночной очистки (2026-12-22)

Карточка: t_d33331f2. Исполнитель: профиль 02-hermes-platform.
Дата: 2026-12-22 09:25 MSK.

## 1. Предпосылка (проверено перед удалением)
Очистка state_meta применена и принята:
- Вердикт v2 ACCEPTED: `/home/hermes/.hermes/profiles/09-independent-reviewer/durable/state-meta-prune/VERDICT-prune-v2.md` (указан в APPLY-отчёте, приёмка t_1f6e8528).
- APPLY-отчёт: `/home/hermes/.hermes/profiles/02-hermes-platform/durable/state-meta-prune/APPLY-report.md` (применено 2026-12-22 06:36:51 → 06:39:16 MSK, integrity_check=ok для обеих баз).
- Сохранено по ОДНОЙ копии отката на изменённую базу `01-orchestrator` и `02-hermes-platform` из `.../durable/state-meta-prune/backups/` (см. п.3).
- Живые `profiles/*/state.db` НЕ тронуты.

## 2. Что удалено (команды перечисляют только каталоги из списка п.1 карточки)
Удаление выполнено `shutil.rmtree()` по каждому пути из списка кандидатов п.1 (дубли):
1. `/home/hermes/.hermes/profiles/03-software-engineer/durable/state-meta-prune` — 9071 МБ (proof/backups, proof/backups-v2, proof/copies);
2. `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/v2_probe_01-orchestrator_1nno0z95` — 1693 МБ;
3. `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/v2_probe_01-orchestrator_5v4kge66` — 1693 МБ;
4. `/home/hermes/.hermes/backups-managed/state-db-compaction-20261221` — 3310 МБ;
5. `/home/hermes/.hermes/backups-managed/state-db-pre-compact-02-hermes-platform` — 2112 МБ;
6. `/home/hermes/.hermes/backups-managed/db-compact` — 568 МБ.

**Сумма удалено: 18 447 МБ ≈ 18,0 ГБ.**

(Каталог `02-hermes-platform/durable/state-meta-prune` = 3194 МБ оставлен: содержит копии отката — см. п.3.)

## 3. Что оставлено (точные пути)
Копии отката (по одной на изменённую базу, до применения очистки), из `.../durable/state-meta-prune/backups/`:
- `/home/hermes/.hermes/profiles/02-hermes-platform/durable/state-meta-prune/backups/01-orchestrator.state.db.bak.20261222T033651Z` (1 780 031 488 Б, sha256 6cc7d8f6…)
- `/home/hermes/.hermes/profiles/02-hermes-platform/durable/state-meta-prune/backups/02-hermes-platform.state.db.bak.20261222T033651Z` (1 568 120 832 Б, sha256 a85f052b…)
- Прикладной контекст применения: `/home/hermes/.hermes/profiles/02-hermes-platform/durable/state-meta-prune/APPLY-report.md`, `evidence/`.

## 4. Диск до/после
```
df -h / :
  до   : /dev/mapper/data-root  225G  170G  44G  80% /
  после: /dev/mapper/data-root  225G  152G  62G  72% /
Свободное (df -B1G --output=avail /):
  до   : 44 GiB
  после: 62 GiB
  прирост: +18 GiB
```

## 5. Верификация критериев
- [x] Удалённые каталоги больше не существуют (проверено `test -e` по всем 6 путям → отсутствуют).
- [x] Живые `state.db` не тронуты: `01-orchestrator/state.db`, `02-hermes-platform/state.db`, `03-software-engineer/state.db` на месте.
- [x] Копии отката `01-orchestrator` и `02-hermes-platform` на месте (test -f → rc=0).
- [x] Прирост свободного места +18 ГБ ≥ +12 ГБ (критерий 2).
