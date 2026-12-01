
import pytest
pytestmark = pytest.mark.usefixtures("multi_user","registry","profile_homes")

def test_probe(_isolated_home, multi_user, registry, profile_homes):
    import tests.hermes_cli.test_profile_gate_central as m
    from starlette.testclient import TestClient
    from hermes_cli.web_server import _SESSION_HEADER_NAME, _SESSION_TOKEN
    c=TestClient(m._IdentityOnly(m._app(), "alice"), raise_server_exceptions=True)
    c.headers[_SESSION_HEADER_NAME]=_SESSION_TOKEN
    r=c.get("/api/tools/toolsets", params={"profile": m.ALICE_ROOT})
    print("STATUS", r.status_code, r.text[:200])
