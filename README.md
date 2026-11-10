<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0a0a0a&height=220&section=header&text=TSun%20FF%20Likes%20API&fontSize=52&fontColor=ff2d2d&animation=fadeIn&fontAlignY=38&desc=Send%20likes%20to%20any%20Free%20Fire%20profile%20—%20via%20guest%20accounts&descAlignY=58&descSize=17&descAlign=center" alt="TSun FF Likes API banner" />

<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&size=20&pause=1000&color=FF2D2D&center=true&vCenter=true&width=560&lines=Free+Fire+Like+API+%7C+OB55;Guest+accounts+%2B+external+like+service;Flask+%7C+Supabase+%7C+Vercel;Built+by+TSun+Studio" alt="Typing animation" />

<p>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Api"><img src="https://img.shields.io/github/stars/SaeedX302/TSun-FF-Likes-Api?style=for-the-badge&logo=github&color=ff2d2d&logoColor=white" alt="Stars" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Api"><img src="https://img.shields.io/github/forks/SaeedX302/TSun-FF-Likes-Api?style=for-the-badge&logo=github&color=0a0a0a&logoColor=white" alt="Forks" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Api/issues"><img src="https://img.shields.io/github/issues/SaeedX302/TSun-FF-Likes-Api?style=for-the-badge&color=ff2d2d" alt="Issues" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Api/commits/main"><img src="https://img.shields.io/github/last-commit/SaeedX302/TSun-FF-Likes-Api?style=for-the-badge&color=0a0a0a" alt="Last commit" /></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/Flask-000000?style=for-the-badge&logo=flask&logoColor=white" alt="Flask" />
  <img src="https://img.shields.io/badge/Supabase-3ECF8E?style=for-the-badge&logo=supabase&logoColor=white" alt="Supabase" />
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL" />
  <img src="https://img.shields.io/badge/Vercel-000000?style=for-the-badge&logo=vercel&logoColor=white" alt="Vercel" />
  <img src="https://img.shields.io/badge/Gunicorn-499848?style=for-the-badge&logo=gunicorn&logoColor=white" alt="Gunicorn" />
  <img src="https://img.shields.io/badge/Free_Fire-FF2D2D?style=for-the-badge&logo=garena&logoColor=white" alt="Free Fire" />
</p>

