# TSun FF Likes Controller — MCP Server

Connect **any MCP-capable agent** — ChatGPT, Claude (Desktop / Code / web),
Muse, Cursor, Muse and others — to the TSun FF Likes Controller, using
the **website's own username + password login**.

The MCP server is a thin, auditable bridge: it signs in to the controller
exactly like the dashboard does (`POST /login`, session cookie) and calls
the same `/api/*` endpoints. No database access, no new credentials, no
separate user system.

```
Agent ──MCP──► MCP server ──/login + /api/*──► Likes Controller ──► Supabase
              (username + password)
```

## Login model

- The credentials are the website login: `OWNER_USERNAME` / `OWNER_PASSWORD`
  (the same pair as the dashboard's login page).
- **Remote mode (streamable HTTP):** every MCP request must carry them as
  HTTP **Basic Auth**. Missing or wrong credentials get `401` before any
  tool runs (checked in constant time). Always put it behind **HTTPS**.
- **Local mode (stdio):** the credentials come from the environment of the
  machine running the server; nothing listens on the network.
- If the controller session expires, the server signs in again and retries
  once, transparently.

## Tools (23)

| Tool | What it does |
| --- | --- |
| `get_status` | Version, uptime, scheduler/worker, token health, likes today + totals |
| `get_stats` | Dashboard stats incl. **Top 10 accounts** with today's likes |
| `get_history` | Like-run history — `days=1` means today, PKT calendar day |
| `list_jobs` | All cron jobs with schedule, today's likes per job, totals |
| `get_job_logs` | One job's details + run logs |
| `get_player` | Player name/avatar for a UID |
| `get_accounts` | Sender account groups + token health |
| `get_logs` | Recent controller log lines |
| `get_analytics` | Today/week/15-day/month/all-time overview (PKT) |
| `get_analytics_period` | One week or month in detail |
| `get_analytics_uid` | One UID's full analytics |
| `get_share_link` | Public share-page URL for a UID |
| `send_likes` | Send likes to a UID now (manual run) |
| `create_job` | Create a daily/interval likes job |
| `update_job` | Patch a job's fields |
| `run_job` / `run_all_jobs` | Run one / every active job now |
| `refresh_tokens` | Refresh guest-account JWT tokens |
| `clear_like_cache` | Clear the already-liked cache |
| `reset_quotas` | Reset per-IP daily quota trackers |
| `delete_job` | Delete a job (destructive) |
| `delete_history_entry` | Delete one history record (destructive) |
| `clear_all_history` | Wipe all history — refuses unless `confirm=true` (destructive) |

Read tools are annotated `readOnlyHint`; destructive ones carry
`destructiveHint`, so agents can ask before running them.

## Setup

```bash
pip install -r mcp-server/requirements.txt
```

Environment:

| Variable | Default | Meaning |
| --- | --- | --- |
| `OWNER_USERNAME` | `owner` | Website username (required) |
| `OWNER_PASSWORD` | — | Website password (required) |
| `TSUN_CONTROLLER_URL` | `https://likes.tsunstudio.cyou` | Controller base URL |
| `MCP_HOST` | `127.0.0.1` | HTTP bind host (keep local; proxy with Nginx) |
| `MCP_PORT` | `20348` | HTTP port |
| `MCP_PATH` | `/mcp` | HTTP path |

## Run — local agents (stdio)

```bash
OWNER_USERNAME=owner OWNER_PASSWORD=... python mcp-server/server.py
```

Claude Desktop / Cursor (`mcp.json`):

```json
{
  "mcpServers": {
    "tsun-likes": {
      "command": "python",
      "args": ["/path/to/TSun-FF-Likes-Controller/mcp-server/server.py"],
      "env": {
        "OWNER_USERNAME": "owner",
        "OWNER_PASSWORD": "your-website-password"
      }
    }
  }
}
```

Claude Code:

```bash
claude mcp add tsun-likes \
  -e OWNER_USERNAME=owner -e OWNER_PASSWORD=... \
  -- python /path/to/TSun-FF-Likes-Controller/mcp-server/server.py
```

Muse (`~/.codex/config.toml`):

```toml
[mcp_servers.tsun-likes]
command = "python"
args = ["/path/to/TSun-FF-Likes-Controller/mcp-server/server.py"]
env = { OWNER_USERNAME = "owner", OWNER_PASSWORD = "..." }
```

## Run — remote agents (streamable HTTP)

On the VPS, next to the controller:

```bash
OWNER_USERNAME=owner OWNER_PASSWORD=... \
TSUN_CONTROLLER_URL=http://127.0.0.1:20347 \
pm2 start mcp-server/server.py --name tsun-likes-mcp \
  --interpreter python3 -- --http
pm2 save
```

Expose it on its own subdomain (recommended — no path-prefix rewriting):

```nginx
server {
    listen 443 ssl;
    server_name mcp.tsunstudio.cyou;
    # …existing cert config…
    location / {
        proxy_pass http://127.0.0.1:20348;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.1;
        proxy_buffering off;          # MCP streams responses
        proxy_read_timeout 300s;
    }
}
```

The MCP endpoint is then `https://mcp.tsunstudio.cyou/mcp`.

Connect from agents:

- **Claude (web/Desktop/Code) & Cursor:** add a remote MCP server with
  URL `https://mcp.tsunstudio.cyou/mcp` and header
  `Authorization: Basic <base64(username:password)>`.
- **ChatGPT:** Settings → Connectors → Advanced → Developer mode, add the
  same URL and the same Authorization header.
- **Muse:** `~/.codex/config.toml`

  ```toml
  [mcp_servers.tsun-likes]
  url = "https://mcp.tsunstudio.cyou/mcp"
  http_headers = { Authorization = "Basic <base64(username:password)>" }
  ```

## Security notes

- The owner password *is* the key to the whole controller — treat the
  base64 header as a secret; it is only base64, not encryption. HTTPS is
  mandatory in remote mode.
- Rotate the password on the website (`OWNER_PASSWORD`) and every agent
  must be updated — there is one shared owner login, by design, matching
  the website.
- `/health` is the only unauthenticated route; it reveals no data.
- Keep `MCP_HOST=127.0.0.1` and let Nginx terminate TLS; do not expose
  port 20348 directly.

## Tests

Covered by `tests/test_mcp.py` in the repo root (auth parsing/checks,
client login + re-login + error mapping with a fake session, and tool
registration when the SDK is installed):

```bash
python -m pytest tests/test_mcp.py -q
```
