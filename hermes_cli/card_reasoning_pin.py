"""card_reasoning_pin — проверяемый пин уровня размышления по классу карточки.

Зачем. Матрица минимально достаточного размышления
(`analysis/reasoning-pin-matrix.md` §3, `analysis/orchestration-depth-spec.md` Т-9,
Г-9) задаёт уровень `reasoning_effort` по типу карточки. До этой проверки уровень
ставился только руками (дашборд/API `set_reasoning_effort`) либо не ставился вовсе:
новые карточки миссии уходили с `reasoning_effort = NULL`, то есть на профилевом
уровне (`profiles/01-orchestrator/config.yaml`: базовый `low`, но `reasoning_overrides`
поднимает qwen4 до `high`).

Правило одно и применяется в одной точке — `kanban_db.create_task` (общий путь CLI,
инструмента `kanban_create` и дашборда):

* карточка объявляет свой класс строкой `КЛАСС-КАРТОЧКИ: <класс>` в теле;
* класс берётся из таблицы `CLASS_EFFORTS`; карточка получает минимальный уровень;
* **неизвестный класс без явного значения не проходит** (`ValueError` со списком
  допустимых классов) — опечатка в классе не должна тихо возвращать карточку на
  профилевый уровень;
* явное значение (`create_task(reasoning_effort=...)`) сильнее пина по классу: подъём
  уровня — отдельное решение автора карточки, и оно видно в строке карточки;
* карточка без маркера класса не пинится (`None`) — совместимость с уже созданными
  карточками и с вызовами, которые класс не объявляют.

Принцип «метка не самоподтверждается»: класс — это заявление автора, но проверить его
можно readback'ом (`select reasoning_effort from tasks where id = ?`) и событием
`created` (в payload пишется выбранный `reasoning_effort` и `reasoning_class`).

Модель и провайдер здесь НЕ пинятся (`model_override`/`provider_override` остаются
`NULL`, Т-10): этот модуль трогает только `reasoning_effort`.

Исключение — запрет, а не пин: на классах `synthesis`/`acceptance`/`rgz-strong`/
`orchestrator` слабая локальная модель (`qwen4`, матрица §5) не закрепляется
(`assert_model_allowed` — ValueError), а карточка приёмки и пишущего аналитического
профиля обязана объявить класс (`assert_class_declared` — иначе `reasoning_effort`
остаётся NULL, то есть профилевым).
"""

from __future__ import annotations

import re
from typing import Optional

#: Заголовок маркера класса в теле карточки. Маркер ведёт строку (markdown-префиксы
#: заголовка/цитаты/списка допустимы) — упоминание в прозе карточку не пинит; тот же
#: приём, что у «ОТКРЫТЫЕ ВХОДЫ» в `kanban_db_open_inputs`.
CLASS_MARKER = "КЛАСС-КАРТОЧКИ"

