# UpGreat Memory 0.2.4

Локальный `MemoryProvider` для долговременных предпочтений, терминологии, фактов среды и устойчивых рабочих правил Hermes.

## Гарантии

- SQLite и модель находятся под активным `hermes_home`; пользовательские данные не передаются наружу.
- Общая область профиля и область конкретного пользователя фильтруются до retrieval.
- Состояния: `candidate`, `confirmed`, `superseded`, `rejected`, `expired`.
- Модельный API может только предложить запись, найти её или получить по ID. Подтверждение, отклонение, исправление, экспорт и восстановление не публикуются как memory tool и доступны через локальный `memory_operator.py`.
- По умолчанию предложения остаются `candidate` и требуют подтверждения оператором. Только явный boolean `memory.upgreat_memory.auto_confirm: true` автоматически переводит прошедшие policy-проверку записи с provenance в `confirmed`; строковые значения и отсутствие ключа не включают режим. Автоподтверждение фиксируется в audit log с reviewer `auto_confirm`; отклонение, замена, экспорт и восстановление остаются операторскими.
- Для подтверждённых записей обязательны provenance и локатор источника.
- Модель не задаёт provenance-локатор: provider формирует его из доверенного turn number и SHA-256 фактического пользовательского сообщения.
- Все временные метки нормализуются в UTC; schema v4 мигрирует прежние naive SQLite timestamps как UTC.
- Алиасы и provenance проходят ту же secret-policy, а модельный search/get получают безопасный DTO без внутреннего `payload_json`.
- `search` терпим к обоим именам поля запроса — `content` (каноническое, из `_TOOL_SCHEMA`) и `query` (встречается у внешних потребителей); при непустых обоих приоритет за `content`. Пустой запрос в обоих — читаемая ошибка `search query is empty`, а не молчаливый `count: 0` (который неотличим от «в памяти пусто»). `propose` пишет только через `content` — псевдоним на запись не распространяется.
- Проверка доступности и runtime-инициализация выбирают одну и ту же пару ONNX/tokenizer из одного snapshot-каталога: профильного `upgreat-memory/models`, а при его отсутствии — общего хостового каталога установки Hermes.
- Импортированные core-memory записи становятся недоступны, если изменился исходный файл или его SHA-256.
- Автоматический сбор разговоров отключён; cron/subagent-контексты не записывают память.
- Инъекция экранируется, помечается как данные и ограничивается целиком (`prefetch_max_chars`, production: 1200).
- Выдача v2 (по умолчанию): гибрид BM25 + dense-семантика + сущности, слияние рангов RRF, нормировка z-score внутри запроса и абстенция «нет уверенности — не отдавать»; откат к прежней выдаче одним ключом `memory.upgreat_memory.retrieval_v2: false`. `top_k` выдачи по умолчанию 3. Режим «семантического канала нет» (индекс отсутствует/устарел) — выдача молчит (решение владельца 06.12, recall@3 0.38, ложных 0/40); единственный кандидат (z не определён по одному элементу) проходит по абсолютному полу фузед-скора (`absolute_floor`, ≈ вклад одного канала в RRF), чтобы уникальный факт не терялся.
- Право вето нейромодели (поверх выдачи v2, решение 06.12): после отбора кандидатов уже загруженная локальная нейромодель имеет последнее слово — если её близость (нейрокосинус из `memory.db.memory_embeddings`) к *лучшему* кандидату ниже `memory.upgreat_memory.veto_threshold` (по умолчанию 0.50), выдача молчит («чужое не отдаём»). Измеренная сепарация: посторонние запросы ≤0.45, верные 0.68–0.77. Кандидат без сохранённого вектора досчитывается на месте инкрементально (одним `embed_documents`, без полной пересборки); индекс, частоту и правила переиндексации не трогает; модель в горячем пути повторно не грузится (общий синглтон). Откат — `memory.upgreat_memory.veto_enabled: false` (поведение без вето).
- Ошибка retrieval работает fail-open и не блокирует ответ Hermes.
- Экспорт JSONL и restore проверяются SHA-256; SQLite backup выполняется online-backup API.

## Локальный embedding

