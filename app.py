from flask import Flask, Response, request, jsonify, send_from_directory, render_template, Blueprint, session, redirect, url_for
import asyncio
import base64
import hmac
import secrets
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from google.protobuf.json_format import MessageToJson
import binascii
import aiohttp
import requests
import json
import csv
import io
import like_pb2
import like_count_pb2
import uid_generator_pb2
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import random
import os
import re
import threading
import urllib.parse
import jwt
import urllib3
from dotenv import load_dotenv
from werkzeug.middleware.proxy_fix import ProxyFix

import store
try:
    from zoneinfo import ZoneInfo
    PK_TZ = ZoneInfo("Asia/Karachi")
except Exception:  # pragma: no cover - very old Python
    from datetime import timezone as _tz, timedelta as _td
    PK_TZ = _tz(_td(hours=5), "PKT")
import jobs as job_engine

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

load_dotenv()

# Owner-only access. Credentials live in .env and never reach the browser.
OWNER_USERNAME = (os.getenv("OWNER_USERNAME") or "owner").strip()
OWNER_PASSWORD = os.getenv("OWNER_PASSWORD") or ""
SECRET_KEY = os.getenv("SECRET_KEY") or ""
COOKIE_SECURE_MODE = (os.getenv("SESSION_COOKIE_SECURE") or "auto").strip().lower()
TRUST_PROXY = (os.getenv("TRUST_PROXY") or "0").strip() == "1"
LOGIN_MAX_ATTEMPTS = 8
LOGIN_WINDOW_SECONDS = 15 * 60
SESSION_LIFETIME = timedelta(days=365)

# External like service. Credentials stay server-side in .env and are never
# sent to the browser.
LIKE_API_URL = os.getenv("LIKE_API_URL", "")
LIKE_API_KEY = os.getenv("LIKE_API_KEY", "").strip()
LIKE_API_CLIENT_ID = os.getenv("LIKE_API_CLIENT_ID", "").strip()
LIKE_API_REQUEST_TYPE = os.getenv("LIKE_API_REQUEST_TYPE", "")
LIKE_API_USER_AGENT = os.getenv("LIKE_API_USER_AGENT", "")
LIKE_API_TIMEOUT = 45
# More than this many likes from the external API means we do not use our accounts.
LIKE_API_SKIP_THRESHOLD = 210

APP_VERSION = "3.4.3"
VALID_SERVERS = ["PK", "IND", "BR", "US", "SAC", "NA", "BD", "RU"]

# Public player identity service (name / avatar / banner). Resolved server-side
# so the browser never hits cross-origin JSON or image endpoints directly.
# Endpoints live only in .env (see .env.example); {uid} is substituted server-side.
PLAYER_API_URL = os.getenv("PLAYER_API_URL", "")
PLAYER_AVATAR_URL = os.getenv("PLAYER_AVATAR_URL", "")
PLAYER_BANNER_URL = os.getenv("PLAYER_BANNER_URL", "")
PLAYER_INFO_TTL = 6 * 3600
PLAYER_INFO_RETRY_TTL = 60
_PLAYER_INFO_CACHE = {}
_PLAYER_INFO_LOCK = threading.Lock()

# Free Fire game API hosts per region. Endpoints live only in .env; paths are appended in code.
FF_API_IND = os.getenv("FF_API_IND", "").rstrip("/")
FF_API_US = os.getenv("FF_API_US", "").rstrip("/")
FF_API_DEFAULT = os.getenv("FF_API_DEFAULT", "").rstrip("/")


# OB56 rotated the game-API payload AES key/IV and ReleaseVersion. The old
# OB55 values now get HTTP 503/500 from LikeProfile/GetPlayerPersonalShow,
# which made local accounts send 0 likes. Env-overridable for the next rotation.
FF_RELEASE_VERSION = os.getenv("FF_RELEASE_VERSION", "OB56")
FF_AES_KEY = base64.b64decode(os.getenv("FF_AES_KEY_B64", "ND4hP0RNRio0VSs6VCQuNA=="))
FF_AES_IV = base64.b64decode(os.getenv("FF_AES_IV_B64", "dHJ1MSplTiF0SUMuYn1qfg=="))


def _ff_base(server_name):
    if server_name == "IND":
        return FF_API_IND
    if server_name in {"BR", "US", "SAC", "NA"}:
        return FF_API_US
    return FF_API_DEFAULT


def _player_info(uid):
    """Return {uid, name, avatar, banner}; falls back to the avatar URL on error."""
    uid = str(uid).strip()
    data = {
        "uid": uid, "name": None,
        "avatar": PLAYER_AVATAR_URL.format(uid=uid),
        "banner": PLAYER_BANNER_URL.format(uid=uid),
    }
    if not uid:
        return data
    if not PLAYER_API_URL:
        return data
    now = time.time()
    with _PLAYER_INFO_LOCK:
        hit = _PLAYER_INFO_CACHE.get(uid)
        if hit:
            ttl = PLAYER_INFO_TTL if hit["data"]["name"] else PLAYER_INFO_RETRY_TTL
            if now - hit["ts"] < ttl:
                return hit["data"]
    try:
        resp = requests.get(PLAYER_API_URL.format(uid=urllib.parse.quote(uid)), timeout=4)
        payload = resp.json() if resp.ok else None
        if isinstance(payload, dict):
            name = str(payload.get("name") or "").strip()
            if name:
                data["name"] = name
            if payload.get("avatar"):
                data["avatar"] = str(payload["avatar"])
            if payload.get("banner"):
                data["banner"] = str(payload["banner"])
    except (requests.RequestException, ValueError):
        pass
    with _PLAYER_INFO_LOCK:
        _PLAYER_INFO_CACHE[uid] = {"ts": now, "data": data}
    return data


def _players_info(uids):
    unique = list(dict.fromkeys(str(u).strip() for u in uids if str(u).strip()))
    if not unique:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(unique))) as pool:
        return dict(zip(unique, pool.map(_player_info, unique)))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PWA_DIR = os.path.join(BASE_DIR, "static", "pwa")


def _asset_version():
    """Cache-busting token for dashboard assets, derived from their mtime so any
    edit to app.js/app.css/pwa.js forces browsers (and the service worker) to
    fetch the new file instead of a stale cached copy."""
    try:
        return str(int(max(
            os.path.getmtime(os.path.join(BASE_DIR, "static", "js", "app.js")),
            os.path.getmtime(os.path.join(BASE_DIR, "static", "css", "app.css")),
            os.path.getmtime(os.path.join(BASE_DIR, "static", "js", "pwa.js")),
        )))
    except OSError:
        return APP_VERSION
# PWA assets and share links must load without an owner session.
PUBLIC_ENDPOINTS = frozenset({
    "login", "pwa_manifest", "pwa_service_worker", "pwa_asset", "share_page", "player_avatar",
})
SERVER_GROUPS = [
    {"file": "account_pk.txt", "servers": ["PK", "BD", "RU"], "label": "PK / BD / RU"},
    {"file": "account_ind.txt", "servers": ["IND"], "label": "IND"},
    {"file": "account_br.txt", "servers": ["BR", "US", "SAC", "NA"], "label": "BR / US / SAC / NA"},
    {"file": "account_bd.txt", "servers": ["BD"], "label": "BD"},
]
START_TIME = time.time()

def log_event(msg, level="info"):
    store.record_event(msg, level, src="app")
    print(f"📝 {msg}")