_LEADING_MD = " \t#*>-–—+"
_MARKER_RE = re.compile(
    r"^[ \t#*>\-–—+]*(?:" + CLASS_MARKER + r")\s*:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)

#: Таблица классов из матрицы §3 (минимально достаточный уровень — не «постоянный max»).
#: Ключи — канонические классы; синонимы сводятся в `_ALIASES`.
CLASS_EFFORTS: dict[str, str] = {
    "simple": "low",              # классы 1–10: один проверяемый результат, без синтеза
    "research": "medium",         # класс 11: разведка до насыщения
    "synthesis": "high",          # класс 12: синтез, допуск к производству
    "implementation": "medium",   # класс 13: механическая правка с тестом
    "implementation-gate": "high",  # класс 13, исключение: правка вносит проверку/гейт
    "acceptance": "high",         # класс 14: техническая и содержательная приёмка
    "rgz-strong": "high",         # класс 15: РГЗ Ф0–Ф3, Ф6, Ф7
    "rgz-waves": "medium",        # класс 16: РГЗ Ф4–Ф5 (рутинные волны)
    "orchestrator": "high",       # класс 17: оркестратор 01
    "cron": "low",                # класс 18: кроны/периодические задачи
    "tech": "low",                # техработы: минимально достаточное размышление (решение владельца 27.12.2026)
}

_ALIASES: dict[str, str] = {
    "simple-search": "simple",
    "простая": "simple",
    "разведка": "research",
    "синтез": "synthesis",
    "внедрение": "implementation",
    "реализация": "implementation",
    "внедрение-гейт": "implementation-gate",
    "приемка": "acceptance",
    "приёмка": "acceptance",
    "ргз-фазы": "rgz-strong",
    "ргз-волны": "rgz-waves",
    "оркестратор": "orchestrator",
    "крон": "cron",
    "техработы": "tech",
}

#: Класс карточки, объявленный в теле, или None (маркера нет).
_TOKEN_SPLIT = re.compile(r"[\s,;:()]+")


def declared_class(body: Optional[str]) -> Optional[str]:
    """Первый объявленный в теле класс карточки (сырой токен, как его написал автор)."""
    if not body:
        return None
    m = _MARKER_RE.search(body)
    if not m:
        return None
    raw = m.group(1).strip()
    token = _TOKEN_SPLIT.split(raw)[0] if raw else ""
    return token.strip(".,;:!?»«\"'`").lower() or None


def canonical_class(token: Optional[str]) -> Optional[str]:
    """Канонический класс по токену (`simple-search` -> `simple`), либо None."""
    if not token:
        return None
    key = token.strip().lower()
    key = _ALIASES.get(key, key)
    return key if key in CLASS_EFFORTS else None


def allowed_classes() -> list[str]:
    """Список допустимых классов для сообщения об отказе."""
    return sorted(CLASS_EFFORTS)


# --- закрепление модели на синтезе и приёмке (матрица §5) -------------------

#: Классы, на которых модель и провайдер НЕ пинятся (матрица §5: маршрут выбирает
#: профиль). Слабая локальная модель здесь — тихая деградация качества: синтез
#: `t_77c3bc7a` ушёл на `qwen4-35b-a3b`, приёмка `t_fedd7770` — туда же.
MODEL_PIN_FORBIDDEN_CLASSES: frozenset[str] = frozenset({
    "synthesis", "acceptance", "rgz-strong", "orchestrator",
})

#: Подстрока модели, которую нельзя закреплять на классах выше (регистр не важен):
#: локальная 35B-модель простой ветки Qwen 4 (решение владельца 22.12.2026 —
#: простая ветка Qwen4 остаётся; синтез и приёмку она не обслуживает).
FORBIDDEN_MODEL_MARKER = "qwen4"

MODEL_PIN_REFUSAL = (
    "модель на синтез/приёмку не пинится (матрица §5); "
    "снять --model/--provider или изменить класс"
)

#: Профили приёмки: их карточка обязана объявить класс — иначе `reasoning_effort`
#: остаётся NULL, то есть на профилевом уровне (матрица §3: приёмка — `high`).
ACCEPTANCE_ASSIGNEES: frozenset[str] = frozenset({
    "09-independent-reviewer", "15-sre-qa",
})

#: Пишущие аналитические профили: их карточка тоже обязана объявить класс (решение
#: 30.12.2026). Факт: за 14 дней 612 из 871 карточки этих профилей ушли с
#: `reasoning_effort = NULL` — то есть на профилевом `low`, который пишущей
#: аналитике не хватает (12-археолог/06-методолог/07-документ в матрице §3 идут
#: синтезом и разведкой, а не простой веткой).
ANALYSIS_ASSIGNEES: frozenset[str] = frozenset({
    "12-archaeologist", "06-contest-methodologist", "07-document-producer",
})

#: Профили, для которых класс карточки обязателен (гейт `assert_class_declared`).
CLASS_DECLARATION_REQUIRED: frozenset[str] = (
    ACCEPTANCE_ASSIGNEES | ANALYSIS_ASSIGNEES
)

#: Профили анализа и методики: слабая модель не пинится НИКОГДА, независимо от
#: строки «КЛАСС-КАРТОЧКИ» (поправка владельца 30.12.2026: «анализ, синтез и приёмка
#: не выполняются на слабой модели qwen4-35b — ни на 4090, ни на летово»). Пин qwen4
#: остаётся допустимым только для механических карточек: сбор, извлечение,
#: RAG-паспорта, скрипты.
MODEL_PIN_FORBIDDEN_ASSIGNEES: frozenset[str] = frozenset({
    "12-archaeologist", "06-contest-methodologist",
})

ACCEPTANCE_CLASS_MISSING = (
    f"карточка приёмки без строки «{CLASS_MARKER}: …» — укажи класс из "
    f"{', '.join(allowed_classes())} (строка «{CLASS_MARKER}: acceptance» для "
    f"приёмки; матрица: analysis/reasoning-pin-matrix.md §3)."
)

#: Текст отказа для пишущего аналитического профиля: та же форма, что у приёмки, но
#: с подсказкой про синтез/разведку (класс задаёт уровень сам, `low` — профилевый).
ANALYSIS_CLASS_MISSING = (
    f"карточка пишущего аналитического профиля без строки «{CLASS_MARKER}: …» — "
    f"укажи класс из {', '.join(allowed_classes())} (строка «{CLASS_MARKER}: "
    f"synthesis» для синтеза и отчёта, «{CLASS_MARKER}: research» для разведки; "
    f"матрица: analysis/reasoning-pin-matrix.md §3)."
)


def assert_model_allowed(
    cls: Optional[str], model: Optional[str], provider: Optional[str] = None,
    assignee: Optional[str] = None,
) -> None:
    """``ValueError``, если закреплена слабая модель там, где она запрещена.

    Два независимых признака запрета (оба ловят ``qwen4`` подстрокой без регистра):

    * класс — ``MODEL_PIN_FORBIDDEN_CLASSES`` (``cls``, канонический; ``None`` —
      класс не объявлен, этот признак молчит);
    * исполнитель — ``MODEL_PIN_FORBIDDEN_ASSIGNEES`` (``assignee``; срабатывает
      и без строки «КЛАСС-КАРТОЧКИ»).

    ``model``/``provider`` склеиваются в одну строку поиска: провайдер
    ``qwen4-4090`` ловится и без имени модели.
    """
    haystack = f"{model or ''} {provider or ''}".lower()
    if FORBIDDEN_MODEL_MARKER in haystack:
        canonical = canonical_class(cls)
        if canonical in MODEL_PIN_FORBIDDEN_CLASSES:
            raise ValueError(
                f"kanban: {MODEL_PIN_REFUSAL} — класс {canonical}, "
                f"модель {model or provider!r}."
            )
        author = (assignee or "").strip().lower()
        if author in MODEL_PIN_FORBIDDEN_ASSIGNEES:
            raise ValueError(
                f"kanban: {MODEL_PIN_REFUSAL} — исполнитель {author} (анализ и "
                f"методика идут только основным сильным маршрутом), "
                f"модель {model or provider!r}."
            )


def assert_class_declared(assignee: Optional[str], body: Optional[str]) -> None:
    """``ValueError``, если карточка обязанного профиля не объявила класс.

    Профили приёмки (``ACCEPTANCE_ASSIGNEES``) без строки ``КЛАСС-КАРТОЧКИ``
    получали `reasoning_effort = NULL` — то есть профилевый уровень (инцидент
    `t_545a6503`: приёмка на `low`). С 30.12.2026 то же требование действует на
    пишущие аналитические профили (``ANALYSIS_ASSIGNEES``: 12-археолог,
    06-методолог, 07-документ — 612 из 871 их карточки за 14 дней ушли с NULL, то
    есть на профилевом `low`). Их карточка обязана объявить класс, притом
    известный: опечатка в классе при явном ``reasoning_effort`` иначе прошла бы
    мимо пина ``apply_reasoning_pin``.
    """
    name = (assignee or "").strip().lower()
    if name not in CLASS_DECLARATION_REQUIRED:
        return
    if canonical_class(declared_class(body)) is not None:
        return
    if name in ACCEPTANCE_ASSIGNEES:
        raise ValueError(f"kanban: {ACCEPTANCE_CLASS_MISSING}")
    raise ValueError(f"kanban: {ANALYSIS_CLASS_MISSING}")


def apply_reasoning_pin(
    body: Optional[str], explicit: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Итоговый `reasoning_effort` карточки и объявленный класс.

    ``explicit`` (уже нормализованный) сильнее пина по классу. Класс без явного значения
    даёт уровень из `CLASS_EFFORTS`; неизвестный класс без явного значения — ``ValueError``
    со списком допустимых классов; маркера нет — ``(explicit, None)``.
    """
    token = declared_class(body)
    if token is None:
        return explicit, None
    cls = canonical_class(token)
    if cls is None:
        if explicit:
            return explicit, token
        raise ValueError(
            f"kanban: неизвестный класс карточки {token!r} в «{CLASS_MARKER}: …» — "
            f"укажи класс из {', '.join(allowed_classes())} или задай reasoning_effort явно "
            f"(матрица: analysis/reasoning-pin-matrix.md §3)."
        )
    if explicit:
        return explicit, cls
    return CLASS_EFFORTS[cls], cls


__all__ = [
    "CLASS_EFFORTS",
    "CLASS_MARKER",
    "ACCEPTANCE_ASSIGNEES",
    "ANALYSIS_ASSIGNEES",
    "CLASS_DECLARATION_REQUIRED",
    "MODEL_PIN_FORBIDDEN_CLASSES",
    "MODEL_PIN_FORBIDDEN_ASSIGNEES",
    "allowed_classes",
    "apply_reasoning_pin",
    "assert_class_declared",
    "assert_model_allowed",
    "canonical_class",
    "declared_class",
]
