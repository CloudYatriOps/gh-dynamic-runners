import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app import database as db
from app import platform_config

ADMIN_URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL is not set")

OLD_MIGRATION_14 = """
ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS current_version TEXT;
ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS previous_version TEXT;
ALTER TABLE release_applications ADD COLUMN IF NOT EXISTS last_release_sha TEXT;
CREATE TABLE IF NOT EXISTS release_history (id BIGSERIAL PRIMARY KEY, app_name TEXT NOT NULL, version TEXT NOT NULL);
"""

@pytest.fixture()
def database_url(monkeypatch):
    name = f"mig_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    monkeypatch.setenv("DATABASE_URL", ADMIN_URL.rsplit("/", 1)[0] + "/" + name)
    platform_config.reset_for_tests()
    monkeypatch.setattr(db, "_pool", None)
    yield
    if db._pool is not None:
        db._pool.close()
    platform_config.reset_for_tests()
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def scalar(sql):
    with db.cursor() as cur:
        cur.execute(sql)
        return list(cur.fetchone().values())[0]


def run(sql):
    with db.cursor(commit=True) as cur:
        cur.execute(sql)


def register(app="svc", **kw):
    return db.register_release_version(app_name=app, change_type=kw.pop("change_type", "PATCH"), commit_sha=kw.pop("commit_sha", "abc123"), **kw)


def test_a_clean_database_migrates_fully_seeds_nothing_and_a_second_run_is_a_no_op(database_url):
    first = db.migrate()
    assert first["applied"] == [m[0] for m in db.MIGRATIONS]
    assert db.migrate()["applied"] == []
    health = db.health()
    assert health["migrated"] is True and health["schema_version"] == health["expected_schema_version"] == db.MIGRATIONS[-1][0]
    for table in ("release_versions", "release_deployments", "release_applications", "runner_profiles", "capacity_overrides"):
        assert scalar(f"SELECT count(*) FROM {table}") == 0, table


def test_a_database_that_ran_the_earlier_migration_14_gets_the_control_plane_and_keeps_its_version(database_url, monkeypatch):
    current = list(db.MIGRATIONS)
    earlier = [(v, d, OLD_MIGRATION_14 if v == 14 else ddl) for v, d, ddl in current if v <= 19]
    monkeypatch.setattr(db, "MIGRATIONS", earlier)
    db.migrate()
    run("INSERT INTO release_applications (app_name, source_repo, deploy_repo, current_version) VALUES ('svc', 'o/s', 'o/d', '1.4.7')")
    assert scalar("SELECT to_regclass('release_versions') IS NULL") is True

    monkeypatch.setattr(db, "MIGRATIONS", current)
    assert db.health()["migrated"] is False
    assert db.migrate()["applied"] == [20, 21, 22, 23, 24]
    assert db.health()["migrated"] is True
    baseline = db.get_current_release_version("svc")
    assert (baseline["version"], baseline["change_type"], baseline["source_ref"]) == ("1.4.7", "BASELINE", "")
    assert register()["version"] == "1.4.8"
    assert db.migrate()["applied"] == []


def test_concurrent_registrations_never_allocate_the_same_version(database_url):
    db.migrate()
    with ThreadPoolExecutor(max_workers=8) as pool:
        versions = list(pool.map(lambda i: register(commit_sha=f"sha{i}")["version"], range(8)))
    assert sorted(versions) == [f"0.0.{n}" for n in range(1, 9)]


def test_a_registered_version_and_its_artifacts_are_immutable(database_url):
    db.migrate()
    claimed = register(change_type="MINOR", pr_number=7, pr_title="Add thing", release_summary="MINOR release")
    assert claimed["version"] == "0.1.0"

    linked = register(explicit_version="0.1.0", image="ghcr.io/o/svc:0.1.0", image_digest="sha256:aaa")
    assert (linked["pr_number"], linked["pr_title"], linked["release_summary"]) == (7, "Add thing", "MINOR release")
    assert linked["image_digest"] == "sha256:aaa"
    assert register(explicit_version="0.1.0", image_digest="sha256:aaa")["image"] == "ghcr.io/o/svc:0.1.0"

    with pytest.raises(db.VersionConflict):
        register(explicit_version="0.1.0", image_digest="sha256:bbb")
    with pytest.raises(db.VersionConflict):
        register(explicit_version="0.1.0", commit_sha="other")

    with pytest.raises(db.VersionNotRegistered):
        db.record_release_artifact("svc", "9.9.9", "api", "ghcr.io/o/api:9.9.9", "sha256:ccc")
    first = db.record_release_artifact("svc", "v0.1.0", "api", "ghcr.io/o/api:0.1.0", "sha256:ccc")
    assert db.record_release_artifact("svc", "0.1.0", "api", "ghcr.io/o/api:0.1.0", "sha256:ccc") == first
    with pytest.raises(db.VersionConflict):
        db.record_release_artifact("svc", "0.1.0", "api", "ghcr.io/o/api:0.1.0", "sha256:ddd")
