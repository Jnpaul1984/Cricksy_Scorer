"""Default-off OR-4 detector/escalator. No notification adapter is installed.

This separate operational process uses the application DB; the OR-3 recovery
worker remains HTTP-only. No scheduler, credentials or infrastructure is added.
"""

import argparse
import asyncio
import contextlib
import logging
import signal

from backend.config import settings
from backend.services.operational_incident_service import scan
from backend.services.operational_notification_service import deliver_once
from backend.sql_app.database import SessionLocal

logger = logging.getLogger(__name__)


async def run(*, once=False):
    if not settings.INCIDENT_WORKER_ENABLED:
        logger.info("incident_worker_disabled")
        return 0
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        while not stop.is_set():
            try:
                async with SessionLocal() as db:
                    await scan(db)
                if not stop.is_set() and settings.INCIDENT_DELIVERY_ENABLED:
                    # No dynamic provider loading or outbound messages in OR-4.
                    await deliver_once(None)
                    logger.warning("incident_notification_provider_unavailable")
            except Exception:
                logger.error("incident_cycle_failed")
                if once:
                    return 2
            if once:
                return 0
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.INCIDENT_POLL_SECONDS)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return asyncio.run(run(once=args.once))


if __name__ == "__main__":
    raise SystemExit(main())
