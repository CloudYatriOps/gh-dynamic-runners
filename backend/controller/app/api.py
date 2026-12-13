"""Operator API consumed by the frontend.

Every mutating route and data access requires authorization. Authorization is
enforced here, server-side - the frontend hiding a control is not authorization.
Supports both 1-hour server-side UI sessions and ADMIN_API_TOKEN bearer tokens.
"""
import csv
import functools
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
from pathlib import Path
from typing import Callable, Optional, Dict, List, Tuple
from urllib.parse import quote, urlencode

import jwt
import requests
import yaml
from docker.errors import DockerException
from flask import Blueprint, Response, jsonify, redirect, request

from app import database, execution_log, github_client, metrics, platform_config, release_management, runners, secrets_store
from app.platform_config import ConfigError, platform, settings
from app.redact import redact

logger = logging.getLogger("runner-controller")
bp = Blueprint("api", __name__)

VERSION = os.getenv("CONTROLLER_VERSION", "dev")
GIT_SHA = os.getenv("CONTROLLER_GIT_SHA", "unknown")


def admin_token() -> str:
    return os.getenv("ADMIN_API_TOKEN", "")


SESSION_COOKIE = "ui_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "gh-dynamic-runners"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _secure_request() -> bool:
    return os.getenv("FORCE_SECURE_COOKIES") == "1" or request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https"


def set_session_cookie(response, token: str, max_age: int = 3600):
    response.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True, secure=_secure_request(), samesite="Strict", path="/")
    return response


def clear_session_cookie(response):
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=_secure_request(), samesite="Strict")
    return response


def get_authenticated_user() -> Optional[Dict]:
    """Resolves the caller from the Authorization header with full RBAC role details.

    Supports:
    - Authorization: Bearer <ADMIN_API_TOKEN> (automation / cli -> admin role)
    - Authorization: Bearer <session_token> (UI session -> role from db)
    - Authorization: Session <session_token>
    """
    auth_header = request.headers.get("Authorization", "").strip()
    bearer = auth_header[len("Bearer "):].strip() if auth_header.startswith("Bearer ") else ""
    token = request.cookies.get(SESSION_COOKIE, "").strip()

    expected_admin = admin_token()
    if bearer and expected_admin and hmac.compare_digest(bearer.encode("utf-8"), expected_admin.encode("utf-8")):
        return {
            "username": "admin",
            "role": "admin",
            "is_admin": True,
            "can_audit": True,
            "can_read": True,
            "auth_type": "token",
        }

    if not token:
        return None
    session = database.get_session(token)
    if not session:
        return None
    username = session["username"]
    user_record = database.get_user_by_username_or_email(username)
    if not user_record or not user_record.get("is_active", True):
        database.delete_session(token)
        return None

    role = user_record.get("role") or "read"
    return {
        "username": username,
        "role": role,
        "is_admin": role == "admin",
        "can_audit": role in ("admin", "audit"),
        "can_read": True,
        "force_reset": bool(user_record.get("force_reset", False)),
        "auth_type": "session",
        "expires_at": session.get("expires_at"),
        "token": token,
    }


def _require(capability: Optional[str], denied: str) -> Callable:
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            user = get_authenticated_user()
            if not user:
                return jsonify({"error": "unauthorized", "detail": "Authentication required. Please sign in."}), 401
            if user.get("auth_type") == "session" and request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
                return jsonify({"error": "csrf_rejected", "detail": "Missing or invalid request header."}), 403
            if capability and not user.get(capability):
                return jsonify({"error": "forbidden", "detail": denied}), 403
            if user.get("force_reset") and func.__name__ != "change_password":
                return jsonify({"error": "password_change_required", "detail": "Choose a new password before continuing."}), 403
            request.user = user
            return func(*args, **kwargs)
        return wrapper
    return decorator


require_auth = _require(None, "")
require_audit = _require("can_audit", "Audit or Administrator privilege required.")
require_admin = _require("is_admin", "Administrator privilege required.")


# --------------------------------------------------------------------------
# Auth & First-Run Setup routes
# --------------------------------------------------------------------------


@bp.get("/api/auth/state")
@bp.get("/api/auth/bootstrap-status")
def bootstrap_status():
    return jsonify({"needs_bootstrap": False})


@bp.post("/api/auth/bootstrap")
def bootstrap_first_admin():
    return jsonify({
        "error": "bootstrap_disabled",
        "detail": "The first administrator is created at deployment from the INITIAL_ADMIN_PASSWORD secret. Sign in with that account.",
    }), 403


def client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        try:
            depth = max(1, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))
        except ValueError:
            depth = 1
        if hops:
            return hops[-min(depth, len(hops))][:64]
    return (request.remote_addr or "unknown")[:64]


@bp.post("/api/auth/login")
def login():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", "")).strip()

    if not username or not password:
        return jsonify({"error": "invalid_request", "detail": "Username and password are required"}), 400

    ip = client_ip()
    wait = database.login_retry_after(username, ip)
    if wait:
        database.audit(username, "ui_login_throttled", result="denied", detail={"retry_after_seconds": wait, "ip": ip})
        response = jsonify({"error": "too_many_attempts", "detail": f"Too many failed sign-in attempts. Try again in {wait} seconds."})
        response.status_code = 429
        response.headers["Retry-After"] = str(wait)
        return response

    valid, user_data, reason = database.verify_user_credentials(username, password)
    if not valid:
        database.record_login_failure(username, ip)
        database.audit(username, "ui_login_failed", result="denied", detail={"reason": reason, "ip": ip})
        if reason == "account_inactive":
            return jsonify({"error": "account_inactive", "detail": "Account is disabled. Contact an administrator."}), 403
        if reason == "password_expired":
            return jsonify({"error": "password_expired", "detail": "This temporary password has expired. Ask an administrator to reset it."}), 401
        return jsonify({"error": "invalid_credentials", "detail": "Invalid username or password"}), 401

    auth_username = user_data["username"] if isinstance(user_data, dict) else (user_data or username)
    user_role = user_data.get("role", "admin") if isinstance(user_data, dict) else "admin"
    force_reset = user_data.get("force_reset", False) if isinstance(user_data, dict) else False

    database.clear_login_failures(username, ip)
    session = database.create_session(auth_username, ttl_seconds=3600)
    database.audit(auth_username, "ui_login_success", detail={"role": user_role, "auth_type": "session", "ttl_seconds": 3600})
    response = jsonify({
        "status": "ok",
        "username": auth_username,
        "role": user_role,
        "force_reset": force_reset,
        "expires_at": str(session.get("expires_at", "")),
    })
    return set_session_cookie(response, session["session_token"])


@bp.post("/api/auth/logout")
def logout():
    user = get_authenticated_user()
    if user and user.get("token"):
        database.delete_session(user["token"])
        database.audit(user["username"], "ui_logout")
    return clear_session_cookie(jsonify({"status": "ok"}))


@bp.get("/api/auth/session")
def session_check():
    user = get_authenticated_user()
    if not user:
        return jsonify({"authenticated": False})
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


def _sso_discovery(issuer_url: str) -> Dict:
    base = issuer_url.strip().rstrip("/")
    if not base:
        raise ValueError("SSO issuer URL is not configured")
    resp = requests.get(f"{base}/.well-known/openid-configuration", timeout=10)
    resp.raise_for_status()
    return resp.json()


def _sso_redirect_uri(sso_cfg: Dict) -> str:
    configured = (sso_cfg.get("redirect_uri") or "").strip()
    if configured:
        return configured
    proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "https"
    host = request.headers.get("X-Forwarded-Host") or request.host
    return f"{proto}://{host}/api/auth/sso/callback"


@bp.get("/api/auth/sso/status")
def sso_status():
    cfg = database.get_sso_settings(include_secret=False)
    enabled = bool(cfg.get("enabled") and cfg.get("issuer_url") and cfg.get("client_id") and cfg.get("has_client_secret"))
    return jsonify({
        "enabled": enabled,
        "provider_name": cfg.get("provider_name") or "SSO",
    })


