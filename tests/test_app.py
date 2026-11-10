"""Unit tests for app.py pure logic, using only the standard library.

Flask, Crypto, protobuf, aiohttp, requests, PyJWT, dotenv, urllib3 and the
project's store/jobs/pb2 modules are stubbed (see tests/stubs.py), so no
database, network or token API is required.
"""
import sys
import os
import time
import unittest
from datetime import datetime
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)

from tests.stubs import install_stubs
install_stubs()

import app  # noqa: E402


class TestParseExternalLikes(unittest.TestCase):
    def test_ok_full_payload(self):
        data, err = app._parse_external_likes({
            "status": 1,
            "message": "likes added",
            "likes": {"added_by_api": 7, "before": 100, "after": 107},
            "player": {"uid": "123456789", "region": "PK", "nickname": "Hero"},
        })
        assert err is None
        assert data["added"] == 7
        assert data["before"] == 100
        assert data["after"] == 107
        assert data["message"] == "likes added"
        assert data["player"] == {"uid": "123456789", "region": "PK", "nickname": "Hero"}

    def test_after_defaults_to_before_plus_added(self):
        data, err = app._parse_external_likes({
            "status": 1, "likes": {"added_by_api": 5, "before": 50},
        })
        assert err is None
        assert data["after"] == 55

    def test_after_none_falls_back(self):
        data, err = app._parse_external_likes({
            "status": 1, "likes": {"added_by_api": 5, "before": 50, "after": None},
        })
        assert err is None
        assert data["after"] == 55

    def test_status_not_one(self):
        data, err = app._parse_external_likes({"status": 0, "message": "daily limit reached"})
        assert data is None
        assert err == "daily limit reached"

    def test_status_missing(self):
        data, err = app._parse_external_likes({"likes": {"added_by_api": 1}})
        assert data is None
        assert err == "external API did not accept the request"

    def test_not_a_dict(self):
        assert app._parse_external_likes([1, 2]) == (None, "external API returned invalid payload")
        assert app._parse_external_likes("nope") == (None, "external API returned invalid payload")

    def test_likes_not_a_dict(self):
        data, err = app._parse_external_likes({"status": 1, "likes": [1, 2]})
        assert data is None
        assert err == "external API response has no likes"

    def test_invalid_counts(self):
        data, err = app._parse_external_likes({"status": 1, "likes": {"added_by_api": "x", "before": 1}})
        assert data is None
        assert err == "external API returned invalid like counts"

    def test_negative_added(self):
        data, err = app._parse_external_likes({"status": 1, "likes": {"added_by_api": -3, "before": 1}})
        assert data is None
        assert err == "external API returned invalid like counts"

    def test_player_not_a_dict(self):
        data, err = app._parse_external_likes({
            "status": 1, "likes": {"added_by_api": 1, "before": 1}, "player": "nope",
        })
        assert err is None
        assert data["player"] == {"uid": None, "region": None, "nickname": None}


class TestTokenExpiry(unittest.TestCase):
    def test_known_expiry(self):
        with patch.object(app.jwt, "decode", return_value={"exp": 1700000000}):
            assert app._token_expiry("any.token.here") == 1700000000

    def test_bad_token_falls_back(self):
        with patch.object(app.jwt, "decode", side_effect=Exception("nope")):
            result = app._token_expiry("bad")
        assert time.time() < result <= time.time() + 24 * 60 * 60 + 1


class TestTodayMidnight(unittest.TestCase):
    def test_is_midnight_local(self):
        ts = app.get_today_midnight_timestamp()
        dt = datetime.fromtimestamp(ts)
        assert dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0
        assert ts <= time.time() < ts + 86400


class TestLikeDetail(unittest.TestCase):
    def test_external_only(self):
        detail = app._like_detail(
            {"added": 9}, None, 0, "skipped", 9,
        )
        assert "external=9" in detail
        assert "total=9" in detail

    def test_external_error_appended(self):
        detail = app._like_detail(
            None, "external API timed out", 0, "failed", 0,
        )
        assert "external=error" in detail
        assert "external API timed out" in detail


