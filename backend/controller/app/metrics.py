from prometheus_client import Counter, Gauge, Histogram

WEBHOOKS = Counter("runner_controller_webhooks_total", "Webhook deliveries", ["event", "action", "result"])
RUNNERS_STARTED = Counter("runner_controller_runners_started_total", "Started runner containers", ["group", "image"])
RUNNER_FAILURES = Counter("runner_controller_runner_failures_total", "Runner start failures", ["group", "reason"])
ACTIVE = Gauge("runner_controller_active_runners", "Active dynamic runners", ["group"])
START_TIME = Histogram("runner_controller_runner_start_seconds", "Container create request duration", ["group"])