@bp.get("/api/auth/sso/login")
def sso_login():
    cfg = database.get_sso_settings(include_secret=True)
    if not (cfg.get("enabled") and cfg.get("issuer_url") and cfg.get("client_id") and cfg.get("client_secret")):
        return jsonify({"error": "sso_not_configured", "detail": "SSO is not enabled or configured"}), 400
    try:
        doc = _sso_discovery(cfg["issuer_url"])
    except Exception as exc:
        logger.warning("sso_discovery_failed", extra={"component": "auth", "error": type(exc).__name__})
        return jsonify({"error": "sso_discovery_failed", "detail": f"Could not reach OIDC discovery endpoint: {type(exc).__name__}"}), 502

    auth_endpoint = doc.get("authorization_endpoint")
    if not auth_endpoint:
        return jsonify({"error": "sso_discovery_invalid", "detail": "authorization_endpoint missing from OIDC metadata"}), 502

    state = secrets.token_urlsafe(24)
    params = urlencode({
        "client_id": cfg["client_id"],
        "response_type": "code",
        "scope": cfg.get("scopes") or "openid email profile",
        "redirect_uri": _sso_redirect_uri(cfg),
        "state": state,
    })
    resp = redirect(f"{auth_endpoint}?{params}", code=302)
    resp.set_cookie("sso_state", state, max_age=300, httponly=True, samesite="Lax", path="/", secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")
    return resp


@bp.get("/api/auth/sso/callback")
def sso_callback():
    err = request.args.get("error")
    if err:
        return redirect(f"/?sso_error={quote(err)}", code=302)

    code = request.args.get("code", "").strip()
    state = request.args.get("state", "").strip()
    cookie_state = request.cookies.get("sso_state", "").strip()
    if not code or not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
        return redirect("/?sso_error=invalid_state", code=302)

    cfg = database.get_sso_settings(include_secret=True)
    if not (cfg.get("enabled") and cfg.get("issuer_url") and cfg.get("client_id") and cfg.get("client_secret")):
        return redirect("/?sso_error=sso_not_configured", code=302)

    try:
        doc = _sso_discovery(cfg["issuer_url"])
        token_endpoint = doc.get("token_endpoint")
        if not token_endpoint:
            return redirect("/?sso_error=missing_token_endpoint", code=302)

        token_resp = requests.post(
            token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _sso_redirect_uri(cfg),
                "client_id": cfg["client_id"],
                "client_secret": cfg["client_secret"],
            },
            timeout=15,
        )
        token_resp.raise_for_status()
        tokens = token_resp.json()

        claims = {}
        if tokens.get("id_token"):
            # Token was just received directly over TLS from the IdP token endpoint.
            claims = jwt.decode(tokens["id_token"], options={"verify_signature": False})
        if (not claims.get("email") and not claims.get("preferred_username")) and doc.get("userinfo_endpoint") and tokens.get("access_token"):
            ui_resp = requests.get(
                doc["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
                timeout=10,
            )
            if ui_resp.status_code == 200:
                claims.update(ui_resp.json())

        email = (claims.get("email") or "").strip().lower()
        preferred = (claims.get("preferred_username") or claims.get("upn") or claims.get("sub") or "").strip()
        identifier = email or preferred
        if not identifier:
            return redirect("/?sso_error=missing_identity", code=302)

        def _resolve_sso_role() -> str:
            gmap = cfg.get("group_role_map") or {}
            groups = claims.get("groups") or []
            if isinstance(groups, str):
                groups = [groups]
            priority = {"admin": 3, "audit": 2, "read": 1}
            matched = ""
            for g in groups:
                r = gmap.get(str(g).strip())
                if r in priority and priority[r] > priority.get(matched, 0):
                    matched = r
            if matched:
                return matched
            fallback = str(cfg.get("default_role") or "read").strip().lower()
            return "read" if fallback == "viewer" else fallback

        resolved_role = _resolve_sso_role()

        user_rec = database.get_user_by_username_or_email(identifier)
        if not user_rec and email and preferred and email != preferred:
            user_rec = database.get_user_by_username_or_email(preferred)

        if not user_rec:
            if not cfg.get("auto_create_users", True):
                database.audit(identifier, "sso_login_denied", result="denied", detail={"reason": "user_not_provisioned"})
                return redirect("/?sso_error=user_not_provisioned", code=302)
            uname = re.sub(r"[^a-zA-Z0-9_.\-@]", "_", (preferred or email).split("@")[0] if "@" in (preferred or email) else identifier)[:64]
            if database.get_user_by_username_or_email(uname):
                uname = f"{uname}_{secrets.token_hex(2)}"
            database.upsert_user(
                username=uname,
                password=secrets.token_urlsafe(32),
                email=email or None,
                role=resolved_role,
                is_active=True,
                force_reset=False,
            )
            user_rec = database.get_user_by_username_or_email(uname)
        elif (cfg.get("group_role_map") and claims.get("groups")
              and resolved_role != user_rec.get("role")):
            database.upsert_user(
                username=user_rec["username"],
                role=resolved_role,
                is_active=user_rec.get("is_active", True),
            )
            user_rec = database.get_user_by_username_or_email(user_rec["username"])

        if not user_rec or not user_rec.get("is_active", True):
            return redirect("/?sso_error=account_inactive", code=302)

        auth_username = user_rec["username"]
        database.record_user_login(auth_username)
        session = database.create_session(auth_username, ttl_seconds=3600)
        database.audit(auth_username, "sso_login_success", detail={"provider": cfg.get("provider_name"), "role": user_rec.get("role")})

        resp = redirect("/", code=302)
        resp.delete_cookie("sso_state", path="/")
        return set_session_cookie(resp, session["session_token"])
    except Exception as exc:
        logger.exception("sso_callback_failed", extra={"component": "auth", "error": type(exc).__name__})
        return redirect("/?sso_error=sso_callback_failed", code=302)


@bp.post("/api/auth/change-password")
@require_auth
def change_password():
    body = request.get_json(silent=True) or {}
    current_password = str(body.get("current_password", "")).strip()
    new_password = str(body.get("new_password", "")).strip()

    if not new_password or len(new_password) < 8:
        return jsonify({"error": "invalid_password", "detail": "New password must be at least 8 characters long."}), 400

    caller = request.user["username"]
    user_record = database.get_user_by_username_or_email(caller) if request.user.get("auth_type") == "session" else None
    if not user_record:
        return jsonify({"error": "not_a_user_account", "detail": "This caller is not a user account and has no password to change."}), 400
    if not database.verify_password(current_password, user_record["password_hash"]):
        return jsonify({"error": "invalid_current_password", "detail": "Current password is incorrect."}), 400

    database.set_user_password(caller, new_password, force_reset=False)
    database.delete_sessions_for_user(caller)
    fresh = database.create_session(caller, ttl_seconds=3600)
    database.audit(caller, "user_password_changed", target=caller, detail={"role": user_record.get("role")})
    return set_session_cookie(jsonify({"status": "ok", "message": "Password changed. Other sessions for this account were signed out."}), fresh["session_token"])


@bp.post("/api/auth/forgot-password")
def forgot_password():
    from app.mailer import send_email, smtp_configured
    body = request.get_json(silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    if not email or "@" not in email:
        return jsonify({"error": "invalid_email", "detail": "A valid email address is required"}), 400

    if not smtp_configured():
        return jsonify({
            "error": "smtp_not_configured",
            "detail": "Email delivery is not configured on this controller, so a reset code cannot be sent. Ask an administrator to reset your password.",
        }), 503

    generic = {"status": "sent", "message": "If an account with that email exists, a reset code has been sent to it."}
    user_record = database.get_user_by_username_or_email(email)
    if not user_record or not user_record.get("is_active", True):
        return jsonify(generic)

    username = user_record["username"]
    reset_token = database.create_password_reset_token(username, ttl_seconds=3600)
    if not reset_token:
        return jsonify({"error": "database_error", "detail": "Could not generate reset token"}), 500

    success, err_msg = send_email(user_record["email"] or email, "Dynamic Runners - Password Reset Request", _reset_code_email(username, reset_token, "A password reset was requested for your Dynamic Runners account."))
    if success:
        database.audit("auth", "password_reset_dispatched", target=username)
    else:
        database.audit("auth", "password_reset_email_failed", target=username, result="failed", detail={"error": err_msg})
    return jsonify(generic)


def _reset_code_email(username: str, reset_token: str, reason: str) -> str:
    return (
        f"Hello {username},\n\n"
        f"{reason}\n\n"
        f"Your single-use password reset code is:\n{reset_token}\n\n"
        f"Open the sign-in page, choose Forgot your password, then enter this code and a new password. "
        f"The code expires in 1 hour. Your current password keeps working until you complete the reset.\n\n"
        f"If you did not expect this, notify your administrator."
    )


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

    database.set_user_password(username, new_password, force_reset=False)
    database.delete_sessions_for_user(username)
    database.audit("auth", "password_reset_confirmed", target=username)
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

    provided_password = str(body.get("password", "")).strip()
    temp_password = None
    if provided_password:
        if len(provided_password) < 8:
            return jsonify({"error": "invalid_password", "detail": "Password must be at least 8 characters long."}), 400
        password_to_store = provided_password
        expires_seconds = None
        force_reset = bool(body.get("force_password_reset", False))
    else:
        if not smtp_configured():
            return jsonify({
                "error": "delivery_unavailable",
                "detail": "Email delivery is not configured on this controller, so a generated temporary password could not reach the user. Enter a password for this account.",
            }), 409
        temp_password = secrets.token_urlsafe(16)
        password_to_store = temp_password
        expires_seconds = 3600
        force_reset = True

    database.upsert_user(
        username=username,
        password=password_to_store,
        email=email,
        role=role,
        is_active=True,
        force_reset=force_reset,
        expires_in_seconds=expires_seconds,
    )

    caller = request.user["username"]
    email_sent = False
    if smtp_configured():
        pwd_msg = (
            f"Your temporary password is:\n{temp_password}\n\nIt expires in 1 hour and you will be asked to choose a new one when you sign in."
            if temp_password
            else "Your administrator has set the password for this account and will give it to you directly."
        )
        text = (
            f"Hello {username},\n\n"
            f"An account has been created for you on the Dynamic Runners platform with role: {role}.\n\n"
            f"{pwd_msg}"
        )
        email_sent, _ = send_email(email, "Your New Dynamic Runners Account", text)

    if temp_password and not email_sent:
        database.delete_user(username)
        database.audit(caller, "user_created", target=username, result="failed", detail={"reason": "temporary_password_not_delivered"})
        return jsonify({
            "error": "email_delivery_failed",
            "detail": "The temporary password could not be emailed, so the account was not created. Enter a password for this account instead.",
        }), 502

    database.audit(caller, "user_created", target=username, detail={"email": email, "role": role, "force_reset": force_reset})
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

    target = database.get_user_by_username_or_email(username)
    if not target:
        return jsonify({"error": "user_not_found"}), 404
    loses_admin = (role and role != "admin") or is_active is False
    if loses_admin and target.get("role") == "admin" and target.get("is_active", True):
        active_admins = [u for u in database.list_users() if u.get("role") == "admin" and u.get("is_active", True)]
        if len(active_admins) <= 1:
            return jsonify({
                "error": "last_administrator",
                "detail": "This is the only active administrator. Make another account an administrator first.",
            }), 409

    success = database.update_user_profile(
        username=username,
        email=email,
        role=role,
        is_active=is_active,
        force_reset=force_reset,
    )
    if not success:
        return jsonify({"error": "user_not_found"}), 404
    if is_active is False:
        database.delete_sessions_for_user(username)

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

    username = user_record["username"]
    caller = request.user["username"]
    body = request.get_json(silent=True) or {}
    supplied = str(body.get("temporary_password") or "").strip()

    if supplied:
        if len(supplied) < 12:
            return jsonify({"error": "invalid_password", "detail": "A temporary password must be at least 12 characters long."}), 400
        database.set_user_password(username, supplied, force_reset=True, expires_in_seconds=3600)
        database.delete_sessions_for_user(username)
        database.audit(caller, "admin_reset_user_password", target=username, detail={"delivery": "admin_supplied"})
        return jsonify({"status": "ok", "username": username, "delivery": "admin_supplied", "email_sent": False})

    if not smtp_configured() or not user_record.get("email"):
        return jsonify({
            "error": "delivery_unavailable",
            "detail": "A reset code cannot be delivered: email is not configured on this controller or this user has no email address. The current password is unchanged. Set a temporary password instead and give it to the user directly.",
        }), 409

    reset_token = database.create_password_reset_token(username, ttl_seconds=3600)
    if not reset_token:
        return jsonify({"error": "database_error", "detail": "Could not generate a reset code. The current password is unchanged."}), 500
    sent, err_msg = send_email(user_record["email"], "Dynamic Runners - Password Reset", _reset_code_email(username, reset_token, f"An administrator ({caller}) started a password reset for your Dynamic Runners account."))
    if not sent:
        database.audit(caller, "admin_reset_user_password", target=username, result="failed", detail={"delivery": "email", "error": err_msg})
        return jsonify({"error": "email_delivery_failed", "detail": "The reset email could not be sent. The current password is unchanged."}), 502

    database.audit(caller, "admin_reset_user_password", target=username, detail={"delivery": "email"})
    return jsonify({"status": "ok", "username": username, "delivery": "email", "email_sent": True})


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
    gh = github_client.verify_app_credentials()

    db_ok = not db.get("configured") or (bool(db.get("connected")) and db.get("migrated", True))
    gh_ok = not gh.get("configured") or bool(gh.get("connected"))
    is_ok = docker_ok and db_ok and gh_ok
    status = "ok" if is_ok else "degraded"

    body = {
        "status": status,
        "version": VERSION,
        "git_sha": GIT_SHA,
        "provisioning_paused": database.is_provisioning_paused(),
        "docker": {"available": docker_ok, "reason": docker_reason},
        "database": db,
        "github_app": gh,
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
    since_hours = request.args.get("since_hours", default=24, type=int)
    counts = database.state_counts(since_hours=since_hours)
    live = runners.active_summary()
    storage = runners.get_storage_health()
    paused = database.is_provisioning_paused()
    return jsonify({
        "execution_states": counts,
        "since_hours": since_hours,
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
    try:
        database.set_provisioning_paused(True, updated_by=caller)
    except Exception:
        logger.exception("provisioning_pause_not_saved", extra={"component": "api"})
        return jsonify({"error": "not_saved", "detail": "The pause could not be saved, so provisioning has NOT been paused. Check the database connection."}), 503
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
    try:
        database.set_provisioning_paused(False, updated_by=caller)
    except Exception:
        logger.exception("provisioning_resume_not_saved", extra={"component": "api"})
        return jsonify({"error": "not_saved", "detail": "The change could not be saved, so provisioning is still paused. Check the database connection."}), 503
    database.audit(caller, "provisioning_resumed", target="platform", detail={"paused": False})
    return jsonify({
        "status": "ok",
        "paused": False,
        "message": "Runner provisioning resumed. Eligible queued jobs will be provisioned.",
    })


@bp.get("/api/platform/email")
@require_admin
def get_platform_email():
    from app.mailer import get_smtp_config
    db_cfg = database.get_email_settings(include_secret=False)
    env_cfg = get_smtp_config()
    return jsonify({
        "email": db_cfg,
        "effective_smtp": env_cfg,
    })


@bp.put("/api/platform/email")
@require_admin
def put_platform_email():
    caller = request.user.get("username", "admin")
    body = request.get_json(silent=True) or {}
    saved = database.set_email_settings(body, updated_by=caller)
    database.audit(caller, "email_settings_updated", detail={"enabled": saved["enabled"], "smtp_host": saved["smtp_host"]})
    return jsonify({"status": "ok", "email": saved})


@bp.post("/api/platform/email/test")
@require_admin
def post_platform_email_test():
    from app.mailer import send_email
    caller = request.user.get("username", "admin")
    body = request.get_json(silent=True) or {}
    to_email = str(body.get("to") or "").strip()
    if not to_email or "@" not in to_email:
        return jsonify({"error": "invalid_recipient", "detail": "A valid recipient email address is required"}), 400
    ok, err = send_email(
        to_email,
        "[GHA Runners] Test Email Notification",
        f"This is a test email from GHA Dynamic Runners Control Plane (triggered by {caller}).",
    )
    if not ok:
        return jsonify({"error": "email_send_failed", "detail": err or "SMTP delivery failed"}), 400
    database.audit(caller, "email_test_sent", target=to_email)
    return jsonify({"status": "ok", "to": to_email})


@bp.get("/api/platform/sso")
@require_admin
def get_platform_sso():
    return jsonify({"sso": database.get_sso_settings(include_secret=False)})


@bp.put("/api/platform/sso")
@require_admin
def put_platform_sso():
    caller = request.user.get("username", "admin")
    body = request.get_json(silent=True) or {}
    saved = database.set_sso_settings(body, updated_by=caller)
    database.audit(caller, "sso_settings_updated", detail={"enabled": saved["enabled"], "provider_name": saved["provider_name"]})
    return jsonify({"status": "ok", "sso": saved})


@bp.get("/api/platform/retention")
@require_admin
def get_platform_retention():
    return jsonify({"retention": database.get_retention_settings()})


@bp.put("/api/platform/retention")
@require_admin
def put_platform_retention():
    caller = request.user.get("username", "admin")
    body = request.get_json(silent=True) or {}
    saved = database.set_retention_settings(body, updated_by=caller)
    database.audit(caller, "retention_settings_updated", detail={"enabled": saved["enabled"], "retention_hours": saved["retention_hours"]})
    return jsonify({"status": "ok", "retention": saved})


@bp.post("/api/platform/retention/sweep")
@require_admin
def post_platform_retention_sweep():
    caller = request.user.get("username", "admin")
    body = request.get_json(silent=True) or {}
    hours = body.get("retention_hours")
    deleted = database.purge_old_data(int(hours) if hours else None)
    database.audit(caller, "retention_sweep_manual", detail={"deleted": deleted})
    return jsonify({"status": "ok", "deleted": deleted, "retention": database.get_retention_settings()})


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
    since_hours = request.args.get("since_hours", default=None, type=int)
    return jsonify({"executions": redact(database.list_executions(limit=limit, state=state, since_hours=since_hours))})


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
    logs = {c: execution_log.read_log(execution_id, c) for c in execution_log.CATEGORIES}
    if not (logs.get("runner") or "").strip():
        live = runners.live_container_logs(execution_id)
        if live:
            logs["runner"] = live
    return jsonify({
        "execution_id": execution_id,
        "logs": redact(logs),
    })


@bp.get("/api/executions/<execution_id>/logs/<category>")
@require_auth
def execution_log_one(execution_id, category):
    if category not in execution_log.CATEGORIES:
        return jsonify({"error": "unknown_category", "known": list(execution_log.CATEGORIES)}), 400
    content = execution_log.read_log(execution_id, category)
    if category == "runner" and not (content or "").strip():
        content = runners.live_container_logs(execution_id)
    return jsonify({
        "execution_id": execution_id,
        "category": category,
        "content": redact(content),
    })


@bp.get("/api/runners")
@require_auth
def list_runners():
    return jsonify(runners.active_summary())


@bp.delete("/api/runners/<identifier>")
@require_admin
def delete_runner_container(identifier: str):
    caller = request.user.get("username", "admin")
    ok = runners.terminate_runner(identifier, reason="admin_manual_terminate")
    if not ok:
        return jsonify({"error": "container_not_found_or_cannot_terminate", "identifier": identifier}), 404
    database.audit(caller, "runner_container_terminated", target=identifier)
    return jsonify({"status": "ok", "terminated": identifier})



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
                "runner_group": p.runner_group,
                "runner_tags": p.runner_tags,
                "docker_socket": p.docker_socket,
                "app_token": p.app_token,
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
    database.audit(request.user["username"], "capacity_changed", target=scope,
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
    database.audit(request.user["username"], "capacity_override_deleted", target=scope)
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
    if not (source.startswith("/") or source.startswith("${HOST_HOME}") or re.match(r"^[a-zA-Z]:[/\\]", source)):
        return "Source path must be an absolute path (starting with '/' or '${HOST_HOME}')"
    host_home = (os.getenv("HOST_HOME") or platform_config.detect_host_home()).replace("\\", "/").rstrip("/")
    expanded = source.replace("\\", "/").replace("${HOST_HOME}", host_home).rstrip("/")
    if expanded.endswith("docker.sock"):
        return "The Docker socket cannot be mounted as a credential. Grant host Docker access on the runner profile instead."
    if not any(expanded.startswith(root + "/") for root in (host_home, "/home") if root):
        return f"Source path must be inside {host_home} or another home directory under /home. Other host paths cannot be mounted into runners."
    return None


def validate_credential_target_path(target: str) -> Optional[str]:
    if not target.startswith("/") or target.rstrip("/") == "":
        return "Target path must be an absolute path inside the runner, starting with '/'"
    if ".." in target:
        return "Target path cannot contain '..'"
    if target.rstrip("/").endswith("docker.sock"):
        return "A credential cannot be mounted over the Docker socket path."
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
            outcome = {
                "valid": is_readable,
                "exists": True,
                "kind": kind,
                "readable": is_readable,
                "expanded_path": expanded,
            }
            if is_readable:
                outcome["message"] = f"{kind} exists and the controller can read it."
            else:
                outcome["error"] = f"{kind} exists but the controller cannot read it."
            return jsonify(outcome)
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
            for alt in ("/home/runner", "/root"):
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
    if not request.user.get("is_admin"):
        for cred in combined:
            cred["env"] = {}
            cred["source"] = ""
            cred["availability_detail"] = ""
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
    target_err = validate_credential_target_path(target)
    if target_err:
        return jsonify({"error": "invalid_target", "detail": target_err}), 400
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

    existing_cfg = database.get_credential_config(name)
    requested_source = str(body.get("source", "")).strip()
    source_changed = bool(requested_source) and requested_source != ((existing_cfg or {}).get("source") or "")
    keep_content = content is None and not clear_content and not source_changed and bool(existing_cfg and existing_cfg.get("has_content"))
    try:
        database.upsert_credential_config(
            name=name, source=source, target=target, mode=mode, env=env,
            is_active=is_active, content=content, file_name=file_name, file_type=file_type,
            keep_content=keep_content,
        )
    except secrets_store.SecretsError as exc:
        return jsonify({"error": "encryption_unavailable", "detail": f"Credential content cannot be stored: {exc}. Nothing was saved."}), 503
    # Mask secrets in audit trail: never log plaintext content
    database.audit(request.user["username"], "credential_configured", target=name,
                   detail={"name": name, "target": target, "mode": mode, "env_keys": list(env.keys()),
                           "has_content": bool(content) or keep_content, "file_name": file_name, "is_active": is_active})
    return jsonify({
        "name": name, "source": source, "target": target, "mode": mode,
        "is_active": is_active, "has_content": bool(content) or keep_content, "file_name": file_name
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
    database.audit(request.user["username"], "credential_deleted", target=name)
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
            "runner_group": p.runner_group,
            "runner_tags": p.runner_tags,
            "docker_socket": p.docker_socket,
            "app_token": p.app_token,
            "image": p.image,
            "cpu_limit": p.cpu_limit,
            "memory_limit": p.memory_limit,
            "pids_limit": p.pids_limit,
            "required_credentials": p.required_credentials,
            "optional_credentials": p.optional_credentials,
            "is_active": p.is_active,
        })
    return jsonify({"profiles": result})


@bp.put("/api/profiles")
@require_admin
def put_profile():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    runner_group = str(body.get("runner_group", "")).strip()
    image = str(body.get("image", "")).strip()
    stored = database.get_runner_profile(str(body.get("name", "")).strip()) or {}
    docker_socket = body["docker_socket"] is True if "docker_socket" in body else bool(stored.get("docker_socket"))
    app_token = body["app_token"] is True if "app_token" in body else bool(stored.get("app_token"))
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
        env=env, is_active=is_active, docker_socket=docker_socket, app_token=app_token,
    )
    database.audit(request.user["username"], "runner_profile_saved", target=name,
                   detail={"name": name, "runner_group": runner_group, "runner_tags": runner_tags, "image": image, "is_active": is_active,
                           "docker_socket": docker_socket, "app_token": app_token})
    return jsonify({"name": name, "runner_group": runner_group, "runner_tags": runner_tags, "image": image, "is_active": is_active,
                    "docker_socket": docker_socket, "app_token": app_token})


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
            runner_group=yaml_prof.runner_group,
            runner_tags=yaml_prof.runner_tags,
            docker_socket=yaml_prof.docker_socket,
            app_token=yaml_prof.app_token,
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

    database.audit(request.user["username"], "runner_profile_toggled", target=name, detail={"is_active": is_active})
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
    database.audit(request.user["username"], "runner_profile_deleted", target=name)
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
    database.audit(request.user["username"], "schedule_changed", target=name,
                   detail={"enabled": enabled, "idle_threshold_secs": idle, "interval_secs": interval})
    return jsonify({"name": name, "enabled": enabled,
                    "idle_threshold_secs": idle, "interval_secs": interval})


@bp.delete("/api/schedules/<name>")
@require_admin
def remove_schedule(name):
    database.delete_schedule(name)
    database.audit(request.user["username"], "schedule_deleted", target=name)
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
    database.record_cleanup_run("manual", sum(result.values()), result)
    database.audit(request.user["username"], "manual_cleanup", result="ok", detail=result)
    return jsonify(result)


# --------------------------------------------------------------------------
# Audit Trail
# --------------------------------------------------------------------------


@bp.get("/api/audit")
@require_audit
def get_audit():
    limit = request.args.get("limit", default=100, type=int)
    return jsonify({"events": redact(database.list_audit(limit=limit))})


@bp.get("/api/audit/export")
@require_audit
def export_audit():
    limit = request.args.get("limit", default=500, type=int)
    fmt = (request.args.get("format", default="json") or "json").strip().lower()
    events = redact(database.list_audit(limit=limit))
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["created_at", "actor", "action", "target", "result", "correlation_id", "detail"])
        for ev in events:
            writer.writerow([
                str(ev.get("created_at") or ""),
                str(ev.get("actor") or ""),
                str(ev.get("action") or ""),
                str(ev.get("target") or ""),
                str(ev.get("result") or ""),
                str(ev.get("correlation_id") or ""),
                json.dumps(ev.get("detail") or {}),
            ])
        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=audit-trail.csv"},
        )
    return Response(
        json.dumps({"events": events}, default=str, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=audit-trail.json"},
    )


@bp.get("/api/analytics/savings")
@require_auth
def get_analytics_savings():
    hours = request.args.get("hours", default=24, type=int)
    rate = request.args.get("rate_per_minute", default=0.008, type=float)
    return jsonify(database.get_analytics_summary(hours=hours, rate_per_minute=rate))


@bp.post("/api/webhooks/github")
def github_webhook():
    """Optional hybrid webhook receiver for sub-second workflow_job provisioning."""
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
    if not secret:
        metrics.WEBHOOK_EVENTS.labels(event="unknown", result="unconfigured").inc()
        return jsonify({"error": "webhook_secret_not_configured"}), 401

    sig_header = request.headers.get("X-Hub-Signature-256", "")
    raw_body = request.get_data() or b""
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig_header, expected):
        metrics.WEBHOOK_EVENTS.labels(event=request.headers.get("X-GitHub-Event", "unknown"), result="invalid_signature").inc()
        return jsonify({"error": "invalid_signature"}), 401

    event = request.headers.get("X-GitHub-Event", "")
    delivery_id = request.headers.get("X-GitHub-Delivery", "")
    payload = request.get_json(silent=True) or {}

    if event == "ping":
        metrics.WEBHOOK_EVENTS.labels(event="ping", result="ok").inc()
        return jsonify({"status": "pong"})

    if event != "workflow_job" or payload.get("action") != "queued":
        metrics.WEBHOOK_EVENTS.labels(event=event or "unknown", result="ignored").inc()
        return jsonify({"status": "ignored"})

    if database.is_provisioning_paused():
        metrics.WEBHOOK_EVENTS.labels(event="workflow_job", result="paused").inc()
        return jsonify({"status": "paused"}), 202

    job = payload.get("workflow_job") or {}
    repo = (payload.get("repository") or {}).get("full_name") or ""
    job_id = job.get("id")
    if job_id and database.find_execution_by_job(job_id):
        metrics.WEBHOOK_EVENTS.labels(event="workflow_job", result="duplicate").inc()
        return jsonify({"status": "already_provisioned"})

    sender = (payload.get("sender") or {}).get("login") or ""
    metadata = {
        "actor": (job.get("triggering_actor") or {}).get("login") or sender,
        "workflow_name": job.get("workflow_name") or "",
        "head_branch": job.get("head_branch") or "",
        "head_sha": job.get("head_sha") or "",
        "queued_at": job.get("created_at"),
        "retry_count": 0,
    }
    res = runners.start_runner(job, delivery=delivery_id, repository=repo, metadata=metadata)
    metrics.WEBHOOK_EVENTS.labels(event="workflow_job", result="started" if res.get("started") else "skipped").inc()
    return jsonify(res), 202 if res.get("started") else 200


# --------------------------------------------------------------------------
# Release Management (GitOps Releases)
# --------------------------------------------------------------------------


@bp.get("/api/releases/overview")
@require_auth
def get_releases_overview():
    """Returns normalized release summary, dynamic matrix, attention items, and integration states."""
    provider = release_management.get_provider()
    return jsonify(_annotate_deploy_mode(provider.get_overview()))


@bp.get("/api/releases/matrix")
@require_auth
def get_releases_matrix():
    """Returns application release matrix and dynamic stage columns."""
    provider = release_management.get_provider()
    overview = _annotate_deploy_mode(provider.get_overview())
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
    deploy_mode = _deploy_mode(database.get_release_application(app_name))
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
                    "deploy_mode": deploy_mode,
                })
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found or no release data available"}), 404
    return jsonify({**detail, "deploy_mode": deploy_mode})


@bp.get("/api/releases/health")
@require_auth
def get_releases_health():
    """Health check for release management providers without leaking secrets."""
    provider = release_management.get_provider()
    return jsonify(provider.get_health())


# --------------------------------------------------------------------------
# Authoritative Release Versions & Deployment Control Plane APIs
# --------------------------------------------------------------------------

@bp.get("/api/releases/<app_name>/versions/current")
@require_auth
def get_current_app_version(app_name):
    """GET current authoritative semantic version, next version prediction, and metadata."""
    current = database.get_current_release_version(app_name)
    maj, min_v, pat = (current.get("major", 0), current.get("minor", 0), current.get("patch", 0)) if current else (0, 0, 0)

    return jsonify({
        "application": app_name,
        "current_version": current.get("version") if current else None,
        "current_release": current,
        "next_versions": {
            "patch": f"{maj}.{min_v}.{pat + 1}",
            "minor": f"{maj}.{min_v + 1}.0",
            "major": f"{maj + 1}.0.0",
        },
        "version_policy": "semantic_versioning",
        "authority": "gh-dynamic-runners",
    })


@bp.get("/api/releases/<app_name>/versions/<version>")
@require_auth
def get_registered_version(app_name, version):
    """GET one registered version with its per-service artifacts."""
    record = database.get_version_by_name(app_name, version)
    if not record:
        return jsonify({"error": "version_not_registered", "detail": f"Version {version.lstrip('v')} is not registered for {app_name}."}), 404
    return jsonify({"release": record})


@bp.get("/api/releases/<app_name>/versions")
@require_auth
def get_app_version_history(app_name):
    """GET version history list for an application."""
    history = database.get_version_history(app_name, limit=100)
    return jsonify({
        "application": app_name,
        "total": len(history),
        "versions": history,
    })


@bp.post("/api/releases/<app_name>/versions/register")
@require_admin
def post_register_release_version(app_name):
    """POST /register release version from GitHub Actions workflow or UI.
    
    Accepts:
    - change_type: 'MAJOR' | 'MINOR' | 'PATCH'
    - commit_sha: str
    - explicit_version: Optional[str] (e.g. '1.5.4')
    - source_repo, deploy_repo, pr_number, pr_title, author, release_summary, image, image_digest
    """
    body = request.get_json(silent=True) or {}
    change_type = str(body.get("change_type", "PATCH")).upper().strip()
    commit_sha = str(body.get("commit_sha", "")).strip()
    source_repo = str(body.get("source_repo", "")).strip()
    deploy_repo = str(body.get("deploy_repo", "")).strip()
    pr_number = body.get("pr_number")
    pr_title = str(body.get("pr_title", "")).strip()
    author = str(body.get("author", "")).strip()
    release_summary = str(body.get("release_summary", "")).strip()
    image = str(body.get("image", "")).strip()
    image_digest = str(body.get("image_digest", "")).strip()
    explicit_version = str(body.get("explicit_version", "")).strip() or None
    classification_source = str(body.get("classification_source", "conventional_commit")).strip()
    source_ref = str(body.get("source_ref", "")).strip()
    if not _NAME_RE.match(source_ref):
        return jsonify({"error": "invalid_source_ref", "detail": "source_ref may contain only letters, numbers, dots, underscores, slashes and hyphens."}), 400
    if not commit_sha:
        return jsonify({"error": "commit_sha_required", "detail": "commit_sha is required: a version is registered for a specific commit."}), 400
    if explicit_version and not re.match(r"^v?\d+\.\d+\.\d+$", explicit_version):
        return jsonify({"error": "invalid_version", "detail": "explicit_version must be MAJOR.MINOR.PATCH."}), 400

    user = get_authenticated_user()
    if not author and user:
        author = user.get("username", "operator")

    try:
        reg = database.register_release_version(
            app_name=app_name,
            change_type=change_type,
            commit_sha=commit_sha,
            source_repo=source_repo,
            deploy_repo=deploy_repo,
            pr_number=pr_number,
            pr_title=pr_title,
            author=author,
            release_summary=release_summary,
            image=image,
            image_digest=image_digest,
            explicit_version=explicit_version,
            classification_source=classification_source,
            source_ref=source_ref,
        )
    except database.VersionConflict as exc:
        return jsonify({"error": "version_conflict", "detail": str(exc)}), 409

    database.audit(
        actor=user.get("username", "system") if user else "system",
        action="release_version_registered",
        target=f"{app_name}:{reg.get('version')}",
        detail=reg,
    )
    try:
        from app.mailer import send_notification
        send_notification(
            "release",
            f"[GHA Runners] Release registered: {app_name} v{reg.get('version')}",
            f"Application: {app_name}\nVersion: v{reg.get('version')}\nChange type: {change_type}\nAuthor: {author}\nCommit: {commit_sha}\nSummary: {release_summary or pr_title or 'N/A'}\n",
        )
    except Exception:
        pass

    return jsonify({"registered": True, "release": reg}), 201


@bp.post("/api/releases/<app_name>/versions/<version>/artifacts")
@require_admin
def post_register_release_artifact(app_name, version):
    """POST one service's immutable artifact (image + digest) onto an already-registered release version.

    A multi-service release (for example frontend, admin and execution services) calls this once
    per service so the version record's artifact set reflects every built image, not just one.
    """
    body = request.get_json(silent=True) or {}
    service = str(body.get("service", "")).strip()
    image = str(body.get("image", "")).strip()
    image_digest = str(body.get("image_digest", "")).strip()

    if not service or not image or not image_digest:
        return jsonify({"error": "service, image, and image_digest are required"}), 400

    try:
        artifact = database.record_release_artifact(
            app_name=app_name,
            version=version,
            service=service,
            image=image,
            image_digest=image_digest,
        )
    except database.VersionNotRegistered as exc:
        return jsonify({"error": "version_not_registered", "detail": str(exc)}), 404
    except database.VersionConflict as exc:
        return jsonify({"error": "version_conflict", "detail": str(exc)}), 409

    user = get_authenticated_user()
    database.audit(
        actor=user.get("username", "system") if user else "system",
        action="release_artifact_registered",
        target=f"{app_name}:{version}:{service}",
        detail=artifact,
    )

    return jsonify({"registered": True, "artifact": artifact}), 201


DEPLOY_TOKENS = {
    "environment", "environment_lower", "customer", "target", "version", "version_tag", "commit_sha",
    "deployment_id", "action", "source_ref", "service", "change_type",
}
VERSION_TOKENS = {"version", "version_tag"}
SOURCE_TOKENS = {"source_ref", "service", "change_type"}
_TOKEN_RE = re.compile(r"\{(\w+)\}")
_WORKFLOW_FILE_RE = re.compile(r"^[\w.-]+\.ya?ml$")
_REF_RE = re.compile(r"^[\w./-]+$")
_NAME_RE = re.compile(r"^[\w./-]*$")
_CUSTOMER_RE = re.compile(r"^[\w-]*$")
_CHANGE_TYPES = ("AUTO", "PATCH", "MINOR", "MAJOR")


def _deploy_mode(app_cfg: Optional[Dict]) -> str:
    if not app_cfg or not app_cfg.get("deploy_workflow") or not app_cfg.get("deploy_ref"):
        return "unconfigured"
    used = {t for v in (app_cfg.get("deploy_inputs") or {}).values() for t in _TOKEN_RE.findall(str(v))}
    versioned = bool(used & VERSION_TOKENS)
    if versioned and used & SOURCE_TOKENS:
        return "both"
    return "existing_version" if versioned else "source_release"


def _with_deploy_mode(app_cfg: Dict) -> Dict:
    return {**app_cfg, "deploy_mode": _deploy_mode(app_cfg)}


def _annotate_deploy_mode(payload: Dict) -> Dict:
    modes = {a["app_name"]: _deploy_mode(a) for a in database.list_release_applications()}
    for app in payload.get("applications", []):
        app["deploy_mode"] = modes.get(app.get("application"), "unconfigured")
    return payload


def _validate_deploy_config(workflow: str, ref: str, inputs: Dict) -> Optional[str]:
    if not workflow and not ref and not inputs:
        return None
    if not _WORKFLOW_FILE_RE.match(workflow):
        return "deploy_workflow must be a workflow file name such as deploy.yaml."
    if not _REF_RE.match(ref):
        return "deploy_ref must be the branch or tag the workflow is dispatched on."
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in inputs.items()):
        return "deploy_inputs must map input names to text templates."
    unknown = {t for v in inputs.values() for t in _TOKEN_RE.findall(v)} - DEPLOY_TOKENS
    if unknown:
        return f"deploy_inputs uses unknown tokens: {', '.join(sorted(unknown))}. Allowed: {', '.join(sorted(DEPLOY_TOKENS))}."
    return None


