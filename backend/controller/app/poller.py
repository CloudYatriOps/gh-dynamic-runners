"""Outbound GitHub polling: replaces the inbound workflow_job webhook.

Controller only ever initiates requests to GitHub (github_client, all reused
as-is); GitHub never needs a path back in. Dedup uses the same
database.find_execution_by_job the webhook's in_progress/completed handler
already relies on, so a controller restart never reprovisions a job it
already started - it just re-polls repos and skips jobs with a record.
"""
from datetime import datetime, timezone
import threading

from app import database
from app.github_client import list_installation_repos, list_jobs_for_run, list_queued_runs
from app.platform_config import logger, settings
from app.runners import client_, start_runner

stop_event = threading.Event()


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
                    if state == "completed":
                        continue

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

                    # If the execution is actively provisioning/starting, give it at least 60s before considering it stuck
                    created_at = existing.get("created_at")
                    if created_at and state in ("provisioning", "starting"):
                        now_utc = datetime.now(timezone.utc)
                        if isinstance(created_at, datetime):
                            elapsed = (now_utc - (created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc))).total_seconds()
                        else:
                            elapsed = 999.0
                        if elapsed < 60.0:
                            # Still within startup/image-pull grace period, don't duplicate
                            continue

                    # If container is not active, reconcile up to 3 times
                    retries = int(existing.get("retry_count") or 0)
                    if retries < 3:
                        logger.warning("poll_reconciling_stuck_queued_job", extra={
                            "component": "poller", "github_job_id": job_id, "retry_count": retries + 1,
                        })
                        database.update_execution(existing["execution_id"], retry_count=retries + 1)
                        database.audit("poller", "queued_job_reprovision_retry", target=str(job_id),
                                       detail={"retry_count": retries + 1, "repository": full_name})
                    else:
                        continue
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
