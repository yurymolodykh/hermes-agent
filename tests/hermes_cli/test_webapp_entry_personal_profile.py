"""Entry redirect on a shared gateway: a person lands on their own profile, not the operator's."""
from types import SimpleNamespace

import pytest

import hermes_cli.web_server_dashboard as wd


class FakeRequest:
    def __init__(self, query=None, login=None):
        self.query_params = dict(query or {})
        self.state = SimpleNamespace(session=SimpleNamespace(user_id=login) if login else None)


def _state(surface="webapp"):
    return SimpleNamespace(ui_surface=surface)


@pytest.fixture
def installed(monkeypatch):
    """Only ``01-maria-safronova`` and ``01-orchestrator`` exist on this install."""
    real = {"01-maria-safronova", "01-orchestrator"}
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda name: name in real)
    monkeypatch.setattr("hermes_cli.user_admin.personal_profile_name",
                        lambda login: "01-" + login.replace(".", "-"))
    monkeypatch.setenv("HERMES_WEBAPP_DEFAULT_PROFILE", "01-orchestrator")


def test_person_lands_on_own_profile(installed):
    resp = wd.webapp_entry_redirect("", FakeRequest(login="maria.safronova"), _state())
    assert resp is not None
    assert resp.headers["location"] == "/?profile=01-maria-safronova"


def test_login_without_personal_profile_keeps_working_profile(installed):
    resp = wd.webapp_entry_redirect("", FakeRequest(login="visitor"), _state())
    assert resp.headers["location"] == "/?profile=01-orchestrator"


def test_anonymous_keeps_working_profile(installed):
    resp = wd.webapp_entry_redirect("", FakeRequest(), _state())
    assert resp.headers["location"] == "/?profile=01-orchestrator"


def test_explicit_profile_is_left_alone(installed, monkeypatch):
    monkeypatch.setattr(wd, "_profile_visible_to_request", lambda request, name: True)
    resp = wd.webapp_entry_redirect("", FakeRequest(query={"profile": "01-ksenia-kozlovskaya"},
                                                    login="maria.safronova"), _state())
    assert resp is None


def test_unreadable_profile_in_address_is_replaced_by_own(installed, monkeypatch):
    """A saved ``?profile=01-orchestrator`` must not open empty for someone who cannot read it."""
    monkeypatch.setattr(wd, "_profile_visible_to_request", lambda request, name: False)
    resp = wd.webapp_entry_redirect("", FakeRequest(query={"profile": "01-orchestrator"},
                                                    login="maria.safronova"), _state())
    assert resp is not None
    assert resp.headers["location"] == "/?profile=01-maria-safronova"


def test_unreadable_profile_without_personal_profile_is_left_alone(installed, monkeypatch):
    monkeypatch.setattr(wd, "_profile_visible_to_request", lambda request, name: False)
    resp = wd.webapp_entry_redirect("", FakeRequest(query={"profile": "01-orchestrator"},
                                                    login="visitor"), _state())
    assert resp is None


def test_visible_probe_uses_acl_and_lets_operator_through(installed, monkeypatch):
    monkeypatch.setattr(wd, "_signed_in_personal_profile", lambda request: "01-maria-safronova")
    calls = {}

    def fake_require(request, name):
        calls["name"] = name
        raise wd.HTTPException(status_code=404, detail="gone")

    monkeypatch.setattr("hermes_acl_profiles.require_visible", fake_require)
    assert wd._profile_visible_to_request(FakeRequest(login="maria.safronova"), "01-orchestrator") is False
    assert calls["name"] == "01-orchestrator"
    assert wd._profile_visible_to_request(FakeRequest(), "01-orchestrator") is True


def test_visibility_probe_failure_keeps_address(installed, monkeypatch):
    def boom(request, name):
        raise RuntimeError("boom")

    monkeypatch.setattr("hermes_acl_profiles.require_visible", boom)
    assert wd._profile_visible_to_request(FakeRequest(login="maria.safronova"), "01-orchestrator") is True


def test_deep_link_and_other_surfaces_are_left_alone(installed):
    assert wd.webapp_entry_redirect("chat", FakeRequest(login="maria.safronova"), _state()) is None
    assert wd.webapp_entry_redirect("", FakeRequest(login="maria.safronova"), _state("dashboard")) is None


def test_profile_probe_failure_falls_back(monkeypatch):
    monkeypatch.setenv("HERMES_WEBAPP_DEFAULT_PROFILE", "01-orchestrator")
    monkeypatch.setattr("hermes_cli.profiles.profile_exists", lambda name: True)
    monkeypatch.setattr("hermes_cli.user_admin.personal_profile_name",
                        lambda login: (_ for _ in ()).throw(RuntimeError("boom")))
    resp = wd.webapp_entry_redirect("", FakeRequest(login="maria.safronova"), _state())
    assert resp.headers["location"] == "/?profile=01-orchestrator"


def _bootstrap_state(surface="webapp", launcher=""):
    return SimpleNamespace(state=SimpleNamespace(ui_surface=surface, initial_profile=launcher))


def test_bootstrap_scopes_the_signed_in_person_to_their_own_profile(installed, monkeypatch):
    """First paint must name the person's own profile, not the operator's: the SPA's fallback
    scope otherwise asks the ACL for a profile the person cannot read, gets 404 and the chat
    never connects."""
    monkeypatch.setattr("hermes_cli.web_server_profiles.serving_profile_name", lambda: "default")
    initial, serving = wd.bootstrap_profile_names(FakeRequest(login="maria.safronova"), _bootstrap_state())
    assert initial == "01-maria-safronova"
    assert serving == "01-maria-safronova"


def test_bootstrap_keeps_the_process_profile_for_anonymous_webapp(installed, monkeypatch):
    monkeypatch.setattr("hermes_cli.web_server_profiles.serving_profile_name", lambda: "default")
    assert wd.bootstrap_profile_names(FakeRequest(), _bootstrap_state()) == ("", "default")


def test_bootstrap_leaves_other_surfaces_alone(installed, monkeypatch):
    monkeypatch.setattr("hermes_cli.web_server_profiles.serving_profile_name", lambda: "default")
    request = FakeRequest(login="maria.safronova")
    assert wd.bootstrap_profile_names(request, _bootstrap_state("dashboard")) == ("", "default")
