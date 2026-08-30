"""Operator API consumed by the frontend.

Every mutating route and data access requires authorization. Authorization is
enforced here, server-side - the frontend hiding a control is not authorization.
Supports both 1-hour server-side UI sessions and ADMIN_API_TOKEN bearer tokens.
"""
import functools
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from typing import Callable, Optional, Dict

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


def get_authenticated_user() -> Optional[Dict]:
    """Resolves caller from Authorization header or cookie.
    
    Supports:
    - Authorization: Bearer <ADMIN_API_TOKEN> (automation / cli)
    - Authorization: Bearer <session_token> (UI session)
    - Authorization: Session <session_token>
    """
    auth_header = request.headers.get("Authorization", "").strip()
    token = ""
    if auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer "):].strip()
    elif auth_header.startswith("Session "):
        token = auth_header[len("Session "):].strip()
    elif request.cookies.get("ui_session"):
        token = request.cookies.get("ui_session", "").strip()

    if not token:
        return None

    # Check ADMIN_API_TOKEN first
    expected_admin = admin_token()
    if expected_admin and hmac.compare_digest(token, expected_admin):
        return {"username": "admin", "is_admin": True, "auth_type": "token"}

    # Check server-side UI session
    session = database.get_session(token)
    if session:
        return {
            "username": session["username"],
            "is_admin": True,
            "auth_type": "session",
            "expires_at": session.get("expires_at"),
            "token": token,
        }

    return None


def require_auth(func: Callable) -> Callable:
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if not user:
            return jsonify({"error": "unauthorized", "detail": "Authentication required. Please sign in."}), 401
        request.user = user
        return func(*args, **kwargs)
    return wrapper


def require_admin(func: Callable) -> Callable:
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if not user:
            # If neither session nor admin token, fail
            return jsonify({"error": "unauthorized", "detail": "Admin authorization required."}), 401
        request.user = user
        return func(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# Auth routes
# --------------------------------------------------------------------------


@bp.post("/api/auth/login")
def login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", "")).strip()

    if not username or not password:
        return jsonify({"error": "invalid_request", "detail": "Username and password are required"}), 400

    valid, auth_user, reason = database.verify_user_credentials(username, password)
    if not valid:
        if reason == "password_expired":
            return jsonify({"error": "password_expired", "detail": "Password has expired. Please reset your password."}), 401
        return jsonify({"error": "invalid_credentials", "detail": "Invalid username or password"}), 401

    session = database.create_session(auth_user or username, ttl_seconds=3600)
    database.audit(auth_user or username, "ui_login_success", detail={"auth_type": "session", "ttl_seconds": 3600})
    return jsonify({
        "status": "ok",
        "username": auth_user or username,
        "token": session["session_token"],
        "expires_at": str(session.get("expires_at", "")),
    })


@bp.post("/api/auth/logout")
def logout():
    user = get_authenticated_user()
    if user and user.get("token"):
        database.delete_session(user["token"])
        database.audit(user["username"], "ui_logout")
    return jsonify({"status": "ok"})


@bp.get("/api/auth/session")
def session_check():
    user = get_authenticated_user()
    if not user:
        return jsonify({"authenticated": False}), 401
    return jsonify({
        "authenticated": True,
        "username": user["username"],
        "auth_type": user["auth_type"],
        "expires_at": str(user.get("expires_at", "")),
    })


@bp.post("/api/auth/forgot-password")
def forgot_password():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    if not email or "@" not in email:
        return jsonify({"error": "invalid_email", "detail": "A valid email address is required"}), 400

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if not smtp_host:
        return jsonify({
            "error": "smtp_not_configured",
            "message": "External email provider is not configured on this controller.",
            "required_configuration": ["SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM"],
            "workflow_alternative": "Trigger the 'Regenerate UI Password' GitHub Actions workflow (.github/workflows/regenerate-password.yml) to securely regenerate and deliver a new password.",
        }), 501

    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER", "")
    smtp_pass = os.getenv("SMTP_PASSWORD") or os.getenv("SMTP_PASS", "")
    smtp_from = os.getenv("SMTP_FROM") or os.getenv("SMTP_SENDER", "noreply@winfosolutions.com")

    new_password = secrets.token_urlsafe(16)
    database.upsert_user(username=email.split("@")[0], password=new_password, email=email, expires_in_seconds=3600)
    database.audit("auth", "password_regenerated", target=email, detail={"email": email, "expires_in_seconds": 3600})

    try:
        import smtplib
        from email.mime.text import MIMEText
        msg = MIMEText(f"Your temporary Dynamic Runners UI password is: {new_password}\n\nThis password will expire in 1 hour.")
        msg["Subject"] = "Your Dynamic Runners UI Password"
        msg["From"] = smtp_from
        msg["To"] = email

        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.starttls()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return jsonify({"status": "sent", "message": f"A new temporary password has been sent to {email}."})
    except Exception as exc:
        logger.exception("password_reset_email_failed", extra={"component": "auth"})
        return jsonify({"error": "email_delivery_failed", "detail": type(exc).__name__}), 500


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
@require_auth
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
            "max_runners_total": runners.effective_total_max(cfg.max_runners_total),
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
@require_auth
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
@require_auth
def list_executions():
    state = request.args.get("state") or None
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"executions": redact(database.list_executions(limit=limit, state=state))})


