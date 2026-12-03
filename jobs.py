"""Cron-style job scheduler for like jobs.

Runs a daemon thread that ticks every few seconds, picks up due jobs from the
store and executes them in worker threads (one at a time per job, globally
capped). Results land in job_logs + history via app.execute_like.
"""
import threading
import time

import store

TICK_SECONDS = 10
MAX_PARALLEL_JOBS = 2

_STARTED = False
_START_LOCK = threading.Lock()

_RUNNING = set()
_RUNNING_LOCK = threading.Lock()

def log_event(msg, level="info"):
    store.record_event(msg, level, src="sched")
    print(f"⚙️ [scheduler] {msg}")


def is_running(job_id):
    with _RUNNING_LOCK:
        return job_id in _RUNNING


def running_ids():
    with _RUNNING_LOCK:
        return list(_RUNNING)


def _execute_job(job, manual=False):
    """Run one like job end-to-end and persist the outcome."""
    # Lazy import: app.py imports this module at boot, so importing app at
    # module level here would be circular.
    from app import execute_like, start_token_worker

    job_id = job["id"]
    label = f"#{job_id} {job.get('name') or job['uid']}"
    started = time.time()

    with _RUNNING_LOCK:
        if job_id in _RUNNING:
            log_event(f"{label} skipped — already running", "warn")
            return
        _RUNNING.add(job_id)
    try:
        store.mark_job_started(job_id)
        start_token_worker()
        log_event(f"{label} started ({'manual' if manual else 'scheduled'})")

        ok, data = execute_like(
            uid=job["uid"],
            server_name=job["server"],
            source="job",
            job_id=job_id,
        )
        given = int((data or {}).get("LikesGivenByAPI") or 0)
        duration = time.time() - started

        store.bump_job_runs(job_id)
        store.mark_job_finished(job_id, ok, given)
        store.add_job_log(
            job_id, ok, given, duration,
            (data or {}).get("error")
            or (data or {}).get("detail")
            or f"{job['server']} · UID {job['uid']}",
        )

        refreshed = store.get_job(job_id) or {}
        max_runs = int(refreshed.get("max_runs") or 0)
        runs_done = int(refreshed.get("runs_done") or 0)
        target_likes = int(refreshed.get("target_likes") or 0)
        after_total = int((data or {}).get("LikesafterCommand") or 0)
        expires_at = refreshed.get("expires_at")
        stop_reason = None
        if max_runs > 0 and runs_done >= max_runs:
            stop_reason = f"after {runs_done}/{max_runs} runs"
        elif target_likes > 0 and ok and after_total >= target_likes:
            stop_reason = f"account reached {after_total}/{target_likes} likes"
        elif expires_at and time.time() >= float(expires_at):
            stop_reason = "expiry date reached"
        if stop_reason and refreshed.get("enabled"):
            store.update_job(job_id, enabled=0)
            log_event(f"{label} auto-disabled — {stop_reason}", "warn")

        log_event(
            f"{label} finished in {duration:.1f}s — "
            f"{'+' + str(given) + ' likes' if ok else 'failed: ' + str((data or {}).get('error', 'unknown'))}",
            "ok" if ok else "error",
        )
    except Exception as e:
        duration = time.time() - started
        store.add_job_log(job_id, False, 0, duration, f"scheduler error: {e}")
        store.mark_job_finished(job_id, False, 0)
        log_event(f"{label} crashed: {e}", "error")
    finally:
        with _RUNNING_LOCK:
            _RUNNING.discard(job_id)


def run_job_now(job_id):
    """Trigger a job immediately from the API (fire and forget)."""
    job = store.get_job(job_id)
    if not job:
        return False, "job not found"
    if job.get("expires_at") and time.time() >= float(job["expires_at"]):
        return False, "job has expired"
    if is_running(job_id):
        return False, "job is already running"
    threading.Thread(target=_execute_job, args=(job, True), daemon=True).start()
    return True, "started"


_RUN_ALL_ACTIVE = False
_RUN_ALL_LOCK = threading.Lock()


def run_all_active():
    """Whether a run-all pass is currently in progress."""
    with _RUN_ALL_LOCK:
        return _RUN_ALL_ACTIVE


def _run_all_worker(jobs):
    """Run the queued jobs one by one (never in parallel) and log a summary."""
    global _RUN_ALL_ACTIVE
    done, failed = 0, 0
    try:
        for job in jobs:
            before = store.get_job(job["id"]) or {}
            _execute_job(before, manual=True)
            after = store.get_job(job["id"]) or {}
            if after.get("last_ok") == 1 and after.get("last_run") != before.get("last_run"):
                done += 1
            else:
                failed += 1
    finally:
        with _RUN_ALL_LOCK:
            _RUN_ALL_ACTIVE = False
        log_event(
            f"run-all finished — {done} succeeded, {failed} failed/skipped",
            "ok" if not failed else "warn",
        )


def run_all_jobs_now():
    """Queue every active (enabled, not expired) job for an immediate run.

    Jobs run sequentially in the background so a run-all never floods the
    like pipeline. Returns (started_ids, skipped, error): ``error`` is a
    string when the request itself was refused (run-all already in
    progress, or no active jobs).
    """
    global _RUN_ALL_ACTIVE
    with _RUN_ALL_LOCK:
        if _RUN_ALL_ACTIVE:
            return [], [], "a run-all is already in progress"
        candidates = []
        skipped = []
        for job in store.list_jobs():
            if not job.get("enabled"):
                continue
            if job.get("expires_at") and time.time() >= float(job["expires_at"]):
                skipped.append({"id": job["id"], "reason": "job has expired"})
            elif is_running(job["id"]):
                skipped.append({"id": job["id"], "reason": "job is already running"})
            else:
                candidates.append(job)
        if not candidates:
            return [], skipped, "no active jobs to run"
        _RUN_ALL_ACTIVE = True
    threading.Thread(target=_run_all_worker, args=(candidates,), daemon=True).start()
    log_event(f"run-all started — {len(candidates)} active job(s) queued")
    return [job["id"] for job in candidates], skipped, None


def _tick():
    for job_id in store.expire_jobs():
        log_event(f"job #{job_id} auto-disabled — expiry date reached", "warn")
    due = store.due_jobs()
    if not due:
        return
    with _RUNNING_LOCK:
        running = len(_RUNNING)
    slots = MAX_PARALLEL_JOBS - running
    for job in due[:max(0, slots)]:
        if is_running(job["id"]):
            continue
        threading.Thread(target=_execute_job, args=(job, False), daemon=True).start()


def _scheduler_loop():
    log_event("scheduler online")
    while True:
        try:
            _tick()
        except Exception as e:
            log_event(f"tick error: {e}", "error")
        time.sleep(TICK_SECONDS)


def start_scheduler():
    global _STARTED
    with _START_LOCK:
        if _STARTED:
            return
        _STARTED = True
    threading.Thread(target=_scheduler_loop, daemon=True).start()