def _render_inputs(template: Dict[str, str], values: Dict[str, str]) -> Dict[str, str]:
    rendered = {}
    for name, tpl in template.items():
        out = _TOKEN_RE.sub(lambda m: values.get(m.group(1), ""), tpl).strip()
        if out:
            rendered[name] = out
    return rendered


def _dispatch_release_workflow(app_cfg: Dict, values: Dict[str, str]) -> Tuple[bool, str, int]:
    repo = app_cfg.get("source_repo", "")
    workflow = app_cfg["deploy_workflow"]
    ref = app_cfg["deploy_ref"]
    if "/" not in repo:
        return False, "The application has no source repository configured. Register it under Applications first.", 409
    try:
        token = github_client.api_token()
    except (ConfigError, requests.RequestException) as exc:
        return False, f"The controller could not obtain a GitHub token to dispatch the workflow: {exc}", 502
    if not token:
        return False, "No GitHub token is configured on the controller, so the workflow cannot be dispatched.", 502
    inputs = _render_inputs(app_cfg.get("deploy_inputs") or {}, values)
    try:
        resp = requests.post(
            f"https://api.github.com/repos/{repo}/actions/workflows/{quote(workflow, safe='')}/dispatches",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            json={"ref": ref, "inputs": inputs},
            timeout=10,
        )
    except requests.RequestException as exc:
        return False, f"Workflow dispatch request failed: {exc}", 502
    if resp.status_code not in (200, 204):
        try:
            message = str(resp.json().get("message", ""))
        except ValueError:
            message = ""
        suffix = f": {message}" if message else ""
        return False, f"GitHub rejected the dispatch of {workflow} on {ref} in {repo} (HTTP {resp.status_code}){suffix}.", 502
    return True, f"Dispatched {workflow} on {ref} in {repo} with inputs {json.dumps(inputs, sort_keys=True)}.", 202