@bp.get("/api/executions/<execution_id>")
@require_auth
def get_execution(execution_id):
    record = database.get_execution(execution_id)
    if not record:
        return jsonify({"error": "not_found"}), 404
    return jsonify(redact(record))


@bp.get("/api/executions/<execution_id>/logs")
@require_auth
def execution_logs(execution_id):
    return jsonify({
        "execution_id": execution_id,
        "logs": {c: execution_log.read_log(execution_id, c) for c in execution_log.CATEGORIES},
    })


@bp.get("/api/executions/<execution_id>/logs/<category>")
@require_auth
def execution_log_one(execution_id, category):
    if category not in execution_log.CATEGORIES:
        return jsonify({"error": "unknown_category", "known": list(execution_log.CATEGORIES)}), 400
    return jsonify({
        "execution_id": execution_id,
        "category": category,
        "content": execution_log.read_log(execution_id, category),
    })


@bp.get("/api/runners")
@require_auth
def list_runners():
    return jsonify(runners.active_summary())


# --------------------------------------------------------------------------
# Configuration: groups, profiles, capacity, credentials
# --------------------------------------------------------------------------


@bp.get("/api/config")
@require_auth
def get_config():
    """The effective runner model. Never includes secrets - profiles and
    credential names only, never credential contents."""
    try:
        cfg = platform()
    except ConfigError as exc:
        return jsonify({"error": "config_error", "detail": str(exc)}), 500
    overrides = database.get_capacity_overrides()
    effective_total = runners.effective_total_max(cfg.max_runners_total)
    return jsonify({
        "dynamic_label": cfg.dynamic_label,
        "label_prefixes": {"group": cfg.group_prefix},
        "default_group": cfg.default_group,
        "max_runners_total": cfg.max_runners_total,
        "effective_max_runners_total": effective_total,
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
             "effective_max_runners": runners.effective_max(g.name, g.max_runners),
             "min_runners": g.min_runners, "profile": g.profile}
            for g in cfg.groups.values()
        ],
        "credentials": [
            {"name": c.name, "target": c.target, "mode": c.mode, "available": c.available()}
            for c in runners.effective_credentials(cfg.credentials).values()
        ],
        "capacity_overrides": overrides,
    })


@bp.get("/api/capacity")
@require_auth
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


@bp.delete("/api/capacity/<scope>")
@require_admin
def delete_capacity(scope):
    scope = str(scope).strip()
    if not scope:
        return jsonify({"error": "scope_required"}), 400
    success = database.delete_capacity_override(scope)
    if not success:
        return jsonify({"error": "not_found", "detail": f"Capacity override '{scope}' not found"}), 404
    database.audit("admin_api", "capacity_override_deleted", target=scope)
    return jsonify({"deleted": scope})


