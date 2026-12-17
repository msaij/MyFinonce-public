"""Logging for the API process: INFO and above to stdout, read with `docker logs mf_backend`.

Without this the root logger stays at WARNING and every `logger.info(...)` in the app is
dropped before it reaches a handler. The jobs run in Dagster, which keeps each run's own
logs; the in-process activity log this module used to capture and stream to the Data
Management page is gone with them.
"""

import logging
import threading

_installed = False
_install_lock = threading.Lock()


def ensure_logging_configured() -> None:
    """Sends INFO and above to stdout, once per process."""
    global _installed
    if _installed:
        return
    with _install_lock:
        if _installed:
            return
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        root = logging.getLogger()
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        _installed = True