def _release_target(app_name: str, environment: str, customer: str):
    app_cfg = database.get_release_application(app_name)
    if not app_cfg:
        return None, (jsonify({"error": "application_not_registered", "detail": f"{app_name} is not a registered application."}), 404)
    if not environment:
        return None, (jsonify({"error": "environment_required"}), 400)
    known = [str(e).upper() for e in app_cfg.get("environments", [])]
    if environment not in known:
        return None, (jsonify({"error": "unknown_environment", "detail": f"{environment} is not one of {app_name}'s environments ({', '.join(known) or 'none configured'})."}), 400)
    if not _CUSTOMER_RE.match(customer):
        return None, (jsonify({"error": "invalid_customer", "detail": "Customer overlay names may contain only letters, numbers, underscores and hyphens."}), 400)
    return app_cfg, None


def _start_release_action(app_cfg: Dict, environment: str, v_rec: Optional[Dict], action_type: str, customer: str, extra: Optional[Dict[str, str]] = None):
    app_name = app_cfg["app_name"]
    workflow = app_cfg.get("deploy_workflow", "")
    mode = _deploy_mode(app_cfg)
    is_release = action_type == "release"
    rec = v_rec or {}
    version = rec.get("version", "")

    block = None
    if mode == "unconfigured":
        block = f"No deploy workflow is configured for {app_name}. Set the deploy workflow, ref and inputs under Applications, Settings, Edit configuration."
    elif is_release and mode == "existing_version":
        block = f"{workflow} only deploys a registered version and has no source inputs, so it cannot build a new release. Use Deploy with a registered version."
    elif not is_release and mode == "source_release":
        block = f"{workflow} builds and registers a new release from source and has no input for a registered version, so it cannot {action_type} existing v{version}. Use Release from source instead."
    elif not is_release and not (rec.get("artifacts") or rec.get("image")):
        block = f"v{version} has no linked build artifacts, so there is nothing to {action_type}."

    dispatch_step = "Dispatch release workflow" if is_release else "Dispatch deploy workflow"
    steps = (
        [{"name": dispatch_step, "status": "in_progress"},
         {"name": f"Workflow builds, registers a new version and deploys to {environment}", "status": "pending"}]
        if is_release else
        [{"name": f"Resolve registered version {version}", "status": "completed"},
         {"name": dispatch_step, "status": "in_progress"},
         {"name": f"{action_type.capitalize()} to {environment}", "status": "pending"}]
    )
    user = get_authenticated_user()
    initiated_by = user.get("username", "admin") if user else "admin"
    dep = database.create_release_deployment(
        app_name=app_name,
        version=version,
        environment=environment,
        customer=customer or None,
        commit_sha=rec.get("commit_sha", ""),
        initiated_by=initiated_by,
        action_type=action_type,
        image=rec.get("image", ""),
        image_digest=rec.get("image_digest", ""),
        steps=steps,
    )
    dep_id = dep["deployment_id"]

    if block:
        dispatched, detail, status_code = False, block, 409
    else:
        values = {
            "environment": environment, "environment_lower": environment.lower(), "customer": customer,
            "target": customer or environment.lower(), "version": version, "version_tag": f"v{version}" if version else "",
            "commit_sha": rec.get("commit_sha", ""), "deployment_id": dep_id, "action": action_type,
        }
        values.update(extra or {})
        dispatched, detail, status_code = _dispatch_release_workflow(app_cfg, values)

    if dispatched:
        database.update_deployment_step(
            deployment_id=dep_id, current_step="Waiting for the workflow", status="dispatched",
            step_name=dispatch_step, step_status="completed", log_append=detail,
        )
    else:
        database.update_deployment_step(
            deployment_id=dep_id, current_step=dispatch_step, status="failed",
            step_name=dispatch_step, step_status="failed", log_append=detail, error_message=detail,
        )

    database.audit(
        actor=initiated_by,
        action=f"release_{action_type}",
        target=f"{app_name}:{version or 'new release'} -> {environment}",
        detail={
            "deployment_id": dep_id, "version": version, "environment": environment,
            "action_type": action_type, "workflow_dispatched": dispatched, "customer": customer,
        },
    )

    payload = {"initiated": dispatched, "deployment": database.get_deployment(dep_id), "deploy_mode": mode}
    if not dispatched:
        payload.update(error="existing_version_not_supported" if block and mode == "source_release" else ("deploy_not_available" if block else "workflow_dispatch_failed"), detail=detail)
        return jsonify(payload), status_code
    payload["message"] = f"{action_type.capitalize()} of {app_name} {version or '(new release)'} to {environment} dispatched. The controller marks it finished only when the workflow reports back."
    return jsonify(payload), status_code


