"""Reusable SMTP mailer for platform notifications, alerts, and password resets.

Handles connection timeouts, STARTTLS, optional authentication, and sanitized error reporting
that never exposes credentials in logs or exceptions.
"""
import os
import smtplib
import threading
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Dict, Optional, Tuple

import requests

from app import database
from app.platform_config import logger


def _effective_smtp(include_secret: bool = False) -> Dict:
    db_cfg = database.get_email_settings(include_secret=include_secret)
    host = (db_cfg.get("smtp_host") or os.getenv("SMTP_HOST", "")).strip()
    port = int(db_cfg.get("smtp_port") or os.getenv("SMTP_PORT", "587") or 587)
    user = (db_cfg.get("smtp_username") or os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER", "")).strip()
    sender = (db_cfg.get("from_email") or db_cfg.get("smtp_from") or os.getenv("SMTP_FROM") or os.getenv("SMTP_SENDER") or user).strip()
    use_tls = db_cfg["smtp_use_tls"] if db_cfg.get("smtp_host") else os.getenv("SMTP_USE_TLS", "true").lower() in {"1", "true", "yes"}

    tenant_id = (db_cfg.get("tenant_id") or "").strip()
    client_id = (db_cfg.get("client_id") or "").strip()
    from_name = (db_cfg.get("from_name") or "").strip()
    has_graph = bool(tenant_id and client_id and sender and (db_cfg.get("has_client_secret") or db_cfg.get("client_secret")))
    mode = db_cfg.get("mode") or ("smtp" if host else "graph")
    if mode == "graph" and not has_graph and host:
        mode = "smtp"

    out = {
        "configured": has_graph if mode == "graph" else bool(host),
        "enabled": bool(db_cfg.get("enabled", False)) or bool(os.getenv("SMTP_HOST", "").strip()),
        "mode": mode,
        "tenant_id": tenant_id,
        "client_id": client_id,
        "from_name": from_name,
        "host": host,
        "port": port,
        "user": user,
        "from": sender,
        "tls": use_tls,
        "notify_on_runner_failure": bool(db_cfg.get("notify_on_runner_failure", True)),
        "notify_on_release": bool(db_cfg.get("notify_on_release", True)),
        "notification_recipients": list(db_cfg.get("notification_recipients") or []),
    }
    if include_secret:
        out["password"] = (db_cfg.get("smtp_password") or os.getenv("SMTP_PASSWORD") or os.getenv("SMTP_PASS", "")).strip()
        out["client_secret"] = (db_cfg.get("client_secret") or "").strip()
    return out


def smtp_configured() -> bool:
    """Returns True if Microsoft Graph email or SMTP host is configured."""
    return bool(_effective_smtp(include_secret=False)["configured"])


def get_smtp_config() -> Dict:
    """Retrieves sanitized email configuration metadata (no passwords/secrets)."""
    cfg = _effective_smtp(include_secret=False)
    return {
        "configured": cfg["configured"],
        "enabled": cfg["enabled"],
        "mode": cfg["mode"],
        "host": cfg["host"],
        "port": str(cfg["port"]),
        "user": cfg["user"],
        "from": cfg["from"],
        "tls": str(cfg["tls"]).lower(),
    }


def _send_via_graph(
    cfg: Dict,
    to_email: str,
    subject: str,
    text_content: str,
    html_content: Optional[str] = None,
    timeout: int = 15,
) -> Tuple[bool, Optional[str]]:
    tenant_id = cfg.get("tenant_id") or ""
    client_id = cfg.get("client_id") or ""
    client_secret = cfg.get("client_secret") or ""
    from_email = cfg.get("from") or ""
    from_name = cfg.get("from_name") or ""
    if not (tenant_id and client_id and client_secret and from_email):
        return False, "Microsoft Graph email requires Tenant ID, Client ID, Client Secret, and From Email"
    try:
        tok_resp = requests.post(
            f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=timeout,
        )
        if tok_resp.status_code != 200:
            return False, f"Entra token request failed (HTTP {tok_resp.status_code})"
        access_token = tok_resp.json().get("access_token")
        if not access_token:
            return False, "Entra token response did not include access_token"

        sender_addr: Dict = {"address": from_email}
        if from_name:
            sender_addr["name"] = from_name
        mail_payload = {
            "message": {
                "subject": subject,
                "body": {
                    "contentType": "HTML" if html_content else "Text",
                    "content": html_content or text_content,
                },
                "from": {"emailAddress": sender_addr},
                "toRecipients": [{"emailAddress": {"address": to_email}}],
            },
            "saveToSentItems": False,
        }
        send_resp = requests.post(
            f"https://graph.microsoft.com/v1.0/users/{from_email}/sendMail",
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json=mail_payload,
            timeout=timeout,
        )
        if send_resp.status_code not in (200, 202):
            return False, f"Graph sendMail failed (HTTP {send_resp.status_code})"
        logger.info("graph_email_sent", extra={"component": "mailer", "recipient": to_email, "subject": subject})
        return True, None
    except Exception as exc:
        logger.exception("graph_email_failed", extra={"component": "mailer", "recipient": to_email, "error_type": type(exc).__name__})
        return False, f"Graph email failed: {type(exc).__name__}"


def send_email(
    to_email: str,
    subject: str,
    text_content: str,
    html_content: Optional[str] = None,
    timeout: int = 15,
) -> Tuple[bool, Optional[str]]:
    """Sends an email securely using Microsoft Graph (Client ID/Secret) or SMTP.
    
    Returns (success: bool, error_message: Optional[str]).
    """
    cfg = _effective_smtp(include_secret=True)
    if (cfg.get("mode") == "graph" and (cfg.get("tenant_id") or cfg.get("client_id"))) or (
        cfg.get("tenant_id") and cfg.get("client_id") and not cfg.get("host")
    ):
        return _send_via_graph(cfg, to_email, subject, text_content, html_content=html_content, timeout=timeout)

    host = cfg["host"]
    if not host:
        return False, "SMTP is not configured on this controller"

    port = int(cfg["port"] or 587)
    user = cfg["user"]
    password = cfg.get("password", "")
    sender = cfg["from"] or user
    use_tls = bool(cfg["tls"])

    if html_content:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(text_content, "plain", "utf-8"))
        msg.attach(MIMEText(html_content, "html", "utf-8"))
    else:
        msg = MIMEText(text_content, "plain", "utf-8")

    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to_email

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=timeout) as server:
                if user and password:
                    server.login(user, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                if user and password:
                    server.login(user, password)
                server.send_message(msg)

        logger.info(
            "email_sent_successfully",
            extra={"component": "mailer", "recipient": to_email, "subject": subject},
        )
        return True, None
    except smtplib.SMTPAuthenticationError:
        logger.error(
            "smtp_auth_failed",
            extra={"component": "mailer", "recipient": to_email, "host": host, "port": port},
        )
        return False, "SMTP authentication failed"
    except smtplib.SMTPConnectError:
        logger.error(
            "smtp_connect_failed",
            extra={"component": "mailer", "recipient": to_email, "host": host, "port": port},
        )
        return False, "Could not connect to SMTP server"
    except Exception as exc:
        logger.exception(
            "smtp_send_failed",
            extra={"component": "mailer", "recipient": to_email, "error_type": type(exc).__name__},
        )
        return False, f"Email delivery failed: {type(exc).__name__}"


def send_notification(
    event_type: str,
    subject: str,
    text_content: str,
    html_content: Optional[str] = None,
) -> None:
    """Dispatch a non-blocking notification email if enabled for event_type."""
    try:
        db_cfg = database.get_email_settings(include_secret=False)
        if not db_cfg.get("enabled"):
            return
        if event_type == "runner_failure" and not db_cfg.get("notify_on_runner_failure", True):
            return
        if event_type == "release" and not db_cfg.get("notify_on_release", True):
            return
        recipients = [r for r in (db_cfg.get("notification_recipients") or []) if "@" in r]
        if not recipients or not smtp_configured():
            return

        def _worker():
            for recipient in recipients:
                send_email(recipient, subject, text_content, html_content=html_content)

        threading.Thread(target=_worker, daemon=True).start()
    except Exception:
        logger.exception("send_notification_failed", extra={"component": "mailer", "event_type": event_type})
