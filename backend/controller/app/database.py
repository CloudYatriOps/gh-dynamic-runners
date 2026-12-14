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
from typing import Dict, List, Optional, Tuple

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app import secrets_store
from app.platform_config import logger, settings

_pool: Optional[ConnectionPool] = None
_pool_lock = threading.Lock()

# Forward-only. Append; never edit a shipped statement. Every statement must be
# safe to re-run (IF NOT EXISTS), because a partially-applied version re-runs.
_RELEASE_CONTROL_PLANE_DDL = """
    CREATE TABLE IF NOT EXISTS release_versions (
        id               BIGSERIAL PRIMARY KEY,
        app_name         TEXT NOT NULL,
        version          TEXT NOT NULL,
        major            INTEGER NOT NULL,
        minor            INTEGER NOT NULL,
        patch            INTEGER NOT NULL,
        change_type      TEXT NOT NULL,
        commit_sha       TEXT NOT NULL,
        source_repo      TEXT NOT NULL,
        deploy_repo      TEXT NOT NULL,
        pr_number        INTEGER,
        pr_title         TEXT,
        author           TEXT,
        release_summary  TEXT,
        image            TEXT,
        image_digest     TEXT,
        previous_version TEXT,
        classification_source TEXT DEFAULT 'conventional_commit',
        created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (app_name, version)
    );
    CREATE INDEX IF NOT EXISTS release_versions_app_idx ON release_versions (app_name, created_at DESC);
    CREATE INDEX IF NOT EXISTS release_versions_commit_idx ON release_versions (commit_sha);

    CREATE TABLE IF NOT EXISTS release_deployments (
        id               BIGSERIAL PRIMARY KEY,
        deployment_id    TEXT UNIQUE NOT NULL,
        app_name         TEXT NOT NULL,
        version          TEXT NOT NULL,
        environment      TEXT NOT NULL,
        customer         TEXT,
        status           TEXT NOT NULL,
        current_step     TEXT,
        elapsed_seconds  INTEGER DEFAULT 0,
        commit_sha       TEXT NOT NULL,
        image            TEXT,
        image_digest     TEXT,
        initiated_by     TEXT NOT NULL,
        action_type      TEXT NOT NULL DEFAULT 'deploy',
        workflow_run_id  BIGINT,
        workflow_url     TEXT,
        steps            JSONB NOT NULL DEFAULT '[]'::jsonb,
        logs             TEXT,
        started_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        completed_at     TIMESTAMPTZ,
        error_message    TEXT
    );
    CREATE INDEX IF NOT EXISTS release_deployments_app_idx ON release_deployments (app_name, started_at DESC);
    CREATE INDEX IF NOT EXISTS release_deployments_status_idx ON release_deployments (status);
    """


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
        runner_group         TEXT NOT NULL DEFAULT 'Default',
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
    (5, "runner profile active flag for dynamic enablement", """
    ALTER TABLE runner_profiles ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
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
    WHERE name = 'base';

    INSERT INTO credential_configs (name, source, target, mode, env, is_active, updated_at)
    VALUES
        ('oci', '${HOST_HOME}/.oci', '/home/runner/.oci', 'ro', '{"OCI_CONFIG_FILE": "/home/runner/.oci/config"}'::jsonb, TRUE, now()),
        ('aws', '${HOST_HOME}/.aws', '/home/runner/.aws', 'ro', '{"AWS_SHARED_CREDENTIALS_FILE": "/home/runner/.aws/credentials", "AWS_CONFIG_FILE": "/home/runner/.aws/config"}'::jsonb, TRUE, now()),
        ('azure', '${HOST_HOME}/.azure', '/home/runner/.azure', 'rw', '{"AZURE_CONFIG_DIR": "/home/runner/.azure"}'::jsonb, TRUE, now()),
        ('kube', '${HOST_HOME}/.kube', '/home/runner/.kube', 'ro', '{"KUBECONFIG": "/home/runner/.kube/config"}'::jsonb, TRUE, now()),
        ('docker', '${HOST_HOME}/.docker', '/home/runner/.docker', 'rw', '{}'::jsonb, TRUE, now()),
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

    """),
    (14, "semantic versions, release control plane, and deployment history", _RELEASE_CONTROL_PLANE_DDL),
    (15, "set docker credential mount mode to rw to allow docker login and credential saving", """
    UPDATE credential_configs
    SET mode = 'rw', updated_at = now()
    WHERE name = 'docker';
    """),
    (16, "multi-tenant customer overlays per environment in release applications", """
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS environment_customers JSONB NOT NULL DEFAULT '{}'::jsonb;
    """),
    (17, "per-service release artifacts for multi-service releases", """
    CREATE TABLE IF NOT EXISTS release_artifacts (
        id           BIGSERIAL PRIMARY KEY,
        app_name     TEXT NOT NULL,
        version      TEXT NOT NULL,
        service      TEXT NOT NULL,
        image        TEXT NOT NULL,
        image_digest TEXT NOT NULL,
        created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (app_name, version, service)
    );
    CREATE INDEX IF NOT EXISTS release_artifacts_version_idx ON release_artifacts (app_name, version);
    """),
    (18, "per-application deploy workflow dispatch config; remove fabricated overlay and namespace defaults", """
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS deploy_workflow TEXT NOT NULL DEFAULT '';
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS deploy_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS deploy_inputs JSONB NOT NULL DEFAULT '{}'::jsonb;
    ALTER TABLE release_applications ALTER COLUMN environment_customers SET DEFAULT '{}'::jsonb;
    ALTER TABLE release_applications ALTER COLUMN k8s_namespace SET DEFAULT '';
    """),
    (19, "reserved", "SELECT 1;"),
    (20, "record the source ref a release version was built from", """
    ALTER TABLE IF EXISTS release_versions ADD COLUMN IF NOT EXISTS source_ref TEXT NOT NULL DEFAULT '';
    """),
    (21, "create the release control plane where an earlier revision of migration 14 was applied, carry the registered version forward", _RELEASE_CONTROL_PLANE_DDL + """
    ALTER TABLE release_versions ADD COLUMN IF NOT EXISTS source_ref TEXT NOT NULL DEFAULT '';

    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'release_applications' AND column_name = 'current_version'
        ) THEN
            EXECUTE $q$
                INSERT INTO release_versions (
                    app_name, version, major, minor, patch, change_type, commit_sha,
                    source_repo, deploy_repo, previous_version, release_summary, classification_source
                )
                SELECT a.app_name, a.current_version,
                       split_part(a.current_version, '.', 1)::int,
                       split_part(a.current_version, '.', 2)::int,
                       split_part(a.current_version, '.', 3)::int,
                       'BASELINE', COALESCE(a.last_release_sha, ''), a.source_repo, a.deploy_repo,
                       a.previous_version, 'Carried forward from the previous version registry', 'migrated'
                FROM release_applications a
                WHERE a.current_version ~ '^[0-9]+[.][0-9]+[.][0-9]+$'
                  AND NOT EXISTS (SELECT 1 FROM release_versions v WHERE v.app_name = a.app_name)
            $q$;
        END IF;
    END $$;
    """),
    (22, "per-profile opt-in for host Docker access and the controller GitHub token; existing profiles keep the access they had", """
    ALTER TABLE runner_profiles ADD COLUMN IF NOT EXISTS docker_socket BOOLEAN NOT NULL DEFAULT FALSE;
    ALTER TABLE runner_profiles ADD COLUMN IF NOT EXISTS app_token BOOLEAN NOT NULL DEFAULT FALSE;
    UPDATE runner_profiles SET docker_socket = TRUE, app_token = TRUE;
    """),
    (23, "store only the SHA-256 of session tokens; record failed sign-ins for rate limiting", """
    UPDATE ui_sessions SET session_token = encode(sha256(convert_to(session_token, 'UTF8')), 'hex');
    CREATE TABLE IF NOT EXISTS login_attempts (
        id           BIGSERIAL PRIMARY KEY,
        identifier   TEXT NOT NULL,
        ip           TEXT NOT NULL,
        attempted_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS login_attempts_identifier_idx ON login_attempts (identifier, attempted_at);
    CREATE INDEX IF NOT EXISTS login_attempts_ip_idx ON login_attempts (ip, attempted_at);
    """),
    (24, "record the runner exit code on executions", """
    ALTER TABLE executions ADD COLUMN IF NOT EXISTS exit_code INTEGER;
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
        conn.row_factory = dict_row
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
            done = {row["version"] for row in cur.fetchall()}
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


def encrypt_stored_credentials() -> Dict[str, int]:
    result = {"encrypted": 0, "plaintext_remaining": 0}
    if not available():
        return result
    with cursor() as cur:
        cur.execute("SELECT name, content FROM credential_configs WHERE content IS NOT NULL AND content <> '' AND content NOT LIKE 'enc:v1:%%'")
        legacy = list(cur.fetchall())
    if not legacy:
        return result
    if not secrets_store.configured():
        result["plaintext_remaining"] = len(legacy)
        logger.warning("credential_content_unencrypted", extra={"component": "database", "count": len(legacy)})
        return result
    for row in legacy:
        sealed = secrets_store.encrypt(secrets_store.CREDENTIAL_CONTENT, row["name"], row["content"])
        with cursor(commit=True) as cur:
            cur.execute("UPDATE credential_configs SET content = %s WHERE name = %s AND content = %s", (sealed, row["name"], row["content"]))
        result["encrypted"] += 1
    return result


def seed_initial_admin() -> bool:
    password = os.getenv("INITIAL_ADMIN_PASSWORD", "")
    if not available() or has_admin_users() or not password:
        return False
    if len(password) < 12:
        logger.error("initial_admin_password_too_short", extra={"component": "database"})
        return False
    username = os.getenv("INITIAL_ADMIN_USERNAME", "admin").strip() or "admin"
    email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip().lower() or f"{username}@localhost"
    upsert_user(username=username, password=password, email=email, role="admin", is_active=True, force_reset=True, expires_in_seconds=7 * 86400)
    audit("system", "initial_admin_seeded", target=username, detail={"role": "admin", "force_reset": True})
    return True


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
        version = schema_version()
        expected = max(m[0] for m in MIGRATIONS)
        return {
            "configured": True, "connected": True, "schema_version": version,
            "expected_schema_version": expected, "migrated": version >= expected,
        }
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
        return True


def set_provisioning_paused(paused: bool, updated_by: str = "admin") -> None:
    if not available():
        raise RuntimeError("Database not available")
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


def get_platform_setting(key: str, default=None):
    if not available():
        return default
    try:
        with cursor() as cur:
            cur.execute("SELECT value FROM platform_settings WHERE key = %s", (key,))
            row = cur.fetchone()
            return row["value"] if row else default
    except Exception:
        logger.exception("get_platform_setting_failed", extra={"component": "database", "key": key})
        return default


def set_platform_setting(key: str, value, updated_by: str = "admin") -> None:
    if not available():
        raise RuntimeError("Database not available")
    with cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO platform_settings (key, value, updated_by, updated_at)
            VALUES (%s, %s::jsonb, %s, now())
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_by = EXCLUDED.updated_by,
                updated_at = EXCLUDED.updated_at
            """,
            (key, json.dumps(value), updated_by),
        )


