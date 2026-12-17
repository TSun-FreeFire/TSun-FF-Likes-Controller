"""Tests for the MCP server's SDK-free parts: Basic Auth checking and
the controller client (login, session-expiry re-login, error mapping).

The client tests inject a fake ``requests`` session — no network, no
MCP SDK needed. A final test checks the tool registration only when
the ``mcp`` package is installed.
"""
import base64
import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp-server"))

import auth
import controller_client as cc


def _basic(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return f"Basic {token}"


class TestBasicAuth(unittest.TestCase):
    def test_valid_credentials(self):
        assert auth.credentials_valid(_basic("owner", "s3cret-pass"),
                                      "owner", "s3cret-pass")

    def test_password_may_contain_colons(self):
        assert auth.credentials_valid(_basic("owner", "p:a:ss"),
                                      "owner", "p:a:ss")

    def test_wrong_password_and_user(self):
        assert not auth.credentials_valid(_basic("owner", "nope"),
                                          "owner", "s3cret-pass")
        assert not auth.credentials_valid(_basic("admin", "s3cret-pass"),
                                          "owner", "s3cret-pass")

    def test_missing_or_malformed_headers(self):
        for header in (None, "", "Basic", "Basic !!!", "Bearer abc",
                       "Basic " + base64.b64encode(b"nocolon").decode()):
            assert not auth.credentials_valid(header, "owner", "s3cret-pass")

    def test_bearer_token_accepted_only_when_configured(self):
        token = "t" * 40
        assert auth.credentials_valid(f"Bearer {token}", "owner",
                                      "s3cret-pass", api_token=token)
        assert not auth.credentials_valid(f"Bearer {token}", "owner",
                                          "s3cret-pass")
        assert not auth.credentials_valid("Bearer wrong", "owner",
                                          "s3cret-pass", api_token=token)
        assert not auth.credentials_valid("Bearer", "owner",
                                          "s3cret-pass", api_token=token)
        # Basic still works alongside the token.
        assert auth.credentials_valid(_basic("owner", "s3cret-pass"),
                                      "owner", "s3cret-pass",
                                      api_token=token)

    def test_unconfigured_expected_credentials_never_pass(self):
        assert not auth.credentials_valid(_basic("owner", ""), "owner", "")
        assert not auth.credentials_valid(_basic("", "x"), "", "x")


class _FakeResponse:
    def __init__(self, status_code=200, url="", payload=None, history=None):
        self.status_code = status_code
        self.url = url
        self._payload = payload
        self.history = history or []
        self.headers = {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeSession:
    """Records calls and replays scripted responses in order."""

    def __init__(self, scripted):
        self.scripted = list(scripted)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.scripted.pop(0)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.scripted.pop(0)


BASE = "https://controller.example"
LOGIN_OK = _FakeResponse(200, url=f"{BASE}/")
LOGIN_FAIL = _FakeResponse(401, url=f"{BASE}/login")


class TestControllerClient(unittest.TestCase):
    def test_login_success_and_failure(self):
        client = cc.ControllerClient(BASE, "owner", "pw",
                                     session=_FakeSession([LOGIN_OK]))
        assert client.login() is True
        client = cc.ControllerClient(BASE, "owner", "bad",
                                     session=_FakeSession([LOGIN_FAIL]))
        with self.assertRaises(cc.ControllerError):
            client.login()

    def test_login_requires_credentials(self):
        client = cc.ControllerClient(BASE, "", "", session=_FakeSession([]))
        with self.assertRaises(cc.ControllerError):
            client.login()

    def test_request_logs_in_first_then_calls(self):
        session = _FakeSession([
            LOGIN_OK,
            _FakeResponse(200, url=f"{BASE}/api/status",
                          payload={"version": "3.4.0"}),
        ])
        client = cc.ControllerClient(BASE, "owner", "pw", session=session)
        assert client.get("/api/status") == {"version": "3.4.0"}
        assert session.calls[0][1].endswith("/login")
        assert session.calls[1][1].endswith("/api/status")

    def test_expired_session_relogs_and_retries_once(self):
        session = _FakeSession([
            LOGIN_OK,
            _FakeResponse(401, url=f"{BASE}/api/jobs", payload={"error": "x"}),
            LOGIN_OK,
            _FakeResponse(200, url=f"{BASE}/api/jobs", payload={"jobs": []}),
        ])
        client = cc.ControllerClient(BASE, "owner", "pw", session=session)
        assert client.get("/api/jobs") == {"jobs": []}
        logins = [c for c in session.calls if c[1].endswith("/login")]
        assert len(logins) == 2

    def test_error_message_comes_from_api(self):
        session = _FakeSession([
            LOGIN_OK,
            _FakeResponse(400, url=f"{BASE}/like",
                          payload={"error": "UID and server_name are required"}),
        ])
        client = cc.ControllerClient(BASE, "owner", "pw", session=session)
        with self.assertRaises(cc.ControllerError) as ctx:
            client.get("/like")
        assert "UID and server_name" in str(ctx.exception)
        assert ctx.exception.status == 400

    def test_controller_url_is_required(self):
        # No default instance: credentials must never be sent somewhere
        # the operator did not explicitly configure.
        for missing in ("", None, "   "):
            with self.assertRaises(cc.ControllerError):
                cc.ControllerClient(missing, "owner", "pw",
                                    session=_FakeSession([]))

    def test_rejected_login_cools_down_instead_of_replaying(self):
        now = [1000.0]
        session = _FakeSession([LOGIN_FAIL, LOGIN_OK,
                                _FakeResponse(200, url=f"{BASE}/api/status",
                                              payload={"ok": True})])
        client = cc.ControllerClient(BASE, "owner", "bad", session=session,
                                     login_cooldown=300,
                                     time_fn=lambda: now[0])
        with self.assertRaises(cc.ControllerError):
            client.get("/api/status")
        # Every subsequent tool call must NOT replay the bad password
        # against the dashboard's login bucket.
        for _ in range(5):
            with self.assertRaises(cc.ControllerError) as ctx:
                client.get("/api/status")
            assert "Not retrying" in str(ctx.exception)
        logins = [c for c in session.calls if c[1].endswith("/login")]
        assert len(logins) == 1
        # After the bounded cooldown a (fixed) login may be tried again.
        now[0] += 301
        assert client.get("/api/status") == {"ok": True}

    def test_login_429_is_honoured(self):
        now = [1000.0]
        limited = _FakeResponse(429, url=f"{BASE}/login")
        limited.headers = {"Retry-After": "120"}
        session = _FakeSession([limited])
        client = cc.ControllerClient(BASE, "owner", "pw", session=session,
                                     time_fn=lambda: now[0])
        with self.assertRaises(cc.ControllerError) as ctx:
            client.login()
        assert ctx.exception.status == 429
        with self.assertRaises(cc.ControllerError):
            client.login()
        assert len(session.calls) == 1  # no replay during Retry-After
        now[0] += 121
        session.scripted.append(LOGIN_OK)
        assert client.login() is True

    def test_secure_cookie_over_http_is_not_a_bad_password(self):
        class NoCookies:
            def get_dict(self):
                return {}

        session = _FakeSession([_FakeResponse(200, url="http://127.0.0.1:20347/")])
        session.cookies = NoCookies()
        client = cc.ControllerClient("http://127.0.0.1:20347", "owner",
                                     "pw", session=session)
        with self.assertRaises(cc.ControllerError) as ctx:
            client.login()
        assert "Secure cookies" in str(ctx.exception)
        assert "https://" in str(ctx.exception)
        assert "rejected" not in str(ctx.exception)

    def test_session_not_carried_after_login_is_distinguished(self):
        session = _FakeSession([
            LOGIN_OK,
            _FakeResponse(401, url=f"{BASE}/api/status",
                          payload={"error": "x"}),
            LOGIN_OK,
            _FakeResponse(401, url=f"{BASE}/api/status",
                          payload={"error": "x"}),
        ])
        client = cc.ControllerClient(BASE, "owner", "pw", session=session)
        with self.assertRaises(cc.ControllerError) as ctx:
            client.get("/api/status")
        assert "session was not accepted" in str(ctx.exception)

    def test_concurrent_calls_do_not_serialize(self):
        import threading
        release = threading.Event()
        started = threading.Event()

        class BlockingSession(_FakeSession):
            def request(self, method, url, **kwargs):
                self.calls.append((method, url, kwargs))
                if url.endswith("/api/slow"):
                    started.set()
                    release.wait(5)
                    return _FakeResponse(200, url=url,
                                         payload={"slow": True})
                return _FakeResponse(200, url=url, payload={"fast": True})

        def factory():
            return BlockingSession([LOGIN_OK])

        client = cc.ControllerClient(BASE, "owner", "pw",
                                     session_factory=factory)
        results = {}
        slow = threading.Thread(
            target=lambda: results.__setitem__("slow",
                                               client.get("/api/slow")))
        slow.start()
        assert started.wait(5)
        # A short call completes while the long one is still pending.
        assert client.get("/api/status") == {"fast": True}
        release.set()
        slow.join(5)
        assert results["slow"] == {"slow": True}


class TestUidAndResults(unittest.TestCase):
    def test_validate_uid_contract(self):
        assert cc.validate_uid("12345") == "12345"
        assert cc.validate_uid(" 123456789012345 ") == "123456789012345"
        for bad in ("1234", "1234567890123456", "../api/jobs", "12345/x",
                    "abcde", "", "12345?x=1"):
            with self.assertRaises(cc.ControllerError):
                cc.validate_uid(bad)

    def test_like_status_zero_is_a_tool_error(self):
        with self.assertRaises(cc.ControllerError) as ctx:
            cc.check_like_result({"status": 0, "error": "No accounts found"})
        assert "No accounts found" in str(ctx.exception)
        # Success and zero-likes partial payloads pass through untouched.
        assert cc.check_like_result({"status": 1}) == {"status": 1}
        assert cc.check_like_result({"status": 2}) == {"status": 2}

    def test_share_url_uses_public_origin_not_internal(self):
        assert cc.public_share_url(
            "/share/12345678", "https://likes.tsunstudio.cyou",
            "http://127.0.0.1:20347") == \
            "https://likes.tsunstudio.cyou/share/12345678"
        # No public origin + loopback upstream: no broken internal URL.
        assert cc.public_share_url("/share/1", "",
                                   "http://127.0.0.1:20347") is None
        # A public controller URL is itself a usable origin.
        assert cc.public_share_url(
            "/share/1", "", "https://likes.tsunstudio.cyou") == \
            "https://likes.tsunstudio.cyou/share/1"


class TestGateThrottling(unittest.TestCase):
    def test_limiter_bounds_failures(self):
        now = [0.0]
        limiter = auth.FailedAttemptLimiter(max_attempts=3,
                                            window_seconds=60,
                                            time_fn=lambda: now[0])
        for _ in range(3):
            assert limiter.retry_after("1.2.3.4") == 0
            limiter.record_failure("1.2.3.4")
        assert limiter.retry_after("1.2.3.4") > 0
        assert limiter.retry_after("5.6.7.8") == 0  # per-identity
        limiter.record_success("1.2.3.4")
        assert limiter.retry_after("1.2.3.4") == 0
        for _ in range(3):
            limiter.record_failure("1.2.3.4")
        now[0] += 61
        assert limiter.retry_after("1.2.3.4") == 0  # window passed

    def test_client_identity_only_trusts_proxy_when_told(self):
        scope = {"client": ("127.0.0.1", 1234),
                 "headers": [(b"x-forwarded-for", b"9.9.9.9, 10.0.0.1")]}
        assert auth.client_identity(scope, trust_proxy=False) == "127.0.0.1"
        assert auth.client_identity(scope, trust_proxy=True) == "9.9.9.9"

    def test_middleware_throttles_without_reaching_app(self):
        import asyncio
        reached = []

        async def app(scope, receive, send):
            reached.append(scope["path"])
            await send({"type": "http.response.start", "status": 200,
                        "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

        limiter = auth.FailedAttemptLimiter(max_attempts=2,
                                            window_seconds=60)
        gate = auth.BasicAuthMiddleware(app, "owner", "pw", "/mcp",
                                        limiter=limiter)

        def call(header=None):
            messages = []
            headers = [(b"authorization", header.encode())] if header else []
            scope = {"type": "http", "path": "/mcp",
                     "client": ("1.2.3.4", 5), "headers": headers}
            async def collect(message):
                messages.append(message)
            asyncio.run(gate(scope, None, collect))
            return messages[0]["status"]

        assert call(_basic("owner", "wrong")) == 401
        assert call(_basic("owner", "wrong")) == 401
        # Third attempt is throttled even with the right password, and
        # nothing was forwarded to the app (or the dashboard) at all.
        assert call(_basic("owner", "pw")) == 429
        assert reached == []
        # A different client is unaffected.
        messages = []
        scope = {"type": "http", "path": "/mcp",
                 "client": ("5.6.7.8", 5),
                 "headers": [(b"authorization",
                              _basic("owner", "pw").encode())]}
        async def collect(message):
            messages.append(message)
        asyncio.run(gate(scope, None, collect))
        assert messages[0]["status"] == 200
        assert reached == ["/mcp"]


MCP_DIR = os.path.join(os.path.dirname(__file__), "..", "mcp-server")


def _run_server_script(script, extra_env=None):
    """Run a snippet against mcp-server/server.py in a fresh
    interpreter: other test modules stub out requests/dotenv in
    sys.modules, which would poison the SDK."""
    import subprocess
    env = dict(os.environ)
    env.update({
        "OWNER_USERNAME": "owner",
        "OWNER_PASSWORD": "test-secret",
        "TSUN_CONTROLLER_URL": "http://127.0.0.1:20347",
        "TSUN_PUBLIC_URL": "https://likes.example.test",
    })
    env.pop("MCP_ALLOW_DESTRUCTIVE", None)
    if extra_env:
        env.update(extra_env)
    full = f"import sys\nsys.path.insert(0, {MCP_DIR!r})\n" + script
    return subprocess.run([sys.executable, "-c", full], capture_output=True,
                          text=True, timeout=90, env=env)


@unittest.skipIf(importlib.util.find_spec("mcp") is None,
                 "mcp SDK not installed")
class TestToolRegistration(unittest.TestCase):
    def test_expected_tools_are_registered(self):
        out = _run_server_script(
            "import asyncio, server\n"
            "tools = asyncio.run(server.mcp.list_tools())\n"
            "print(','.join(sorted(t.name for t in tools)))\n")
        assert out.returncode == 0, out.stderr
        names = set(out.stdout.strip().split(","))
        expected = {
            "get_status", "get_stats", "get_history", "list_jobs",
            "get_job_logs", "get_player", "get_accounts", "get_logs",
            "get_analytics", "get_analytics_period", "get_analytics_uid",
            "get_share_link", "send_likes", "create_job", "update_job",
            "run_job", "run_all_jobs", "refresh_tokens", "clear_like_cache",
            "reset_quotas", "delete_job", "delete_history_entry",
            "clear_all_history",
        }
        assert expected <= names, f"missing tools: {expected - names}"

    def test_tool_boundaries(self):
        # Invalid UIDs never reach the controller client; a UID-only
        # job update preserves the label; share links use the public
        # origin; status-0 likes are errors; destructive tools are
        # disabled without the operator opt-in.
        out = _run_server_script(
            "import asyncio, server\n"
            "class Fake:\n"
            "    calls = []\n"
            "    def get(self, path, params=None):\n"
            "        self.calls.append(('GET', path, params))\n"
            "        return {'status': 0, 'error': 'pipeline failed'}\n"
            "    def post(self, path, json_body=None):\n"
            "        self.calls.append(('POST', path, json_body))\n"
            "        return {'path': '/share/12345678',\n"
            "                'url': 'http://127.0.0.1:20347/share/12345678'}\n"
            "    def patch(self, path, json_body=None):\n"
            "        self.calls.append(('PATCH', path, json_body))\n"
            "        return {'job': {}}\n"
            "    def delete(self, path, params=None):\n"
            "        self.calls.append(('DELETE', path, params))\n"
            "        return {'ok': True}\n"
            "server._client = Fake()\n"
            "for bad in ('../../api/jobs', '1234', '12345/x'):\n"
            "    try:\n"
            "        asyncio.run(server.get_player(bad))\n"
            "        raise AssertionError(f'accepted {bad}')\n"
            "    except RuntimeError:\n"
            "        pass\n"
            "assert server._client.calls == [], server._client.calls\n"
            "asyncio.run(server.update_job(3, uid='87654321'))\n"
            "patch = server._client.calls[-1]\n"
            "assert patch[2].get('preserve_name') is True, patch\n"
            "assert 'name' not in patch[2], patch\n"
            "share = asyncio.run(server.get_share_link('12345678'))\n"
            "assert share['url'] == "
            "'https://likes.example.test/share/12345678', share\n"
            "try:\n"
            "    asyncio.run(server.send_likes('12345678'))\n"
            "    raise AssertionError('status 0 reported as success')\n"
            "except RuntimeError as exc:\n"
            "    assert 'pipeline failed' in str(exc)\n"
            "for tool, args in ((server.delete_job, (3,)),\n"
            "                   (server.clear_all_history, ()),\n"
            "                   (server.clear_like_cache, ()),\n"
            "                   (server.reset_quotas, ())):\n"
            "    try:\n"
            "        asyncio.run(tool(*args))\n"
            "        raise AssertionError(f'{tool.__name__} ran while disabled')\n"
            "    except RuntimeError as exc:\n"
            "        assert 'MCP_ALLOW_DESTRUCTIVE' in str(exc)\n"
            "assert not [c for c in server._client.calls"
            " if c[0] == 'DELETE']\n"
            "print('OK')\n")
        assert out.returncode == 0, out.stderr
        assert "OK" in out.stdout

    def test_long_tool_call_does_not_block_short_one(self):
        out = _run_server_script(
            "import asyncio, time, server\n"
            "class Fake:\n"
            "    def get(self, path, params=None):\n"
            "        if path == '/api/status':\n"
            "            time.sleep(1.5)\n"
            "            return {'slow': True}\n"
            "        return {'fast': True}\n"
            "server._client = Fake()\n"
            "async def main():\n"
            "    start = time.monotonic()\n"
            "    slow = asyncio.create_task(server.get_status())\n"
            "    await asyncio.sleep(0.1)\n"
            "    fast = await server.get_stats()\n"
            "    fast_at = time.monotonic() - start\n"
            "    assert fast == {'fast': True}\n"
            "    assert fast_at < 1.0, fast_at\n"
            "    assert await slow == {'slow': True}\n"
            "asyncio.run(main())\n"
            "print('OK')\n")
        assert out.returncode == 0, out.stderr
        assert "OK" in out.stdout

    def test_destructive_tools_run_with_operator_opt_in(self):
        out = _run_server_script(
            "import asyncio, server\n"
            "class Fake:\n"
            "    def delete(self, path, params=None):\n"
            "        return {'deleted': path, 'params': params}\n"
            "server._client = Fake()\n"
            "result = asyncio.run(server.clear_all_history())\n"
            "assert result['params'] == {'all': '1'}, result\n"
            "print('OK')\n",
            extra_env={"MCP_ALLOW_DESTRUCTIVE": "1"})
        assert out.returncode == 0, out.stderr
        assert "OK" in out.stdout

    def test_missing_controller_url_fails_before_any_request(self):
        import subprocess
        env = dict(os.environ)
        env.pop("TSUN_CONTROLLER_URL", None)
        env["OWNER_PASSWORD"] = "test-secret"
        out = subprocess.run(
            [sys.executable, os.path.join(MCP_DIR, "server.py"), "--http"],
            capture_output=True, text=True, timeout=60, env=env)
        assert out.returncode != 0
        assert "TSUN_CONTROLLER_URL is not set" in out.stderr

    def test_http_host_validation_and_health(self):
        # Proxy-style request: Nginx forwards a public Host. It must
        # initialize when allowlisted, be rejected (421) otherwise,
        # still require Basic Auth, and /health must not leak the
        # upstream URL.
        import socket
        import subprocess
        import time
        import urllib.error
        import urllib.request

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = dict(os.environ)
        env.update({
            "OWNER_USERNAME": "owner",
            "OWNER_PASSWORD": "test-secret",
            "TSUN_CONTROLLER_URL": "http://127.0.0.1:20347",
            "MCP_PORT": str(port),
            "MCP_ALLOWED_HOSTS": "mcp.example.test",
        })
        proc = subprocess.Popen(
            [sys.executable, os.path.join(MCP_DIR, "server.py"), "--http"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=env)
        try:
            def request(path, host, header=None, body=None):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=body, method="POST" if body else "GET")
                req.add_header("Host", host)
                req.add_header("Content-Type", "application/json")
                req.add_header("Accept",
                               "application/json, text/event-stream")
                if header:
                    req.add_header("Authorization", header)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, resp.read().decode()
                except urllib.error.HTTPError as exc:
                    return exc.code, exc.read().decode()

            deadline = time.time() + 30
            while True:
                try:
                    status, body = request("/health", "mcp.example.test")
                    break
                except Exception:
                    if time.time() > deadline:
                        raise
                    time.sleep(0.3)
            assert status == 200, body
            assert "20347" not in body and "127.0.0.1" not in body, body

            init = (b'{"jsonrpc":"2.0","id":1,"method":"initialize",'
                    b'"params":{"protocolVersion":"2025-03-26",'
                    b'"capabilities":{},'
                    b'"clientInfo":{"name":"t","version":"1"}}}')
            status, _ = request("/mcp", "mcp.example.test", body=init)
            assert status == 401, status
            status, body = request("/mcp", "mcp.example.test",
                                   header=_basic("owner", "test-secret"),
                                   body=init)
            assert status == 200, (status, body)
            status, _ = request("/mcp", "evil.example.test",
                                header=_basic("owner", "test-secret"),
                                body=init)
            assert status == 421, status
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