class TestLikePayload(unittest.TestCase):
    def test_default_shape(self):
        payload = app._like_payload(
            "123456789", "Hero", 100, 107, 7,
            {"added": 7, "before": 100, "after": 107}, None,
            {"used": False, "given": 0},
            "external=7 local=not_needed total=7",
        )
        assert payload["LikesGivenByAPI"] == 7
        assert payload["LikesGivenByExternalAPI"] == 7
        assert payload["LikesGivenByLocalAccounts"] == 0
        assert payload["LikesafterCommand"] == 107
        assert payload["LikesbeforeCommand"] == 100
        assert payload["PlayerNickname"] == "Hero"
        assert payload["UID"] == "123456789"
        assert payload["status"] == 1
        assert payload["detail"] == "external=7 local=not_needed total=7"
        assert payload["external_api"]["used"] is True
        assert payload["external_api"]["skipped_local"] is False

    def test_zero_total_status_two(self):
        payload = app._like_payload(
            "1", "P", 0, 0, 0, None, None,
            {"used": False, "given": 0}, "local=not_needed total=0",
        )
        assert payload["status"] == 2
        assert payload["external_api"]["used"] is False
        assert payload["external_api"]["added"] == 0


class TestValidateJobPayload(unittest.TestCase):
    def test_valid_full(self):
        fields, err = app._validate_job_payload({
            "uid": "123456789", "server": "pk", "name": "nightly",
            "kind": "daily", "interval_minutes": 120, "daily_time": "19:45:30",
            "max_runs": 10, "enabled": True, "note": "hello",
        })
        assert err is None
        assert fields == {
            "uid": "123456789", "server": "PK", "name": "nightly",
            "kind": "daily", "interval_minutes": 120, "daily_time": "19:45:30",
            "max_runs": 10, "enabled": 1, "note": "hello",
        }

    def test_server_normalized_upper(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "ind"})
        assert err is None
        assert fields["server"] == "IND"

    def test_bad_uid(self):
        fields, err = app._validate_job_payload({"uid": "123", "server": "PK"})
        assert fields is None
        assert err[1] == 400

    def test_bad_server(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "XX"})
        assert fields is None
        assert err[1] == 400

    def test_bad_kind(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "kind": "weekly"})
        assert fields is None
        assert err[1] == 400

    def test_interval_out_of_range(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "interval_minutes": 0})
        assert fields is None
        assert err[1] == 400
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "interval_minutes": 4321})
        assert fields is None
        assert err[1] == 400

    def test_bad_daily_time(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "daily_time": "25:00"})
        assert fields is None
        assert err[1] == 400

    def test_bad_max_runs(self):
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "max_runs": -1})
        assert fields is None
        assert err[1] == 400
        fields, err = app._validate_job_payload({"uid": "123456789", "server": "PK", "max_runs": 10001})
        assert fields is None
        assert err[1] == 400

    def test_partial_without_required_is_empty(self):
        fields, err = app._validate_job_payload({}, partial=True)
        assert fields == {}
        assert err is None

    def test_name_and_note_truncated(self):
        fields, err = app._validate_job_payload({
            "uid": "123456789", "server": "PK",
            "name": "x" * 100, "note": "y" * 300,
        })
        assert err is None
        assert len(fields["name"]) == 60
        assert len(fields["note"]) == 200


class TestExecuteLike(unittest.TestCase):
    def test_no_accounts_returns_status_zero(self):
        # No account_*.txt files exist in the workspace, so the pipeline
        # falls through to the "no accounts" branch without touching tokens.
        ok, data = app.execute_like("123456789", "PK", source="manual", ip="1.2.3.4")
        assert ok is False
        assert data["status"] == 0
        assert "No accounts found" in data["error"]
        app.store.record_history.assert_called()

    def test_finish_with_external_only(self):
        external = {
            "added": 11, "before": 50, "after": 61,
            "player": {"uid": "123456789", "region": "PK", "nickname": "Ace"},
            "message": "done",
        }
        ok, payload = app._finish_with_external_only(
            "123456789", "PK", "job", 3, "2.2.2.2", external, "skipped",
        )
        assert ok is True
        assert payload["LikesGivenByAPI"] == 11
        assert payload["status"] == 1
        assert payload["external_api"]["skipped_local"] is False  # 11 <= LIKE_API_SKIP_THRESHOLD
        app.store.record_history.assert_called()
        call_kwargs = app.store.record_history.call_args.kwargs
        assert call_kwargs["ok"] == 1
        assert call_kwargs["source"] == "job"
        assert call_kwargs["job_id"] == 3
        assert call_kwargs["ip"] == "2.2.2.2"
