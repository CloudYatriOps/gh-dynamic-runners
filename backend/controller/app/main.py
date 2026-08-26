import os
import signal
import threading

from flask import Flask
from prometheus_client import start_http_server

from app.config import env_bool, logger
from app.runners import reaper, stop_event
from app.webhook import register_routes

app = Flask(__name__)
register_routes(app)


def shutdown(*_args):
    stop_event.set()


_background_started = False


def start_background() -> None:
    """Bind the metrics port and launch the reaper. Must run in exactly one process.

    This used to execute at import. Under the shipped `gunicorn --workers 2` that
    meant two reapers racing to remove the same containers, and worker two failing
    to bind the metrics port. Serving it is now an explicit call, and the server
    runs a single worker with threads instead.
    """
    global _background_started
    if _background_started:
        return
    _background_started = True
    start_http_server(int(os.getenv("PROMETHEUS_PORT", "9090")))
    threading.Thread(target=reaper, name="runner-reaper", daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, shutdown)
        except ValueError:
            # Not the main thread (some WSGI servers import off-thread); the
            # daemon reaper still dies with the process.
            logger.warning("signal_handler_not_installed", extra={"signal": sig})


if env_bool("CONTROLLER_START_BACKGROUND", True):
    start_background()
