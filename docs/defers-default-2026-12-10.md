# Отложенные инструменты: измеренный набор по умолчанию и аддитивный `defer_extra`

Дата: 2026-12-10. Ревизия до правки: `a15f43099c`.

## Что было

- Движковое умолчание `tools.tool_search.defer` — 19 имён, ни `text_to_speech`, ни `manage_connections`, ни крупные холодные схемы вроде `skill_manage` (6 514 б) и `delegate_task` (5 239 б).
- Один профиль (оркестратор) держал собственный список из 37 имён, который **заменял** умолчание целиком: он получал экономию, но терял три имени, объявленные в умолчании холодными (`image_generate`, `desktop_preview`, `read_terminal`), — дрейф.
- Остальные 39 профилей платили за все схемы в каждом запросе.

## На чём построен набор

Замер: 233 094 вызова инструментов с 10.11 по 10.12.2026 по базам состояния всех профилей (`messages` с `role='tool'`, `tool_name`, `timestamp`).

Горячие (оставлены в промпте всегда): `terminal` 102 342, `execute_code` 63 365, `read_file` 19 585, `patch` 9 682, `write_file` 8 790, `search_files` 5 722, `kanban_show` 4 528, `web_search` 3 831, `browser_exec` 2 820, `skill_view` 2 247, `web_extract` 1 870, `kanban_comment` 1 675, `kanban_create` 1 151, `kanban_complete` 996, `vision_analyze` 717, `kanban_list` 344, `process_manage` 330, `clarify` 162.

Холодные (в умолчание): `ap_verified_fact` 2, `read_terminal` 3, `manage_catalog` 6, `text_to_speech` 8, `memory` 8, `kanban_attach_url` 8, `browser_vault` 9, `desktop_preview` 12, `upgreat_graph` 21, `kanban_schedule` 31, `kanban_request_changes` 34, `todo_list` 34, `skills_list` 61, `session_search` 76, `kanban_attachments` 88, `skill_manage` 89, `kanban_link` 96, `delegate_task` 97, `cronjob_manage` 114, `kanban_unblock` 132.

Порог: 0,1 % вызовов. `clarify` отдельно вне набора: A/B показал падение использования структурного вопроса с 18/18 до 7/18 при его отложении.

## Что сделано

1. `hermes_cli/config_defaults.py`: умолчание расширено с 19 до 36 имён (список и обоснование — в комментарии рядом).
2. Новый ключ `tools.tool_search.defer_extra` — **объединение** с разрешённым набором (`defer` сохранён как «заменить целиком», `[]` по-прежнему «всё горячее»). Реализация: `tools/tool_search.py`, `ToolSearchConfig.defer_extra` и `effective_defer_tools`.
3. Профиль оркестратора переведён со своего списка на `defer_extra` (его роль-специфичные холодные имена), дрейф трёх имён закрыт: эффективный набор стал 40 имён против прежних 37.

## Проверки

- Тест `tests/hermes_cli/test_tool_search_defer_defaults.py`: на исходной ревизии `5 failed, 3 passed`, после правки `8 passed`; вместе с `tests/tools/test_deferral_fixes.py` — `24 passed`.
- Прогон по профилям: 40 из 40 имеют оба имени в эффективном наборе; у 39 он равен умолчанию (36), у оркестратора — объединение 40.
- Вес схем из выборки `tests/fixtures/prompt_surface/tools`: у профиля с полным набором из промпта уходит 21 958 байт (≈6 099 токенов) — это схемы `delegate_task`, `manage_connections`, `memory`, `skill_manage`, `skills_list`, `text_to_speech`; `kanban_*` и остальные в выборку не входят, фактическая экономия выше.

## Ограничение

Отложенная загрузка не действует на канале рабочего стола (разбор 28.11.2026). Экономия считается для телеграм- и консольного каналов. Правка вступает в силу после перезапуска шлюза на новом коде.