def _encrypt_setting_secret(key: str, plaintext: str) -> str:
    if not plaintext:
        return ""
    if secrets_store.configured():
        return secrets_store.encrypt("platform-setting", key, plaintext)
    return plaintext


def _decrypt_setting_secret(key: str, stored: str) -> str:
    if not stored:
        return ""
    if secrets_store.is_encrypted(stored):
        return secrets_store.decrypt("platform-setting", key, stored)
    return stored


def get_email_settings(include_secret: bool = False) -> Dict:
    raw = get_platform_setting("email_settings", {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    stored_pw = str(raw.get("smtp_password") or "")
    stored_csec = str(raw.get("client_secret") or "")
    mode = str(raw.get("mode") or ("smtp" if raw.get("smtp_host") else "graph")).lower()
    if mode not in ("graph", "smtp"):
        mode = "graph"
    out = {
        "enabled": bool(raw.get("enabled", False)),
        "mode": mode,
        "tenant_id": str(raw.get("tenant_id") or ""),
        "client_id": str(raw.get("client_id") or ""),
        "from_email": str(raw.get("from_email") or raw.get("smtp_from") or ""),
        "from_name": str(raw.get("from_name") or ""),
        "has_client_secret": bool(stored_csec),
        "smtp_host": str(raw.get("smtp_host") or ""),
        "smtp_port": int(raw.get("smtp_port") or 587),
        "smtp_username": str(raw.get("smtp_username") or ""),
        "smtp_from": str(raw.get("smtp_from") or ""),
        "smtp_use_tls": bool(raw.get("smtp_use_tls", True)),
        "notify_on_runner_failure": bool(raw.get("notify_on_runner_failure", True)),
        "notify_on_release": bool(raw.get("notify_on_release", True)),
        "notification_recipients": list(raw.get("notification_recipients") or []),
        "has_smtp_password": bool(stored_pw),
    }
    if include_secret:
        try:
            out["smtp_password"] = _decrypt_setting_secret("email_settings.smtp_password", stored_pw)
        except Exception:
            out["smtp_password"] = ""
        try:
            out["client_secret"] = _decrypt_setting_secret("email_settings.client_secret", stored_csec)
        except Exception:
            out["client_secret"] = ""
    return out


def set_email_settings(payload: Dict, updated_by: str = "admin") -> Dict:
    existing = get_platform_setting("email_settings", {}) or {}
    if not isinstance(existing, dict):
        existing = {}
    new_pw = payload.get("smtp_password")
    if payload.get("clear_smtp_password"):
        enc_pw = ""
    elif isinstance(new_pw, str) and new_pw.strip():
        enc_pw = _encrypt_setting_secret("email_settings.smtp_password", new_pw.strip())
    else:
        enc_pw = str(existing.get("smtp_password") or "")

    new_csec = payload.get("client_secret")
    if payload.get("clear_client_secret"):
        enc_csec = ""
    elif isinstance(new_csec, str) and new_csec.strip():
        enc_csec = _encrypt_setting_secret("email_settings.client_secret", new_csec.strip())
    else:
        enc_csec = str(existing.get("client_secret") or "")

    recipients_raw = payload.get("notification_recipients", [])
    if isinstance(recipients_raw, str):
        recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
    elif isinstance(recipients_raw, list):
        recipients = [str(r).strip() for r in recipients_raw if str(r).strip()]
    else:
        recipients = []

    mode = str(payload.get("mode") or ("smtp" if payload.get("smtp_host") else "graph")).strip().lower()
    if mode not in ("graph", "smtp"):
        mode = "graph"

    data = {
        "enabled": bool(payload.get("enabled", False)),
        "mode": mode,
        "tenant_id": str(payload.get("tenant_id") or "").strip(),
        "client_id": str(payload.get("client_id") or "").strip(),
        "client_secret": enc_csec,
        "from_email": str(payload.get("from_email") or payload.get("smtp_from") or "").strip(),
        "from_name": str(payload.get("from_name") or "").strip(),
        "smtp_host": str(payload.get("smtp_host") or "").strip(),
        "smtp_port": int(payload.get("smtp_port") or 587),
        "smtp_username": str(payload.get("smtp_username") or "").strip(),
        "smtp_password": enc_pw,
        "smtp_from": str(payload.get("smtp_from") or payload.get("from_email") or "").strip(),
        "smtp_use_tls": bool(payload.get("smtp_use_tls", True)),
        "notify_on_runner_failure": bool(payload.get("notify_on_runner_failure", True)),
        "notify_on_release": bool(payload.get("notify_on_release", True)),
        "notification_recipients": recipients,
    }
    set_platform_setting("email_settings", data, updated_by=updated_by)
    return get_email_settings(include_secret=False)


def get_sso_settings(include_secret: bool = False) -> Dict:
    raw = get_platform_setting("sso_settings", {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    stored_secret = str(raw.get("client_secret") or "")
    tenant_id = str(raw.get("tenant_id") or "")
    issuer_url = str(raw.get("issuer_url") or "")
    if tenant_id and not issuer_url:
        issuer_url = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
    out = {
        "enabled": bool(raw.get("enabled", False)),
        "provider_name": str(raw.get("provider_name") or "Microsoft Entra ID"),
        "tenant_id": tenant_id,
        "issuer_url": issuer_url,
        "client_id": str(raw.get("client_id") or ""),
        "redirect_uri": str(raw.get("redirect_uri") or ""),
        "scopes": str(raw.get("scopes") or "openid email profile"),
        "default_role": str(raw.get("default_role") or "viewer"),
        "group_role_map": dict(raw.get("group_role_map") or {}),
        "auto_create_users": bool(raw.get("auto_create_users", True)),
        "has_client_secret": bool(stored_secret),
    }
    if include_secret:
        try:
            out["client_secret"] = _decrypt_setting_secret("sso_settings.client_secret", stored_secret)
        except Exception:
            out["client_secret"] = ""
    return out


def set_sso_settings(payload: Dict, updated_by: str = "admin") -> Dict:
    existing = get_platform_setting("sso_settings", {}) or {}
    if not isinstance(existing, dict):
        existing = {}
    new_secret = payload.get("client_secret")
    if payload.get("clear_client_secret"):
        enc_secret = ""
    elif isinstance(new_secret, str) and new_secret.strip():
        enc_secret = _encrypt_setting_secret("sso_settings.client_secret", new_secret.strip())
    else:
        enc_secret = str(existing.get("client_secret") or "")

    role = str(payload.get("default_role") or "viewer").strip().lower()
    if role not in ("viewer", "operator", "admin"):
        role = "viewer"

    tenant_id = str(payload.get("tenant_id") or "").strip()
    issuer_url = str(payload.get("issuer_url") or "").strip().rstrip("/")
    if tenant_id and not issuer_url:
        issuer_url = f"https://login.microsoftonline.com/{tenant_id}/v2.0"

    raw_map = payload.get("group_role_map") or {}
    group_role_map: Dict[str, str] = {}
    if isinstance(raw_map, dict):
        for gid, rname in raw_map.items():
            gkey = str(gid).strip()
            rval = str(rname).strip().lower()
            if rval == "viewer":
                rval = "read"
            if gkey and rval in ("admin", "audit", "read"):
                group_role_map[gkey] = rval

    data = {
        "enabled": bool(payload.get("enabled", False)),
        "provider_name": str(payload.get("provider_name") or "Microsoft Entra ID").strip() or "Microsoft Entra ID",
        "tenant_id": tenant_id,
        "issuer_url": issuer_url,
        "client_id": str(payload.get("client_id") or "").strip(),
        "client_secret": enc_secret,
        "redirect_uri": str(payload.get("redirect_uri") or "").strip(),
        "scopes": str(payload.get("scopes") or "openid email profile").strip() or "openid email profile",
        "default_role": role,
        "group_role_map": group_role_map,
        "auto_create_users": bool(payload.get("auto_create_users", True)),
    }
    set_platform_setting("sso_settings", data, updated_by=updated_by)
    return get_sso_settings(include_secret=False)


def get_retention_settings() -> Dict:
    raw = get_platform_setting("retention_settings", {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", True)),
        "retention_hours": max(1, int(raw.get("retention_hours") or 24)),
        "last_sweep_at": raw.get("last_sweep_at"),
        "last_sweep_deleted": raw.get("last_sweep_deleted") or {},
    }


def set_retention_settings(payload: Dict, updated_by: str = "admin") -> Dict:
    existing = get_retention_settings()
    hours = max(1, min(8760, int(payload.get("retention_hours") or existing.get("retention_hours") or 24)))
    data = {
        "enabled": bool(payload.get("enabled", existing.get("enabled", True))),
        "retention_hours": hours,
        "last_sweep_at": existing.get("last_sweep_at"),
        "last_sweep_deleted": existing.get("last_sweep_deleted") or {},
    }
    set_platform_setting("retention_settings", data, updated_by=updated_by)
    return get_retention_settings()


def purge_old_data(retention_hours: Optional[int] = None) -> Dict[str, int]:
    """Delete operational database records older than retention_hours (default 24h)."""
    if not available():
        return {}
    cfg = get_retention_settings()
    hours = max(1, int(retention_hours or cfg.get("retention_hours") or 24))
    deleted: Dict[str, int] = {}
    with cursor(commit=True) as cur:
        queries = [
            ("executions", "DELETE FROM executions WHERE created_at < now() - (%s * interval '1 hour') AND state NOT IN ('starting', 'running', 'provisioning')"),
            ("webhook_deliveries", "DELETE FROM webhook_deliveries WHERE received_at < now() - (%s * interval '1 hour')"),
            ("audit_events", "DELETE FROM audit_events WHERE created_at < now() - (%s * interval '1 hour')"),
            ("cleanup_runs", "DELETE FROM cleanup_runs WHERE started_at < now() - (%s * interval '1 hour')"),
            ("login_attempts", "DELETE FROM login_attempts WHERE attempted_at < now() - (%s * interval '1 hour')"),
            ("ui_sessions", "DELETE FROM ui_sessions WHERE expires_at < now()"),
            ("password_reset_tokens", "DELETE FROM password_reset_tokens WHERE expires_at < now()"),
        ]
        for table_name, sql in queries:
            if "%s" in sql:
                cur.execute(sql, (hours,))
            else:
                cur.execute(sql)
            deleted[table_name] = cur.rowcount or 0

    cfg["last_sweep_at"] = datetime.now(timezone.utc).isoformat()
    cfg["last_sweep_deleted"] = deleted
    set_platform_setting("retention_settings", cfg, updated_by="system")
    return deleted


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


def list_executions(limit: int = 100, state: Optional[str] = None, since_hours: Optional[int] = None) -> List[Dict]:
    if not available():
        return []
    sql = "SELECT * FROM executions"
    where_clauses = []
    params: list = []
    if state:
        where_clauses.append("state = %s")
        params.append(state)
    if since_hours is not None and since_hours > 0:
        where_clauses.append("created_at >= now() - make_interval(hours => %s)")
        params.append(since_hours)
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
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


def state_counts(since_hours: Optional[int] = None) -> Dict[str, int]:
    if not available():
        return {}
    sql = "SELECT state, COUNT(*) AS n FROM executions"
    params: list = []
    if since_hours is not None and since_hours > 0:
        sql += " WHERE created_at >= now() - make_interval(hours => %s)"
        params.append(since_hours)
    sql += " GROUP BY state"
    with cursor() as cur:
        cur.execute(sql, tuple(params))
        return {row["state"]: int(row["n"]) for row in cur.fetchall()}


def get_analytics_summary(hours: int = 24, rate_per_minute: float = 0.008) -> Dict:
    """Compute FinOps & execution efficiency metrics over the given lookback window."""
    hours = max(1, min(int(hours or 24), 720))
    rate = max(0.0, float(rate_per_minute or 0.008))
    empty = {
        "hours": hours,
        "rate_per_minute_usd": rate,
        "total_executions": 0,
        "completed_executions": 0,
        "failed_executions": 0,
        "success_rate_pct": 0.0,
        "total_minutes": 0.0,
        "estimated_hosted_cost_usd": 0.0,
        "avg_queue_wait_seconds": 0.0,
        "p95_queue_wait_seconds": 0.0,
        "by_repository": [],
        "by_profile": [],
    }
    if not available():
        return empty
    with cursor() as cur:
        cur.execute(
            "SELECT repository, profile, state, duration_seconds, queued_at, started_at "
            "FROM executions WHERE created_at >= now() - make_interval(hours => %s)",
            (hours,),
        )
        rows = list(cur.fetchall())

    if not rows:
        return empty

    total = len(rows)
    completed = sum(1 for r in rows if r.get("state") == "completed")
    failed = sum(1 for r in rows if r.get("state") == "failed")
    finished = completed + failed
    total_sec = sum(float(r.get("duration_seconds") or 0) for r in rows)
    wait_secs = []
    by_repo: Dict[str, Dict] = {}
    by_prof: Dict[str, Dict] = {}

    for r in rows:
        qa, sa = r.get("queued_at"), r.get("started_at")
        if qa and sa and hasattr(qa, "timestamp") and hasattr(sa, "timestamp"):
            diff = (sa - qa).total_seconds()
            if 0 <= diff <= 3600:
                wait_secs.append(diff)
        dur_min = float(r.get("duration_seconds") or 0) / 60.0
        repo_name = r.get("repository") or "unknown"
        prof_name = r.get("profile") or "default"
        for bucket, key in ((by_repo, repo_name), (by_prof, prof_name)):
            entry = bucket.setdefault(key, {"name": key, "executions": 0, "minutes": 0.0})
            entry["executions"] += 1
            entry["minutes"] += dur_min

    wait_secs.sort()
    avg_wait = round(sum(wait_secs) / len(wait_secs), 1) if wait_secs else 0.0
    p95_wait = round(wait_secs[min(len(wait_secs) - 1, int(0.95 * len(wait_secs)))], 1) if wait_secs else 0.0
    total_min = round(total_sec / 60.0, 1)

    def _finalize(bucket: Dict[str, Dict]) -> List[Dict]:
        items = []
        for v in bucket.values():
            mins = round(v["minutes"], 1)
            items.append({
                "name": v["name"],
                "executions": v["executions"],
                "minutes": mins,
                "estimated_cost_usd": round(mins * rate, 2),
            })
        items.sort(key=lambda x: (-x["minutes"], -x["executions"]))
        return items[:10]

    return {
        "hours": hours,
        "rate_per_minute_usd": rate,
        "total_executions": total,
        "completed_executions": completed,
        "failed_executions": failed,
        "success_rate_pct": round((completed / finished) * 100.0, 1) if finished else 100.0,
        "total_minutes": total_min,
        "estimated_hosted_cost_usd": round(total_min * rate, 2),
        "avg_queue_wait_seconds": avg_wait,
        "p95_queue_wait_seconds": p95_wait,
        "by_repository": _finalize(by_repo),
        "by_profile": _finalize(by_prof),
    }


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
            cur.execute("SELECT COUNT(*) AS c FROM ui_users WHERE role = 'admin'")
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
        cur.execute("DELETE FROM ui_sessions WHERE LOWER(username) = LOWER(%s)", (username,))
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
        return False, None, "invalid_credentials"

    if not user.get("is_active", True):
        return False, user, "account_inactive"

    if not verify_password(password, user["password_hash"]):
        return False, None, "invalid_credentials"

    expires_at = user.get("password_expires_at")
    if user.get("force_reset") and expires_at and datetime.now(timezone.utc) > expires_at:
        return False, user, "password_expired"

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
                (hash_token(token), username, ttl_seconds),
            )
            row = cur.fetchone()
            return {**dict(row), "session_token": token} if row else {"session_token": token, "username": username}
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
                (hash_token(session_token),),
            )
            row = cur.fetchone()
            if not row:
                return None
            now = datetime.now(timezone.utc)
            if row["expires_at"] <= now:
                cur.execute("DELETE FROM ui_sessions WHERE session_token = %s", (hash_token(session_token),))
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
            cur.execute("DELETE FROM ui_sessions WHERE session_token = %s", (hash_token(session_token),))
    except Exception:
        logger.exception("session_delete_failed", extra={"component": "database"})


def delete_sessions_for_user(username: str, except_token: str = "") -> int:
    """Invalidates all active sessions for a given user, optionally keeping the caller's own."""
    if not available() or not username:
        return 0
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "DELETE FROM ui_sessions WHERE LOWER(username) = LOWER(%s) AND session_token <> %s",
                (username, hash_token(except_token) if except_token else ""),
            )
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
            removed = cur.rowcount or 0
            cur.execute("DELETE FROM login_attempts WHERE attempted_at < now() - interval '1 day'")
            return removed
    except Exception:
        return 0


LOGIN_WINDOW_SECONDS = 900
LOGIN_PAIR_LIMIT = 5
LOGIN_IDENTIFIER_LIMIT = 25
LOGIN_IP_LIMIT = 30


def login_retry_after(identifier: str, ip: str) -> int:
    if not available():
        return 0
    identifier = (identifier or "").strip().lower()[:200]
    ip = (ip or "unknown")[:64]
    try:
        with cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE identifier = %(i)s AND ip = %(p)s) AS pair_count,
                    COUNT(*) FILTER (WHERE identifier = %(i)s) AS identifier_count,
                    COUNT(*) FILTER (WHERE ip = %(p)s) AS ip_count,
                    COALESCE(EXTRACT(EPOCH FROM (MIN(attempted_at) FILTER (WHERE identifier = %(i)s AND ip = %(p)s) + make_interval(secs => %(w)s) - now())), 0) AS pair_wait,
                    COALESCE(EXTRACT(EPOCH FROM (MIN(attempted_at) FILTER (WHERE identifier = %(i)s) + make_interval(secs => %(w)s) - now())), 0) AS identifier_wait,
                    COALESCE(EXTRACT(EPOCH FROM (MIN(attempted_at) FILTER (WHERE ip = %(p)s) + make_interval(secs => %(w)s) - now())), 0) AS ip_wait
                FROM login_attempts
                WHERE attempted_at > now() - make_interval(secs => %(w)s) AND (identifier = %(i)s OR ip = %(p)s)
                """,
                {"i": identifier, "p": ip, "w": LOGIN_WINDOW_SECONDS},
            )
            row = cur.fetchone() or {}
    except Exception:
        logger.exception("login_throttle_read_failed", extra={"component": "database"})
        return 0
    waits = []
    if row.get("pair_count", 0) >= LOGIN_PAIR_LIMIT:
        waits.append(row["pair_wait"])
    if row.get("identifier_count", 0) >= LOGIN_IDENTIFIER_LIMIT:
        waits.append(row["identifier_wait"])
    if row.get("ip_count", 0) >= LOGIN_IP_LIMIT:
        waits.append(row["ip_wait"])
    return max(1, int(max(waits))) if waits else 0


def record_login_failure(identifier: str, ip: str) -> None:
    if not available():
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO login_attempts (identifier, ip) VALUES (%s, %s)",
                ((identifier or "").strip().lower()[:200], (ip or "unknown")[:64]),
            )
    except Exception:
        logger.exception("login_failure_record_failed", extra={"component": "database"})


def clear_login_failures(identifier: str, ip: str) -> None:
    if not available():
        return
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "DELETE FROM login_attempts WHERE identifier = %s AND ip = %s",
                ((identifier or "").strip().lower()[:200], (ip or "unknown")[:64]),
            )
    except Exception:
        logger.exception("login_failure_clear_failed", extra={"component": "database"})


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
            row = cur.fetchone()
    except Exception:
        logger.exception("credential_config_read_failed", extra={"component": "database"})
        return None
    if row and include_secret and row.get("content"):
        row = dict(row)
        row["content"] = secrets_store.decrypt(secrets_store.CREDENTIAL_CONTENT, name, row["content"])
    return row


def upsert_credential_config(name: str, source: str, target: str, mode: str = "ro",
                             env: Optional[Dict] = None, is_active: bool = True,
                             content: Optional[str] = None, file_name: Optional[str] = None,
                             file_type: Optional[str] = None, keep_content: bool = False) -> None:
    if not available():
        return
    if content:
        content = secrets_store.encrypt(secrets_store.CREDENTIAL_CONTENT, name, content)
    with cursor(commit=True) as cur:
        if content is None and keep_content:
            cur.execute(
                """
                UPDATE credential_configs
                SET target = %s, mode = %s, env = %s, is_active = %s, updated_at = now()
                WHERE name = %s
                """,
                (target, mode, json.dumps(env or {}), is_active, name),
            )
        elif content is not None:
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


def sync_default_runner_image(runner_image: str) -> int:
    """Keep platform-managed runner profiles aligned with the deployed RUNNER_IMAGE."""
    target = (runner_image or "").strip()
    if not available() or not target:
        return 0
    prefix = target.split("@", 1)[0].split(":", 1)[0]
    try:
        with cursor(commit=True) as cur:
            cur.execute(
                "UPDATE runner_profiles SET image = %s, updated_at = now() "
                "WHERE image <> %s AND (image IS NULL OR image = '' OR image LIKE %s OR image LIKE 'ghcr.io/%%/gh-runner-base%%')",
                (target, target, f"{prefix}%"),
            )
            return int(cur.rowcount or 0)
    except Exception:
        logger.exception("runner_profile_image_sync_failed", extra={"component": "database"})
        return 0


def list_runner_profiles() -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            cur.execute("SELECT name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, docker_socket, app_token, created_at, updated_at FROM runner_profiles ORDER BY name")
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
            cur.execute("SELECT name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, docker_socket, app_token, created_at, updated_at FROM runner_profiles WHERE name = %s", (name,))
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
                          is_active: bool = True,
                          docker_socket: bool = False,
                          app_token: bool = False) -> None:
    if not available():
        return
    with cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO runner_profiles (name, runner_group, runner_tags, image, cpu_limit, memory_limit, pids_limit, required_credentials, optional_credentials, env, is_active, docker_socket, app_token, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (name) DO UPDATE SET
                docker_socket = EXCLUDED.docker_socket,
                app_token = EXCLUDED.app_token,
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
                bool(docker_socket),
                bool(app_token),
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


def _release_app_row(r) -> Dict:
    row = dict(r)
    for key, empty in (("environments", []), ("environment_customers", {}), ("deploy_inputs", {})):
        value = row.get(key)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except Exception:
                value = empty
        row[key] = value or empty
    row["is_active"] = bool(row.get("is_active", True))
    return row


def list_release_applications(active_only: bool = False) -> List[Dict]:
    if not available():
        return []
    try:
        with cursor() as cur:
            query = """
                SELECT id, app_name, display_name, source_repo, deploy_repo,
                       environments, environment_customers, k8s_namespace, credential_name, gitops_file_pattern,
                       deploy_workflow, deploy_ref, deploy_inputs,
                       is_active, created_at, updated_at
                FROM release_applications
            """
            if active_only:
                query += " WHERE is_active = true"
            query += " ORDER BY id ASC"
            cur.execute(query)
            rows = [_release_app_row(r) for r in cur.fetchall()]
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
                       environments, environment_customers, k8s_namespace, credential_name, gitops_file_pattern,
                       deploy_workflow, deploy_ref, deploy_inputs,
                       is_active, created_at, updated_at
                FROM release_applications
                WHERE app_name = %s
            """, (app_name,))
            r = cur.fetchone()
            if not r:
                return None
            return _release_app_row(r)
    except Exception:
        logger.exception("get_release_application_failed", extra={"component": "database"})
        return None


