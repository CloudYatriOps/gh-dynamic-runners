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
from typing import Callable, Optional, Dict, List, Tuple

import requests
import yaml
from docker.errors import DockerException
from flask import Blueprint, jsonify, request

from app import database, execution_log, github_client, platform_config, release_management, runners
from app.platform_config import ConfigError, platform, settings
from app.redact import redact

bp = Blueprint("api", __name__)

VERSION = os.getenv("CONTROLLER_VERSION", "dev")
GIT_SHA = os.getenv("CONTROLLER_GIT_SHA", "unknown")


def admin_token() -> str:
    return os.getenv("ADMIN_API_TOKEN", "")


def get_authenticated_user() -> Optional[Dict]:
    """Resolves caller from Authorization header or cookie with full RBAC role details.
    
    Supports:
    - Authorization: Bearer <ADMIN_API_TOKEN> (automation / cli -> admin role)
    - Authorization: Bearer <session_token> (UI session -> role from db)
    - Authorization: Session <session_token>
    - Cookie: ui_session=<session_token>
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
        return {
            "username": "admin",
            "role": "admin",
            "is_admin": True,
            "can_audit": True,
            "can_read": True,
            "auth_type": "token",
        }

    # Check server-side UI session
    session = database.get_session(token)
    if session:
        username = session["username"]
        # Lookup user role and status in database
        user_record = database.get_user_by_username_or_email(username)
        if user_record and not user_record.get("is_active", True):
            database.delete_session(token)
            return None

        role = (user_record.get("role") if user_record else "admin") or "admin"
        force_reset = bool(user_record.get("force_reset", False)) if user_record else False

        return {
            "username": username,
            "role": role,
            "is_admin": role == "admin",
            "can_audit": role in ("admin", "audit"),
            "can_read": True,
            "force_reset": force_reset,
            "auth_type": "session",
            "expires_at": session.get("expires_at"),
            "token": token,
        }

    return None


def require_auth(func: Callable) -> Callable:
    """Requires any authenticated user (read, audit, or admin)."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if not user:
            return jsonify({"error": "unauthorized", "detail": "Authentication required. Please sign in."}), 401
        request.user = user
        return func(*args, **kwargs)
    return wrapper


