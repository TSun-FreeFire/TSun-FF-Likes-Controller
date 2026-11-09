import os
import re
import threading
import time
from datetime import datetime, timedelta

import psycopg2
from psycopg2.extensions import parse_dsn
from psycopg2.extras import Json, RealDictCursor
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

_LOCK = threading.RLock()
_CONN = None
_DAILY_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")


def init():
    global _CONN
    with _LOCK:
        if _CONN is not None and not _CONN.closed:
            return
        dsn = os.getenv("SUPABASE_DB_URL", "").strip()
        if not dsn:
            raise RuntimeError("SUPABASE_DB_URL is required; configure the Supabase database connection.")
        options = parse_dsn(dsn)
        if options.get("user", "").split(".", 1)[0] != "tsun_controller_app":
            raise RuntimeError("SUPABASE_DB_URL must use the restricted tsun_controller_app role.")
        sslmode = options.get("sslmode", "require")
        if sslmode not in ("require", "verify-ca", "verify-full"):
            raise RuntimeError("SUPABASE_DB_URL must use SSL: require, verify-ca or verify-full.")
        _CONN = psycopg2.connect(
            dsn, sslmode=sslmode, connect_timeout=10, application_name="tsun-controller",
        )


def query(sql, args=(), fetch=None):
    with _LOCK:
        init()
        with _CONN:
            with _CONN.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SET LOCAL statement_timeout = '15s'")
                cur.execute(sql, args)
                if fetch == "all":
                    return [dict(row) for row in cur.fetchall()]
                if fetch == "one":
                    row = cur.fetchone()
                    return dict(row) if row is not None else None
                return cur.rowcount