TOKEN_FILE = "temp_tokens.json"
TOKEN_API_URL = os.getenv("TOKEN_API_URL", "")
TOKEN_REFRESH_INTERVAL = 6 * 60 * 60
TOKEN_RETRY_INTERVAL = 15 * 60
TOKEN_REFRESH_MARGIN = 30 * 60
TOKEN_FETCH_WORKERS = max(1, int(os.getenv("TOKEN_FETCH_WORKERS", "4")))
TOKEN_FETCH_DELAY = float(os.getenv("TOKEN_FETCH_DELAY", "0.05"))

TOKENS = {}
TOKEN_RETRY_UIDS = set()
TOKEN_LOCK = threading.RLock()
_TOKENS_LOADED = False
_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()
_INITIAL_REFRESH_DONE = threading.Event()

app = Flask(__name__)
app.secret_key = SECRET_KEY or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_REFRESH_EACH_REQUEST=True,
    PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME,
)
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

if not SECRET_KEY:
    print("⚠️  SECRET_KEY is not set; using an ephemeral key (logins reset on restart).")
if not OWNER_PASSWORD:
    print("⚠️  OWNER_PASSWORD is not set; /login will reject every attempt.")
elif len(OWNER_PASSWORD) < 12:
    print("⚠️  OWNER_PASSWORD is shorter than 12 characters; use a stronger password.")

_BOOTSTRAPPED = False
_BOOTSTRAP_LOCK = threading.Lock()

_LOGIN_ATTEMPTS = {}
_LOGIN_LOCK = threading.Lock()


def _client_ip():
    return request.remote_addr or "unknown"


def _login_allowed(ip):
    now = time.time()
    with _LOGIN_LOCK:
        count, window_start = _LOGIN_ATTEMPTS.get(ip, (0, now))
        if now - window_start > LOGIN_WINDOW_SECONDS:
            return True
        return count < LOGIN_MAX_ATTEMPTS


def _record_failed_login(ip):
    now = time.time()
    with _LOGIN_LOCK:
        count, window_start = _LOGIN_ATTEMPTS.get(ip, (0, now))
        if now - window_start > LOGIN_WINDOW_SECONDS:
            count, window_start = 0, now
        _LOGIN_ATTEMPTS[ip] = (count + 1, window_start)


def _share_bars(items, label_for):
    peak = max([int(item.get("likes") or 0) for item in items] + [1])
    bars = []
    for item in items:
        likes = int(item.get("likes") or 0)
        label = label_for(item)
        bars.append({
            "label": label, "full": item.get("label") or label, "likes": likes,
            "pct": round(likes * 100 / peak) if likes else 0,
        })
    return bars


def _share_view(uid, server, data):
    def week_label(item):
        try:
            return datetime.strptime(item.get("key") or "", "%Y-%m-%d").strftime("%d/%m")
        except ValueError:
            return (item.get("label") or "")[:5]

    def day(ts):
        return datetime.fromtimestamp(ts, store.PK_TZ).strftime("%d %b %Y") if ts else "—"

    def daily_label(item):
        try:
            return datetime.strptime(item.get("key") or "", "%Y-%m-%d").strftime("%d")
        except ValueError:
            return (item.get("label") or "")[:2]

    player = (data.get("player") or "").strip()
    identity = _player_info(uid)
    player = (identity.get("name") or player).strip()
    initial = re.search(r"[A-Za-z0-9]", player)
    return {
        "player": player or f"UID {uid}",
        "initial": initial.group(0).upper() if initial else "?",
        "avatar": f"/player-avatar/{uid}",
        "uid": uid, "server": server or "",
        "all_time": int(data.get("all_time") or 0), "today": int(data.get("today") or 0),
        "week": int(data.get("week") or 0), "period15": int(data.get("period15") or 0),
        "month": int(data.get("month") or 0), "runs": int(data.get("runs") or 0),
        "first": day(data.get("first_ts")), "last": day(data.get("last_ts")),
        "week_bars": _share_bars(data.get("weeks") or [], week_label),
        "day_bars": _share_bars(data.get("days") or [], daily_label),
        "has_data": bool(data.get("runs")),
        "generated": datetime.now(store.PK_TZ).strftime("%d %b %Y · %H:%M PKT"),
    }


@app.template_filter("num")
def _fmt_num(value):
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "0"


def _wants_json():
    if request.path.startswith("/api/") or request.path == "/like":
        return True
    accepts = request.accept_mimetypes
    return accepts["application/json"] > accepts["text/html"]


@app.before_request
def _bootstrap_once():
    """Start background workers (tokens + scheduler) on first request."""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAPPED:
            return
        store.init()
        _BOOTSTRAPPED = True
    start_token_worker()
    # Preview/staging deployments set DISABLE_SCHEDULER=1 so they can be
    # browsed safely without ever firing scheduled jobs.
    if os.getenv("DISABLE_SCHEDULER") != "1":
        job_engine.start_scheduler()


@app.before_request
def _require_owner():
    """Everything except the login page and its assets needs an owner session."""
    if COOKIE_SECURE_MODE == "auto":
        app.config["SESSION_COOKIE_SECURE"] = request.is_secure
    else:
        app.config["SESSION_COOKIE_SECURE"] = COOKIE_SECURE_MODE in ("1", "true", "yes", "on")
    if request.endpoint in PUBLIC_ENDPOINTS or session.get("owner") is True:
        return None
    if _wants_json():
        return jsonify({"error": "Authentication required"}), 401
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("owner") is True:
        return redirect(url_for("home"))
    error = ""
    status = 200
    if request.method == "POST":
        ip = _client_ip()
        if not _login_allowed(ip):
            error = "Too many failed attempts. Try again in 15 minutes."
            status = 429
        elif not OWNER_PASSWORD:
            error = "Login is not configured on this server."
            status = 503
        else:
            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""
            if hmac.compare_digest(username.encode(), OWNER_USERNAME.encode()) and \
                    hmac.compare_digest(password.encode(), OWNER_PASSWORD.encode()):
                session.clear()
                session["owner"] = True
                session.permanent = True
                with _LOGIN_LOCK:
                    _LOGIN_ATTEMPTS.pop(ip, None)
                return redirect(url_for("home"))
            _record_failed_login(ip)
            error = "Invalid username or password."
            status = 401
    return render_template("login.html", error=error), status


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/player-avatar/<uid>", methods=["GET"])
def player_avatar(uid):
    if not _UID_RE.match(uid) or not PLAYER_AVATAR_URL:
        return Response(status=404)
    try:
        upstream = requests.get(
            PLAYER_AVATAR_URL.format(uid=urllib.parse.quote(uid)), timeout=8,
        )
    except requests.RequestException:
        return Response(status=502)
    content_type = (upstream.headers.get("Content-Type") or "").split(";", 1)[0].lower()
    if not upstream.ok or not content_type.startswith("image/"):
        return Response(status=502)
    resp = Response(upstream.content, content_type=content_type)
    resp.headers["Cache-Control"] = "public, max-age=300"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/share/<uid>", methods=["GET"])
def share_page(uid):
    server = (request.args.get("server") or "").strip().upper()
    if not _UID_RE.match(uid) or (server and server not in VALID_SERVERS):
        return render_template("share.html", error="This share link is invalid. Ask the sender for a new one."), 404
    server = server or None
    try:
        report = store.analytics_uid(uid, server)
    except Exception as exc:
        print(f"⚠️ share report failed for UID {uid}: {exc}")
        return render_template("share.html", error="Player data is temporarily unavailable. Try again in a moment."), 503
    resp = app.make_response(render_template(
        "share.html", data=_share_view(uid, server, report),
        og_image=request.url_root.rstrip("/") + "/pwa/icon-512.png",
    ))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.route("/manifest.webmanifest", methods=["GET"])
