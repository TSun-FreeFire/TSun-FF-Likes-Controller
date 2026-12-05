import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import psycopg2
from psycopg2.extensions import parse_dsn
from psycopg2.extras import Json, RealDictCursor
from dotenv import load_dotenv

try:
    from zoneinfo import ZoneInfo
    PK_TZ = ZoneInfo("Asia/Karachi")
except Exception:  # Windows without tzdata; Pakistan has a fixed +05:00 offset.
    PK_TZ = timezone(timedelta(hours=5), "PKT")
PK_TZ_NAME = "Asia/Karachi"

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
        with _LOCK:
            _ANALYTICS_UID_CACHE.clear()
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
        # Calendar days in PKT, not a rolling window: 1 = today since
        # 12:00 AM PKT, 7 = today plus the 6 days before it, and so on.
        start = _day_start(datetime.now(PK_TZ).date() - timedelta(days=int(days) - 1))
        where.append("ts >= %s")
        args.append(start.timestamp())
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
    # "Today" is the PKT calendar day (resets 12:00 AM PKT). The server
    # itself runs on UTC, so a naive local midnight was 5 AM PKT.
    midnight = datetime.now(PK_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = midnight - timedelta(days=7)
    week_ago = first_day.timestamp()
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
                       COUNT(*) AS runs, COALESCE(SUM(given), 0) AS likes,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS today_likes
                FROM tsun_controller.history GROUP BY uid, server
                ORDER BY likes DESC, uid, server LIMIT 10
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
        (midnight.timestamp(), week_ago, Json(windows), midnight.timestamp()), fetch="one",
    )
    return result["stats"]


def _day_start(day):
    return datetime(day.year, day.month, day.day, tzinfo=PK_TZ)


def _day_label(day):
    return f"{day.strftime('%b')} {day.day}"


def _range_label(start, end):
    last = end - timedelta(days=1)
    if start.year != last.year:
        return f"{_day_label(start)}, {start.year} – {_day_label(last)}, {last.year}"
    return f"{_day_label(start)} – {_day_label(last)}, {last.year}"


def _week_start(day):
    return day - timedelta(days=day.weekday())


def _month_start(day):
    return day.replace(day=1)