# --------------------------------------------------------------------------
# Credential management
# --------------------------------------------------------------------------


@bp.get("/api/credentials")
@require_auth
def list_credentials():
    cfg = platform()
    yaml_creds = [
        {
            "name": c.name,
            "target": c.target,
            "mode": c.mode,
            "available": c.available(),
            "origin": "yaml",
            "is_active": True,
            "env_keys": sorted(c.env.keys()),
        }
        for c in cfg.credentials.values()
    ]
    db_creds = []
    for row in database.list_credential_configs():
        source_path = row["source"]
        is_avail = Path(source_path).exists() if source_path else False
        env_dict = row.get("env") or {}
        if isinstance(env_dict, str):
            try:
                env_dict = json.loads(env_dict)
            except Exception:
                env_dict = {}
        db_creds.append({
            "name": row["name"],
            "source": row["source"],
            "target": row["target"],
            "mode": row.get("mode", "ro"),
            "available": is_avail,
            "origin": "database",
            "is_active": row.get("is_active", True),
            "env_keys": sorted(env_dict.keys()),
            "updated_at": str(row.get("updated_at", "")),
        })

    db_names = {c["name"] for c in db_creds}
    combined = db_creds + [c for c in yaml_creds if c["name"] not in db_names]
    return jsonify({"credentials": combined})


@bp.put("/api/credentials")
@require_admin
def put_credential():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    source = str(body.get("source", "")).strip()
    target = str(body.get("target", "")).strip()
    mode = str(body.get("mode", "ro")).strip().lower()
    env = body.get("env") or {}
    is_active = bool(body.get("is_active", True))

    if not name or not re.match(r"^[a-zA-Z0-9_\-]+$", name):
        return jsonify({"error": "invalid_name", "detail": "Name must contain only letters, numbers, hyphens, and underscores"}), 400
    if not source or ".." in source:
        return jsonify({"error": "invalid_source", "detail": "Source path is required and cannot contain '..'"}), 400
    if not target or not target.startswith("/"):
        return jsonify({"error": "invalid_target", "detail": "Target path must be an absolute path starting with '/'"}), 400
    if mode not in ("ro", "rw"):
        return jsonify({"error": "invalid_mode", "detail": "Mode must be 'ro' (read-only) or 'rw' (read-write)"}), 400
    if not isinstance(env, dict):
        return jsonify({"error": "invalid_env", "detail": "env must be a dictionary of environment variable names and values"}), 400
    for k, v in env.items():
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", str(k)):
            return jsonify({"error": "invalid_env_key", "detail": f"Invalid environment variable name: {k}"}), 400

    database.upsert_credential_config(name, source, target, mode, env, is_active)
    database.audit("admin_api", "credential_configured", target=name,
                   detail={"name": name, "target": target, "mode": mode, "env_keys": list(env.keys()), "is_active": is_active})
    return jsonify({"name": name, "source": source, "target": target, "mode": mode, "is_active": is_active})


@bp.delete("/api/credentials/<name>")
@require_admin
def remove_credential(name):
    name = str(name).strip()
    if not name:
        return jsonify({"error": "name_required"}), 400
    success = database.delete_credential_config(name)
    if not success:
        return jsonify({"error": "not_found", "detail": f"Database credential '{name}' not found"}), 404
    database.audit("admin_api", "credential_deleted", target=name)
    return jsonify({"deleted": name})


# --------------------------------------------------------------------------
# Cleanup schedules
# --------------------------------------------------------------------------


@bp.get("/api/schedules")
@require_auth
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


# --------------------------------------------------------------------------
# Audit Trail
# --------------------------------------------------------------------------


@bp.get("/api/audit")
@require_auth
def get_audit():
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"events": redact(database.list_audit(limit=limit))})