def require_audit(func: Callable) -> Callable:
    """Requires AUDIT or ADMIN role."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if not user:
            return jsonify({"error": "unauthorized", "detail": "Authentication required. Please sign in."}), 401
        if not user.get("can_audit"):
            return jsonify({"error": "forbidden", "detail": "Audit or Administrator privilege required."}), 403
        request.user = user
        return func(*args, **kwargs)
    return wrapper


def require_admin(func: Callable) -> Callable:
    """Requires ADMIN role."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        user = get_authenticated_user()
        if not user:
            return jsonify({"error": "unauthorized", "detail": "Authentication required. Please sign in."}), 401
        if not user.get("is_admin"):
            return jsonify({"error": "forbidden", "detail": "Administrator privilege required."}), 403
        request.user = user
        return func(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# Auth & First-Run Setup routes
# --------------------------------------------------------------------------


@bp.get("/api/auth/state")
@bp.get("/api/auth/bootstrap-status")
def bootstrap_status():
    """Checks if the system is in first-run state (no admin accounts exist)."""
    has_admin = database.has_admin_users()
    return jsonify({"needs_bootstrap": not has_admin})


@bp.post("/api/auth/bootstrap")
def bootstrap_first_admin():
    """Creates the initial primary ADMIN account on a fresh deployment.
    
    Permanently disabled once an active administrator account exists.
    """
    if database.has_admin_users():
        return jsonify({
            "error": "bootstrap_disabled",
            "detail": "An administrator account already exists. Bootstrap is permanently disabled.",
        }), 403

    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", "")).strip()

    if not username or not re.match(r"^[a-zA-Z0-9_.-]{3,32}$", username):
        return jsonify({"error": "invalid_username", "detail": "Username must be 3-32 alphanumeric characters."}), 400
    if not email or "@" not in email:
        return jsonify({"error": "invalid_email", "detail": "A valid email address is required."}), 400
    if not password or len(password) < 10:
        return jsonify({"error": "invalid_password", "detail": "Password must be at least 10 characters long."}), 400

    # Create first admin user
    database.upsert_user(
        username=username,
        password=password,
        email=email,
        role="admin",
        is_active=True,
        force_reset=False,
        expires_in_seconds=3600,
    )
    database.audit("system", "initial_admin_bootstrapped", target=username, detail={"email": email, "role": "admin"})

    session = database.create_session(username, ttl_seconds=3600)
    return jsonify({
        "status": "ok",
        "message": "Initial administrator account created successfully.",
        "username": username,
        "role": "admin",
        "token": session["session_token"],
        "expires_at": str(session.get("expires_at", "")),
    })


@bp.post("/api/auth/login")
def login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", "")).strip()

    if not username or not password:
        return jsonify({"error": "invalid_request", "detail": "Username and password are required"}), 400

    valid, user_data, reason = database.verify_user_credentials(username, password)
    if not valid:
        if reason == "account_inactive":
            return jsonify({"error": "account_inactive", "detail": "Account is disabled. Contact an administrator."}), 403
        if reason == "password_expired":
            return jsonify({"error": "password_expired", "detail": "Password has expired (1-hour limit). Please reset your password."}), 401
        return jsonify({"error": "invalid_credentials", "detail": "Invalid username or password"}), 401

    auth_username = user_data["username"] if isinstance(user_data, dict) else (user_data or username)
    user_role = user_data.get("role", "admin") if isinstance(user_data, dict) else "admin"
    force_reset = user_data.get("force_reset", False) if isinstance(user_data, dict) else False

    session = database.create_session(auth_username, ttl_seconds=3600)
    database.audit(auth_username, "ui_login_success", detail={"role": user_role, "auth_type": "session", "ttl_seconds": 3600})
    return jsonify({
        "status": "ok",
        "username": auth_username,
        "role": user_role,
        "force_reset": force_reset,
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
        "role": user["role"],
        "is_admin": user["is_admin"],
        "can_audit": user["can_audit"],
        "force_reset": user.get("force_reset", False),
        "auth_type": user["auth_type"],
        "expires_at": str(user.get("expires_at", "")),
    })


@bp.post("/api/auth/change-password")
@require_auth
def change_password():
    body = request.get_json(silent=True) or {}
    current_password = str(body.get("current_password", "")).strip()
    new_password = str(body.get("new_password", "")).strip()

    if not new_password or len(new_password) < 8:
        return jsonify({"error": "invalid_password", "detail": "New password must be at least 8 characters long."}), 400

    caller = request.user["username"]
    user_record = database.get_user_by_username_or_email(caller)
    if user_record:
        if not database.verify_password(current_password, user_record["password_hash"]):
            return jsonify({"error": "invalid_current_password", "detail": "Current password is incorrect."}), 400
        user_role = user_record.get("role", "read")
    else:
        user_role = request.user.get("role", "admin")

    # ADMIN passwords expire after 1 hour (3600s); READ and AUDIT passwords do not expire (NULL).
    expiry_secs = 3600 if user_role == "admin" else None
    database.set_user_password(caller, new_password, force_reset=False, expires_in_seconds=expiry_secs)
    database.audit(caller, "user_password_changed", target=caller, detail={"role": user_role, "expires_in_seconds": expiry_secs})
    msg = "Password changed successfully. Admin passwords remain valid for 1 hour." if user_role == "admin" else "Password changed successfully."
    return jsonify({"status": "ok", "message": msg})


@bp.post("/api/auth/forgot-password")
def forgot_password():
    from app.mailer import send_email, smtp_configured
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    if not email or "@" not in email:
        return jsonify({"error": "invalid_email", "detail": "A valid email address is required"}), 400

    user_record = database.get_user_by_username_or_email(email)
    if not user_record:
        # Don't leak user existence; return generic message
        return jsonify({"status": "sent", "message": "If an account with that email exists, password reset instructions have been dispatched."})

    username = user_record["username"]
    reset_token = database.create_password_reset_token(username, ttl_seconds=3600)
    if not reset_token:
        return jsonify({"error": "database_error", "detail": "Could not generate reset token"}), 500

    if not smtp_configured():
        database.audit("auth", "password_reset_failed_no_smtp", target=username, detail={"email": email})
        return jsonify({
            "error": "smtp_not_configured",
            "message": "External email provider is not configured on this controller.",
            "required_configuration": ["SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM"],
            "detail": "Please contact your system administrator to reset your password or configure SMTP secrets on the server.",
        }), 503

    reset_subject = "Dynamic Runners - Password Reset Request"
    reset_body = (
        f"Hello {username},\n\n"
        f"A password reset was requested for your Dynamic Runners account.\n\n"
        f"Your single-use password reset code is:\n{reset_token}\n\n"
        f"This code will expire in 1 hour.\n\n"
        f"If you did not request this reset, please notify your administrator immediately."
    )

    success, err_msg = send_email(user_record["email"] or email, reset_subject, reset_body)
    if not success:
        database.audit("auth", "password_reset_email_failed", target=username, detail={"email": email, "error": err_msg})
        return jsonify({"error": "email_delivery_failed", "detail": "Failed to send reset email. Please contact administrator."}), 500

    database.audit("auth", "password_reset_dispatched", target=username, detail={"email": email})
    return jsonify({"status": "sent", "message": "If an account with that email exists, password reset instructions have been dispatched."})


@bp.post("/api/auth/reset-password-confirm")
def reset_password_confirm():
    body = request.get_json(silent=True) or {}
    token = str(body.get("token", "")).strip()
    new_password = str(body.get("new_password", "")).strip()

    if not token or not new_password:
        return jsonify({"error": "invalid_request", "detail": "Token and new password are required."}), 400
    if len(new_password) < 8:
        return jsonify({"error": "invalid_password", "detail": "New password must be at least 8 characters long."}), 400

    username = database.verify_and_consume_reset_token(token)
    if not username:
        return jsonify({"error": "invalid_token", "detail": "Reset token is invalid or has expired."}), 400

    user_record = database.get_user_by_username_or_email(username)
    user_role = user_record.get("role", "read") if user_record else "read"
    expiry_secs = 3600 if user_role == "admin" else None

    database.set_user_password(username, new_password, force_reset=False, expires_in_seconds=expiry_secs)
    database.audit("auth", "password_reset_confirmed", target=username, detail={"role": user_role, "expires_in_seconds": expiry_secs})
    return jsonify({"status": "ok", "message": "Password reset successfully. You may now sign in."})


# --------------------------------------------------------------------------
# User Management (Admin only)
# --------------------------------------------------------------------------


@bp.get("/api/users")
@require_admin
def get_users():
    return jsonify({"users": database.list_users()})


@bp.post("/api/users")
@require_admin
def create_user():
    from app.mailer import send_email, smtp_configured
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    email = str(body.get("email", "")).strip().lower()
    role = str(body.get("role", "read")).strip().lower()

    if not username or not re.match(r"^[a-zA-Z0-9_\-\.]{3,32}$", username):
        return jsonify({"error": "invalid_username", "detail": "Username must be 3-32 alphanumeric characters."}), 400
    if not email or "@" not in email:
        return jsonify({"error": "invalid_email", "detail": "A valid email address is required."}), 400
    if role not in ("read", "audit", "admin"):
        return jsonify({"error": "invalid_role", "detail": "Role must be 'read', 'audit', or 'admin'."}), 400

    existing = database.get_user_by_username_or_email(username)
    if existing:
        return jsonify({"error": "user_exists", "detail": f"User '{username}' already exists."}), 409

    # Generate secure temporary password
    temp_password = secrets.token_urlsafe(16)
    database.upsert_user(
        username=username,
        password=temp_password,
        email=email,
        role=role,
        is_active=True,
        force_reset=True,
        expires_in_seconds=3600,
    )

    caller = request.user["username"]
    database.audit(caller, "user_created", target=username, detail={"email": email, "role": role, "force_reset": True})

    email_sent = False
    if smtp_configured():
        subject = "Your New Dynamic Runners Account"
        text = (
            f"Hello {username},\n\n"
            f"An account has been created for you on the Dynamic Runners platform with role: {role}.\n\n"
            f"Your temporary password is:\n{temp_password}\n\n"
            f"This password expires in 1 hour. You will be prompted to choose a new password upon first login."
        )
        email_sent, _ = send_email(email, subject, text)

    return jsonify({
        "status": "ok",
        "username": username,
        "email": email,
        "role": role,
        "email_sent": email_sent,
    })


@bp.put("/api/users/<username>")
@require_admin
def update_user(username):
    body = request.get_json(silent=True) or {}
    email = body.get("email")
    role = body.get("role")
    is_active = body.get("is_active")
    force_reset = body.get("force_reset")

    if role and role not in ("read", "audit", "admin"):
        return jsonify({"error": "invalid_role"}), 400

    success = database.update_user_profile(
        username=username,
        email=email,
        role=role,
        is_active=is_active,
        force_reset=force_reset,
    )
    if not success:
        return jsonify({"error": "user_not_found"}), 404

    caller = request.user["username"]
    database.audit(caller, "user_updated", target=username, detail={"email": email, "role": role, "is_active": is_active, "force_reset": force_reset})
    return jsonify({"status": "ok", "username": username})


@bp.delete("/api/users/<username>")
@require_admin
def remove_user(username):
    caller = request.user["username"]
    if username.lower() == caller.lower():
        return jsonify({"error": "cannot_delete_self", "detail": "You cannot delete your own account."}), 400

    success = database.delete_user(username)
    if not success:
        return jsonify({"error": "user_not_found"}), 404

    database.audit(caller, "user_deleted", target=username)
    return jsonify({"status": "ok", "deleted": username})


@bp.post("/api/users/<username>/reset-password")
@require_admin
def admin_reset_user_password(username):
    from app.mailer import send_email, smtp_configured
    user_record = database.get_user_by_username_or_email(username)
    if not user_record:
        return jsonify({"error": "user_not_found"}), 404

    temp_password = secrets.token_urlsafe(16)
    database.set_user_password(username, temp_password, force_reset=True, expires_in_seconds=3600)

    caller = request.user["username"]
    database.audit(caller, "admin_reset_user_password", target=username)

    email_sent = False
    if smtp_configured() and user_record.get("email"):
        subject = "Dynamic Runners - Password Reset"
        text = (
            f"Hello {username},\n\n"
            f"An administrator ({caller}) has reset your Dynamic Runners account password.\n\n"
            f"Your temporary password is:\n{temp_password}\n\n"
            f"This password expires in 1 hour. You will be prompted to change it when you log in."
        )
        email_sent, _ = send_email(user_record["email"], subject, text)

    return jsonify({
        "status": "ok",
        "username": username,
        "email_sent": email_sent,
    })


# --------------------------------------------------------------------------
# Health, status, metrics-adjacent
# --------------------------------------------------------------------------


@bp.get("/healthz")
def healthz():
    """Liveness & readiness: Validates actual controller dependencies (Docker, DB, GitHub App)."""
    docker_ok, docker_reason = True, None
    try:
        runners.client_().ping()
    except Exception as exc:
        docker_ok, docker_reason = False, type(exc).__name__

    db = database.health()
    storage = runners.get_storage_health()
    gh = github_client.verify_app_credentials()

    db_ok = not db.get("configured") or bool(db.get("connected"))
    gh_ok = not gh.get("configured") or bool(gh.get("connected"))
    is_ok = docker_ok and db_ok and gh_ok
    status = "ok" if is_ok else "degraded"

    # Release management integration health is tracked separately and does not degrade core platform
    rel_health = release_management.get_provider().get_health()

    body = {
        "status": status,
        "version": VERSION,
        "git_sha": GIT_SHA,
        "provisioning_paused": database.is_provisioning_paused(),
        "docker": {"available": docker_ok, "reason": docker_reason},
        "database": db,
        "github_app": gh,
        "storage": storage,
        "release_management": rel_health,
    }
    return jsonify(body), 200 if is_ok else 503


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
        "provisioning_paused": database.is_provisioning_paused(),
        "github_app": github_client.verify_app_credentials(),
        "database": database.health(),
        "docker": {"available": runners.active_summary()["available"]},
        "storage": runners.get_storage_health(),
        "config": config_status,
        "poller": {"enabled": settings().poll_enabled, "interval": settings().poll_interval},
        "admin_api": {"enabled": bool(admin_token())},
        "release_management": release_management.get_provider().get_health(),
    })