def upsert_release_application(
    app_name: str,
    source_repo: str,
    deploy_repo: str,
    environments: Optional[List[str]] = None,
    display_name: str = "",
    k8s_namespace: str = "",
    credential_name: str = "kube",
    gitops_file_pattern: str = "_env/{env}.yaml",
    is_active: bool = True,
    environment_customers: Optional[Dict[str, List[str]]] = None,
    deploy_workflow: str = "",
    deploy_ref: str = "",
    deploy_inputs: Optional[Dict[str, str]] = None,
) -> None:
    if not available() or not app_name:
        return
    envs = environments or []
    env_custs = environment_customers or {}
    with cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO release_applications (
                app_name, display_name, source_repo, deploy_repo,
                environments, environment_customers, k8s_namespace, credential_name, gitops_file_pattern,
                deploy_workflow, deploy_ref, deploy_inputs,
                is_active, updated_at
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s, %s::jsonb, %s, now())
            ON CONFLICT (app_name) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                source_repo = EXCLUDED.source_repo,
                deploy_repo = EXCLUDED.deploy_repo,
                environments = EXCLUDED.environments,
                environment_customers = EXCLUDED.environment_customers,
                k8s_namespace = EXCLUDED.k8s_namespace,
                credential_name = EXCLUDED.credential_name,
                gitops_file_pattern = EXCLUDED.gitops_file_pattern,
                deploy_workflow = EXCLUDED.deploy_workflow,
                deploy_ref = EXCLUDED.deploy_ref,
                deploy_inputs = EXCLUDED.deploy_inputs,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            """,
            (
                app_name, display_name or app_name, source_repo, deploy_repo,
                json.dumps(envs), json.dumps(env_custs), k8s_namespace, credential_name,
                gitops_file_pattern, deploy_workflow, deploy_ref, json.dumps(deploy_inputs or {}), is_active,
            ),
        )


def set_environment_customers(app_name: str, environment_customers: Dict[str, List[str]]) -> None:
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE release_applications SET environment_customers = %s::jsonb, updated_at = now() WHERE app_name = %s",
            (json.dumps(environment_customers), app_name),
        )


def delete_release_application(app_name: str) -> bool:
    if not available() or not app_name:
        return False
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM release_applications WHERE app_name = %s", (app_name,))
        return (cur.rowcount or 0) > 0


# --------------------------------------------------------------------------
# Authoritative Release Versions & Deployment Persistence
# --------------------------------------------------------------------------

def get_current_release_version(app_name: str) -> Optional[Dict]:
    """Fetch authoritative current (latest) release version for an application."""
    if not available() or not app_name:
        return None
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, app_name, version, major, minor, patch, change_type,
                       commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                       author, release_summary, image, image_digest, previous_version,
                       classification_source, source_ref, created_at
                FROM release_versions
                WHERE app_name = %s
                ORDER BY major DESC, minor DESC, patch DESC, id DESC
                LIMIT 1
            """, (app_name,))
            r = cur.fetchone()
            if not r:
                return None
            rec = dict(r)
            rec["artifacts"] = get_release_artifacts(app_name, rec["version"])
            return rec
    except Exception:
        logger.exception("get_current_release_version_failed", extra={"component": "database"})
        return None


