<div align="center">

<img src="assets/tsun-logo-source.png" alt="TSun Controller logo" width="160" />

<img src="https://capsule-render.vercel.app/api?type=waving&color=0a0a0a&height=220&section=header&text=TSun%20FF%20Likes%20Controller&fontSize=52&fontColor=ff2d2d&animation=fadeIn&fontAlignY=38&desc=All%20in%20one%20dashboard%20to%20manage%20Free%20Fire%20Likes&descAlignY=58&descSize=17&descAlign=center" alt="TSun FF Likes Controller Banner" />

<img src="https://readme-typing-svg.demolab.com?font=Fira+Code&size=20&pause=1000&color=FF2D2D&center=true&vCenter=true&width=560&lines=Free+Fire+Like+Manager+%7C+OB55;Guest+accounts+%2B+external+like+service;Flask+%7C+Supabase+%7C;Built+by+TSun+Studio" alt="Typing animation" />

<p>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Controller"><img src="https://img.shields.io/github/stars/SaeedX302/TSun-FF-Likes-Controller?style=for-the-badge&logo=github&color=ff2d2d&logoColor=white" alt="Stars" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Controller"><img src="https://img.shields.io/github/forks/SaeedX302/TSun-FF-Likes-Controller?style=for-the-badge&logo=github&color=0a0a0a&logoColor=white" alt="Forks" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Controller/issues"><img src="https://img.shields.io/github/issues/SaeedX302/TSun-FF-Likes-Controller?style=for-the-badge&color=ff2d2d" alt="Issues" /></a>
  <a href="https://github.com/SaeedX302/TSun-FF-Likes-Controller/commits/main"><img src="https://img.shields.io/github/last-commit/SaeedX302/TSun-FF-Likes-Controller?style=for-the-badge&color=0a0a0a" alt="Last commit" /></a>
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

**All-in-one dashboard to manage Free Fire accounts, UIDs, likes and daily jobs — schedule deliveries, track progress, and control everything from one panel.**

Built by **TSun Studio** · Free Fire **OB55** · Version **3.4.2**

</div>

---
<div align="center">

## About
</div>

**TSun FF Likes Controller** is a private, owner-only web dashboard built by **TSun Studio** to run a Free Fire likes service end-to-end.

Instead of juggling scripts, account files and manual runs, everything lives in one place: add a customer's UID once, set the target and daily time, and the controller handles the scheduled likes, tracks how many were delivered, keeps the history, and shows exactly what is pending, running or completed.

## Live Dashboard