def pwa_manifest():
    resp = send_from_directory(PWA_DIR, "manifest.webmanifest", mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/sw.js", methods=["GET"])
def pwa_service_worker():
    resp = send_from_directory(PWA_DIR, "sw.js", mimetype="text/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/pwa/<path:filename>", methods=["GET"])
def pwa_asset(filename):
    resp = send_from_directory(PWA_DIR, filename)
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@app.route("/", methods=["GET"])
def home():
    base_url = request.host_url.rstrip('/')
    if request.accept_mimetypes.best_match(["application/json", "text/html"]) == "text/html":
        return render_template("index.html", base_url=base_url, avatar_url="/player-avatar/{uid}", asset_ver=_asset_version())
    return jsonify({
        "status": "Online",
        "developer": "TSun Studio",
        "message": f"Free Fire Like API ({FF_RELEASE_VERSION})",
        "instructions": {
            "required_parameters": {
                "uid": "Player Target UID (e.g. 123456789)",
                "server_name": "PK, IND, BR, US, SAC, NA, RU, BD"
            },
            "example_url": f"{base_url}/like?uid=123456789&server_name=PK"
        }
    })

KEY_LIMIT = 999
tracker = defaultdict(lambda: [0, time.time()])  

liked_cache = defaultdict(set)

def get_today_midnight_timestamp():
    # PKT midnight (the day resets at 12:00 AM Pakistan time, not UTC).
    now = datetime.now(PK_TZ)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp()

def load_accounts(server_name):
    """Load UID:Password from server-specific file"""
    try:
        if server_name == "IND":
            filename = "account_ind.txt"
        elif server_name in {"BR", "US", "SAC", "NA"}:
            filename = "account_br.txt"
        else:  # PK and others
            filename = "account_pk.txt"
        
        if not os.path.exists(filename):
            print(f"⚠️ {filename} not found, trying account_ind.txt")
            filename = "account_ind.txt"
            if not os.path.exists(filename):
                print(f"❌ No account file found")
                return []
        
        accounts = []
        print(f"📂 Loading from: {filename} for server {server_name}")
        
        with open(filename, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                
                if ':' in line:
                    parts = line.split(':', 1)
                    uid = parts[0].strip()
                    password = parts[1].strip()
                    
                    if uid and password:
                        accounts.append({
                            "uid": uid,
                            "password": password
                        })
        
        print(f"✅ Total {len(accounts)} accounts loaded for {server_name}")
        return accounts
        
    except Exception as e:
        print(f"❌ Error: {e}")
        return []

def load_all_accounts():
    """Load every UID:password from all account files, deduped by UID"""
    accounts = {}
    for filename in ("account_pk.txt", "account_ind.txt", "account_br.txt", "account_bd.txt"):
        if not os.path.exists(filename):
            continue
        try:
            with open(filename, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or ":" not in line:
                        continue
                    uid, password = line.split(":", 1)
                    uid = uid.strip()
                    password = password.strip()
                    if uid and password:
                        accounts.setdefault(uid, {"uid": uid, "password": password})
        except Exception as e:
            print(f"❌ Could not read {filename}: {e}")
    return list(accounts.values())

def _token_expiry(token):
    try:
        payload = jwt.decode(token, options={"verify_signature": False})
        return int(payload["exp"])
    except Exception:
        return int(time.time()) + 24 * 60 * 60

def load_tokens():
    global _TOKENS_LOADED
    with TOKEN_LOCK:
        if _TOKENS_LOADED:
            return
        _TOKENS_LOADED = True
        if not os.path.exists(TOKEN_FILE):
            return
        try:
            with open(TOKEN_FILE, "r") as f:
                data = json.load(f)
        except Exception as e:
            print(f"⚠️ Could not read {TOKEN_FILE}: {e}")
            return
        if not isinstance(data, dict):
            return
        now = int(time.time())
        for uid, entry in data.items():
            if not isinstance(entry, dict):
                continue
            token = entry.get("token")
            expires_at = int(entry.get("expires_at") or 0)
            if token and expires_at > now:
                TOKENS[str(uid)] = {"token": token, "expires_at": expires_at}
        print(f"📂 Loaded {len(TOKENS)} tokens from {TOKEN_FILE}")

def save_tokens():
    with TOKEN_LOCK:
        data = {uid: dict(entry) for uid, entry in TOKENS.items()}
    try:
        with open(TOKEN_FILE + ".tmp", "w") as f:
            json.dump(data, f, indent=2)
        os.replace(TOKEN_FILE + ".tmp", TOKEN_FILE)
    except Exception as e:
        print(f"⚠️ Could not save {TOKEN_FILE}: {e}")

def fetch_token(uid, password):
    """Fetch one JWT from the token API. Returns (token, error)."""
    url = f"{TOKEN_API_URL}?uid={urllib.parse.quote(str(uid))}&password={urllib.parse.quote(password)}"
    try:
        response = requests.get(url, timeout=20)
    except requests.RequestException:
        return None, "network"

    try:
        data = response.json()
    except ValueError:
        data = None

    if isinstance(data, dict):
        token = data.get("jwt_token") or data.get("token")
        if token:
            return token, None
        error = str(data.get("error", "")).lower()
    else:
        error = ""

    if response.status_code == 429 or any(
        marker in error
        for marker in ("rate limit", "ratelimit", "rate-limit", "too many", "throttl", "quota", "limit reached")
    ):
        return None, "rate_limit"
    if response.status_code in (401, 403):
        return None, f"token_api_auth_http_{response.status_code}"
    if "invalid" in error or "incorrect" in error or "wrong password" in error:
        return None, "invalid_credentials"
    if response.status_code != 200:
        return None, f"http_{response.status_code}"
    if data is None:
        return None, "bad_json"
    return None, "no_token"

def _store_token(uid, token):
    with TOKEN_LOCK:
        TOKENS[str(uid)] = {"token": token, "expires_at": _token_expiry(token)}
        TOKEN_RETRY_UIDS.discard(str(uid))

def get_token(uid):
    with TOKEN_LOCK:
        entry = TOKENS.get(str(uid))
    if not entry:
        return None
    if entry["expires_at"] <= int(time.time()) + 60:
        return None
    return entry["token"]

def get_any_token():
    now = int(time.time())
    with TOKEN_LOCK:
        for entry in TOKENS.values():
            if entry["expires_at"] > now + 60:
                return entry["token"]
    return None

def _fetch_batch(accounts, label=""):
    """Fetch tokens for a list of accounts using a small worker pool"""
    updated = 0
    invalid = 0
    retryable = []
    done = 0

    with ThreadPoolExecutor(max_workers=TOKEN_FETCH_WORKERS) as pool:
        futures = []
        for index, account in enumerate(accounts, 1):
            future = pool.submit(fetch_token, str(account["uid"]), account["password"])
            futures.append((future, index, account))
            time.sleep(TOKEN_FETCH_DELAY)

        for future, index, account in futures:
            uid = str(account["uid"])
            try:
                token, error = future.result()
            except Exception:
                token, error = None, "network"
            done += 1
            if token:
                _store_token(uid, token)
                updated += 1
                print(f"✅ [{label}{index}/{len(accounts)}] Token OK: {uid}")
            elif error == "invalid_credentials":
                invalid += 1
                print(f"❌ [{label}{index}/{len(accounts)}] Invalid credentials: {uid}")
            else:
                retryable.append(account)
                print(f"⚠️ [{label}{index}/{len(accounts)}] {error}: {uid}")
            if done % 10 == 0:
                save_tokens()

    save_tokens()
    return updated, invalid, retryable

def refresh_tokens(force=False):
    """Prefetch/refresh JWTs for all accounts, retrying failed ones"""
    load_tokens()
    accounts = load_all_accounts()
    if not accounts:
        print("❌ No accounts found for token refresh")
        return

    now = int(time.time())
    pending = []
    for account in accounts:
        with TOKEN_LOCK:
            cached = TOKENS.get(str(account["uid"]))
        if not force and cached and cached["expires_at"] - now > TOKEN_REFRESH_MARGIN:
            continue
        pending.append(account)

    if not pending:
        print(f"🔑 Token cache up to date ({len(accounts)} accounts)")
        return

    print(f"🔑 Refreshing tokens for {len(pending)}/{len(accounts)} accounts ({TOKEN_FETCH_WORKERS} workers)")
    updated, invalid, retryable = _fetch_batch(pending)

    for round_no, delay in enumerate((5, 15, 30), 1):
        if not retryable:
            break
        batch, retryable = retryable, []
        print(f"🔁 Retry {round_no}: {len(batch)} failed token(s), waiting {delay}s")
        time.sleep(delay)
        batch_updated, batch_invalid, retryable = _fetch_batch(batch, f"retry{round_no}.")
        updated += batch_updated
        invalid += batch_invalid

    with TOKEN_LOCK:
        TOKEN_RETRY_UIDS.update(str(account["uid"]) for account in retryable)

    print(f"🎯 Token refresh done: {updated} updated, {invalid} invalid, {len(retryable)} pending retry")

def retry_pending_tokens():
    """Retry accounts whose token fetch failed for non-credential reasons"""
    with TOKEN_LOCK:
        uids = set(TOKEN_RETRY_UIDS)
    if not uids:
        return

    accounts = {str(account["uid"]): account for account in load_all_accounts()}
    pending = [accounts[uid] for uid in uids if uid in accounts]
    if not pending:
        with TOKEN_LOCK:
            TOKEN_RETRY_UIDS.clear()
        return

    print(f"🔁 Retrying {len(pending)} pending token(s)")
    _updated, _invalid, retryable = _fetch_batch(pending, "pending.")
    with TOKEN_LOCK:
        TOKEN_RETRY_UIDS.clear()
        TOKEN_RETRY_UIDS.update(str(account["uid"]) for account in retryable)

def _tokens_need_refresh():
    now = int(time.time())
    with TOKEN_LOCK:
        if not TOKENS:
            return True
        return any(
            entry["expires_at"] - now <= TOKEN_REFRESH_MARGIN
            for entry in TOKENS.values()
        )

def _token_worker():
    load_tokens()
    try:
        refresh_tokens(force=False)
    except Exception as e:
        print(f"❌ Initial token refresh failed: {e}")
    finally:
        _INITIAL_REFRESH_DONE.set()

    last_full_refresh = time.time()
    while True:
        time.sleep(TOKEN_RETRY_INTERVAL)
        try:
            retry_pending_tokens()
            if _tokens_need_refresh():
                refresh_tokens(force=False)
            if time.time() - last_full_refresh >= TOKEN_REFRESH_INTERVAL:
                refresh_tokens(force=True)
                last_full_refresh = time.time()
        except Exception as e:
            print(f"❌ Token worker error: {e}")

def start_token_worker():
    global _WORKER_STARTED
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return
        _WORKER_STARTED = True
    threading.Thread(target=_token_worker, daemon=True).start()

def encrypt_message(plaintext):
    cipher = AES.new(FF_AES_KEY, AES.MODE_CBC, FF_AES_IV)
    padded_message = pad(plaintext, AES.block_size)
    return binascii.hexlify(cipher.encrypt(padded_message)).decode('utf-8')

def create_protobuf_message(user_id, region):
    message = like_pb2.like()
    message.uid = int(user_id)
    message.region = region
    return message.SerializeToString()

async def send_like(session, encrypted_uid, token, url):
    """Send like with proper timeout (OB56)"""
    try:
        edata = bytes.fromhex(encrypted_uid)
        headers = {
            'User-Agent': "Dalvik/2.1.0 (Linux; U; Android 9; ASUS_Z01QD Build/PI)",
            'Authorization': f"Bearer {token}",
            'Content-Type': "application/x-www-form-urlencoded",
            'X-GA': "v1 1",
            'ReleaseVersion': FF_RELEASE_VERSION
        }
        
        async with session.post(url, data=edata, headers=headers, timeout=aiohttp.ClientTimeout(total=12)) as response:
            return response.status
    except Exception:
        return 500

async def process_account(session, target_uid, encrypted_uid, account, url, semaphore, server_name):
    """Process single account safely without jamming"""
    async with semaphore:
        token = get_token(account['uid'])
        if not token:
            print(f"❌ [No Token] UID: {account['uid']}")
            return 401, account['uid']
        
        await asyncio.sleep(random.uniform(0.05, 0.12))
        
        status = await send_like(session, encrypted_uid, token, url)
        
        if status == 200:
            liked_cache[target_uid].add(account['uid'])
            print(f"💚 [Liked Success] By: {account['uid']}")
            return 200, account['uid']
        else:
            print(f"⚠️ [Garena Error {status}] UID: {account['uid']}")
            return status, account['uid']

async def send_all_likes(target_uid, server_name, url):
    """Send likes from all accounts using connection pool"""
    region = server_name
    protobuf_message = create_protobuf_message(target_uid, region)
    encrypted_uid = encrypt_message(protobuf_message)
    
    accounts = load_accounts(server_name)
    if not accounts: 
        return {'success': 0, 'failed': 0, 'total': 0, 'already_liked': 0}
    
    already_liked = liked_cache.get(target_uid, set())
    fresh_accounts = [acc for acc in accounts if acc['uid'] not in already_liked]
    
    print(f"📊 Total accounts: {len(accounts)}")
    print(f"✅ Fresh accounts: {len(fresh_accounts)}")
    print(f"⏭️  Already liked: {len(already_liked)}")
    
    if not fresh_accounts:
        return {
            'success': 0, 
            'failed': 0, 
            'total': len(accounts),
            'already_liked': len(already_liked),
            'fresh_used': 0
        }
    
    semaphore = asyncio.Semaphore(10)
    
    connector = aiohttp.TCPConnector(limit=60)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = []
        for acc in fresh_accounts[:2000]:
            tasks.append(process_account(session, target_uid, encrypted_uid, acc, url, semaphore, server_name))
        
        results = await asyncio.gather(*tasks, return_exceptions=True)
    
    successful = 0
    failed = 0
    for r in results:
        if isinstance(r, tuple):
            status, uid = r
            if status == 200:
                successful += 1
            else:
                failed += 1
    
    print(f"🎯 Final Result -> Success: {successful} | Failed: {failed}")
    return {
        'success': successful,
        'failed': failed,
        'total': len(accounts),
        'already_liked': len(already_liked),
        'fresh_used': len(fresh_accounts[:2000])
    }

def enc(uid):
    message = uid_generator_pb2.uid_generator()
    message.krishna_ = int(uid)
    message.teamXdarks = 1
    return encrypt_message(message.SerializeToString())

def decode_protobuf(binary):
    try:
        items = like_count_pb2.Info()
        items.ParseFromString(binary)
        return items
    except Exception:
        return None

def get_player_info(encrypted_uid, server_name, token):
    """Get player info with proper URL for each server (OB56)"""
    url = _ff_base(server_name) + "/GetPlayerPersonalShow"

    edata = bytes.fromhex(encrypted_uid)
    headers = {
        'User-Agent': "Dalvik/2.1.0 (Linux; U; Android 9; ASUS_Z01QD Build/PI)",
        'Authorization': f"Bearer {token}",
        'Content-Type': "application/x-www-form-urlencoded",
        'X-GA': "v1 1",
        'ReleaseVersion': FF_RELEASE_VERSION
    }

    try:
        response = requests.post(url, data=edata, headers=headers, timeout=10)
        if response.status_code != 200:
            print(f"⚠️ GetPlayerPersonalShow HTTP {response.status_code} "
                  f"({len(response.content)} bytes) for server {server_name}")
            return None
        return decode_protobuf(response.content)
    except Exception as exc:
        print(f"⚠️ GetPlayerPersonalShow failed for server {server_name}: "
              f"{type(exc).__name__}")
        return None

def like_url_for(server_name):
    return _ff_base(server_name) + "/LikeProfile"


async def _request_external_likes(uid, server_name):
    if not LIKE_API_KEY or not LIKE_API_CLIENT_ID:
        return None, "external like API is not configured"
    headers = {
        "X-API-KEY": LIKE_API_KEY,
        "X-CLIENT-ID": LIKE_API_CLIENT_ID,
        "X-REQUEST-TYPE": LIKE_API_REQUEST_TYPE,
        "User-Agent": LIKE_API_USER_AGENT,
    }
    timeout = aiohttp.ClientTimeout(total=LIKE_API_TIMEOUT)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                LIKE_API_URL,
                params={"uid": str(uid), "region": str(server_name)},
                headers=headers,
            ) as response:
                if response.status != 200:
                    return None, f"external API returned HTTP {response.status}"
                try:
                    payload = await response.json(content_type=None)
                except Exception:
                    return None, "external API returned invalid JSON"
    except asyncio.TimeoutError:
        return None, "external API timed out"
    except aiohttp.ClientError as exc:
        return None, f"external API network error: {type(exc).__name__}"
    return _parse_external_likes(payload)


def _parse_external_likes(payload):
    if not isinstance(payload, dict):
        return None, "external API returned invalid payload"
    try:
        status = int(payload.get("status") or 0)
    except (TypeError, ValueError):
        status = 0
    if status != 1:
        message = str(payload.get("message") or "external API did not accept the request")
        return None, message[:200]
    likes = payload.get("likes")
    if not isinstance(likes, dict):
        return None, "external API response has no likes"
    try:
        added = int(likes.get("added_by_api") or 0)
        before = int(likes.get("before") or 0)
        after = int(likes.get("after") if likes.get("after") is not None else before + added)
    except (TypeError, ValueError):
        return None, "external API returned invalid like counts"
    if added < 0:
        return None, "external API returned invalid like counts"
    player = payload.get("player") if isinstance(payload.get("player"), dict) else {}
    return {
        "added": added,
        "before": before,
        "after": after,
        "message": str(payload.get("message") or "")[:200],
        "player": {
            "uid": str(player.get("uid") or "") or None,
            "region": str(player.get("region") or "").upper() or None,
            "nickname": str(player.get("nickname") or "") or None,
        },
    }, None


def fetch_external_likes(uid, server_name):
    try:
        return asyncio.run(_request_external_likes(uid, server_name))
    except Exception as exc:
        return None, f"external API error: {exc}"


def _like_detail(external, external_error, local_given, local_state, total):
    external_part = f"external={external['added']}" if external else "external=error"
    local_part = {
        "used": f"local={int(local_given)}",
        "skipped": "local=skipped",
        "failed": "local=failed",
        "not_needed": "local=not_needed",
    }.get(local_state, "local=not_needed")
    detail = f"{external_part} {local_part} total={int(total)}"
    if external_error:
        detail += f" ({str(external_error)[:120]})"
    return detail[:500]


def _like_payload(player_id, player_name, before, after, total, external,
                  external_error, local, detail):
    external_added = int(external.get("added") or 0) if external else 0
    local_given = int(local.get("given") or 0)
    return {
        "LikesGivenByAPI": int(total),
        "LikesGivenByExternalAPI": external_added,
        "LikesGivenByLocalAccounts": local_given,
        "LikesafterCommand": int(after),
        "LikesbeforeCommand": int(before),
        "PlayerNickname": player_name,
        "UID": player_id,
        "status": 1 if total != 0 else 2,
        "developer": "TSun Studio",
        "detail": detail,
        "external_api": {
            "used": external is not None,
            "added": external_added,
            "before": int(external.get("before") or 0) if external else None,
            "after": int(external.get("after") or 0) if external else None,
            "message": external.get("message") if external else None,
            "error": external_error,
            "threshold": LIKE_API_SKIP_THRESHOLD,
            "skipped_local": bool(external and external_added > LIKE_API_SKIP_THRESHOLD),
        },
        "local_accounts": local,
        "likes": {
            "before": int(before),
            "after": int(after),
            "added_by_api": int(total),
            "added_by_external_api": external_added,
            "added_by_local_accounts": local_given,
        },
    }


def _finish_with_external_only(uid, server_name, source, job_id, ip, external,
                               local_state, local_error=None):
    player = external.get("player") or {}
    player_uid = player.get("uid") or uid
    try:
        player_uid = int(player_uid)
    except (TypeError, ValueError):
        pass
    server = player.get("region") or server_name
    player_name = player.get("nickname") or "Unknown player"
    total = int(external.get("added") or 0)
    before = int(external.get("before") or 0)
    after = int(external.get("after") if external.get("after") is not None else before + total)
    local = {"used": False, "given": 0}
    if local_state == "skipped":
        local.update({
            "skipped": True,
            "reason": f"external API added more than {LIKE_API_SKIP_THRESHOLD} likes",
        })
    if local_error:
        local["error"] = local_error
    detail = _like_detail(external, None, 0, local_state, total)
    if local_error:
        detail = (detail + f" ({local_error[:120]})")[:500]
    store.record_history(
        uid=str(player_uid), server=server, player=player_name,
        likes_before=before, likes_after=after, given=total,
        ok=1, source=source, job_id=job_id, ip=ip, detail=detail,
    )
    log_event(
        f"{source} like {player_name} ({player_uid}/{server}): +{total} likes",
        "ok" if total > 0 else "warn",
    )
    return True, _like_payload(
        player_uid, player_name, before, after, total, external, None, local, detail,
    )


def execute_like(uid, server_name, source="manual", job_id=None, ip=None):
    """Full like pipeline shared by the /like route and cron jobs.

    The external service runs first. Our accounts are only used when it adds
    LIKE_API_SKIP_THRESHOLD likes or fewer. Always records an entry in history.
    """
    external, external_error = fetch_external_likes(uid, server_name)
    external_added = int(external.get("added") or 0) if external else 0
    external_error = (str(external_error).strip() if external_error else None)

    if external and external_added > LIKE_API_SKIP_THRESHOLD:
        return _finish_with_external_only(
            uid, server_name, source, job_id, ip, external, "skipped",
        )

    accounts = load_accounts(server_name)
    if not accounts:
        accounts = load_accounts("PK")
    if not accounts:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed",
                f"No accounts found for server {server_name}",
            )
        store.record_history(uid, server_name, ok=0, source=source, job_id=job_id,
                             ip=ip, detail=f"No accounts found for server {server_name}")
        return False, {"error": f"No accounts found for server {server_name}", "status": 0}

    start_token_worker()
    if not _INITIAL_REFRESH_DONE.is_set():
        # Never block a request for the initial prefetch: on cold starts the
        # background worker is still fetching tokens. Wait briefly, then answer
        # quickly so callers can retry instead of hanging for minutes.
        log_event(f"like {uid}/{server_name} initial token prefetch still running")
        ready = _INITIAL_REFRESH_DONE.wait(timeout=10)
        if not ready:
            log_event(f"like {uid}/{server_name} proceeding without initial prefetch", "warn")

    check_token = None
    for account in accounts[:5]:
        check_token = get_token(account['uid'])
        if check_token:
            break
    if not check_token:
        check_token = get_any_token()

    if not check_token:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed",
                "Token cache not ready",
            )
        store.record_history(uid, server_name, ok=0, source=source, job_id=job_id,
                             ip=ip, detail="Token cache not ready")
        return False, {"error": "Token cache not ready - retry in a moment", "status": 0}

    encrypted_uid = enc(uid)

    before = get_player_info(encrypted_uid, server_name, check_token)
    if before is None:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed",
                "Invalid UID or server",
            )
        store.record_history(uid, server_name, ok=0, source=source, job_id=job_id,
                             ip=ip, detail="Invalid UID or server")
        return False, {"error": "Invalid UID or server", "status": 0}

    try:
        before_data = json.loads(MessageToJson(before))
        before_like = int(before_data['AccountInfo'].get('Likes', 0))
    except Exception:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed",
                "Data parsing failed (before)",
            )
        store.record_history(uid, server_name, likes_before=0, ok=0, source=source,
                             job_id=job_id, ip=ip, detail="Data parsing failed (before)")
        return False, {"error": "Data parsing failed", "status": 0}

    result = asyncio.run(send_all_likes(uid, server_name, like_url_for(server_name)))

    after = get_player_info(encrypted_uid, server_name, check_token)
    if after is None:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed",
                "Could not verify likes after command",
            )
        store.record_history(uid, server_name, likes_before=before_like, ok=0, source=source,
                             job_id=job_id, ip=ip, detail="Could not verify likes after command")
        return False, {"error": "Could not verify likes after command", "status": 0}

    try:
        after_data = json.loads(MessageToJson(after))
        after_like = int(after_data['AccountInfo']['Likes'])
        player_id = int(after_data['AccountInfo']['UID'])
        player_name = str(after_data['AccountInfo']['PlayerNickname'])

        local_given = after_like - before_like
        total_given = external_added + local_given
        total_before = int(external.get("before") or 0) if external else before_like
        detail = _like_detail(external, external_error, local_given, "used", total_given)
        local = {
            "used": True,
            "given": local_given,
            "before": before_like,
            "after": after_like,
            "success": int(result.get("success") or 0),
            "failed": int(result.get("failed") or 0),
            "already_liked": int(result.get("already_liked") or 0),
            "fresh_used": int(result.get("fresh_used") or 0),
        }

        store.record_history(
            uid=str(player_id), server=server_name, player=player_name,
            likes_before=total_before, likes_after=after_like, given=total_given,
            ok=1, source=source, job_id=job_id, ip=ip, detail=detail,
        )
        log_event(
            f"{source} like {player_name} ({player_id}/{server_name}): "
            f"+{total_given} ({total_before} → {after_like})",
            "ok" if total_given > 0 else "warn",
        )
        return True, _like_payload(
            player_id, player_name, total_before, after_like, total_given,
            external, external_error, local, detail,
        )
    except Exception as e:
        if external:
            return _finish_with_external_only(
                uid, server_name, source, job_id, ip, external, "failed", str(e),
            )
        store.record_history(uid, server_name, likes_before=before_like, ok=0,
                             source=source, job_id=job_id, ip=ip, detail=f"error: {e}")
        return False, {"error": str(e), "status": 0}