def get_version_history(app_name: str, limit: int = 50) -> List[Dict]:
    """Fetch complete immutable version history for an application."""
    if not available() or not app_name:
        return []
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, app_name, version, major, minor, patch, change_type,
                       commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                       author, release_summary, image, image_digest, previous_version,
                       classification_source, source_ref, created_at
                FROM release_versions
                WHERE app_name = %s
                ORDER BY major DESC, minor DESC, patch DESC, id DESC
                LIMIT %s
            """, (app_name, limit))
            versions = [dict(r) for r in cur.fetchall()]
            for v in versions:
                v["artifacts"] = get_release_artifacts(app_name, v["version"])
            return versions
    except Exception:
        logger.exception("get_version_history_failed", extra={"component": "database"})
        return []


def get_version_by_name(app_name: str, version: str) -> Optional[Dict]:
    """Fetch a specific version record by version string."""
    if not available() or not app_name or not version:
        return None
    v = version.lstrip("v")
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, app_name, version, major, minor, patch, change_type,
                       commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                       author, release_summary, image, image_digest, previous_version,
                       classification_source, source_ref, created_at
                FROM release_versions
                WHERE app_name = %s AND (version = %s OR version = %s)
                LIMIT 1
            """, (app_name, v, f"v{v}"))
            r = cur.fetchone()
            if not r:
                return None
            rec = dict(r)
            rec["artifacts"] = get_release_artifacts(app_name, rec["version"])
            return rec
    except Exception:
        logger.exception("get_version_by_name_failed", extra={"component": "database"})
        return None


