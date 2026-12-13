"""Did the verification email reach a real inbox? Asked of Brevo, which sends the emails.

When an address does not exist, the receiving mail server (e.g. Gmail) rejects the email a few
seconds AFTER it was sent: a "hard bounce". Nobody can know it at sign-up time. Brevo records
each email's events (request, delivered, hard bounce...), and its API lets us read them for one
address, so the sign-up page can say "this address doesn't seem to exist" instead of waiting
for a code that will never come.

Needs BREVO_API_KEY (an API key, xkeysib-..., not the SMTP key) in backend/.env. Without it the
answer is "unknown" and the page simply says nothing. Brevo's report can lag the real bounce by a
minute or more, so the page keeps asking for a few minutes.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

import httpx

from app.config import settings

log = logging.getLogger("repolens.mail")

EVENTS_URL = "https://api.brevo.com/v3/smtp/statistics/events"
# Brevo event names (lower-cased, singular or plural) and what they mean for the sign-up page.
BOUNCED = {"hardbounce", "hardbounces", "invalid", "blocked", "error"}
DELIVERED = {"delivered"}

_cache: dict[tuple[str, float], tuple[float, str]] = {}  # (email, sent_at) -> (checked_at, status)
CACHE_SECONDS = 3


def _when(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def classify(events: list[dict], sent_at: float, subject_hint: str = "verification code") -> str:
    """'bounced' | 'delivered' | 'pending' from Brevo's events for one address, looking only at
    verification emails sent at or after `sent_at` (a little earlier, for clock differences)."""
    status = "pending"
    for e in events:
        when = _when(e.get("date", ""))
        if when is None or when < sent_at - 10:
            continue
        if subject_hint and subject_hint not in (e.get("subject") or "").lower():
            continue
        name = (e.get("event") or "").lower()
        if name in BOUNCED:
            return "bounced"  # a bounce is final: report it even if a later event exists
        if name in DELIVERED:
            status = "delivered"
    return status


def delivery_status(email: str, sent_at: float) -> str:
    """'bounced' | 'delivered' | 'pending' (not known yet, or Brevo didn't answer this time) |
    'unknown' (no API key: the page stops asking)."""
    if not settings.brevo_api_key:
        return "unknown"
    key = (email, sent_at)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    # Codes are checked only for a few minutes after sending, so "the last 2 days" covers them.
    params = {"email": email, "days": 2, "limit": 50, "sort": "desc"}
    try:
        r = httpx.get(EVENTS_URL, params=params, timeout=8,
                      headers={"api-key": settings.brevo_api_key, "accept": "application/json"})
        if r.status_code != 200:
            log.warning("Brevo delivery check failed (%s): %s", r.status_code, r.text[:200])
            return "pending"  # maybe a passing problem (rate limit...): the page asks again
        status = classify(r.json().get("events") or [], sent_at)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Brevo delivery check failed: %s", e)
        return "pending"
    _cache[key] = (time.time(), status)
    if len(_cache) > 1000:
        _cache.clear()
    return status