@app.route('/like', methods=['GET'])
def handle_requests():
    # Defense in depth: the global before_request gate already requires an
    # owner session, but /like spends real resources, so it re-checks here.
    # It must never be reachable without authentication.
    if session.get("owner") is not True:
        return jsonify({"error": "Authentication required"}), 401
    uid = request.args.get("uid")
    server_name = request.args.get("server_name", "").upper()
    client_ip = request.remote_addr

    if not uid or not server_name:
        return jsonify({"error": "UID and server_name are required"}), 400

    if server_name not in VALID_SERVERS:
        return jsonify({"error": f"Invalid server. Use: {VALID_SERVERS}"}), 400

    today_midnight = get_today_midnight_timestamp()
    count, last_reset = tracker[client_ip]

    if last_reset < today_midnight:
        tracker[client_ip] = [0, time.time()]
        count = 0

    if count >= KEY_LIMIT:
        return jsonify({"error": "Daily limit reached", "remains": f"(0/{KEY_LIMIT})"}), 429

    ok, data = execute_like(uid, server_name, source="manual", ip=client_ip)

    if ok:
        if (data.get("LikesGivenByAPI") or 0) > 0:
            tracker[client_ip][0] += 1
            count += 1
        remains = KEY_LIMIT - count
        data["remains"] = f"({remains}/{KEY_LIMIT})"
        return jsonify(data)

    # pipeline errors carry status 0 and were answered with HTTP 200 originally
    code = 200 if data.get("status") == 0 else 500
    return jsonify(data), code


