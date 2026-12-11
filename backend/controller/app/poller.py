"""Outbound GitHub polling: replaces the inbound workflow_job webhook.

Controller only ever initiates requests to GitHub (github_client, all reused
as-is); GitHub never needs a path back in. Dedup uses the same
database.find_execution_by_job the webhook's in_progress/completed handler
already relies on, so a controller restart never reprovisions a job it
already started - it just re-polls repos and skips jobs with a record.

A just-in-time runner is not bound to the job it was started for: GitHub gives
it to ANY queued job whose labels match, usually the oldest. So a runner
started for job B can run job A, exit 0, and leave its execution (recorded
against B) "completed" while B is still queued on GitHub. The job's status on
GitHub is the truth: an execution whose runner exited 0 (recorded "completed",
or "failed" with job_result:... when the job it ran failed) while its job is
still queued is treated as handed off and the job gets a new runner.
"""
from datetime import datetime, timezone
import threading

from app import database
from app.github_client import list_installation_repos, list_jobs_for_run, list_queued_runs
from app.platform_config import logger, settings
from app.runners import client_, start_runner

stop_event = threading.Event()

# Re-provisions allowed after a runner that failed, died or never started.
MAX_STUCK_RETRIES = 3
# Re-provisions allowed after a runner that exited cleanly while its job stayed
# queued (it ran another job). Each such runner served a real job, so this only
# bounds the pathological case of a runner that exits 0 without taking any job.
MAX_HANDOFF_RETRIES = 10
# How long after a runner exits before its still-queued job is re-provisioned:
# covers GitHub's API briefly reporting a job queued after it was picked up.
HANDOFF_GRACE_SECONDS = 30.0
# Startup/image-pull grace for an execution that is still provisioning.
PROVISIONING_GRACE_SECONDS = 60.0


def _seconds_since(value) -> float:
    """Seconds since a DB timestamp; a large number when it is missing or unparseable."""
    if not isinstance(value, datetime):
        return 999.0
    when = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds()


def poll_once() -> dict:
    """One pass over every installed repo's queued runs. Returns a summary."""
    if database.is_provisioning_paused():
        logger.info("poll_skipped_provisioning_paused", extra={"component": "poller"})
        return {"started": 0, "seen": 0, "errors": 0, "paused": True}

    started, seen, errors = 0, 0, 0
    try:
        repos = list_installation_repos()
    except Exception:
        logger.exception("poll_repo_discovery_failed", extra={"component": "poller"})
        return {"started": started, "seen": seen, "errors": 1}

    for repo in repos:
        full_name = repo.get("full_name", "")
        owner, _, name = full_name.partition("/")
        if not owner or not name:
            continue
        try:
            runs = list_queued_runs(owner, name)
        except Exception:
            logger.exception("poll_list_runs_failed", extra={"component": "poller", "repository": full_name})
            errors += 1
            continue

        for run in runs:
            try:
                jobs = list_jobs_for_run(owner, name, run["id"])
            except Exception:
                logger.exception("poll_list_jobs_failed", extra={"component": "poller", "repository": full_name})
                errors += 1
                continue

            actor = (run.get("triggering_actor") or run.get("actor") or {}).get("login", "")
            workflow_name = run.get("name", "")
            head_branch = run.get("head_branch", "")
            head_sha = run.get("head_sha", "")
            run_created_at = run.get("created_at")

            for job in jobs:
                if job.get("status") != "queued":
                    continue
                seen += 1
                job_id = job.get("id")
                existing = database.find_execution_by_job(job_id) if job_id else None
                if existing:
                    state = existing.get("state")
                    retries = int(existing.get("retry_count") or 0)

                    # A runner that exited 0 ran some job to its end, whether that
                    # job passed ("completed") or failed ("failed", job_result:...).
                    ran_a_job = state == "completed" or (state == "failed" and existing.get("exit_code") == 0)
                    if ran_a_job:
                        # The runner exited cleanly, yet GitHub still lists this
                        # job as queued: GitHub gave that runner to another job.
                        if _seconds_since(existing.get("completed_at")) < HANDOFF_GRACE_SECONDS:
                            continue
                        if retries >= MAX_HANDOFF_RETRIES:
                            continue
                        logger.warning("poll_reprovisioning_handed_off_job", extra={
                            "component": "poller", "github_job_id": job_id, "retry_count": retries + 1,
                            "previous_runner": existing.get("runner_name"),
                        })
                        database.update_execution(existing["execution_id"], retry_count=retries + 1)
                        database.audit("poller", "queued_job_runner_taken_by_another_job", target=str(job_id),
                                       detail={"retry_count": retries + 1, "repository": full_name,
                                               "previous_runner": existing.get("runner_name") or ""})
                    else:
                        container_id = existing.get("container_id")
                        container_active = False
                        if container_id:
                            try:
                                c = client_().containers.get(container_id)
                                container_active = c.status in ("running", "created", "restarting")
                            except Exception:
                                container_active = False

                        if container_active:
                            continue

                        # Give an execution that is still provisioning/starting its
                        # startup/image-pull grace period before calling it stuck.
                        if (existing.get("created_at") and state in ("provisioning", "starting")
                                and _seconds_since(existing.get("created_at")) < PROVISIONING_GRACE_SECONDS):
                            continue

                        # The container is gone without running the job: reconcile, bounded.
                        if retries >= MAX_STUCK_RETRIES:
                            continue
                        logger.warning("poll_reconciling_stuck_queued_job", extra={
                            "component": "poller", "github_job_id": job_id, "retry_count": retries + 1,
                        })
                        database.update_execution(existing["execution_id"], retry_count=retries + 1)
                        database.audit("poller", "queued_job_reprovision_retry", target=str(job_id),
                                       detail={"retry_count": retries + 1, "repository": full_name})
                try:
                    job_actor = (job.get("triggering_actor") or {}).get("login") or actor
                    metadata = {
                        "actor": job_actor,
                        "workflow_name": job.get("workflow_name") or workflow_name,
                        "head_branch": job.get("head_branch") or head_branch,
                        "head_sha": job.get("head_sha") or head_sha,
                        "queued_at": job.get("created_at") or run_created_at,
                        "retry_count": int(existing.get("retry_count") or 0) + 1 if existing else 0,
                    }
                    logger.info("poll_dispatching_runner", extra={
                        "component": "poller", "repository": full_name, "github_job_id": job_id, "labels": job.get("labels"),
                    })
                    result = start_runner(job, delivery="", repository=full_name, metadata=metadata)
                    logger.info("poll_runner_dispatched", extra={
                        "component": "poller", "github_job_id": job_id, "result": result,
                    })
                    if result.get("started"):
                        started += 1
                    elif result.get("reason") not in ("no_matching_capability_tag", "group_disabled"):
                        errors += 1
                except Exception:
                    logger.exception("poll_start_runner_failed", extra={
                        "component": "poller", "repository": full_name, "github_job_id": job_id,
                    })
                    errors += 1

    return {"started": started, "seen": seen, "errors": errors}


def poller() -> None:
    """Background loop. Mirrors app.runners.reaper's shape/stop_event pattern."""
    s = settings()
    if not s.poll_enabled:
        logger.info("poller_disabled", extra={"component": "poller"})
        return
    logger.info("poller_started", extra={"component": "poller", "interval": s.poll_interval})
    while not stop_event.is_set():
        try:
            summary = poll_once()
            logger.info("poll_cycle_complete", extra={"component": "poller", **summary})
        except Exception:
            logger.exception("poll_cycle_failed", extra={"component": "poller"})
        stop_event.wait(s.poll_interval)
