"""HTTP client for the TSun FF Likes Controller API.

Signs in to the website exactly like a browser does — POST /login with
the owner username + password, session cookie kept by ``requests`` —
then calls the same /api/* endpoints the dashboard uses. When the
session expires (the API answers 401 or redirects to /login) it signs
in again once and retries.

Safety properties:

* The controller URL must be configured explicitly. There is no
  default, so owner credentials are never silently sent to some
  hosted instance the operator did not choose.
* A rejected login is not retried on every tool call: after a
  rejection (or a 429 from the dashboard's own login limiter) the
  client refuses to try again until a bounded cooldown passes, so a
  stale password in the bridge config cannot exhaust the dashboard's
  login bucket. Rotating the password means updating the bridge's
  environment and restarting it.
* Sessions are per-thread and no lock is held during a controller
  call, so a long /like run does not serialize unrelated tool calls.

Only depends on ``requests`` so it can be unit-tested without the MCP
SDK and without a network (tests inject fake sessions).
"""
import re
import threading
import time
import urllib.parse

import requests

REQUEST_TIMEOUT = 120  # /like runs the full pipeline; it is not instant.
LOGIN_COOLDOWN_SECONDS = 300

# The controller's UID contract for likes and jobs (app.py _UID_RE).
UID_RE = re.compile(r"^\d{5,15}$")


