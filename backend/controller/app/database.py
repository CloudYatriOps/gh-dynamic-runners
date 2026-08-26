"""PostgreSQL persistence and forward-only migrations.

Deliberately hand-rolled and tiny: a connection pool, a schema_migrations
table, and numbered idempotent DDL steps. No ORM, no Alembic - the schema is
seven tables and an ORM would be more machinery than the thing it manages.

Non-destructive by construction. There is no DROP anywhere in this file and no
downgrade path that discards data; migrations only ever add. A redeploy that
runs migrate() against an already-current database is a no-op.
"""
import json
import threading
from contextlib import contextmanager
from typing import Dict, List, Optional

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.platform_config import logger, settings

_pool: Optional[ConnectionPool] = None
_pool_lock = threading.Lock()

# Forward-only. Append; never edit a shipped statement. Every statement must be
# safe to re-run (IF NOT EXISTS), because a partially-applied version re-runs.
MIGRATIONS: List[tuple] = [
    (1, "core tables", """
    CREATE TABLE IF NOT EXISTS executions (
        execution_id      TEXT PRIMARY KEY,
        delivery_id       TEXT,
        repository        TEXT,
        workflow_name     TEXT,
        job_name          TEXT,
        github_job_id     BIGINT,
        github_run_id     BIGINT,
        runner_name       TEXT,
        runner_group      TEXT,
        profile           TEXT,
        image             TEXT,
        labels            JSONB NOT NULL DEFAULT '[]'::jsonb,
        container_id      TEXT,
        state             TEXT NOT NULL,
        failure_reason    TEXT,
        log_path          TEXT,
        created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
        started_at        TIMESTAMPTZ,
        job_started_at    TIMESTAMPTZ,
        completed_at      TIMESTAMPTZ,
        duration_seconds  INTEGER
    );
    CREATE INDEX IF NOT EXISTS executions_state_idx ON executions (state);
    CREATE INDEX IF NOT EXISTS executions_created_idx ON executions (created_at DESC);
    CREATE INDEX IF NOT EXISTS executions_group_idx ON executions (runner_group);
    CREATE INDEX IF NOT EXISTS executions_job_idx ON executions (github_job_id);

    CREATE TABLE IF NOT EXISTS webhook_deliveries (
        delivery_id  TEXT PRIMARY KEY,
        event        TEXT,
        action       TEXT,
        received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS webhook_deliveries_received_idx ON webhook_deliveries (received_at);

    CREATE TABLE IF NOT EXISTS audit_events (
        id             BIGSERIAL PRIMARY KEY,
        actor          TEXT NOT NULL,
        action         TEXT NOT NULL,
        target         TEXT,
        result         TEXT,
        correlation_id TEXT,
        detail         JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS audit_events_created_idx ON audit_events (created_at DESC);

    CREATE TABLE IF NOT EXISTS capacity_overrides (
        scope       TEXT PRIMARY KEY,
        min_runners INTEGER NOT NULL DEFAULT 0,
        max_runners INTEGER NOT NULL,
        updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE TABLE IF NOT EXISTS cleanup_schedules (
        id                  BIGSERIAL PRIMARY KEY,
        name                TEXT UNIQUE NOT NULL,
        enabled             BOOLEAN NOT NULL DEFAULT true,
        idle_threshold_secs INTEGER NOT NULL DEFAULT 1800,
        interval_secs       INTEGER NOT NULL DEFAULT 900,
        last_run_at         TIMESTAMPTZ,
        next_run_at         TIMESTAMPTZ,
        last_result         TEXT,
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE TABLE IF NOT EXISTS cleanup_runs (
        id            BIGSERIAL PRIMARY KEY,
        schedule_name TEXT,
        started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        finished_at   TIMESTAMPTZ,
        removed_count INTEGER NOT NULL DEFAULT 0,
        detail        JSONB NOT NULL DEFAULT '{}'::jsonb,
        failure       TEXT
    );
    CREATE INDEX IF NOT EXISTS cleanup_runs_started_idx ON cleanup_runs (started_at DESC);
    """),
]


def available() -> bool:
    return bool(settings().database_url)


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                url = settings().database_url
                if not url:
                    raise RuntimeError("DATABASE_URL is not configured")
                _pool = ConnectionPool(url, min_size=1, max_size=8, open=True, timeout=10)
    return _pool


@contextmanager
def cursor(commit: bool = False):
    with pool().connection() as conn:
        conn.row_factory = dict_row
        with conn.cursor() as cur:
            yield cur
        if commit:
            conn.commit()


