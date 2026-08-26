"""Operator API consumed by the frontend.

Every mutating route requires a bearer token. Authorization is enforced here,
server-side - the frontend hiding a control is not authorization.
"""
import functools
import hmac
import os
from typing import Callable

from docker.errors import DockerException
from flask import Blueprint, jsonify, request

from app import database, execution_log, github_client, runners
from app.platform_config import ConfigError, platform, settings
from app.redact import redact

bp = Blueprint("api", __name__)

VERSION = os.getenv("CONTROLLER_VERSION", "dev")
GIT_SHA = os.getenv("CONTROLLER_GIT_SHA", "unknown")


def admin_token() -> str:
    return os.getenv("ADMIN_API_TOKEN", "")


def require_admin(func: Callable) -> Callable:
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        expected = admin_token()
        if not expected:
            # Fail closed: an unset token disables mutation rather than
            # silently allowing anonymous writes.
            return jsonify({"error": "admin_api_disabled",
                            "detail": "ADMIN_API_TOKEN is not configured"}), 503
        supplied = request.headers.get("Authorization", "")
        prefix = "Bearer "
        if not supplied.startswith(prefix) or not hmac.compare_digest(supplied[len(prefix):], expected):
            return jsonify({"error": "unauthorized"}), 401
        return func(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# Health, status, metrics-adjacent
# --------------------------------------------------------------------------


@bp.get("/healthz")
def healthz():
    """Liveness. Degraded rather than failed when a dependency is down, so an
    operator can tell 'controller broken' from 'Docker broken'."""
    docker_ok, docker_reason = True, None
    try:
        runners.client_().ping()
    except DockerException as exc:
        docker_ok, docker_reason = False, type(exc).__name__

    db = database.health()
    status = "ok" if docker_ok and (not db.get("configured") or db.get("connected")) else "degraded"
    body = {
        "status": status,
        "version": VERSION,
        "git_sha": GIT_SHA,
        "docker": {"available": docker_ok, "reason": docker_reason},
        "database": db,
    }
    return jsonify(body), 200 if status == "ok" else 503


@bp.get("/api/status")
def status():
    try:
        cfg = platform()
        config_status = {
            "loaded": True,
            "dynamic_label": cfg.dynamic_label,
            "group_prefix": cfg.group_prefix,
            "default_group": cfg.default_group or "(GitHub's default group)",
            "profiles": sorted(cfg.profiles),
            "configured_groups": sorted(cfg.groups),
            "max_runners_total": cfg.max_runners_total,
        }
    except ConfigError as exc:
        config_status = {"loaded": False, "error": str(exc)}

    return jsonify({
        "version": VERSION,
        "git_sha": GIT_SHA,
        "github_app": github_client.verify_app_credentials(),
        "database": database.health(),
        "docker": {"available": runners.active_summary()["available"]},
        "config": config_status,
        "webhook": {"configured": bool(settings().webhook_secret)},
        "admin_api": {"enabled": bool(admin_token())},
    })


@bp.get("/api/dashboard")
def dashboard():
    counts = database.state_counts()
    live = runners.active_summary()
    return jsonify({
        "execution_states": counts,
        "queued": counts.get("provisioning", 0),
        "running": counts.get("running", 0),
        "completed": counts.get("completed", 0),
        "failed": counts.get("failed", 0),
        "runners": live["runners"],
        "docker_available": live["available"],
    })


# --------------------------------------------------------------------------
# Executions and logs
# --------------------------------------------------------------------------


@bp.get("/api/executions")
def list_executions():
    state = request.args.get("state") or None
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"executions": redact(database.list_executions(limit=limit, state=state))})


@bp.get("/api/executions/<execution_id>")
def get_execution(execution_id):
    record = database.get_execution(execution_id)
    if not record:
        return jsonify({"error": "not_found"}), 404
    return jsonify(redact(record))


@bp.get("/api/executions/<execution_id>/logs")
def execution_logs(execution_id):
    return jsonify({
        "execution_id": execution_id,
        "logs": {c: execution_log.read_log(execution_id, c) for c in execution_log.CATEGORIES},
    })


@bp.get("/api/executions/<execution_id>/logs/<category>")
def execution_log_one(execution_id, category):
    if category not in execution_log.CATEGORIES:
        return jsonify({"error": "unknown_category", "known": list(execution_log.CATEGORIES)}), 400
    return jsonify({
        "execution_id": execution_id,
        "category": category,
        "content": execution_log.read_log(execution_id, category),
    })


@bp.get("/api/runners")
def list_runners():
    return jsonify(runners.active_summary())


# --------------------------------------------------------------------------
# Configuration: groups, profiles, capacity
# --------------------------------------------------------------------------


