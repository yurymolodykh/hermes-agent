"""Behaviour contract for ``_Collector._log_duplicate_subs``.

The duplicate-subscription warning is an audit hint about a durable ROW, so it must fire
once per distinct duplicate group — not once per notifier tick (every 5s), which turned it
into ~99% of the gateway log. It must also stay quiet for the ordinary two-channel case
(one ``local`` DM + one ``telegram`` DM for the same person), which is two destinations,
not a duplicate.
"""

import logging

import pytest

from gateway.kanban_watchers_notifier import _Collector


def _sub(task_id="t_abc12345", profile="p1", platform="local", chat_id="c1",
         person="uid:1001", chat_type="dm", thread_id=None):
    return {
        "task_id": task_id,
        "notifier_profile": profile,
        "platform": platform,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "chat_type": chat_type,
        "user_id": person,
        "user_id_alt": "",
    }


@pytest.fixture()
def collector(monkeypatch):
    monkeypatch.setattr("gateway.kanban_watchers_notifier._REPORTED_DUP_SUB_GROUPS", set())
    # __init__ touches the runner/config plumbing; the warning path needs no instance state.
    return object.__new__(_Collector)


def _warnings(caplog):
    return [r for r in caplog.records if "subscriptions for profile" in r.getMessage()]


def test_distinct_dm_rows_for_one_person_warn_once_across_ticks(collector, caplog):
    subs = [_sub(chat_id="c1"), _sub(chat_id="c2")]
    with caplog.at_level(logging.WARNING):
        for _tick in range(5):
            collector._log_duplicate_subs(subs)
    assert len(_warnings(caplog)) == 1, "a durable duplicate row must be journalled once, not per tick"


def test_local_plus_telegram_is_not_a_duplicate(collector, caplog):
    subs = [_sub(platform="local", chat_id="local-aaa"),
            _sub(platform="telegram", chat_id="125805788")]
    with caplog.at_level(logging.WARNING):
        collector._log_duplicate_subs(subs)
    assert _warnings(caplog) == [], "two platforms are two destinations, not a duplicate delivery"


def test_group_and_thread_rows_are_never_duplicates(collector, caplog):
    subs = [_sub(chat_id="g1", chat_type="group"), _sub(chat_id="g2", chat_type="group"),
            _sub(chat_id="dm1", thread_id="7"), _sub(chat_id="dm2", thread_id="8")]
    with caplog.at_level(logging.WARNING):
        collector._log_duplicate_subs(subs)
    assert _warnings(caplog) == []


def test_a_group_that_recurs_after_being_folded_away_warns_again(collector, caplog):
    dup = [_sub(chat_id="c1"), _sub(chat_id="c2")]
    with caplog.at_level(logging.WARNING):
        collector._log_duplicate_subs(dup)
        collector._log_duplicate_subs([_sub(chat_id="c1")])  # folded away -> forgotten
        collector._log_duplicate_subs(dup)                   # genuinely back
    assert len(_warnings(caplog)) == 2


def test_two_people_on_one_card_are_not_duplicates(collector, caplog):
    subs = [_sub(chat_id="c1", person="uid:1001"), _sub(chat_id="c2", person="uid:1002")]
    with caplog.at_level(logging.WARNING):
        collector._log_duplicate_subs(subs)
    assert _warnings(caplog) == []
