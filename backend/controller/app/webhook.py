"""GitHub App webhook ingress for workflow_job.

Signature verification happens before the body is parsed. Idempotency is
database-backed so it survives a controller restart.
"""
import hashlib
import hmac
import json
from datetime import datetime, timezone

from docker.errors import ImageNotFound
from flask import Blueprint, abort, jsonify, redirect, request

from app import database, execution_log
from app.metrics import RUNNER_FAILURES, WEBHOOKS
from app.platform_config import logger, settings
from app.runners import start_runner

bp = Blueprint("webhook", __name__)


def verify_signature(body: bytes, supplied: str, secret: str = "") -> bool:
    if not supplied:
        return False
    secret = secret or settings().webhook_secret
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


@bp.get("/github/webhook")
def github_webhook_get():
    """Redirect browser GET requests away from webhook ingress to the control plane."""
    return redirect("/", code=302)


@bp.post("/github/webhook")
def github_webhook():
    body = request.get_data()
    if not verify_signature(body, request.headers.get("X-Hub-Signature-256", "")):
        # Deliberately terse: never echo the supplied signature or the body.
        logger.warning("webhook_signature_rejected", extra={"component": "webhook"})
        abort(401)

    event = request.headers.get("X-GitHub-Event", "unknown")
    delivery = request.headers.get("X-GitHub-Delivery", "")

    try:
        payload = json.loads(body.decode("utf-8"))
    except ValueError:
        WEBHOOKS.labels(event, "unknown", "malformed").inc()
        return jsonify({"ignored": True, "reason": "malformed_json"}), 400

    action = payload.get("action", "unknown")

    if event != "workflow_job":
        WEBHOOKS.labels(event, action, "ignored").inc()
        return jsonify({"ignored": True, "reason": "unsupported_event"})

    if not database.claim_delivery(delivery, event, action):
        WEBHOOKS.labels(event, action, "duplicate").inc()
        return jsonify({"ignored": True, "reason": "duplicate_delivery"})

    job = payload.get("workflow_job", {}) or {}
    repository = (payload.get("repository") or {}).get("full_name", "")

    if action == "queued":
        sender = (payload.get("sender") or {}).get("login", "")
        metadata = {
            "actor": (job.get("triggering_actor") or {}).get("login") or sender,
            "workflow_name": job.get("workflow_name", ""),
            "head_branch": job.get("head_branch", ""),
            "head_sha": job.get("head_sha", ""),
            "queued_at": job.get("created_at", ""),
        }
        return _handle_queued(job, delivery, repository, event, action, metadata=metadata)
    if action in ("in_progress", "completed"):
        return _handle_lifecycle(job, action, event)

    WEBHOOKS.labels(event, action, "ignored").inc()
    return jsonify({"ignored": True, "reason": "unsupported_action", "action": action})


def _handle_queued(job, delivery, repository, event, action, metadata=None):
    try:
        result = start_runner(job, delivery, repository, metadata=metadata)
        WEBHOOKS.labels(
            event, action, "started" if result.get("started") else "capacity_or_filter"
        ).inc()
        execution_id = result.get("execution_id")
        if execution_id:
            execution_log.append(
                execution_id, "webhook", "queued event handled",
                started=result.get("started"), reason=result.get("reason"),
                repository=repository, delivery_id=delivery,
            )
        return jsonify(result), 202 if result.get("started") else 200
    except ImageNotFound:
        RUNNER_FAILURES.labels(group="unknown", reason="image_not_found").inc()
        logger.error("runner_image_not_found", extra={"component": "provisioning"})
        return jsonify({"started": False, "reason": "runner_image_not_found"}), 500
    except Exception as exc:
        RUNNER_FAILURES.labels(group="unknown", reason=type(exc).__name__).inc()
        logger.exception("runner_start_failed", extra={"component": "provisioning"})
        return jsonify({"started": False, "reason": "internal_error"}), 500


def _handle_lifecycle(job, action, event):
    """Advance the execution record when GitHub reports the job running or done.

    Correlated by github_job_id: the queued handler recorded it, and this event
    carries the same id even though runner_group_name is only populated now.
    """
    job_id = job.get("id")
    record = database.find_execution_by_job(job_id) if job_id else None
    if not record:
        WEBHOOKS.labels(event, action, "no_matching_execution").inc()
        return jsonify({"ignored": True, "reason": "no_matching_execution"})

    execution_id = record["execution_id"]
    now = datetime.now(timezone.utc)

    if action == "in_progress":
        database.update_execution(execution_id, state="running", job_started_at=now)
        execution_log.append(execution_id, "execution", "job started on runner",
                             runner_name=job.get("runner_name"))
    else:
        conclusion = job.get("conclusion") or "unknown"
        started = record.get("job_started_at") or record.get("created_at")
        duration = int((now - started).total_seconds()) if started else None
        database.update_execution(
            execution_id,
            state="completed" if conclusion == "success" else "failed",
            failure_reason=None if conclusion == "success" else conclusion,
            completed_at=now, duration_seconds=duration,
        )
        execution_log.append(execution_id, "execution", "job finished",
                             conclusion=conclusion, duration_seconds=duration)

    WEBHOOKS.labels(event, action, "recorded").inc()
    return jsonify({"recorded": True, "execution_id": execution_id, "action": action})