@bp.post("/api/releases/<app_name>/deploy")
@require_admin
def post_trigger_deployment(app_name, forced_environment=None, forced_action_type=None):
    """Dispatch the application's configured deploy workflow for an already-registered version."""
    body = request.get_json(silent=True) or {}
    environment = forced_environment or str(body.get("environment", "") or body.get("to_environment", "")).upper().strip()
    version = str(body.get("version", "")).lstrip("v").strip()
    customer = str(body.get("customer") or "").strip()

    app_cfg, error = _release_target(app_name, environment, customer)
    if error:
        return error
    v_rec = database.get_version_by_name(app_name, version) if version else database.get_current_release_version(app_name)
    if not v_rec:
        detail = f"Version {version} is not registered for {app_name}." if version else f"{app_name} has no registered release version."
        return jsonify({"error": "version_not_registered", "detail": detail}), 404
    return _start_release_action(app_cfg, environment, v_rec, forced_action_type or "deploy", customer)


@bp.post("/api/releases/<app_name>/release")
@require_admin
def post_release_from_source(app_name):
    """Dispatch a source-building workflow; the workflow allocates the new SemVer itself."""
    body = request.get_json(silent=True) or {}
    environment = str(body.get("environment", "")).upper().strip()
    customer = str(body.get("customer") or "").strip()
    source_ref = str(body.get("source_ref") or "").strip()
    service = str(body.get("service") or "").strip()
    change_type = str(body.get("change_type") or "").upper().strip()
    if change_type and change_type not in _CHANGE_TYPES:
        return jsonify({"error": "invalid_change_type", "detail": f"change_type must be one of {', '.join(_CHANGE_TYPES)}."}), 400
    if not _NAME_RE.match(source_ref) or not _NAME_RE.match(service):
        return jsonify({"error": "invalid_input", "detail": "source_ref and service may contain only letters, numbers, dots, underscores, slashes and hyphens."}), 400

    app_cfg, error = _release_target(app_name, environment, customer)
    if error:
        return error
    return _start_release_action(app_cfg, environment, None, "release", customer, {"source_ref": source_ref, "service": service, "change_type": change_type})