def get_release_artifacts(app_name: str, version: str) -> List[Dict]:
    """Fetch every per-service artifact (image + digest) recorded for one release version."""
    if not available() or not app_name or not version:
        return []
    v = version.lstrip("v")
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT service, image, image_digest, created_at, updated_at
                FROM release_artifacts
                WHERE app_name = %s AND version = %s
                ORDER BY service
            """, (app_name, v))
            return [dict(r) for r in cur.fetchall()]
    except Exception:
        logger.exception("get_release_artifacts_failed", extra={"component": "database"})
        return []


class VersionNotRegistered(Exception):
    pass


class VersionConflict(Exception):
    pass


def record_release_artifact(app_name: str, version: str, service: str, image: str, image_digest: str) -> Dict:
    """Link one service's immutable artifact to a registered release version. Never replaces a recorded digest."""
    if not available():
        raise RuntimeError("Database not available")
    v = version.lstrip("v")
    with cursor(commit=True) as cur:
        cur.execute("SELECT 1 FROM release_versions WHERE app_name = %s AND version = %s", (app_name, v))
        if not cur.fetchone():
            raise VersionNotRegistered(f"Version {v} is not registered for {app_name}.")
        cur.execute("""
            INSERT INTO release_artifacts (app_name, version, service, image, image_digest, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, now(), now())
            ON CONFLICT (app_name, version, service) DO NOTHING
        """, (app_name, v, service, image, image_digest))
        cur.execute("""
            SELECT service, image, image_digest, created_at, updated_at
            FROM release_artifacts
            WHERE app_name = %s AND version = %s AND service = %s
        """, (app_name, v, service))
        row = dict(cur.fetchone())
        if row["image_digest"] != image_digest:
            raise VersionConflict(
                f"The {service} artifact of {app_name} {v} is already registered with digest "
                f"{row['image_digest']} and cannot be replaced."
            )
        return row


