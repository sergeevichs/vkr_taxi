"""Сроки S02. Момент решения передаёт вызывающая сторона."""

from datetime import datetime, timedelta

QUOTE_TTL = timedelta(seconds=120)
OFFER_TTL = timedelta(seconds=15)
POSITION_MAX_AGE = timedelta(seconds=30)
CONTACT_MAX_AGE = timedelta(seconds=30)
NO_SHOW_WAIT = timedelta(seconds=300)

OTP_TTL = timedelta(seconds=120)
OTP_RESEND_DELAY = timedelta(seconds=60)
OTP_MAX_ATTEMPTS = 5
ACCESS_TTL = timedelta(minutes=15)
MOBILE_SESSION_TTL = timedelta(days=7)
DISPATCHER_SESSION_TTL = timedelta(hours=8)

WORKER_INTERVAL_S = 0.5
SYNC_INTERVAL_S = 5
OSRM_TIMEOUT_S = 2
ROUTING_RETRY_DELAYS_S = (2, 5)
PUBLISH_RETRY_DELAYS_S = (1, 2, 5, 15)


def is_expired(now: datetime, expires_at: datetime) -> bool:
    return now >= expires_at