@bp.get("/api/releases/deployments")
@require_auth
def get_recent_deployments():
    limit = min(max(request.args.get("limit", default=25, type=int), 1), 100)
    deps = database.list_deployments(app_name=None, limit=limit)
    return jsonify({"total": len(deps), "deployments": deps})


@bp.get("/api/releases/deployments/<deployment_id>")
@require_auth
def get_deployment_status(deployment_id):
    """GET real-time deployment status, steps progress, and logs."""
    dep = database.get_deployment(deployment_id)
    if not dep:
        return jsonify({"error": "not_found", "detail": f"Deployment '{deployment_id}' not found"}), 404

    return jsonify({"deployment": dep})


@bp.post("/api/releases/deployments/<deployment_id>/callback")
@require_admin
def post_deployment_callback(deployment_id):
    """Callback endpoint for external CI/CD workflows or GHA to report deployment progress atomically."""
    body = request.get_json(silent=True) or {}
    dep = database.get_deployment(deployment_id)
    if not dep:
        return jsonify({"error": "not_found", "detail": f"Deployment '{deployment_id}' not found"}), 404

    if dep.get("status") in ("completed", "failed"):
        return jsonify({"error": "deployment_finished", "detail": f"Deployment {deployment_id} is already {dep['status']}."}), 409
    current_step = body.get("current_step") or dep.get("current_step") or "Executing release steps"
    status = body.get("status") or "running"
    if status not in ("running", "completed", "failed"):
        return jsonify({"error": "invalid_status", "detail": "status must be running, completed or failed."}), 400
    step_name = body.get("step_name")
    step_status = body.get("step_status")
    log_append = body.get("log_append", "")
    error_message = body.get("error_message")
    reported_version = str(body.get("version") or "").lstrip("v").strip()
    if reported_version and not dep.get("version"):
        if database.get_version_by_name(dep["app_name"], reported_version):
            database.set_deployment_version(deployment_id, reported_version)
        else:
            log_append = f"{log_append}\nReported version {reported_version} is not registered for {dep['app_name']}; not linked.".strip()

    updated = database.update_deployment_step(
        deployment_id=deployment_id,
        current_step=current_step,
        status=status,
        step_name=step_name,
        step_status=step_status,
        log_append=log_append,
        error_message=error_message,
    )
    if status in ("completed", "failed"):
        database.audit(
            request.user["username"], "release_deployment_reported", target=deployment_id,
            result="ok" if status == "completed" else "failed",
            detail={"application": dep["app_name"], "environment": dep.get("environment"), "status": status},
        )

    return jsonify({
        "updated": True,
        "deployment": updated,
    }), 200


