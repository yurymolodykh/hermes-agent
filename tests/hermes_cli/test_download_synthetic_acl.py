from tests.hermes_cli.test_results_route_scope import _isolated_home, registry, multi_user, profile_homes

def test_two_authenticated_sessions_acl(_isolated_home, registry, multi_user, profile_homes, monkeypatch):
    import os
    from fastapi.testclient import TestClient
    from hermes_cli import web_server, dashboard_users as du
    from hermes_cli.dashboard_auth import clear_providers, register_provider
    from hermes_cli.dashboard_auth.routes import _reset_password_rate_limit
    from plugins.dashboard_auth.basic import BasicAuthProvider
    import hermes_acl_identity as identity
    users = _isolated_home / 'users' / 'users.jsonl'
    users.parent.mkdir()
    records = [du.UserRecord(login=n, display_name=n, password_hash=du.hash_password('synthetic-'+n)) for n in ('alice','bob')]
    users.write_text(''.join(r.to_line()+'\n' for r in records))
    os.chmod(users, 0o600)
    store = du.UserStore(users)
    monkeypatch.setattr(identity, 'users_store', lambda: store)
    monkeypatch.setattr(web_server.app.state, 'auth_required', True, raising=False)
    monkeypatch.setattr(web_server.app.state, 'bound_host', 'fly-app.fly.dev', raising=False)
    monkeypatch.setattr(web_server.app.state, 'ui_surface', 'webapp', raising=False)
    clear_providers()
    register_provider(BasicAuthProvider(username='', password_hash='', secret=b'x'*32, users_file=str(users)))
    _reset_password_rate_limit()
    try:
        with TestClient(web_server.app, base_url='https://fly-app.fly.dev') as alice, TestClient(web_server.app, base_url='https://fly-app.fly.dev') as bob:
            for client, name in ((alice, 'alice'), (bob, 'bob')):
                login = client.post('/auth/password-login', json={'provider':'basic', 'username':name, 'password':'synthetic-'+name})
                assert login.status_code == 200, login.text
                assert client.get('/api/auth/me').json()['user_id'] == name
            for client, name, own, foreign in ((alice, 'alice', '01-alice', '01-bob'), (bob, 'bob', '01-bob', '01-alice')):
                query = {'path':str(profile_homes[own]/'secret.txt'), 'profile':own}
                minted = client.post('/api/files/ticket', json={'route':'download', **query})
                assert minted.status_code == 200, minted.text
                response = client.get('/api/fs/download', params={**query, 'ticket':minted.json()['ticket']})
                assert response.status_code == 200, response.text
                assert response.content == (profile_homes[own]/'secret.txt').read_bytes()
                bad = client.post('/api/files/ticket', json={'route':'download', 'path':str(profile_homes[foreign]/'secret.txt'), 'profile':foreign})
                assert bad.status_code in (403, 404), bad.text
                print(f'identity={name} login=200 own=200 foreign={bad.status_code}')
    finally:
        clear_providers()
        _reset_password_rate_limit()