@bp.get("/api/config")
def get_config():
    """The effective runner model. Never includes secrets - profiles and
    credential *names* only, never credential contents."""
    try:
        cfg = platform()
    except ConfigError as exc:
        return jsonify({"error": "config_error", "detail": str(exc)}), 500
    overrides = database.get_capacity_overrides()
    return jsonify({
        "dynamic_label": cfg.dynamic_label,
        "label_prefixes": {"group": cfg.group_prefix},
        "default_group": cfg.default_group,
        "max_runners_total": cfg.max_runners_total,
        "defaults": {
            "max_runners": cfg.default_max_runners,
            "min_runners": cfg.default_min_runners,
            "profile": cfg.default_profile,
        },
        "profiles": [
            {
                "name": p.name, "image": p.image,
                "required_credentials": p.required_credentials,
                "optional_credentials": p.optional_credentials,
                "cpu_limit": p.cpu_limit, "memory_limit": p.memory_limit,
                "pids_limit": p.pids_limit,
            }
            for p in cfg.profiles.values()
        ],
        "groups": [
            {"name": g.name, "max_runners": g.max_runners,
             "min_runners": g.min_runners, "profile": g.profile}
            for g in cfg.groups.values()
        ],
        "credentials": [
            {"name": c.name, "target": c.target, "mode": c.mode, "available": c.available()}
            for c in cfg.credentials.values()
        ],
        "capacity_overrides": overrides,
    })


@bp.get("/api/capacity")
def get_capacity():
    return jsonify({"overrides": database.get_capacity_overrides()})


@bp.put("/api/capacity")
@require_admin
def put_capacity():
    body = request.get_json(silent=True) or {}
    scope = str(body.get("scope", "")).strip()
    if not scope:
        return jsonify({"error": "scope_required"}), 400
    try:
        min_runners = int(body.get("min_runners", 0))
        max_runners = int(body.get("max_runners"))
    except (TypeError, ValueError):
        return jsonify({"error": "min_runners and max_runners must be integers"}), 400

    # Server-side validation: the frontend never gets to bypass these.
    if min_runners < 0 or max_runners < 0:
        return jsonify({"error": "values must not be negative"}), 400
    if min_runners > max_runners:
        return jsonify({"error": "min_runners cannot exceed max_runners"}), 400
    if max_runners > 100:
        return jsonify({"error": "max_runners exceeds the hard ceiling of 100"}), 400

    database.set_capacity_override(scope, min_runners, max_runners)
    database.audit("admin_api", "capacity_changed", target=scope,
                   detail={"min_runners": min_runners, "max_runners": max_runners})
    return jsonify({"scope": scope, "min_runners": min_runners, "max_runners": max_runners})


# --------------------------------------------------------------------------
# Cleanup schedules
# --------------------------------------------------------------------------


@bp.get("/api/schedules")
def get_schedules():
    return jsonify({"schedules": database.list_schedules(), "runs": database.list_cleanup_runs(limit=20)})


@bp.put("/api/schedules")
@require_admin
def put_schedule():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    if not name:
        return jsonify({"error": "name_required"}), 400
    try:
        idle = int(body.get("idle_threshold_secs", 1800))
        interval = int(body.get("interval_secs", 900))
    except (TypeError, ValueError):
        return jsonify({"error": "thresholds must be integers"}), 400
    if idle < 60 or interval < 60:
        return jsonify({"error": "idle_threshold_secs and interval_secs must be at least 60"}), 400
    if idle > 86400 or interval > 86400:
        return jsonify({"error": "values must not exceed 86400 seconds"}), 400

    enabled = bool(body.get("enabled", True))
    database.upsert_schedule(name, enabled, idle, interval)
    database.audit("admin_api", "schedule_changed", target=name,
                   detail={"enabled": enabled, "idle_threshold_secs": idle, "interval_secs": interval})
    return jsonify({"name": name, "enabled": enabled,
                    "idle_threshold_secs": idle, "interval_secs": interval})


@bp.delete("/api/schedules/<name>")
@require_admin
def remove_schedule(name):
    database.delete_schedule(name)
    database.audit("admin_api", "schedule_deleted", target=name)
    return jsonify({"deleted": name})


@bp.post("/api/cleanup/run")
@require_admin
def run_cleanup():
    body = request.get_json(silent=True) or {}
    try:
        idle = int(body.get("idle_threshold_secs", 1800))
    except (TypeError, ValueError):
        return jsonify({"error": "idle_threshold_secs must be an integer"}), 400
    if idle < 60:
        return jsonify({"error": "idle_threshold_secs must be at least 60"}), 400
    try:
        result = runners.cleanup_idle(idle)
    except DockerException as exc:
        return jsonify({"error": "docker_unavailable", "detail": type(exc).__name__}), 503
    database.audit("admin_api", "manual_cleanup", result="ok", detail=result)
    return jsonify(result)


@bp.get("/api/audit")
def get_audit():
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"events": redact(database.list_audit(limit=limit))})
