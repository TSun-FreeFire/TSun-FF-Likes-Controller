"""Unit tests for store.py using only the standard library.

psycopg2 and python-dotenv are stubbed (see tests/stubs.py), so no database
or network is required. SQL-building functions are verified by capturing the
queries store passes to its `query()` helper.
"""
import sys
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)

from tests.stubs import install_runtime_stubs

# A previous test module in the same process may have stubbed `store`/`jobs`;
# drop those so we import the real modules under test.
for _name in ("store", "jobs"):
    sys.modules.pop(_name, None)

install_runtime_stubs()

import store  # noqa: E402


class Capture:
    """Records calls to store.query and returns canned results."""

    def __init__(self):
        self.calls = []

    def fake(self, sql, args=(), fetch=None):
        self.calls.append((sql, tuple(args), fetch))
        if fetch == "one":
            return {"rows": [], "total": 0}
        return []


class TestComputeNextRun(unittest.TestCase):
    def test_interval(self):
        base = 1_000_000_000.0
        assert store.compute_next_run("interval", 60, "09:00", from_ts=base) == base + 3600
        # 0 is falsy, so it falls back to the 60-minute default
        assert store.compute_next_run("interval", 0, "09:00", from_ts=base) == base + 3600
        assert store.compute_next_run("interval", 1, "09:00", from_ts=base) == base + 60
        assert store.compute_next_run("interval", 4320, "09:00", from_ts=base) == base + 4320 * 60

    def test_daily_before_and_after_run_time(self):
        base = datetime(2026, 1, 5, 8, 0, tzinfo=store.PK_TZ).timestamp()
        expected = datetime(2026, 1, 5, 9, 0, tzinfo=store.PK_TZ).timestamp()
        assert store.compute_next_run("daily", 60, "09:00", from_ts=base) == expected

        base = datetime(2026, 1, 5, 10, 0, tzinfo=store.PK_TZ).timestamp()
        expected = datetime(2026, 1, 6, 9, 0, tzinfo=store.PK_TZ).timestamp()
        assert store.compute_next_run("daily", 60, "09:00", from_ts=base) == expected

    def test_daily_with_seconds(self):
        base = datetime(2026, 1, 5, 19, 45, 0, tzinfo=store.PK_TZ).timestamp()
        expected = datetime(2026, 1, 5, 19, 45, 45, tzinfo=store.PK_TZ).timestamp()
        assert store.compute_next_run("daily", 60, "19:45:45", from_ts=base) == expected

    def test_daily_invalid_time_falls_back_to_0900(self):
        base = datetime(2026, 1, 5, 8, 0, tzinfo=store.PK_TZ).timestamp()
        expected = datetime(2026, 1, 5, 9, 0, tzinfo=store.PK_TZ).timestamp()
        assert store.compute_next_run("daily", 60, "25:00", from_ts=base) == expected
        assert store.compute_next_run("daily", 60, "", from_ts=base) == expected

    def test_daily_pk_time_with_utc_server(self):
        base = datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).timestamp()
        expected = datetime(2026, 1, 6, 0, 0, tzinfo=timezone.utc).timestamp()
        with patch.dict(os.environ, {"TZ": "UTC"}):
            assert store.compute_next_run("daily", 60, "05:00", from_ts=base) == expected


class TestDailyRegex(unittest.TestCase):
    def test_valid(self):
        assert store._DAILY_RE.match("09:00") is not None
        assert store._DAILY_RE.match("19:45:30") is not None
        assert store._DAILY_RE.match("23:59") is not None
        assert store._DAILY_RE.match("9:05") is not None

    def test_invalid(self):
        assert store._DAILY_RE.match("24:00") is None
        assert store._DAILY_RE.match("09:60") is None
        assert store._DAILY_RE.match("") is None
        assert store._DAILY_RE.match("09:00:00:00") is None


