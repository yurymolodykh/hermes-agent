from types import SimpleNamespace

import hermes_acl_bindings as bindings
from gateway.kanban_author_duplicate import author_telegram_addresses


def test_unbound_author_is_not_replaced_with_owner(monkeypatch):
    # The subscription trace alone is not proof of a binding: no registry record -> no address,
    # and the owner's Telegram is never substituted for an unknown author.
    monkeypatch.setattr(bindings, "load_cached", lambda: bindings.Bindings())
    task = SimpleNamespace(created_by="person/nobody", origin_platform="web", origin_chat_id="web-chat")
    subs = [{"delivery_metadata": {"customer_subject": "author"}}]
    assert author_telegram_addresses(task, subs) == []
    assert author_telegram_addresses(task, []) == []
    print("UNKNOWN: no author telegram; no owner fallback")


def test_bound_author_telegram_address(monkeypatch):
    # Only a tg: stamp on the creator's own personal registry record resolves the address.
    registry = bindings.Bindings(persons={
        "person/author": bindings.PersonRecord(
            slug="person/author", display_name="Author", subjects=("tg:author-tg",),
        ),
    })
    monkeypatch.setattr(bindings, "load_cached", lambda: registry)
    task = SimpleNamespace(created_by="person/author", origin_platform="web", origin_chat_id="web-chat")
    assert author_telegram_addresses(task, [{"delivery_metadata": {"customer_subject": "author"}}]) == ["author-tg"]
    assert author_telegram_addresses(task, []) == ["author-tg"]
    print("BOUND: author telegram resolved from explicit ACL binding")
