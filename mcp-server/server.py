#!/usr/bin/env python3
"""TSun FF Likes Controller — MCP server.

Exposes the controller's dashboard API as MCP tools so MCP-capable
agents (Claude Desktop/Code/web, Muse, Cursor, Muse and other
clients that can send a custom Authorization header or run a local
stdio server) can check status, send likes and manage cron jobs.
ChatGPT's native connector is NOT supported yet: it cannot send the
Basic Auth header this bridge requires and would need an OAuth
integration — the owner tools are never exposed unauthenticated.

Login is the website's own username + password (OWNER_USERNAME /
OWNER_PASSWORD):

* Remote mode (streamable HTTP): every MCP request must carry those
  credentials as HTTP Basic Auth, failed attempts are throttled at
  this gate, and the Host header is validated against a narrow
  allowlist (loopback plus MCP_ALLOWED_HOSTS). Requests without valid
  credentials get HTTP 401 before any tool can run. The server itself
  uses the same credentials to sign in to the controller's /login
  (session cookie), exactly like the dashboard does.
* Local mode (stdio): the credentials come from the environment of the
  machine running this file; nothing is exposed on the network.

State-erasing tools (deletes, history wipe, cache/quota resets) are
disabled unless the operator sets MCP_ALLOW_DESTRUCTIVE=1 when
starting the server. Tool annotations are hints for agents; this
environment switch is the enforced policy, and no argument an agent
passes can substitute for it.

Configuration (environment):
    OWNER_USERNAME / OWNER_PASSWORD   the website login (required)
    TSUN_USERNAME / TSUN_PASSWORD     aliases for the two above
    TSUN_CONTROLLER_URL               REQUIRED, no default: where the
                                      bridge signs in, e.g.
                                      http://127.0.0.1:20347
    TSUN_PUBLIC_URL                   public origin for share links,
                                      e.g. https://likes.tsunstudio.cyou
    MCP_HOST                          default 127.0.0.1 (put Nginx in front)
    MCP_PORT                          default 20348
    MCP_PATH                          default /mcp
    MCP_ALLOWED_HOSTS                 comma-separated public hostnames
                                      Nginx forwards, e.g.
                                      mcp.tsunstudio.cyou
    MCP_TRUST_PROXY                   1 only behind a proxy that
                                      overwrites X-Forwarded-For
    MCP_ALLOW_DESTRUCTIVE             1 enables state-erasing tools

Run:
    python mcp-server/server.py            # stdio (local agents)
    python mcp-server/server.py --http     # streamable HTTP (remote agents)
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

from auth import BasicAuthMiddleware
from controller_client import (ControllerClient, ControllerError,
                               check_like_result, public_share_url,
                               validate_uid)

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
# No default controller: credentials must only ever go to an instance
# the operator explicitly configured.
CONTROLLER_URL = (os.getenv("TSUN_CONTROLLER_URL") or "").strip().rstrip("/")
PUBLIC_URL = (os.getenv("TSUN_PUBLIC_URL") or "").strip().rstrip("/")
MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("MCP_PORT", "20348"))
MCP_PATH = os.getenv("MCP_PATH", "/mcp")
TRUST_PROXY = os.getenv("MCP_TRUST_PROXY", "").strip() in ("1", "true", "yes")
API_TOKEN = (os.getenv("MCP_API_TOKEN") or "").strip() or None
ALLOW_DESTRUCTIVE = os.getenv(
    "MCP_ALLOW_DESTRUCTIVE", "").strip().lower() in ("1", "true", "yes")


def _transport_security():
    """Host/Origin validation stays ON. Loopback is always allowed;
    the public hostname Nginx forwards must be allowlisted explicitly
    via MCP_ALLOWED_HOSTS, or the SDK rejects it (HTTP 421)."""
    allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    allowed_origins = ["http://127.0.0.1:*", "http://localhost:*",
                       "http://[::1]:*"]
    for raw in (os.getenv("MCP_ALLOWED_HOSTS") or "").split(","):
        host = raw.strip().lower()
        if not host:
            continue
        if ":" in host and not host.startswith("["):
            allowed_hosts.append(host)
            allowed_origins.append(f"https://{host}")
        else:
            allowed_hosts += [host, f"{host}:*"]
            allowed_origins += [f"https://{host}", f"https://{host}:*"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


_client = None
_worker_limiter = None


def get_client():
    global _client
    if _client is None:
        _client = ControllerClient(CONTROLLER_URL, USERNAME, OWNER_SECRET)
    return _client


async def acall(fn):
    """Run a blocking controller call in a bounded worker thread so the
    MCP event loop (health, other tool calls) stays responsive while a
    long call — e.g. send_likes — is pending."""
    global _worker_limiter
    if _worker_limiter is None:
        _worker_limiter = anyio.CapacityLimiter(16)

    def run():
        return fn(get_client())

    try:
        return await anyio.to_thread.run_sync(run, limiter=_worker_limiter)
    except ControllerError as exc:
        raise RuntimeError(str(exc)) from exc


def clean_uid(uid):
    try:
        return validate_uid(uid)
    except ControllerError as exc:
        raise RuntimeError(str(exc)) from exc


def require_destructive(tool_name):
    """Enforced policy, not a hint: state-erasing tools only run when
    the operator enabled them at server start. An agent-supplied
    argument can never approve its own deletion."""
    if not ALLOW_DESTRUCTIVE:
        raise RuntimeError(
            f"{tool_name} is disabled. State-erasing tools require the "
            "operator to start the MCP server with "
            "MCP_ALLOW_DESTRUCTIVE=1; ask the owner to enable it or to "
            "do this from the dashboard.")


mcp = FastMCP(
    "TSun FF Likes Controller",
    instructions=(
        "Control the TSun FF Likes Controller: check status and "
        "today's likes, send likes to a Free Fire UID, manage daily "
        "cron jobs, read history and analytics. Times are Pakistan "
        "Time (Asia/Karachi). 'Today' is the PKT calendar day, "
        "resetting at 12:00 AM PKT. Servers: PK, IND, BD, BR, US, "
        "SAC, NA, RU."),
    host=MCP_HOST,
    port=MCP_PORT,
    streamable_http_path=MCP_PATH,
    stateless_http=True,
    json_response=True,
    transport_security=_transport_security(),
)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request):
    # Static liveness only: no upstream/topology details unauthenticated.
    return JSONResponse({"ok": True, "service": "tsun-ff-likes-mcp"})


# ---------------------------------------------------------------- reads
@mcp.tool(annotations=READ)
async def get_status():
    """Controller status: version, uptime, scheduler/worker state, token
    health, likes today (PKT) and totals, job counts."""
    return await acall(lambda c: c.get("/api/status"))


@mcp.tool(annotations=READ)
async def get_stats():
    """Dashboard statistics: total/today likes and runs, per-server
    totals, last 8 days, and the Top 10 accounts with today's likes."""
    return await acall(lambda c: c.get("/api/stats"))