Используется прямой ONNX inference через уже установленные в Hermes `onnxruntime`, `tokenizers` и `numpy`. FastEmbed и его сетевой загрузчик не входят в production-плагин. Модель разыскивается по порядку в двух местах: сначала в профильном `<hermes_home>/upgreat-memory/models`, затем в общем хостовом каталоге установки Hermes `<install_root>/upgreat-memory/models` (одна модель на хост, а не копия в каждом профиле); SHA-256 сверяется в обоих местах, ничего не скачивается, сеть не используется. Хостовый каталог определяется от домашнего каталога установки Hermes (`get_default_hermes_root` от профильного home), а не от профильного `hermes_home`; когда `HERMES_HOME` и есть каталог установки, оба пути совпадают и остаётся один каталог. При отсутствии модели в обоих местах провайдер не скачивает ничего и завершается с диагностируемой ошибкой, называющей проверенные пути, и откатом Hermes к штатной памяти.

Модель: `qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q`, Apache-2.0. Хеши находятся в `SUPPLY_CHAIN.md`.

## Операторская консоль

```bash
python memory_operator.py --db <hermes_home>/upgreat-memory/memory.db status
python memory_operator.py --db <db> list-review --scope profile:default:global
python memory_operator.py --db <db> confirm <id> --reviewer operator
python memory_operator.py --db <db> reject <id> --reviewer operator --reason "..."
python memory_operator.py --db <db> supersede <old-id> <new-id> --actor operator --reason "..."
python memory_operator.py --db <db> export <backup.jsonl>
python memory_operator.py --db <db> backup <backup.db>
python memory_operator.py --db <db> restore <backup.jsonl> --sha256 <digest> --target-db <clean.db>
python memory_operator.py --db <db> validate <profile-global.jsonl> --profile-identity <profile>
python memory_operator.py --db <db> diff <profile-global.jsonl> --profile-identity <profile>
python memory_operator.py --db <db> sync-global <profile-global.jsonl> --profile-identity <profile>
```

### Управляемая profile-global memory

`profile-global` предназначена только для проверяемых общих фактов, терминологии, среды и рабочих правил (`fact`, `terminology`, `environment`, `working_rule`). Она никогда не является источником персональных предпочтений, идентификаторов пользователей, секретов или транскриптов сессий.

Оператор формирует локальный UTF-8 JSONL-манифест (не через модель). Первая строка — ровно:

```json
{"type":"upgreat-memory-profile-global-manifest","schema_version":1,"profile_identity":"<profile>"}
```

Каждая следующая строка содержит ровно `text`, `kind`, `source_locator`, `source_sha256`, `valid_to`. `source_locator` — абсолютный путь к локальному исходному файлу с `#`-фрагментом; `source_sha256` — SHA-256 этого файла в нижнем регистре; текст обязан буквально присутствовать в исходнике. `valid_to` — ISO-8601 с timezone либо `null`.

Готовый человекочитаемый шаблон: `templates/profile-global.example.jsonl`; скопируйте его, подставьте локальный source и его вычисленный SHA-256. Операторская последовательность: подготовить draft → `validate` → `diff` (preview create/unchanged/supersede) → `sync-global` → `export` для независимой проверки audit/backup. Rollback выполняйте в чистую DB через `restore` из заранее созданного JSONL export; модель может подготовить только draft и не применяет его.

Сначала запускайте `validate`, затем `diff` и только после review — `sync-global` с тем же `--profile-identity`. Повторный sync неизменного манифеста идемпотентен; изменённая запись с тем же `source_locator` создаёт новую подтверждённую запись и supersede-ит прежнюю. Синхронизация пишется в audit log как `sync_global`; сами import-записи получают `write_origin=core_import` и при изменении исходного файла автоматически исключаются из retrieval.

`auto_confirm` не может подтверждать scope, оканчивающийся на `:global`: profile-global записи создаются только операторским sync после валидации.

Restore отказывается писать поверх непустой БД.

`memory_operator.py` — граница интерфейса, а не отдельная OS-песочница: процесс с доступом к терминалу и файлам текущего пользователя технически может вызвать CLI или открыть SQLite. Поэтому подтверждение считается операторским только в модели полномочий Hermes, где запуск terminal-команд контролируется тем же доверенным пользователем.

JSONL export создаётся в одной SQLite read transaction, содержит `schema_version` и восстанавливается только в пустую БД после проверки SHA-256, типов записей и ссылок audit → memory item.

## Границы

- Не хранить содержимое документов и временный прогресс задач.
- История разговоров остаётся в `session_search`.
- Документные доказательства остаются в локальном RAG/графе.
- Процедуры оформляются как skills, а не как memory items.
x
