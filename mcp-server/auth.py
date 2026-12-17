"""Username + password login for the MCP server.

The credentials are the website's own owner login (OWNER_USERNAME /
OWNER_PASSWORD) — the same pair used on the dashboard's /login page.
Remote agents send them as HTTP Basic Auth on every MCP request; this
module parses and checks them in constant time, throttles repeated
failures at the MCP gate itself, and provides the ASGI middleware that
enforces both. It uses only the standard library so it can be
unit-tested without the MCP SDK.
"""
import base64
import binascii
import hmac
import json
import threading
import time


def parse_basic_auth(header_value):
    """Return (username, password) from an Authorization header, or None."""
    if not header_value:
        return None
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return None
    try:
        decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    username, sep, password = decoded.partition(":")
    if not sep:
        return None
    return username, password


def token_valid(header_value, api_token):
    """Constant-time check of a Bearer API token header.

    Returns False when no token is configured: bearer auth is opt-in
    via MCP_API_TOKEN and never replaces the owner login by accident.
    """
    if not api_token or not header_value:
        return False
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    return hmac.compare_digest(token.strip().encode(), api_token.encode())


def credentials_valid(header_value, expected_username, expected_password,
                      api_token=None):
    """Constant-time check of a Basic Auth header against the owner login.

    Returns False (never raises) for missing/malformed headers and when
    the expected credentials are not configured. When ``api_token`` is
    configured, a matching ``Authorization: Bearer <token>`` header is
    accepted as an alternative to the owner login (for agents and
    connector systems that cannot send Basic Auth).
    """
    if token_valid(header_value, api_token):
        return True
    if not expected_username or not expected_password:
        return False
    parsed = parse_basic_auth(header_value)
    if parsed is None:
        return False
    username, password = parsed
    user_ok = hmac.compare_digest(username.encode(), expected_username.encode())
    pass_ok = hmac.compare_digest(password.encode(), expected_password.encode())
    return user_ok and pass_ok


class FailedAttemptLimiter:
    """Bounded failed-login throttling, mirroring the dashboard's bucket
    (8 failures per 15 minutes by default).

    The MCP gate checks the owner password itself, so it must limit
    guessing itself too — failed attempts are refused here and never
    reach the dashboard. A successful login clears the bucket.
    """

    def __init__(self, max_attempts=8, window_seconds=15 * 60,
                 time_fn=time.monotonic):
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self._time = time_fn
        self._buckets = {}
        self._lock = threading.Lock()

    def _bucket(self, identity, now):
        count, window_start = self._buckets.get(identity, (0, now))
        if now - window_start >= self.window_seconds:
            count, window_start = 0, now
        return count, window_start

    def retry_after(self, identity):
        """Seconds until this identity may try again, or 0 if allowed."""
        now = self._time()
        with self._lock:
            count, window_start = self._bucket(identity, now)
            if count < self.max_attempts:
                return 0
            return max(1, int(self.window_seconds - (now - window_start)))

    def record_failure(self, identity):
        now = self._time()
        with self._lock:
            count, window_start = self._bucket(identity, now)
            self._buckets[identity] = (count + 1, window_start)
            # Keep the map bounded even under address-spoofing churn.
            if len(self._buckets) > 4096:
                stale = [k for k, (_c, start) in self._buckets.items()
                         if now - start >= self.window_seconds]
                for key in stale:
                    del self._buckets[key]

    def record_success(self, identity):
        with self._lock:
            self._buckets.pop(identity, None)


def client_identity(scope, trust_proxy=False):
    """A stable identity for throttling.

    By default this is the direct TCP peer. ``X-Forwarded-For`` is only
    honoured when the operator explicitly trusts the proxy
    (MCP_TRUST_PROXY=1) AND the proxy overwrites the header with the
    real client address (Nginx: ``proxy_set_header X-Forwarded-For
    $remote_addr;``) — otherwise any caller could spoof a fresh
    identity per guess and defeat the limiter.
    """
    if trust_proxy:
        for key, value in scope.get("headers", []):
            if key.decode("latin-1").lower() == "x-forwarded-for":
                first = value.decode("latin-1").split(",")[0].strip()
                if first:
                    return first
                break
    client = scope.get("client") or ("unknown", 0)
    return str(client[0])


class BasicAuthMiddleware:
    """ASGI gate for remote mode: the MCP path requires the website's
    username + password as HTTP Basic Auth on every request, with
    failed attempts throttled per client identity."""

    def __init__(self, app, username, secret, protected_prefix,
                 limiter=None, trust_proxy=False, api_token=None):
        self.app = app
        self.username = username
        self._secret = secret
        self.protected_prefix = protected_prefix
        self.limiter = limiter if limiter is not None else FailedAttemptLimiter()
        self.trust_proxy = trust_proxy
        self._api_token = api_token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(
                self.protected_prefix):
            identity = client_identity(scope, self.trust_proxy)
            wait = self.limiter.retry_after(identity)
            if wait:
                await self._reject(send, 429,
                                   "Too many failed login attempts. "
                                   f"Try again in {wait} seconds.",
                                   {"Retry-After": str(wait)})
                return
            headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                       for k, v in scope.get("headers", [])}
            if not credentials_valid(headers.get("authorization"),
                                     self.username, self._secret,
                                     api_token=self._api_token):
                self.limiter.record_failure(identity)
                await self._reject(
                    send, 401,
                    "Unauthorized: send the website username and "
                    "password as HTTP Basic Auth, or the API token "
                    "as a Bearer header.",
                    {"WWW-Authenticate": 'Basic realm="TSun Controller MCP"'})
                return
            self.limiter.record_success(identity)
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(send, status, message, extra_headers):
        body = json.dumps({"error": message}).encode()
        headers = [(b"content-type", b"application/json"),
                   (b"content-length", str(len(body)).encode())]
        headers += [(k.lower().encode(), v.encode())
                    for k, v in extra_headers.items()]
        await send({"type": "http.response.start", "status": status,
                    "headers": headers})
        await send({"type": "http.response.body", "body": body})