@app.route('/reset-cache', methods=['GET'])
def reset_cache():
    if session.get("owner") is not True:
        return jsonify({"error": "Authentication required"}), 401
    liked_cache.clear()
    log_event("like cache cleared via /reset-cache", "warn")
    return jsonify({"message": "Cache cleared", "credit": "TSun Studio"})

# ==================================================================
# Controller API (used by the dashboard frontend)
# ==================================================================

api = Blueprint("api", __name__, url_prefix="/api")

_REFRESH_BUSY = False
_REFRESH_BUSY_LOCK = threading.Lock()
_DAILY_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")
_UID_RE = re.compile(r"^\d{5,15}$")
# The configured player identity (Banner) provider only resolves
# 8-12 digit UIDs. Likes and jobs keep the broader 5-15 digit range.
_PLAYER_UID_RE = re.compile(r"^\d{8,12}$")


def _player_uid_error(uid):
    """Error message if a player-identity lookup cannot resolve this
    UID, else None. Only applies when the identity provider is
    configured; without one the fallback record is all there is."""
    if PLAYER_API_URL and not _PLAYER_UID_RE.match(str(uid).strip()):
        return ("Player lookup only supports 8-12 digit UIDs (the "
                "identity provider cannot resolve this UID). Likes and "
                "jobs still accept 5-15 digit UIDs.")
    return None


