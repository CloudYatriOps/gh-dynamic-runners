from prometheus_client import Counter, Gauge, Histogram

POLLS = Counter("runner_controller_polls_total", "Polling iterations", ["result"])
RUNNERS_STARTED = Counter("runner_controller_runners_started_total", "Started runner containers", ["group", "image"])
RUNNER_FAILURES = Counter("runner_controller_runner_failures_total", "Runner start failures", ["group", "reason"])
ACTIVE = Gauge("runner_controller_active_runners", "Active dynamic runners", ["group"])
START_TIME = Histogram("runner_controller_runner_start_seconds", "Container create request duration", ["group"])
EXECUTION_DURATION = Histogram("runner_controller_execution_duration_seconds", "Completed execution duration", ["profile", "state"])
QUEUE_WAIT = Histogram("runner_controller_queue_wait_seconds", "Queue wait time before runner start", ["profile"])
MINUTES_EXECUTED = Counter("runner_controller_minutes_executed_total", "Total runner minutes executed", ["repository", "profile"])
WEBHOOK_EVENTS = Counter("runner_controller_webhook_events_total", "Received GitHub webhook events", ["event", "result"])
