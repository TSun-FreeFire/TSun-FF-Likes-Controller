"""Unit tests for app.py pure logic, using only the standard library.

Flask, Crypto, protobuf, aiohttp, requests, PyJWT, dotenv, urllib3 and the
project's store/jobs/pb2 modules are stubbed (see tests/stubs.py), so no
database, network or token API is required.
"""
import sys
import os
import time
import unittest
from datetime import datetime, timezone, timedelta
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
    def test_is_midnight_pkt(self):
        ts = app.get_today_midnight_timestamp()
        dt = datetime.fromtimestamp(ts, tz=app.PK_TZ)
        assert dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0
        assert ts <= time.time() < ts + 90000  # a PKT day is 24h (no DST)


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


class TestJobLimitValidation(unittest.TestCase):
    PK = timezone(timedelta(hours=5))

    def test_target_likes_valid(self):
        fields, err = app._validate_job_payload({"target_likes": 10000}, partial=True)
        assert err is None
        assert fields["target_likes"] == 10000

    def test_target_likes_zero_is_unlimited(self):
        fields, err = app._validate_job_payload({"target_likes": 0}, partial=True)
        assert err is None
        assert fields["target_likes"] == 0

    def test_target_likes_negative_rejected(self):
        fields, err = app._validate_job_payload({"target_likes": -1}, partial=True)
        assert fields is None
        assert err[1] == 400

    def test_target_likes_too_big_rejected(self):
        fields, err = app._validate_job_payload({"target_likes": 100000001}, partial=True)
        assert fields is None
        assert err[1] == 400

    def test_target_likes_non_integer_rejected(self):
        fields, err = app._validate_job_payload({"target_likes": "abc"}, partial=True)
        assert fields is None
        assert err[1] == 400

    def test_expires_at_end_of_day_pk(self):
        with patch.object(app.store, "PK_TZ", self.PK):
            fields, err = app._validate_job_payload({"expires_at": "2026-12-31"}, partial=True)
        assert err is None
        expected = datetime(2026, 12, 31, 23, 59, 59, tzinfo=self.PK).timestamp()
        assert fields["expires_at"] == expected

    def test_expires_at_empty_is_none(self):
        for raw in ("", None):
            fields, err = app._validate_job_payload({"expires_at": raw}, partial=True)
            assert err is None
            assert fields["expires_at"] is None

    def test_expires_at_bad_format_rejected(self):
        fields, err = app._validate_job_payload({"expires_at": "31/12/2026"}, partial=True)
        assert fields is None
        assert err[1] == 400


class TestShareView(unittest.TestCase):
    PK = timezone(timedelta(hours=5))

    def test_weekly_bars_replace_monthly(self):
        data = {
            "player": "Hero", "runs": 4, "all_time": 100, "month": 40,
            "weeks": [
                {"key": "2026-11-09", "label": "09 Nov – 15 Nov", "likes": 123, "runs": 3},
                {"key": "2026-11-02", "label": "02 Nov – 08 Nov", "likes": 60, "runs": 1},
            ],
            "days": [{"key": "2026-11-14", "label": "14 Nov", "likes": 10, "runs": 1}],
        }
        with patch.object(app.store, "PK_TZ", self.PK):
            view = app._share_view("123456789", "PK", data)
        assert "week_bars" in view
        assert "month_bars" not in view
        assert view["week_bars"][0]["label"] == "09/11"
        assert view["week_bars"][0]["likes"] == 123
        assert view["week_bars"][0]["full"] == "09 Nov – 15 Nov"
        # Peak week sets 100%, the other is scaled against it.
        assert view["week_bars"][0]["pct"] == 100
        assert view["week_bars"][1]["pct"] == round(60 * 100 / 123)
        assert view["month"] == 40
        assert view["has_data"] is True

    def test_empty_weeks(self):
        with patch.object(app.store, "PK_TZ", self.PK):
            view = app._share_view("123456789", "PK", {"runs": 0})
        assert view["week_bars"] == []
        assert view["has_data"] is False

    def test_avatar_uses_same_origin_proxy(self):
        with patch.object(app.store, "PK_TZ", self.PK), \
             patch.dict(app._PLAYER_INFO_CACHE, {}, clear=True), \
             patch.object(app.requests, "get", side_effect=app.requests.RequestException("down")):
            view = app._share_view("7424529937", "PK", {"runs": 1, "player": "Stored"})
        assert view["avatar"] == "/player-avatar/7424529937"
        assert view["player"] == "Stored"