def _should_auto_name(fields, data):
    """Whether a job PATCH should auto-name from the new UID's player
    name. Dashboard behavior is unchanged (auto-name on UID change);
    API clients with patch semantics pass preserve_name=true to keep
    an existing custom label on a target-only update."""
    if "uid" not in fields or fields.get("name"):
        return False
    return not (isinstance(data, dict) and data.get("preserve_name"))


def count_accounts(filename):
    if not os.path.exists(filename):
        return 0
    total = 0
    try:
        with open(filename, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and ":" in line:
                    total += 1
    except Exception:
        return 0
    return total


def token_health():
    now = int(time.time())
    with TOKEN_LOCK:
        entries = list(TOKENS.values())
    return {
        "cached": len(entries),
        "valid": sum(1 for e in entries if e["expires_at"] > now + 60),
        "expiring_soon": sum(1 for e in entries if now + 60 < e["expires_at"] <= now + 3600),
        "expired": sum(1 for e in entries if e["expires_at"] <= now + 60),
    }


@api.route("/status")
def api_status():
    now = int(time.time())
    likes_today_midnight = get_today_midnight_timestamp()
    with TOKEN_LOCK:
        token_files = len(TOKENS)
    accounts_total = sum(count_accounts(g["file"]) for g in SERVER_GROUPS)
    stats = store.history_stats()
    jstats = store.job_stats()
    return jsonify({
        "version": APP_VERSION,
        "uptime_s": round(time.time() - START_TIME, 1),
        "server_time": now,
        "daily_limit": KEY_LIMIT,
        "worker": {
            "started": _WORKER_STARTED,
            "initial_refresh_done": _INITIAL_REFRESH_DONE.is_set(),
            "refresh_busy": _REFRESH_BUSY,
        },
        "scheduler": {
            "started": job_engine._STARTED,
            "running_jobs": job_engine.running_ids(),
        },
        "tokens": token_health(),
        "accounts": {"total": accounts_total, "files": len(SERVER_GROUPS)},
        "liked_cache": {
            "players": len(liked_cache),
            "marks": sum(len(v) for v in liked_cache.values()),
        },
        "quota_trackers": len(tracker),
        "likes": {
            "today": stats["today_likes"],
            "total": stats["total_likes"],
            "today_runs": stats["today_runs"],
            "total_runs": stats["total"],
        },
        "jobs": jstats,
        "midnight_ts": likes_today_midnight,
    })


@api.route("/stats")
def api_stats():
    stats = store.history_stats()
    if stats.get("last"):
        stats["last"] = dict(stats["last"])
    stats["jobs"] = store.job_stats()
    return jsonify(stats)


@api.route("/analytics")
def api_analytics():
    return jsonify({
        "overview": store.analytics_overview(),
        "periods": store.analytics_periods(),
    })


@api.route("/analytics/period")
def api_analytics_period():
    kind = (request.args.get("kind") or "month").strip().lower()
    key = (request.args.get("key") or "").strip()
    if kind not in ("week", "month"):
        return jsonify({"error": "kind must be week or month"}), 400
    if not key:
        return jsonify({"error": "key is required"}), 400
    try:
        data = store.analytics_period(kind, key)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(data)


@api.route("/share", methods=["POST"])
def api_share():
    payload = request.get_json(silent=True) or {}
    uid = str(payload.get("uid") or "").strip()
    server = str(payload.get("server") or "").strip().upper()
    if not _UID_RE.match(uid):
        return jsonify({"error": "A valid UID is required"}), 400
    if server and server not in VALID_SERVERS:
        return jsonify({"error": "Unknown server"}), 400
    suffix = f"?server={urllib.parse.quote(server)}" if server else ""
    return jsonify({
        "url": url_for("share_page", uid=uid, _external=True) + suffix,
        "path": url_for("share_page", uid=uid) + suffix,
        "uid": uid,
        "server": server or None,
    })


@api.route("/analytics/uid")
def api_analytics_uid():
    uid = (request.args.get("uid") or "").strip()
    server = (request.args.get("server") or "").strip().upper()
    if not _UID_RE.match(uid):
        return jsonify({"error": "A valid UID is required"}), 400
    return jsonify(store.analytics_uid(uid, server or None))


@api.route("/history")
def api_history():
    try:
        limit = min(max(int(request.args.get("limit", 25)), 1), 200)
        offset = max(int(request.args.get("offset", 0)), 0)
    except ValueError:
        return jsonify({"error": "limit/offset must be integers"}), 400
    rows, total = store.query_history(
        limit=limit, offset=offset,
        q=request.args.get("q", "").strip(),
        server=request.args.get("server", "").strip().upper(),
        source=request.args.get("source", "").strip(),
        days=request.args.get("days", 0, type=int) or 0,
    )
    return jsonify({"rows": rows, "total": total, "limit": limit, "offset": offset})


@api.route("/history", methods=["DELETE"])
def api_history_delete():
    history_id = request.args.get("id", type=int)
    if history_id:
        store.delete_history(history_id)
        log_event(f"history entry #{history_id} deleted", "warn")
        return jsonify({"message": f"Deleted entry {history_id}"})
    if request.args.get("all") in ("1", "true", "yes"):
        store.delete_history()
        log_event("history wiped", "warn")
        return jsonify({"message": "History cleared"})
    return jsonify({"error": "Pass ?id=<n> or ?all=1"}), 400


@api.route("/history/export")
def api_history_export():
    rows, _total = store.query_history(limit=100000, offset=0)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "time", "uid", "player", "server", "given",
                     "before", "after", "ok", "source", "job_id", "ip", "detail"])
    for r in rows:
        writer.writerow([
            r["id"],
            datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
            r["uid"], r["player"] or "", r["server"], r["given"],
            r["likes_before"], r["likes_after"], r["ok"], r["source"],
            r["job_id"] or "", r["ip"] or "", r["detail"] or "",
        ])
    out = buf.getvalue().encode("utf-8")
    return app.response_class(
        out,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=likes-history.csv"},
    )


