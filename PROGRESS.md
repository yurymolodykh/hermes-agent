<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3149` (pid 2594206), шаг: `111`, начат: 2026-12-05 11:38:10
- последний завершённый шаг: 2026-12-05 12:23:59 — `execute_code`
- продолжение с: `шаг 106 прогона 3149`
- дерево: дерево чистое (незакоммиченных изменений нет)
- обновлено: 2026-12-05 12:23:59 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

## Статус: ГОТОВО (вариант A, P@1=9/10, P@3=9/10 — критерий достигнут)

## Что сделано и проверено живыми прогонами
- Реализован локальный семантический индекс **char_wb(3-5) TF-IDF + TruncatedSVD(256), L2** (sklearn, без модели/сети) —
  модуль `lsa_semantic.py` + правка `provider.py` (`initialize` создаёт `LocalLsaSemantic`; `_search` строит индекс по searchable_items).
- Развёрнуто в: `/home/hermes/.hermes/plugins/upgreat-memory/` и профильной копии `/home/hermes/.hermes/profiles/01-orchestrator/plugins/upgreat-memory/`.
- Конфиг: `disable_embeddings: true → false` в `/home/hermes/.hermes/config.yaml` и `/home/hermes/.hermes/profiles/01-orchestrator/config.yaml` (с бэкапами *.before-lsa-20261205T*).
- baseline_probe.py: CONFIG `disable_embeddings: false` (живая прод-конфигурация).

## Измерения (итог — отчёт 04-local-embeddings.md)
- Было: P@1=7/10, P@3=8/10. Стало: **P@1=9/10, P@3=9/10** (оба ≥9/10 — приёмка ✓).
- warm prefetch: p50=95.2мс, p95=117.4мс (< 400мс ✓). RAM после init ≈ 244МБ (< 700МБ ✓). Кэш ≈ 99.8МБ.
- Откат `disable_embeddings: true` → P@1=7/10, P@3=8/10, без падений ✓. Удаление кэша → перестройка, P@1=9/10, P@3=9/10, без падений ✓.
- Сети нет (только stdlib+numpy+sklearn; песочница net deny) ✓.

## Черновик-исходники в worktree
`memdev/upgreat-memory/{provider.py,lsa_semantic.py}`, `memdev/run_probe_lsa.py`, `memdev/measure2.py` — рабочие копии,
из которых файлы скопированы в живые пути.

## Отчёт
`/home/hermes/.hermes/durable/rgz/memory-upgrade/04-local-embeddings.md` (главный выход).

## Следующий шаг (если потребуется)
- Проброс на другие профили — отдельное решение владельца (в карточке так и указано).
- Опционально: сократить размер pkl-кэша (99МБ) если footprint станет проблемой (уменьшить max_features/число измерений).
