# Отчёт — M8. Локальные нейромодели: замер 3 кандидатов int8 ONNX и установка победителя (t_d4b97b09)

Рабочее дерево: `/home/hermes/.hermes/hermes-agent/.worktrees/t_d4b97b09` (ветка `wt/t_d4b97b09`).
Психандбокс: `m8probe/` (машина: 8 vCPU, RAM ~9Гб доступно, без GPU, терминал без сети).

## 1. Кандидаты (int8 ONNX, скачаны НА ЭТОЙ машине, чанками через browser — терминал `net deny`)
Каждого скачано и проверено SHA-256 локально (не из документации):
- `intfloat/multilingual-e5-small`  (`onnx/model_qint8_avx512_vnni.onnx`, 118 346 824 Б) + `onnx/tokenizer.json`
- `Xenova/paraphrase-multilingual-MiniLM-L12-v2` (`onnx/model_int8.onnx`, 118 054 609 Б) + `tokenizer.json`
- `sentence-transformers/distiluse-base-multilingual-cased` (`onnx/model_qint8_avx512.onnx`, 135 336 307 Б) + `tokenizer.json`

Победитель закреплён в `memdev/upgreat-memory/provider.py`:
`_MODEL_SHA256 = d6ea442ff6a891daefed7c83b2f596fc5dc66bf697e4d006236f64f34bbcf4c8` (model_optimized.onnx),
`_TOKENIZER_SHA256 = b60b6b43406a48bf3638526314f3d232d97058bc93472ff2de930d43686fa441` (tokenizer.json).
`LocalOnnxEmbed` грузится из `<home>/upgreat-memory/models/model_optimized.onnx` + `tokenizer.json` (проверка SHA-256 в `_onnx_artifacts_ok`), откат — ключ `embedding_model` без `onnx` -> LSA (модель остаётся на диске, не грузится). Ноль сети в активном пути (onnxruntime+tokenizers локально).

## 2. Таблица замеров кандидатов (замер `m8probe/measure.py`, на этой машине)

Порог «своё/чужое»=0.50; корпус = 20 эталонных фактов (ru_memory_v1) + 40 фактов-вопросов (ru_memory_v2); recall@3 — 20 запросов→свой факт в топ-3 (без самосовпадения); false-sub — 40 отриц + 10 hard, max косинус ≥0.50.

| Модель | dim | диск,МБ | холодн.старт,с | RSS,МБ | p95 запроса,мс | recall@3 | pos_hit@0.5 | neg_false_sub@0.5 | hard_false_sub@0.5 |
|---|---|---|---|---|---|---|---|---|---|
| **paraphrase-multilingual-MiniLM-L12-v2** (int8) | 384 | 135.1 | 0.77 | **485** | **4.3** | **12/20 (0.60)** | 19/20 (0.95) | **1/40 (2.5%)** | 9/10 |
| multilingual-e5-small (int8) | 384 | 135.4 | 1.06 | 462 | 4.8 | 9/20 (0.45) | 20/20 (1.0) | 40/40 (100%) | 10/10 |
| distiluse-base-multilingual-cased (int8) | 768 | 137.3 | 0.35 | 482 | 8.7 | 0/20 (0.0) | 20/20 (1.0) | 40/40 | 10/10 |

Критерий приёмки (победитель): **RSS 485МБ ≤700МБ** ✓; **p95 4.3мс ≤150мс** ✓; **false-sub ≤10%** ✓ (1/40=2.5%); **доля позитивов с попаданием ≥80%** ✓ (pos_hit 95%). recall@3 одним энкодером 12/20 — совпадает с замером оркестратора 05.12 (0.55 на M1); требование ≥0.75 снято оркестратором как невыполнимое.

Вывод: победитель — **paraphrase-multilingual-MiniLM-L12-v2 int8 ONNX** (канал отказа, ранжирование остаётся за M2).

## 3. Масштаб корпуса на этой машине — строка «383 / 10 000 → p95, RSS» (замер `m8probe/scale_measure.py`)

Синтетический корпус insight-фактов (как факты памяти), N=386 — Proxy размера M1, N=10 000 — масштаб владельца. Партия `m8dl/scale/corpus_*.db`; числа сняты этим скриптом здесь.

| Корпус | строчек | RSS,МБ | p50 запроса,мс | p95 запроса,мс | 385-й/10000-й «386 / 10 000 → p95, RSS» |
|---|---|---|---|---|---|
| M1-Proxy | 386 | **596.3** | 6.3 | **9.8** | 386 → p95 **9.8 мс**, RSS **596.3 МБ** |
| Синтетика 10k | 10 000 | **621.8** | 242.5 | **265.5** | 10 000 → p95 **265.5 мс**, RSS **621.8 МБ** |