class TestQueryHistory(unittest.TestCase):
    def test_builds_filters_and_args(self):
        cap = Capture()
        now = time.time()
        with patch.object(store, "query", side_effect=cap.fake):
            store.query_history(limit=10, offset=5, q="abc", server="PK", source="job", days=2)

        assert len(cap.calls) == 1
        sql, args, fetch = cap.calls[0]
        assert "WITH filtered AS" in sql
        assert "uid ILIKE %s OR COALESCE(player, '') ILIKE %s" in sql
        assert "server = %s" in sql
        assert "source = %s" in sql
        assert "ts >= %s" in sql
        assert args[:2] == ("%abc%", "%abc%")
        assert args[2] == "PK"
        assert args[3] == "job"
        pkt_today = datetime.now(store.PK_TZ).date()
        expected_start = store._day_start(pkt_today - timedelta(days=1)).timestamp()
        assert abs(args[4] - expected_start) < 5
        assert args[-2:] == (10, 5)
        assert fetch == "one"

    def test_no_filters(self):
        cap = Capture()
        with patch.object(store, "query", side_effect=cap.fake):
            store.query_history()
        sql, args, fetch = cap.calls[0]
        assert "WHERE" not in sql
        assert args == (25, 0)
        assert fetch == "one"


class TestDeleteHistory(unittest.TestCase):
    def test_delete_one(self):
        with patch.object(store, "query") as q:
            store.delete_history(7)
            q.assert_called_once_with(
                "DELETE FROM tsun_controller.history WHERE id = %s", (7,)
            )

    def test_delete_all(self):
        with patch.object(store, "query") as q:
            store.delete_history()
            q.assert_called_once_with("DELETE FROM tsun_controller.history")


