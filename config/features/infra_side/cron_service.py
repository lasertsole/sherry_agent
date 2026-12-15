"""Cron service thresholds and run-history limits."""

from typing import TypedDict


class CronServiceConfig(TypedDict):
    """Cron service thresholds and run-history limits."""

    min_every_ms: int
    ws_session_id: str


CRON_SERVICE: CronServiceConfig = {
    "min_every_ms": 1000,
    "ws_session_id": "default",
}