@api.route("/jobs")
def api_jobs():
    running = set(job_engine.running_ids())
    jobs_list = []
    for job in store.list_jobs():
        job["running"] = job["id"] in running
        jobs_list.append(job)
    identities = _players_info([job["uid"] for job in jobs_list])
    for job in jobs_list:
        info = identities.get(str(job["uid"])) or {}
        job["avatar"] = info.get("avatar") or PLAYER_AVATAR_URL.format(uid=job["uid"])
        job["player"] = info.get("name") or job.get("name") or f"UID {job['uid']}"
    return jsonify({"jobs": jobs_list, "running": sorted(running),
                    "run_all": job_engine.run_all_active(),
                    "stats": store.job_stats()})


@api.route("/player/<uid>")
def api_player(uid):
    if not _UID_RE.match(uid):
        return jsonify({"error": "uid must be 5-15 digits"}), 400
    error = _player_uid_error(uid)
    if error:
        # Do not return a fallback record as if the lookup succeeded.
        return jsonify({"error": error}), 400
    return jsonify(_player_info(uid))


@api.route("/players")
def api_players():
    uids = [u.strip() for u in request.args.get("uids", "").split(",") if u.strip()][:60]
    if any(not _UID_RE.match(u) for u in uids):
        return jsonify({"error": "uids must be 5-15 digits"}), 400
    return jsonify({"players": _players_info(uids)})