@bp.get("/api/dashboard")
@require_auth
def dashboard():
    counts = database.state_counts()
    live = runners.active_summary()
    storage = runners.get_storage_health()
    paused = database.is_provisioning_paused()
    return jsonify({
        "execution_states": counts,
        "queued": counts.get("provisioning", 0),
        "running": counts.get("running", 0),
        "completed": counts.get("completed", 0),
        "failed": counts.get("failed", 0),
        "runners": live["runners"],
        "docker_available": live["available"],
        "provisioning_paused": paused,
        "provisioning_state": "paused" if paused else "active",
        "storage": storage,
    })


# --------------------------------------------------------------------------
# Platform Provisioning Control & Storage Operations
# --------------------------------------------------------------------------


@bp.get("/api/platform/provisioning")
@require_auth
def get_provisioning_state():
    paused = database.is_provisioning_paused()
    return jsonify({
        "paused": paused,
        "status": "paused" if paused else "active",
        "message": "Provisioning is currently PAUSED. New queued jobs will not be started." if paused else "Provisioning is ACTIVE.",
    })


@bp.post("/api/platform/provisioning/pause")
@require_admin
def pause_provisioning():
    caller = request.user.get("username", "admin")
    database.set_provisioning_paused(True, updated_by=caller)
    database.audit(caller, "provisioning_paused", target="platform", detail={"paused": True})
    return jsonify({
        "status": "ok",
        "paused": True,
        "message": "Runner provisioning paused. New queued jobs will not be started.",
    })


