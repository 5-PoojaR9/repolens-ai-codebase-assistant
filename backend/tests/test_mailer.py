"""What is inside the emails: the logo, the code, and a plain-text version."""
import pytest

from app.services import mailer


@pytest.fixture
def sent(monkeypatch):
    messages = []

    class Server:
        def __init__(self, *a, **k): ...
        def __enter__(self): return self
        def __exit__(self, *a): ...
        def starttls(self, **k): ...
        def login(self, *a): ...
        def send_message(self, msg): messages.append(msg)

    monkeypatch.setattr(mailer.smtplib, "SMTP", Server)
    for key, value in {"smtp_host": "mail.test", "smtp_port": 587, "smtp_user": "", "smtp_from": "app@example.com",
                       "app_url": "http://localhost:5173"}.items():
        monkeypatch.setattr(mailer.settings, key, value)
    return messages


def parts(msg):
    return {p.get_content_type(): p for p in msg.walk()}


def test_code_email_has_the_logo_the_code_and_plain_text(sent):
    mailer.send_verification_code("a@example.com", "Asha", "123456", 90)
    p = parts(sent[0])
    html = p["text/html"].get_content()
    assert "123456" in html and "90 seconds" in html and 'src="cid:logo"' in html
    assert "123456" in p["text/plain"].get_content()
    logo = p["image/png"]
    assert logo["Content-ID"] == "<logo>" and logo.get_content_disposition() == "inline"
    assert logo.get_content().startswith(b"\x89PNG")


def test_reset_email_has_the_logo_and_the_link(sent):
    mailer.send_password_reset("a@example.com", "Asha", "tok123")
    p = parts(sent[0])
    for kind in ("text/html", "text/plain"):
        assert "http://localhost:5173/reset-password?token=tok123" in p[kind].get_content()
    assert "image/png" in p


def test_a_name_cannot_put_html_in_the_email(sent):
    mailer.send_verification_code("a@example.com", '<a href="http://evil.test">win</a>', "123456", 90)
    assert "<a " not in parts(sent[0])["text/html"].get_content()


def test_a_missing_logo_does_not_stop_the_code(sent, monkeypatch, tmp_path):
    monkeypatch.setattr(mailer, "LOGO", tmp_path / "gone.png")
    mailer.send_verification_code("a@example.com", "Asha", "123456", 90)
    assert "123456" in parts(sent[0])["text/html"].get_content()
