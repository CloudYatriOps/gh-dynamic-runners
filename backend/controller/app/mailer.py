"""Reusable SMTP mailer for platform notifications, alerts, and password resets.

Handles connection timeouts, STARTTLS, optional authentication, and sanitized error reporting
that never exposes credentials in logs or exceptions.
"""
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Dict, Optional, Tuple

from app.platform_config import logger


def smtp_configured() -> bool:
    """Returns True if SMTP host is configured."""
    return bool(os.getenv("SMTP_HOST", "").strip())


def get_smtp_config() -> Dict[str, str]:
    """Retrieves sanitized SMTP configuration metadata (no passwords)."""
    return {
        "configured": smtp_configured(),
        "host": os.getenv("SMTP_HOST", "").strip(),
        "port": str(os.getenv("SMTP_PORT", "587")),
        "user": os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER", ""),
        "from": os.getenv("SMTP_FROM") or os.getenv("SMTP_SENDER") or os.getenv("SMTP_USERNAME", ""),
        "tls": os.getenv("SMTP_USE_TLS", "true"),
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
    host = os.getenv("SMTP_HOST", "").strip()
    if not host:
        return False, "SMTP is not configured on this controller"

    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USERNAME") or os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD") or os.getenv("SMTP_PASS", "").strip()
    sender = (os.getenv("SMTP_FROM") or os.getenv("SMTP_SENDER") or os.getenv("SMTP_USERNAME", "")).strip()
    use_tls = os.getenv("SMTP_USE_TLS", "true").lower() in {"1", "true", "yes"}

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