def register_release_version(
    app_name: str,
    change_type: str,
    commit_sha: str,
    source_repo: str = "",
    deploy_repo: str = "",
    pr_number: Optional[int] = None,
    pr_title: str = "",
    author: str = "",
    release_summary: str = "",
    image: str = "",
    image_digest: str = "",
    explicit_version: Optional[str] = None,
    classification_source: str = "conventional_commit",
    source_ref: str = "",
) -> Dict:
    """Calculate and register the next authoritative semantic version or store explicit version."""
    if not available():
        raise RuntimeError("Database not available")

    # Clean change type
    c_type = change_type.upper().strip()
    if c_type not in ("MAJOR", "MINOR", "PATCH"):
        c_type = "PATCH"

    with cursor(commit=True) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"release:{app_name}",))
        cur.execute("""
            SELECT id, app_name, version, major, minor, patch, change_type,
                   commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                   author, release_summary, image, image_digest, previous_version,
                   classification_source, source_ref, created_at
            FROM release_versions
            WHERE app_name = %s
            ORDER BY major DESC, minor DESC, patch DESC, id DESC
            LIMIT 1
        """, (app_name,))
        current = cur.fetchone()
        if current:
            current = dict(current)

        prev_v_str = current.get("version") if current else "0.0.0"
        prev_major = current.get("major", 0) if current else 0
        prev_minor = current.get("minor", 0) if current else 0
        prev_patch = current.get("patch", 0) if current else 0

        if explicit_version:
            clean_v = explicit_version.lstrip("v")
            parts = clean_v.split(".")
            new_major = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else prev_major
            new_minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else prev_minor
            new_patch = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else prev_patch
            new_v_str = f"{new_major}.{new_minor}.{new_patch}"
            cur.execute(
                "SELECT commit_sha, image_digest FROM release_versions WHERE app_name = %s AND version = %s",
                (app_name, new_v_str),
            )
            existing = cur.fetchone()
            if existing:
                placeholders = ("", "latest")
                if commit_sha not in placeholders and existing["commit_sha"] not in placeholders and existing["commit_sha"] != commit_sha:
                    raise VersionConflict(
                        f"{app_name} {new_v_str} is already registered for commit {existing['commit_sha']} "
                        f"and cannot be re-registered for {commit_sha}."
                    )
                if image_digest and existing["image_digest"] and existing["image_digest"] != image_digest:
                    raise VersionConflict(
                        f"{app_name} {new_v_str} is already registered with digest {existing['image_digest']} "
                        f"and cannot be replaced."
                    )
        else:
            # Automatic semantic bump calculation
            if c_type == "MAJOR":
                new_major = prev_major + 1
                new_minor = 0
                new_patch = 0
            elif c_type == "MINOR":
                new_major = prev_major
                new_minor = prev_minor + 1
                new_patch = 0
            else: # PATCH
                new_major = prev_major
                new_minor = prev_minor
                new_patch = prev_patch + 1
            new_v_str = f"{new_major}.{new_minor}.{new_patch}"

        cur.execute("""
            INSERT INTO release_versions (
                app_name, version, major, minor, patch, change_type,
                commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                author, release_summary, image, image_digest, previous_version,
                classification_source, source_ref, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (app_name, version) DO UPDATE SET
                commit_sha = CASE WHEN EXCLUDED.commit_sha IN ('', 'latest') THEN release_versions.commit_sha ELSE EXCLUDED.commit_sha END,
                pr_number = COALESCE(EXCLUDED.pr_number, release_versions.pr_number),
                pr_title = COALESCE(NULLIF(EXCLUDED.pr_title, ''), release_versions.pr_title),
                author = COALESCE(NULLIF(EXCLUDED.author, ''), release_versions.author),
                release_summary = COALESCE(NULLIF(EXCLUDED.release_summary, ''), release_versions.release_summary),
                image = COALESCE(NULLIF(EXCLUDED.image, ''), release_versions.image),
                image_digest = COALESCE(NULLIF(EXCLUDED.image_digest, ''), release_versions.image_digest)
            RETURNING id, app_name, version, major, minor, patch, change_type,
                      commit_sha, source_repo, deploy_repo, pr_number, pr_title,
                      author, release_summary, image, image_digest, previous_version,
                      classification_source, source_ref, created_at
        """, (
            app_name, new_v_str, new_major, new_minor, new_patch, c_type,
            commit_sha, source_repo, deploy_repo, pr_number, pr_title,
            author, release_summary, image, image_digest, prev_v_str,
            classification_source, source_ref
        ))
        row = cur.fetchone()
        return dict(row)


