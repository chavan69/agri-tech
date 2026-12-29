"""Password-reset email delivery through Gmail SMTP.

Gmail requires an account with 2-Step Verification and a 16-character
*App Password* (https://myaccount.google.com/apppasswords). Regular account
passwords cannot be used with SMTP.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from html import escape

from ..config import settings

logger = logging.getLogger(__name__)


class EmailNotConfigured(RuntimeError):
    """Raised when GMAIL_USER / GMAIL_APP_PASSWORD are missing."""


class EmailDeliveryError(RuntimeError):
    """Raised when Gmail SMTP rejects or cannot deliver the message."""


def build_password_reset_message(
    *,
    to_email: str,
    name: str,
    reset_url: str,
    expires_minutes: int,
) -> EmailMessage:
    display_name = name.strip() or "there"
    sender_name = settings.gmail_from_name.strip() or "AgriTech"

    message = EmailMessage()
    message["Subject"] = "Reset your AgriTech password"
    message["From"] = formataddr((sender_name, settings.gmail_user.strip()))
    message["To"] = to_email

    text_body = f"""Hi {display_name},

We received a request to reset the password for your AgriTech account.

Open this link to choose a new password:
{reset_url}

This link expires in {expires_minutes} minutes and can be used only once.
If you did not request a password reset, you can safely ignore this email.

— {sender_name}
"""
    html_body = f"""<!DOCTYPE html>
<html>
  <body style="font-family: Arial, sans-serif; color: #0f172a; line-height: 1.5;">
    <h2 style="color: #166534;">Reset your AgriTech password</h2>
    <p>Hi {escape(display_name)},</p>
    <p>We received a request to reset the password for your AgriTech account.</p>
    <p>
      <a href="{escape(reset_url, quote=True)}"
         style="display: inline-block; padding: 12px 20px; background: #15803d; color: #ffffff; border-radius: 10px; text-decoration: none; font-weight: bold;">
        Reset Password
      </a>
    </p>
    <p>Or copy and paste this link into your browser:<br>
      <a href="{escape(reset_url, quote=True)}">{escape(reset_url)}</a>
    </p>
    <p>This link expires in {expires_minutes} minutes and can be used only once.
       If you did not request a password reset, you can safely ignore this email.</p>
    <p>— {escape(sender_name)}</p>
  </body>
</html>"""

    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def send_password_reset_email(
    *,
    to_email: str,
    name: str,
    reset_url: str,
    expires_minutes: int,
) -> None:
    """Send a password-reset link using Gmail SMTP (STARTTLS on 587 or SSL on 465)."""
    if not settings.gmail_configured:
        raise EmailNotConfigured(
            "Set GMAIL_USER and GMAIL_APP_PASSWORD in backend/.env to send "
            "password reset emails."
        )

    message = build_password_reset_message(
        to_email=to_email,
        name=name,
        reset_url=reset_url,
        expires_minutes=expires_minutes,
    )

    sender = settings.gmail_user.strip()
    # Google displays App Passwords in groups of four; strip spaces for login.
    password = "".join(settings.gmail_app_password.split())
    host = settings.smtp_host.strip() or "smtp.gmail.com"
    port = int(settings.smtp_port)

    try:
        if port == 465:
            with smtplib.SMTP_SSL(
                host,
                port,
                timeout=20,
                context=ssl.create_default_context(),
            ) as smtp:
                smtp.login(sender, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=20) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                smtp.login(sender, password)
                smtp.send_message(message)
    except Exception as exc:  # noqa: BLE001 - smtplib raises many exception types
        logger.error("Gmail SMTP delivery failed for %s: %s", to_email, exc)
        raise EmailDeliveryError(
            "Could not send the password reset email. Please try again later."
        ) from exc
