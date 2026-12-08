"""Root-anchored delivery inbox + old-link inbox fallback (t_e3dd6d54).

Two regressions this locks in:

* ``delivery_dir_for`` is anchored to the PLATFORM root
  (:func:`hermes_constants.get_default_hermes_root`), not the scoped profile home. A gateway turn
  that hands a file over runs in its PROFILE's process (``HERMES_HOME=<root>/profiles/<name>``)
  while the web server that serves the file answers from the root; anchoring both to the root keeps
  the write location and the serve root the SAME directory (the reported ``delivery`` path split).

* ``delivery_inbox_fallback`` answers an old out-of-roots download link with the SAME-NAMED file in
  the recipient's own inbox instead of 403, without ever widening a boundary to a neighbour's file.
"""
import pytest

from hermes_acl_results import (
    _within,
    delivery_dir_for,
    delivery_inbox_fallback,
)


class _Session:
    user_id = "person/alice"


class _Request:
    state = type("st", (), {"session": _Session()})()


@pytest.fixture
def subject():
    return "person/alice"


@pytest.fixture
def alice_request():
    return _Request()


def test_delivery_dir_is_anchored_to_root_not_profile_home(monkeypatch, tmp_path):
    """A profile-scoped process and the root must agree on ONE delivery inbox (the bug)."""
    root = tmp_path / ".hermes"
    profile_home = root / "profiles" / "01-orchestrator"
    profile_home.mkdir(parents=True)

    from hermes_constants import get_default_hermes_root, get_hermes_home

    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: profile_home)

    inbox = delivery_dir_for("person/maria.safronova")
    # Must be under the ROOT, not under the profile home.
    assert inbox == root / "delivery" / "person_maria.safronova"
    assert profile_home / "delivery" not in inbox.parents
    # Same function, same answer, in BOTH process scopes.
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: root)
    assert delivery_dir_for("person/maria.safronova") == inbox


def test_delivery_inbox_fallback_serves_same_name_from_own_inbox(
    monkeypatch, tmp_path, alice_request
):
    root = tmp_path / ".hermes"
    inbox = root / "delivery" / "person_alice"
    inbox.mkdir(parents=True)
    (inbox / "report.pdf").write_bytes(b"INBOX")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)

    out_of_roots = tmp_path / "Downloads" / "report.pdf"
    got = delivery_inbox_fallback(alice_request, out_of_roots)
    assert got == inbox / "report.pdf"


def test_delivery_inbox_fallback_none_when_basename_absent(monkeypatch, tmp_path, alice_request):
    root = tmp_path / ".hermes"
    inbox = root / "delivery" / "person_alice"
    inbox.mkdir(parents=True)
    (inbox / "report.pdf").write_bytes(b"INBOX")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    assert delivery_inbox_fallback(alice_request, tmp_path / "Downloads" / "absent.pdf") is None


def test_delivery_inbox_fallback_never_leaks_a_neighbour(monkeypatch, tmp_path):
    """The slug derives from the SUBJECT: alice's link can only ever hit alice's inbox."""
    root = tmp_path / ".hermes"
    alice_inbox = root / "delivery" / "person_alice"
    bob_inbox = root / "delivery" / "person_bob"
    alice_inbox.mkdir(parents=True); bob_inbox.mkdir(parents=True)
    (alice_inbox / "report.pdf").write_bytes(b"ALICE")
    (bob_inbox / "report.pdf").write_bytes(b"BOB")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)

    class Req:
        state = type("st", (), {"session": _Session()})()

    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    target = tmp_path / "Downloads" / "report.pdf"
    got = delivery_inbox_fallback(Req(), target)
    # alice resolves to alice's own copy, never bob's
    assert got == alice_inbox / "report.pdf"
    assert got != bob_inbox / "report.pdf"
    assert _within((alice_inbox,), bob_inbox / "report.pdf") is False


def test_delivery_inbox_fallback_unscoped_is_none(monkeypatch, tmp_path, alice_request):
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: tmp_path / ".hermes")
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: False)
    assert delivery_inbox_fallback(alice_request, tmp_path / "Downloads" / "x.pdf") is None


