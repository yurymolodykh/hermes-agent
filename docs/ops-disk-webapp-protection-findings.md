# Аудит правил ops-disk и путей webapp-сборки

Карточка: `t_3949dd88` (15-sre-qa). Аудит read-only — поведение reclaim НЕ менялось.
Источник правил (живой): `/home/hermes/.hermes/profiles/01-orchestrator/scripts/`
 (`disk_reclaim_cron.py`, `disk-reclaim-rules.json`); правила-документ
 `/home/hermes/.hermes/durable/disk-hygiene/RULES.md`; реестр владения
 `/home/hermes/.hermes/durable/disk-hygiene/registry.json`.

Примечание о месте файла: карточка указывала путь
 `/home/hermes/.hermes/hermes-agent/.worktrees/t_3bb3daef/docs/…`, но рабочее дерево
 `t_3bb3daef` отсутствует в списке worktrees (`.worktrees/` содержит: t_8959b035, t_5462c4e6,
 t_3949dd88, t_b802d53b, ACL-PKG, t_cfced800), а стражи дерева (card-tree-guard) не дают писать
 под `/home/hermes/.hermes/hermes-agent/…` из этой карточки. Документ положен в рабочую папку
 профиля `15-sre-qa/docs/`.

---

## 1. Где перечислены reclaimable / protected категории

Файл `disk_reclaim_cron.py` (01-orchestrator):

| Что | Строка/место |
|---|---|
| Корни reclaimable-категорий | около 150–214: `"worktrees"` → `<HH>/<AGENT_DIR>/.worktrees`; **`"build"` → `<HH>/<AGENT_DIR>/.build` (стр. 160)**; `"git-packs"` → `<HH>/<AGENT_DIR>` |
| Семантика категории `build` | стр. 208: «активность моложе build_ttl_hours (идёт сборка/установка); при отсутствии — восстанавливаемая переустановкой» |
| Кандидат класса `build` | стр. 3470 (`"class": "build"`, why: переустановка зависимостей) |
| Allowlist «защищённый каталог» | `_protected_paths(rules)` **стр. 4459** (t_47c36b17); префикс `PROTECTED_REFUSAL_PREFIX="защищённый каталог"` стр. 538; применение стр. 4586, 4993 |
| Значения правил | `disk-reclaim-rules.json`: `protected_paths` (3 записи: image-gen-config-backup, image-gen-bridge-backup, rag-ranking/canon-snapshots), `webapp_build_protection=True`, `webapp_gateway_dist_dirs=[]`, TTL-ключи (`build_ttl_hours` и т.д.) |

## 2. Как классифицируются `.build/webapp-workspace` и `apps/desktop/dist-webapp`

- `.build/webapp-workspace` — приватный node_modules веб-сборки (создаётся
  `apps/desktop/scripts/build-webapp.mjs:38`). Класс reclaim: **`build`** (стр. 160/3470) — TTL по возрасту.
  Инцидент-причина: прогон 2026-12-15 04:49 снёс его (732 МиБ), npm-реестр недоступен → 9120/login
  не отдавал webapp (шапка cron стр. 47–54; `disk-reclaim-rules.json`, правка 18/t_3bb3daef).
- `apps/desktop/dist-webapp` — готовая сборка (`hermes_cli/webapp.py:webapp_dist_dir()`), отдельного
  TTL-корня не имеет, но может попасть под обход (копия репо / `.build`-скан) — поэтому защищена.
- Защита (внедрена карточкой t_3bb3daef, cron стр. 4479–4567):
  - `valid_webapp_bundle(dist)` стр. 4497: валидно = `index.html` есть и нет `.hermes-stale`.
  - `gateway_webapp_dists(rules)` стр. 4506: `HERMES_WEBAPP_DIST` env + `webapp_gateway_dist_dirs` +
    `<HH>/<AGENT_DIR>/apps/desktop/dist-webapp` + `<HH>/installs/*/environments/*/workspace/apps/desktop/dist-webapp`.
  - `webapp_build_guard(path,rules)` стр. 4553: держит `webapp-workspace` и валидные `dist-webapp`
    ТОЛЬКО пока нигде в местах обслуживания шлюзом нет валидной сборки; иначе reclaim не ослаблен.
  - Выключатель `rules["webapp_build_protection"]` (стр. 377, 4561); соединение в `check()` стр. 4587–4591
    и в apply стр. 4994–4998. Откат: `webapp_build_protection=false` или
    `disk_reclaim_cron.py.bak-t_3bb3daef-20261215T125011`.

## 3. Какой путь готовой сборки реально использует шлюз для 9120/login

Живая проверка: `ss -ltnp` → `127.0.0.1:9120` слушает pid 1967582 (`hermes-gateway.service`,
 `gateway run`, `WorkingDirectory=/home/hermes/.hermes`, `HERMES_WEBAPP_DIST` НЕ задан).
Бандл шлюз берёт через `gateway/webapp_listener.py:206-208` → `webapp_dist_dir(get_project_root())`
 (`hermes_cli/webapp.py`) = `get_project_root()/apps/desktop/dist-webapp`.
project_root шлюза — рабочее дерево установки:
`/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/5bc270555bc14b52841cf6d6b2284f60/workspace`.

**Готовая сборка, которую реально отдаёт шлюз 9120:**
`/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/5bc270555bc14b52841cf6d6b2284f60/workspace/apps/desktop/dist-webapp`
— проверено: `index.html` есть, `.hermes-stale` нет → **валидная**. Это покрыто glob
`gateway_webapp_dists` (стр. ~4510). Валидная копия также в живом дереве платформы
`/home/hermes/.hermes/hermes-agent/apps/desktop/dist-webapp`. `.build/webapp-workspace` сейчас
отсутствует и в install-workspace, и в живом дереве (при валидной сборке это нормально).

## 4. Минимальный способ защиты (с оценкой риска)

1. **Уже действующий `webapp_build_guard` + `valid_webapp_bundle`** (стр. 4497, 4553) с флагом
   `webapp_build_protection` — минимален: не ослабляет обычный reclaim при валидной сборке, держит
   workspace/бандлы только когда иначе шлюз останется без webapp. Риск: зависит от полноты
   `gateway_webapp_dists`; новое место обслуживания нужно добавлять в `webapp_gateway_dist_dirs`.
   Откат прост.
2. **Allowlist `webapp_gateway_dist_dirs`** (`disk-reclaim-rules.json`, сейчас `[]`) — доп. места
   обслуживания шлюза. Риск: рассинхрон со списком.
3. **Явная `protected_paths`-запись** (`_protected_paths`, стр. 4459) — самый жёсткий (никогда не
   удаляется, вне TTL, вне счётчика отказов). Риск: навсегда фиксирует путь; для `webapp-workspace`
   (кэш, пересоздаваемый при валидной сборке) — избыточен и не даст очистки при аварийно-полном диске.

**Вывод:** для `.build/webapp-workspace` и `apps/desktop/dist-webapp` минимальный и правильный
механизм — уже стоящий условный страж (`webapp_build_guard`/`valid_webapp_bundle` +
`webapp_build_protection`). Жёсткая `protected_paths`-запись не нужна (она для владельцев данных без
TTL). Изменений не вносилось.

## Ограничения
- Аудит read-only; reclaim не менялся.
- Пути/строки — по живым файлам `01-orchestrator/scripts/` на 2026-12-15.
- Заданный карточкой путь `worktrees/t_3bb3daef/docs` не существует как рабочее дерево.
