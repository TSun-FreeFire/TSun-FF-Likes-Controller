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


@unittest.skipIf(importlib.util.find_spec("mcp") is None,
                 "mcp SDK not installed")
class TestToolRegistration(unittest.TestCase):
    def test_expected_tools_are_registered(self):
        # Runs in a fresh interpreter: other test modules stub out
        # requests/dotenv in sys.modules, which would poison the SDK.
        import subprocess
        mcp_dir = os.path.join(os.path.dirname(__file__), "..", "mcp-server")
        script = (
            "import asyncio, sys\n"
            f"sys.path.insert(0, {mcp_dir!r})\n"
            "import server\n"
            "tools = asyncio.run(server.mcp.list_tools())\n"
            "print(','.join(sorted(t.name for t in tools)))\n"
        )
        out = subprocess.run([sys.executable, "-c", script],
                             capture_output=True, text=True, timeout=60)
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


if __name__ == "__main__":
    unittest.main()
