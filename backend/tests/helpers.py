"""Shared test helpers: sign up AND verify the email, like a real user does."""
import pytest

SENT_CODES: dict[str, str] = {}  # email -> the last verification code "emailed" to it


@pytest.fixture(autouse=True)
def capture_codes(monkeypatch):
    """Verification codes are captured here instead of emailed, and sent straight away."""
    import sys

    SENT_CODES.clear()
    main = sys.modules.get("app.main")
    if main is not None:
        monkeypatch.setattr(main, "send_verification_code",
                            lambda email, name, code, seconds: SENT_CODES.__setitem__(email, code))
        monkeypatch.setattr(main, "_background", lambda fn, *args: fn(*args))
    yield
    SENT_CODES.clear()


def signup_verified(c, name="Abc", email="abc@example.com", password="secret-pass-1", remember=False):
    """Create an account, type the emailed code, and return the signed-in user."""
    r = c.post("/api/auth/register", json={"name": name, "email": email, "password": password})
    assert r.status_code == 201, r.text
    assert r.json()["verification_required"] is True
    r = c.post("/api/auth/verify-email", json={"email": email, "code": SENT_CODES[email.lower()],
                                               "remember": remember})
    assert r.status_code == 200, r.text
    return r.json()
