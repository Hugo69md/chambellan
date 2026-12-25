"""Plain SMTP (stdlib): tickets to Hugo. Gmail: smtp.gmail.com:587 + an app password."""

import asyncio
import smtplib
from email.message import EmailMessage

import structlog

from app.config import Settings

log = structlog.get_logger()


async def send_mail(s: Settings, subject: str, body: str) -> bool:
    """False if mail isn't configured or the server refused: the caller falls back."""
    to = s.ticket_to or s.smtp_user
    if not (s.smtp_user and s.smtp_password and to):
        return False
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_user, to, subject
    msg.set_content(body)
    password = s.smtp_password.get_secret_value()

    def send() -> None:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(s.smtp_user or "", password)
            smtp.send_message(msg)

    try:
        await asyncio.to_thread(send)
        return True
    except (OSError, smtplib.SMTPException):
        log.exception("mail_failed")
        return False
