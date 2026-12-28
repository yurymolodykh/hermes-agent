"""Behaviour contract for the simple route classifier (card t_029a07a8).

Positive examples for every declared simple class (web search, OCR, field
extraction, translation, summarization, formatting) and negative examples
for complex, ambiguous and over-budget inputs.
"""

import pytest

from simple_route_classifier import (
    MAX_INPUT_CHARS,
    REJECT_AMBIGUOUS,
    REJECT_COMPLEX,
    REJECT_EMPTY,
    REJECT_OVER_BUDGET,
    REJECT_UNCLASSIFIED,
    SIMPLE_CLASSES,
    classify,
)

POSITIVE_EXAMPLES = [
    ("web_search", "Найди в интернете курс доллара на сегодня"),
    ("ocr", "Распознай текст с изображения скана договора"),
    ("field_extraction", "Извлеки поля ФИО и номер паспорта из документа"),
    ("translation", "Переведи этот абзац с английского на русский"),
    ("summarization", "Кратко изложи основную мысль статьи"),
    ("formatting", "Преобразуй эти данные в формат JSON"),
]

NEGATIVE_EXAMPLES = [
    (REJECT_COMPLEX, "Разработай архитектуру микросервиса и напиши код деплоя"),
    (REJECT_COMPLEX, "Сначала собери данные, затем проанализируй и подготовь отчёт"),
    (REJECT_AMBIGUOUS, "Сделай что-нибудь с этим документом, не знаю даже"),
    (REJECT_OVER_BUDGET, "Переведи " + "текст " * 500),
]


@pytest.mark.parametrize("expected_cls, example", POSITIVE_EXAMPLES)
def test_positive_example_accepted(expected_cls, example):
    result = classify(example)
    assert result.accepted is True
    assert result.cls == expected_cls


def test_every_declared_class_has_a_positive_example():
    covered = {expected_cls for expected_cls, _ in POSITIVE_EXAMPLES}
    assert covered == set(SIMPLE_CLASSES)


@pytest.mark.parametrize("expected_reason, example", NEGATIVE_EXAMPLES)
def test_negative_example_rejected(expected_reason, example):
    result = classify(example)
    assert result.accepted is False
    assert result.cls is None
    assert result.reason.startswith(expected_reason)


def test_over_budget_boundary():
    within = "переведи " + "а" * (MAX_INPUT_CHARS - 9)
    assert classify(within).accepted is True
    beyond = "переведи " + "а" * MAX_INPUT_CHARS
    assert classify(beyond).reason.startswith(REJECT_OVER_BUDGET)


def test_empty_input_rejected():
    assert classify("").reason == REJECT_EMPTY
    assert classify("   \n ").reason == REJECT_EMPTY


def test_unclassified_input_rejected():
    result = classify("Привет, как дела?")
    assert result.accepted is False
    assert result.reason == REJECT_UNCLASSIFIED