@mcp.tool(annotations=READ)
async def get_history(limit: int = 25, offset: int = 0, search: str = "",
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
    return await acall(lambda c: c.get("/api/history", params=params))


@mcp.tool(annotations=READ)
async def list_jobs():
    """All cron jobs with schedule, enabled state, running state, last
    run, today's likes per job and totals."""
    return await acall(lambda c: c.get("/api/jobs"))


@mcp.tool(annotations=READ)
async def get_job_logs(job_id: int, limit: int = 25):
    """One job's details, recent run logs and whether it is running."""
    return await acall(lambda c: c.get(f"/api/jobs/{int(job_id)}/logs",
                                       params={"limit": limit}))


@mcp.tool(annotations=READ)
async def get_player(uid: str):
    """A Free Fire player's name/avatar info for a UID. The player
    identity provider only resolves 8-12 digit UIDs; likes and jobs
    accept the broader 5-15 digit range."""
    uid = clean_uid(uid)
    return await acall(lambda c: c.get(f"/api/player/{uid}"))


@mcp.tool(annotations=READ)
async def get_accounts():
    """Sender account groups per server and JWT token health."""
    return await acall(lambda c: c.get("/api/accounts"))


@mcp.tool(annotations=READ)
async def get_logs(limit: int = 120):
    """Recent controller log lines (likes, tokens, jobs)."""
    return await acall(lambda c: c.get("/api/logs",
                                       params={"limit": limit}))


@mcp.tool(annotations=READ)
async def get_analytics():
    """Analytics overview (today / week / 15 days / month / all time in
    PKT) plus the Top 10 accounts breakdown and period lists."""
    return await acall(lambda c: c.get("/api/analytics"))


@mcp.tool(annotations=READ)
async def get_analytics_period(kind: str, key: str):
    """One week or month in detail. kind: 'week' (key = a date in that
    week, YYYY-MM-DD) or 'month' (key = YYYY-MM)."""
    return await acall(lambda c: c.get("/api/analytics/period",
                                       params={"kind": kind, "key": key}))


@mcp.tool(annotations=READ)
async def get_analytics_uid(uid: str, server: str = ""):
    """One UID's analytics: today/week/15-day/month/all-time likes and
    its daily, weekly and monthly history."""
    params = {"uid": clean_uid(uid)}
    if server:
        params["server"] = server.upper()
    return await acall(lambda c: c.get("/api/analytics/uid", params=params))


@mcp.tool(annotations=READ)
async def get_share_link(uid: str, server: str = ""):
    """The public share-page URL for a UID (no login needed to view)."""
    body = {"uid": clean_uid(uid)}
    if server:
        body["server"] = server.upper()
    result = await acall(lambda c: c.post("/api/share", json_body=body))
    if isinstance(result, dict):
        # The controller returns a relative path; the bridge's internal
        # upstream origin must never leak into a link for recipients.
        url = public_share_url(result.get("path") or result.get("url"),
                               PUBLIC_URL, CONTROLLER_URL)
        result = dict(result)
        result["url"] = url
        if url is None:
            result["note"] = ("Set TSUN_PUBLIC_URL on the MCP server to "
                              "get an absolute public share URL.")
    return result


# ---------------------------------------------------------------- writes
@mcp.tool(annotations=WRITE)
async def send_likes(uid: str, server: str = "PK"):
    """Send likes to a Free Fire UID right now (manual run). This spends
    real likes — the same action as the dashboard's Send likes button."""
    uid = clean_uid(uid)
    result = await acall(lambda c: c.get("/like", params={
        "uid": uid, "server_name": server.upper()}))
    try:
        return check_like_result(result)
    except ControllerError as exc:
        raise RuntimeError(str(exc)) from exc


@mcp.tool(annotations=WRITE)
async def create_job(uid: str, server: str = "PK", name: str = "",
                     kind: str = "daily", daily_time: str = "10:00",
                     interval_minutes: int = 60, max_runs: int = 0,
                     target_likes: int = 0, expires_at: str = "",
                     enabled: bool = True, note: str = ""):
    """Create a likes cron job. kind: 'daily' (runs at daily_time,
    HH:MM PKT) or 'interval' (every interval_minutes). max_runs and
    target_likes: 0 = unlimited. expires_at: YYYY-MM-DD or empty."""
    body = {
        "uid": clean_uid(uid), "server": server.upper(), "kind": kind,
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
    return await acall(lambda c: c.post("/api/jobs", json_body=body))


@mcp.tool(annotations=WRITE)
async def update_job(job_id: int, name: str = None, enabled: bool = None,
                     daily_time: str = None, interval_minutes: int = None,
                     kind: str = None, max_runs: int = None,
                     target_likes: int = None, expires_at: str = None,
                     note: str = None, uid: str = None, server: str = None):
    """Update only the given fields of a job (PATCH). Omitting name
    preserves the existing label, even when the UID changes. expires_at
    as YYYY-MM-DD, or an empty string to clear the expiry."""
    body = {}
    for key, value in {
        "name": name, "enabled": enabled, "daily_time": daily_time,
        "interval_minutes": interval_minutes, "kind": kind,
        "max_runs": max_runs, "target_likes": target_likes,
        "expires_at": expires_at, "note": note,
        "uid": clean_uid(uid) if uid is not None else None,
        "server": server.upper() if isinstance(server, str) else server,
    }.items():
        if value is not None:
            body[key] = value
    if not body:
        raise RuntimeError("Nothing to update: pass at least one field.")
    if name is None:
        # Patch semantics: a target-only update must not trigger the
        # controller's auto-naming and overwrite a custom label.
        body["preserve_name"] = True
    return await acall(lambda c: c.patch(f"/api/jobs/{int(job_id)}",
                                         json_body=body))


@mcp.tool(annotations=WRITE)
async def run_job(job_id: int):
    """Run one job right now, outside its schedule."""
    return await acall(lambda c: c.post(f"/api/jobs/{int(job_id)}/run"))


@mcp.tool(annotations=WRITE)
async def run_all_jobs():
    """Run every active job right now (the dashboard's Run All)."""
    return await acall(lambda c: c.post("/api/jobs/run-all"))


@mcp.tool(annotations=WRITE)
async def refresh_tokens(force: bool = False):
    """Start a refresh of the guest-account JWT tokens."""
    return await acall(lambda c: c.post("/api/tokens/refresh",
                                        json_body={"force": force}))


@mcp.tool(annotations=DESTRUCTIVE)
async def clear_like_cache():
    """Clear the already-liked cache (players can receive likes again
    today). State-erasing: only runs when the operator enabled
    destructive tools (MCP_ALLOW_DESTRUCTIVE=1)."""
    require_destructive("clear_like_cache")
    return await acall(lambda c: c.post("/api/clear-cache"))


@mcp.tool(annotations=DESTRUCTIVE)
async def reset_quotas():
    """Reset the per-IP daily quota trackers for /like. State-erasing:
    only runs when the operator enabled destructive tools
    (MCP_ALLOW_DESTRUCTIVE=1)."""
    require_destructive("reset_quotas")
    return await acall(lambda c: c.post("/api/reset-quotas"))


# ------------------------------------------------------------ destructive
@mcp.tool(annotations=DESTRUCTIVE)
async def delete_job(job_id: int):
    """Delete a cron job permanently. Only runs when the operator
    enabled destructive tools (MCP_ALLOW_DESTRUCTIVE=1)."""
    require_destructive("delete_job")
    return await acall(lambda c: c.delete(f"/api/jobs/{int(job_id)}"))


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_history_entry(history_id: int):
    """Delete one history record by its id. Only runs when the operator
    enabled destructive tools (MCP_ALLOW_DESTRUCTIVE=1)."""
    require_destructive("delete_history_entry")
    return await acall(lambda c: c.delete(
        "/api/history", params={"id": int(history_id)}))


@mcp.tool(annotations=DESTRUCTIVE)
async def clear_all_history():
    """Wipe ALL history records (jobs are kept; history is not
    recoverable). Only runs when the operator enabled destructive
    tools (MCP_ALLOW_DESTRUCTIVE=1) — there is no agent-side confirm
    flag, because an agent cannot approve its own irreversible wipe."""
    require_destructive("clear_all_history")
    return await acall(lambda c: c.delete("/api/history",
                                          params={"all": "1"}))


def main():
    parser = argparse.ArgumentParser(description="TSun FF Likes MCP server")
    parser.add_argument("--http", action="store_true",
                        help="serve streamable HTTP instead of stdio")
    args = parser.parse_args()
    if not CONTROLLER_URL:
        print("TSUN_CONTROLLER_URL is not set. Point the MCP server at "
              "your controller explicitly (e.g. http://127.0.0.1:20347 "
              "on the same VPS, or your public https:// dashboard URL). "
              "There is no default, so credentials are never sent to an "
              "instance you did not choose.", file=sys.stderr)
        sys.exit(2)
    if not OWNER_SECRET:
        print("OWNER_PASSWORD is not set: the MCP server cannot log in "
              "to the controller.", file=sys.stderr)
        sys.exit(2)
    if args.http:
        import uvicorn
        if API_TOKEN and len(API_TOKEN) < 32:
            print("MCP_API_TOKEN is set but shorter than 32 characters: "
                  "refusing to start with a weak API token.",
                  file=sys.stderr)
            sys.exit(2)
        app = BasicAuthMiddleware(mcp.streamable_http_app(),
                                  USERNAME, OWNER_SECRET, MCP_PATH,
                                  trust_proxy=TRUST_PROXY,
                                  api_token=API_TOKEN)
        uvicorn.run(app, host=MCP_HOST, port=MCP_PORT)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
