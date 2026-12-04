# HANDOFF — t_93bf2163: Реестр владения диском, coverage_ok=true

## Итог (04.12.2026, модель deepseek-v4-flash-local / deepseek-kb)

| Критерий | Требование | Факт |
|---|---|---|
| 1 | `--json` → coverage_ok=true, live_dirs_without_record_count=0, orphan=[] | **163 / 0 / []** |
| 2 | `--validate-rules` → 0 ошибок, rule_count≥6, у каждого non_empty=true | **ok=true, rule_count=21, empty=[]** |
| 3 | записей ≥ живых (163); permanent перечислены и обоснованы; junk — НЕ permanent | **active 163 ≥ live 163; 52 permanent с evidence** |
| 4 | контроль с пустым реестром → coverage_ok=false | **false** (audit-empty-registry.json) |

## Что изменено
- `~/.hermes/durable/disk-hygiene/registry.json`: card=t_93bf2163; **2 orphan-записи удалены**
  (`/home/hermes/sre-qa-rollout`, `profiles/02-hermes-platform/cache/image-gen-config-backup` — живых каталогов нет);
  добавлены записи на **все 62** живых каталога без записи (r2×31, vc-*×4, t_c608971e-base/branch,
  тест-домы/venv, android toolchain, голосовой канал, misc) — мусорные с TTL days + cleaner
  manual/владелец, **не permanent**; история удалённых `.ollama` и `kb-gigaam` — записи с `removed_at`.
- `~/.hermes/durable/disk-hygiene/RULES.md`: updated=2026-12-04.
- `profiles/02-hermes-platform/scripts/disk_ownership_audit.py`: записи с `removed_at` исключены из
  активного набора (история удаления не считается осиротевшей), иначе они ломали coverage/orphans.

## Оставшееся (НЕ эта карточка — карточка классов t_21846381)
Auditor `ok:false` по НЕ-покрывающим проверкам (уборка вне покрытия, чистят классы t_21846381 running):
`clone_bad=6` (vc-* clones + t_c608971e tree_copy, P2); `ttl_overdue=4` (малые .pytest_cache,
.hermes/.pytest_cache, composer-pastes, locks, P3); `artifact_in_home=2` (deliverables, deliveries, P6).
Не удалял данные, классы уборки не менял (запрет карточки).

## Артефакты (workspace worktree t_93bf2163)
`audit-before.json`, `audit-after.json`, `audit-empty-registry.json`, `registry-empty.json`.

## Команды проверки
- `python3 ~/.hermes/profiles/02-hermes-platform/scripts/disk_ownership_audit.py --json`
  → coverage.coverage_ok=true, live_dirs_without_record_count=0, orphan_registry_entries=[].
- `... --validate-rules --json` → ok=true, rule_count=21, empty=[].
- Пустой реестр → coverage_ok=false (нетавтологично).