def _shift_month(day, delta):
    index = day.year * 12 + (day.month - 1) + delta
    return day.replace(year=index // 12, month=index % 12 + 1, day=1)


def _period15_bounds(day):
    if day.day <= 15:
        return day.replace(day=1), day.replace(day=16)
    return day.replace(day=16), _shift_month(day, 1)


def _current_periods(now=None):
    current = now or datetime.now(PK_TZ)
    today = current.date()
    today_start = _day_start(today)
    week_start = _day_start(_week_start(today))
    p15_start, p15_end = _period15_bounds(today)
    month_start = _day_start(_month_start(today))
    return {
        "today": (today_start, today_start + timedelta(days=1)),
        "week": (week_start, week_start + timedelta(days=7)),
        "period15": (_day_start(p15_start), _day_start(p15_end)),
        "month": (month_start, _day_start(_shift_month(today, 1))),
    }


def _period_payload(start, end, likes, runs):
    return {
        "start": start.timestamp(),
        "end": end.timestamp(),
        "likes": int(likes or 0),
        "runs": int(runs or 0),
        "label": _range_label(start, end),
    }


def _to_int(value):
    return int(value or 0)


def analytics_overview(now=None):
    periods = _current_periods(now)
    starts = [periods[key][0].timestamp() for key in ("today", "week", "period15", "month")]
    totals = query(
        """SELECT
               COUNT(*) FILTER (WHERE ok = 1) AS all_runs,
               COALESCE(SUM(given) FILTER (WHERE ok = 1), 0) AS all_likes,
               MIN(ts) FILTER (WHERE ok = 1) AS first_ts,
               MAX(ts) FILTER (WHERE ok = 1) AS last_ts,
               COUNT(*) FILTER (WHERE ok = 1 AND ts >= %s) AS today_runs,
               COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS today_likes,
               COUNT(*) FILTER (WHERE ok = 1 AND ts >= %s) AS week_runs,
               COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS week_likes,
               COUNT(*) FILTER (WHERE ok = 1 AND ts >= %s) AS p15_runs,
               COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS p15_likes,
               COUNT(*) FILTER (WHERE ok = 1 AND ts >= %s) AS month_runs,
               COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS month_likes
           FROM tsun_controller.history""",
        (starts[0], starts[0], starts[1], starts[1],
         starts[2], starts[2], starts[3], starts[3]), fetch="one",
    ) or {}
    rows = query(
        """SELECT uid, server,
                  COALESCE((array_agg(player ORDER BY ts DESC, id DESC)
                            FILTER (WHERE player IS NOT NULL))[1], '') AS player,
                  COALESCE(SUM(given) FILTER (WHERE ts >= %s), 0) AS today,
                  COALESCE(SUM(given) FILTER (WHERE ts >= %s), 0) AS week,
                  COALESCE(SUM(given) FILTER (WHERE ts >= %s), 0) AS period15,
                  COALESCE(SUM(given) FILTER (WHERE ts >= %s), 0) AS month,
                  COALESCE(SUM(given), 0) AS all_time,
                  COUNT(*) AS runs,
                  MAX(ts) AS last_ts
           FROM tsun_controller.history
           WHERE ok = 1
           GROUP BY uid, server
           ORDER BY all_time DESC, uid, server""",
        (starts[0], starts[1], starts[2], starts[3]), fetch="all",
    ) or []
    by_uid = [{
        "uid": str(row["uid"]),
        "server": row["server"],
        "player": row["player"] or "",
        "today": _to_int(row["today"]),
        "week": _to_int(row["week"]),
        "period15": _to_int(row["period15"]),
        "month": _to_int(row["month"]),
        "all_time": _to_int(row["all_time"]),
        "runs": _to_int(row["runs"]),
        "last_ts": row["last_ts"],
    } for row in rows]
    today_start, today_end = periods["today"]
    week_start, week_end = periods["week"]
    p15_start, p15_end = periods["period15"]
    month_start, month_end = periods["month"]
    return {
        "timezone": PK_TZ_NAME,
        "now": int(time.time()),
        "today": _period_payload(today_start, today_end,
                                 totals.get("today_likes"), totals.get("today_runs")),
        "week": _period_payload(week_start, week_end,
                                totals.get("week_likes"), totals.get("week_runs")),
        "period15": _period_payload(p15_start, p15_end,
                                    totals.get("p15_likes"), totals.get("p15_runs")),
        "month": _period_payload(month_start, month_end,
                                 totals.get("month_likes"), totals.get("month_runs")),
        "all_time": {
            "likes": _to_int(totals.get("all_likes")),
            "runs": _to_int(totals.get("all_runs")),
            "first_ts": totals.get("first_ts"),
            "last_ts": totals.get("last_ts"),
        },
        "by_uid": by_uid,
    }


def analytics_periods(weeks=16, months=18, now=None):
    current = now or datetime.now(PK_TZ)
    today = current.date()
    week_start = _week_start(today)
    month_start = _month_start(today)
    history_start = date(2026, 11, 1)
    week_count = (week_start - history_start).days // 7 + 1
    month_count = (month_start.year - history_start.year) * 12 + month_start.month - history_start.month + 1
    windows = []
    for index in range(max(1, int(weeks), week_count)):
        window_date = week_start - timedelta(days=7 * index)
        if window_date + timedelta(days=7) <= history_start:
            continue
        start = _day_start(max(window_date, history_start))
        end = _day_start(window_date + timedelta(days=7))
        windows.append({
            "kind": "week", "key": start.date().isoformat(),
            "label": _range_label(start, end), "start_ts": start.timestamp(),
            "end_ts": end.timestamp(), "current": index == 0,
        })
    for index in range(max(1, int(months), month_count)):
        window_date = _shift_month(month_start, -index)
        if window_date < history_start:
            continue
        start = _day_start(window_date)
        end = _day_start(_shift_month(month_start, -index + 1))
        windows.append({
            "kind": "month", "key": start.date().strftime("%Y-%m"),
            "label": start.strftime("%B %Y"), "start_ts": start.timestamp(),
            "end_ts": end.timestamp(), "current": index == 0,
        })
    payload = query(
        """WITH windows AS (
               SELECT * FROM jsonb_to_recordset(%s::jsonb)
               AS w(kind text, key text, label text, start_ts double precision,
                    end_ts double precision, current boolean)
           ), sums AS (
               SELECT w.kind, w.key, w.label, w.start_ts, w.end_ts, w.current,
                      COUNT(h.id) FILTER (WHERE h.ok = 1) AS runs,
                      COALESCE(SUM(h.given) FILTER (WHERE h.ok = 1), 0) AS likes
               FROM windows w
               LEFT JOIN tsun_controller.history h
                   ON h.ts >= w.start_ts AND h.ts < w.end_ts
               GROUP BY w.kind, w.key, w.label, w.start_ts, w.end_ts, w.current
           )
           SELECT COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY start_ts)
                            FROM sums s WHERE kind = 'week'), '[]'::jsonb) AS weeks,
                  COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY start_ts)
                            FROM sums s WHERE kind = 'month'), '[]'::jsonb) AS months""",
        (Json(windows),), fetch="one",
    ) or {}
    def clean(items):
        return [{
            "kind": item["kind"],
            "key": item["key"],
            "label": item["label"],
            "start": item["start_ts"],
            "end": item["end_ts"],
            "current": bool(item["current"]),
            "likes": _to_int(item["likes"]),
            "runs": _to_int(item["runs"]),
        } for item in items or []]
    return {"weeks": clean(payload.get("weeks")), "months": clean(payload.get("months"))}


def _period_bounds(kind, key):
    if kind == "week":
        try:
            day = datetime.strptime(str(key), "%Y-%m-%d").date()
        except ValueError:
            raise ValueError("week key must use YYYY-MM-DD")
        start_day = _week_start(day)
        return start_day, start_day + timedelta(days=7), start_day.isoformat()
    if kind == "month":
        try:
            day = datetime.strptime(str(key), "%Y-%m").date()
        except ValueError:
            raise ValueError("month key must use YYYY-MM")
        start_day = _month_start(day)
        return start_day, _shift_month(start_day, 1), start_day.strftime("%Y-%m")
    raise ValueError("kind must be week or month")


def analytics_period(kind, key):
    start_day, end_day, normalized_key = _period_bounds(kind, key)
    start = _day_start(start_day)
    end = _day_start(end_day)
    label = start.strftime("%B %Y") if kind == "month" else _range_label(start, end)
    totals = query(
        """SELECT COUNT(*) FILTER (WHERE ok = 1) AS runs,
                  COALESCE(SUM(given) FILTER (WHERE ok = 1), 0) AS likes,
                  COUNT(DISTINCT uid) FILTER (WHERE ok = 1) AS players
           FROM tsun_controller.history
           WHERE ts >= %s AND ts < %s""",
        (start.timestamp(), end.timestamp()), fetch="one",
    ) or {}
    days = []
    cursor = start_day
    while cursor < end_day:
        day_start = _day_start(cursor)
        days.append({
            "day": cursor.isoformat(),
            "start_ts": day_start.timestamp(),
            "end_ts": (day_start + timedelta(days=1)).timestamp(),
        })
        cursor += timedelta(days=1)
    payload = query(
        """WITH windows AS (
               SELECT * FROM jsonb_to_recordset(%s::jsonb)
               AS w(day text, start_ts double precision, end_ts double precision)
           ), daily AS (
               SELECT w.day, w.start_ts,
                      COUNT(h.id) FILTER (WHERE h.ok = 1) AS runs,
                      COALESCE(SUM(h.given) FILTER (WHERE h.ok = 1), 0) AS likes
               FROM windows w
               LEFT JOIN tsun_controller.history h
                   ON h.ts >= w.start_ts AND h.ts < w.end_ts
               GROUP BY w.day, w.start_ts
           )
           SELECT COALESCE((SELECT jsonb_agg(to_jsonb(d) ORDER BY start_ts)
                            FROM daily d), '[]'::jsonb) AS days""",
        (Json(days),), fetch="one",
    ) or {}
    rows = query(
        """SELECT uid, server,
                  COALESCE((array_agg(player ORDER BY ts DESC, id DESC)
                            FILTER (WHERE player IS NOT NULL))[1], '') AS player,
                  COUNT(*) AS runs,
                  COALESCE(SUM(given), 0) AS likes,
                  MAX(ts) AS last_ts
           FROM tsun_controller.history
           WHERE ok = 1 AND ts >= %s AND ts < %s
           GROUP BY uid, server
           ORDER BY likes DESC, uid, server""",
        (start.timestamp(), end.timestamp()), fetch="all",
    ) or []
    return {
        "kind": kind,
        "key": normalized_key,
        "label": label,
        "start": start.timestamp(),
        "end": end.timestamp(),
        "likes": _to_int(totals.get("likes")),
        "runs": _to_int(totals.get("runs")),
        "players": _to_int(totals.get("players")),
        "daily": [{
            "day": item["day"],
            "likes": _to_int(item["likes"]),
            "runs": _to_int(item["runs"]),
        } for item in payload.get("days") or []],
        "by_uid": [{
            "uid": str(row["uid"]),
            "server": row["server"],
            "player": row["player"] or "",
            "likes": _to_int(row["likes"]),
            "runs": _to_int(row["runs"]),
            "last_ts": row["last_ts"],
        } for row in rows],
    }


_ANALYTICS_UID_TTL = 20.0
_ANALYTICS_UID_CACHE = {}


def analytics_uid(uid, server=None, months=12, days=14, weeks=12, now=None):
    """Per-UID analytics with a short in-process cache.

    The dashboard refetches this on every analytics view load and UID
    click; each database round-trip is slow, so repeat views within the
    TTL are served from memory. record_history clears the cache, so a
    fresh run is visible immediately.
    """
    if now is not None:
        return _analytics_uid_uncached(uid, server, months, days, weeks, now)
    key = (str(uid), server or None, int(months), int(days), int(weeks))
    with _LOCK:
        hit = _ANALYTICS_UID_CACHE.get(key)
        if hit and time.time() - hit[0] < _ANALYTICS_UID_TTL:
            return hit[1]
    result = _analytics_uid_uncached(uid, server, months, days, weeks)
    with _LOCK:
        _ANALYTICS_UID_CACHE[key] = (time.time(), result)
    return result


def _analytics_uid_uncached(uid, server=None, months=12, days=14, weeks=12, now=None):
    periods = _current_periods(now)
    starts = [periods[key][0].timestamp() for key in ("today", "week", "period15", "month")]
    clause = "uid = %s"
    args = [str(uid)]
    if server:
        clause += " AND server = %s"
        args.append(str(server))
    month_start = _month_start((now or datetime.now(PK_TZ)).date())
    history_start = date(2026, 11, 1)
    month_count = (month_start.year - history_start.year) * 12 + month_start.month - history_start.month + 1
    windows = []
    for index in range(max(1, int(months), month_count)):
        window_date = _shift_month(month_start, -index)
        if window_date < history_start:
            continue
        start = _day_start(window_date)
        end = _day_start(_shift_month(month_start, -index + 1))
        windows.append({
            "key": start.date().strftime("%Y-%m"), "label": start.strftime("%B %Y"),
            "start_ts": start.timestamp(), "end_ts": end.timestamp(),
        })
    today = (now or datetime.now(PK_TZ)).date()
    week_anchor = _week_start(today)
    week_windows = []
    for index in range(max(1, int(weeks))):
        window_date = week_anchor - timedelta(days=7 * index)
        if window_date + timedelta(days=7) <= history_start:
            continue
        start = _day_start(max(window_date, history_start))
        end = _day_start(window_date + timedelta(days=7))
        week_windows.append({
            "key": start.date().isoformat(), "label": _range_label(start, end),
            "start_ts": start.timestamp(), "end_ts": end.timestamp(),
        })
    day_windows = []
    for index in range(max(1, int(days))):
        start = _day_start(today - timedelta(days=index))
        day_windows.append({
            "key": start.date().strftime("%Y-%m-%d"), "label": start.strftime("%d %b"),
            "start_ts": start.timestamp(), "end_ts": (start + timedelta(days=1)).timestamp(),
        })
    combined = query(
        f"""WITH h AS (
                SELECT ts, given, ok, player
                FROM tsun_controller.history
                WHERE {clause}
            ), totals AS (
                SELECT COUNT(*) FILTER (WHERE ok = 1) AS all_runs,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1), 0) AS all_likes,
                       MIN(ts) FILTER (WHERE ok = 1) AS first_ts,
                       MAX(ts) FILTER (WHERE ok = 1) AS last_ts,
                       COALESCE((array_agg(player ORDER BY ts DESC)
                                 FILTER (WHERE player IS NOT NULL))[1], '') AS player,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS today,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS week,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS period15,
                       COALESCE(SUM(given) FILTER (WHERE ok = 1 AND ts >= %s), 0) AS month
                FROM h
            ), mw AS (
                SELECT * FROM jsonb_to_recordset(%s::jsonb)
                AS w(key text, label text, start_ts double precision, end_ts double precision)
            ), msums AS (
                SELECT w.key, w.label, w.start_ts, w.end_ts,
                       COUNT(h.ts) FILTER (WHERE h.ok = 1) AS runs,
                       COALESCE(SUM(h.given) FILTER (WHERE h.ok = 1), 0) AS likes
                FROM mw w
                LEFT JOIN h ON h.ts >= w.start_ts AND h.ts < w.end_ts
                GROUP BY w.key, w.label, w.start_ts, w.end_ts
            ), ww AS (
                SELECT * FROM jsonb_to_recordset(%s::jsonb)
                AS w(key text, label text, start_ts double precision, end_ts double precision)
            ), wsums AS (
                SELECT w.key, w.label, w.start_ts, w.end_ts,
                       COUNT(h.ts) FILTER (WHERE h.ok = 1) AS runs,
                       COALESCE(SUM(h.given) FILTER (WHERE h.ok = 1), 0) AS likes
                FROM ww w
                LEFT JOIN h ON h.ts >= w.start_ts AND h.ts < w.end_ts
                GROUP BY w.key, w.label, w.start_ts, w.end_ts
            ), dw AS (
                SELECT * FROM jsonb_to_recordset(%s::jsonb)
                AS w(key text, label text, start_ts double precision, end_ts double precision)
            ), dsums AS (
                SELECT w.key, w.label, w.start_ts, w.end_ts,
                       COUNT(h.ts) FILTER (WHERE h.ok = 1) AS runs,
                       COALESCE(SUM(h.given) FILTER (WHERE h.ok = 1), 0) AS likes
                FROM dw w
                LEFT JOIN h ON h.ts >= w.start_ts AND h.ts < w.end_ts
                GROUP BY w.key, w.label, w.start_ts, w.end_ts
            )
            SELECT (SELECT jsonb_build_object(
                        'all_runs', all_runs, 'all_likes', all_likes,
                        'first_ts', first_ts, 'last_ts', last_ts, 'player', player,
                        'today', today, 'week', week, 'period15', period15,
                        'month', month)
                    FROM totals) AS totals,
                   COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY start_ts)
                             FROM msums s), '[]'::jsonb) AS months,
                   COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY start_ts)
                             FROM wsums s), '[]'::jsonb) AS weeks,
                   COALESCE((SELECT jsonb_agg(to_jsonb(s) ORDER BY start_ts)
                             FROM dsums s), '[]'::jsonb) AS days""",
        tuple(args) + (starts[0], starts[1], starts[2], starts[3])
        + (Json(windows), Json(week_windows), Json(day_windows)),
        fetch="one",
    ) or {}
    totals = combined.get("totals") or {}
    payload = {"months": combined.get("months") or []}
    weekly = {"weeks": combined.get("weeks") or []}
    daily = {"days": combined.get("days") or []}
    return {
        "uid": str(uid),
        "server": server or None,
        "player": totals.get("player") or "",
        "today": _to_int(totals.get("today")),
        "week": _to_int(totals.get("week")),
        "period15": _to_int(totals.get("period15")),
        "month": _to_int(totals.get("month")),
        "all_time": _to_int(totals.get("all_likes")),
        "runs": _to_int(totals.get("all_runs")),
        "first_ts": totals.get("first_ts"),
        "last_ts": totals.get("last_ts"),
        "months": [{
            "key": item["key"],
            "label": item["label"],
            "start": item["start_ts"],
            "end": item["end_ts"],
            "likes": _to_int(item["likes"]),
            "runs": _to_int(item["runs"]),
        } for item in payload.get("months") or []],
        "weeks": [{
            "key": item["key"],
            "label": item["label"],
            "start": item["start_ts"],
            "end": item["end_ts"],
            "likes": _to_int(item["likes"]),
            "runs": _to_int(item["runs"]),
        } for item in weekly.get("weeks") or []],
        "days": [{
            "key": item["key"],
            "label": item["label"],
            "start": item["start_ts"],
            "end": item["end_ts"],
            "likes": _to_int(item["likes"]),
            "runs": _to_int(item["runs"]),
        } for item in daily.get("days") or []],
    }



def compute_next_run(kind, interval_minutes, daily_time, from_ts=None):
    base = time.time() if from_ts is None else from_ts
    if kind == "daily":
        match = _DAILY_RE.match(str(daily_time or "09:00").strip())
        hour = int(match.group(1)) if match else 9
        minute = int(match.group(2)) if match else 0
        second = int(match.group(3) or 0) if match else 0
        now = datetime.fromtimestamp(base, PK_TZ)
        candidate = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if candidate.timestamp() <= base + 30:
            candidate += timedelta(days=1)
        return candidate.timestamp()
    minutes = max(1, int(interval_minutes or 60))
    return base + minutes * 60


def create_job(uid, server, name="", kind="interval", interval_minutes=60,
               daily_time="09:00", max_runs=0, enabled=1, note="",
               expires_at=None, target_likes=0):
    next_run = compute_next_run(kind, interval_minutes, daily_time) if enabled else None
    return query(
        """INSERT INTO tsun_controller.jobs
           (name, uid, server, kind, interval_minutes, daily_time, max_runs, enabled,
            created_at, next_run, note, expires_at, target_likes)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (name or f"Job {uid}", str(uid), str(server), kind, int(interval_minutes),
         daily_time, int(max_runs), 1 if enabled else 0, time.time(), next_run, note,
         expires_at, int(target_likes or 0)),
        fetch="one",
    )


def get_job(job_id):
    return query("SELECT * FROM tsun_controller.jobs WHERE id = %s", (job_id,), fetch="one")


def list_jobs():
    # Each job also carries the account's latest known total likes
    # (last_likes_after, from the newest successful history entry for that
    # UID — manual or scheduled), so the dashboard can show the live
    # Before → After progress per job. It refreshes by itself after every
    # successful run, because execute_like records history on each run.
    today_start = datetime.now(PK_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    return query(
        """SELECT j.*,
                  latest.likes_before AS last_likes_before,
                  latest.likes_after AS last_likes_after,
                  latest.ts AS last_likes_at,
                  COALESCE(today.today_likes, 0) AS today_likes,
                  COALESCE(today.today_runs, 0) AS today_runs
           FROM tsun_controller.jobs j
           LEFT JOIN LATERAL (
               SELECT h.likes_before, h.likes_after, h.ts
               FROM tsun_controller.history h
               WHERE h.uid = j.uid AND h.ok = 1 AND h.likes_after > 0
               ORDER BY h.ts DESC, h.id DESC
               LIMIT 1
           ) latest ON TRUE
           LEFT JOIN LATERAL (
               SELECT COALESCE(SUM(h.given), 0) AS today_likes, COUNT(*) AS today_runs
               FROM tsun_controller.history h
               WHERE h.uid = j.uid AND h.server = j.server AND h.ok = 1 AND h.ts >= %s
           ) today ON TRUE
           ORDER BY j.enabled DESC, j.next_run ASC NULLS FIRST, j.id""",
        (today_start,), fetch="all",
    )


def update_job(job_id, **fields):
    allowed = {"name", "uid", "server", "kind", "interval_minutes", "daily_time",
               "max_runs", "enabled", "note", "expires_at", "target_likes"}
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
             AND (expires_at IS NULL OR expires_at > %s)
           ORDER BY next_run, id""",
        (now_ts, now_ts), fetch="all",
    )


def expire_jobs(now_ts=None):
    """Disable enabled jobs whose expiry has passed; return their ids."""
    now_ts = time.time() if now_ts is None else now_ts
    rows = query(
        """UPDATE tsun_controller.jobs SET enabled = 0, next_run = NULL
           WHERE enabled = 1 AND expires_at IS NOT NULL AND expires_at <= %s
           RETURNING id""",
        (now_ts,), fetch="all",
    )
    return [row["id"] for row in rows or []]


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
