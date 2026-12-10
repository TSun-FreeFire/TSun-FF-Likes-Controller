#!/usr/bin/env python3
"""TSun FF Likes Controller — MCP server.

Exposes the controller's dashboard API as MCP tools so any MCP-capable
agent (ChatGPT, Claude, Muse, Cursor, Muse, …) can check status,
send likes and manage cron jobs.

Login is the website's own username + password (OWNER_USERNAME /
OWNER_PASSWORD):

* Remote mode (streamable HTTP): every MCP request must carry those
  credentials as HTTP Basic Auth. Requests without them — or with a
  wrong password — get HTTP 401 before any tool can run. The server
  itself uses the same credentials to sign in to the controller's
  /login (session cookie), exactly like the dashboard does.
* Local mode (stdio): the credentials come from the environment of the
  machine running this file; nothing is exposed on the network.

Configuration (environment):
    OWNER_USERNAME / OWNER_PASSWORD   the website login (required)
    TSUN_USERNAME / TSUN_PASSWORD     aliases for the two above
    TSUN_CONTROLLER_URL               default https://likes.tsunstudio.cyou
    MCP_HOST                          default 127.0.0.1 (put Nginx in front)
    MCP_PORT                          default 20348
    MCP_PATH                          default /mcp

Run:
    python mcp-server/server.py            # stdio (local agents)
    python mcp-server/server.py --http     # streamable HTTP (remote agents)
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

from auth import credentials_valid
from controller_client import (DEFAULT_BASE_URL, ControllerClient,
                               ControllerError)

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                       idempotentHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                        idempotentHint=False, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                              idempotentHint=False, openWorldHint=True)

USERNAME = (os.getenv("OWNER_USERNAME") or os.getenv("TSUN_USERNAME")
            or "owner").strip()
def _owner_secret():
    for var in ("OWNER_PASSWORD", "TSUN_PASSWORD"):
        value = os.environ.get(var)
        if value:
            return value
    return ""


OWNER_SECRET = _owner_secret()
CONTROLLER_URL = (os.getenv("TSUN_CONTROLLER_URL")
                  or DEFAULT_BASE_URL).rstrip("/")
MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("MCP_PORT", "20348"))
MCP_PATH = os.getenv("MCP_PATH", "/mcp")

_client = None


def get_client():
    global _client
    if _client is None:
        _client = ControllerClient(CONTROLLER_URL, USERNAME, OWNER_SECRET)
    return _client


def call(fn):
    """Run a controller call, surfacing failures as clean tool errors."""
    try:
        return fn(get_client())
    except ControllerError as exc:
        raise RuntimeError(str(exc)) from exc


mcp = FastMCP(
    "TSun FF Likes Controller",
    instructions=(
        "Control the TSun FF Likes Controller (likes.tsunstudio.cyou): "
        "check status and today's likes, send likes to a Free Fire UID, "
        "manage daily cron jobs, read history and analytics. Times are "
        "Pakistan Time (Asia/Karachi). 'Today' is the PKT calendar day, "
        "resetting at 12:00 AM PKT. Servers: PK, IND, BD, BR, US, SAC, "
        "NA, RU."),
    host=MCP_HOST,
    port=MCP_PORT,
    streamable_http_path=MCP_PATH,
    stateless_http=True,
    json_response=True,
)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    return JSONResponse({"ok": True, "service": "tsun-ff-likes-mcp",
                         "controller": CONTROLLER_URL})


# ---------------------------------------------------------------- reads
@mcp.tool(annotations=READ)
def get_status():
    """Controller status: version, uptime, scheduler/worker state, token
    health, likes today (PKT) and totals, job counts."""
    return call(lambda c: c.get("/api/status"))


@mcp.tool(annotations=READ)
def get_stats():
    """Dashboard statistics: total/today likes and runs, per-server
    totals, last 8 days, and the Top 10 accounts with today's likes."""
    return call(lambda c: c.get("/api/stats"))


