"""Isolated socket probes for browser download lifecycle."""
import socket
import threading

import httpx
from tests.hermes_cli.test_web_server_file_ticket_generations import file_server, _ticket


def test_download_socket_scenarios(file_server):
    client, home = file_server
    route = '/api/fs/download'
    payload = bytes(range(256)) * 8192
    for name in ('alpha', 'beta'):
        profile = home / 'profiles' / name
        profile.mkdir(parents=True)
        (profile / 'SOUL.md').write_text('synthetic', encoding='utf-8')
        target = profile / 'report.bin'
        target.write_bytes(payload)
        query = {'path': str(target), 'profile': name}
        params = _ticket(client, 'download', query)
        r = client.get(route, params=params)
        assert r.status_code == 200 and r.content == payload
        print(f'{name}: clean status=200 bytes={len(r.content)} equal=True')
        params = _ticket(client, 'download', query)
        with client.stream('GET', route, params=params) as r:
            assert r.status_code == 200
            first = next(r.iter_bytes(chunk_size=4096))
            assert first == payload[:4096]
        print(f'{name}: intentional client close after headers bytes={len(first)}')
        r = client.get(route, params=params, headers={'Range': 'bytes=4096-'})
        assert r.status_code == 206 and r.headers['content-range'] == f'bytes 4096-{len(payload)-1}/{len(payload)}'
        assert first + r.content == payload
        print(f'{name}: resume status=206 range={r.headers["content-range"]} equal=True')
        r = client.get(route, params=params, headers={'Range': 'bytes=4096-', 'If-Range': '"not-current"'})
        assert r.status_code == 200 and r.content == payload
        print(f'{name}: ignored range status=200 restart_bytes={len(r.content)} equal=True')
        params = _ticket(client, 'download', query)
        r = client.get(route, params=params, headers={'Range': f'bytes={len(payload)}-'})
        assert r.status_code == 416
        assert r.headers['content-range'] == f'*/{len(payload)}' or r.headers['content-range'] == f'bytes */{len(payload)}'
        print(f'{name}: status=416 content-range={r.headers["content-range"]}; local file checked separately')
        from hermes_cli import web_server
        missing = client.post('/api/files/ticket', json={'route':'download', 'path':str(profile / 'missing.bin'), 'profile':name}, headers={web_server._SESSION_HEADER_NAME: web_server._SESSION_TOKEN})
        assert missing.status_code == 404
        print(f'{name}: missing status=404 before download headers')
    # Separate transport failure: an artificial local relay cuts the upstream body.
    target = home / 'profiles' / 'alpha' / 'report.bin'
    params = _ticket(client, 'download', {'path': str(target), 'profile': 'alpha'})
    upstream_port = client.base_url.port
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0)); listener.listen(1)
    port = listener.getsockname()[1]
    def cut():
        conn, _ = listener.accept()
        with conn, socket.create_connection(('127.0.0.1', upstream_port)) as upstream:
            request = b''
            while b'\r\n\r\n' not in request:
                request += conn.recv(8192)
            upstream.sendall(request)
            data = b''
            while b'\r\n\r\n' not in data:
                data += upstream.recv(8192)
            head, body = data.split(b'\r\n\r\n', 1)
            while len(body) < 4096:
                body += upstream.recv(8192)
            conn.sendall(head + b'\r\n\r\n' + body[:4096])
        listener.close()
    worker = threading.Thread(target=cut)
    worker.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=10) as relay:
            try:
                relay.get(route, params=params)
                assert False, 'truncation was not detected'
            except httpx.RemoteProtocolError:
                print('proxy-cut: response headers received; truncated body detected RemoteProtocolError')
    finally:
        worker.join(10)
        assert not worker.is_alive()


def test_validator_expiry_and_local_416(file_server, tmp_path, monkeypatch):
    import hashlib
    from hermes_cli import web_server_file_tickets as tickets
    from dataclasses import replace
    client, home = file_server
    profile = home / 'profiles' / 'alpha'
    profile.mkdir(parents=True)
    (profile / 'SOUL.md').write_text('synthetic')
    payload = bytes(range(256)) * 128
    target = profile / 'report.bin'
    target.write_bytes(payload)
    query = {'path': str(target), 'profile': 'alpha'}
    params = _ticket(client, 'download', query)
    initial = client.get('/api/fs/download', params=params, headers={'Range': 'bytes=0-4095'})
    assert initial.status_code == 206
    etag = initial.headers.get('etag', '')
    assert etag.startswith('"') and etag.endswith('"') and not etag.startswith('W/')
    local = tmp_path / 'download.part'
    local.write_bytes(initial.content)
    resume = client.get('/api/fs/download', params=params, headers={'Range': 'bytes=4096-', 'If-Range': etag})
    assert resume.status_code == 206
    assert resume.headers['content-range'] == f'bytes 4096-{len(payload)-1}/{len(payload)}'
    with local.open('ab') as output:
        output.write(resume.content)
    actual = hashlib.sha256(local.read_bytes()).hexdigest()
    expected = hashlib.sha256(payload).hexdigest()
    assert actual == expected
    print(f'correlation=synthetic-alpha-1 resume=206 sha256={actual} match=True')
    params = _ticket(client, 'download', query)
    local.write_bytes(payload[:4096])
    restart = client.get('/api/fs/download', params=params, headers={'Range': 'bytes=4096-', 'If-Range': '"different"'})
    assert restart.status_code == 200
    local.write_bytes(restart.content)
    assert local.read_bytes() == payload
    print('correlation=synthetic-alpha-1 ignored_range=200 local_replaced=True')
    params = _ticket(client, 'download', query)
    for data, expected_match in ((payload, True), (payload[:-1], False)):
        local.write_bytes(data)
        response = client.get('/api/fs/download', params=params, headers={'Range': f'bytes={len(payload)}-', 'If-Range': etag})
        assert response.status_code == 416
        remote_length = int(response.headers['content-range'].split('/')[-1])
        matches = local.stat().st_size == remote_length
        assert matches is expected_match
        print(f'correlation=synthetic-alpha-1 status=416 local={local.stat().st_size} remote={remote_length} match={matches}')
    params = _ticket(client, 'download', query)
    with tickets._lock:
        tickets._tickets[params['ticket']] = replace(tickets._tickets[params['ticket']], expires_at=0)
    expired = client.get('/api/fs/download', params=params)
    assert expired.status_code == 401
    fresh = _ticket(client, 'download', query)
    renewed = client.get('/api/fs/download', params=fresh)
    assert renewed.status_code == 200 and renewed.content == payload
    print('correlation=synthetic-alpha-1 expired=401 renewed=200')

