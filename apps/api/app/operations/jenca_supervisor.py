"""Run only the existing, grant-gated Jenca batch. Never start the API."""
import asyncio
import fcntl
import logging
import os
import signal

from . import jenca_batch as batch


async def serve():
    if not batch.control.monitor_enabled():
        return
    lock = os.open(batch.folder().joinpath("supervisor.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, stop.set)
        try:
            batch.control.LOG.info("Jenca supervisor ready")
            await batch.supervise(stop)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
    finally:
        os.close(lock)


if __name__ == "__main__":
    logger = batch.control.LOG
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    logger.propagate = False
    asyncio.run(serve())
