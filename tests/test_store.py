"""Unit tests for store.py using only the standard library.

psycopg2 and python-dotenv are stubbed (see tests/stubs.py), so no database
or network is required. SQL-building functions are verified by capturing the
queries store passes to its `query()` helper.
"""
import sys
import os
import time
import unittest
from datetime import datetime, timedelta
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
        fixed = datetime(2026, 1, 5, 8, 0, 0)

        class FixedNow:
            @classmethod
            def now(cls):
                return fixed

        with patch.object(store.time, "time", return_value=fixed.timestamp()), \
             patch.object(store, "datetime", FixedNow):
            assert store.compute_next_run("daily", 60, "09:00") == datetime(2026, 1, 5, 9, 0).timestamp()

        fixed = datetime(2026, 1, 5, 10, 0, 0)

        class FixedNowLater:
            @classmethod
            def now(cls):
                return fixed

        with patch.object(store.time, "time", return_value=fixed.timestamp()), \
             patch.object(store, "datetime", FixedNowLater):
            assert store.compute_next_run("daily", 60, "09:00") == datetime(2026, 1, 6, 9, 0).timestamp()

    def test_daily_with_seconds(self):
        fixed = datetime(2026, 1, 5, 19, 45, 0)

        class FixedNow:
            @classmethod
            def now(cls):
                return fixed

        with patch.object(store.time, "time", return_value=fixed.timestamp()), \
             patch.object(store, "datetime", FixedNow):
            # candidate (19:45:45) is more than 30s after base (19:45:00), so it
            # stays today instead of rolling to the next day
            assert store.compute_next_run("daily", 60, "19:45:45") == datetime(2026, 1, 5, 19, 45, 45).timestamp()

    def test_daily_invalid_time_falls_back_to_0900(self):
        fixed = datetime(2026, 1, 5, 8, 0, 0)

        class FixedNow:
            @classmethod
            def now(cls):
                return fixed

        with patch.object(store.time, "time", return_value=fixed.timestamp()), \
             patch.object(store, "datetime", FixedNow):
            assert store.compute_next_run("daily", 60, "25:00") == datetime(2026, 1, 5, 9, 0).timestamp()
            assert store.compute_next_run("daily", 60, "") == datetime(2026, 1, 5, 9, 0).timestamp()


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
        assert abs(args[4] - (now - 2 * 86400)) < 5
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
    def test_returns_dict_and_uses_local_midnight(self):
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
        assert abs(midnight - datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()) < 5
        assert abs(week_ago - (time.time() - 7 * 86400)) < 5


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
