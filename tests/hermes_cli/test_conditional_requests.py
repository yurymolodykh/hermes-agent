"""Conditional (ETag/304) responses on dashboard list endpoints.

Background widget polling refetches these lists every few seconds even when
nothing changed; without conditional responses each refresh costs a full-body
transfer. When the payload is unchanged the endpoint must answer ``If-None-Match``
with a 304 and an empty body, and a mutation must change the tag so the next
revalidation returns the fresh body. See t_132106c9.
"""

from __future__ import annotations

from contextlib import closing

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_DASHBOARD_SESSION_TOKEN", "cond-test-token")
    from hermes_cli import web_server
    import hermes_state

    monkeypatch.setattr(hermes_state, "DEFAULT_DB_PATH", tmp_path / "state.db")
    with closing(hermes_state.SessionDB()) as db:
        db.create_session("cond-session", source="cli")

    with closing(TestClient(web_server.app, raise_server_exceptions=False)) as c:
        c.headers["Authorization"] = "Bearer cond-test-token"
        yield c


def _etag(response) -> str:
    assert response.status_code == 200, response.text
    etag = response.headers.get("etag")
    assert etag, "expected an ETag on the list response"
    return etag


class TestSessionsConditional:
    def test_unchanged_session_list_answers_304(self, client):
        first = client.get("/api/sessions")
        etag = _etag(first)
        body = first.content

        replay = client.get("/api/sessions", headers={"If-None-Match": etag})
        assert replay.status_code == 304
        assert replay.content == b""

        # A mutated store changes the tag, so the stale tag is re-answered fully.
        import hermes_state as _hs
        with closing(_hs.SessionDB()) as db:
            db.create_session("another", source="cli")
        changed = client.get("/api/sessions", headers={"If-None-Match": etag})
        assert changed.status_code == 200
        assert changed.content != body


class TestCronJobsConditional:
    def test_empty_cron_jobs_answers_304(self, client):
        etag = _etag(client.get("/api/cron/jobs"))
        replay = client.get("/api/cron/jobs", headers={"If-None-Match": etag})
        assert replay.status_code == 304
        assert replay.content == b""


class TestConditionalHelper:
    def test_canonical_etag_is_deterministic(self):
        from hermes_cli.web_routers._conditional import canonical_etag

        payload = {"a": [1, 2], "b": "x"}
        assert canonical_etag(payload) == canonical_etag({"b": "x", "a": [1, 2]})

    def test_volatile_field_ignored_when_explicit_etag(self):
        from starlette.requests import Request
        from starlette.routing import Route
        from starlette.responses import Response

        from hermes_cli.web_routers._conditional import (
            canonical_etag, conditional_json_response,
        )

        # A stable ETag (e.g. the board's event-id signal) is unaffected by a
        # volatile ``now`` in the body, so revalidation still hits 304. The
        # caller must revalidate with that same explicit tag — a hash-based tag
        # would include ``now`` and miss on every poll.
        stable = canonical_etag({"event": 5})
        scope = {
            "type": "http", "method": "GET", "path": "/x", "headers": [
                (b"if-none-match", stable.encode()),
            ],
            "query_string": b"", "root_path": "",
            "scheme": "http", "server": ("test", 80), "client": ("test", 5167),
        }
        request = Request(scope)
        resp = conditional_json_response(request, {"now": 123, "items": []}, etag=stable)
        assert isinstance(resp, Response)
        assert resp.status_code == 304
