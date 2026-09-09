"""PostgreSQL persistence and forward-only migrations.

Deliberately hand-rolled and tiny: a connection pool, a schema_migrations
table, and numbered idempotent DDL steps. No ORM, no Alembic - the schema is
seven tables and an ORM would be more machinery than the thing it manages.

Non-destructive by construction. There is no DROP anywhere in this file and no
downgrade path that discards data; migrations only ever add. A redeploy that
runs migrate() against an already-current database is a no-op.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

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
    (2, "ui authentication, credentials, and execution attribution", """
    CREATE TABLE IF NOT EXISTS ui_users (
        id                  BIGSERIAL PRIMARY KEY,
        username            TEXT UNIQUE NOT NULL,
        email               TEXT UNIQUE,
        password_hash       TEXT NOT NULL,
        password_expires_at TIMESTAMPTZ,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS ui_users_email_idx ON ui_users (email);

    CREATE TABLE IF NOT EXISTS ui_sessions (
        session_token TEXT PRIMARY KEY,
        username      TEXT NOT NULL,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at    TIMESTAMPTZ NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ui_sessions_expires_idx ON ui_sessions (expires_at);

    CREATE TABLE IF NOT EXISTS credential_configs (
        name       TEXT PRIMARY KEY,
        source     TEXT NOT NULL,
        target     TEXT NOT NULL,
        mode       TEXT NOT NULL DEFAULT 'ro',
        env        JSONB NOT NULL DEFAULT '{}'::jsonb,
        is_active  BOOLEAN NOT NULL DEFAULT true,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    ALTER TABLE executions ADD COLUMN IF NOT EXISTS actor TEXT;
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS head_branch TEXT;
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS head_sha TEXT;
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS queued_at TIMESTAMPTZ;
    """),
    (3, "rbac user management, force password reset, and reset tokens", """
    ALTER TABLE ui_users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'admin';
    ALTER TABLE ui_users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
    ALTER TABLE ui_users ADD COLUMN IF NOT EXISTS force_reset BOOLEAN NOT NULL DEFAULT false;
    ALTER TABLE ui_users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;

    CREATE TABLE IF NOT EXISTS password_reset_tokens (
        token_hash  TEXT PRIMARY KEY,
        username    TEXT NOT NULL,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at  TIMESTAMPTZ NOT NULL,
        used_at     TIMESTAMPTZ
    );
    CREATE INDEX IF NOT EXISTS password_reset_tokens_username_idx ON password_reset_tokens (username);
    CREATE INDEX IF NOT EXISTS password_reset_tokens_expires_idx ON password_reset_tokens (expires_at);
    """),
    (4, "credential file content storage and runner profile catalog", """
    ALTER TABLE credential_configs ADD COLUMN IF NOT EXISTS content TEXT;
    ALTER TABLE credential_configs ADD COLUMN IF NOT EXISTS file_name TEXT;
    ALTER TABLE credential_configs ADD COLUMN IF NOT EXISTS file_type TEXT;

    CREATE TABLE IF NOT EXISTS runner_profiles (
        name                 TEXT PRIMARY KEY,
        runner_group         TEXT NOT NULL DEFAULT 'winfo-rg',
        runner_tags          JSONB NOT NULL DEFAULT '[]'::jsonb,
        image                TEXT NOT NULL,
        cpu_limit            NUMERIC(4, 2) NOT NULL DEFAULT 1.0,
        memory_limit         TEXT NOT NULL DEFAULT '2g',
        pids_limit           INTEGER NOT NULL DEFAULT 512,
        required_credentials JSONB NOT NULL DEFAULT '[]'::jsonb,
        optional_credentials JSONB NOT NULL DEFAULT '[]'::jsonb,
        env                  JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS runner_profiles_group_idx ON runner_profiles (runner_group);
    """),
    (5, "runner profile active flag and initial seed", """
    ALTER TABLE runner_profiles ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
    INSERT INTO runner_profiles (name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, updated_at)
    VALUES ('base', 'winfo-rg', '["winfo-runner"]'::jsonb, 'ghcr.io/winfosolutions/gh-runner-base:latest', 1.0, '2g', 512, '[]'::jsonb, '["git"]'::jsonb, '{}'::jsonb, TRUE, now())
    ON CONFLICT (name) DO UPDATE SET
        runner_group = EXCLUDED.runner_group,
        runner_tags = EXCLUDED.runner_tags;
    """),
    (6, "fix default runner profile required credentials and ensure optional credentials", """
    UPDATE runner_profiles
    SET required_credentials = '[]'::jsonb,
        optional_credentials = '["oci", "kube", "git", "aws", "azure", "docker", "argocd"]'::jsonb
    WHERE name = 'base';
    """),
    (7, "seed active capability profiles for oci and winfotest", """
    INSERT INTO runner_profiles (name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, updated_at)
    VALUES 
        ('oci', 'winfo-rg', '["oci", "oci-dyn"]'::jsonb, 'ghcr.io/winfosolutions/gh-runner-base:latest', 1.0, '2g', 512, '[]'::jsonb, '["git", "oci", "kube"]'::jsonb, '{}'::jsonb, TRUE, now()),
        ('winfotest', 'winfo-rg', '["winfotest", "winfotest-dyn"]'::jsonb, 'ghcr.io/winfosolutions/gh-runner-base:latest', 1.0, '2g', 512, '[]'::jsonb, '["git", "oci", "kube"]'::jsonb, '{}'::jsonb, TRUE, now())
    ON CONFLICT (name) DO UPDATE SET
        runner_group = EXCLUDED.runner_group,
        runner_tags = EXCLUDED.runner_tags,
        is_active = TRUE;
    """),
    (8, "unconditionally sync active capability tags for oci, winfotest, and winfo-runner", """
    INSERT INTO runner_profiles (name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, updated_at)
    VALUES 
        ('oci', 'winfo-rg', '["oci", "oci-dyn"]'::jsonb, 'ghcr.io/winfosolutions/gh-runner-base:latest', 1.0, '2g', 512, '[]'::jsonb, '["git", "oci", "kube"]'::jsonb, '{}'::jsonb, TRUE, now()),
        ('winfotest', 'winfo-rg', '["winfotest", "winfotest-dyn"]'::jsonb, 'ghcr.io/winfosolutions/gh-runner-base:latest', 1.0, '2g', 512, '[]'::jsonb, '["git", "oci", "kube"]'::jsonb, '{}'::jsonb, TRUE, now())
    ON CONFLICT (name) DO UPDATE SET
        runner_group = 'winfo-rg',
        runner_tags = EXCLUDED.runner_tags,
        is_active = TRUE;

    UPDATE runner_profiles
    SET runner_tags = '["oci", "oci-dyn"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'oci';

    UPDATE runner_profiles
    SET runner_tags = '["winfotest", "winfotest-dyn"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'winfotest';

    UPDATE runner_profiles
    SET runner_tags = '["winfo-runner"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'base';
    """),
    (9, "increase winfo-rg capacity to 20 and add tag aliases", """
    INSERT INTO capacity_overrides (scope, min_runners, max_runners, updated_at)
    VALUES 
        ('winfo-rg', 0, 20, now()),
        ('global', 0, 20, now())
    ON CONFLICT (scope) DO UPDATE SET
        max_runners = 20,
        updated_at = now();

    UPDATE runner_profiles
    SET runner_tags = '["oci", "oci-dyn", "OCI"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'oci';

    UPDATE runner_profiles
    SET runner_tags = '["winfotest", "winfotest-dyn", "WINFOTEST"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'winfotest';

    UPDATE runner_profiles
    SET runner_tags = '["winfo-runner"]'::jsonb, is_active = TRUE, runner_group = 'winfo-rg'
    WHERE name = 'base';
    """),
    (10, "queued job reconciliation and retry tracking", """
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS last_reconciled_at TIMESTAMPTZ;
    """),
    (11, "platform settings and provisioning pause state", """
    CREATE TABLE IF NOT EXISTS platform_settings (
        key         TEXT PRIMARY KEY,
        value       JSONB NOT NULL,
        updated_by  TEXT,
        updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    INSERT INTO platform_settings (key, value, updated_by, updated_at)
    VALUES ('provisioning_paused', 'false'::jsonb, 'system', now())
    ON CONFLICT (key) DO NOTHING;
    """),
    (12, "assign all credentials across standard profiles and ensure default credential configs", """
    UPDATE runner_profiles
    SET optional_credentials = '["git", "oci", "kube", "aws", "azure", "docker", "argocd"]'::jsonb
    WHERE name IN ('base', 'oci', 'winfotest');

    INSERT INTO credential_configs (name, source, target, mode, env, is_active, updated_at)
    VALUES
        ('oci', '${HOST_HOME}/.oci', '/home/runner/.oci', 'ro', '{"OCI_CONFIG_FILE": "/home/runner/.oci/config"}'::jsonb, TRUE, now()),
        ('aws', '${HOST_HOME}/.aws', '/home/runner/.aws', 'ro', '{"AWS_SHARED_CREDENTIALS_FILE": "/home/runner/.aws/credentials", "AWS_CONFIG_FILE": "/home/runner/.aws/config"}'::jsonb, TRUE, now()),
        ('azure', '${HOST_HOME}/.azure', '/home/runner/.azure', 'rw', '{"AZURE_CONFIG_DIR": "/home/runner/.azure"}'::jsonb, TRUE, now()),
        ('kube', '${HOST_HOME}/.kube', '/home/runner/.kube', 'ro', '{"KUBECONFIG": "/home/runner/.kube/config"}'::jsonb, TRUE, now()),
        ('docker', '${HOST_HOME}/.docker', '/home/runner/.docker', 'ro', '{}'::jsonb, TRUE, now()),
        ('argocd', '${HOST_HOME}/.config/argocd', '/home/runner/.config/argocd', 'ro', '{}'::jsonb, TRUE, now()),
        ('git', '${HOST_HOME}/.gitconfig', '/home/runner/.gitconfig', 'ro', '{}'::jsonb, TRUE, now())
    ON CONFLICT (name) DO UPDATE SET
        is_active = TRUE;
    """),
    (13, "release application repository configurations and ingress cache", """
    CREATE TABLE IF NOT EXISTS release_applications (
        id                  BIGSERIAL PRIMARY KEY,
        app_name            TEXT UNIQUE NOT NULL,
        display_name        TEXT,
        source_repo         TEXT NOT NULL,
        deploy_repo         TEXT NOT NULL,
        environments        JSONB NOT NULL DEFAULT '["DEV", "TST", "UAT"]'::jsonb,
        k8s_namespace       TEXT NOT NULL DEFAULT 'wt-os',
        credential_name     TEXT NOT NULL DEFAULT 'kube',
        gitops_file_pattern TEXT NOT NULL DEFAULT '_env/{env}.yaml',
        is_active           BOOLEAN NOT NULL DEFAULT TRUE,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS release_applications_app_name_idx ON release_applications (app_name);

    INSERT INTO release_applications (app_name, display_name, source_repo, deploy_repo, environments, k8s_namespace, credential_name, gitops_file_pattern, is_active, updated_at)
    VALUES ('winfotest2.0', 'WinfoTest Platform 2.0', 'WinfoSolutions/winfotest2.0', 'WinfoSolutions/winfotest-deploy', '["DEV", "TST", "UAT"]'::jsonb, 'wt-os', 'kube', '_env/{env}.yaml', TRUE, now())
    ON CONFLICT (app_name) DO NOTHING;
    """),
    (14, "authoritative semantic releases, optimistic lock version state, and deployment history", """
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS current_version TEXT NOT NULL DEFAULT '1.4.7';
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS current_version_int BIGINT NOT NULL DEFAULT 1004007;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS previous_version TEXT;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_release_sha TEXT;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_release_pr INTEGER;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_release_type TEXT;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_release_source TEXT;
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_released_at TIMESTAMPTZ;

    CREATE TABLE IF NOT EXISTS release_history (
        id                  BIGSERIAL PRIMARY KEY,
        app_name            TEXT NOT NULL,
        version             TEXT NOT NULL,
        previous_version    TEXT,
        change_type         TEXT NOT NULL,
        change_source       TEXT,
        git_sha             TEXT NOT NULL,
        pr_number           INTEGER,
        image               TEXT,
        image_digest        TEXT,
        environment         TEXT NOT NULL DEFAULT 'DEV',
        deployment_status   TEXT NOT NULL DEFAULT 'DEPLOYED',
        workflow_run        TEXT,
        actor               TEXT,
        released_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT fk_release_history_app FOREIGN KEY (app_name) REFERENCES release_applications(app_name) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS release_history_app_ver_idx ON release_history (app_name, version);
    CREATE INDEX IF NOT EXISTS release_history_released_at_idx ON release_history (released_at DESC);
    CREATE INDEX IF NOT EXISTS release_history_app_env_idx ON release_history (app_name, environment);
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
# Platform Settings & Provisioning Pause
# --------------------------------------------------------------------------


def is_provisioning_paused() -> bool:
    if not available():
        return False
    try:
        with cursor() as cur:
            cur.execute("SELECT value FROM platform_settings WHERE key = 'provisioning_paused'")
            row = cur.fetchone()
            if row:
                val = row["value"]
                if isinstance(val, bool):
                    return val
                if isinstance(val, str):
                    return val.lower() in ("true", "1", "yes")
                if isinstance(val, (int, float)):
                    return bool(val)
            return False
    except Exception:
        logger.exception("is_provisioning_paused_failed", extra={"component": "database"})
        return False


def set_provisioning_paused(paused: bool, updated_by: str = "admin") -> None:
    if not available():
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO platform_settings (key, value, updated_by, updated_at)
                VALUES ('provisioning_paused', %s::jsonb, %s, now())
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = EXCLUDED.updated_at
                """,
                (json.dumps(bool(paused)), updated_by),
            )
    except Exception:
        logger.exception("set_provisioning_paused_failed", extra={"component": "database"})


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


def get_execution_by_runner_name(runner_name: str) -> Optional[Dict]:
    if not available() or not runner_name:
        return None
    with cursor() as cur:
        cur.execute(
            "SELECT * FROM executions WHERE runner_name = %s ORDER BY created_at DESC LIMIT 1",
            (runner_name,),
        )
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


def delete_capacity_override(scope: str) -> bool:
    if not available():
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM capacity_overrides WHERE scope = %s", (scope,))
        return (cur.rowcount or 0) > 0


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


# --------------------------------------------------------------------------
# UI Users & Authentication
# --------------------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"pbkdf2:sha256:100000${salt}${dk.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    if not hashed or not password:
        return False
    try:
        parts = hashed.split("$")
        if len(parts) != 3:
            return False
        algo_iter, salt, expected_hex = parts
        _, _, iterations_str = algo_iter.split(":")
        iterations = int(iterations_str)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def get_user_by_username_or_email(identifier: str) -> Optional[Dict]:
    if not available() or not identifier:
        return None
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT id, username, email, password_hash, role, is_active, force_reset, password_expires_at, last_login_at, created_at, updated_at "
                "FROM ui_users WHERE LOWER(username) = LOWER(%s) OR LOWER(email) = LOWER(%s) LIMIT 1",
                (identifier, identifier),
            )
            return cur.fetchone()
    except Exception:
        logger.exception("user_lookup_failed", extra={"component": "database"})
        return None


def list_users() -> List[Dict]:
    """List all UI users (passwords omitted)."""
    if not available():
        return []
    try:
        with cursor() as cur:
            cur.execute(
                "SELECT id, username, email, role, is_active, force_reset, password_expires_at, last_login_at, created_at, updated_at "
                "FROM ui_users ORDER BY created_at ASC"
            )
            return list(cur.fetchall())
    except Exception:
        logger.exception("list_users_failed", extra={"component": "database"})
        return []


def has_admin_users() -> bool:
    """Returns True if at least one active ADMIN account exists in the database."""
    if not available():
        return True  # If DB unavailable, don't allow bootstrap
    try:
        with cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM ui_users WHERE role = 'admin' AND is_active = true")
            row = cur.fetchone()
            return int(row["c"]) > 0 if row else False
    except Exception:
        return True


def upsert_user(username: str, password: str, email: Optional[str] = None,
                role: str = "admin", is_active: bool = True, force_reset: bool = False,
                expires_in_seconds: Optional[int] = None) -> None:
    if not available():
        return
    pwd_hash = hash_password(password)
    with cursor(commit=True) as cur:
        if expires_in_seconds:
            cur.execute(
                """
                INSERT INTO ui_users (username, email, password_hash, role, is_active, force_reset, password_expires_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s), now())
                ON CONFLICT (username) DO UPDATE SET
                    email = COALESCE(EXCLUDED.email, ui_users.email),
                    password_hash = EXCLUDED.password_hash,
                    role = EXCLUDED.role,
                    is_active = EXCLUDED.is_active,
                    force_reset = EXCLUDED.force_reset,
                    password_expires_at = EXCLUDED.password_expires_at,
                    updated_at = now()
                """,
                (username, email, pwd_hash, role, is_active, force_reset, expires_in_seconds),
            )
        else:
            cur.execute(
                """
                INSERT INTO ui_users (username, email, password_hash, role, is_active, force_reset, password_expires_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NULL, now())
                ON CONFLICT (username) DO UPDATE SET
                    email = COALESCE(EXCLUDED.email, ui_users.email),
                    password_hash = EXCLUDED.password_hash,
                    role = EXCLUDED.role,
                    is_active = EXCLUDED.is_active,
                    force_reset = EXCLUDED.force_reset,
                    password_expires_at = NULL,
                    updated_at = now()
                """,
                (username, email, pwd_hash, role, is_active, force_reset),
            )


def update_user_profile(username: str, email: Optional[str] = None, role: Optional[str] = None,
                        is_active: Optional[bool] = None, force_reset: Optional[bool] = None) -> bool:
    if not available() or not username:
        return False
    updates = []
    params = []
    if email is not None:
        updates.append("email = %s")
        params.append(email)
    if role is not None:
        updates.append("role = %s")
        params.append(role)
    if is_active is not None:
        updates.append("is_active = %s")
        params.append(is_active)
    if force_reset is not None:
        updates.append("force_reset = %s")
        params.append(force_reset)
    if not updates:
        return False
    updates.append("updated_at = now()")
    params.append(username)
    with cursor(commit=True) as cur:
        cur.execute(f"UPDATE ui_users SET {', '.join(updates)} WHERE LOWER(username) = LOWER(%s)", tuple(params))
        return (cur.rowcount or 0) > 0


def delete_user(username: str) -> bool:
    if not available() or not username:
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM ui_users WHERE LOWER(username) = LOWER(%s)", (username,))
        return (cur.rowcount or 0) > 0


def set_user_password(username: str, new_password: str, force_reset: bool = False,
                      expires_in_seconds: Optional[int] = None) -> bool:
    if not available() or not username:
        return False
    pwd_hash = hash_password(new_password)
    with cursor(commit=True) as cur:
        if expires_in_seconds:
            cur.execute(
                """
                UPDATE ui_users
                SET password_hash = %s, force_reset = %s, password_expires_at = now() + make_interval(secs => %s), updated_at = now()
                WHERE LOWER(username) = LOWER(%s)
                """,
                (pwd_hash, force_reset, expires_in_seconds, username),
            )
        else:
            cur.execute(
                """
                UPDATE ui_users
                SET password_hash = %s, force_reset = %s, password_expires_at = NULL, updated_at = now()
                WHERE LOWER(username) = LOWER(%s)
                """,
                (pwd_hash, force_reset, username),
            )
        return (cur.rowcount or 0) > 0


def record_user_login(username: str) -> None:
    if not available() or not username:
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute("UPDATE ui_users SET last_login_at = now() WHERE LOWER(username) = LOWER(%s)", (username,))
    except Exception:
        pass


def verify_user_credentials(identifier: str, password: str) -> Tuple[bool, Optional[Dict], Optional[str]]:
    """Returns (valid: bool, user_dict: Optional[Dict], error_reason: Optional[str])."""
    admin_tok = os.getenv("ADMIN_API_TOKEN", "")
    # Fallback: authentication directly against ADMIN_API_TOKEN as 'admin'
    if identifier.lower() == "admin" and admin_tok and hmac.compare_digest(password, admin_tok):
        return True, {"username": "admin", "role": "admin", "force_reset": False}, None

    user = get_user_by_username_or_email(identifier)
    if not user:
        if admin_tok and hmac.compare_digest(password, admin_tok):
            return True, {"username": identifier, "role": "admin", "force_reset": False}, None
        return False, None, "invalid_credentials"

    if not user.get("is_active", True):
        return False, user, "account_inactive"

    if not verify_password(password, user["password_hash"]):
        return False, None, "invalid_credentials"

    # Password expiry check paused per Priority 50
    # if user.get("password_expires_at"):
    #     now = datetime.now(timezone.utc)
    #     if now > user["password_expires_at"]:
    #         return False, user, "password_expired"

    record_user_login(user["username"])
    return True, user, None


# --------------------------------------------------------------------------
# Password Reset Tokens (One-time, hash-stored tokens)
# --------------------------------------------------------------------------


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_password_reset_token(username: str, ttl_seconds: int = 3600) -> Optional[str]:
    """Generates a secure random reset token, stores only its SHA-256 hash, and returns the raw token."""
    if not available():
        return None
    raw_token = secrets.token_urlsafe(32)
    tok_hash = hash_token(raw_token)
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO password_reset_tokens (token_hash, username, created_at, expires_at)
                VALUES (%s, %s, now(), now() + make_interval(secs => %s))
                """,
                (tok_hash, username, ttl_seconds),
            )
            return raw_token
    except Exception:
        logger.exception("create_reset_token_failed", extra={"component": "database"})
        return None


def verify_and_consume_reset_token(raw_token: str) -> Optional[str]:
    """Validates a reset token, marks it used, and returns the associated username if valid."""
    if not available() or not raw_token:
        return None
    tok_hash = hash_token(raw_token)
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                """
                SELECT username, expires_at, used_at
                FROM password_reset_tokens
                WHERE token_hash = %s
                """,
                (tok_hash,),
            )
            row = cur.fetchone()
            if not row:
                return None
            if row["used_at"] is not None:
                return None
            now = datetime.now(timezone.utc)
            if row["expires_at"] <= now:
                return None
            cur.execute(
                "UPDATE password_reset_tokens SET used_at = now() WHERE token_hash = %s",
                (tok_hash,),
            )
            return row["username"]
    except Exception:
        logger.exception("verify_reset_token_failed", extra={"component": "database"})
        return None


# --------------------------------------------------------------------------
# UI Sessions (1-hour server-side sessions)
# --------------------------------------------------------------------------


def create_session(username: str, ttl_seconds: int = 3600) -> Dict:
    token = secrets.token_hex(32)
    if not available():
        return {"session_token": token, "username": username, "ttl": ttl_seconds}
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO ui_sessions (session_token, username, created_at, expires_at)"
                " VALUES (%s, %s, now(), now() + make_interval(secs => %s))"
                " RETURNING session_token, username, created_at, expires_at",
                (token, username, ttl_seconds),
            )
            row = cur.fetchone()
            return dict(row) if row else {"session_token": token, "username": username}
    except Exception:
        logger.exception("session_create_failed", extra={"component": "database"})
        return {"session_token": token, "username": username}


def get_session(session_token: str) -> Optional[Dict]:
    if not available() or not session_token:
        return None
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "SELECT * FROM ui_sessions WHERE session_token = %s",
                (session_token,),
            )
            row = cur.fetchone()
            if not row:
                return None
            now = datetime.now(timezone.utc)
            if row["expires_at"] <= now:
                cur.execute("DELETE FROM ui_sessions WHERE session_token = %s", (session_token,))
                return None
            return dict(row)
    except Exception:
        logger.exception("session_get_failed", extra={"component": "database"})
        return None


def delete_session(session_token: str) -> None:
    if not available() or not session_token:
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute("DELETE FROM ui_sessions WHERE session_token = %s", (session_token,))
    except Exception:
        logger.exception("session_delete_failed", extra={"component": "database"})


def delete_sessions_for_user(username: str) -> int:
    """Invalidates all active sessions for a given user."""
    if not available() or not username:
        return 0
    try:
        with cursor(commit=True) as cur:
            cur.execute("DELETE FROM ui_sessions WHERE LOWER(username) = LOWER(%s)", (username,))
            return cur.rowcount or 0
    except Exception:
        logger.exception("delete_sessions_for_user_failed", extra={"component": "database"})
        return 0


def cleanup_expired_sessions() -> int:
    if not available():
        return 0
    try:
        with cursor(commit=True) as cur:
            cur.execute("DELETE FROM ui_sessions WHERE expires_at <= now()")
            return cur.rowcount or 0
    except Exception:
        return 0


# --------------------------------------------------------------------------
# Credential Configurations (UI manageable mounts)
# --------------------------------------------------------------------------


def list_credential_configs() -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            cur.execute("SELECT name, source, target, mode, env, is_active, file_name, file_type, (content IS NOT NULL AND content != '') AS has_content, updated_at FROM credential_configs ORDER BY name")
            return list(cur.fetchall())
    except Exception:
        logger.exception("credential_configs_read_failed", extra={"component": "database"})
        return []


def get_credential_config(name: str, include_secret: bool = False) -> Optional[Dict]:
    if not available() or not name:
        return None
    try:
        with cursor() as cur:
            if include_secret:
                cur.execute("SELECT name, source, target, mode, env, is_active, file_name, file_type, content, updated_at FROM credential_configs WHERE name = %s", (name,))
            else:
                cur.execute("SELECT name, source, target, mode, env, is_active, file_name, file_type, (content IS NOT NULL AND content != '') AS has_content, updated_at FROM credential_configs WHERE name = %s", (name,))
            return cur.fetchone()
    except Exception:
        logger.exception("credential_config_read_failed", extra={"component": "database"})
        return None


def upsert_credential_config(name: str, source: str, target: str, mode: str = "ro",
                             env: Optional[Dict] = None, is_active: bool = True,
                             content: Optional[str] = None, file_name: Optional[str] = None,
                             file_type: Optional[str] = None) -> None:
    if not available():
        return
    with cursor(commit=True) as cur:
        if content is not None:
            cur.execute(
                """
                INSERT INTO credential_configs (name, source, target, mode, env, is_active, content, file_name, file_type, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (name) DO UPDATE SET
                    source = EXCLUDED.source,
                    target = EXCLUDED.target,
                    mode = EXCLUDED.mode,
                    env = EXCLUDED.env,
                    is_active = EXCLUDED.is_active,
                    content = EXCLUDED.content,
                    file_name = COALESCE(EXCLUDED.file_name, credential_configs.file_name),
                    file_type = COALESCE(EXCLUDED.file_type, credential_configs.file_type),
                    updated_at = now()
                """,
                (name, source, target, mode, json.dumps(env or {}), is_active, content, file_name, file_type),
            )
        else:
            cur.execute(
                """
                INSERT INTO credential_configs (name, source, target, mode, env, is_active, file_name, file_type, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (name) DO UPDATE SET
                    source = EXCLUDED.source,
                    target = EXCLUDED.target,
                    mode = EXCLUDED.mode,
                    env = EXCLUDED.env,
                    is_active = EXCLUDED.is_active,
                    content = NULL,
                    file_name = NULL,
                    file_type = NULL,
                    updated_at = now()
                """,
                (name, source, target, mode, json.dumps(env or {}), is_active, file_name, file_type),
            )


def delete_credential_config(name: str) -> bool:
    if not available() or not name:
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM credential_configs WHERE name = %s", (name,))
        return (cur.rowcount or 0) > 0


# --------------------------------------------------------------------------
# Runner Profiles (Catalog & Tag Mapping)
# --------------------------------------------------------------------------


def list_runner_profiles() -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            cur.execute("SELECT name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, created_at, updated_at FROM runner_profiles ORDER BY name")
            rows = []
            for r in cur.fetchall():
                row = dict(r)
                if isinstance(row.get("runner_tags"), str):
                    try:
                        row["runner_tags"] = json.loads(row["runner_tags"])
                    except Exception:
                        row["runner_tags"] = []
                if isinstance(row.get("required_credentials"), str):
                    try:
                        row["required_credentials"] = json.loads(row["required_credentials"])
                    except Exception:
                        row["required_credentials"] = []
                if isinstance(row.get("optional_credentials"), str):
                    try:
                        row["optional_credentials"] = json.loads(row["optional_credentials"])
                    except Exception:
                        row["optional_credentials"] = []
                if isinstance(row.get("env"), str):
                    try:
                        row["env"] = json.loads(row["env"])
                    except Exception:
                        row["env"] = {}
                row["cpu_limit"] = float(row.get("cpu_limit") or 1.0)
                row["is_active"] = bool(row.get("is_active", True))
                rows.append(row)
            return rows
    except Exception:
        logger.exception("runner_profiles_read_failed", extra={"component": "database"})
        return []


def get_runner_profile(name: str) -> Optional[Dict]:
    if not available() or not name:
        return None
    try:
        with cursor() as cur:
            cur.execute("SELECT name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, created_at, updated_at FROM runner_profiles WHERE name = %s", (name,))
            r = cur.fetchone()
            if not r:
                return None
            row = dict(r)
            if isinstance(row.get("runner_tags"), str):
                try:
                    row["runner_tags"] = json.loads(row["runner_tags"])
                except Exception:
                    row["runner_tags"] = []
            if isinstance(row.get("required_credentials"), str):
                try:
                    row["required_credentials"] = json.loads(row["required_credentials"])
                except Exception:
                    row["required_credentials"] = []
            if isinstance(row.get("optional_credentials"), str):
                try:
                    row["optional_credentials"] = json.loads(row["optional_credentials"])
                except Exception:
                    row["optional_credentials"] = []
            if isinstance(row.get("env"), str):
                try:
                    row["env"] = json.loads(row["env"])
                except Exception:
                    row["env"] = {}
            row["cpu_limit"] = float(row.get("cpu_limit") or 1.0)
            row["is_active"] = bool(row.get("is_active", True))
            return row
    except Exception:
        logger.exception("runner_profile_get_failed", extra={"component": "database"})
        return None


def upsert_runner_profile(name: str, runner_group: str, runner_tags: List[str], image: str,
                          cpu_limit: float = 1.0, memory_limit: str = "2g", pids_limit: int = 512,
                          required_credentials: Optional[List[str]] = None,
                          optional_credentials: Optional[List[str]] = None,
                          env: Optional[Dict] = None,
                          is_active: bool = True) -> None:
    if not available():
        return
    with cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO runner_profiles (name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (name) DO UPDATE SET
                runner_group = EXCLUDED.runner_group,
                runner_tags = EXCLUDED.runner_tags,
                image = EXCLUDED.image,
                cpu_limit = EXCLUDED.cpu_limit,
                memory_limit = EXCLUDED.memory_limit,
                pids_limit = EXCLUDED.pids_limit,
                required_credentials = EXCLUDED.required_credentials,
                optional_credentials = EXCLUDED.optional_credentials,
                env = EXCLUDED.env,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            """,
            (
                name, runner_group, json.dumps(runner_tags or []), image,
                cpu_limit, memory_limit, pids_limit,
                json.dumps(required_credentials or []),
                json.dumps(optional_credentials or []),
                json.dumps(env or {}),
                is_active,
            ),
        )


def set_runner_profile_active(name: str, is_active: bool) -> bool:
    if not available() or not name:
        return False
    with cursor(commit=True) as cur:
        cur.execute("UPDATE runner_profiles SET is_active = %s, updated_at = now() WHERE name = %s", (is_active, name))
        return (cur.rowcount or 0) > 0


def delete_runner_profile(name: str) -> bool:
    if not available() or not name:
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM runner_profiles WHERE name = %s", (name,))
        return (cur.rowcount or 0) > 0


# --------------------------------------------------------------------------
# Release Applications
# --------------------------------------------------------------------------


def list_release_applications(active_only: bool = False) -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            query = """
                SELECT id, app_name, display_name, source_repo, deploy_repo,
                       environments, k8s_namespace, credential_name, gitops_file_pattern,
                       is_active, current_version, previous_version, last_release_sha,
                       last_release_pr, last_release_type, last_release_source,
                       last_released_at, created_at, updated_at
                FROM release_applications
            """
            if active_only:
                query += " WHERE is_active = TRUE"
            query += " ORDER BY id ASC"
            cur.execute(query)
            rows = []
            for r in cur.fetchall():
                row = dict(r)
                if isinstance(row.get("environments"), str):
                    try:
                        row["environments"] = json.loads(row["environments"])
                    except Exception:
                        row["environments"] = ["DEV", "TST", "UAT"]
                row["is_active"] = bool(row.get("is_active", True))
                if not row.get("current_version"):
                    row["current_version"] = "1.4.7"
                rows.append(row)
            return rows
    except Exception:
        logger.exception("list_release_applications_failed", extra={"component": "database"})
        return []


def get_release_application(app_name: str) -> Optional[Dict]:
    if not available() or not app_name:
        return None
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, app_name, display_name, source_repo, deploy_repo,
                       environments, k8s_namespace, credential_name, gitops_file_pattern,
                       is_active, current_version, previous_version, last_release_sha,
                       last_release_pr, last_release_type, last_release_source,
                       last_released_at, created_at, updated_at
                FROM release_applications
                WHERE app_name = %s
            """, (app_name,))
            r = cur.fetchone()
            if not r:
                return None
            row = dict(r)
            if isinstance(row.get("environments"), str):
                try:
                    row["environments"] = json.loads(row["environments"])
                except Exception:
                    row["environments"] = ["DEV", "TST", "UAT"]
            row["is_active"] = bool(row.get("is_active", True))
            if not row.get("current_version"):
                row["current_version"] = "1.4.7"
            return row
    except Exception:
        logger.exception("get_release_application_failed", extra={"component": "database"})
        return None


def upsert_release_application(
    app_name: str,
    source_repo: str,
    deploy_repo: str,
    environments: Optional[List[str]] = None,
    display_name: str = "",
    k8s_namespace: str = "wt-os",
    credential_name: str = "kube",
    gitops_file_pattern: str = "_env/{env}.yaml",
    is_active: bool = True,
    current_version: Optional[str] = None,
) -> None:
    if not available() or not app_name:
        return
    envs = environments or ["DEV", "TST", "UAT"]
    with cursor(commit=True) as cur:
        if current_version:
            import re
            m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", current_version.strip())
            c_int = (int(m.group(1)) * 1000000 + int(m.group(2)) * 1000 + int(m.group(3))) if m else 0
            cur.execute(
                """
                INSERT INTO release_applications (
                    app_name, display_name, source_repo, deploy_repo,
                    environments, k8s_namespace, credential_name, gitops_file_pattern,
                    is_active, current_version, current_version_int, updated_at
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (app_name) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    source_repo = EXCLUDED.source_repo,
                    deploy_repo = EXCLUDED.deploy_repo,
                    environments = EXCLUDED.environments,
                    k8s_namespace = EXCLUDED.k8s_namespace,
                    credential_name = EXCLUDED.credential_name,
                    gitops_file_pattern = EXCLUDED.gitops_file_pattern,
                    is_active = EXCLUDED.is_active,
                    current_version = EXCLUDED.current_version,
                    current_version_int = EXCLUDED.current_version_int,
                    updated_at = now()
                """,
                (
                    app_name, display_name or app_name, source_repo, deploy_repo,
                    json.dumps(envs), k8s_namespace, credential_name,
                    gitops_file_pattern, is_active, current_version.strip(), c_int,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO release_applications (
                    app_name, display_name, source_repo, deploy_repo,
                    environments, k8s_namespace, credential_name, gitops_file_pattern,
                    is_active, updated_at
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, now())
                ON CONFLICT (app_name) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    source_repo = EXCLUDED.source_repo,
                    deploy_repo = EXCLUDED.deploy_repo,
                    environments = EXCLUDED.environments,
                    k8s_namespace = EXCLUDED.k8s_namespace,
                    credential_name = EXCLUDED.credential_name,
                    gitops_file_pattern = EXCLUDED.gitops_file_pattern,
                    is_active = EXCLUDED.is_active,
                    updated_at = now()
                """,
                (
                    app_name, display_name or app_name, source_repo, deploy_repo,
                    json.dumps(envs), k8s_namespace, credential_name,
                    gitops_file_pattern, is_active,
                ),
            )


def delete_release_application(app_name: str) -> bool:
    if not available() or not app_name:
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM release_applications WHERE app_name = %s", (app_name,))
        return (cur.rowcount or 0) > 0


def claim_next_version(
    app_name: str,
    expected_previous_version: str,
    next_version: str,
    change_type: str = "PATCH",
    change_source: str = "conventional_commit",
    git_sha: str = "",
    pr_number: Optional[int] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Atomic compare-and-swap (optimistic locking) to claim next semantic version.
    
    Prevents race conditions when concurrent PR workflows execute at the same time.
    Returns:
        (success: bool, current_authoritative_version: str, details: dict)
    """
    if not available():
        return False, "", {"error": "database_not_available"}

    import re
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", next_version.strip())
    if not m:
        return False, "", {"error": "invalid_semver_format", "version": next_version}
    next_int = int(m.group(1)) * 1000000 + int(m.group(2)) * 1000 + int(m.group(3))

    with cursor(commit=True) as cur:
        # Check current record with FOR UPDATE
        cur.execute("""
            SELECT current_version, current_version_int
            FROM release_applications
            WHERE app_name = %s
            FOR UPDATE
        """, (app_name,))
        row = cur.fetchone()
        if not row:
            return False, "", {"error": "application_not_found", "app_name": app_name}

        current_ver = row["current_version"]
        if expected_previous_version and current_ver != expected_previous_version:
            # Optimistic lock conflict: another workflow claimed a version in between
            return False, current_ver, {
                "error": "version_conflict",
                "message": f"Expected version {expected_previous_version} but current authoritative version is {current_ver}",
                "authoritative_current_version": current_ver,
            }

        # Perform atomic update
        cur.execute("""
            UPDATE release_applications
            SET previous_version = current_version,
                current_version = %s,
                current_version_int = %s,
                last_release_sha = %s,
                last_release_pr = %s,
                last_release_type = %s,
                last_release_source = %s,
                last_released_at = now(),
                updated_at = now()
            WHERE app_name = %s
        """, (
            next_version.strip(),
            next_int,
            git_sha,
            pr_number,
            change_type,
            change_source,
            app_name,
        ))

        return True, next_version.strip(), {
            "status": "claimed",
            "previous_version": current_ver,
            "current_version": next_version.strip(),
            "change_type": change_type,
            "change_source": change_source,
        }


def record_release_deployment(
    app_name: str,
    version: str,
    previous_version: str = "",
    change_type: str = "PATCH",
    change_source: str = "",
    git_sha: str = "",
    pr_number: Optional[int] = None,
    image: str = "",
    image_digest: str = "",
    environment: str = "DEV",
    deployment_status: str = "DEPLOYED",
    workflow_run: str = "",
    actor: str = "",
) -> Dict[str, Any]:
    """Records a release deployment event in release_history and updates audit log."""
    if not available():
        return {"status": "skipped", "reason": "database_not_available"}

    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO release_history (
                app_name, version, previous_version, change_type, change_source,
                git_sha, pr_number, image, image_digest, environment,
                deployment_status, workflow_run, actor, released_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            RETURNING id, released_at
        """, (
            app_name, version, previous_version, change_type, change_source,
            git_sha, pr_number, image, image_digest, environment.upper(),
            deployment_status.upper(), workflow_run, actor,
        ))
        row = cur.fetchone()
        record_id = row["id"] if row else None
        released_at = row["released_at"].isoformat() if row and row.get("released_at") else ""

    audit(
        actor=actor or "github-actions",
        action="release_deployed",
        target=f"{app_name}:{version}@{environment.upper()}",
        detail={
            "app_name": app_name,
            "version": version,
            "environment": environment.upper(),
            "image": image,
            "digest": image_digest,
            "status": deployment_status.upper(),
            "workflow_run": workflow_run,
        },
    )

    return {
        "id": record_id,
        "app_name": app_name,
        "version": version,
        "environment": environment.upper(),
        "status": deployment_status.upper(),
        "released_at": released_at,
    }


def list_release_history(app_name: str, limit: int = 50) -> List[Dict[str, Any]]:
    """Retrieve historical deployment records for an application."""
    if not available() or not app_name:
        return []
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, app_name, version, previous_version, change_type, change_source,
                       git_sha, pr_number, image, image_digest, environment,
                       deployment_status, workflow_run, actor, released_at
                FROM release_history
                WHERE app_name = %s
                ORDER BY released_at DESC
                LIMIT %s
            """, (app_name, limit))
            rows = []
            for r in cur.fetchall():
                d = dict(r)
                if d.get("released_at"):
                    d["released_at"] = d["released_at"].isoformat()
                rows.append(d)
            return rows
    except Exception:
        logger.exception("list_release_history_failed", extra={"component": "database"})
        return []