def migrate() -> Dict[str, object]:
    """Apply pending migrations. Idempotent and additive only."""
    applied = []
    with pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version     INTEGER PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.commit()
            cur.execute("SELECT version FROM schema_migrations")
            done = {row[0] for row in cur.fetchall()}
            for version, description, ddl in MIGRATIONS:
                if version in done:
                    continue
                cur.execute(ddl)
                cur.execute(
                    "INSERT INTO schema_migrations (version, description) VALUES (%s, %s)"
                    " ON CONFLICT (version) DO NOTHING",
                    (version, description),
                )
                conn.commit()
                applied.append(version)
                logger.info("migration_applied", extra={"component": "database", "version": version})
    return {"applied": applied, "current_version": max([m[0] for m in MIGRATIONS], default=0)}


def schema_version() -> int:
    try:
        with cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
            row = cur.fetchone()
            return int(row["v"]) if row else 0
    except Exception:
        return 0


def health() -> Dict[str, object]:
    if not available():
        return {"configured": False}
    try:
        with cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return {"configured": True, "connected": True, "schema_version": schema_version()}
    except Exception as exc:
        return {"configured": True, "connected": False, "error": type(exc).__name__}


# --------------------------------------------------------------------------
# Execution records
# --------------------------------------------------------------------------


def record_execution(**fields) -> None:
    if not available():
        return
    fields = dict(fields)
    if "labels" in fields:
        fields["labels"] = json.dumps(fields["labels"])
    cols = ", ".join(fields)
    placeholders = ", ".join(["%s"] * len(fields))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in fields if c != "execution_id")
    sql = (
        f"INSERT INTO executions ({cols}) VALUES ({placeholders})"
        f" ON CONFLICT (execution_id) DO UPDATE SET {updates}"
        if updates else
        f"INSERT INTO executions ({cols}) VALUES ({placeholders}) ON CONFLICT (execution_id) DO NOTHING"
    )
    try:
        with cursor(commit=True) as cur:
            cur.execute(sql, tuple(fields.values()))
    except Exception:
        # Persistence must never break provisioning: a runner that started but
        # went unrecorded is far better than a job that never ran.
        logger.exception("execution_record_failed", extra={"component": "database"})


def update_execution(execution_id: str, **fields) -> None:
    if not available() or not fields:
        return
    assignments = ", ".join(f"{k} = %s" for k in fields)
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                f"UPDATE executions SET {assignments} WHERE execution_id = %s",
                (*fields.values(), execution_id),
            )
    except Exception:
        logger.exception("execution_update_failed", extra={"component": "database"})


def list_executions(limit: int = 100, state: Optional[str] = None) -> List[Dict]:
    if not available():
        return []
    sql = "SELECT * FROM executions"
    params: list = []
    if state:
        sql += " WHERE state = %s"
        params.append(state)
    sql += " ORDER BY created_at DESC LIMIT %s"
    params.append(min(max(limit, 1), 500))
    with cursor() as cur:
        cur.execute(sql, tuple(params))
        return list(cur.fetchall())


def get_execution(execution_id: str) -> Optional[Dict]:
    if not available():
        return None
    with cursor() as cur:
        cur.execute("SELECT * FROM executions WHERE execution_id = %s", (execution_id,))
        return cur.fetchone()


def find_execution_by_job(github_job_id: int) -> Optional[Dict]:
    if not available():
        return None
    with cursor() as cur:
        cur.execute(
            "SELECT * FROM executions WHERE github_job_id = %s ORDER BY created_at DESC LIMIT 1",
            (github_job_id,),
        )
        return cur.fetchone()


def state_counts() -> Dict[str, int]:
    if not available():
        return {}
    with cursor() as cur:
        cur.execute("SELECT state, COUNT(*) AS n FROM executions GROUP BY state")
        return {row["state"]: int(row["n"]) for row in cur.fetchall()}


# --------------------------------------------------------------------------
# Webhook idempotency (survives restart, unlike the previous in-memory dict)
# --------------------------------------------------------------------------


def claim_delivery(delivery_id: str, event: str, action: str) -> bool:
    """True if this delivery is new. False if already seen.

    Falls back to allowing the delivery when the database is unavailable:
    a duplicate runner is recoverable, a dropped job is not.
    """
    if not available() or not delivery_id:
        return True
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO webhook_deliveries (delivery_id, event, action) VALUES (%s, %s, %s)"
                " ON CONFLICT (delivery_id) DO NOTHING RETURNING delivery_id",
                (delivery_id, event, action),
            )
            return cur.fetchone() is not None
    except Exception:
        logger.exception("delivery_claim_failed", extra={"component": "database"})
        return True