def _validate_job_payload(data, partial=False):
    """Returns (fields, error_response)."""
    fields = {}
    if "uid" in data or not partial:
        uid = str(data.get("uid", "")).strip()
        if not _UID_RE.match(uid):
            return None, (jsonify({"error": "uid must be 5-15 digits"}), 400)
        fields["uid"] = uid
    if "server" in data or not partial:
        server = str(data.get("server", "")).strip().upper()
        if server not in VALID_SERVERS:
            return None, (jsonify({"error": f"server must be one of {VALID_SERVERS}"}), 400)
        fields["server"] = server
    if "name" in data:
        fields["name"] = str(data.get("name") or "").strip()[:60]
    if "kind" in data or not partial:
        kind = str(data.get("kind", "interval"))
        if kind not in ("interval", "daily"):
            return None, (jsonify({"error": "kind must be interval or daily"}), 400)
        fields["kind"] = kind
    if "interval_minutes" in data or not partial:
        try:
            interval = int(data.get("interval_minutes", 60))
        except (TypeError, ValueError):
            return None, (jsonify({"error": "interval_minutes must be an integer"}), 400)
        if interval < 1 or interval > 4320:
            return None, (jsonify({"error": "interval_minutes must be 1-4320"}), 400)
        fields["interval_minutes"] = interval
    if "daily_time" in data or not partial:
        daily = str(data.get("daily_time", "09:00")).strip()
        if not _DAILY_TIME_RE.match(daily):
            return None, (jsonify({"error": "daily_time must be HH:MM or HH:MM:SS (24h)"}), 400)
        fields["daily_time"] = daily
    if "max_runs" in data:
        try:
            max_runs = int(data.get("max_runs") or 0)
        except (TypeError, ValueError):
            return None, (jsonify({"error": "max_runs must be an integer"}), 400)
        if max_runs < 0 or max_runs > 10000:
            return None, (jsonify({"error": "max_runs must be 0-10000 (0 = unlimited)"}), 400)
        fields["max_runs"] = max_runs
    if "target_likes" in data:
        try:
            target_likes = int(data.get("target_likes") or 0)
        except (TypeError, ValueError):
            return None, (jsonify({"error": "target_likes must be an integer"}), 400)
        if target_likes < 0 or target_likes > 100000000:
            return None, (jsonify({"error": "target_likes must be 0-100000000 (0 = unlimited)"}), 400)
        fields["target_likes"] = target_likes
    if "expires_at" in data:
        raw = data.get("expires_at")
        if raw in (None, ""):
            fields["expires_at"] = None
        else:
            try:
                day = datetime.strptime(str(raw).strip(), "%Y-%m-%d")
            except ValueError:
                return None, (jsonify({"error": "expires_at must be a date (YYYY-MM-DD)"}), 400)
            fields["expires_at"] = day.replace(
                hour=23, minute=59, second=59, tzinfo=store.PK_TZ).timestamp()
    if "enabled" in data:
        fields["enabled"] = 1 if data.get("enabled") else 0
    if "note" in data:
        fields["note"] = str(data.get("note") or "")[:200]
    return fields, None


@api.route("/jobs", methods=["POST"])
def api_jobs_create():
    data = request.get_json(silent=True) or {}
    fields, err = _validate_job_payload(data, partial=False)
    if err:
        return err
    if not fields.get("name"):
        fields["name"] = _player_info(fields["uid"]).get("name") or f"UID {fields['uid']}"
    job = store.create_job(**fields)
    job_engine.log_event(f"job #{job['id']} '{job['name']}' created for {job['uid']}/{job['server']}", "ok")
    return jsonify({"job": job}), 201


@api.route("/jobs/<int:job_id>", methods=["PATCH"])
def api_jobs_update(job_id):
    if not store.get_job(job_id):
        return jsonify({"error": "job not found"}), 404
    data = request.get_json(silent=True) or {}
    fields, err = _validate_job_payload(data, partial=True)
    if err:
        return err
    if _should_auto_name(fields, data):
        fields["name"] = _player_info(fields["uid"]).get("name") or f"UID {fields['uid']}"
    job = store.update_job(job_id, **fields)
    job_engine.log_event(f"job #{job_id} updated", "ok")
    return jsonify({"job": job})


@api.route("/jobs/<int:job_id>", methods=["DELETE"])
def api_jobs_delete(job_id):
    if not store.get_job(job_id):
        return jsonify({"error": "job not found"}), 404
    store.delete_job(job_id)
    job_engine.log_event(f"job #{job_id} deleted", "warn")
    return jsonify({"message": f"job {job_id} deleted"})


@api.route("/jobs/run-all", methods=["POST"])
def api_jobs_run_all():
    started, skipped, error = job_engine.run_all_jobs_now()
    if error:
        return jsonify({"error": error, "skipped": skipped}), 409
    return jsonify({
        "message": f"run-all started — {len(started)} job(s) queued",
        "started": started,
        "count": len(started),
        "skipped": skipped,
    })


@api.route("/jobs/<int:job_id>/run", methods=["POST"])
def api_jobs_run(job_id):
    started, message = job_engine.run_job_now(job_id)
    if not started:
        return jsonify({"error": message}), 409
    return jsonify({"message": "job started", "job_id": job_id})


@api.route("/jobs/<int:job_id>/logs")
def api_job_logs(job_id):
    if not store.get_job(job_id):
        return jsonify({"error": "job not found"}), 404
    limit = min(max(request.args.get("limit", 25, type=int), 1), 200)
    return jsonify({
        "job": store.get_job(job_id),
        "logs": store.job_logs(job_id, limit),
        "running": job_engine.is_running(job_id),
    })


@api.route("/accounts")
def api_accounts():
    now = int(time.time())
    groups = []
    for g in SERVER_GROUPS:
        uids = []
        if os.path.exists(g["file"]):
            try:
                with open(g["file"], "r") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and ":" in line:
                            uids.append(line.split(":", 1)[0].strip())
            except Exception:
                pass
        with TOKEN_LOCK:
            valid = sum(
                1 for u in uids
                if (entry := TOKENS.get(u)) and entry["expires_at"] > now + 60
            )
        groups.append({
            "file": g["file"],
            "label": g["label"],
            "servers": g["servers"],
            "exists": os.path.exists(g["file"]),
            "accounts": len(uids),
            "tokens_valid": valid,
            "tokens_missing": len(uids) - valid,
        })
    return jsonify({"groups": groups, "tokens": token_health()})


def _run_token_refresh(force):
    global _REFRESH_BUSY
    try:
        log_event(f"manual token refresh started (force={force})")
        refresh_tokens(force=force)
        log_event("manual token refresh finished", "ok")
    except Exception as e:
        log_event(f"manual token refresh failed: {e}", "error")
    finally:
        with _REFRESH_BUSY_LOCK:
            _REFRESH_BUSY = False


@api.route("/tokens/refresh", methods=["POST"])
def api_tokens_refresh():
    global _REFRESH_BUSY
    data = request.get_json(silent=True) or {}
    force = bool(data.get("force"))
    with _REFRESH_BUSY_LOCK:
        if _REFRESH_BUSY:
            return jsonify({"error": "refresh already running"}), 409
        _REFRESH_BUSY = True
    threading.Thread(target=_run_token_refresh, args=(force,), daemon=True).start()
    return jsonify({"message": "token refresh started", "force": force})


@api.route("/logs")
def api_logs():
    limit = min(max(request.args.get("limit", 120, type=int), 1), 400)
    return jsonify({"logs": store.recent_logs(limit)})


@api.route("/clear-cache", methods=["POST"])
def api_clear_cache():
    liked_cache.clear()
    log_event("like cache cleared from dashboard", "warn")
    return jsonify({"message": "Like cache cleared"})


@api.route("/reset-quotas", methods=["POST"])
def api_reset_quotas():
    tracker.clear()
    log_event("IP quota trackers reset from dashboard", "warn")
    return jsonify({"message": "Quota trackers reset"})


app.register_blueprint(api)


if __name__ == '__main__':
    port = int(os.environ.get("SERVER_PORT", os.environ.get("PORT", 2061)))
    store.init()
    print(f"🚀 Server started by TSun Studio V{APP_VERSION} on port {port}")
    start_token_worker()
    if os.getenv("DISABLE_SCHEDULER") != "1":
        job_engine.start_scheduler()
    app.run(host='0.0.0.0', port=port, debug=False)