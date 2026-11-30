"""Explicit opt-in OR-3 entrypoint; credentials and state are operator-owned files."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal

from backend.services.recovery_service_client import (
    RecoveryServiceClient,
    RecoveryWorker,
    WorkerSettings,
    WorkerStopped,
    event,
)


async def run(once: bool) -> int:
    try:
        config = WorkerSettings()
    except (ValueError, OSError):
        event("configuration_invalid")
        return 2
    if not config.WORKER_ENABLED:
        event("worker_disabled")
        return 0
    client = RecoveryServiceClient(config)
    worker = RecoveryWorker(config, client)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop.set)
    try:
        result = await worker.run_forever(once=once)
        return 75 if result == "uncertain" else 0
    except WorkerStopped:
        event("worker_stopped_safely")
        return 2
    finally:
        await client.aclose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Default-off Cricksy recovery API worker")
    parser.add_argument("--once", action="store_true", help="One bounded poll/reconciliation cycle")
    return asyncio.run(run(parser.parse_args().once))


if __name__ == "__main__":
    raise SystemExit(main())