def prune_deliveries(older_than_seconds: int = 86400 * 7) -> int:
    if not available():
        return 0
    with cursor(commit=True) as cur:
        cur.execute(
            "DELETE FROM webhook_deliveries WHERE received_at < now() - make_interval(secs => %s)",
            (older_than_seconds,),
        )
        return cur.rowcount or 0


# --------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------


def audit(actor: str, action: str, target: str = "", result: str = "ok",
          correlation_id: str = "", detail: Optional[Dict] = None) -> None:
    if not available():
        return
    from app.redact import redact
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO audit_events (actor, action, target, result, correlation_id, detail)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, action, target, result, correlation_id, json.dumps(redact(detail or {}))),
            )
    except Exception:
        logger.exception("audit_write_failed", extra={"component": "audit"})


def list_audit(limit: int = 100) -> List[Dict]:
    if not available():
        return []
    with cursor() as cur:
        cur.execute("SELECT * FROM audit_events ORDER BY created_at DESC LIMIT %s", (min(max(limit, 1), 500),))
        return list(cur.fetchall())


# --------------------------------------------------------------------------
# Capacity overrides + cleanup schedules
# --------------------------------------------------------------------------


def get_capacity_overrides() -> Dict[str, Dict[str, int]]:
    if not available():
        return {}
    try:
        with cursor() as cur:
            cur.execute("SELECT scope, min_runners, max_runners FROM capacity_overrides")
            return {
                r["scope"]: {"min_runners": r["min_runners"], "max_runners": r["max_runners"]}
                for r in cur.fetchall()
            }
    except Exception:
        logger.exception("capacity_read_failed", extra={"component": "database"})
        return {}


def set_capacity_override(scope: str, min_runners: int, max_runners: int) -> None:
    with cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO capacity_overrides (scope, min_runners, max_runners, updated_at)"
            " VALUES (%s, %s, %s, now())"
            " ON CONFLICT (scope) DO UPDATE SET min_runners = EXCLUDED.min_runners,"
            " max_runners = EXCLUDED.max_runners, updated_at = now()",
            (scope, min_runners, max_runners),
        )


def list_schedules() -> List[Dict]:
    if not available():
        return []
    with cursor() as cur:
        cur.execute("SELECT * FROM cleanup_schedules ORDER BY name")
        return list(cur.fetchall())


def upsert_schedule(name: str, enabled: bool, idle_threshold_secs: int, interval_secs: int) -> None:
    with cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO cleanup_schedules (name, enabled, idle_threshold_secs, interval_secs,"
            " next_run_at, updated_at) VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s), now())"
            " ON CONFLICT (name) DO UPDATE SET enabled = EXCLUDED.enabled,"
            " idle_threshold_secs = EXCLUDED.idle_threshold_secs,"
            " interval_secs = EXCLUDED.interval_secs,"
            " next_run_at = now() + make_interval(secs => EXCLUDED.interval_secs),"
            " updated_at = now()",
            (name, enabled, idle_threshold_secs, interval_secs, interval_secs),
        )


def delete_schedule(name: str) -> None:
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM cleanup_schedules WHERE name = %s", (name,))


def due_schedules() -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT * FROM cleanup_schedules WHERE enabled"
                " AND (next_run_at IS NULL OR next_run_at <= now())"
            )
            return list(cur.fetchall())
    except Exception:
        logger.exception("schedule_read_failed", extra={"component": "database"})
        return []


def record_cleanup_run(schedule_name: str, removed: int, detail: Dict, failure: str = "") -> None:
    if not available():
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO cleanup_runs (schedule_name, finished_at, removed_count, detail, failure)"
                " VALUES (%s, now(), %s, %s, %s)",
                (schedule_name, removed, json.dumps(detail), failure or None),
            )
            cur.execute(
                "UPDATE cleanup_schedules SET last_run_at = now(),"
                " next_run_at = now() + make_interval(secs => interval_secs),"
                " last_result = %s WHERE name = %s",
                (failure or f"removed {removed}", schedule_name),
            )
    except Exception:
        logger.exception("cleanup_record_failed", extra={"component": "database"})


def list_cleanup_runs(limit: int = 50) -> List[Dict]:
    if not available():
        return []
    with cursor() as cur:
        cur.execute("SELECT * FROM cleanup_runs ORDER BY started_at DESC LIMIT %s", (min(max(limit, 1), 200),))
        return list(cur.fetchall())