@bp.get("/api/releases/<app_name>/deployments")
@require_auth
def get_app_deployments(app_name):
    """GET deployment and promotion history for an application."""
    deps = database.list_deployments(app_name=app_name, limit=50)
    return jsonify({
        "application": app_name,
        "total": len(deps),
        "deployments": deps,
    })


@bp.post("/api/releases/<app_name>/promote")
@require_admin
def post_promote_release(app_name):
    """Promote an existing immutable release artifact to a target environment without rebuilding."""
    body = request.get_json(silent=True) or {}
    to_environment = str(body.get("to_environment", "") or body.get("environment", "")).upper().strip()

    if not to_environment:
        return jsonify({"error": "to_environment_required"}), 400

    # Delegate to post_trigger_deployment with action_type='promote'
    return post_trigger_deployment(app_name, forced_environment=to_environment, forced_action_type="promote")


@bp.post("/api/releases/<app_name>/rollback")
@require_admin
def post_rollback_release(app_name):
    """Re-deploy a previously registered immutable release version to an environment."""
    body = request.get_json(silent=True) or {}
    environment = str(body.get("environment", "")).upper().strip()
    target_version = str(body.get("target_version", "")).lstrip("v").strip()
    customer = str(body.get("customer") or "").strip()

    if not target_version:
        return jsonify({"error": "target_version_required"}), 400
    app_cfg, error = _release_target(app_name, environment, customer)
    if error:
        return error
    v_rec = database.get_version_by_name(app_name, target_version)
    if not v_rec:
        return jsonify({"error": "version_not_found", "detail": f"Release version {target_version} does not exist in release history"}), 404
    return _start_release_action(app_cfg, environment, v_rec, "rollback", customer)



# --------------------------------------------------------------------------
# Release Applications Configuration CRUD
# --------------------------------------------------------------------------


@bp.get("/api/release-applications")
@require_auth
def get_release_applications():
    """List configured release applications."""
    return jsonify({"applications": [_with_deploy_mode(a) for a in database.list_release_applications()]})


@bp.get("/api/release-applications/<app_name>")
@require_auth
def get_release_application(app_name):
    """Get single release application config."""
    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404
    return jsonify(_with_deploy_mode(app))


@bp.put("/api/release-applications")
@require_admin
def put_release_application():
    """Create or update a release application."""
    body = request.get_json(silent=True) or {}
    app_name = str(body.get("app_name", "")).strip()
    source_repo = str(body.get("source_repo", "")).strip()
    deploy_repo = str(body.get("deploy_repo", "")).strip()
    existing = database.get_release_application(app_name) or {}

    def keep(key, default=""):
        return body[key] if key in body else existing.get(key, default)

    display_name = str(body.get("display_name", "")).strip() or app_name
    k8s_namespace = str(keep("k8s_namespace")).strip()
    credential_name = str(body.get("credential_name", "kube")).strip()
    gitops_file_pattern = str(body.get("gitops_file_pattern", "_env/{env}.yaml")).strip()
    is_active = bool(body.get("is_active", True))

    environments = body.get("environments") or []
    if isinstance(environments, str):
        environments = [e.strip().upper() for e in environments.split(",") if e.strip()]

    environment_customers = keep("environment_customers", {})
    deploy_inputs = keep("deploy_inputs", {})
    for name in ("environment_customers", "deploy_inputs"):
        raw = environment_customers if name == "environment_customers" else deploy_inputs
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except ValueError:
                return jsonify({"error": f"invalid_{name}", "detail": f"{name} must be a JSON object"}), 400
        if not isinstance(raw, dict):
            return jsonify({"error": f"invalid_{name}", "detail": f"{name} must be a JSON object"}), 400
        if name == "environment_customers":
            environment_customers = raw
        else:
            deploy_inputs = raw
    deploy_workflow = str(keep("deploy_workflow")).strip()
    deploy_ref = str(keep("deploy_ref")).strip()

    if not app_name:
        return jsonify({"error": "app_name_required"}), 400
    if not source_repo:
        return jsonify({"error": "source_repo_required"}), 400
    if not deploy_repo:
        return jsonify({"error": "deploy_repo_required"}), 400
    if not environments:
        return jsonify({"error": "environments_required", "detail": "List at least one environment, in promotion order."}), 400
    deploy_error = _validate_deploy_config(deploy_workflow, deploy_ref, deploy_inputs)
    if deploy_error:
        return jsonify({"error": "invalid_deploy_config", "detail": deploy_error}), 400

    database.upsert_release_application(
        app_name=app_name,
        source_repo=source_repo,
        deploy_repo=deploy_repo,
        environments=environments,
        display_name=display_name,
        k8s_namespace=k8s_namespace,
        credential_name=credential_name,
        gitops_file_pattern=gitops_file_pattern,
        is_active=is_active,
        environment_customers=environment_customers,
        deploy_workflow=deploy_workflow,
        deploy_ref=deploy_ref,
        deploy_inputs=deploy_inputs,
    )
    database.audit(request.user["username"], "release_application_upserted", target=app_name)
    return jsonify({"saved": app_name})


@bp.post("/api/release-applications/<app_name>/customers")
@require_admin
def post_add_application_customer(app_name):
    """Add or register a new customer tenant within an existing environment."""
    body = request.get_json(silent=True) or {}
    environment = str(body.get("environment", "")).upper().strip()
    customer = str(body.get("customer", "")).lower().strip()

    if not environment:
        return jsonify({"error": "environment_required"}), 400
    if not customer:
        return jsonify({"error": "customer_required"}), 400

    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404

    if environment not in [str(e).upper() for e in app.get("environments", [])]:
        return jsonify({"error": "unknown_environment", "detail": f"{environment} is not one of {app_name}'s environments."}), 400
    if not re.match(r"^[\w-]+$", customer):
        return jsonify({"error": "invalid_customer", "detail": "Customer overlay names may contain only letters, numbers, underscores and hyphens."}), 400

    env_custs = app.get("environment_customers") or {}
    if environment not in env_custs:
        env_custs[environment] = []
    if customer not in env_custs[environment]:
        env_custs[environment].append(customer)

    database.set_environment_customers(app["app_name"], env_custs)
    database.audit(request.user["username"], "release_customer_added", target=f"{app_name}:{environment}:{customer}")
    return jsonify({
        "saved": True,
        "app_name": app_name,
        "environment": environment,
        "customer": customer,
        "environment_customers": env_custs,
    })


@bp.delete("/api/release-applications/<app_name>/customers")
@require_admin
def delete_application_customer(app_name):
    """Remove or deregister a customer tenant overlay from an environment."""
    body = request.get_json(silent=True) or {}
    environment = str(body.get("environment") or request.args.get("environment", "")).upper().strip()
    customer = str(body.get("customer") or request.args.get("customer", "")).lower().strip()

    if not environment:
        return jsonify({"error": "environment_required"}), 400
    if not customer:
        return jsonify({"error": "customer_required"}), 400

    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404

    env_custs = app.get("environment_customers") or {}
    if environment in env_custs and customer in env_custs[environment]:
        env_custs[environment] = [c for c in env_custs[environment] if c != customer]
        database.set_environment_customers(app["app_name"], env_custs)
        database.audit(request.user["username"], "release_customer_removed", target=f"{app_name}:{environment}:{customer}")
        return jsonify({
            "removed": True,
            "app_name": app_name,
            "environment": environment,
            "customer": customer,
            "environment_customers": env_custs,
        }), 200
    else:
        return jsonify({
            "removed": False,
            "message": f"Customer '{customer}' not found in environment '{environment}'",
            "environment_customers": env_custs,
        }), 404