@bp.post("/api/platform/provisioning/resume")
@require_admin
def resume_provisioning():
    caller = request.user.get("username", "admin")
    database.set_provisioning_paused(False, updated_by=caller)
    database.audit(caller, "provisioning_resumed", target="platform", detail={"paused": False})
    return jsonify({
        "status": "ok",
        "paused": False,
        "message": "Runner provisioning resumed. Eligible queued jobs will be provisioned.",
    })


@bp.get("/api/platform/storage")
@require_auth
def get_storage_status():
    return jsonify(runners.get_storage_health())


@bp.post("/api/platform/storage/cleanup")
@require_admin
def cleanup_storage():
    caller = request.user.get("username", "admin")
    result = runners.cleanup_stale_storage()
    database.audit(caller, "storage_cleanup_executed", target="platform", detail=result)
    return jsonify({
        "status": "ok",
        "result": result,
        "storage": runners.get_storage_health(),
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
                "runner_group": getattr(p, "runner_group", "winfo-rg"),
                "runner_tags": getattr(p, "runner_tags", ["winfo-runner"]),
                "required_credentials": p.required_credentials,
                "optional_credentials": p.optional_credentials,
                "cpu_limit": p.cpu_limit, "memory_limit": p.memory_limit,
                "pids_limit": p.pids_limit,
            }
            for p in runners.effective_profiles(cfg.profiles).values()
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
@bp.get("/api/config/capacity")
@require_auth
def get_capacity():
    return jsonify({"overrides": database.get_capacity_overrides()})


@bp.put("/api/capacity")
@bp.put("/api/config/capacity")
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
@bp.delete("/api/config/capacity/<scope>")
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


ALLOWED_CREDENTIAL_EXTENSIONS = {
    ".pem", ".key", ".pub", ".crt", ".cert", ".json", ".yaml", ".yml",
    ".conf", ".config", ".cfg", ".ini", ".env", ".txt"
}
ALLOWED_CREDENTIAL_FILENAMES = {
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "config", "credentials",
    "kubeconfig", "known_hosts", "authorized_keys"
}
MAX_CREDENTIAL_SIZE = 2 * 1024 * 1024  # 2 MB


def validate_credential_content(file_name: str, content: str) -> Optional[str]:
    """Validates file format, size, and content. Returns error message if invalid, None if valid."""
    # Size check (2MB)
    if len(content.encode("utf-8")) > MAX_CREDENTIAL_SIZE:
        return "Credential file or content exceeds maximum allowed size of 2 MB"

    # Reject binary files (null bytes)
    if "\x00" in content:
        return "Binary files are not supported. Upload a text-based configuration or key file."

    if file_name:
        ext = os.path.splitext(file_name)[1].lower()
        base_name = os.path.basename(file_name).lower()
        if ext not in ALLOWED_CREDENTIAL_EXTENSIONS and base_name not in ALLOWED_CREDENTIAL_FILENAMES:
            return f"Unsupported file format '{ext or base_name}'. Allowed extensions: {', '.join(sorted(ALLOWED_CREDENTIAL_EXTENSIONS))} or standard files: {', '.join(sorted(ALLOWED_CREDENTIAL_FILENAMES))}"

        # Content validation
        if ext == ".json":
            try:
                json.loads(content)
            except Exception as e:
                return f"Invalid JSON content: {e}"
        elif ext in (".yaml", ".yml"):
            try:
                yaml.safe_load(content)
            except Exception as e:
                return f"Invalid YAML content: {e}"
        elif ext in (".pem", ".key") and "BEGIN" in content:
            if not ("-----BEGIN " in content and "-----END " in content):
                return "Malformed PEM key: must contain matching -----BEGIN and -----END headers"

    return None


def validate_credential_source_path(source: str) -> Optional[str]:
    """Validates remote server path to prevent directory traversal and disallowed locations."""
    if not source:
        return "Source path is required"
    if ".." in source:
        return "Source path cannot contain '..' (directory traversal rejected)"
    if any(c in source for c in (";", "&", "|", "`", "$(", ")", ">", "<", "\n", "\r")):
        return "Source path contains forbidden characters"
    if not (source.startswith("/") or source.startswith("${HOST_HOME}") or source.startswith("~") or re.match(r"^[a-zA-Z]:[/\\]", source)):
        return "Source path must be an absolute path (starting with '/' or '${HOST_HOME}')"
    return None


@bp.post("/api/credentials/validate-path")
@require_admin
def validate_credential_path_endpoint():
    body = request.get_json(silent=True) or {}
    source = str(body.get("source", "")).strip()
    if not source:
        return jsonify({"valid": False, "error": "Source path is required"}), 400

    path_err = validate_credential_source_path(source)
    if path_err:
        return jsonify({"valid": False, "error": path_err}), 400

    host_home = os.getenv("HOST_HOME", "/home/runner")
    expanded = source.replace("${HOST_HOME}", host_home)
    p = Path(expanded)

    try:
        if p.exists():
            kind = "Directory" if p.is_dir() else ("File" if p.is_file() else "Item")
            is_readable = os.access(str(p), os.R_OK)
            return jsonify({
                "valid": True,
                "exists": True,
                "kind": kind,
                "readable": is_readable,
                "expanded_path": expanded,
                "message": f"✓ Path exists ({kind}) and is {'readable' if is_readable else 'not readable'}",
            })
        else:
            return jsonify({
                "valid": False,
                "exists": False,
                "expanded_path": expanded,
                "error": f"Path does not exist on controller host: {expanded}",
            })
    except PermissionError:
        return jsonify({
            "valid": False,
            "exists": True,
            "readable": False,
            "error": f"Permission denied accessing path on controller host: {expanded}",
        })
    except Exception as e:
        return jsonify({
            "valid": False,
            "error": f"Error validating path: {str(e)}",
        })


@bp.get("/api/credentials")
@require_auth
def get_credentials():
    cfg = platform()
    all_profs = runners.effective_profiles(cfg.profiles)
    host_home = os.getenv("HOST_HOME") or platform_config.detect_host_home()

    def compute_used_by(cred_name: str) -> List[str]:
        return sorted([
            p.name for p in all_profs.values()
            if cred_name in (p.required_credentials or []) or cred_name in (p.optional_credentials or [])
        ])

    def check_availability(source: str) -> Tuple[bool, str, str]:
        if not source:
            return False, "missing", "Source path not specified"
        expanded = source.replace("${HOST_HOME}", host_home)
        try:
            p = Path(expanded)
            if p.exists():
                kind = "Directory" if p.is_dir() else ("File" if p.is_file() else "Item")
                return True, "available", f"Available ({kind}: {expanded})"
            # Check candidate alternative host paths if default wasn't found
            for alt in ("/home/oci", "/home/runner", "/root"):
                if alt != host_home:
                    alt_expanded = source.replace("${HOST_HOME}", alt)
                    alt_p = Path(alt_expanded)
                    if alt_p.exists():
                        kind = "Directory" if alt_p.is_dir() else ("File" if alt_p.is_file() else "Item")
                        return True, "available", f"Available ({kind}: {alt_expanded})"
            return False, "missing", f"Missing on host ({expanded})"
        except PermissionError:
            return False, "inaccessible", f"Permission Denied ({expanded})"
        except Exception:
            return False, "missing", f"Missing ({expanded})"

    yaml_creds = []
    for c in cfg.credentials.values():
        is_avail, avail_status, avail_detail = check_availability(c.source)
        yaml_creds.append({
            "name": c.name,
            "source": c.source,
            "target": c.target,
            "mode": c.mode,
            "available": is_avail,
            "availability_status": avail_status,
            "availability_detail": avail_detail,
            "origin": "yaml",
            "source_type": "host_path",
            "is_active": True,
            "has_content": False,
            "file_name": None,
            "file_type": None,
            "env": c.env or {},
            "env_keys": sorted(c.env.keys()),
            "used_by": compute_used_by(c.name),
        })

    db_creds = []
    for row in database.list_credential_configs():
        source_path = row.get("source") or ""
        has_content = bool(row.get("has_content"))
        if has_content:
            is_avail = True
            avail_status = "stored"
            f_name = row.get("file_name")
            avail_detail = f"Content Stored ({f_name})" if f_name else "Content Stored (Pasted)"
            source_type = "uploaded" if f_name else "pasted"
        else:
            is_avail, avail_status, avail_detail = check_availability(source_path)
            source_type = "host_path"

        env_dict = row.get("env") or {}
        if isinstance(env_dict, str):
            try:
                env_dict = json.loads(env_dict)
            except Exception:
                env_dict = {}

        db_creds.append({
            "name": row["name"],
            "source": source_path,
            "target": row["target"],
            "mode": row.get("mode", "ro"),
            "available": is_avail,
            "availability_status": avail_status,
            "availability_detail": avail_detail,
            "origin": "database",
            "source_type": source_type,
            "is_active": row.get("is_active", True),
            "has_content": has_content,
            "file_name": row.get("file_name"),
            "file_type": row.get("file_type"),
            "env": env_dict,
            "env_keys": sorted(env_dict.keys()),
            "used_by": compute_used_by(row["name"]),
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
    content = body.get("content")
    file_name = body.get("file_name")
    file_type = body.get("file_type")

    if not name or not re.match(r"^[a-zA-Z0-9_\-]+$", name):
        return jsonify({"error": "invalid_name", "detail": "Name must contain only letters, numbers, hyphens, and underscores"}), 400
    if not target or not target.startswith("/"):
        return jsonify({"error": "invalid_target", "detail": "Target path must be an absolute path starting with '/'"}), 400
    if mode not in ("ro", "rw"):
        return jsonify({"error": "invalid_mode", "detail": "Mode must be 'ro' (read-only) or 'rw' (read-write)"}), 400
    if not isinstance(env, dict):
        return jsonify({"error": "invalid_env", "detail": "env must be a dictionary of environment variable names and values"}), 400
    for k, v in env.items():
        if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", str(k)):
            return jsonify({"error": "invalid_env_key", "detail": f"Invalid environment variable name: {k}"}), 400

    clear_content = bool(body.get("clear_content", False))
    if clear_content:
        content = None
        file_name = None
        file_type = None

    if content is not None:
        content_str = str(content)
        content_err = validate_credential_content(file_name or "", content_str)
        if content_err:
            return jsonify({"error": "invalid_credential_file", "detail": content_err}), 400
        if not source:
            source = f"/home/runner/.credentials/{name}"
    elif not source:
        # If no new source or content provided, check if existing record has source
        existing = database.get_credential_config(name)
        if existing and existing.get("source"):
            source = existing["source"]
        else:
            source = f"/home/runner/.credentials/{name}"

    source_err = validate_credential_source_path(source)
    if source_err:
        return jsonify({"error": "invalid_source", "detail": source_err}), 400

    database.upsert_credential_config(
        name=name, source=source, target=target, mode=mode, env=env,
        is_active=is_active, content=content, file_name=file_name, file_type=file_type
    )
    # Mask secrets in audit trail: never log plaintext content
    database.audit("admin_api", "credential_configured", target=name,
                   detail={"name": name, "target": target, "mode": mode, "env_keys": list(env.keys()),
                           "has_content": bool(content), "file_name": file_name, "is_active": is_active})
    return jsonify({
        "name": name, "source": source, "target": target, "mode": mode,
        "is_active": is_active, "has_content": bool(content), "file_name": file_name
    })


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
# Runner Profiles Catalog
# --------------------------------------------------------------------------


@bp.get("/api/profiles")
@require_auth
def list_profiles():
    cfg = platform()
    all_profs = runners.effective_profiles(cfg.profiles)
    result = []
    for p in all_profs.values():
        result.append({
            "name": p.name,
            "runner_group": getattr(p, "runner_group", "winfo-rg"),
            "runner_tags": getattr(p, "runner_tags", ["winfo-runner"]),
            "image": p.image,
            "cpu_limit": p.cpu_limit,
            "memory_limit": p.memory_limit,
            "pids_limit": p.pids_limit,
            "required_credentials": p.required_credentials,
            "optional_credentials": p.optional_credentials,
            "is_active": getattr(p, "is_active", True),
        })
    return jsonify({"profiles": result})


@bp.put("/api/profiles")
@require_admin
def put_profile():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    runner_group = str(body.get("runner_group", "winfo-rg")).strip()
    image = str(body.get("image", "")).strip()
    runner_tags = body.get("runner_tags") or []
    is_active = bool(body.get("is_active", True))
    if isinstance(runner_tags, str):
        runner_tags = [t.strip() for t in runner_tags.split(",") if t.strip()]
    try:
        cpu_limit = float(body.get("cpu_limit", 1.0))
    except (ValueError, TypeError):
        return jsonify({"error": "invalid_cpu_limit", "detail": "CPU limit must be a valid number"}), 400
    memory_limit = str(body.get("memory_limit", "2g")).strip()
    try:
        pids_limit = int(body.get("pids_limit", 512))
    except (ValueError, TypeError):
        return jsonify({"error": "invalid_pids_limit", "detail": "PIDs limit must be a valid integer"}), 400
    required_credentials = body.get("required_credentials") or []
    optional_credentials = body.get("optional_credentials") or []
    env = body.get("env") or {}

    if not name or not re.match(r"^[a-zA-Z0-9_\-]+$", name):
        return jsonify({"error": "invalid_name", "detail": "Profile name must contain only letters, numbers, hyphens, and underscores"}), 400
    if not image:
        return jsonify({"error": "invalid_image", "detail": "Container image is required"}), 400
    if not runner_group:
        return jsonify({"error": "invalid_group", "detail": "Runner group is required"}), 400

    database.upsert_runner_profile(
        name=name, runner_group=runner_group, runner_tags=runner_tags, image=image,
        cpu_limit=cpu_limit, memory_limit=memory_limit, pids_limit=pids_limit,
        required_credentials=required_credentials, optional_credentials=optional_credentials,
        env=env, is_active=is_active,
    )
    database.audit("admin_api", "runner_profile_saved", target=name,
                   detail={"name": name, "runner_group": runner_group, "runner_tags": runner_tags, "image": image, "is_active": is_active})
    return jsonify({"name": name, "runner_group": runner_group, "runner_tags": runner_tags, "image": image, "is_active": is_active})


@bp.post("/api/profiles/<name>/toggle")
@require_admin
def toggle_profile(name):
    name = str(name).strip()
    body = request.get_json(silent=True) or {}
    is_active = bool(body.get("is_active", True))
    
    # Check if profile exists in DB
    prof = database.get_runner_profile(name)
    if not prof:
        # If profile exists in YAML but not in DB, upsert it into DB first
        cfg = platform()
        yaml_prof = cfg.profiles.get(name)
        if not yaml_prof:
            return jsonify({"error": "not_found", "detail": f"Profile '{name}' not found"}), 404
        database.upsert_runner_profile(
            name=name,
            runner_group=getattr(yaml_prof, "runner_group", "winfo-rg"),
            runner_tags=getattr(yaml_prof, "runner_tags", ["winfo-runner"]),
            image=yaml_prof.image,
            cpu_limit=yaml_prof.cpu_limit,
            memory_limit=yaml_prof.memory_limit,
            pids_limit=yaml_prof.pids_limit,
            required_credentials=yaml_prof.required_credentials,
            optional_credentials=yaml_prof.optional_credentials,
            is_active=is_active,
        )
    else:
        database.set_runner_profile_active(name, is_active)

    database.audit("admin_api", "runner_profile_toggled", target=name, detail={"is_active": is_active})
    return jsonify({"name": name, "is_active": is_active})


@bp.delete("/api/profiles/<name>")
@require_admin
def delete_profile(name):
    name = str(name).strip()
    if not name:
        return jsonify({"error": "name_required"}), 400
    success = database.delete_runner_profile(name)
    if not success:
        return jsonify({"error": "not_found", "detail": f"Profile '{name}' not found in database"}), 404
    database.audit("admin_api", "runner_profile_deleted", target=name)
    return jsonify({"deleted": name})


# --------------------------------------------------------------------------
# Cleanup schedules
# --------------------------------------------------------------------------


@bp.get("/api/schedules")
@bp.get("/api/cleanup")
@require_auth
def get_schedules():
    runs = database.list_cleanup_runs(limit=20)
    return jsonify({
        "schedules": database.list_schedules(),
        "runs": runs,
        "operations": runs,
    })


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
@bp.post("/api/cleanup/trigger")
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
@require_audit
def get_audit():
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"events": redact(database.list_audit(limit=limit))})


# --------------------------------------------------------------------------
# Release Management (GitOps Releases)
# --------------------------------------------------------------------------


@bp.get("/api/releases/overview")
@require_auth
def get_releases_overview():
    """Returns normalized release summary, dynamic matrix, attention items, and integration states."""
    provider = release_management.get_provider()
    return jsonify(provider.get_overview())


@bp.get("/api/releases/matrix")
@require_auth
def get_releases_matrix():
    """Returns application release matrix and dynamic stage columns."""
    provider = release_management.get_provider()
    overview = provider.get_overview()
    return jsonify({
        "stages": overview.get("stages", []),
        "applications": overview.get("applications", []),
        "configured": overview.get("configured", False),
        "last_updated": overview.get("last_updated", ""),
    })


@bp.get("/api/releases/<app_name>")
@require_auth
def get_release_detail(app_name):
    """Returns detailed pipeline, blocker info, history, and source links for an application release."""
    provider = release_management.get_provider()
    detail = provider.get_application_detail(app_name)
    if not detail:
        # Check if the application exists in the overview
        overview = provider.get_overview()
        for app in overview.get("applications", []):
            if app.get("application") == app_name:
                return jsonify({
                    "application": app_name,
                    "latest_version": app.get("latest_version", ""),
                    "latest_revision": app.get("latest_revision", ""),
                    "artifacts": app.get("latest_artifacts"),
                    "stages": app.get("stages", []),
                    "needs_attention": app.get("needs_attention", False),
                    "attention_reasons": app.get("attention_reasons", []),
                    "pipeline": [{"stage": s.get("stage"), "state": s.get("state"), "version": s.get("version"), "health": s.get("health"), "blocker": s.get("blocker")} for s in app.get("stages", [])],
                    "history": [],
                    "source_links": {},
                })
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found or no release data available"}), 404
    return jsonify(detail)


@bp.get("/api/releases/health")
@require_auth
def get_releases_health():
    """Health check for release management providers without leaking secrets."""
    provider = release_management.get_provider()
    return jsonify(provider.get_health())


# --------------------------------------------------------------------------
# Release Applications Configuration CRUD
# --------------------------------------------------------------------------


@bp.get("/api/release-applications")
@require_auth
def get_release_applications():
    """List configured release applications."""
    apps = database.list_release_applications()
    return jsonify({"applications": apps})


@bp.get("/api/release-applications/<app_name>")
@require_auth
def get_release_application(app_name):
    """Get single release application config."""
    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404
    return jsonify(app)


@bp.put("/api/release-applications")
@require_admin
def put_release_application():
    """Create or update a release application."""
    body = request.get_json(silent=True) or {}
    app_name = str(body.get("app_name", "")).strip()
    source_repo = str(body.get("source_repo", "")).strip()
    deploy_repo = str(body.get("deploy_repo", "")).strip()
    display_name = str(body.get("display_name", "")).strip() or app_name
    k8s_namespace = str(body.get("k8s_namespace", "wt-os")).strip()
    credential_name = str(body.get("credential_name", "kube")).strip()
    gitops_file_pattern = str(body.get("gitops_file_pattern", "_env/{env}.yaml")).strip()
    is_active = bool(body.get("is_active", True))

    environments = body.get("environments") or ["DEV", "TST", "UAT"]
    if isinstance(environments, str):
        environments = [e.strip().upper() for e in environments.split(",") if e.strip()]

    if not app_name:
        return jsonify({"error": "app_name_required"}), 400
    if not source_repo:
        return jsonify({"error": "source_repo_required"}), 400
    if not deploy_repo:
        return jsonify({"error": "deploy_repo_required"}), 400

    current_version = str(body.get("current_version", "")).strip() or None

    kwargs = {
        "app_name": app_name,
        "source_repo": source_repo,
        "deploy_repo": deploy_repo,
        "environments": environments,
        "display_name": display_name,
        "k8s_namespace": k8s_namespace,
        "credential_name": credential_name,
        "gitops_file_pattern": gitops_file_pattern,
        "is_active": is_active,
    }
    if current_version:
        kwargs["current_version"] = current_version

    database.upsert_release_application(**kwargs)
    database.audit("admin_api", "release_application_upserted", target=app_name)
    return jsonify({"saved": app_name})


@bp.delete("/api/release-applications/<app_name>")
@require_admin
def delete_release_application(app_name):
    """Delete a release application config."""
    success = database.delete_release_application(app_name)
    if not success:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404
    database.audit("admin_api", "release_application_deleted", target=app_name)
    return jsonify({"deleted": app_name})


# --------------------------------------------------------------------------
# Authoritative SemVer, Release Claiming & Callback Endpoints
# --------------------------------------------------------------------------


@bp.get("/api/releases/<app_name>/version")
@require_auth
def get_release_version(app_name):
    """Authoritative current SemVer owned by GHA backend.
    
    Workflows MUST query this endpoint. Fails safely if app is not registered.
    """
    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not configured in GHA authority."}), 404

    current_ver = app.get("current_version") or "1.4.7"
    import re
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", current_ver)
    if not m:
        return jsonify({"error": "invalid_semver", "detail": f"Authoritative version '{current_ver}' is not valid SemVer."}), 500

    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))

    return jsonify({
        "application": app_name,
        "current_version": current_ver,
        "major": major,
        "minor": minor,
        "patch": patch,
        "components": {
            "major": major,
            "minor": minor,
            "patch": patch,
        },
        "next_calculated": {
            "patch": f"{major}.{minor}.{patch + 1}",
            "minor": f"{major}.{minor + 1}.0",
            "major": f"{major + 1}.0.0",
        },
        "next_previews": {
            "patch": f"{major}.{minor}.{patch + 1}",
            "minor": f"{major}.{minor + 1}.0",
            "major": f"{major + 1}.0.0",
        },
        "previous_version": app.get("previous_version"),
        "last_release_sha": app.get("last_release_sha"),
        "last_release_pr": app.get("last_release_pr"),
        "last_release_type": app.get("last_release_type"),
        "last_released_at": (
            app.get("last_released_at").isoformat()
            if hasattr(app.get("last_released_at"), "isoformat")
            else app.get("last_released_at")
        ),
        "environments": app.get("environments", ["DEV", "TST", "UAT"]),
        "deploy_repo": app.get("deploy_repo"),
        "source_repo": app.get("source_repo"),
    })


