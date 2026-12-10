"""HTTP client for the TSun FF Likes Controller API.

Signs in to the website exactly like a browser does — POST /login with
the owner username + password, session cookie kept by ``requests`` —
then calls the same /api/* endpoints the dashboard uses. When the
session expires (the API answers 401 or redirects to /login) it signs
in again once and retries.

Only depends on ``requests`` so it can be unit-tested without the MCP
SDK and without a network (tests inject a fake session).
"""
import threading

import requests

DEFAULT_BASE_URL = "https://likes.tsunstudio.cyou"
REQUEST_TIMEOUT = 120  # /like runs the full pipeline; it is not instant.


class ControllerError(Exception):
    """The controller answered with an error, or could not be reached."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class ControllerClient:
    def __init__(self, base_url=DEFAULT_BASE_URL, username="", password="",
                 session=None, timeout=REQUEST_TIMEOUT):
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.username = username or ""
        self._credentials = (username or "", password or "")
        self.timeout = timeout
        self.session = session if session is not None else requests.Session()
        self._lock = threading.RLock()
        self._logged_in = False

    # -- login ---------------------------------------------------------
    def login(self):
        """POST the website's login form. Raises ControllerError on failure."""
        if not self.username or not self._credentials[1]:
            raise ControllerError(
                "No username/password configured. Set OWNER_USERNAME and "
                "OWNER_PASSWORD (the website login) for the MCP server.")
        try:
            resp = self.session.post(
                f"{self.base_url}/login",
                data={"username": self.username, "password": self._credentials[1]},
                timeout=self.timeout, allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise ControllerError(f"Cannot reach the controller at "
                                  f"{self.base_url}: {exc}") from exc
        # A successful login redirects away from /login (to the dashboard);
        # a failed one re-renders the login page with HTTP 401.
        final_url = getattr(resp, "url", "") or ""
        if resp.status_code == 401 or final_url.rstrip("/").endswith("/login"):
            self._logged_in = False
            raise ControllerError(
                "Login failed: the controller rejected the username/password.",
                status=401)
        if resp.status_code >= 400:
            self._logged_in = False
            raise ControllerError(
                f"Login failed with HTTP {resp.status_code}.",
                status=resp.status_code)
        self._logged_in = True
        return True

    def _ensure_login(self):
        if not self._logged_in:
            self.login()

    # -- requests --------------------------------------------------------
    @staticmethod
    def _looks_like_login_redirect(resp):
        url = getattr(resp, "url", "") or ""
        history = getattr(resp, "history", None) or []
        return (resp.status_code in (301, 302, 303, 307, 308)
                and url.rstrip("/").endswith("/login")) or any(
                    (getattr(h, "headers", {}) or {}).get("Location", "")
                    .rstrip("/").endswith("/login") for h in history)

    def request(self, method, path, params=None, json_body=None, retry=True):
        """Call a controller endpoint and return the parsed JSON body."""
        with self._lock:
            self._ensure_login()
            try:
                resp = self.session.request(
                    method, f"{self.base_url}{path}",
                    params=params, json=json_body,
                    timeout=self.timeout, allow_redirects=True,
                )
            except requests.RequestException as exc:
                raise ControllerError(
                    f"Cannot reach the controller at {self.base_url}: {exc}"
                ) from exc
            if retry and (resp.status_code == 401
                          or self._looks_like_login_redirect(resp)):
                # Session expired — sign in again once and retry.
                self._logged_in = False
                self.login()
                return self.request(method, path, params=params,
                                    json_body=json_body, retry=False)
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
        return self.request("POST", path, params=params, json_body=json_body or {})

    def patch(self, path, json_body=None):
        return self.request("PATCH", path, json_body=json_body or {})

    def delete(self, path, params=None):
        return self.request("DELETE", path, params=params)
