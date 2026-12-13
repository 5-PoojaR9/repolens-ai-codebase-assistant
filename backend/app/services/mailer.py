"""Sending the "reset your password" and "verify your email" emails.

With SMTP settings in backend/.env (for example a Gmail account with an app password) the link is
emailed. Without them (the default when running on your own computer) the link is printed in the
backend terminal, so whoever runs the server can still reset a forgotten password.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

log = logging.getLogger("repolens.mail")


def mask_email(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def reset_link(token: str) -> str:
    return f"{settings.app_url.rstrip('/')}/reset-password?token={token}"


def _send(email: str, subject: str, body: str) -> bool:
    """Send one email. False when no email server is set up or sending failed."""
    if not settings.smtp_host:
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = email
    msg.set_content(body)
    try:
        if settings.smtp_port == 465:
            server = smtplib.SMTP_SSL(settings.smtp_host, 465, context=ssl.create_default_context(), timeout=20)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
            server.starttls(context=ssl.create_default_context())
        with server:
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        log.info("Email \"%s\" sent to %s", subject, mask_email(email))
        return True
    except (OSError, smtplib.SMTPException) as e:
        log.error("Could not send \"%s\" to %s (%s)", subject, mask_email(email), e)
        return False


def _print_instead(what: str, email: str, value: str, note: str) -> None:
    log.warning("\n" + "=" * 78 +
                f"\n{what} for {mask_email(email)}. The email could not be sent (no SMTP_HOST in "
                f"backend/.env, or sending failed),\nso here it is ({note}):\n\n    {value}\n" + "=" * 78)


def send_password_reset(email: str, name: str, token: str) -> None:
    link = reset_link(token)
    body = (f"Hi {name},\n\n"
            "Someone (hopefully you) asked to reset your RepoLens password. Open this link to choose a "
            f"new one:\n\n{link}\n\n"
            "The link works once and expires in 30 minutes. If you did not ask for this, ignore this "
            "email: your password stays the same.\n")
    if not _send(email, "Reset your RepoLens password", body):
        _print_instead("PASSWORD RESET link", email, link, "valid for 30 minutes, works once")


def send_verification_code(email: str, name: str, code: str, seconds: int) -> None:
    body = (f"Hi {name},\n\n"
            f"Your RepoLens verification code is:\n\n    {code}\n\n"
            f"Type it on the sign-in page. It expires in {seconds} seconds. If it has expired, click "
            "\"Send a new code\" there.\n\nIf you did not create a RepoLens account, ignore this email.\n")
    if not _send(email, f"{code} is your RepoLens verification code", body):
        _print_instead("EMAIL VERIFICATION code", email, code, f"valid for {seconds} seconds")