@bp.post("/api/releases/<app_name>/claim-version")
@require_auth
def post_claim_version(app_name):
    """Atomic compare-and-swap claiming of next semantic version.
    
    Guarantees concurrency protection against race conditions between multiple PR merges.
    """
    body = request.get_json(silent=True) or {}
    expected_previous_version = str(body.get("expected_previous_version", "")).strip()
    next_version = str(body.get("next_version", "")).strip()
    change_type = str(body.get("change_type", "PATCH")).strip().upper()
    change_source = str(body.get("change_source", "")).strip()
    git_sha = str(body.get("git_sha", "")).strip()
    pr_number = body.get("pr_number")

    if not next_version:
        return jsonify({"error": "next_version_required"}), 400

    import re
    if not re.match(r"^(\d+)\.(\d+)\.(\d+)$", next_version):
        return jsonify({"error": "invalid_semver", "detail": f"Version '{next_version}' is not valid SemVer (MAJOR.MINOR.PATCH)."}), 400

    if expected_previous_version:
        if not re.match(r"^(\d+)\.(\d+)\.(\d+)$", expected_previous_version):
            return jsonify({"error": "invalid_semver", "detail": f"Expected previous version '{expected_previous_version}' is not valid SemVer."}), 400

    success, current_ver, details = database.claim_next_version(
        app_name=app_name,
        expected_previous_version=expected_previous_version,
        next_version=next_version,
        change_type=change_type,
        change_source=change_source,
        git_sha=git_sha,
        pr_number=pr_number,
    )

    if not success:
        status_code = 409 if details.get("error") == "version_conflict" else 400
        return jsonify(details), status_code

    actor = getattr(request, "user", {}).get("username", "github-actions")
    database.audit(actor=actor, action="release_version_claimed", target=f"{app_name}:{next_version}", detail=details)
    return jsonify(details), 200


