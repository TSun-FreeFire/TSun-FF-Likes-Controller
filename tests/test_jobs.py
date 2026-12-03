"""Unit tests for the jobs scheduler helpers, using only the standard library.

store is imported for real but every database call is patched out, so no
database or network is required.
"""
import sys
import os
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)

from tests.stubs import install_runtime_stubs

for _name in ("store", "jobs"):
    sys.modules.pop(_name, None)

install_runtime_stubs()

import jobs  # noqa: E402
import store  # noqa: E402


class FakeThread:
    """Runs the target synchronously when start() is called."""

    def __init__(self, target=None, args=(), daemon=None):
        self._target = target
        self._args = args

    def start(self):
        self._target(*self._args)


def _job(job_id, enabled=1, expires_at=None):
    return {"id": job_id, "uid": "123456789", "server": "PK",
            "name": f"job{job_id}", "enabled": enabled,
            "expires_at": expires_at}


class TestRunAllJobsNow(unittest.TestCase):
    def tearDown(self):
        jobs._RUN_ALL_ACTIVE = False

    def test_queues_only_active_jobs_and_reports_skips(self):
        all_jobs = [
            _job(1),                                   # active -> queued
            _job(2, expires_at=1.0),                   # expired -> skipped
            _job(3, enabled=0),                        # paused -> ignored
            _job(4),                                   # running -> skipped
        ]
        captured = {}

        def fake_worker(queued):
            captured["ids"] = [j["id"] for j in queued]
            jobs._RUN_ALL_ACTIVE = False

        with patch.object(store, "list_jobs", return_value=all_jobs), \
                patch.object(jobs, "is_running", side_effect=lambda jid: jid == 4), \
                patch.object(jobs, "_run_all_worker", fake_worker), \
                patch.object(jobs.threading, "Thread", FakeThread):
            started, skipped, error = jobs.run_all_jobs_now()

        assert error is None
        assert started == [1]
        assert captured["ids"] == [1]
        assert {s["id"] for s in skipped} == {2, 4}

    def test_no_active_jobs_is_an_error(self):
        with patch.object(store, "list_jobs", return_value=[_job(1, enabled=0)]):
            started, skipped, error = jobs.run_all_jobs_now()
        assert started == []
        assert error == "no active jobs to run"

    def test_second_run_all_is_refused_while_one_is_active(self):
        jobs._RUN_ALL_ACTIVE = True
        started, skipped, error = jobs.run_all_jobs_now()
        assert started == []
        assert error == "a run-all is already in progress"


if __name__ == "__main__":
    unittest.main()