@mcp.tool(annotations=READ)
def get_history(limit: int = 25, offset: int = 0, search: str = "",
                server: str = "", source: str = "", days: int = 0):
    """Like-run history. days: 0 = all time, 1 = today (PKT calendar
    day, from 12:00 AM PKT), 7/30 = that many calendar days. source is
    'manual' or 'job'. server is a code like PK."""
    params = {"limit": limit, "offset": offset}
    if search:
        params["q"] = search
    if server:
        params["server"] = server.upper()
    if source:
        params["source"] = source
    if days:
        params["days"] = days
    return call(lambda c: c.get("/api/history", params=params))


@mcp.tool(annotations=READ)
def list_jobs():
    """All cron jobs with schedule, enabled state, running state, last
    run, today's likes per job and totals."""
    return call(lambda c: c.get("/api/jobs"))


@mcp.tool(annotations=READ)
def get_job_logs(job_id: int, limit: int = 25):
    """One job's details, recent run logs and whether it is running."""
    return call(lambda c: c.get(f"/api/jobs/{job_id}/logs",
                                params={"limit": limit}))


@mcp.tool(annotations=READ)
def get_player(uid: str):
    """A Free Fire player's name/avatar info for a UID."""
    return call(lambda c: c.get(f"/api/player/{uid}"))


@mcp.tool(annotations=READ)
def get_accounts():
    """Sender account groups per server and JWT token health."""
    return call(lambda c: c.get("/api/accounts"))


@mcp.tool(annotations=READ)
def get_logs(limit: int = 120):
    """Recent controller log lines (likes, tokens, jobs)."""
    return call(lambda c: c.get("/api/logs", params={"limit": limit}))


@mcp.tool(annotations=READ)
def get_analytics():
    """Analytics overview (today / week / 15 days / month / all time in
    PKT) plus the Top 10 accounts breakdown and period lists."""
    return call(lambda c: c.get("/api/analytics"))


@mcp.tool(annotations=READ)
def get_analytics_period(kind: str, key: str):
    """One week or month in detail. kind: 'week' (key = a date in that
    week, YYYY-MM-DD) or 'month' (key = YYYY-MM)."""
    return call(lambda c: c.get("/api/analytics/period",
                                params={"kind": kind, "key": key}))


@mcp.tool(annotations=READ)
def get_analytics_uid(uid: str, server: str = ""):
    """One UID's analytics: today/week/15-day/month/all-time likes and
    its daily, weekly and monthly history."""
    params = {"uid": uid}
    if server:
        params["server"] = server.upper()
    return call(lambda c: c.get("/api/analytics/uid", params=params))


@mcp.tool(annotations=READ)
def get_share_link(uid: str, server: str = ""):
    """The public share-page URL for a UID (no login needed to view)."""
    body = {"uid": uid}
    if server:
        body["server"] = server.upper()
    return call(lambda c: c.post("/api/share", json_body=body))


# ---------------------------------------------------------------- writes
@mcp.tool(annotations=WRITE)
def send_likes(uid: str, server: str = "PK"):
    """Send likes to a Free Fire UID right now (manual run). This spends
    real likes — the same action as the dashboard's Send likes button."""
    return call(lambda c: c.get("/like", params={
        "uid": uid, "server_name": server.upper()}))


@mcp.tool(annotations=WRITE)
def create_job(uid: str, server: str = "PK", name: str = "",
               kind: str = "daily", daily_time: str = "10:00",
               interval_minutes: int = 60, max_runs: int = 0,
               target_likes: int = 0, expires_at: str = "",
               enabled: bool = True, note: str = ""):
    """Create a likes cron job. kind: 'daily' (runs at daily_time,
    HH:MM PKT) or 'interval' (every interval_minutes). max_runs and
    target_likes: 0 = unlimited. expires_at: YYYY-MM-DD or empty."""
    body = {
        "uid": uid, "server": server.upper(), "kind": kind,
        "daily_time": daily_time, "interval_minutes": interval_minutes,
        "max_runs": max_runs, "target_likes": target_likes,
        "enabled": enabled,
    }
    if name:
        body["name"] = name
    if expires_at:
        body["expires_at"] = expires_at
    if note:
        body["note"] = note
    return call(lambda c: c.post("/api/jobs", json_body=body))