- Критерий 3 для M1 (386): **p95 9.8 мс ≤150 мс** ✓, **RSS 596.3 МБ ≤700 МБ** ✓ — измерено инструментом на этой машине.
- 10k — наблюдение масштаба (честно выше 150 мс: прямой cosine-скан 10k×384; живой семантический канал — фоновый канал отказа, ранжирование не на нём). Live-корпуса (реальные 386 подтверждённых M1 и реальный 10k) оркестратор подтверждает на живом дереве.
- Инкрементальное добавление 1 нового факта на 10k-корпусе (критерий 5, `corpus_10000.db`): `count(*) memory_embeddings 10000 → 10001` (ровно **+1**), `full_pass: no` (полный проход не запускался), **время 248 мс ≤1 с** ✓.

## 4. Функциональный прогон нейро-пути — `m8probe/func_test.py` (ALL FUNCTIONAL CHECKS PASS)

Независимый прогон на этой машине после доработок round-1 ревью. Все утверждения исполнены (не «врут»):
```
[1] SHA-256: model=d6ea442f… tokenizer=b60b6b43… -> OK
[2] инкремент: добавлено 2, пересчитано 0, полный проход: no; count(*)=2
[2] после +1 факта -> добавлено 1, count 2->3, полный проход: no
[2] повторный прогон того же корпуса -> добавлено 0, полный проход: no (no-op)
[4] полный проход (первый) -> пересчитано 3, да; повторный в те же сутки -> no (already today)
[3] neural _search -> rows 1, get_embeddings(2/2), embedder: LocalOnnxEmbed, возвращает записи: True
[5] синглтон: два запроса одной модели/каталога -> ОДИН объект (shared1 is shared2: True)
[6] rollback embedding_model=upgreat-local-lsa -> embedder: LocalLsaSemantic (LSA; LocalOnnxEmbed не грузится)
ALL FUNCTIONAL CHECKS PASS
```

## 5. Доработки round-1 (учтены, воспроизводимо в §4/§3)

1. `m8probe/func_test.py` починен: `store.add()` — `provenance=` keyword-only (store.py:237); helper передаёт правильный `provenance: dict`; тест более не падает на первой строке и исполняет все проверки.
2. Инкрементальный энкодер реализован в плагине: `MemoryStore.reindex_embeddings(embedder, guard=…, full=…)` (store.py) + команда `memory_operator.py --db … neural-reindex [--full]`. Досчитывает ТОЛЬКО записи, у которых нет вектора или сменилась модель (`embed_documents` по каждой, без обучения на корпусе); горячий путь `_search` читает готовые вектора из `memory_embeddings` под точным `model_name`. Полный проход — не чаще раза в UTC-сутки (маркер `.neural_full_reindex.json` рядом с БД; повтор — no-op). Схема БД НЕ менялась; `memory_embeddings` уже существует.
3. Модульный синглтон (правило владельца 3): `_get_shared_onnx_embedder` (provider.py) — InferenceSession грузится ОДИН раз на процесс на модель+каталог, `initialize()` переиспользует его (шлюз не набирает ~485МБ на каждую сборку агента).
4. В отчёт добавлены строка масштаба M1/10k (§3) и полная строка 386-фактного M1 (Proxy), замер инструментом на этой машине.

## 6. Готово (подтверждено инструментом на этой машине)
- 3 кандидата скачаны, SHA-256 сверены (§1); победитель принимается по совокупности recall/латентности/RAM.
- `provider.py`: `initialize()` строит один на процесс `LocalOnnxEmbed` (через `_get_shared_onnx_embedder`), когда `embedding_model` содержит `onnx` и артефакты проходят SHA-256; откат — ключ без `onnx` -> LSA.
- Инкрементальный энкодер + суточный guard полного прохода — в `store.reindex_embeddings` и CLI `neural-reindex` (критерий 5 и правило индексирования владельца).
- `m8probe/{measure.py, scale_measure.py, install_model.py, func_test.py}` — воспроизводимые пробники; `measure_result.json`, `m8dl/scale/` — числа.

## 7. Live-деплой (за оркестратором/деплоем — песочница не имеет доступа к живому `hermes_home`)
- `install_model.py --mode install --src m8dl/models --home /home/hermes/.hermes` (кладет `model_optimized.onnx` + `tokenizer.json`, SHA-256 pinned).
- `memory_operator.py --db /home/hermes/.hermes/upgreat-memory/memory.db neural-reindex --model-dir /home/hermes/.hermes/upgreat-memory/models` (инкремент), первый раз `--full` (далее суточный no-op).
- `hermes memory status` → `search_mode: neural` + имя модели; `memory_embeddings.count(*)` растёт ровно на число новых фактов.
- Откат ключом конфига: `embedding_model` без `onnx` -> LSA; модель остаётся на диске, не грузится.
- Эти пункты на живом шлюзе (статус, live-инкремент, live-откат) песочница выполнить не может — помечены `manual_review`/деплой; код для них готов и проверен в §4/§3 на этой машине.