![TSun FF Likes Controller Dashboard](https://raw.githubusercontent.com/SaeedX302/file-storage-2/16315068b07cd0f7aef791c58192a84fd51ef7e0/pictures/TSun-FF-Likes-Controller.png)

> The dashboard, `/like` and all `/api/*` routes are **owner-only** and require login. Only public share pages (`/share/<uid>`) can be viewed without signing in.

---
<div align="center">

## Features
</div>

### Dashboard & Control
- Owner-only login with a secure session
- Live overview — today's likes, total delivery, active jobs and system status
- Pastel Glass UI with a black & white **Mono** theme switcher
- Installable **PWA** — manifest, service worker and offline page included

### Jobs — Likes on Autopilot
- Create, edit, pause and delete like jobs
- Set UID, server/region, target likes, start date, expiry and daily run time (PKT)
- Run any job manually with one tap, or let the scheduler run it daily
- Per-job logs, last-run result and delivered-vs-target progress

### UIDs & Players
- Player lookup by UID — nickname, region, likes before/after and avatar
- Multi-player lookup for checking several UIDs at once
- Public, read-only **share page per UID** (`/share/<uid>`) so a customer can follow their own progress without a login

### Accounts & Tokens
- Guest account management by region/server, with live account counts
- Automatic token fetching, storage and scheduled refresh
- Token health check — see how many accounts are valid at a glance
- Manual token refresh from the dashboard when needed

### Likes Engine
- Two delivery paths, one pipeline:
  1. **External Likes API** — the primary delivery source
  2. **Local guest accounts** — automatic fallback when external delivery falls short
- Before/after like counts recorded on every run, so delivered numbers are always provable

### Analytics & History
- Daily, weekly and period analytics with totals per UID and per job
- Full run history — search, export and clean up old records
- System logs, cache reset and quota reset built into the panel

### MCP Server — control it from an AI agent
- Built-in [MCP server](mcp-server/README.md) (`mcp-server/`) with 23 tools: status, stats, history, analytics, send likes, full cron-job management and more
- Works with Claude, Muse, Cursor, Muse and other MCP clients that can send an `Authorization` header or run a local stdio server — over stdio locally or streamable HTTP remotely (ChatGPT's native connector cannot send the required header yet, so it is not supported)
- Login is the website's own username + password (HTTP Basic Auth remotely, with failed-attempt throttling); no separate credentials or database access, and state-erasing tools stay disabled unless the operator opts in

---
<div align="center">

## How It Works

```
Customer UID  →  Job created (target + daily time + expiry)
                        ↓
              Scheduler runs the job daily
                        ↓
        External Likes API  →  Guest-account fallback
                        ↓
       Before / after counts saved to Supabase
                        ↓
     Dashboard + customer share page update live
```

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python, Flask, Gunicorn |
| Frontend | HTML, CSS, JavaScript, PWA |
| Database | Supabase, Neon, MongoDb |
| Scheduling | Built-in job scheduler, Default: (PKT) |
| Delivery | External Likes API + local guest accounts (async, `aiohttp`) |
| Hosting | VPS — PM2 process manager, Nginx reverse proxy, HTTPS |

---

## Main Routes

| Route | Access | Purpose |
|---|---|---|
| `/` | Owner | Dashboard |
| `/login` · `/logout` | Public / Owner | Sign in and out |
| `/like` | Owner | Run the like pipeline for a UID |
| `/share/<uid>` | Public (read-only) | Customer progress page |
| `/player-avatar/<uid>` | Public | Player avatar proxy |
| `/api/status` · `/api/stats` | Owner | System status and totals |
| `/api/jobs` | Owner | List, create, edit, delete, run jobs and view job logs |
| `/api/accounts` · `/api/tokens/refresh` | Owner | Accounts and token health / refresh |
| `/api/history` · `/api/history/export` | Owner | Run history and export |
| `/api/analytics` · `/api/analytics/uid` | Owner | Delivery analytics |
| `/api/logs` · `/api/clear-cache` · `/api/reset-quotas` | Owner | Maintenance |

## Configuration
</div>

All configuration is done through environment variables in a private `.env` file — **never commit real values to this repository.**

| Variable | Purpose |
|---|---|
| `OWNER_USERNAME` / `OWNER_PASSWORD` | Dashboard owner login |
| `SECRET_KEY` | Flask session signing key |
| `SUPABASE_*` | Supabase connection (set in the data layer) |
| `LIKE_API_URL` / `LIKE_API_KEY` / `LIKE_API_CLIENT_ID` | External likes delivery service |
| `PLAYER_API_URL` / `PLAYER_AVATAR_URL` / `PLAYER_BANNER_URL` | Player info and images |
| `TOKEN_API_URL` | Guest account token service |
| `FF_API_IND` / `FF_API_US` / `FF_API_DEFAULT` | Regional Free Fire endpoints |
| `PORT` | Local port (default `2061`) |

Account files (for example `account_pk.txt`) are private, server-only files. Keep them out of Git, with restricted permissions (`chmod 600`).
<div align="center">

## Run Locally
</div>

```bash
# 1. Install dependencies
pip install -r requirements.txt
# 2. Create your .env from the table above (never commit it)
# 3. Run
python app.py
```

## Deploy (Production)

```bash
gunicorn --bind 0.0.0.0:20347 --workers 1 --threads 8 app:app
```

In production the app runs under **PM2** behind **Nginx**. Use a single Gunicorn worker — the scheduler and token worker run inside the app process.

## Security Notes

- Dashboard, `/like` and `/api/*` are protected by the owner session — unauthenticated requests return `401`
- Login attempts are rate-limited per IP
- Secrets, tokens and account files live only on the server in `.env` / private files — never in this repo, never in the README
- Share pages are read-only and expose only that UID's delivery progress

## Project

Built and maintained by **TSun Studio** — part of the TSun projects family.

<div align="center">

**TSun FF Likes Controller** · Private project · © TSun Studio

</div>