@mcp.tool(annotations=WRITE)
def update_job(job_id: int, name: str = None, enabled: bool = None,
               daily_time: str = None, interval_minutes: int = None,
               kind: str = None, max_runs: int = None,
               target_likes: int = None, expires_at: str = None,
               note: str = None, uid: str = None, server: str = None):
    """Update only the given fields of a job (PATCH). expires_at as
    YYYY-MM-DD, or an empty string to clear the expiry."""
    body = {}
    for key, value in {
        "name": name, "enabled": enabled, "daily_time": daily_time,
        "interval_minutes": interval_minutes, "kind": kind,
        "max_runs": max_runs, "target_likes": target_likes,
        "expires_at": expires_at, "note": note, "uid": uid,
        "server": server.upper() if isinstance(server, str) else server,
    }.items():
        if value is not None:
            body[key] = value
    if not body:
        raise RuntimeError("Nothing to update: pass at least one field.")
    return call(lambda c: c.patch(f"/api/jobs/{job_id}", json_body=body))


@mcp.tool(annotations=WRITE)
def run_job(job_id: int):
    """Run one job right now, outside its schedule."""
    return call(lambda c: c.post(f"/api/jobs/{job_id}/run"))


@mcp.tool(annotations=WRITE)
def run_all_jobs():
    """Run every active job right now (the dashboard's Run All)."""
    return call(lambda c: c.post("/api/jobs/run-all"))


@mcp.tool(annotations=WRITE)
def refresh_tokens(force: bool = False):
    """Start a refresh of the guest-account JWT tokens."""
    return call(lambda c: c.post("/api/tokens/refresh",
                                 json_body={"force": force}))


@mcp.tool(annotations=WRITE)
def clear_like_cache():
    """Clear the already-liked cache (players can receive likes again
    today). Use with care."""
    return call(lambda c: c.post("/api/clear-cache"))


@mcp.tool(annotations=WRITE)
def reset_quotas():
    """Reset the per-IP daily quota trackers for /like."""
    return call(lambda c: c.post("/api/reset-quotas"))


# ------------------------------------------------------------ destructive
@mcp.tool(annotations=DESTRUCTIVE)
def delete_job(job_id: int):
    """Delete a cron job permanently."""
    return call(lambda c: c.delete(f"/api/jobs/{job_id}"))


@mcp.tool(annotations=DESTRUCTIVE)
def delete_history_entry(history_id: int):
    """Delete one history record by its id."""
    return call(lambda c: c.delete("/api/history",
                                   params={"id": history_id}))


@mcp.tool(annotations=DESTRUCTIVE)
def clear_all_history(confirm: bool = False):
    """Wipe ALL history records. Only runs when confirm=True is passed
    explicitly — jobs are kept, history is not recoverable."""
    if not confirm:
        raise RuntimeError(
            "Refusing to wipe all history without confirm=True.")
    return call(lambda c: c.delete("/api/history", params={"all": "1"}))


# ------------------------------------------------------------ HTTP auth
class BasicAuthMiddleware:
    """ASGI gate for remote mode: the MCP path requires the website's
    username + password as HTTP Basic Auth on every request."""

    def __init__(self, app, username, password, protected_prefix):
        self.app = app
        self.username = username
        self._secret = password
        self.protected_prefix = protected_prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(
                self.protected_prefix):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                       for k, v in scope.get("headers", [])}
            if not credentials_valid(headers.get("authorization"),
                                     self.username, self._secret):
                response = JSONResponse(
                    {"error": "Unauthorized: send the website username "
                              "and password as HTTP Basic Auth."},
                    status_code=401,
                    headers={"WWW-Authenticate":
                             'Basic realm="TSun Controller MCP"'})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def main():
    parser = argparse.ArgumentParser(description="TSun FF Likes MCP server")
    parser.add_argument("--http", action="store_true",
                        help="serve streamable HTTP instead of stdio")
    args = parser.parse_args()
    if not OWNER_SECRET:
        print("OWNER_PASSWORD is not set: the MCP server cannot log in "
              "to the controller.", file=sys.stderr)
        if args.http:
            sys.exit(1)
    if args.http:
        import uvicorn
        app = BasicAuthMiddleware(mcp.streamable_http_app(),
                                  USERNAME, OWNER_SECRET, MCP_PATH)
        uvicorn.run(app, host=MCP_HOST, port=MCP_PORT)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
