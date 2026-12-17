"""Sending the "reset your password" and "verify your email" emails.

With SMTP settings in backend/.env (for example a Gmail account with an app password) the link is
emailed. Without them (the default when running on your own computer) the link is printed in the
backend terminal, so whoever runs the server can still reset a forgotten password.

Every email has two versions: a designed one with the logo, and plain text for mail programs that
don't show designs. The logo travels inside the email (cid:), because a link to an image on
localhost could not be opened by anybody else.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from html import escape
from pathlib import Path

from app.config import settings

log = logging.getLogger("repolens.mail")
LOGO = Path(__file__).resolve().parent.parent / "assets" / "logo.png"


def mask_email(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def reset_link(token: str) -> str:
    return f"{settings.app_url.rstrip('/')}/reset-password?token={token}"


def _design(name: str, intro: str, main: str, outro: str) -> str:
    """The designed version. `main` is ready-made HTML; the texts are escaped here, because a name
    is typed by the user. Mail programs need tables and inline styles."""
    def text(t: str, style: str) -> str:
        return f'<p style="margin:0 0 16px;{style}">{escape(t)}</p>'
    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#f5f3ff">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f5f3ff"><tr><td align="center" style="padding:32px 16px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:480px;background:#ffffff;border-radius:16px;font-family:Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1f2937">
<tr><td style="padding:28px 32px 20px">
<table role="presentation" cellpadding="0" cellspacing="0"><tr>
<td><img src="cid:logo" width="40" height="40" alt="" style="display:block;border:0"></td>
<td style="padding-left:12px;font-size:20px;font-weight:600;color:#1f2937">RepoLens</td></tr></table>
</td></tr>
<tr><td style="padding:0 32px 16px;font-size:15px;line-height:1.6">
{text(f"Hi {name},", "")}{text(intro, "")}
{main}
{text(outro, "font-size:13px;color:#6b7280")}
</td></tr></table>
</td></tr></table>
</body></html>"""


def _send(email: str, subject: str, body: str, html: str) -> bool:
    """Send one email. False when no email server is set up or sending failed."""
    if not settings.smtp_host:
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = email
    msg.set_content(body)
    msg.add_alternative(html, subtype="html")
    try:
        msg.get_payload()[1].add_related(LOGO.read_bytes(), "image", "png", cid="<logo>",
                                         filename="logo.png", disposition="inline")
    except OSError as e:   # a missing picture must never stop a login code
        log.warning("The logo could not be added to the email (%s)", e)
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
    html = _design(
        name, "Someone (hopefully you) asked to reset your RepoLens password.",
        f'<p style="margin:0 0 20px"><a href="{escape(link)}" style="display:inline-block;padding:12px 24px;'
        'border-radius:10px;background:#7c3aed;color:#ffffff;font-weight:600;text-decoration:none">'
        'Choose a new password</a></p>',
        "The link works once and expires in 30 minutes. If you did not ask for this, ignore this "
        "email: your password stays the same.")
    if not _send(email, "Reset your RepoLens password", body, html):
        _print_instead("PASSWORD RESET link", email, link, "valid for 30 minutes, works once")


def send_verification_code(email: str, name: str, code: str, seconds: int) -> None:
    body = (f"Hi {name},\n\n"
            f"Your RepoLens verification code is:\n\n    {code}\n\n"
            f"Type it on the sign-in page. It expires in {seconds} seconds. If it has expired, click "
            "\"Send a new code\" there.\n\nIf you did not create a RepoLens account, ignore this email.\n")
    html = _design(
        name, "Your RepoLens verification code is:",
        '<p style="margin:0 0 20px;padding:16px;border-radius:12px;background:#f5f3ff;text-align:center;font-size:32px;'
        f'font-weight:700;letter-spacing:8px;color:#6d28d9">{escape(code)}</p>',
        f"Type it on the sign-in page. It expires in {seconds} seconds. If it has expired, click "
        "\"Send a new code\" there. If you did not create a RepoLens account, ignore this email.")
    if not _send(email, f"{code} is your RepoLens verification code", body, html):
        _print_instead("EMAIL VERIFICATION code", email, code, f"valid for {seconds} seconds")
