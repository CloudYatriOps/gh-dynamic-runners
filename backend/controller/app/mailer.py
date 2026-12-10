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

from app import database
from app.platform_config import logger


def _effective_smtp(include_secret: bool = False) -> Dict:
    db_cfg = database.get_email_settings(include_secret=include_secret)
    host = (db_cfg.get("smtp_host") or os.getenv("SMTP_HOST", "")).strip()
    port = int(db_cfg.get("smtp_port") or os.getenv("SMTP_PORT", "587") or 587)
    user = (db_cfg.get("smtp_username") or os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER", "")).strip()
    sender = (db_cfg.get("smtp_from") or os.getenv("SMTP_FROM") or os.getenv("SMTP_SENDER") or user).strip()
    use_tls = db_cfg["smtp_use_tls"] if db_cfg.get("smtp_host") else os.getenv("SMTP_USE_TLS", "true").lower() in {"1", "true", "yes"}
    out = {
        "configured": bool(host),
        "enabled": bool(db_cfg.get("enabled", False)) or bool(os.getenv("SMTP_HOST", "").strip()),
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
    return out


def smtp_configured() -> bool:
    """Returns True if SMTP host is configured in DB settings or environment."""
    return bool(_effective_smtp(include_secret=False)["configured"])


def get_smtp_config() -> Dict:
    """Retrieves sanitized SMTP configuration metadata (no passwords)."""
    cfg = _effective_smtp(include_secret=False)
    return {
        "configured": cfg["configured"],
        "enabled": cfg["enabled"],
        "host": cfg["host"],
        "port": str(cfg["port"]),
        "user": cfg["user"],
        "from": cfg["from"],
        "tls": str(cfg["tls"]).lower(),
    }


def send_email(
    to_email: str,
    subject: str,
    text_content: str,
    html_content: Optional[str] = None,
    timeout: int = 15,
) -> Tuple[bool, Optional[str]]:
    """Sends an email securely using the configured SMTP server.
    
    Returns (success: bool, error_message: Optional[str]).
    """
    cfg = _effective_smtp(include_secret=True)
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
