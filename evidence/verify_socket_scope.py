"""Прямая проверка логики шага 4 для сокета: foreign_session_in_multi_user.

Обходит неработающую обвязку пробы (adopt_legacy_session падает и на базе шага 3),
вызывая сам шлюз скоупа, который добавил шаг 4.
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

REPO = Path(os.environ.get("PROBE_REPO", "/tmp/a9b16a20/repo"))
home = Path(tempfile.mkdtemp()) / ".hermes"
home.mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)
sys.path.insert(0, str(REPO))

import hermes_acl_identity
import hermes_acl_scope

(home / "config.yaml").write_text(
    "acl:\n  enabled: true\n  multi_user: true\n  identity_trust: untrusted\n", encoding="utf-8")
hermes_acl_scope.acl_enabled = lambda: True
hermes_acl_scope.identity_trust = lambda: "untrusted"
hermes_acl_identity.multi_user_enabled = lambda: True

from gateway.owner_identity import host_owner_subject

OWNER = host_owner_subject()


def _resolve(value, fallback=""):
    login = str(value or "").strip()
    if not login:
        return fallback
    return OWNER if login == "owner" else f"person/{login}"


hermes_acl_identity.resolve_subject = _resolve

from hermes_state import SessionDB
from gateway.session import SessionSource
from gateway.config import Platform
from gateway.session_authority import LiveSession
from gateway.session_subject_scope import foreign_session_in_multi_user, actor_stamps

db = SessionDB(db_path=home / "state.db")
for sid, owner in (("alice-s1", "person/alice"), ("bob-s1", "person/bob"), ("owner-s1", OWNER)):
    db.create_session(sid, source="local", user_id=owner)

authority = SimpleNamespace(db=db)


def src(owner, sid):
    return SessionSource(platform=Platform.LOCAL, chat_id=sid, user_id=owner, chat_type="dm")


alice = SimpleNamespace(subject="person/alice")
bob = SimpleNamespace(subject="person/bob")
owner = SimpleNamespace(subject=OWNER)

print("владелец:", OWNER)
print("actor_stamps(alice):", actor_stamps(alice))
print()
cases = [
    ("alice → своя alice-s1 (ожидается False)", alice, "alice-s1", src("person/alice", "alice-s1"), False),
    ("alice → чужая bob-s1 (ожидается True)", alice, "bob-s1", src("person/bob", "bob-s1"), True),
    ("alice → сессия владельца (ожидается True)", alice, "owner-s1", src(OWNER, "owner-s1"), True),
    ("bob → чужая alice-s1 (ожидается True)", bob, "alice-s1", src("person/alice", "alice-s1"), True),
    ("владелец → bob-s1 (ожидается False)", owner, "bob-s1", src("person/bob", "bob-s1"), False),
    ("alice → строка без владельца (ожидается True)", alice, "orphan", src("", "orphan"), True),
]
fails = 0
for label, actor, sid, source, expected in cases:
    got = foreign_session_in_multi_user(authority, actor, sid, source)
    ok = got == expected
    fails += 0 if ok else 1
    print(f"  {'OK ' if ok else 'FAIL'} {label}: got={got}")

print()
print("== флаг acl.multi_user ВЫКЛЮЧЕН (контракт шага 3) ==")
hermes_acl_identity.multi_user_enabled = lambda: False
for label, actor, sid, source, expected in cases:
    got = foreign_session_in_multi_user(authority, actor, sid, source)
    ok = got is False
    fails += 0 if ok else 1
    print(f"  {'OK ' if ok else 'FAIL'} {label.split('(')[0].strip()}: got={got} (ожидается False)")

db.close()
print()
print("ИТОГ:", "OK — скоуп сокета шага 4 ведёт себя как заявлено" if not fails else f"FAIL — {fails}")
sys.exit(0 if not fails else 1)
