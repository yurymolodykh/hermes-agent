"""Simple route classifier for the short-route mission (card t_029a07a8).

Recognises the simple atomic task classes that may be routed to the cheap
Qwen 4 short route, and rejects complex, ambiguous, over-budget or
unclassifiable inputs so they stay on the normal decomposition lane.

Deterministic and rule-based on purpose: the short route must be cheap and
predictable, so classification never calls an LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# Inputs longer than this exceed the short-route budget and are rejected.
MAX_INPUT_CHARS = 2000

# The declared simple atomic classes. Order = matching priority.
SIMPLE_CLASSES = (
    "ocr",
    "field_extraction",
    "web_search",
    "translation",
    "summarization",
    "formatting",
)

# Rejection reasons.
REJECT_COMPLEX = "complex"
REJECT_AMBIGUOUS = "ambiguous"
REJECT_OVER_BUDGET = "over_budget"
REJECT_EMPTY = "empty"
REJECT_UNCLASSIFIED = "unclassified"

_CLASS_PATTERNS: dict[str, tuple[str, ...]] = {
    "ocr": (
        r"\bocr\b",
        r"распозна[йе].{0,40}текст",
        r"текст.{0,40}(изображени|скан|фото)",
        r"(изображени|скан|фото).{0,40}текст",
    ),
    "field_extraction": (
        r"извлеки.{0,60}(поле|данные|реквизиты|значени)",
        r"вытащи.{0,60}(поле|данные|реквизиты)",
        r"extract.{0,40}fields?",
        r"извлеки.{0,40}из документа",
    ),
    "web_search": (
        r"(найди|поищи|ищи).{0,60}(в интернете|в сети|в вебе|онлайн)",
        r"(web|интернет|сети).{0,30}поиск",
        r"search the web",
        r"узнай.{0,40}(факт|цену|курс|новост)",
        r"проверь факт",
    ),
    "translation": (
        r"\bпереведи\b",
        r"\btranslate\b",
        r"перевод.{0,30}(текст|абзац|документ)",
    ),
    "summarization": (
        r"\bкратко\b",
        r"\bсаммари\b",
        r"\bреюзюм",
        r"\bsummar",
        r"сократи.{0,40}(текст|статью|абзац)",
        r"выдели.{0,30}главн",
    ),
    "formatting": (
        r"преобразуй.{0,40}(формат|json|csv|таблиц)",
        r"оформи.{0,40}(формат|json|csv|таблиц|список)",
        r"convert.{0,30}(json|csv|format)",
        r"формат.{0,30}(json|csv)",
    ),
}

_COMPLEX_PATTERNS: tuple[str, ...] = (
    r"разработай",
    r"разработать",
    r"спроектируй",
    r"реализуй",
    r"напиши.{0,30}(код|скрипт|программ|приложен)",
    r"деплой",
    r"разверни",
    r"рефактор",
    r"оптимизируй.{0,30}(код|алгоритм|систем)",
    r"исправь.{0,30}(баг|ошибк)",
    r"отладь",
    r"архитектур",
    r"исследуй.{0,40}(и|а|,).{0,40}(сравни|синтез|предлож|анализ)",
    r"сравни.{0,40}(и|а|,).{0,40}(выбери|обоснуй)",
    r"\bimplement\b",
    r"\brefactor\b",
    r"\bdeploy\b",
    r"\bdesign\b.{0,40}(system|architecture)",
)

_STEP_MARKERS: tuple[str, ...] = (
    r"\bсначала\b",
    r"\bзатем\b",
    r"\bпосле этого\b",
    r"\bи потом\b",
    r"\bпотом\b",
    r"\bfirst\b",
    r"\bthen\b",
    r"\bafter that\b",
    r"\bnext\b",
)

_AMBIGUOUS_PATTERNS: tuple[str, ...] = (
    r"что[- ]нибудь",
    r"что угодно",
    r"как[- ]нибудь",
    r"какой[- ]нибудь",
    r"не знаю",
    r"не уверен",
    r"наверное",
    r"возможно,?",
    r"something",
    r"anything",
    r"whatever",
    r"not sure",
    r"\bmaybe\b",
)


@dataclass(frozen=True)
class Classification:
    """Result of classifying one task input.

    ``accepted`` is True only for the declared simple classes; every
    rejection carries a human-readable ``reason``.
    """

    accepted: bool
    cls: Optional[str]
    reason: str


def _count_step_markers(text: str) -> int:
    return sum(1 for marker in _STEP_MARKERS if re.search(marker, text))


def _matches_any(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def _match_class(text: str) -> Optional[str]:
    for cls in SIMPLE_CLASSES:
        if _matches_any(text, _CLASS_PATTERNS[cls]):
            return cls
    return None


def classify(text: str) -> Classification:
    """Classify a task input for the short route.

    Rejection order: empty → over_budget → complex → ambiguous →
    class match → unclassified. The first matching rule wins.
    """
    stripped = (text or "").strip()
    if not stripped:
        return Classification(False, None, REJECT_EMPTY)
    if len(stripped) > MAX_INPUT_CHARS:
        return Classification(
            False, None,
            f"{REJECT_OVER_BUDGET}: {len(stripped)} > {MAX_INPUT_CHARS} символов",
        )
    lowered = stripped.lower()
    if _matches_any(lowered, _COMPLEX_PATTERNS):
        return Classification(False, None, REJECT_COMPLEX)
    if _count_step_markers(lowered) >= 2:
        return Classification(False, None, REJECT_COMPLEX)
    if lowered.count("?") >= 2:
        return Classification(False, None, REJECT_COMPLEX)
    if _matches_any(lowered, _AMBIGUOUS_PATTERNS):
        return Classification(False, None, REJECT_AMBIGUOUS)
    cls = _match_class(lowered)
    if cls is not None:
        return Classification(True, cls, f"simple:{cls}")
    return Classification(False, None, REJECT_UNCLASSIFIED)