import hashlib
import hmac
import json
import threading
import time
from typing import Dict

from docker.errors import DockerException, ImageNotFound
from flask import Flask, abort, jsonify, request

from app.config import S, SUPPORTED_GROUPS, logger
from app.metrics import RUNNER_FAILURES, WEBHOOKS
from app.runners import client_, dynamic_containers, start_runner

seen_deliveries: Dict[str, float] = {}
seen_lock = threading.Lock()


def verify_signature(body: bytes, supplied: str) -> bool:
    if not supplied:
        return False
    expected = "sha256=" + hmac.new(S.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


def is_duplicate(delivery: str) -> bool:
    now = time.time()
    with seen_lock:
        expired = [key for key, stamp in seen_deliveries.items() if now - stamp > 86400]
        for key in expired:
            seen_deliveries.pop(key, None)
        if delivery in seen_deliveries:
            return True
        seen_deliveries[delivery] = now
    return False


def register_routes(app: Flask) -> None:
    """Attach /healthz and /github/webhook to app. Kept separate from app
    creation so this module never imports app.main, closing off a cycle."""

    @app.get("/healthz")
    def healthz():
        try:
            client_().ping()
            return jsonify({"status": "ok", "active": len(dynamic_containers()), "groups": sorted(SUPPORTED_GROUPS)})
        except DockerException:
            return jsonify({"status": "degraded", "reason": "docker_unavailable"}), 503

    @app.post("/github/webhook")
    def webhook():
        body = request.get_data()
        if not verify_signature(body, request.headers.get("X-Hub-Signature-256", "")):
            abort(401)
        event = request.headers.get("X-GitHub-Event", "unknown")
        delivery = request.headers.get("X-GitHub-Delivery", "")
        payload = json.loads(body.decode("utf-8"))
        action = payload.get("action", "unknown")
        if delivery and is_duplicate(delivery):
            WEBHOOKS.labels(event, action, "duplicate").inc()
            return jsonify({"ignored": True, "reason": "duplicate_delivery"})
        if event != "workflow_job" or action != "queued":
            WEBHOOKS.labels(event, action, "ignored").inc()
            return jsonify({"ignored": True, "reason": "unsupported_event_or_action"})
        try:
            result = start_runner(payload.get("workflow_job", {}), delivery)
            WEBHOOKS.labels(event, action, "started" if result.get("started") else "capacity_or_filter").inc()
            return jsonify(result), 202 if result.get("started") else 200
        except ImageNotFound:
            RUNNER_FAILURES.labels(group="unknown", reason="image_not_found").inc()
            return jsonify({"started": False, "reason": "runner_image_not_found"}), 500
        except Exception as exc:
            RUNNER_FAILURES.labels(group="unknown", reason=type(exc).__name__).inc()
            logger.exception("runner_start_failed")
            return jsonify({"started": False, "reason": "internal_error"}), 500
