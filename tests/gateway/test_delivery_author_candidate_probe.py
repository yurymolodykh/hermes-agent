from types import SimpleNamespace

from gateway.kanban_author_duplicate import author_telegram_addresses
from hermes_cli import kanban_customer


def test_unbound_author_is_not_replaced_with_owner(monkeypatch):
    monkeypatch.setattr(kanban_customer, "delivery_addresses", lambda subject: [])
    task = SimpleNamespace(origin_platform="web", origin_chat_id="web-chat")
    assert author_telegram_addresses(task, []) == []
    print("UNKNOWN: no author telegram; no owner fallback")


def test_bound_author_telegram_address(monkeypatch):
    monkeypatch.setattr(kanban_customer, "delivery_addresses", lambda subject: [("telegram", "author-tg")] if subject == "author" else [])
    task = SimpleNamespace(origin_platform="web", origin_chat_id="web-chat")
    assert author_telegram_addresses(task, [{"delivery_metadata": {"customer_subject": "author"}}]) == ["author-tg"]
    print("BOUND: author telegram resolved from fixture binding")