@bp.post("/api/release-applications/<app_name>/customers/validate")
@require_admin
def post_validate_customer(app_name):
    """Validate a customer name exists in the live Kubernetes cluster by checking ingress hosts.
    
    Searches for an ingress host matching the customer name pattern across all namespaces
    using the configured kubeconfig credential and optional OCI CLI profile.
    """
    body = request.get_json(silent=True) or {}
    customer_name = str(body.get("customer_name", "")).strip().lower()
    environment = str(body.get("environment", "")).strip().upper()
    oci_profile = str(body.get("oci_profile", "")).strip()
    kubeconfig_cred = str(body.get("kubeconfig", "")).strip()

    if not customer_name:
        return jsonify({"error": "customer_name_required", "valid": False, "message": "Customer name is required"}), 400

    app = database.get_release_application(app_name)
    if not app:
        return jsonify({"error": "app_not_found", "valid": False, "message": f"Application '{app_name}' not found"}), 404

    cred_name = kubeconfig_cred or app.get("credential_name", "kube")

    # Resolve provider and kubeconfig
    import shutil
    import subprocess

    provider = release_management.get_provider()
    k8s = getattr(provider, "_k8s", None)
    kc = k8s._resolve_kubeconfig() if k8s else None
    if not kc:
        for cand in [
            Path(f"/run/secrets/{cred_name}"),
            Path(f"/run/secrets/{cred_name}/config"),
            Path.home() / ".kube" / "config",
            Path("/home/runner/.kube/config"),
        ]:
            if cand.is_file() and cand.stat().st_size > 0:
                kc = cand
                break

    def run_tool_cmd(cmd_list, timeout_sec=15):
        # 1. Try local execution
        try:
            p = subprocess.run(cmd_list, capture_output=True, text=True, timeout=timeout_sec)
            if p.returncode == 0:
                return 0, p.stdout, p.stderr
            # If command not found or exited non-zero, preserve output
            last_err = p.stderr.strip()
        except FileNotFoundError as fnf:
            last_err = str(fnf)
        except subprocess.TimeoutExpired:
            raise
        except Exception as e:
            last_err = str(e)

        return 1, "", last_err

    # Optional OCI CLI profile verification if specified
    oci_status = None
    if oci_profile:
        oci_path = shutil.which("oci") or "/usr/local/bin/oci"
        oci_cmd = [oci_path, "os", "ns", "get", "--profile", oci_profile]
        try:
            code, out, err = run_tool_cmd(oci_cmd, timeout_sec=10)
            if code == 0:
                oci_status = {"profile": oci_profile, "valid": True}
            else:
                oci_status = {"profile": oci_profile, "valid": False, "error": err.strip()[:150] or "Failed to query OCI namespace"}
        except Exception as e:
            oci_status = {"profile": oci_profile, "valid": False, "error": str(e)}

    # Query all ingress hosts across all namespaces: kubectl get ingress -A -o json
    kubectl_bin = shutil.which("kubectl") or "/usr/local/bin/kubectl"
    cmd = [kubectl_bin]
    if kc and Path(kc).is_file():
        cmd.extend(["--kubeconfig", str(kc)])
    cmd.extend(["get", "ingress", "-A", "-o", "json"])

    try:
        ret_code, stdout_str, stderr_str = run_tool_cmd(cmd, timeout_sec=15)
        if ret_code != 0:
            err_msg = stderr_str.strip() or "Failed to query ingress resources via kubectl"
            is_not_found = not shutil.which("kubectl") and not Path(kubectl_bin).is_file()
            status_code = 503 if is_not_found else 502
            err_type = "kubectl_not_found" if is_not_found else "kubectl_query_failed"
            return jsonify({
                "valid": False,
                "error": err_type,
                "message": f"Cluster query failed: {err_msg[:250]}" if not is_not_found else "kubectl is not available on the controller host. Live ingress validation requires kubectl.",
                "oci_status": oci_status,
            }), status_code

        data = json.loads(stdout_str) if stdout_str.strip() else {}
        items = data.get("items", [])

        found_hosts = []
        all_hosts = []
        for item in items:
            ns = item.get("metadata", {}).get("namespace", "")
            for rule in item.get("spec", {}).get("rules", []):
                host = rule.get("host", "")
                if host:
                    all_hosts.append({"namespace": ns, "host": host})
                    # Match customer name in host (for example dev3 in dev3.dev.example.com)
                    host_lower = host.lower()
                    host_parts = host_lower.split(".")
                    if customer_name in host_parts or customer_name in host_lower:
                        found_hosts.append({
                            "namespace": ns,
                            "host": host,
                            "ingress_name": item.get("metadata", {}).get("name", ""),
                        })

        # Also verify if the customer namespace exists in cluster (e.g. namespace named customer_name or custom target ns)
        target_ns = str(body.get("namespace", "")).strip().lower() or customer_name
        ns_exists = False
        all_namespaces = []
        try:
            ns_cmd = [kubectl_bin]
            if kc and Path(kc).is_file():
                ns_cmd.extend(["--kubeconfig", str(kc)])
            ns_cmd.extend(["get", "namespaces", "-o", "json"])
            ns_code, ns_stdout, _ = run_tool_cmd(ns_cmd, timeout_sec=10)
            if ns_code == 0:
                ns_data = json.loads(ns_stdout) if ns_stdout.strip() else {}
                all_namespaces = [item.get("metadata", {}).get("name", "") for item in ns_data.get("items", [])]
                if target_ns in all_namespaces:
                    ns_exists = True
        except Exception:
            pass

        if found_hosts or ns_exists:
            detail_msg = []
            if found_hosts:
                detail_msg.append(f"ingress rule ({len(found_hosts)} host match(es))")
            if ns_exists:
                detail_msg.append(f"active namespace '{target_ns}'")
            return jsonify({
                "valid": True,
                "customer_name": customer_name,
                "environment": environment,
                "namespace": target_ns,
                "namespace_exists": ns_exists,
                "message": f"Verified: Customer '{customer_name}' verified in live cluster via {' and '.join(detail_msg)}.",
                "found_hosts": found_hosts,
                "total_ingress_scanned": len(all_hosts),
                "total_namespaces_scanned": len(all_namespaces),
                "oci_status": oci_status,
            }), 200
        else:
            return jsonify({
                "valid": False,
                "customer_name": customer_name,
                "environment": environment,
                "namespace": target_ns,
                "namespace_exists": False,
                "message": f"Customer '{customer_name}' not verified: no matching ingress host found across all namespaces ({len(all_hosts)} scanned) and namespace '{target_ns}' does not exist.",
                "total_ingress_scanned": len(all_hosts),
                "total_namespaces_scanned": len(all_namespaces),
                "oci_status": oci_status,
                "suggestion": f"Ensure ingress host '{customer_name}.<env>.*' is defined or namespace '{target_ns}' is created in the cluster.",
            }), 200

    except subprocess.TimeoutExpired:
        return jsonify({
            "valid": False,
            "error": "cluster_timeout",
            "message": "Kubernetes cluster query timed out after 15 seconds.",
            "oci_status": oci_status,
        }), 504
    except Exception as exc:
        logger.exception("Error validating customer against cluster")
        return jsonify({
            "valid": False,
            "error": "validation_error",
            "message": f"Validation failed: {str(exc)}",
            "oci_status": oci_status,
        }), 500



@bp.delete("/api/release-applications/<app_name>")
@require_admin
def delete_release_application(app_name):
    """Delete a release application config."""
    success = database.delete_release_application(app_name)
    if not success:
        return jsonify({"error": "not_found", "detail": f"Application '{app_name}' not found"}), 404
    database.audit(request.user["username"], "release_application_deleted", target=app_name)
    return jsonify({"deleted": app_name})


@bp.post("/api/release-applications/discover")
@require_admin
def discover_release_application_resources():
    """Auto-discover GitOps environments, manifests, ingress hostnames, and service workloads."""
    body = request.get_json(silent=True) or {}
    source_repo = str(body.get("source_repo", "")).strip()
    deploy_repo = str(body.get("deploy_repo", "")).strip()
    k8s_namespace = str(body.get("k8s_namespace", "")).strip()
    credential_name = str(body.get("credential_name", "kube")).strip()
    gitops_file_pattern = str(body.get("gitops_file_pattern", "_env/{env}.yaml")).strip()

    provider = release_management.get_provider()
    k8s = getattr(provider, "_k8s", None)
    headers = k8s._github_headers() if k8s else {"Accept": "application/vnd.github+json"}

    discovered_environments = []
    discovered_services = []
    discovered_ingresses = []
    file_pattern_found = ""
    latest_commit = None

    # 1. Discover environments from deploy repository file tree
    if deploy_repo:
        try:
            # Check common directories: _env, envs, environments, overlays
            for candidate_dir in ["_env", "envs", "environments", "config"]:
                url = f"https://api.github.com/repos/{deploy_repo}/contents/{candidate_dir}"
                resp = requests.get(url, headers=headers, timeout=8)
                if resp.status_code == 200:
                    items = resp.json()
                    if isinstance(items, list):
                        file_pattern_found = f"{candidate_dir}/{{env}}.yaml"
                        for it in items:
                            fname = it.get("name", "")
                            if fname.endswith((".yaml", ".yml")):
                                env_cand = fname.rsplit(".", 1)[0].upper()
                                if env_cand not in discovered_environments:
                                    discovered_environments.append(env_cand)
                        if discovered_environments:
                            break
        except Exception as exc:
            logger.debug("Discovery error scanning %s: %s", deploy_repo, exc)

    # 2. Sample service workloads from first discovered environment
    pattern_to_try = file_pattern_found or gitops_file_pattern or "_env/{env}.yaml"
    if k8s and deploy_repo and discovered_environments:
        sample_env = discovered_environments[0].lower()
        try:
            gitops_content = k8s._fetch_gitops_env_tags(sample_env, deploy_repo=deploy_repo, pattern=pattern_to_try)
            services = gitops_content.get("services", {}) if isinstance(gitops_content, dict) else {}
            for sname, sval in sorted(services.items()):
                img_repo = ""
                img_tag = ""
                if isinstance(sval, dict):
                    img = sval.get("image", {}) if isinstance(sval.get("image"), dict) else {}
                    img_repo = str(img.get("repository", ""))
                    img_tag = str(img.get("tag", ""))
                discovered_services.append({
                    "name": sname,
                    "repository": img_repo,
                    "sample_tag": img_tag,
                })
        except Exception as exc:
            logger.debug("Workload discovery error for %s: %s", deploy_repo, exc)

    # 3. Discover Ingress hostnames via kubectl / kubeconfig
    if k8s and k8s_namespace:
        try:
            discovered_ingresses = k8s._fetch_ingress_hosts(namespace=k8s_namespace, credential_name=credential_name)
        except Exception as exc:
            logger.debug("Ingress discovery error: %s", exc)

    # 4. Check source repository latest commit
    if source_repo:
        try:
            url = f"https://api.github.com/repos/{source_repo}/commits?per_page=1"
            resp = requests.get(url, headers=headers, timeout=8)
            if resp.status_code == 200:
                commits = resp.json()
                if commits and isinstance(commits, list):
                    c = commits[0]
                    latest_commit = {
                        "sha": c.get("sha", "")[:7],
                        "full_sha": c.get("sha", ""),
                        "message": c.get("commit", {}).get("message", "").splitlines()[0],
                        "author": c.get("commit", {}).get("author", {}).get("name", ""),
                        "date": c.get("commit", {}).get("author", {}).get("date", ""),
                    }
        except Exception as exc:
            logger.debug("Source repo commit check error: %s", exc)

    return jsonify({
        "source_repo": source_repo,
        "deploy_repo": deploy_repo,
        "k8s_namespace": k8s_namespace,
        "discovered_environments": discovered_environments,
        "suggested_gitops_pattern": file_pattern_found or gitops_file_pattern,
        "discovered_services": discovered_services,
        "discovered_ingresses": discovered_ingresses,
        "latest_commit": latest_commit,
    })