def test_delivery_inbox_fallback_serves_same_name_from_subject_own_root(
    monkeypatch, tmp_path, alice_request
):
    """General rule: a file addressed to the subject downloads wherever its in-roots copy lies.

    The 08.12 bug: a handout that a producer placed in the recipient's OWN profile tree (not their
    delivery inbox) still 403'd because ``delivery_inbox_fallback`` only searched the inbox. The
    same function must serve the same-named file from ANY of the subject's own roots — the profile
    home, not just the inbox (t_8f822292).
    """
    root = tmp_path / ".hermes"
    own_profile = tmp_path / "profiles" / "01-alice"
    (own_profile / "artifacts").mkdir(parents=True)
    (own_profile / "artifacts" / "tablets.docx").write_bytes(b"OWN-ROOT-COPY")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    # Restrict subject_roots to the controlled tmp tree so the test is deterministic.
    monkeypatch.setattr(
        "hermes_acl_results.subject_roots", lambda s: (own_profile,))
    out_of_roots = tmp_path / "Downloads" / "tablets.docx"
    (out_of_roots).parent.mkdir(exist_ok=True)
    (out_of_roots).write_bytes(b"OUT-OF-ROOTS")
    got = delivery_inbox_fallback(alice_request, out_of_roots)
    assert got is not None
    assert got == own_profile / "artifacts" / "tablets.docx"
    assert got.read_bytes() == b"OWN-ROOT-COPY"


def test_delivery_inbox_fallback_refuses_basename_not_in_subject_roots(
    monkeypatch, tmp_path, alice_request
):
    """A stranger's file stays refused: a basename that is nowhere in the subject's own roots
    (only in a neighbour's tree) still resolves to ``None`` and the original path answers 403."""
    root = tmp_path / ".hermes"
    bob_profile = tmp_path / "profiles" / "01-bob"
    bob_profile.mkdir(parents=True)
    (bob_profile / "private.docx").write_bytes(b"BOB-ONLY")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    alice_home = tmp_path / "profiles" / "01-alice"
    alice_home.mkdir(parents=True)
    (alice_home / "x.pdf").write_bytes(b"ALICE")
    monkeypatch.setattr("hermes_acl_results.subject_roots", lambda s: (alice_home,))
    assert delivery_inbox_fallback(alice_request, tmp_path / "shared" / "private.docx") is None


def test_delivery_inbox_fallback_refuses_when_same_name_in_two_own_roots(
    monkeypatch, tmp_path, alice_request
):
    """A same-named file in TWO of the subject's OWN roots is an ambiguity, not a handover.

    Two distinct copies of ``report.docx`` (one in the delivery inbox, one in the profile
    home) both satisfy ``same-named file in the subject's own roots``. Picking the first
    found silently would hand out whatever copy the root order happens to surface first —
    worse than an honest refusal. The subject's own copy is not uniquely addressable, so the
    fallback declines (``None``) and the original path answers 403 (t_8f822292).
    """
    root = tmp_path / ".hermes"
    inbox = root / "delivery" / "person_alice"
    inbox.mkdir(parents=True)
    (inbox / "report.docx").write_bytes(b"INBOX-VERSION")
    home = tmp_path / "profiles" / "01-alice"
    (home / "Downloads").mkdir(parents=True)
    (home / "Downloads" / "report.docx").write_bytes(b"HOME-VERSION")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    # Both copies are in the subject's OWN roots, in either order.
    roots = (inbox, home)
    monkeypatch.setattr("hermes_acl_results.subject_roots", lambda s: roots)
    target = tmp_path / "Downloads" / "report.docx"
    assert delivery_inbox_fallback(alice_request, target) is None
    # Order must not matter: the pair is ambiguous either way, so it still refuses.
    monkeypatch.setattr("hermes_acl_results.subject_roots", lambda s: (home, inbox))
    assert delivery_inbox_fallback(alice_request, target) is None


def test_delivery_inbox_fallback_serves_unique_same_name_across_own_roots(
    monkeypatch, tmp_path, alice_request
):
    """Exactly one same-named copy across all the subject's own roots is served.

    With a single candidate the subject's intent is unambiguous, so the fallback still hands
    it out even though it sits in a non-inbox own root (t_8f822292).
    """
    root = tmp_path / ".hermes"
    inbox = root / "delivery" / "person_alice"
    inbox.mkdir(parents=True)
    (inbox / "report.docx").write_bytes(b"INBOX-VERSION")
    home = tmp_path / "profiles" / "01-alice"
    home.mkdir(parents=True)
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda *a, **k: root)
    monkeypatch.setattr("hermes_acl_results.scoped", lambda req: True)
    monkeypatch.setattr("hermes_acl_results.request_subject", lambda req: "person/alice")
    monkeypatch.setattr("hermes_acl_results._verified", lambda s: True)
    monkeypatch.setattr("hermes_acl_results.subject_roots", lambda s: (home, inbox))
    target = tmp_path / "Downloads" / "report.docx"
    got = delivery_inbox_fallback(alice_request, target)
    assert got == inbox / "report.docx"
    assert got.read_bytes() == b"INBOX-VERSION"

