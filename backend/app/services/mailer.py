"""Sending the "reset your password" email.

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


def send_password_reset(email: str, name: str, token: str) -> None:
    link = reset_link(token)
    if not settings.smtp_host:
        log.warning(
            "\n" + "=" * 78 +
            f"\nPASSWORD RESET requested for {mask_email(email)}. No email server is set up "
            f"(SMTP_HOST in backend/.env),\nso here is the link (valid for 30 minutes, works once):\n\n    {link}\n"
            + "=" * 78)
        return
    msg = EmailMessage()
    msg["Subject"] = "Reset your RepoLens password"
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = email
    msg.set_content(
        f"Hi {name},\n\n"
        "Someone (hopefully you) asked to reset your RepoLens password. Open this link to choose a "
        f"new one:\n\n{link}\n\n"
        "The link works once and expires in 30 minutes. If you did not ask for this, ignore this "
        "email: your password stays the same.\n")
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
        log.info("Password reset email sent to %s", mask_email(email))
    except (OSError, smtplib.SMTPException) as e:
        log.error("Could not send the password reset email to %s (%s). Link: %s", mask_email(email), e, link)