class ControllerError(Exception):
    """The controller answered with an error, or could not be reached."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def validate_uid(uid):
    """Return the UID as a clean string, or raise before any request.

    Agent input must be treated as a data value, never spliced into an
    authenticated route unchecked.
    """
    text = str(uid).strip()
    if not UID_RE.match(text):
        raise ControllerError(
            f"Invalid UID {text!r}: a Free Fire UID is 5-15 digits.")
    return text


def check_like_result(data):
    """The legacy /like endpoint answers HTTP 200 even for pipeline
    failures, signalling them with status 0. Surface those as tool
    errors; preserve success (status 1) and zero-likes (status 2)
    payloads exactly as returned."""
    if isinstance(data, dict) and data.get("status") == 0:
        raise ControllerError(
            data.get("error") or "The like pipeline failed (status 0).",
            status=0)
    return data


def is_loopback_url(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")


def public_share_url(path, public_origin, controller_url):
    """Turn the controller's relative share path into a URL a remote
    recipient can open.

    The bridge often talks to the controller over loopback, so the
    internal origin must never leak into a share link. The operator
    configures the public origin separately (TSUN_PUBLIC_URL); without
    one, a non-loopback controller URL is itself public and is used,
    and a loopback upstream yields no URL rather than a broken one.
    """
    if not path:
        return None
    if str(path).startswith(("http://", "https://")):
        return path
    origin = (public_origin or "").rstrip("/")
    if not origin and controller_url and not is_loopback_url(controller_url):
        origin = controller_url.rstrip("/")
    if not origin:
        return None
    return origin + (path if str(path).startswith("/") else f"/{path}")


class ControllerClient:
    def __init__(self, base_url, username="", secret="", session=None,
                 session_factory=None, timeout=REQUEST_TIMEOUT,
                 login_cooldown=LOGIN_COOLDOWN_SECONDS,
                 time_fn=time.monotonic):
        if not (base_url or "").strip():
            raise ControllerError(
                "TSUN_CONTROLLER_URL is not set. Point the MCP server at "
                "your controller explicitly (e.g. http://127.0.0.1:20347 "
                "on the same VPS, or your public https:// dashboard URL) "
                "— credentials are never sent to a default instance.")
        self.base_url = base_url.strip().rstrip("/")
        self.username = username or ""
        self._credentials = (username or "", secret or "")
        self.timeout = timeout
        self.login_cooldown = max(0, int(login_cooldown))
        self._time = time_fn
        self._local = threading.local()
        self._shared_session = session
        # Resolved lazily in _state(): merely constructing a client
        # (e.g. with an injected session in tests) must not touch the
        # network stack.
        self._session_factory = session_factory
        # Shared login-failure state: one bad password must not be
        # replayed by every thread/tool call.
        self._login_lock = threading.Lock()
        self._login_blocked_until = 0.0
        self._login_block_reason = ""

    # -- per-thread session ---------------------------------------------
    def _state(self):
        state = getattr(self._local, "state", None)
        if state is None:
            if self._shared_session is not None:
                session = self._shared_session
            elif self._session_factory is not None:
                session = self._session_factory()
            else:
                session = requests.Session()
            state = {"session": session, "logged_in": False}
            self._local.state = state
        return state

    @property
    def session(self):
        return self._state()["session"]

    # -- login ------------------------------------------------------------
    def _check_login_cooldown(self):
        with self._login_lock:
            wait = self._login_blocked_until - self._time()
            reason = self._login_block_reason
        if wait > 0:
            raise ControllerError(
                f"{reason} Not retrying the login for another "
                f"{int(wait) + 1}s, so the dashboard's login limiter is "
                "not exhausted. If the password changed, update the MCP "
                "server's OWNER_PASSWORD and restart it.", status=401)

    def _block_logins(self, seconds, reason):
        with self._login_lock:
            self._login_blocked_until = self._time() + max(0, seconds)
            self._login_block_reason = reason

    def login(self):
        """POST the website's login form. Raises ControllerError on failure."""
        if not self.username or not self._credentials[1]:
            raise ControllerError(
                "No username/password configured. Set OWNER_USERNAME and "
                "OWNER_PASSWORD (the website login) for the MCP server.")
        self._check_login_cooldown()
        state = self._state()
        try:
            resp = state["session"].post(
                f"{self.base_url}/login",
                data={"username": self.username,
                      "password": self._credentials[1]},
                timeout=self.timeout, allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise ControllerError(f"Cannot reach the controller at "
                                  f"{self.base_url}: {exc}") from exc
        # A successful login redirects away from /login (to the dashboard);
        # a failed one re-renders the login page with HTTP 401.
        final_url = getattr(resp, "url", "") or ""
        if resp.status_code == 429:
            wait = self._retry_after_seconds(resp)
            self._block_logins(wait, "The controller rate-limited the "
                               "login (HTTP 429).")
            state["logged_in"] = False
            raise ControllerError(
                "Login rate-limited by the controller (HTTP 429).",
                status=429)
        if resp.status_code == 401 or final_url.rstrip("/").endswith("/login"):
            self._block_logins(
                self.login_cooldown,
                "Login failed: the controller rejected the "
                "username/password.")
            state["logged_in"] = False
            raise ControllerError(
                "Login failed: the controller rejected the "
                "username/password.", status=401)
        if resp.status_code >= 400:
            state["logged_in"] = False
            raise ControllerError(
                f"Login failed with HTTP {resp.status_code}.",
                status=resp.status_code)
        # The login was accepted. If no session cookie was stored, the
        # session cannot be used — the classic cause is a forced-Secure
        # session cookie (SESSION_COOKIE_SECURE=1) over a plain-HTTP
        # controller URL, where the browser-grade cookie jar drops it.
        # That is a transport misconfiguration, not a bad password.
        cookies = getattr(state["session"], "cookies", None)
        if cookies is not None:
            try:
                stored = cookies.get_dict()
            except Exception:
                stored = {}
            if not stored and self.base_url.startswith("http://"):
                state["logged_in"] = False
                raise ControllerError(
                    "Login was accepted but no session cookie was stored. "
                    "The controller is probably forcing Secure cookies "
                    "(SESSION_COOKIE_SECURE=1), which cannot work over "
                    "plain HTTP — set TSUN_CONTROLLER_URL to the "
                    "controller's https:// URL.")
        state["logged_in"] = True
        return True

    @staticmethod
    def _retry_after_seconds(resp):
        raw = (getattr(resp, "headers", {}) or {}).get("Retry-After", "")
        try:
            return max(1, min(int(raw), 3600))
        except (TypeError, ValueError):
            return LOGIN_COOLDOWN_SECONDS

    def _ensure_login(self):
        if not self._state()["logged_in"]:
            self.login()

    # -- requests ---------------------------------------------------------
    @staticmethod
    def _looks_like_login_redirect(resp):
        url = getattr(resp, "url", "") or ""
        history = getattr(resp, "history", None) or []
        return (resp.status_code in (301, 302, 303, 307, 308)
                and url.rstrip("/").endswith("/login")) or any(
                    (getattr(h, "headers", {}) or {}).get("Location", "")
                    .rstrip("/").endswith("/login") for h in history)

    def request(self, method, path, params=None, json_body=None,
                _retried=False):
        """Call a controller endpoint and return the parsed JSON body.

        No shared lock is held while the controller call runs; only the
        login-failure bookkeeping is synchronized.
        """
        state = self._state()
        self._ensure_login()
        try:
            resp = state["session"].request(
                method, f"{self.base_url}{path}",
                params=params, json=json_body,
                timeout=self.timeout, allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise ControllerError(
                f"Cannot reach the controller at {self.base_url}: {exc}"
            ) from exc
        if resp.status_code == 401 or self._looks_like_login_redirect(resp):
            if _retried:
                # We just signed in successfully and the very next call
                # is still unauthenticated: the session cookie is not
                # being carried (forced-Secure cookie over HTTP is the
                # usual cause), which is not a password problem.
                state["logged_in"] = False
                raise ControllerError(
                    "Signed in, but the controller session was not "
                    "accepted on the next request. If the controller "
                    "forces Secure cookies (SESSION_COOKIE_SECURE=1), "
                    "TSUN_CONTROLLER_URL must be its https:// URL, not "
                    "plain HTTP.", status=401)
            # Session expired — sign in again once and retry.
            state["logged_in"] = False
            self.login()
            return self.request(method, path, params=params,
                                json_body=json_body, _retried=True)
        return self._parse(resp)

    @staticmethod
    def _parse(resp):
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code >= 400:
            message = None
            if isinstance(data, dict):
                message = data.get("error") or data.get("message")
            raise ControllerError(
                message or f"Controller answered HTTP {resp.status_code}.",
                status=resp.status_code)
        if data is None:
            raise ControllerError(
                f"Controller answered HTTP {resp.status_code} with a "
                "non-JSON body.", status=resp.status_code)
        return data

    # -- convenience wrappers used by the MCP tools ----------------------
    def get(self, path, params=None):
        return self.request("GET", path, params=params)

    def post(self, path, json_body=None, params=None):
        return self.request("POST", path, params=params,
                            json_body=json_body or {})

    def patch(self, path, json_body=None):
        return self.request("PATCH", path, json_body=json_body or {})

    def delete(self, path, params=None):
        return self.request("DELETE", path, params=params)