class TestHistoryStats(unittest.TestCase):
    def test_returns_dict_and_uses_pkt_midnight(self):
        inner = {
            "total": 3, "total_likes": 10, "today_runs": 1, "today_likes": 4,
            "success_runs": 2, "failed_runs": 1,
        }
        with patch.object(store, "query", return_value={"stats": inner}) as q:
            result = store.history_stats()
        assert result == inner
        assert isinstance(result, dict)
        sql = q.call_args[0][0]
        assert "period.midnight" in sql
        assert "week_ago" in sql
        midnight, week_ago = q.call_args[0][1][:2]
        pkt_midnight = datetime.now(store.PK_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        assert abs(midnight - pkt_midnight) < 5
        assert abs(week_ago - (pkt_midnight - 7 * 86400)) < 5
        # Top accounts: top 10 (not 5), each with its summed today likes.
        assert "LIMIT 10" in sql
        assert "today_likes" in sql
        assert abs(q.call_args[0][1][3] - pkt_midnight) < 5


class TestCreateJob(unittest.TestCase):
    def test_insert_and_next_run(self):
        with patch.object(store, "query", return_value={"id": 42}) as q:
            job = store.create_job(
                "123456789", "PK", name="nightly", kind="daily",
                daily_time="19:45", max_runs=5, enabled=1,
            )
        assert job == {"id": 42}
        sql, args = q.call_args[0][0], q.call_args[0][1]
        assert "RETURNING *" in sql
        assert args[0] == "nightly"
        assert args[2] == "PK"
        assert args[3] == "daily"
        assert args[4] == 60
        assert args[5] == "19:45"
        assert args[6] == 5
        assert args[7] == 1
        assert isinstance(args[8], float)  # created_at
        assert isinstance(args[9], float)  # next_run
        assert args[10] == ""


class TestUpdateJob(unittest.TestCase):
    def test_unknown_fields_are_ignored(self):
        with patch.object(store, "query", return_value={"id": 1}) as q:
            store.update_job(1, name="x", bogus=123, nope="no")
        sql = q.call_args[0][0]
        assert "name = %s" in sql
        assert "bogus" not in sql
        assert "nope" not in sql


class TestJobLimits(unittest.TestCase):
    def test_create_job_passes_expiry_and_target(self):
        with patch.object(store, "query", return_value={"id": 9}) as q:
            store.create_job("123456789", "PK", expires_at=1234.5, target_likes=10000)
        args = q.call_args[0][1]
        assert args[11] == 1234.5
        assert args[12] == 10000
        assert q.call_args[0][0].count("%s") == 13

    def test_create_job_defaults(self):
        with patch.object(store, "query", return_value={"id": 9}) as q:
            store.create_job("123456789", "PK")
        args = q.call_args[0][1]
        assert args[11] is None
        assert args[12] == 0

    def test_update_job_allows_new_fields(self):
        with patch.object(store, "query", return_value={"id": 1}) as q:
            store.update_job(1, target_likes=500, expires_at=99.0)
        sql = q.call_args[0][0]
        assert "target_likes = %s" in sql
        assert "expires_at = %s" in sql

    def test_due_jobs_excludes_expired(self):
        with patch.object(store, "query", return_value=[]) as q:
            store.due_jobs(now_ts=1000.0)
        sql, args = q.call_args[0][0], q.call_args[0][1]
        assert "expires_at IS NULL OR expires_at > %s" in sql
        assert args == (1000.0, 1000.0)

    def test_expire_jobs_disables_and_returns_ids(self):
        with patch.object(store, "query", return_value=[{"id": 3}, {"id": 5}]) as q:
            ids = store.expire_jobs(now_ts=2000.0)
        assert ids == [3, 5]
        sql, args = q.call_args[0][0], q.call_args[0][1]
        assert "enabled = 0" in sql
        assert "expires_at <= %s" in sql
        assert args == (2000.0,)


class TestListJobs(unittest.TestCase):
    def test_includes_latest_total_likes_per_job(self):
        with patch.object(store, "query", return_value=[]) as q:
            store.list_jobs()
        sql = q.call_args[0][0]
        assert "LEFT JOIN LATERAL" in sql
        assert "last_likes_after" in sql
        assert "last_likes_before" in sql
        assert "h.ok = 1" in sql
        assert "today_likes" in sql
        args = q.call_args[0][1]
        pkt_midnight = datetime.now(store.PK_TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        assert abs(args[0] - pkt_midnight) < 5


def _json_windows(params):
    """Extract the (months, weeks, days) window lists from query params.

    Real psycopg2 wraps them in Json objects (.adapted); the test stubs
    use an identity Json, so raw lists appear instead.
    """
    out = []
    for a in params:
        if hasattr(a, "adapted"):
            out.append(a.adapted)
        elif isinstance(a, list) and a and isinstance(a[0], dict) and "start_ts" in a[0]:
            out.append(a)
    return out


class TestAnalyticsUidWeeks(unittest.TestCase):
    def setUp(self):
        store._ANALYTICS_UID_CACHE.clear()

    def test_weeks_present_and_window_count(self):
        combined = {
            "totals": {"player": "Hero", "today": 1, "week": 2, "period15": 3,
                       "month": 4, "all_likes": 10, "all_runs": 5,
                       "first_ts": 1.0, "last_ts": 2.0},
            "months": [],
            "weeks": [
                {"key": "2026-11-09", "label": "09 Nov \u2013 15 Nov",
                 "start_ts": 1.0, "end_ts": 2.0, "likes": 7, "runs": 2},
            ],
            "days": [],
        }
        with patch.object(store, "query", return_value=combined) as q:
            result = store.analytics_uid("123456789", weeks=3)
        assert "weeks" in result
        assert result["weeks"][0]["key"] == "2026-11-09"
        assert result["weeks"][0]["likes"] == 7
        assert result["weeks"][0]["runs"] == 2
        # Speed contract: totals + months + weeks + days come from ONE
        # database call (each round-trip to Supabase costs ~1s).
        assert q.call_count == 1
        params = q.call_args.args[1]
        json_windows = _json_windows(params)
        assert len(json_windows) == 3
        weekly_windows = json_windows[1]
        assert len(weekly_windows) == 3
        spans = [w["end_ts"] - w["start_ts"] for w in weekly_windows]
        assert all(abs(s - 7 * 86400) < 1 for s in spans)


class TestAnalyticsUidCache(unittest.TestCase):
    def setUp(self):
        store._ANALYTICS_UID_CACHE.clear()

    def test_second_call_within_ttl_uses_cache(self):
        combined = {"totals": {}, "months": [], "weeks": [], "days": []}
        with patch.object(store, "query", return_value=combined) as q:
            store.analytics_uid("123456789")
            store.analytics_uid("123456789")
        assert q.call_count == 1

    def test_record_history_clears_cache(self):
        combined = {"totals": {}, "months": [], "weeks": [], "days": []}
        with patch.object(store, "query", return_value=combined) as q:
            store.analytics_uid("123456789")
            store.record_history("123456789", "PK", given=10, ok=1)
            store.analytics_uid("123456789")
        # 1st analytics + record_history insert + 2nd analytics (cache cleared)
        assert q.call_count == 3


class TestAnalyticsPeriod(unittest.TestCase):
    def test_week_bounds(self):
        with patch.object(store, "query", side_effect=[
            {"runs": 2, "likes": 10, "players": 3},  # totals
            {"days": []},                            # daily windows
            [],                                      # by_uid rows
        ]) as q:
            result = store.analytics_period("week", "2026-01-05")
        assert result["kind"] == "week"
        assert result["key"] == "2026-01-05"
        assert result["runs"] == 2
        assert result["likes"] == 10
        one_calls = [c for c in q.call_args_list if c.kwargs.get("fetch") == "one"]
        assert len(one_calls) >= 1
        start, end = one_calls[0].args[1]
        assert start < end

    def test_month_bounds(self):
        with patch.object(store, "query", side_effect=[
            {"runs": 0, "likes": 0, "players": 0},  # totals
            {"days": []},                            # daily windows
            [],                                      # by_uid rows
        ]) as q:
            result = store.analytics_period("month", "2026-03")
        assert result["key"] == "2026-03"
        assert result["likes"] == 0

    def test_invalid_inputs_raise(self):
        for kind, key in (("week", "not-a-date"), ("month", "2026-13"), ("quarter", "2026-01")):
            try:
                store.analytics_period(kind, key)
            except ValueError:
                continue
            raise AssertionError(f"expected ValueError for {kind!r} {key!r}")


class TestAnalyticsPeriods(unittest.TestCase):
    def test_shape(self):
        with patch.object(store, "query", return_value={
            "weeks": [{"kind": "week", "key": "2026-W01", "label": "x", "start_ts": 1, "end_ts": 2, "current": True, "likes": 3, "runs": 4}],
            "months": [{"kind": "month", "key": "2026-01", "label": "January 2026", "start_ts": 1, "end_ts": 2, "current": True, "likes": 5, "runs": 6}],
        }):
            result = store.analytics_periods()
        assert set(result) == {"weeks", "months"}
        assert result["weeks"][0]["kind"] == "week"
        assert result["weeks"][0]["likes"] == 3
        assert result["weeks"][0]["runs"] == 4
        assert result["weeks"][0]["current"] is True
        assert result["months"][0]["key"] == "2026-01"
        assert result["months"][0]["likes"] == 5


class TestAnalyticsUidWeekClamp(unittest.TestCase):
    def test_weeks_start_from_november_2026(self):
        # The site launched 1 Nov 2026: UID week buckets must not reach
        # back into September/October, matching analytics_periods.
        now = datetime(2026, 11, 24, 12, 0, tzinfo=store.PK_TZ)

        def fake(sql, args=(), fetch=None):
            json_windows = _json_windows(args)
            assert len(json_windows) == 3
            out = {"totals": {}}
            for alias, windows in zip(("months", "weeks", "days"), json_windows):
                # Mirror the SQL ORDER BY start_ts of the real query.
                rows = sorted(windows, key=lambda w: w["start_ts"])
                out[alias] = [{**w, "likes": 0, "runs": 0} for w in rows]
            return out

        with patch.object(store, "query", side_effect=fake):
            result = store.analytics_uid("123456789", None, now=now)
        week_keys = [w["key"] for w in result["weeks"]]
        assert week_keys == [
            "2026-11-01", "2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23",
        ], week_keys
        assert [m["key"] for m in result["months"]] == ["2026-11"]