def record_history(uid, server, player=None, likes_before=0, likes_after=0,
                   given=0, ok=0, source="manual", job_id=None, ip=None, detail=None):
    try:
        query(
            """INSERT INTO tsun_controller.history
               (ts, uid, server, player, likes_before, likes_after, given, ok, source, job_id, ip, detail)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (time.time(), str(uid), str(server), player, int(likes_before or 0),
             int(likes_after or 0), int(given or 0), 1 if ok else 0, source,
             job_id, ip, detail),
        )
    except Exception as exc:
        print(f"record_history failed: {exc}")


def query_history(limit=25, offset=0, q="", server="", source="", days=0):
    where, args = [], []
    if q:
        where.append("(uid ILIKE %s OR COALESCE(player, '') ILIKE %s)")
        args += [f"%{q}%", f"%{q}%"]
    if server:
        where.append("server = %s")
        args.append(server)
    if source:
        where.append("source = %s")
        args.append(source)
    if days and days > 0:
        where.append("ts >= %s")
        args.append(time.time() - days * 86400)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    result = query(
        f"""WITH filtered AS (
                SELECT * FROM tsun_controller.history{clause}
            ), page AS (
                SELECT * FROM filtered ORDER BY ts DESC, id DESC LIMIT %s OFFSET %s
            )
            SELECT (SELECT COUNT(*) FROM filtered) AS total,
                   COALESCE((SELECT jsonb_agg(to_jsonb(page) ORDER BY ts DESC, id DESC) FROM page),
                            '[]'::jsonb) AS rows""",
        args + [int(limit), int(offset)], fetch="one",
    )
    return result["rows"], result["total"]


def delete_history(history_id=None):
    if history_id:
        query("DELETE FROM tsun_controller.history WHERE id = %s", (history_id,))
    else:
        query("DELETE FROM tsun_controller.history")


def history_stats():
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    week_ago = time.time() - 7 * 86400
    first_day = datetime.fromtimestamp(week_ago).replace(hour=0, minute=0, second=0, microsecond=0)
    windows = []
    day = first_day
    while day <= midnight:
        following = day + timedelta(days=1)
        windows.append({"day": day.strftime("%Y-%m-%d"), "start_ts": day.timestamp(),
                        "end_ts": following.timestamp()})
        day = following
    # Explicit local-midnight windows preserve server dates across DST and database time zones.
    result = query(
        """WITH period AS (
                SELECT %s::double precision AS midnight, %s::double precision AS week_ago
            ), days AS (
                SELECT * FROM jsonb_to_recordset(%s::jsonb)
                AS d(day text, start_ts double precision, end_ts double precision)
            ), totals AS (
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1), 0) AS total_likes,
                       COUNT(*) FILTER (WHERE ts >= period.midnight) AS today_runs,
                       COALESCE(SUM(given) FILTER (WHERE ts >= period.midnight AND ok = 1), 0) AS today_likes,
                       COUNT(*) FILTER (WHERE ok = 1) AS success_runs,
                       COUNT(*) FILTER (WHERE ok = 0) AS failed_runs
                FROM tsun_controller.history CROSS JOIN period
            ), servers AS (
                SELECT server, COUNT(*) AS runs, COALESCE(SUM(given), 0) AS likes,
                       COUNT(*) FILTER (WHERE ok = 1) AS ok_runs
                FROM tsun_controller.history GROUP BY server
            ), daily AS (
                SELECT days.day, COUNT(*) AS runs, COALESCE(SUM(h.given), 0) AS likes
                FROM days JOIN tsun_controller.history h
                    ON h.ts >= days.start_ts AND h.ts < days.end_ts
                CROSS JOIN period WHERE h.ts >= period.week_ago GROUP BY days.day
            ), players AS (
                SELECT uid, server,
                       COALESCE((array_agg(player ORDER BY ts DESC, id DESC))[1], '?') AS player,
                       COUNT(*) AS runs, COALESCE(SUM(given), 0) AS likes
                FROM tsun_controller.history GROUP BY uid, server
                ORDER BY likes DESC, uid, server LIMIT 5
            )
            SELECT jsonb_build_object(
                'total', totals.total, 'total_likes', totals.total_likes,
                'today_runs', totals.today_runs, 'today_likes', totals.today_likes,
                'success_runs', totals.success_runs, 'failed_runs', totals.failed_runs,
                'by_server', COALESCE((SELECT jsonb_agg(to_jsonb(servers) ORDER BY likes DESC, server)
                                      FROM servers), '[]'::jsonb),
                'daily', COALESCE((SELECT jsonb_agg(to_jsonb(daily) ORDER BY day)
                                  FROM daily), '[]'::jsonb),
                'top_players', COALESCE((SELECT jsonb_agg(to_jsonb(players) ORDER BY likes DESC, uid, server)
                                        FROM players), '[]'::jsonb),
                'last', (SELECT to_jsonb(h) FROM tsun_controller.history h
                         ORDER BY ts DESC, id DESC LIMIT 1)
            ) AS stats FROM totals""",
        (midnight.timestamp(), week_ago, Json(windows)), fetch="one",
    )
    return result["stats"]


def compute_next_run(kind, interval_minutes, daily_time, from_ts=None):
    base = time.time() if from_ts is None else from_ts
    if kind == "daily":
        match = _DAILY_RE.match(str(daily_time or "09:00").strip())
        hour = int(match.group(1)) if match else 9
        minute = int(match.group(2)) if match else 0
        second = int(match.group(3) or 0) if match else 0
        now = datetime.now()
        candidate = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if candidate.timestamp() <= base + 30:
            candidate += timedelta(days=1)
        return candidate.timestamp()
    minutes = max(1, int(interval_minutes or 60))
    return base + minutes * 60


def create_job(uid, server, name="", kind="interval", interval_minutes=60,
               daily_time="09:00", max_runs=0, enabled=1, note=""):
    next_run = compute_next_run(kind, interval_minutes, daily_time) if enabled else None
    return query(
        """INSERT INTO tsun_controller.jobs
           (name, uid, server, kind, interval_minutes, daily_time, max_runs, enabled,
            created_at, next_run, note)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (name or f"Job {uid}", str(uid), str(server), kind, int(interval_minutes),
         daily_time, int(max_runs), 1 if enabled else 0, time.time(), next_run, note),
        fetch="one",
    )


def get_job(job_id):
    return query("SELECT * FROM tsun_controller.jobs WHERE id = %s", (job_id,), fetch="one")


def list_jobs():
    return query(
        "SELECT * FROM tsun_controller.jobs ORDER BY enabled DESC, next_run ASC NULLS FIRST, id",
        fetch="all",
    )