class TestPlayerInfo(unittest.TestCase):
    class Resp:
        ok = True

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def setUp(self):
        for name, val in (
            ("PLAYER_API_URL", "https://player.test/account?uid={uid}"),
            ("PLAYER_AVATAR_URL", "https://player.test/avatar?uid={uid}"),
            ("PLAYER_BANNER_URL", "https://player.test/banner?uid={uid}"),
        ):
            p = patch.object(app, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_parses_name_avatar_banner(self):
        payload = {"name": "Kaki", "avatar": "https://x/a", "banner": "https://x/b"}
        with patch.dict(app._PLAYER_INFO_CACHE, {}, clear=True), \
             patch.object(app.requests, "get", return_value=self.Resp(payload)) as g:
            info = app._player_info("7424529937")
        assert info["name"] == "Kaki"
        assert info["avatar"] == "https://x/a"
        assert info["banner"] == "https://x/b"
        assert "uid=7424529937" in g.call_args[0][0]

    def test_fallback_on_error(self):
        with patch.dict(app._PLAYER_INFO_CACHE, {}, clear=True), \
             patch.object(app.requests, "get", side_effect=app.requests.RequestException("down")):
            info = app._player_info("7424529937")
        assert info["name"] is None
        assert info["avatar"] == app.PLAYER_AVATAR_URL.format(uid="7424529937")

    def test_cache_hit_skips_refetch(self):
        with patch.dict(app._PLAYER_INFO_CACHE, {}, clear=True), \
             patch.object(app.requests, "get", return_value=self.Resp({"name": "Kaki"})) as g:
            app._player_info("7424529937")
            app._player_info("7424529937")
        assert g.call_count == 1

    def test_players_info_dedups(self):
        with patch.dict(app._PLAYER_INFO_CACHE, {}, clear=True), \
             patch.object(app.requests, "get", return_value=self.Resp({"name": "Kaki"})) as g:
            result = app._players_info(["11111", "11111", "22222"])
        assert set(result) == {"11111", "22222"}
        assert g.call_count == 2

    def test_player_lookup_uid_range_when_provider_configured(self):
        # The Banner identity provider resolves 8-12 digit UIDs only.
        # Outside that range the lookup must error actionably instead
        # of returning a fallback record as if it succeeded — while
        # likes/jobs keep accepting the broader 5-15 digit range.
        for uid in ("1234567", "1234567890123", "12345",
                    "123456789012345"):
            error = app._player_uid_error(uid)
            assert error and "8-12" in error, uid
        for uid in ("12345678", "123456789012"):  # accepted boundaries
            assert app._player_uid_error(uid) is None, uid
        fields, err = app._validate_job_payload(
            {"uid": "12345", "server": "PK"})
        assert err is None and fields["uid"] == "12345"

    def test_player_lookup_range_only_when_provider_configured(self):
        with patch.object(app, "PLAYER_API_URL", ""):
            assert app._player_uid_error("12345") is None

    def test_job_patch_preserve_name(self):
        # Dashboard behavior unchanged: UID change auto-names.
        assert app._should_auto_name({"uid": "87654321"}, {}) is True
        # Patch clients can keep a custom label on a target-only update.
        assert app._should_auto_name(
            {"uid": "87654321"}, {"preserve_name": True}) is False
        # An explicit name always wins; no UID change never auto-names.
        assert app._should_auto_name(
            {"uid": "87654321", "name": "Custom"}, {}) is False
        assert app._should_auto_name({"enabled": 0}, {}) is False


class TestOb56LocalLikes(unittest.TestCase):
    """OB56 rotated the game-API AES key/IV and ReleaseVersion; the old
    OB55 values made GetPlayerPersonalShow return 503/500, so local
    accounts sent 0 likes ("Invalid UID or server")."""

    def test_release_version_is_ob56(self):
        assert app.FF_RELEASE_VERSION == "OB56"

    def test_encrypt_message_uses_ob56_key(self):
        import base64
        assert app.FF_AES_KEY == base64.b64decode("ND4hP0RNRio0VSs6VCQuNA==")
        assert app.FF_AES_IV == base64.b64decode("dHJ1MSplTiF0SUMuYn1qfg==")
        assert app.FF_AES_KEY != b'Yg&tc%DEuh6%Zc^8'

    def test_no_ob55_release_header_left(self):
        source = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
        assert "'ReleaseVersion': \"OB55\"" not in source
        assert "ssl=False" not in source
        assert "verify=False" not in source

    def test_token_api_auth_failure_is_not_invalid_credentials(self):
        class FakeResponse:
            status_code = 401

            def json(self):
                return {"error": "Invalid API key."}

        with patch.object(app.requests, "get", return_value=FakeResponse()):
            token, error = app.fetch_token("12345678", "secret")
        assert token is None
        assert error == "token_api_auth_http_401"