@bp.post("/api/releases/<app_name>/callback")
@require_auth
def post_release_callback(app_name):
    """GHA release reporting callback after release or deployment step.
    
    Updates Release Matrix, Timeline, Version History, and Deployment History.
    """
    body = request.get_json(silent=True) or {}
    version = str(body.get("version", "")).strip()
    previous_version = str(body.get("previous_version", "")).strip()
    change_type = str(body.get("change_type", "PATCH")).strip().upper()
    change_source = str(body.get("change_source", "")).strip()
    git_sha = str(body.get("git_sha", "")).strip()
    pr_number = body.get("pr_number")
    image = str(body.get("image", "")).strip()
    image_digest = str(body.get("image_digest", "")).strip()
    environment = str(body.get("environment", "DEV")).strip().upper()
    deployment_status = str(body.get("deployment_status", "DEPLOYED")).strip().upper()
    workflow_run = str(body.get("workflow_run", "")).strip()
    actor = getattr(request, "user", {}).get("username", "github-actions")

    if not version:
        return jsonify({"error": "version_required"}), 400

    record = database.record_release_deployment(
        app_name=app_name,
        version=version,
        previous_version=previous_version,
        change_type=change_type,
        change_source=change_source,
        git_sha=git_sha,
        pr_number=pr_number,
        image=image,
        image_digest=image_digest,
        environment=environment,
        deployment_status=deployment_status,
        workflow_run=workflow_run,
        actor=actor,
    )

    return jsonify({"status": "recorded", "release": record}), 201