def update_job(job_id, **fields):
    allowed = {"name", "uid", "server", "kind", "interval_minutes", "daily_time",
               "max_runs", "enabled", "note"}
    fields = {key: value for key, value in fields.items() if key in allowed}
    if not fields:
        return get_job(job_id)
    sets, args = [], []
    for key, value in fields.items():
        sets.append(f"{key} = %s")
        args.append(value)
    if {"kind", "interval_minutes", "daily_time", "enabled"} & fields.keys():
        job = get_job(job_id) or {}
        kind = fields.get("kind", job.get("kind", "interval"))
        interval = fields.get("interval_minutes", job.get("interval_minutes", 60))
        daily = fields.get("daily_time", job.get("daily_time", "09:00"))
        enabled = fields.get("enabled", job.get("enabled", 1))
        sets.append("next_run = %s")
        args.append(compute_next_run(kind, interval, daily) if enabled else None)
    args.append(job_id)
    return query(
        f"UPDATE tsun_controller.jobs SET {', '.join(sets)} WHERE id = %s RETURNING *",
        args, fetch="one",
    )


def delete_job(job_id):
    query(
        """WITH deleted_logs AS (
               DELETE FROM tsun_controller.job_logs WHERE job_id = %s
           ) DELETE FROM tsun_controller.jobs WHERE id = %s""",
        (job_id, job_id),
    )


def due_jobs(now_ts=None):
    now_ts = time.time() if now_ts is None else now_ts
    return query(
        """SELECT * FROM tsun_controller.jobs
           WHERE enabled = 1 AND next_run IS NOT NULL AND next_run <= %s
           ORDER BY next_run, id""",
        (now_ts,), fetch="all",
    )


def mark_job_started(job_id):
    job = get_job(job_id)
    if not job:
        return None
    next_run = compute_next_run(job["kind"], job["interval_minutes"], job["daily_time"])
    query("UPDATE tsun_controller.jobs SET last_run = %s, next_run = %s WHERE id = %s",
          (time.time(), next_run, job_id))
    return next_run


def mark_job_finished(job_id, ok, given, auto_disabled=False):
    sets, args = [], []
    if auto_disabled:
        sets += ["enabled = 0", "next_run = NULL"]
    sets.append("last_ok = %s")
    args.append(1 if ok else 0)
    sets.append("last_given = %s")
    args.append(int(given or 0))
    args.append(job_id)
    query(f"UPDATE tsun_controller.jobs SET {', '.join(sets)} WHERE id = %s", args)


def bump_job_runs(job_id):
    query("UPDATE tsun_controller.jobs SET runs_done = runs_done + 1 WHERE id = %s", (job_id,))


def add_job_log(job_id, ok, given, duration_s, detail):
    query(
        """INSERT INTO tsun_controller.job_logs (job_id, ts, ok, given, duration_s, detail)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (job_id, time.time(), 1 if ok else 0, int(given or 0), round(float(duration_s or 0), 2),
         str(detail or "")[:500]),
    )


def job_logs(job_id, limit=25):
    return query(
        """SELECT * FROM tsun_controller.job_logs WHERE job_id = %s
           ORDER BY ts DESC, id DESC LIMIT %s""",
        (job_id, int(limit)), fetch="all",
    )


def job_stats():
    return query(
        """SELECT COUNT(*) AS total,
                  COUNT(*) FILTER (WHERE enabled = 1) AS active,
                  COALESCE(SUM(runs_done), 0) AS runs,
                  COALESCE(SUM(last_given), 0) AS given
           FROM tsun_controller.jobs""", fetch="one",
    )


def record_event(msg, level="info", src="app"):
    try:
        query("INSERT INTO tsun_controller.events (ts, level, msg, src) VALUES (%s, %s, %s, %s)",
              (time.time(), str(level), str(msg), str(src)))
    except Exception as exc:
        print(f"record_event failed: {exc}")


def recent_logs(limit=120):
    return query(
        "SELECT ts, level, msg, src FROM tsun_controller.events ORDER BY ts DESC, id DESC LIMIT %s",
        (int(limit),), fetch="all",
    )
