# TSun FF Likes Controller — MCP Server

Connect MCP-capable agents — Claude (Desktop / Code / web), Muse,
Cursor, Muse and other clients that can send a custom
`Authorization` header or run a local stdio server — to the TSun FF
Likes Controller, using the **website's own username + password
login**.

> **ChatGPT's native connector is not supported yet.** It cannot send
> the Basic Auth header this bridge requires; supporting it needs a
> real OAuth integration. The owner tools are never exposed
> unauthenticated as a workaround.

The MCP server is a thin, auditable bridge: it signs in to the
controller exactly like the dashboard does (`POST /login`, session
cookie) and calls the same `/api/*` endpoints. No database access, no
new credentials, no separate user system.

```
Agent ──MCP──► MCP server ──/login + /api/*──► Likes Controller ──► Supabase
              (username + password)
```

## Login model

- The credentials are the website login: `OWNER_USERNAME` /
  `OWNER_PASSWORD` (the same pair as the dashboard's login page).
- **Remote mode (streamable HTTP):** every MCP request must carry
  them as HTTP **Basic Auth**. Missing or wrong credentials get `401`
  before any tool runs (checked in constant time), and repeated
  failures are throttled at this gate (8 failures / 15 minutes per
  client, then `429`) so guessing never reaches the dashboard.
  Always put it behind **HTTPS**.
- **Local mode (stdio):** the credentials come from the environment
  of the machine running the server; nothing listens on the network.
- `TSUN_CONTROLLER_URL` is **required and has no default** — the
  bridge only ever sends the owner credentials to the instance you
  explicitly configured.
- If the controller session expires, the server signs in again and
  retries once. If the login itself is rejected, it does **not**
  replay the bad password on every tool call: it cools down first,
  so a stale password cannot exhaust the dashboard's login limiter.
  Rotating the password is therefore a two-step job: update the
  website, then update the bridge's `OWNER_PASSWORD` **and restart
  the bridge**.

## Tools (23)

| Tool | What it does |
| --- | --- |
| `get_status` | Version, uptime, scheduler/worker, token health, likes today + totals |
| `get_stats` | Dashboard stats incl. **Top 10 accounts** with today's likes |
| `get_history` | Like-run history — `days=1` means today, PKT calendar day |
| `list_jobs` | All cron jobs with schedule, today's likes per job, totals |
| `get_job_logs` | One job's details + run logs |
| `get_player` | Player name/avatar for a UID (identity provider: 8–12 digit UIDs) |
| `get_accounts` | Sender account groups + token health |
| `get_logs` | Recent controller log lines |
| `get_analytics` | Today/week/15-day/month/all-time overview (PKT) |
| `get_analytics_period` | One week or month in detail |
| `get_analytics_uid` | One UID's full analytics |
| `get_share_link` | Public share-page URL for a UID |
| `send_likes` | Send likes to a UID now (manual run) |
| `create_job` | Create a daily/interval likes job |
| `update_job` | Patch a job's fields (omitting `name` preserves the label) |
| `run_job` / `run_all_jobs` | Run one / every active job now |
| `refresh_tokens` | Refresh guest-account JWT tokens |
| `clear_like_cache` | Clear the already-liked cache (state-erasing, opt-in) |
| `reset_quotas` | Reset per-IP daily quota trackers (state-erasing, opt-in) |
| `delete_job` | Delete a job (state-erasing, opt-in) |
| `delete_history_entry` | Delete one history record (state-erasing, opt-in) |
| `clear_all_history` | Wipe all history (state-erasing, opt-in) |

### Hints vs enforced policy

Read tools are annotated `readOnlyHint` and state-erasing tools
`destructiveHint` — those are **hints** that help agents ask first;
they enforce nothing. The enforced policy is separate: the five
state-erasing tools are **disabled by default** and only run when
the operator starts the server with `MCP_ALLOW_DESTRUCTIVE=1`. There
is deliberately no agent-side `confirm` flag — an agent cannot
approve its own irreversible deletion.

## Setup

Use a dedicated virtualenv for the bridge (its dependencies are
pinned independently of the controller's):

```bash
python3 -m venv mcp-server/.venv
mcp-server/.venv/bin/pip install -r mcp-server/requirements.txt
```

Environment:

| Variable | Default | Meaning |
| --- | --- | --- |
| `OWNER_USERNAME` | `owner` | Website username (required) |
| `OWNER_PASSWORD` | — | Website password (required) |
| `TSUN_CONTROLLER_URL` | — **required, no default** | Where the bridge signs in, e.g. `http://127.0.0.1:20347` |
| `TSUN_PUBLIC_URL` | — | Public origin for share links, e.g. `https://likes.tsunstudio.cyou` |
| `MCP_HOST` | `127.0.0.1` | HTTP bind host (keep local; proxy with Nginx) |
| `MCP_PORT` | `20348` | HTTP port |
| `MCP_PATH` | `/mcp` | HTTP path |
| `MCP_ALLOWED_HOSTS` | — | Public hostname(s) Nginx forwards, e.g. `mcp.tsunstudio.cyou` |
| `MCP_TRUST_PROXY` | off | `1` only behind a proxy that overwrites `X-Forwarded-For` |
| `MCP_ALLOW_DESTRUCTIVE` | off | `1` enables the state-erasing tools |
| `MCP_API_TOKEN` | unset | Optional Bearer API token (32+ chars) accepted instead of Basic Auth, for connector systems that cannot send a username/password |

Two URL notes:

- **Share links** are built from `TSUN_PUBLIC_URL`, never from the
  bridge's internal upstream — a loopback controller URL would
  otherwise leak into links you send customers.
- **Forced-Secure cookies:** if the controller runs with
  `SESSION_COOKIE_SECURE=1`, a plain-HTTP `TSUN_CONTROLLER_URL`
  cannot carry the session cookie. Use the HTTPS dashboard URL in
  that case, e.g. `TSUN_CONTROLLER_URL=https://likes.tsunstudio.cyou`.
  The bridge reports this as a session/transport problem, not as a
  wrong password.

## Run — local agents (stdio)

```bash
OWNER_USERNAME=owner OWNER_PASSWORD=... \
TSUN_CONTROLLER_URL=https://likes.tsunstudio.cyou \
TSUN_PUBLIC_URL=https://likes.tsunstudio.cyou \
mcp-server/.venv/bin/python mcp-server/server.py
```

Claude Desktop / Cursor (`mcp.json`):

```json
{
  "mcpServers": {
    "tsun-likes": {
      "command": "/path/to/TSun-FF-Likes-Controller/mcp-server/.venv/bin/python",
      "args": ["/path/to/TSun-FF-Likes-Controller/mcp-server/server.py"],
      "env": {
        "OWNER_USERNAME": "owner",
        "OWNER_PASSWORD": "your-website-password",
        "TSUN_CONTROLLER_URL": "https://likes.tsunstudio.cyou",
        "TSUN_PUBLIC_URL": "https://likes.tsunstudio.cyou"
      }
    }
  }
}
```

Claude Code:

```bash
claude mcp add tsun-likes \
  -e OWNER_USERNAME=owner -e OWNER_PASSWORD=... \
  -e TSUN_CONTROLLER_URL=https://likes.tsunstudio.cyou \
  -e TSUN_PUBLIC_URL=https://likes.tsunstudio.cyou \
  -- /path/to/TSun-FF-Likes-Controller/mcp-server/.venv/bin/python \
     /path/to/TSun-FF-Likes-Controller/mcp-server/server.py
```

Muse (`~/.codex/config.toml`):

```toml
[mcp_servers.tsun-likes]
command = "/path/to/TSun-FF-Likes-Controller/mcp-server/.venv/bin/python"
args = ["/path/to/TSun-FF-Likes-Controller/mcp-server/server.py"]
env = { OWNER_USERNAME = "owner", OWNER_PASSWORD = "...", TSUN_CONTROLLER_URL = "https://likes.tsunstudio.cyou", TSUN_PUBLIC_URL = "https://likes.tsunstudio.cyou" }
```

## Run — remote agents (streamable HTTP)

On the VPS, next to the controller:

```bash
OWNER_USERNAME=owner OWNER_PASSWORD=... \
TSUN_CONTROLLER_URL=http://127.0.0.1:20347 \
TSUN_PUBLIC_URL=https://likes.tsunstudio.cyou \
MCP_ALLOWED_HOSTS=mcp.tsunstudio.cyou \
MCP_TRUST_PROXY=1 \
MCP_API_TOKEN="$(openssl rand -hex 32)" \
pm2 start mcp-server/server.py --name tsun-likes-mcp \
  --interpreter mcp-server/.venv/bin/python -- --http
pm2 save
```

(If the controller forces Secure cookies, replace the loopback
`TSUN_CONTROLLER_URL` with `https://likes.tsunstudio.cyou` as noted
above.)

`MCP_API_TOKEN` is optional. When set (32+ characters; the server
refuses to start with a shorter one), agents may authenticate with
`Authorization: Bearer <token>` instead of the owner username/password
— for connector systems that register an API key rather than a login
(for example Muse under Settings > Connectors). Generate it once,
store it in the server's environment file with owner-only permissions,
and enter the same value in the connector's secure key entry. The
bridge still needs `OWNER_USERNAME`/`OWNER_PASSWORD` either way: the
token only opens the MCP gate, the bridge itself logs in to the
controller with the owner credentials.

Expose it on its own subdomain (recommended — no path-prefix
rewriting):

```nginx
server {
    listen 443 ssl;
    server_name mcp.tsunstudio.cyou;
    # …existing cert config…
    location / {
        proxy_pass http://127.0.0.1:20348;
        # The forwarded Host must be listed in MCP_ALLOWED_HOSTS or
        # the MCP SDK's host validation rejects it (HTTP 421).
        proxy_set_header Host $host;
        # Overwrite, do not append: the throttle trusts this header
        # only because Nginx replaces whatever the client sent.
        # That pairing is what MCP_TRUST_PROXY=1 asserts.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.1;
        proxy_buffering off;          # MCP streams responses
        proxy_read_timeout 300s;
    }
}
```

The MCP endpoint is then `https://mcp.tsunstudio.cyou/mcp`.

Connect from agents:

- **Claude (web/Desktop/Code) & Cursor:** add a remote MCP server
  with URL `https://mcp.tsunstudio.cyou/mcp` and header
  `Authorization: Basic <base64(username:password)>`.
- **Muse:** `~/.codex/config.toml`

  ```toml
  [mcp_servers.tsun-likes]
  url = "https://mcp.tsunstudio.cyou/mcp"
  http_headers = { Authorization = "Basic <base64(username:password)>" }
  ```

- **Muse (Settings > Connectors):** register the server as an
  API-key connector for host `likes.tsunstudio.cyou` (or your MCP
  subdomain) with the key sent as a Bearer header, and enter the
  `MCP_API_TOKEN` value in the secure key entry. It then appears
  under Settings > Connectors > Connected.
- **ChatGPT:** not supported yet (see the note at the top) — its
  native connector cannot send this header.

## Security notes

- The owner password *is* the key to the whole controller — treat
  the base64 header as a secret; it is only base64, not encryption.
  HTTPS is mandatory in remote mode.
- Failed logins at the MCP gate are throttled per client identity
  (8 / 15 min). Behind Nginx, identity comes from the overwritten
  `X-Forwarded-For` — only set `MCP_TRUST_PROXY=1` with the Nginx
  config above, never when clients can reach the bridge directly.
- Host validation stays on: loopback plus exactly the hostnames in
  `MCP_ALLOWED_HOSTS`. Anything else gets `421`.
- Rotate the password on the website (`OWNER_PASSWORD`), then update
  every agent **and** restart the bridge with the new value — there
  is one shared owner login, by design, matching the website.
- `/health` is the only unauthenticated route; it returns a static
  liveness payload and reveals no upstream details.
- Keep `MCP_HOST=127.0.0.1` and let Nginx terminate TLS; do not
  expose port 20348 directly.

## Tests

Covered by `tests/test_mcp.py` in the repo root (auth + throttling,
client login/cooldown/error mapping, UID validation, share URLs,
destructive-tool gating, host validation through a proxy-style
request, and tool registration when the SDK is installed):

```bash
python -m pytest tests/test_mcp.py -q
```