@bp.get("/api/releases/<app_name>/history")
@require_auth
def get_release_history(app_name):
    """Retrieve full audit and deployment history for an application."""
    limit = request.args.get("limit", default=50, type=int)
    history = database.list_release_history(app_name, limit=limit)
    return jsonify({"application": app_name, "history": history})


@bp.post("/api/releases/<app_name>/dispatch")
@require_auth
def post_release_dispatch(app_name):
    """Trigger release or deployment workflow from GHA UI/Backend via GitHub Actions workflow_dispatch."""
    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not configured."}), 404

    body = request.get_json(silent=True) or {}
    environment = str(body.get("environment", "DEV")).strip().upper()
    action_type = str(body.get("action_type", "release")).strip().lower()  # release, promote, rollback
    version = str(body.get("version", "")).strip()
    target_environment = str(body.get("target_environment", "")).strip().upper()
    service = str(body.get("service", "all")).strip()
    customer = str(body.get("customer", "")).strip()

    source_repo = app.get("source_repo")
    headers = release_management.get_provider()._k8s._github_headers()

    dispatch_inputs = {
        "action_type": action_type,
        "environment": environment,
        "service": service,
    }
    if version:
        dispatch_inputs["version"] = version
    if target_environment:
        dispatch_inputs["target_environment"] = target_environment
    if customer:
        dispatch_inputs["customer"] = customer

    # Dispatch to semantic-release.yaml workflow
    url = f"https://api.github.com/repos/{source_repo}/actions/workflows/semantic-release.yaml/dispatches"
    payload = {
        "ref": "master",
        "inputs": dispatch_inputs,
    }

    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=15)
        if resp.status_code in (200, 204):
            actor = getattr(request, "user", {}).get("username", "admin")
            database.audit(
                actor=actor,
                action="workflow_dispatched",
                target=f"{app_name}@{environment}",
                detail=dispatch_inputs,
            )
            return jsonify({
                "status": "dispatched",
                "application": app_name,
                "repository": source_repo,
                "inputs": dispatch_inputs,
            }), 200
        else:
            return jsonify({
                "error": "dispatch_failed",
                "status_code": resp.status_code,
                "response": resp.text,
            }), resp.status_code
    except Exception as exc:
        return jsonify({"error": "dispatch_exception", "detail": str(exc)}), 500
