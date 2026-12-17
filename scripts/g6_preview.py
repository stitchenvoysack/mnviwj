# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Loopback-only preview of an isolated G6 fixture. Invoked by g6_freeze.py."""
import json
from pathlib import Path
import secrets
import socket
import sys


def preview_app():
    from fastapi.responses import HTMLResponse, Response
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from g6_seed import STATE, DB, api, app

    session = json.loads(STATE.read_text())['session']
    # Ports share browser cookies. Never set the normal application's cookie.
    api.SESSION_COOKIE_NAME = 'g65_' + secrets.token_hex(10)
    server = app(DB)
    server.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1'])
    entry = '/open-' + secrets.token_urlsafe(24)
    used = False

    @server.middleware('http')
    async def bootstrap(request, call_next):
        nonlocal used
        if request.url.path == entry and request.method == 'GET' and not used:
            if request.url.hostname != '127.0.0.1':
                return Response(status_code=403)
            used = True
            response = HTMLResponse(
                """<script>localStorage.setItem('fl_parse_mode','rule');
                location.replace('/?sample=c15')</script>""",
                headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})
            response.set_cookie(api.SESSION_COOKIE_NAME, session, httponly=True, samesite='strict')
            return response
        if request.cookies.get(api.SESSION_COOKIE_NAME) != session:
            return Response(status_code=403)
        if request.url.path.startswith('/api/v1/model-config') and request.method != 'GET':
            return Response(status_code=403)
        return await call_next(request)

    return server, entry


def main():
    import uvicorn
    server, entry = preview_app()
    if sys.argv[1] == 'smoke':
        from fastapi.testclient import TestClient
        with TestClient(server, base_url='http://127.0.0.1') as c:
            assert c.get('/').status_code == 403
            assert c.get(entry).status_code == 200
            assert c.get('/').status_code == 200
            assert c.get('/api/v1/samples').status_code == 200
            assert c.put('/api/v1/model-config', json={}).status_code == 403
            endpoint = 'research-projects' if Path.cwd().name == 'candidate' else 'questions'
            result = c.get('/api/v1/' + endpoint)
            result.raise_for_status()
            data = result.json()
            assert (data['total'] == 12 if endpoint == 'research-projects' else len(data['questions']) == 22)
            c.cookies.clear()
            assert c.get(entry).status_code == 403
        return
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        print(f'在本机打开一次 http://127.0.0.1:{sock.getsockname()[1]}{entry}', flush=True)
        config = uvicorn.Config(server, access_log=False, proxy_headers=False)
        uvicorn.Server(config).run(sockets=[sock])


if __name__ == '__main__':
    main()
