"""Owner alerts when a Podio write fails after retries. Secrets come from env only."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Optional

import httpx

logger = logging.getLogger("i96.alerts")


def alert_configured() -> bool:
    if not os.environ.get("ALERT_EMAIL_TO", "").strip():
        return False
    if os.environ.get("RESEND_API_KEY", "").strip():
        return True
    return bool(os.environ.get("SMTP_HOST", "").strip())


def _from_address() -> str:
    return (
        os.environ.get("ALERT_EMAIL_FROM", "").strip()
        or os.environ.get("SMTP_FROM", "").strip()
        or os.environ.get("SMTP_USER", "").strip()
        or "alerts@i96homebuyers.com"
    )


def _alert_body(lead: dict, error: str) -> str:
    return "\n".join(
        [
            "A website lead could not be written to Podio after retries.",
            "The lead is saved in the durable store and can be resent from the admin endpoint.",
            "",
            f"Lead ID: {lead.get('id')}",
            f"Name: {lead.get('name')}",
            f"Phone: {lead.get('phone') or '(none)'}",
            f"Email: {lead.get('email') or '(none)'}",
            f"Address: {lead.get('address')}",
            f"Condition: {lead.get('condition') or '(none)'}",
            f"Timeline: {lead.get('timeline') or '(none)'}",
            f"Podio status: {lead.get('podio_status')}",
            f"Attempts: {lead.get('podio_attempts')}",
            f"Error: {error}",
        ]
    )


def send_failure_alert(lead: dict, error: str) -> str:
    """Send an owner alert. Returns a short status string; never raises to the caller."""
    to_addr = os.environ.get("ALERT_EMAIL_TO", "").strip()
    if not to_addr:
        logger.error(
            "ALERT NOT SENT lead_id=%s: ALERT_EMAIL_TO is not set. Podio error: %s",
            lead.get("id"),
            error,
        )
        return "skipped:no_alert_email"

    subject = f"I-96 lead {lead.get('id')} failed to reach Podio"
    body = _alert_body(lead, error)
    from_addr = _from_address()

    try:
        if os.environ.get("RESEND_API_KEY", "").strip():
            _send_resend(to_addr, from_addr, subject, body)
            logger.error("ALERT SENT via Resend for lead_id=%s to %s", lead.get("id"), to_addr)
            return "sent:resend"
        if os.environ.get("SMTP_HOST", "").strip():
            _send_smtp(to_addr, from_addr, subject, body)
            logger.error("ALERT SENT via SMTP for lead_id=%s to %s", lead.get("id"), to_addr)
            return "sent:smtp"
        logger.error(
            "ALERT NOT SENT lead_id=%s: set RESEND_API_KEY or SMTP_HOST. Podio error: %s",
            lead.get("id"),
            error,
        )
        return "skipped:no_provider"
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "ALERT SEND FAILED lead_id=%s provider_error=%s original_podio_error=%s",
            lead.get("id"),
            type(exc).__name__,
            error,
        )
        return f"error:{type(exc).__name__}"


def _send_resend(to_addr: str, from_addr: str, subject: str, body: str) -> None:
    api_key = os.environ["RESEND_API_KEY"]
    timeout = float(os.environ.get("ALERT_TIMEOUT_SECONDS", "15"))
    response = httpx.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "from": from_addr,
            "to": [to_addr],
            "subject": subject,
            "text": body,
        },
        timeout=timeout,
    )
    response.raise_for_status()


def _send_smtp(to_addr: str, from_addr: str, subject: str, body: str) -> None:
    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASSWORD", "")
    use_tls = os.environ.get("SMTP_USE_TLS", "true").strip().lower() not in ("0", "false", "no")
    timeout = float(os.environ.get("ALERT_TIMEOUT_SECONDS", "15"))

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=timeout) as smtp:
        if use_tls:
            smtp.starttls()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


def send_test_alert() -> Optional[str]:
    """Used only by operators; not exposed on the public site."""
    return send_failure_alert(
        {
            "id": "test",
            "name": "Test",
            "phone": "",
            "email": "",
            "address": "",
            "condition": "",
            "timeline": "",
            "podio_status": "error:test",
            "podio_attempts": 0,
        },
        "manual test",
    )
