"""Transactional email delivery.

Registration and password reset generate a one-time token; until now nothing
sent it, so the flows could not be completed by a real user. Delivery goes
through a plain SMTP relay (Mailjet's relay is the usual choice) using
credentials from the environment only: no secret is stored in the repository.
"""

from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr

from app.core.config import Settings, get_settings

logger = logging.getLogger("vidora.email")

SMTP_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text: str


class EmailService:
    def __init__(self, settings: Settings | None = None, smtp_factory=None) -> None:
        self._settings = settings or get_settings()
        self._smtp_factory = smtp_factory or smtplib.SMTP

    @property
    def enabled(self) -> bool:
        return bool(
            self._settings.smtp_host
            and self._settings.smtp_username
            and self._settings.smtp_password
            and self._settings.email_from
        )

    def send(self, message: EmailMessage) -> bool:
        """Send one message. Returns False when delivery is not configured."""
        if not self.enabled:
            logger.warning("Email delivery is not configured; dropping a %s message", message.subject)
            return False
        mime = MimeMessage()
        mime["From"] = formataddr((self._settings.email_from_name, self._settings.email_from))
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.text)
        try:
            with self._smtp_factory(
                self._settings.smtp_host,
                self._settings.smtp_port,
                timeout=SMTP_TIMEOUT_SECONDS,
            ) as client:
                if self._settings.smtp_use_tls:
                    client.starttls()
                client.login(self._settings.smtp_username, self._settings.smtp_password)
                client.send_message(mime)
        except (OSError, smtplib.SMTPException):
            # A mail outage must not fail registration or a reset request; the
            # user can ask for a new link once delivery is healthy again.
            logger.exception("Email delivery failed for a %s message", message.subject)
            return False
        return True

    def send_verification(self, address: str, token: str) -> bool:
        link = self._link("verify", token)
        return self.send(
            EmailMessage(
                to=address,
                subject="Verify your Vidora account",
                text=(
                    "Welcome to Vidora.\n\n"
                    f"Confirm your email address within 24 hours: {link}\n\n"
                    "If you did not create this account you can ignore this message."
                ),
            )
        )

    def send_password_reset(self, address: str, token: str) -> bool:
        link = self._link("reset", token)
        return self.send(
            EmailMessage(
                to=address,
                subject="Reset your Vidora password",
                text=(
                    "A password reset was requested for your Vidora account.\n\n"
                    f"Choose a new password within 30 minutes: {link}\n\n"
                    "If this was not you, no action is needed and your password stays unchanged."
                ),
            )
        )

    def _link(self, path: str, token: str) -> str:
        base = self._settings.public_app_url.rstrip("/")
        return f"{base}/{path}?token={token}"


email_service = EmailService()
