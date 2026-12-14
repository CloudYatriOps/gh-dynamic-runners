"""Controller entrypoint: app wiring and process lifecycle.

Startup order matters. Optional cloud credentials must never prevent the
process becoming ready - a provider being absent is a per-job concern, decided
in routing.plan_credentials(), not a startup failure.
"""
import os
import signal
import threading

from flask import Flask
from prometheus_client import start_http_server

from app import database
from app.activity import bp as activity_bp
from app.api import bp as api_bp
from app.platform_config import ConfigError, env_bool, logger, platform, settings
from app.poller import poller
from app.poller import stop_event as poll_stop_event
from app.runners import reaper, stop_event


def create_app() -> Flask:
    app = Flask(__name__)
    app.register_blueprint(api_bp)
    app.register_blueprint(activity_bp)

    # Fail fast on genuinely fatal misconfiguration (no org,
    # unparseable runner config). Everything optional is checked lazily.
    settings()
    try:
        cfg = platform()
        logger.info("platform_config_loaded", extra={
            "component": "controller",
            "profiles": sorted(cfg.profiles),
            "configured_groups": sorted(cfg.groups),
            "dynamic_label": cfg.dynamic_label,
        })
    except ConfigError:
        # Surfaced through /api/status and /healthz rather than crashing, so an
        # operator can reach the API to see *why* it is broken.
        logger.exception("platform_config_invalid", extra={"component": "controller"})

    if database.available():
        try:
            result = database.migrate()
            logger.info("database_ready", extra={"component": "database", **result})
            logger.info("credential_encryption", extra={"component": "database", **database.encrypt_stored_credentials()})
            if database.seed_initial_admin():
                logger.info("initial_admin_seeded", extra={"component": "database"})
            synced = database.sync_default_runner_image(os.getenv("RUNNER_IMAGE", ""))
            if synced:
                logger.info("runner_profiles_image_synced", extra={"component": "database", "updated": synced})
        except Exception:
            logger.exception("database_migration_failed", extra={"component": "database"})
    else:
        logger.warning("database_not_configured", extra={"component": "database"})

    return app


app = create_app()


def shutdown(*_args):
    stop_event.set()
    poll_stop_event.set()


_background_started = False


def start_background() -> None:
    """Bind the metrics port and launch the reaper. Exactly one process only.

    This used to run at import; under `gunicorn --workers 2` that meant two
    reapers racing on the same containers and a metrics-port collision. The
    server now runs a single worker with threads.
    """
    global _background_started
    if _background_started:
        return
    _background_started = True
    try:
        start_http_server(int(os.getenv("PROMETHEUS_PORT", "9090")))
    except OSError as e:
        logger.warning("prometheus_metrics_port_already_bound", extra={"component": "controller", "error": str(e)})
    threading.Thread(target=reaper, name="runner-reaper", daemon=True).start()
    threading.Thread(target=poller, name="github-poller", daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, shutdown)
        except ValueError:
            logger.warning("signal_handler_not_installed", extra={"signal": str(sig)})


if env_bool("CONTROLLER_START_BACKGROUND", True):
    start_background()


if __name__ == "__main__":
    try:
        from gunicorn.app.wsgiapp import run
        import sys
        sys.argv = ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "30", "--access-logfile", "-", "--error-logfile", "-", "app.main:app"]
        run()
    except ImportError:
        logger.warning("gunicorn_not_available_using_builtin_server", extra={"component": "controller"})
        app.run(host="0.0.0.0", port=8080, threaded=True)
