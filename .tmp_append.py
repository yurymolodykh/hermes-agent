

# ---------------------------------------------------------------------------
# end to end: the real routers over a real store, one verified colleague
# ---------------------------------------------------------------------------

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

ALICE_ROOT = "01-alice"
BOB_ROOT = "01-bob"
KANBAN_TEXT = "секрет прогона: токен бота 123456:AAH-секрет"
ALICE_TEXT = "моя личная переписка"


class _Session:
    def __init__(self, user_id):
        self.user_id, self.provider, self.issuer = user_id, "basic", ""


@pytest.fixture
def live_shared_store(tmp_path, monkeypatch):
    """A real shared-profile ``state.db`` plus a registry that declares it shared."""
    import hermes_acl_bindings as hb
    import hermes_acl_identity
    import hermes_acl_scope
    from hermes_cli import profiles as profiles_mod
    from hermes_state import SessionDB

    home = tmp_path / ".hermes"
    root = home / "profiles"
    homes = {"default": home}
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    for name in (ALICE_ROOT, BOB_ROOT, SHARED):
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text("{}\n", encoding="utf-8")
        homes[name] = d

    registry_path = home / "acl" / "profile-bindings.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(json.dumps({
        "schema": hb.SCHEMA, "written_at": "2026-12-01T00:00:00+00:00", "written_by": "admin",
        "persons": [
            {"slug": ALICE, "display_name": "Alice", "shared": False, "profiles": [ALICE_ROOT],
             "subjects": [], "owner": ALICE, "source": "admin"},
            {"slug": BOB, "display_name": "Bob", "shared": False, "profiles": [BOB_ROOT],
             "subjects": [], "owner": BOB, "source": "admin"},
            {"slug": "shared/service", "display_name": "Shared", "shared": True,
             "profiles": [SHARED], "subjects": [], "owner": "admin", "source": "admin"},
        ]}), encoding="utf-8")
    hb.reset_cache()

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(profiles_mod, "_get_default_hermes_home", lambda: home)
    monkeypatch.setattr(profiles_mod, "_get_profiles_root", lambda: root)
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: True)
    monkeypatch.setattr(hermes_acl_scope, "identity_trust", lambda: "untrusted")
    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: True)
    monkeypatch.setattr(
        hermes_acl_identity, "resolve_subject",
        lambda value, fallback="": f"person/{value}" if str(value or "").strip() else fallback)

    db = SessionDB(db_path=homes[SHARED] / "state.db")
    try:
        for sid, source, stamp, text in (
                ("sess-kanban", "kanban", "uid:1001", KANBAN_TEXT),
                ("sess-alice", "local", ALICE, ALICE_TEXT),
                ("sess-bob", "local", BOB, "переписка коллеги")):
            db.create_session(sid, source=source, user_id=stamp, profile_name=SHARED)
            db.append_messages_batch(sid, [
                {"role": "user", "content": text},
                {"role": "assistant", "content": f"ответ на: {text}"},
            ])
    finally:
        db.close()

    yield homes
    hb.reset_cache()


@pytest.fixture
def client():
    from hermes_cli.web_routers.sessions import list_router, manage_router, search_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.session = _Session("alice")
        return await call_next(request)

    app.include_router(list_router)
    app.include_router(search_router)
    app.include_router(manage_router)
    return TestClient(app)


class TestHttpSurfaces:
    def test_the_listing_shows_the_card_of_a_foreign_machine_run(self, live_shared_store, client):
        rows = client.get("/api/sessions", params={"profile": SHARED, "limit": 50}).json()["sessions"]
        by_id = {row["id"]: row for row in rows}
        # Card visible: the team sees that the run happened.
        assert "sess-kanban" in by_id
        assert by_id["sess-kanban"]["source"] == "kanban"
        # Body hidden: no prompt text in the row.
        assert not by_id["sess-kanban"]["preview"]
        # A colleague's own conversation is not even a card here.
        assert "sess-bob" not in by_id
        # Own row keeps both.
        assert by_id["sess-alice"]["preview"] == ALICE_TEXT

    def test_the_detail_route_still_answers_the_card(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-kanban", params={"profile": SHARED})
        assert response.status_code == 200
        assert response.json()["id"] == "sess-kanban"

    def test_the_messages_page_refuses_with_the_not_found_body(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-kanban/messages", params={"profile": SHARED})
        assert response.status_code == 404
        assert response.json() == {"detail": "Session not found"}

    def test_the_timeline_refuses(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-kanban/timeline", params={"profile": SHARED})
        assert response.status_code == 404
        assert KANBAN_TEXT not in response.text

    def test_the_around_window_refuses(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-kanban/messages/around",
                              params={"profile": SHARED, "row_id": 1})
        assert response.status_code == 404
        assert KANBAN_TEXT not in response.text

    def test_the_export_refuses(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-kanban/export", params={"profile": SHARED})
        assert response.status_code == 404
        assert KANBAN_TEXT not in response.text

    def test_full_text_search_never_returns_the_body(self, live_shared_store, client):
        response = client.get("/api/sessions/search", params={"q": "секрет", "profile": SHARED})
        assert response.status_code == 200
        assert KANBAN_TEXT not in response.text
        assert "AAH-секрет" not in response.text

    def test_the_own_conversation_is_fully_readable(self, live_shared_store, client):
        response = client.get("/api/sessions/sess-alice/messages", params={"profile": SHARED})
        assert response.status_code == 200
        assert ALICE_TEXT in response.text