[![TSun FF Likes API](https://github-readme-stats.vercel.app/api/pin/?username=SaeedX302&repo=TSun-FF-Likes-Api&theme=dark&border_color=ff2d2d&title_color=ff2d2d&icon_color=ff2d2d)](https://github.com/SaeedX302/TSun-FF-Likes-Api)

**API to send likes to a Free Fire profile using guest accounts — with a dashboard, scheduled jobs, history and analytics.**

Built by **TSun Studio** · Free Fire **OB55** · Version **3.0.0**

</div>

---

## Table of Contents

- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Features](#features)
- [Quick start](#quick-start)
- [Environment variables](#environment-variables)
- [Guest accounts](#guest-accounts)
- [Deploy](#deploy)
- [API reference](#api-reference)
- [Dashboard](#dashboard)
- [Scheduled jobs](#scheduled-jobs)
- [Project structure](#project-structure)
- [Security](#security)
- [Disclaimer](#disclaimer)

---

## What it does

Send likes to any Free Fire player by UID + server:

```http
GET /like?uid=123456789&server_name=PK&key=YOUR_API_KEY
```

- No login from the target player needed — likes are delivered by the server-side pipeline (external like service + pooled guest accounts).
- Works for **PK, IND, BR, US, SAC, NA, BD, RU** servers.
- Every run is recorded in history (likes before / after, given, success, source, IP).
- A web dashboard at `/` shows status, stats, analytics, history, jobs, accounts, tokens and logs.

## How it works

```text
Client
  │  GET /like?uid=…&server_name=PK&key=…
  ▼
Flask (app.py, v3.0.0)
  ├─ 1. External like service first  (LIKE_API_URL / LIKE_API_KEY)
  │     └─ If it adds > 210 likes, guest accounts are skipped
  ├─ 2. Guest accounts (account_pk.txt / account_ind.txt / account_br.txt / account_bd.txt)
  │     └─ JWT tokens via https://jwt.tsunstudio.me/v1/auth/saeed
  │        refreshed every 6h, retry every 15m, 4 fetch workers
  ├─ 3. Free Fire protocol — AES-encrypted protobuf
  │     └─ like_pb2.py · like_count_pb2.py · uid_generator_pb2.py
  └─ 4. Result saved to Supabase Postgres (tsun_controller.history)
        + shown in the dashboard
```

> The external service runs first on purpose: own accounts are only spent when it adds **210 likes or fewer** (`LIKE_API_SKIP_THRESHOLD = 210` in `app.py`).

## Features

| Area | What you get |
| --- | --- |
| **Likes** | `GET /like` — UID (5–15 digits) + server, API-key auth, 999 successful sends / IP / day |
| **Dashboard** | HTML dashboard at `/` (`templates/index.html` + `static/css` + `static/js`) — status, stats, analytics, history, jobs, accounts, logs |
| **Jobs** | Scheduled like jobs — `interval` or `daily`, max runs, auto-disable, manual run, per-job logs |
| **Analytics** | Overview (today, calendar week, 15-day period, month, all-time), historical week / month drill-down, per-UID stats (Asia/Karachi timezone) |
| **History** | Searchable, filterable, exportable, deletable run history |
| **Tokens** | Background token worker, token health per server group, manual refresh |
| **Ops** | Clear like-cache, reset IP quotas, live event logs |
| **Storage** | Supabase Postgres, restricted `tsun_controller_app` role, SSL required |

## Quick start

```bash
git clone https://github.com/SaeedX302/TSun-FF-Likes-Api.git
cd TSun-FF-Likes-Api

python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt

cp .env.example .env
# edit .env — see below, never commit it

# 1. Set up the Supabase database (creates schema + restricted role)
python configure_supabase.py --help

# 2. Add your guest account files (see Guest accounts)
#    account_pk.txt, account_ind.txt, account_br.txt, account_bd.txt

# 3. Run — local dev server on port 2061 (SERVER_PORT / PORT)
python app.py
# or
gunicorn wsgi:app --bind 0.0.0.0:2061
```

Open `http://localhost:2061/` — JSON status if you request JSON, dashboard HTML in a browser.

`wsgi.py` is the WSGI entry point (`gunicorn wsgi:app`); running it directly starts Flask's debug server on its default port.

## Environment variables

Copy `.env.example` to `.env`. It covers the database and like-service settings — add the `API_KEY` line yourself (it is intentionally not in the template). All of these stay **server-side only** — they are never sent to the browser.

```env
# Supabase Postgres — required. Must use the restricted
# tsun_controller_app role and sslmode=require (or verify-ca / verify-full).
SUPABASE_DB_URL=
SUPABASE_SETUP_DB_URL=

# External like service. Server-side only; never expose these to the browser.
LIKE_API_URL=
LIKE_API_KEY=
LIKE_API_CLIENT_ID=
LIKE_API_REQUEST_TYPE=
LIKE_API_USER_AGENT=

# API key clients: ?key=… on every route; X-API-Key also works on /api/*.
# Set a strong one — do not run in production on the code fallback.
API_KEY=
```

Other knobs (in code / env): `TOKEN_FETCH_WORKERS` (default `4`), `TOKEN_FETCH_DELAY` (default `0.05`), `SERVER_PORT` / `PORT` (default `2061`).

## Guest accounts

Account files are **gitignored** (`account_*.txt` in `.gitignore`) — they are never committed. Create them next to `app.py`, one account per line:

```text
123456789:password123
987654321:password456
# lines starting with # are ignored
```

| File | Used for likes on |
| --- | --- |
| `account_pk.txt` | PK, BD, RU and any other server (primary fallback) |
| `account_ind.txt` | IND (also used when the selected file is missing) |
| `account_br.txt` | BR, US, SAC, NA |
| `account_bd.txt` | Tokens only — BD likes load accounts from `account_pk.txt` |

If a server's file is missing, the loader tries `account_ind.txt`; if it still finds nothing, the like pipeline retries with `account_pk.txt`. All account files are read for token prefetch. Tokens are cached in `temp_tokens.json` (also gitignored).

## Deploy

### Vercel

`vercel.json` routes everything to `index.py` → `wsgi.py` → Flask app, using `@vercel/python`.

1. Import the repo in Vercel.
2. Set the env vars from [Environment variables](#environment-variables) in the Vercel dashboard.
3. Deploy. Account files + `SUPABASE_DB_URL` must be present on the server — Vercel has no local `account_*.txt` unless you provide them another way.

> **Serverless caveat:** Vercel functions are short-lived, so the in-process token refresher and job scheduler (daemon threads started by `app.py` on first request) do **not** persist between invocations. On Vercel, scheduled jobs and automatic token refresh will not run; use Vercel Cron to `POST /api/tokens/refresh` periodically, pre-warm `temp_tokens.json`, or deploy on a long-running host (VPS/Docker/Railway/Render) for the full feature set.

### Any VPS / server

```bash
pip install -r requirements.txt
gunicorn wsgi:app --bind 0.0.0.0:2061 --workers 1 --threads 8
```

Use 1 worker: the token worker and job scheduler are in-process daemon threads started on first request (`app.before_request` bootstrap in `app.py`).

## API reference

Base URL is your deployment, e.g. `http://localhost:2061` or your Vercel URL.

Auth for `/api/*`: `?key=YOUR_API_KEY` query param **or** `X-API-Key` header. `GET /like` accepts the key as `?key=` only. `GET /like` returns `403` for a wrong / missing key, `400` for missing UID / invalid server, `429` when the per-IP daily limit (999 successful sends) is hit.

### Send likes

```http
GET /like?uid=123456789&server_name=PK&key=YOUR_API_KEY
```

| Param | Required | Notes |
| --- | --- | --- |
| `uid` | Yes | Target player UID, 5–15 digits |
| `server_name` | Yes | One of `PK, IND, BR, US, SAC, NA, BD, RU` |
| `key` | Yes | Your `API_KEY` |

Response is the like result JSON (includes `LikesGivenByAPI` and a `remains` field like `(998/999)` on success). Pipeline errors carry `status: 0`.

```bash
curl "http://localhost:2061/like?uid=123456789&server_name=PK&key=YOUR_API_KEY"
```

### Status & stats

| Method | Endpoint | What it returns |
| --- | --- | --- |
| `GET` | `/` | JSON status (`status: Online`, developer, instructions) — or the HTML dashboard in a browser |
| `GET` | `/api/status` | Version, uptime, token worker + scheduler state, token / account counts |
| `GET` | `/api/stats` | History stats + job stats |
| `GET` | `/reset-cache?key=…` | Clears the like cache |

### Analytics & history

| Method | Endpoint | Params |
| --- | --- | --- |
| `GET` | `/api/analytics` | Overview + periods |
| `GET` | `/api/analytics/period?kind=week&key=2026-11-09` | `kind=week\|month`; week key = Monday start date (`YYYY-MM-DD`), month key = `YYYY-MM` |
| `GET` | `/api/analytics/uid?uid=…&server=PK` | Per-UID stats, optional `server` filter |
| `GET` | `/api/history?limit=25&offset=0&q=…&server=PK&source=manual&days=7` | `limit` 1–200, `offset`, search `q`, `server`, `source`, `days` |
| `DELETE` | `/api/history?id=123` | Delete one entry; pass `all=1` to clear everything (careful) |
| `GET` | `/api/history/export` | Export history |

### Jobs

| Method | Endpoint | Body / notes |
| --- | --- | --- |
| `GET` | `/api/jobs` | List jobs + running IDs + stats |
| `POST` | `/api/jobs` | Create: `uid`, `server`, `name` (≤60 chars), `kind: interval\|daily`, `interval_minutes` (1–4320), `daily_time` (`HH:MM` or `HH:MM:SS`, 24h), `max_runs` (0 = unlimited) |
| `PATCH` | `/api/jobs/<id>` | Partial update of the same fields |
| `DELETE` | `/api/jobs/<id>` | Delete job |
| `POST` | `/api/jobs/<id>/run` | Run now (fire-and-forget) |
| `GET` | `/api/jobs/<id>/logs` | Per-job run logs |

### Accounts, tokens & ops

| Method | Endpoint | What it returns |
| --- | --- | --- |
| `GET` | `/api/accounts` | Per server-group: file, label, servers, account count, valid tokens |
| `POST` | `/api/tokens/refresh` | Trigger a token refresh |
| `GET` | `/api/logs?limit=120` | Recent event logs (`limit` 1–400) |
| `POST` | `/api/clear-cache` | Clear like cache |
| `POST` | `/api/reset-quotas` | Reset per-IP quota trackers |

## Dashboard

`GET /` in a browser renders `templates/index.html` — the control panel for everything above: live status, stats, analytics, history search, job create / run / delete, account + token health, and logs. All dashboard API calls use the same `API_KEY`.

## Scheduled jobs

`jobs.py` ticks every **10 seconds** and runs due jobs in worker threads — max **2 jobs in parallel**, one run at a time per job. A job auto-disables itself once `runs_done >= max_runs` (when `max_runs > 0`). Each run is logged (`job_logs`) and recorded in history with `source: job`.

```json
{
  "uid": "123456789",
  "server": "PK",
  "name": "Daily likes — main account",
  "kind": "daily",
  "daily_time": "19:45",
  "max_runs": 30
}
```

## Project structure

```text
TSun-FF-Likes-Api/
├── app.py                  # Flask app v3.0.0 — /like, /api/*, token worker, like pipeline
├── wsgi.py                 # Entry point: from app import app
├── index.py                # Vercel entry: from wsgi import app
├── vercel.json             # Vercel: @vercel/python, all routes → index.py
├── jobs.py                 # Scheduler — 10s tick, max 2 parallel jobs
├── store.py                # Supabase Postgres layer (tsun_controller.*)
├── configure_supabase.py   # Creates schema + tsun_controller_app role, optional SQLite import
├── like_pb2.py             # Protobuf: like request
├── like_count_pb2.py       # Protobuf: like count
├── uid_generator_pb2.py    # Protobuf: UID generation
├── requirements.txt        # Flask[async], requests, aiohttp, googleapis-common-protos, pycryptodome, protobuf, Werkzeug, PyJWT, python-dotenv, gunicorn, psycopg2-binary
├── .env.example            # Env template — copy to .env, never commit the real one
├── requirements-dev.txt    # Optional dev dependencies (tests run with stdlib unittest)
├── tests/                  # unittest suite (stdlib-only stubs, no database/network)
├── templates/index.html    # Dashboard
├── static/css/ static/js/  # Dashboard assets
└── supabase/migrations/    # Database migrations
```

Account files (`account_*.txt`) and `temp_tokens.json` are local-only and gitignored.

## Security

- **Never commit** `.env`, `account_*.txt` or `temp_tokens.json` — all are in `.gitignore` for a reason.
- **Set a strong `API_KEY`** and keep `LIKE_API_KEY` / `SUPABASE_DB_URL` server-side only. `.env.example` says it plainly: *database credentials stay on the Flask server, never in browser assets.*
- `SUPABASE_DB_URL` must use the restricted `tsun_controller_app` role (not the `postgres` superuser) and SSL (`require` / `verify-ca` / `verify-full`) — `store.py` enforces both and refuses to start otherwise.
- Rotate the API key if it ever leaks — every `/like` and `/api/*` call accepts it.
- Tokens are JWTs from `jwt.tsunstudio.me`; they expire and are refreshed in the background — don't hand-edit `temp_tokens.json`.
- The dashboard embeds `API_KEY` in the page (`window.TSUN.apiKey`) and sends it in query strings — treat the dashboard URL as trusted, never expose it publicly without additional access control, and rotate the key if it leaks.

## Known limitations

- Rate-limit counters and the "already liked" cache live in per-process memory: with multiple gunicorn workers they are not shared, and they reset on restart. Use `--workers 1` (as in the deploy example) or centralize these counters in Supabase/Redis for multi-worker deploys.
- `store.py` keeps a single long-lived Postgres connection; if the database restarts, the running process needs a restart too.
- `/like` returns HTTP 200 with a `status` field in the body (`0` = pipeline failure, `1` = success, `2` = nothing to give). Callers should inspect `status`, not just the HTTP code.
- Guest accounts and the external like service are third-party infrastructure: likes can be rate-limited or blocked by Garena at any time.

## Disclaimer

Unofficial community project by **TSun Studio**. Not affiliated with, endorsed by, or connected to Garena / Free Fire. Free Fire is a trademark of Garena. Use at your own risk — guest-account likes can be rate-limited or blocked by Garena at any time, and account credentials you put in `account_*.txt` are your responsibility.

---

<div align="center">

**TSun Studio** · [@SaeedX302](https://github.com/SaeedX302) · [saeedxdie.link](https://saeedxdie.link/)

<img src="https://capsule-render.vercel.app/api?type=waving&color=0a0a0a&height=120&section=footer&text=&fontColor=ff2d2d" alt="" />

</div>