def create_release_deployment(
    app_name: str,
    version: str,
    environment: str,
    commit_sha: str,
    initiated_by: str,
    action_type: str = "deploy",
    customer: Optional[str] = None,
    image: str = "",
    image_digest: str = "",
    workflow_run_id: Optional[int] = None,
    workflow_url: str = "",
    steps: Optional[List[Dict]] = None,
) -> Dict:
    """Create a new deployment record."""
    if not available():
        raise RuntimeError("Database not available")
    import uuid
    dep_id = f"dep-{int(datetime.now(timezone.utc).timestamp())}-{uuid.uuid4().hex[:6]}"
    default_steps = [
        {"name": "Preparing release", "status": "in_progress"},
        {"name": "Semantic version validation", "status": "pending"},
        {"name": "Verify immutable image", "status": "pending"},
        {"name": f"Deploy to {environment}", "status": "pending"},
        {"name": "Kubernetes health check", "status": "pending"},
        {"name": "Deployment complete", "status": "pending"},
    ]
    st = steps or default_steps

    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO release_deployments (
                deployment_id, app_name, version, environment, customer, status,
                current_step, elapsed_seconds, commit_sha, image, image_digest,
                initiated_by, action_type, workflow_run_id, workflow_url, steps,
                logs, started_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, now())
            RETURNING id, deployment_id, app_name, version, environment, customer,
                      status, current_step, elapsed_seconds, commit_sha, image,
                      image_digest, initiated_by, action_type, workflow_run_id,
                      workflow_url, steps, logs, started_at, completed_at, error_message
        """, (
            dep_id, app_name, version, environment, customer, "running",
            "Preparing release", 0, commit_sha, image, image_digest,
            initiated_by, action_type, workflow_run_id, workflow_url,
            json.dumps(st), f"Deployment of {app_name} {version} to {environment} initiated by {initiated_by}.\n"
        ))
        row = cur.fetchone()
        return dict(row)


def get_deployment(deployment_id: str) -> Optional[Dict]:
    """Fetch single deployment detail."""
    if not available() or not deployment_id:
        return None
    try:
        with cursor() as cur:
            cur.execute("""
                SELECT id, deployment_id, app_name, version, environment, customer,
                       status, current_step, elapsed_seconds, commit_sha, image,
                       image_digest, initiated_by, action_type, workflow_run_id,
                       workflow_url, steps, logs, started_at, completed_at, error_message
                FROM release_deployments
                WHERE deployment_id = %s
            """, (deployment_id,))
            r = cur.fetchone()
            if not r:
                return None
            row = dict(r)
            if isinstance(row.get("steps"), str):
                try:
                    row["steps"] = json.loads(row["steps"])
                except Exception:
                    row["steps"] = []
            return row
    except Exception:
        logger.exception("get_deployment_failed", extra={"component": "database"})
        return None


def update_deployment_step(
    deployment_id: str,
    current_step: str,
    status: str,
    step_name: Optional[str] = None,
    step_status: Optional[str] = None,
    log_append: str = "",
    error_message: Optional[str] = None,
) -> Optional[Dict]:
    """Progress deployment step and update status."""
    if not available():
        return None
    dep = get_deployment(deployment_id)
    if not dep:
        return None

    steps = dep.get("steps") or []
    if step_name:
        for s in steps:
            if s.get("name") == step_name:
                s["status"] = step_status or "completed"
                break

    logs = (dep.get("logs") or "") + (f"{log_append}\n" if log_append else "")
    completed_at = datetime.now(timezone.utc) if status in ("completed", "failed") else None

    # Calculate elapsed seconds
    elapsed = 0
    if dep.get("started_at"):
        try:
            started = dep["started_at"]
            if isinstance(started, str):
                started = datetime.fromisoformat(started.replace("Z", "+00:00"))
            elapsed = max(0, int((datetime.now(timezone.utc) - started).total_seconds()))
        except Exception:
            pass

    with cursor(commit=True) as cur:
        cur.execute("""
            UPDATE release_deployments
            SET current_step = %s,
                status = %s,
                steps = %s::jsonb,
                logs = %s,
                completed_at = %s,
                elapsed_seconds = %s,
                error_message = COALESCE(%s, error_message)
            WHERE deployment_id = %s
            RETURNING id, deployment_id, app_name, version, environment, customer,
                      status, current_step, elapsed_seconds, commit_sha, image,
                      image_digest, initiated_by, action_type, workflow_run_id,
                      workflow_url, steps, logs, started_at, completed_at, error_message
        """, (
            current_step, status, json.dumps(steps), logs, completed_at, elapsed, error_message, deployment_id
        ))
        row = cur.fetchone()
        return dict(row) if row else None


def set_deployment_version(deployment_id: str, version: str) -> None:
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE release_deployments SET version = %s WHERE deployment_id = %s AND version = ''",
            (version, deployment_id),
        )


def list_deployments(app_name: Optional[str] = None, limit: int = 50) -> List[Dict]:
    """Fetch deployment history."""
    if not available():
        return []
    try:
        with cursor() as cur:
            if app_name:
                cur.execute("""
                    SELECT id, deployment_id, app_name, version, environment, customer,
                           status, current_step, elapsed_seconds, commit_sha, image,
                           image_digest, initiated_by, action_type, workflow_run_id,
                           workflow_url, steps, started_at, completed_at, error_message
                    FROM release_deployments
                    WHERE app_name = %s
                    ORDER BY started_at DESC
                    LIMIT %s
                """, (app_name, limit))
            else:
                cur.execute("""
                    SELECT id, deployment_id, app_name, version, environment, customer,
                           status, current_step, elapsed_seconds, commit_sha, image,
                           image_digest, initiated_by, action_type, workflow_run_id,
                           workflow_url, steps, started_at, completed_at, error_message
                    FROM release_deployments
                    ORDER BY started_at DESC
                    LIMIT %s
                """, (limit,))
            rows = []
            for r in cur.fetchall():
                row = dict(r)
                if isinstance(row.get("steps"), str):
                    try:
                        row["steps"] = json.loads(row["steps"])
                    except Exception:
                        row["steps"] = []
                rows.append(row)
            return rows
    except Exception:
        logger.exception("list_deployments_failed", extra={"component": "database"})
        return []



