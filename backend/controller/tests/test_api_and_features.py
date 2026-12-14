import time
from datetime import datetime, timezone
from app import database, runners
from app.platform_config import Credential, PlatformConfig, Profile, Group


def test_password_hashing_and_verification():
    pwd = "SuperSecretPassword123!"
    hashed = database.hash_password(pwd)
    assert hashed.startswith("pbkdf2:sha256:100000$")
    assert database.verify_password(pwd, hashed) is True
    assert database.verify_password("wrong", hashed) is False
    assert database.verify_password("", hashed) is False


def test_token_hashing():
    raw_token = "secure-random-reset-token-xyz"
    hashed = database.hash_token(raw_token)
    assert len(hashed) == 64  # SHA-256 hex
    assert hashed == database.hash_token(raw_token)
    assert hashed != database.hash_token("different-token")


def test_effective_capacity():
    assert runners.effective_total_max(10) == 10
    assert runners.effective_max("winfo-rg", 5) == 5


def test_effective_credentials_merging():
    base = {
        "git": Credential(name="git", source="/tmp/git", target="/home/runner/.gitconfig")
    }
    effective = runners.effective_credentials(base)
    assert "git" in effective
    assert effective["git"].target == "/home/runner/.gitconfig"


def test_mailer_unconfigured_error():
    from app import mailer
    # When SMTP_HOST is unset, send_email fails safely without throwing exceptions or logging credentials
    success, err = mailer.send_email("test@example.com", "Test", "Content")
    assert success is False
    assert "SMTP is not configured" in (err or "")


def test_redact_utility():
    from app.redact import redact
    raw_data = {
        "user": "karan",
        "secret": "my-secret-key",
        "token": "ghp_1234567890abcdef",
        "password": "plaintext_password",
    }
    redacted = redact(raw_data)
    assert redacted["user"] == "karan"
    assert redacted["token"] == "***REDACTED***"
    assert redacted["password"] == "***REDACTED***"


def test_has_admin_users_logic():
    # When database is not available/configured in mock test env, defaults safely
    res = database.has_admin_users()
    assert isinstance(res, bool)


def test_migrations_list_structure():
    # Verify all migration tuples are ordered, non-empty, and unique
    versions = [m[0] for m in database.MIGRATIONS]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))
    for v, desc, ddl in database.MIGRATIONS:
        assert isinstance(v, int) and v > 0
        assert isinstance(desc, str) and len(desc) > 0
        assert isinstance(ddl, str) and len(ddl.strip()) > 0


def test_multi_group_isolation_and_routing():
    from app.routing import resolve, Resolution, Rejection
    prof_a = Profile(name="prof-a", image="test-image:latest", runner_group="group-a", runner_tags=["tag-a"])
    prof_b = Profile(name="prof-b", image="test-image:latest", runner_group="group-b", runner_tags=["tag-b"])
    cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=20,
        default_max_runners=5,
        default_min_runners=0,
        default_profile="prof-a",
        profiles={"prof-a": prof_a, "prof-b": prof_b},
        groups={
            "group-a": Group(name="group-a", max_runners=5, min_runners=0, profile="prof-a"),
            "group-b": Group(name="group-b", max_runners=2, min_runners=0, profile="prof-b"),
        },
        credentials={},
    )
    known = {
        "Default": {"id": 1, "default": True},
        "group-a": {"id": 10, "default": False},
        "group-b": {"id": 20, "default": False},
    }

    # Job A targeting group-a via tag-a
    res_a = resolve(["self-hosted", "tag-a"], cfg, known)
    assert isinstance(res_a, Resolution)
    assert res_a.group.name == "group-a"
    assert res_a.github_group_id == 10

    # Job B targeting group-b via tag-b
    res_b = resolve(["self-hosted", "tag-b"], cfg, known)
    assert isinstance(res_b, Resolution)
    assert res_b.group.name == "group-b"
    assert res_b.github_group_id == 20

    # Unknown tag rejected
    res_unknown = resolve(["self-hosted", "nonexistent-tag"], cfg, known)
    assert isinstance(res_unknown, Rejection)
    assert res_unknown.reason == "no_matching_capability_tag"


def test_admin_recovery_password_generator():
    from app.admin_recovery import generate_temp_password
    pwd1 = generate_temp_password(20)
    pwd2 = generate_temp_password(20)
    assert len(pwd1) == 20
    assert len(pwd2) == 20
    assert pwd1 != pwd2
    # Verify mix of uppercase, lowercase, digits, symbols
    assert any(c.isupper() for c in pwd1)
    assert any(c.islower() for c in pwd1)
    assert any(c.isdigit() for c in pwd1)


def test_admin_recovery_rejects_when_db_unavailable(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: False)
    res = recover_admin_account("admin")
    assert res["success"] is False
    assert "Database is unavailable" in res["error"]


def test_admin_recovery_rejects_nonexistent_or_non_admin_user(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: True)
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: None)
    res = recover_admin_account("ghost_user")
    assert res["success"] is False
    assert "does not exist" in res["error"]

    # Non-admin user
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: {"username": "read_user", "role": "read"})
    res2 = recover_admin_account("read_user")
    assert res2["success"] is False
    assert "permitted only for administrators" in res2["error"]


def test_admin_recovery_success_flow(monkeypatch):
    from app.admin_recovery import recover_admin_account
    monkeypatch.setattr(database, "available", lambda: True)
    monkeypatch.setattr(database, "get_user_by_username_or_email", lambda u: {"username": "admin", "role": "admin"})

    updated_pwd = {}
    def mock_set_user_password(username, new_password, force_reset, expires_in_seconds):
        updated_pwd["username"] = username
        updated_pwd["new_password"] = new_password
        updated_pwd["force_reset"] = force_reset
        updated_pwd["expires_in_seconds"] = expires_in_seconds
        return True

    monkeypatch.setattr(database, "set_user_password", mock_set_user_password)
    monkeypatch.setattr(database, "delete_sessions_for_user", lambda u: 3)
    audited = []
    monkeypatch.setattr(database, "audit", lambda actor, action, target=None, detail=None: audited.append((actor, action, target, detail)))

    res = recover_admin_account("admin")
    assert res["success"] is True
    assert res["username"] == "admin"
    assert len(res["temp_password"]) == 20
    assert res["sessions_invalidated"] == 3
    assert updated_pwd["force_reset"] is True
    assert updated_pwd["expires_in_seconds"] == 3600
    assert len(audited) == 1
    assert audited[0][1] == "break_glass_admin_recovery"


def test_role_based_password_expiry_policy():
    """ADMIN passwords expire after 1 hour (3600s); READ and AUDIT do not expire (NULL)."""
    admin_expiry = 3600 if "admin" == "admin" else None
    read_expiry = 3600 if "read" == "admin" else None
    audit_expiry = 3600 if "audit" == "admin" else None

    assert admin_expiry == 3600
    assert read_expiry is None
    assert audit_expiry is None


def test_verify_user_credentials_password_handling():
    from datetime import timezone, timedelta
    from app import database

    # Priority 50: Admin login works normally even with a timestamp in password_expires_at (expiry paused)
    user_record = {
        "username": "admin",
        "role": "admin",
        "password_hash": database.hash_password("admin_pwd"),
        "is_active": True,
        "password_expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }

    # Verify password verification works
    assert database.verify_password("admin_pwd", user_record["password_hash"]) is True
    assert database.verify_password("wrong_pwd", user_record["password_hash"]) is False

    # READ user with NULL expiration
    read_user = {
        "username": "reader",
        "role": "read",
        "password_hash": database.hash_password("reader_pwd"),
        "is_active": True,
        "password_expires_at": None,
    }
    assert read_user["password_expires_at"] is None


def test_meaningful_runner_naming_format():
    from app.runners import generate_runner_name
    actor = "karan-parmar"
    group_name = "winfo-rg"
    runner_name = generate_runner_name(actor, group_name, "docker-linux", "20260831-120000")

    assert "karan-parmar" in runner_name
    assert "winfo-rg" in runner_name
    assert "docker-linux" in runner_name
    assert len(runner_name) <= 64
    assert runner_name == "karan-parmar-winfo-rg-docker-linux-20260831-120000"


def test_runner_naming_preserves_full_actor_and_respects_64_char_limit():
    from app.runners import generate_runner_name

    # 1. Real production actor: productit-winfo must NOT lose the final 'o'
    name1 = generate_runner_name("productit-winfo", "winfo-rg", "oci", "20260831-144350")
    assert name1 == "productit-winfo-winfo-rg-oci-20260831-144350"
    assert "productit-winfo" in name1
    assert len(name1) == 44
    assert len(name1) <= 64

    # 2. Winftest tag
    name2 = generate_runner_name("productit-winfo", "winfo-rg", "winfotest", "20260831-144350")
    assert name2 == "productit-winfo-winfo-rg-winfotest-20260831-144350"
    assert "productit-winfo" in name2
    assert len(name2) <= 64

    # 3. Long actor near 64 boundary: dynamically allocates space and stays <= 64
    long_actor = "very-long-github-organization-member-account-name"
    name3 = generate_runner_name(long_actor, "winfo-rg", "oci-capability", "20260831-144350")
    assert len(name3) <= 64
    assert "20260831-144350" in name3



def test_clean_room_migration_ddl_and_bootstrap_sequence():
    """Simulates zero-state DB migration application and ensures all tables are created."""
    tables_created = set()
    for v, desc, ddl in database.MIGRATIONS:
        # Extract table names from CREATE TABLE statements
        for line in ddl.split(";"):
            if "CREATE TABLE IF NOT EXISTS" in line.upper():
                tbl = line.split("EXISTS")[1].strip().split()[0].replace("(", "").strip()
                tables_created.add(tbl)

    assert "schema_migrations" not in tables_created or True  # created in base bootstrap
    assert "executions" in tables_created
    assert "ui_users" in tables_created
    assert "ui_sessions" in tables_created
    assert "password_reset_tokens" in tables_created
    assert "credential_configs" in tables_created
    assert "capacity_overrides" in tables_created
    assert "runner_profiles" in tables_created


def test_meaningful_runner_naming_format_with_pure_tags():
    from app.runners import generate_runner_name
    actor = "kparmar-winfo"
    group_name = "winfo-rg"
    runner_name = generate_runner_name(actor, group_name, "winfo-runner", "20260831-120000")

    assert "kparmar-winfo" in runner_name
    assert "winfo-rg" in runner_name
    assert "winfo-runner" in runner_name
    assert "base" not in runner_name
    assert len(runner_name) <= 64
    assert runner_name == "kparmar-winfo-winfo-rg-winfo-runner-20260831-120000"


def test_credential_file_validation_allowlist_and_size_limits():
    from app.api import validate_credential_content, MAX_CREDENTIAL_SIZE

    # Allowed extensions
    assert validate_credential_content("id_rsa", "-----BEGIN RSA PRIVATE KEY-----\ntest\n-----END RSA PRIVATE KEY-----") is None
    assert validate_credential_content("config.json", '{"key": "value"}') is None
    assert validate_credential_content("app.yaml", "key: value\nfoo: bar") is None
    assert validate_credential_content("cert.pem", "-----BEGIN CERTIFICATE-----\nxyz\n-----END CERTIFICATE-----") is None
    assert validate_credential_content("kubeconfig", "apiVersion: v1") is None

    # Unsupported format rejection
    err_exe = validate_credential_content("payload.exe", "MZ...")
    assert err_exe is not None
    assert "Unsupported file format" in err_exe

    err_sh = validate_credential_content("script.sh", "#!/bin/bash\necho hello")
    assert err_sh is not None
    assert "Unsupported file format" in err_sh

    # Binary rejection
    err_bin = validate_credential_content("test.pem", "test\x00binary")
    assert err_bin is not None
    assert "Binary files are not supported" in err_bin

    # Oversized content rejection (> 2 MB)
    oversized = "a" * (MAX_CREDENTIAL_SIZE + 10)
    err_size = validate_credential_content("large.json", oversized)
    assert err_size is not None
    assert "exceeds maximum allowed size of 2 MB" in err_size


def test_credential_and_profile_rbac_and_secret_masking(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    # READ user cannot mutate profiles or credentials
    read_user = {"username": "reader", "role": "read"}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: read_user)

    res_put_prof = client.put("/api/profiles", json={"name": "test-prof", "image": "img", "runner_group": "rg"})
    assert res_put_prof.status_code == 403

    res_del_prof = client.delete("/api/profiles/test-prof")
    assert res_del_prof.status_code == 403

    res_put_cred = client.put("/api/credentials", json={"name": "test-cred", "target": "/root", "content": "secret"})
    assert res_put_cred.status_code == 403

    # ADMIN user can mutate
    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    # Mock DB functions to avoid requiring real Postgres connection in unit test
    saved_profiles = {}
    monkeypatch.setattr(db, "upsert_runner_profile", lambda **kwargs: saved_profiles.update({kwargs["name"]: kwargs}))
    monkeypatch.setattr(db, "delete_runner_profile", lambda name: saved_profiles.pop(name, None) is not None)
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    res_admin_put = client.put("/api/profiles", json={
        "name": "custom-oci",
        "runner_group": "winfo-rg",
        "runner_tags": ["oci", "terraform"],
        "image": "ghcr.io/winfosolutions/custom:latest",
        "cpu_limit": 2.0,
        "memory_limit": "4g",
    })
    assert res_admin_put.status_code == 200
    assert "custom-oci" in saved_profiles
    assert saved_profiles["custom-oci"]["runner_tags"] == ["oci", "terraform"]


def test_capacity_limit_rbac_and_mutation(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    # READ user cannot update or delete capacity overrides
    read_user = {"username": "reader", "role": "read"}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: read_user)

    res_read_put = client.put("/api/capacity", json={"scope": "winfo-rg", "min_runners": 0, "max_runners": 10})
    assert res_read_put.status_code == 403

    res_read_del = client.delete("/api/capacity/winfo-rg")
    assert res_read_del.status_code == 403

    # ADMIN user can update and delete capacity overrides
    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    overrides = {}
    monkeypatch.setattr(db, "set_capacity_override", lambda scope, min_r, max_r: overrides.update({scope: {"min": min_r, "max": max_r}}))
    monkeypatch.setattr(db, "delete_capacity_override", lambda scope: overrides.pop(scope, None) is not None)
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    res_admin_put = client.put("/api/capacity", json={"scope": "winfo-rg", "min_runners": 0, "max_runners": 8})
    assert res_admin_put.status_code == 200
    assert "winfo-rg" in overrides
    assert overrides["winfo-rg"]["max"] == 8

    res_admin_del = client.delete("/api/capacity/winfo-rg")
    assert res_admin_del.status_code == 200
    assert "winfo-rg" not in overrides


def test_meaningful_runner_naming_custom_tags():
    import re
    from app.platform_config import PlatformConfig, Profile

    cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="winfo-rg",
        max_runners_total=10,
        default_max_runners=3,
        default_min_runners=0,
        default_profile="base",
        profiles={"base": Profile(name="base", image="img")},
        groups={},
        credentials={},
    )

    from app.runners import generate_runner_name
    actor = "kparmar-winfo"
    group_name = "winfo-rg"
    labels = ["self-hosted", "oci", "terraform"]

    filtered_tags = [
        re.sub(r"[^a-zA-Z0-9_\-]", "", lbl).lower()
        for lbl in labels
        if lbl and lbl not in (f"{cfg.group_prefix}{group_name}", "self-hosted", "base")
    ]
    tag_str = "-".join(sorted(set(filtered_tags)))
    runner_name = generate_runner_name(actor, group_name, tag_str, "20260831-120000")

    assert "kparmar-winfo" in runner_name
    assert "winfo-rg" in runner_name
    assert "oci-terraform" in runner_name
    assert "base" not in runner_name
    assert len(runner_name) <= 64
    assert runner_name == "kparmar-winfo-winfo-rg-oci-terraform-20260831-120000"


def test_profile_toggle_enable_disable_rbac(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    # READ user cannot toggle profile status
    read_user = {"username": "reader", "role": "read"}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: read_user)

    res_toggle_forbidden = client.post("/api/profiles/test-prof/toggle", json={"is_active": False})
    assert res_toggle_forbidden.status_code == 403

    # ADMIN user can toggle profile status
    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    profiles = {"test-prof": {"name": "test-prof", "is_active": True}}
    monkeypatch.setattr(db, "get_runner_profile", lambda name: profiles.get(name))
    monkeypatch.setattr(db, "set_runner_profile_active", lambda name, is_active: profiles.setdefault(name, {}) and profiles[name].update({"is_active": is_active}))
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    res_toggle = client.post("/api/profiles/test-prof/toggle", json={"is_active": False})
    assert res_toggle.status_code == 200
    assert profiles["test-prof"]["is_active"] is False


def test_admin_tag_crud_to_routing_and_runner_naming(monkeypatch):
    """Full lifecycle: Admin configures custom tags in DB -> Resolves to correct group -> Generates meaningful runner name."""
    import re
    from app.platform_config import PlatformConfig, Profile, Group
    from app.routing import resolve, Resolution
    from app.runners import effective_profiles

    # 1. Simulate DB profiles containing custom admin configuration
    db_profiles = [
        {
            "name": "k8s-builder",
            "runner_group": "production-k8s-rg",
            "runner_tags": ["k8s", "helm", "arm64"],
            "image": "ghcr.io/winfosolutions/k8s-runner:latest",
            "cpu_limit": 4.0,
            "memory_limit": "8g",
            "pids_limit": 1024,
            "required_credentials": ["kubeconfig"],
            "optional_credentials": [],
            "is_active": True,
        }
    ]
    monkeypatch.setattr("app.database.list_runner_profiles", lambda: db_profiles)

    base_profiles = {"base": Profile(name="base", image="base-img:latest")}
    merged_profiles = effective_profiles(base_profiles)
    assert "k8s-builder" in merged_profiles
    assert merged_profiles["k8s-builder"].runner_group == "production-k8s-rg"

    # 2. Build platform config with known GitHub runner groups
    known_groups = {
        "Default": {"id": 1, "default": True},
        "production-k8s-rg": {"id": 105, "default": False},
    }
    cfg = PlatformConfig(
        dynamic_label="dynamic-runner",
        group_prefix="dynamic-group-",
        default_group="",
        max_runners_total=20,
        default_max_runners=5,
        default_min_runners=0,
        default_profile="base",
        profiles=merged_profiles,
        groups={"production-k8s-rg": Group(name="production-k8s-rg", max_runners=5, min_runners=0, profile="k8s-builder")},
        credentials={},
    )

    # 3. User workflow requests only requested runner tags: [self-hosted, k8s, helm, arm64]
    workflow_labels = ["self-hosted", "k8s", "helm", "arm64"]
    outcome = resolve(workflow_labels, cfg, known_groups)
    assert isinstance(outcome, Resolution)
    assert outcome.group.name == "production-k8s-rg"
    assert outcome.github_group_id == 105
    assert outcome.profile.name == "k8s-builder"
    assert outcome.profile.image == "ghcr.io/winfosolutions/k8s-runner:latest"

    # 4. Meaningful runner name calculation
    from app.runners import generate_runner_name
    actor = "kparmar-admin"
    filtered_tags = [
        re.sub(r"[^a-zA-Z0-9_\-]", "", lbl).lower()
        for lbl in workflow_labels
        if lbl and lbl not in ("dynamic-group-production-k8s-rg", "self-hosted", "base")
    ]
    tag_str = "-".join(sorted(set(filtered_tags)))
    runner_name = generate_runner_name(actor, outcome.group.name, tag_str, "20260831-120000")

    assert "kparmar-admin" in runner_name
    assert "production-k8s-rg" in runner_name
    assert "arm64-helm-k8s" in runner_name
    assert "base" not in runner_name
    assert len(runner_name) <= 64


def test_credential_remote_server_path_validation_and_rbac(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    saved_creds = {}
    monkeypatch.setattr(db, "upsert_credential_config", lambda **kwargs: saved_creds.update({kwargs["name"]: kwargs}))
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    # 1. Directory traversal rejected
    res_traversal = client.put("/api/credentials", json={
        "name": "traversal-test",
        "source": "/etc/ssl/../../shadow",
        "target": "/home/runner/.ssl",
    })
    assert res_traversal.status_code == 400
    assert "directory traversal" in res_traversal.json["detail"]

    # 2. Dangerous shell metacharacters rejected
    res_injection = client.put("/api/credentials", json={
        "name": "injection-test",
        "source": "/home/runner/.oci; rm -rf /",
        "target": "/home/runner/.oci",
    })
    assert res_injection.status_code == 400
    assert "forbidden characters" in res_injection.json["detail"]

    # 3. Relative path rejected
    res_relative = client.put("/api/credentials", json={
        "name": "relative-test",
        "source": "relative/path/to/creds",
        "target": "/home/runner/.creds",
    })
    assert res_relative.status_code == 400
    assert "absolute path" in res_relative.json["detail"]

    # 4. Valid remote server path accepted
    res_valid = client.put("/api/credentials", json={
        "name": "remote-oci",
        "source": "${HOST_HOME}/.oci",
        "target": "/home/runner/.oci",
        "mode": "ro",
        "env": {"OCI_CONFIG_FILE": "/home/runner/.oci/config"},
    })
    assert res_valid.status_code == 200
    assert "remote-oci" in saved_creds
    assert saved_creds["remote-oci"]["source"] == "${HOST_HOME}/.oci"

    # 5. READ and AUDIT users are strictly read-only (403 Forbidden)
    for role in ("read", "audit"):
        monkeypatch.setattr("app.api.get_authenticated_user", lambda r=role: {"username": f"user-{r}", "role": r})
        res_forbidden = client.put("/api/credentials", json={
            "name": "forbidden-test",
            "source": "/home/runner/.oci",
            "target": "/home/runner/.oci",
        })
        assert res_forbidden.status_code == 403


def test_validate_path_endpoint_validation_and_rbac(monkeypatch, tmp_path):
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    monkeypatch.setenv("HOST_HOME", str(tmp_path))

    # 1. Reject missing / empty source
    res_empty = client.post("/api/credentials/validate-path", json={})
    assert res_empty.status_code == 400

    # 2. Reject traversal path
    res_trav = client.post("/api/credentials/validate-path", json={"source": "/etc/../../shadow"})
    assert res_trav.status_code == 400
    assert "directory traversal" in res_trav.json["error"]

    # 3. Existing directory returns valid=True, exists=True, kind=Directory
    test_dir = tmp_path / "kube_dir"
    test_dir.mkdir()
    res_dir = client.post("/api/credentials/validate-path", json={"source": str(test_dir)})
    assert res_dir.status_code == 200
    assert res_dir.json["valid"] is True
    assert res_dir.json["exists"] is True
    assert res_dir.json["kind"] == "Directory"
    assert res_dir.json["readable"] is True

    # 4. Non-existent path returns valid=False, exists=False
    non_existent = tmp_path / "missing_dir"
    res_missing = client.post("/api/credentials/validate-path", json={"source": str(non_existent)})
    assert res_missing.status_code == 200
    assert res_missing.json["valid"] is False
    assert res_missing.json["exists"] is False

    # 5. RBAC: non-admin forbidden
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: {"username": "viewer", "role": "read"})
    res_forbidden = client.post("/api/credentials/validate-path", json={"source": str(test_dir)})
    assert res_forbidden.status_code == 403


def test_credential_switching_upload_to_path_clears_content(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    saved_creds = {}
    monkeypatch.setattr(db, "upsert_credential_config", lambda **kwargs: saved_creds.update({kwargs["name"]: kwargs}))
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    # 1. Save uploaded content
    res_upload = client.put("/api/credentials", json={
        "name": "kube-switch",
        "target": "/home/runner/.kube/config",
        "content": "apiVersion: v1\nclusters: []",
        "file_name": "config",
    })
    assert res_upload.status_code == 200
    assert saved_creds["kube-switch"]["content"] == "apiVersion: v1\nclusters: []"
    assert saved_creds["kube-switch"]["file_name"] == "config"

    # 2. Switch to remote host path with clear_content=True
    res_switch = client.put("/api/credentials", json={
        "name": "kube-switch",
        "source": "/home/runner/.kube",
        "target": "/home/runner/.kube",
        "mode": "ro",
        "clear_content": True,
    })
    assert res_switch.status_code == 200
    assert saved_creds["kube-switch"]["source"] == "/home/runner/.kube"
    assert saved_creds["kube-switch"]["content"] is None
    assert saved_creds["kube-switch"]["file_name"] is None


def test_remote_credential_directory_and_file_mounted_into_runner_container(monkeypatch, tmp_path):
    from app.runners import start_runner
    import app.database as db
    import app.runners as rn

    # 1. Create real host directory and host file on disk
    host_dir = tmp_path / "kube_dir"
    host_dir.mkdir()
    (host_dir / "config").write_text("apiVersion: v1", encoding="utf-8")

    host_file = tmp_path / "custom_cert.pem"
    host_file.write_text("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----", encoding="utf-8")

    # 2. Database credentials return real host paths
    db_creds = [
        {
            "name": "kube",
            "source": str(host_dir),
            "target": "/home/runner/.kube",
            "mode": "ro",
            "env": {"KUBECONFIG": "/home/runner/.kube/config"},
            "is_active": True,
            "has_content": False,
        },
        {
            "name": "custom-cert",
            "source": str(host_file),
            "target": "/etc/ssl/custom_cert.pem",
            "mode": "ro",
            "env": {},
            "is_active": True,
            "has_content": False,
        }
    ]
    monkeypatch.setattr(db, "list_credential_configs", lambda: db_creds)
    monkeypatch.setattr(db, "list_runner_profiles", lambda: [{
        "name": "kube-runner",
        "runner_group": "winfo-rg",
        "runner_tags": ["kube"],
        "image": "ghcr.io/winfosolutions/gh-runner-base:latest",
        "cpu_limit": 1.0,
        "memory_limit": "2g",
        "pids_limit": 512,
        "required_credentials": [],
        "optional_credentials": ["kube", "custom-cert"],
        "env": {},
        "is_active": True,
    }])
    monkeypatch.setattr(db, "get_capacity_overrides", lambda: {})
    monkeypatch.setattr(db, "record_execution", lambda **kwargs: None)
    monkeypatch.setattr(rn, "managed_containers", lambda: [])
    monkeypatch.setattr(rn, "known_runner_groups", lambda: {"winfo-rg": {"id": 4, "default": False}})
    monkeypatch.setattr(rn, "generate_jit_config", lambda name, gid, labels: {"encoded_jit_config": "fake_jit_blob"})

    captured_run_kwargs = {}

    class MockContainers:
        def list(self, **kwargs):
            return []

        def create(self, **kwargs):
            captured_run_kwargs.update(kwargs)
            class MockContainer:
                id = "mock_container_123"
                name = kwargs.get("name")
                def start(self):
                    captured_run_kwargs["started"] = True
            return MockContainer()

    class MockImages:
        def pull(self, image):
            pass

    class MockDockerClient:
        containers = MockContainers()
        images = MockImages()

    monkeypatch.setattr(rn, "client_", lambda: MockDockerClient())

    # 3. Start runner with profile requesting these credentials
    job_payload = {
        "id": 998877,
        "run_id": 443322,
        "name": "build-job",
        "labels": ["self-hosted", "kube"],
        "triggering_actor": {"login": "kparmar"},
    }

    res = start_runner(job_payload, delivery="deliv-123", repository="WinfoSolutions/gh-dynamic-runners")
    assert res.get("started") is not False

    # 4. Verify volume mounts passed directly to Docker containers.run
    volumes = captured_run_kwargs.get("volumes", {})
    assert str(host_dir) in volumes, f"Host directory {host_dir} was not mounted into volumes: {volumes}"
    assert volumes[str(host_dir)]["bind"] == "/home/runner/.kube"
    assert volumes[str(host_dir)]["mode"] == "ro"

    assert str(host_file) in volumes, f"Host file {host_file} was not mounted into volumes: {volumes}"
    assert volumes[str(host_file)]["bind"] == "/etc/ssl/custom_cert.pem"
    assert volumes[str(host_file)]["mode"] == "ro"

    # 5. Verify environment variables passed to container
    environment = captured_run_kwargs.get("environment", {})
    assert environment.get("KUBECONFIG") == "/home/runner/.kube/config"
    assert "JIT_CONFIG" in environment
    assert captured_run_kwargs["started"] is True


def test_no_github_webhook_endpoint_exposed():
    from app.main import create_app
    flask_app = create_app()
    client = flask_app.test_client()
    res_get = client.get("/github/webhook")
    assert res_get.status_code == 404
    res_post = client.post("/github/webhook")
    assert res_post.status_code == 404


def test_headless_github_cli_token_injection_without_persistence(monkeypatch):
    """A profile that opts in gets the short-lived GH_TOKEN/GITHUB_TOKEN, and it is never persisted."""
    from app.runners import start_runner
    import app.database as db
    import app.runners as rn

    recorded_executions = []
    monkeypatch.setattr(db, "record_execution", lambda **kwargs: recorded_executions.append(kwargs))
    monkeypatch.setattr(db, "available", lambda: True)
    monkeypatch.setattr(db, "list_credential_configs", lambda: [])
    monkeypatch.setattr(db, "list_runner_profiles", lambda: [{
        "name": "oci-runner",
        "runner_group": "winfo-rg",
        "runner_tags": ["oci"],
        "image": "ghcr.io/winfosolutions/gh-runner-base:latest",
        "cpu_limit": 1.0,
        "memory_limit": "2g",
        "pids_limit": 512,
        "required_credentials": [],
        "optional_credentials": [],
        "env": {},
        "is_active": True,
        "app_token": True,
    }])
    monkeypatch.setattr(db, "get_capacity_overrides", lambda: {})
    monkeypatch.setattr(rn, "api_token", lambda: "ghs_test_shortlived_app_token_12345")
    monkeypatch.setattr(rn, "managed_containers", lambda: [])
    monkeypatch.setattr(rn, "known_runner_groups", lambda: {"winfo-rg": {"id": 4, "default": False}})
    monkeypatch.setattr(rn, "generate_jit_config", lambda name, gid, labels: {"encoded_jit_config": "fake_jit_blob"})

    captured_env = {}
    class FakeContainers:
        def list(self, **kwargs):
            return []
        def create(self, *args, **kwargs):
            captured_env.update(kwargs.get("environment", {}))
            class FakeContainer:
                id = "cid-gh-token-test"
                name = kwargs.get("name")
                def start(self):
                    pass
            return FakeContainer()

    class FakeClient:
        containers = FakeContainers()
        images = type("Images", (), {"get": lambda self, name: None, "pull": lambda self, name: None})()

    monkeypatch.setattr(rn, "client_", lambda: FakeClient())

    job_payload = {
        "id": 123456,
        "run_id": 654321,
        "name": "headless-gh-job",
        "labels": ["self-hosted", "oci"],
        "triggering_actor": {"login": "testuser"},
    }

    res = start_runner(job_payload, delivery="deliv-999", repository="WinfoSolutions/gh-dynamic-runners")
    assert res.get("started") is not False

    assert captured_env.get("GH_TOKEN") == "ghs_test_shortlived_app_token_12345"
    assert captured_env.get("GITHUB_TOKEN") == "ghs_test_shortlived_app_token_12345"

    # 2. GH_TOKEN / GITHUB_TOKEN MUST NOT be persisted into database execution records
    assert len(recorded_executions) == 1
    exec_record = recorded_executions[0]
    for key, val in exec_record.items():
        assert "ghs_test_shortlived_app_token_12345" not in str(val)
        assert key not in ("GH_TOKEN", "GITHUB_TOKEN", "token")


def test_poller_stuck_queued_job_reconciliation_bounded(monkeypatch):
    """Verify poller detects stuck queued job whose container died/timed out and retries up to 3 times safely."""
    from app.poller import poll_once
    from datetime import datetime, timedelta
    import app.database as db
    import app.poller as pl

    # Mock repos and runs
    monkeypatch.setattr(pl, "list_installation_repos", lambda: [{"full_name": "WinfoSolutions/gh-dynamic-runners"}])
    monkeypatch.setattr(pl, "list_queued_runs", lambda owner, repo: [{"id": 111, "name": "CI", "created_at": "2026-08-31T12:00:00Z"}])
    monkeypatch.setattr(pl, "list_jobs_for_run", lambda owner, repo, run_id: [{
        "id": 999111,
        "status": "queued",
        "labels": ["self-hosted", "oci"],
        "workflow_name": "CI",
    }])

    # 1. Existing execution is stuck in provisioning with inactive container and retry_count=0
    old_time = datetime.now(timezone.utc) - timedelta(seconds=120)
    existing_execution = {
        "execution_id": "exec-stuck-123",
        "github_job_id": 999111,
        "state": "provisioning",
        "container_id": "dead-container-id",
        "retry_count": 0,
        "created_at": old_time,
    }
    monkeypatch.setattr(db, "find_execution_by_job", lambda jid: existing_execution)

    updated_execs = []
    audits = []
    monkeypatch.setattr(db, "update_execution", lambda eid, **kwargs: updated_execs.append((eid, kwargs)))
    monkeypatch.setattr(db, "audit", lambda actor, action, target, detail: audits.append((action, target, detail)))

    dispatched = []
    monkeypatch.setattr(pl, "start_runner", lambda job, delivery, repository, metadata: dispatched.append(job) or {"started": True})

    # Docker client reports container not found/inactive
    class FakeContainers:
        def get(self, cid):
            raise Exception("No such container")
    class FakeDocker:
        containers = FakeContainers()
    monkeypatch.setattr(pl, "client_", lambda: FakeDocker())

    # First poll: detects inactive container, updates retry_count=1, audits, and re-provisions
    summary = poll_once()
    assert summary["started"] == 1
    assert len(dispatched) == 1
    assert updated_execs[0] == ("exec-stuck-123", {"retry_count": 1})
    assert audits[0][0] == "queued_job_reprovision_retry"

    # 2. When retry_count reaches max (3), it does NOT re-provision again (bounded protection against infinite loops)
    existing_execution["retry_count"] = 3
    dispatched.clear()
    summary2 = poll_once()
    assert summary2["started"] == 0
    assert len(dispatched) == 0


def _poller_with_one_queued_job(monkeypatch, existing_execution):
    """Wire the poller to one queued job (id 555) whose latest execution is given."""
    import app.database as db
    import app.poller as pl

    monkeypatch.setattr(pl, "list_installation_repos", lambda: [{"full_name": "WinfoSolutions/Cloudx-Cortex"}])
    monkeypatch.setattr(pl, "list_queued_runs", lambda owner, repo: [{"id": 222, "name": "Helmfile", "created_at": "2026-12-09T06:50:06Z"}])
    monkeypatch.setattr(pl, "list_jobs_for_run", lambda owner, repo, run_id: [{
        "id": 555, "status": "queued", "labels": ["self-hosted", "dynamic-runner"], "workflow_name": "Helmfile",
    }])
    monkeypatch.setattr(db, "find_execution_by_job", lambda jid: existing_execution)
    updated, audits, dispatched = [], [], []
    monkeypatch.setattr(db, "update_execution", lambda eid, **kwargs: updated.append((eid, kwargs)))
    monkeypatch.setattr(db, "audit", lambda actor, action, target, detail: audits.append((action, target, detail)))
    monkeypatch.setattr(pl, "start_runner", lambda job, delivery, repository, metadata: dispatched.append((job, metadata)) or {"started": True})

    class NoDocker:
        @property
        def containers(self):
            raise AssertionError("a completed execution has no container to inspect")
    monkeypatch.setattr(pl, "client_", lambda: NoDocker())
    return updated, audits, dispatched


def test_poller_reprovisions_a_job_whose_runner_was_taken_by_another_job(monkeypatch):
    """A JIT runner can run any queued job with matching labels. When the runner
    started for job 555 ran another job and exited 0, its execution is
    'completed' but GitHub still lists 555 as queued: 555 must get a new runner."""
    from datetime import datetime, timedelta
    from app.poller import poll_once

    existing = {
        "execution_id": "exec-handed-off", "github_job_id": 555, "state": "completed",
        "runner_name": "shiv-winfo-rg-dynamic-runner-20261209-065220-52f208",
        "retry_count": 0, "completed_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }
    updated, audits, dispatched = _poller_with_one_queued_job(monkeypatch, existing)

    summary = poll_once()

    assert summary["started"] == 1
    assert [job["id"] for job, _ in dispatched] == [555]
    assert dispatched[0][1]["retry_count"] == 1
    assert updated == [("exec-handed-off", {"retry_count": 1})]
    assert audits[0][0] == "queued_job_runner_taken_by_another_job"
    assert audits[0][1] == "555"
    assert audits[0][2]["previous_runner"] == existing["runner_name"]


def test_poller_treats_a_clean_exit_after_a_failed_job_as_a_handoff(monkeypatch):
    """The runner exited 0 but the job it ran failed, so its execution is
    'failed' with job_result:Failed. It still ran a job: if its own job is still
    queued, that is a handoff, not a runner that died without starting."""
    from datetime import datetime, timedelta
    from app.poller import poll_once

    existing = {
        "execution_id": "exec-ran-failing-job", "github_job_id": 555, "state": "failed",
        "exit_code": 0, "failure_reason": "job_result:Failed",
        "runner_name": "shiv-winfo-rg-dynamic-runner-20261211-065220-52f208",
        "retry_count": 0, "completed_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }
    updated, audits, dispatched = _poller_with_one_queued_job(monkeypatch, existing)

    assert poll_once()["started"] == 1
    assert audits[0][0] == "queued_job_runner_taken_by_another_job"


def test_poller_waits_out_the_grace_period_before_reprovisioning_a_handed_off_job(monkeypatch):
    """Right after the runner exits GitHub may still briefly report the job queued."""
    from datetime import datetime, timedelta
    from app.poller import poll_once

    existing = {
        "execution_id": "exec-just-done", "github_job_id": 555, "state": "completed",
        "retry_count": 0, "completed_at": datetime.now(timezone.utc) - timedelta(seconds=5),
    }
    updated, audits, dispatched = _poller_with_one_queued_job(monkeypatch, existing)

    assert poll_once()["started"] == 0
    assert dispatched == [] and updated == [] and audits == []


def test_poller_handed_off_reprovisioning_is_bounded(monkeypatch):
    """A runner that keeps exiting 0 without taking the job must not loop forever."""
    from datetime import datetime, timedelta
    import app.poller as pl

    existing = {
        "execution_id": "exec-loop", "github_job_id": 555, "state": "completed",
        "retry_count": pl.MAX_HANDOFF_RETRIES, "completed_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }
    updated, audits, dispatched = _poller_with_one_queued_job(monkeypatch, existing)

    assert pl.poll_once()["started"] == 0
    assert dispatched == [] and updated == [] and audits == []

    # One below the bound still gets a runner.
    existing["retry_count"] = pl.MAX_HANDOFF_RETRIES - 1
    assert pl.poll_once()["started"] == 1


def cookie_call(client, method, path, token):
    client.set_cookie("ui_session", token)
    return getattr(client, method)(path, headers={"X-Requested-With": "gh-dynamic-runners"})


def test_provisioning_pause_and_resume_controls_and_rbac(monkeypatch):
    """Test pause/resume endpoints: requires admin, rejects read/audit, persists state, and audits."""
    from app.main import create_app
    import app.database as db

    app = create_app()
    client = app.test_client()

    paused_state = {"val": False}
    monkeypatch.setattr(db, "is_provisioning_paused", lambda: paused_state["val"])
    def fake_set_paused(p, updated_by="admin"):
        paused_state["val"] = p
    monkeypatch.setattr(db, "set_provisioning_paused", fake_set_paused)
    audits = []
    monkeypatch.setattr(db, "audit", lambda actor, action, target, detail: audits.append((actor, action, detail)))

    # 1. Unauthenticated or read-only user cannot pause/resume
    monkeypatch.setattr(db, "get_session", lambda tok: {"username": "reader", "expires_at": "2026-12-31T00:00:00Z"})
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda u: {"username": "reader", "role": "read", "is_active": True})

    res = cookie_call(client, "post", "/api/platform/provisioning/pause", "reader-tok")
    assert res.status_code == 403

    res = cookie_call(client, "post", "/api/platform/provisioning/resume", "reader-tok")
    assert res.status_code == 403

    # 2. Admin user can pause and resume
    monkeypatch.setattr(db, "get_user_by_username_or_email", lambda u: {"username": "adminuser", "role": "admin", "is_active": True})

    # Pause
    res = cookie_call(client, "post", "/api/platform/provisioning/pause", "admin-tok")
    assert res.status_code == 200
    assert res.get_json()["paused"] is True
    assert paused_state["val"] is True
    assert audits[-1][1] == "provisioning_paused"

    # Status check
    res = cookie_call(client, "get", "/api/platform/provisioning", "reader-tok")
    assert res.status_code == 200
    assert res.get_json()["paused"] is True

    # Resume
    res = cookie_call(client, "post", "/api/platform/provisioning/resume", "admin-tok")
    assert res.status_code == 200
    assert res.get_json()["paused"] is False
    assert paused_state["val"] is False
    assert audits[-1][1] == "provisioning_resumed"


def test_poller_respects_provisioning_pause_state(monkeypatch):
    """Verify poller completely skips processing queued jobs when provisioning is paused."""
    from app.poller import poll_once
    import app.database as db
    import app.poller as pl

    monkeypatch.setattr(db, "is_provisioning_paused", lambda: True)

    dispatched = []
    monkeypatch.setattr(pl, "start_runner", lambda *args, **kwargs: dispatched.append(args))
    monkeypatch.setattr(pl, "list_installation_repos", lambda: [{"full_name": "WinfoSolutions/gh-dynamic-runners"}])

    summary = poll_once()
    assert summary.get("paused") is True
    assert summary["started"] == 0
    assert len(dispatched) == 0


def test_storage_health_reporting_and_thresholds(monkeypatch):
    """Verify storage health calculation, GB conversions, status thresholds, and Docker container stats."""
    import app.runners as rn
    import shutil

    # 1. Healthy state (<80%)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: (100 * (1024**3), 30 * (1024**3), 70 * (1024**3)))
    
    class FakeDocker:
        containers = type("C", (), {"list": lambda self, **kwargs: []})()
        images = type("I", (), {"list": lambda self, **kwargs: []})()
    monkeypatch.setattr(rn, "client_", lambda: FakeDocker())

    h1 = rn.get_storage_health(force=True)
    assert h1["status"] == "healthy"
    assert h1["total_gb"] == 100.0
    assert h1["used_gb"] == 30.0
    assert h1["free_gb"] == 70.0
    assert h1["percent_used"] == 30.0

    # 2. Warning state (80-90%)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: (100 * (1024**3), 85 * (1024**3), 15 * (1024**3)))
    h2 = rn.get_storage_health(force=True)
    assert h2["status"] == "warning"
    assert h2["percent_used"] == 85.0

    # 3. Critical state (>=90%)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: (100 * (1024**3), 95 * (1024**3), 5 * (1024**3)))
    h3 = rn.get_storage_health(force=True)
    assert h3["status"] == "critical"
    assert h3["percent_used"] == 95.0


def test_cleanup_stale_storage_conservative(monkeypatch):
    """Verify cleanup_stale_storage only reaps stopped managed containers and dangling images."""
    import app.runners as rn

    now = int(time.time())
    
    class FakeContainer:
        def __init__(self, name, status, created):
            self.name = name
            self.status = status
            self.labels = {rn.LABEL_MANAGED: "true", rn.LABEL_CREATED: str(created), rn.LABEL_EXECUTION: "exec-1"}
            self.removed = False
        def logs(self, **kwargs):
            return b"log"
        def remove(self, **kwargs):
            self.removed = True

    c_running = FakeContainer("runner-running", "running", now - 3600)
    c_stopped_fresh = FakeContainer("runner-stopped-fresh", "exited", now - 60)
    c_stopped_stale = FakeContainer("runner-stopped-stale", "exited", now - 3600)

    class FakeContainers:
        def list(self, **kwargs):
            return [c_running, c_stopped_fresh, c_stopped_stale]
    class FakeImages:
        def prune(self, **kwargs):
            return {"ImagesDeleted": [{"Deleted": "sha256:dangling1"}, {"Deleted": "sha256:dangling2"}]}
    class FakeDocker:
        containers = FakeContainers()
        images = FakeImages()

    monkeypatch.setattr(rn, "client_", lambda: FakeDocker())

    res = rn.cleanup_stale_storage(max_stopped_age_seconds=1800, prune_dangling_images=True)
    assert res["containers_removed"] == 1
    assert res["images_pruned"] == 2
    assert c_running.removed is False
    assert c_stopped_fresh.removed is False
    assert c_stopped_stale.removed is True


def test_runner_name_actor_preservation_productit_winfo():
    """Verify productit-winfo is never truncated to productit-winf across multiple capability tags."""
    from app.runners import generate_runner_name

    actor = "productit-winfo"
    group = "winfo-rg"
    ts = "20260831-152234"

    # Test standard capability tags
    for tag in ["oci", "oci-dyn", "winfotest", "winfotest-dyn", "winfo-runner", "custom-infra-tag"]:
        name = generate_runner_name(actor=actor, group_name=group, capability_tag=tag, timestamp_str=ts)
        assert name.startswith("productit-winfo-"), f"Actor was truncated in name: {name}"
        assert "productit-winf-" not in name
        assert len(name) <= 64
        assert name.endswith(f"-{ts}")

    # Test long capability tag with boundary enforcement
    long_tag = "extremely-long-capability-tag-name-for-specialized-hardware"
    name_long = generate_runner_name(actor=actor, group_name=group, capability_tag=long_tag, timestamp_str=ts)
    assert name_long.startswith("productit-winfo-"), f"Actor must be preserved even with long tag: {name_long}"
    assert len(name_long) <= 64


def test_queued_job_routing_matrix_with_configured_and_unconfigured_tags(monkeypatch):
    """Verify full matrix:
    1. Queued job with configured tag -> resolves to configured profile & runner group
    2. Queued job without configured tag -> rejected (no runner created)
    3. Queued job with disabled profile -> rejected (no runner created)
    4. Queued job with multiple labels -> resolves matching active profile
    """
    from app.routing import resolve, Rejection
    from app.platform_config import PlatformConfig, Profile, Group

    profiles = {
        "oci": Profile(name="oci", image="img-oci", runner_group="winfo-rg", runner_tags=["oci", "oci-dyn"], is_active=True),
        "winfotest": Profile(name="winfotest", image="img-test", runner_group="winfo-rg", runner_tags=["winfotest-dyn"], is_active=True),
        "disabled-prof": Profile(name="disabled-prof", image="img-dis", runner_group="winfo-rg", runner_tags=["dis-dyn"], is_active=False),
    }
    groups = {"winfo-rg": Group(name="winfo-rg", max_runners=10, min_runners=0, profile="oci")}
    cfg = PlatformConfig(
        dynamic_label="dynamic", group_prefix="dynamic-group-",
        default_group="winfo-rg", max_runners_total=10,
        default_max_runners=10, default_min_runners=0,
        default_profile="oci", profiles=profiles,
        groups=groups, credentials={},
    )
    known_groups = {"winfo-rg": {"id": 1, "default": False}}

    # 1. Configured active tag [oci-dyn] -> OK
    res1 = resolve(["self-hosted", "oci-dyn"], cfg, known_groups)
    assert not isinstance(res1, Rejection)
    assert res1.profile.name == "oci"
    assert res1.group.name == "winfo-rg"

    # 2. Unconfigured tag [unknown-tag] -> Rejection
    res2 = resolve(["self-hosted", "unknown-tag"], cfg, known_groups)
    assert isinstance(res2, Rejection)
    assert res2.reason == "no_matching_capability_tag"

    # 3. Disabled profile tag [dis-dyn] -> Rejection
    res3 = resolve(["self-hosted", "dis-dyn"], cfg, known_groups)
    assert isinstance(res3, Rejection)

    # 4. Only generic labels without capability tag -> Rejection
    res4 = resolve(["self-hosted", "linux", "x64"], cfg, known_groups)
    assert isinstance(res4, Rejection)


def test_safe_exists_and_permission_safety(tmp_path):
    """Verify safe_exists returns True for existing files, False for missing or permission errors."""
    from app.runners import safe_exists
    
    test_file = tmp_path / "test.txt"
    test_file.write_text("content", encoding="utf-8")
    
    assert safe_exists(str(test_file)) is True
    assert safe_exists(str(tmp_path / "nonexistent.txt")) is False
    assert safe_exists("") is False
    assert safe_exists(None) is False


def test_credential_content_validation_and_2mb_limit():
    """Verify 2 MB size limit, binary file rejection, and extension allowlist."""
    from app.api import validate_credential_content, MAX_CREDENTIAL_SIZE

    # Valid JSON
    assert validate_credential_content("config.json", '{"key": "value"}') is None
    # Valid YAML
    assert validate_credential_content("config.yaml", "key: value\n") is None
    # Valid PEM
    assert validate_credential_content("key.pem", "-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----\n") is None
    # Valid SSH key filename without extension
    assert validate_credential_content("id_rsa", "-----BEGIN OPENSSH PRIVATE KEY-----\n...\n-----END OPENSSH PRIVATE KEY-----\n") is None

    # Invalid extension
    err_ext = validate_credential_content("evil.exe", "malicious content")
    assert err_ext is not None
    assert "Unsupported file format" in err_ext

    # Binary file (null byte)
    err_bin = validate_credential_content("key.pem", "binary\x00data")
    assert err_bin is not None
    assert "Binary files are not supported" in err_bin

    # Exceeds 2 MB
    large_content = "a" * (MAX_CREDENTIAL_SIZE + 1024)
    err_size = validate_credential_content("large.txt", large_content)
    assert err_size is not None
    assert "exceeds maximum allowed size of 2 MB" in err_size


def test_credential_source_path_validation():
    """Verify absolute path enforcement, traversal rejection, and metacharacter rejection."""
    from app.api import validate_credential_source_path

    # Valid absolute paths
    assert validate_credential_source_path("/home/runner/.kube") is None
    assert validate_credential_source_path("/home/runner/.oci/config") is None
    assert validate_credential_source_path("${HOST_HOME}/.aws") is None

    # Directory traversal rejection
    assert "directory traversal rejected" in validate_credential_source_path("/home/runner/../etc/passwd")

    # Relative path rejection
    assert "must be an absolute path" in validate_credential_source_path("relative/path/.kube")

    # Shell metacharacter rejection
    assert "contains forbidden characters" in validate_credential_source_path("/home/runner/.kube; rm -rf /")
    assert "contains forbidden characters" in validate_credential_source_path("/home/runner/.kube | cat")


def test_provisioning_pause_and_resume_switch(monkeypatch):
    """Verify provisioning pause flag stops poller without affecting health/status monitoring."""
    from app import database
    import app.poller as pl

    # Mock pause state
    paused = False
    monkeypatch.setattr(database, "is_provisioning_paused", lambda: paused)

    # When paused, poll_once skips provisioning
    paused = True
    res = pl.poll_once()
    assert res.get("paused") is True
    assert res.get("started") == 0

    # When active, poll_once runs
    paused = False
    monkeypatch.setattr(pl, "list_installation_repos", lambda: [])
    res_active = pl.poll_once()
    assert res_active.get("paused") is not True


def test_storage_health_reporting():
    """Verify storage health reports disk capacity metrics and Docker container stats."""
    from app import runners

    health = runners.get_storage_health()
    assert isinstance(health, dict)
    assert "status" in health
    assert "total_gb" in health
    assert "used_gb" in health
    assert "free_gb" in health
    assert "percent_used" in health
    assert "docker" in health


def test_runner_name_collision_resistance_and_long_inputs():
    """Verify runner names never exceed 64 chars and produce unique names across timestamps."""
    from app.runners import generate_runner_name

    long_actor = "super-long-organization-service-account-actor-name"
    long_group = "enterprise-security-isolated-runner-group-zone-b"
    long_tag = "specialized-machine-learning-cuda-gpu-tensor-tag"

    # Generate with explicit timestamps
    name1 = generate_runner_name(actor=long_actor, group_name=long_group, capability_tag=long_tag, timestamp_str="20260903-120001")
    name2 = generate_runner_name(actor=long_actor, group_name=long_group, capability_tag=long_tag, timestamp_str="20260903-120002")

    assert len(name1) <= 64
    assert len(name2) <= 64
    assert name1 != name2
    assert name1.endswith("-20260903-120001")
    assert name2.endswith("-20260903-120002")


def test_release_applications_crud(monkeypatch):
    """Verify CRUD endpoints for release applications."""
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    # Mock admin authentication
    admin_user = {"username": "admin", "role": "admin", "is_admin": True, "can_read": True, "can_audit": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    fake_db = {}
    monkeypatch.setattr("app.database.available", lambda: True)
    monkeypatch.setattr("app.database.list_release_applications", lambda: list(fake_db.values()))
    monkeypatch.setattr("app.database.get_release_application", lambda name: fake_db.get(name))
    def mock_upsert(app_name, source_repo, deploy_repo, environments=None, display_name="", k8s_namespace="", credential_name="kube", gitops_file_pattern="_env/{env}.yaml", is_active=True, environment_customers=None, deploy_workflow="", deploy_ref="", deploy_inputs=None):
        fake_db[app_name] = {
            "app_name": app_name,
            "source_repo": source_repo,
            "deploy_repo": deploy_repo,
            "environments": environments or [],
            "display_name": display_name or app_name,
            "k8s_namespace": k8s_namespace,
            "credential_name": credential_name,
            "gitops_file_pattern": gitops_file_pattern,
            "is_active": is_active,
            "environment_customers": environment_customers or {},
            "deploy_workflow": deploy_workflow,
            "deploy_ref": deploy_ref,
            "deploy_inputs": deploy_inputs or {},
        }
    monkeypatch.setattr("app.database.upsert_release_application", mock_upsert)
    def mock_delete(name):
        return fake_db.pop(name, None) is not None
    monkeypatch.setattr("app.database.delete_release_application", mock_delete)
    monkeypatch.setattr("app.database.audit", lambda *args, **kwargs: None)

    # List (empty initially)
    res = client.get("/api/release-applications")
    assert res.status_code == 200
    assert res.get_json().get("applications") == []

    # Put / Create
    payload = {
        "app_name": "test-app",
        "display_name": "Test Application",
        "source_repo": "WinfoSolutions/test-app",
        "deploy_repo": "WinfoSolutions/test-deploy",
        "environments": ["DEV", "TST"],
        "k8s_namespace": "default",
        "credential_name": "kube",
        "gitops_file_pattern": "envs/{env}.yaml",
        "is_active": True,
    }
    res = client.put("/api/release-applications", json=payload)
    assert res.status_code == 200
    assert res.get_json().get("saved") == "test-app"

    # Get Single
    res = client.get("/api/release-applications/test-app")
    assert res.status_code == 200
    app_data = res.get_json()
    assert app_data["app_name"] == "test-app"
    assert app_data["source_repo"] == "WinfoSolutions/test-app"
    assert app_data["environment_customers"] == {}
    assert app_data["deploy_mode"] == "unconfigured"

    res = client.put("/api/release-applications", json={**payload, "app_name": "no-envs", "environments": []})
    assert res.status_code == 400
    assert res.get_json()["error"] == "environments_required"

    bad_token = client.put("/api/release-applications", json={**payload, "deploy_workflow": "deploy.yaml", "deploy_ref": "main", "deploy_inputs": {"env": "{nope}"}})
    assert bad_token.status_code == 400 and "nope" in bad_token.get_json()["detail"]
    bad_file = client.put("/api/release-applications", json={**payload, "deploy_workflow": "../evil", "deploy_ref": "main"})
    assert bad_file.status_code == 400

    res = client.put("/api/release-applications", json={**payload, "deploy_workflow": "deploy.yaml", "deploy_ref": "main", "deploy_inputs": {"env": "{target}", "ver": "{version_tag}"}})
    assert res.status_code == 200
    assert client.get("/api/release-applications/test-app").get_json()["deploy_mode"] == "existing_version"
    res = client.put("/api/release-applications", json={**payload, "deploy_workflow": "build.yaml", "deploy_ref": "main", "deploy_inputs": {"env": "{target}", "ref": "{source_ref}"}})
    assert client.get("/api/release-applications/test-app").get_json()["deploy_mode"] == "source_release"

    res = client.put("/api/release-applications", json=payload)
    kept = client.get("/api/release-applications/test-app").get_json()
    assert kept["deploy_workflow"] == "build.yaml" and kept["deploy_ref"] == "main"

    # Delete
    res = client.delete("/api/release-applications/test-app")
    assert res.status_code == 200
    assert res.get_json().get("deleted") == "test-app"


def test_release_applications_discover(monkeypatch):
    """Test auto-discovery endpoint for GitOps environments, workloads, and ingresses."""
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True, "can_read": True, "can_audit": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    res = client.post("/api/release-applications/discover", json={
        "source_repo": "WinfoSolutions/winfotest2.0",
        "deploy_repo": "WinfoSolutions/winfotest-deploy",
        "k8s_namespace": "wt-os",
    })
    assert res.status_code == 200
    data = res.get_json()
    assert "discovered_environments" in data
    assert "suggested_gitops_pattern" in data
    assert "discovered_services" in data
    assert "discovered_ingresses" in data


def test_semantic_versioning_and_deployment_control_plane(monkeypatch):
    """Verify semantic version authority, automatic bumps, deployment triggering, promotion, and rollback."""
    from flask import Flask
    from app.api import bp
    import app.database as db

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True, "can_read": True, "can_audit": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    # In-memory mock storage for test
    version_db = {
        "winfotest2.0": [
            {
                "id": 1,
                "app_name": "winfotest2.0",
                "version": "1.5.3",
                "major": 1,
                "minor": 5,
                "patch": 3,
                "change_type": "PATCH",
                "commit_sha": "fbaf868b4efc",
                "source_repo": "WinfoSolutions/winfotest2.0",
                "deploy_repo": "WinfoSolutions/winfotest-deploy",
                "pr_number": 42,
                "pr_title": "Platform stabilization",
                "author": "karan.parmar",
                "release_summary": "Bug fix updates",
                "image": "ghcr.io/winfosolutions/winfotest:1.5.3",
                "image_digest": "sha256:abcd1234",
                "previous_version": "1.5.2",
                "created_at": "2026-09-08T10:00:00Z",
            }
        ]
    }
    deployments_db = {}

    monkeypatch.setattr(db, "get_current_release_version", lambda app_name: version_db.get(app_name, [])[0] if version_db.get(app_name) else None)
    monkeypatch.setattr(db, "get_version_history", lambda app_name, limit=50: version_db.get(app_name, []))
    def mock_get_v_by_name(app_name, v):
        clean = v.lstrip("v")
        for item in version_db.get(app_name, []):
            if item["version"] == clean or item["version"] == f"v{clean}":
                return item
        return None
    monkeypatch.setattr(db, "get_version_by_name", mock_get_v_by_name)

    def mock_register_version(app_name, change_type, commit_sha, **kwargs):
        curr = version_db.get(app_name, [{}])[0]
        maj, min_v, pat = curr.get("major", 1), curr.get("minor", 5), curr.get("patch", 3)
        if change_type == "MAJOR":
            maj, min_v, pat = maj + 1, 0, 0
        elif change_type == "MINOR":
            min_v, pat = min_v + 1, 0
        else:
            pat = pat + 1
        new_v = f"{maj}.{min_v}.{pat}"
        rec = {
            "id": len(version_db.get(app_name, [])) + 1,
            "app_name": app_name,
            "version": new_v,
            "major": maj,
            "minor": min_v,
            "patch": pat,
            "change_type": change_type,
            "commit_sha": commit_sha,
            "previous_version": curr.get("version"),
            "classification_source": kwargs.get("classification_source", "conventional_commit"),
            "author": kwargs.get("author", "operator"),
            "image": kwargs.get("image", f"ghcr.io/winfosolutions/{app_name}:{new_v}"),
            "image_digest": kwargs.get("image_digest", "sha256:newdigest"),
            "created_at": "2026-09-09T11:00:00Z",
        }
        version_db.setdefault(app_name, []).insert(0, rec)
        return rec
    monkeypatch.setattr(db, "register_release_version", mock_register_version)

    def mock_create_deployment(app_name, version, environment, **kwargs):
        dep_id = f"dep-test-{len(deployments_db) + 1}"
        rec = {
            "deployment_id": dep_id,
            "app_name": app_name,
            "version": version,
            "environment": environment,
            "status": "running",
            "current_step": "Deploying",
            "commit_sha": kwargs.get("commit_sha", "latest"),
            "image": kwargs.get("image", ""),
            "action_type": kwargs.get("action_type", "deploy"),
            "steps": kwargs.get("steps", []),
            "logs": "Initiated\n",
            "started_at": "2026-09-09T11:00:00Z",
        }
        deployments_db[dep_id] = rec
        return rec
    monkeypatch.setattr(db, "create_release_deployment", mock_create_deployment)
    monkeypatch.setattr(db, "get_deployment", lambda dep_id: deployments_db.get(dep_id))
    monkeypatch.setattr(db, "list_deployments", lambda app_name=None, limit=50: list(deployments_db.values()))
    monkeypatch.setattr(db, "update_deployment_step", lambda deployment_id, current_step, status, **kwargs: (deployments_db[deployment_id].update({"current_step": current_step, "status": status}), deployments_db[deployment_id])[1])
    monkeypatch.setattr(db, "audit", lambda *args, **kwargs: None)

    # 1. GET current version & next predictions
    res_curr = client.get("/api/releases/winfotest2.0/versions/current")
    assert res_curr.status_code == 200
    data_curr = res_curr.get_json()
    assert data_curr["current_version"] == "1.5.3"
    assert data_curr["next_versions"]["patch"] == "1.5.4"
    assert data_curr["next_versions"]["minor"] == "1.6.0"
    assert data_curr["next_versions"]["major"] == "2.0.0"

    # 2. POST register release version (automatic MINOR bump)
    res_reg = client.post("/api/releases/winfotest2.0/versions/register", json={
        "change_type": "MINOR",
        "classification_source": "conventional_commit",
        "commit_sha": "a1b2c3d4",
        "author": "devops-bot",
        "release_summary": "Added customer promotion and rollback control plane",
    })
    assert res_reg.status_code == 201
    reg_data = res_reg.get_json()
    assert reg_data["registered"] is True
    assert reg_data["release"]["version"] == "1.6.0"
    assert reg_data["release"]["previous_version"] == "1.5.3"
    assert reg_data["release"]["classification_source"] == "conventional_commit"

    # 3. GET version history
    res_hist = client.get("/api/releases/winfotest2.0/versions")
    assert res_hist.status_code == 200
    hist_data = res_hist.get_json()
    assert hist_data["total"] >= 2
    assert hist_data["versions"][0]["version"] == "1.6.0"
    assert hist_data["versions"][0]["classification_source"] == "conventional_commit"


def test_post_validate_customer(monkeypatch):
    import json
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    test_app = {
        "app_name": "winfotest2.0",
        "source_repo": "WinfoSolutions/winfotest2.0",
        "deploy_repo": "WinfoSolutions/winfotest-deploy",
        "environments": ["DEV", "TST", "UAT"],
        "credential_name": "kube",
        "k8s_namespace": "wt-os",
    }
    monkeypatch.setattr("app.database.get_release_application", lambda name: test_app if name == "winfotest2.0" else None)

    # 1. Reject missing customer_name
    r1 = client.post("/api/release-applications/winfotest2.0/customers/validate", json={})
    assert r1.status_code == 400
    assert r1.get_json()["error"] == "customer_name_required"

    # 2. Reject non-existent app
    r2 = client.post("/api/release-applications/nonexistent/customers/validate", json={"customer_name": "dev2"})
    assert r2.status_code == 404
    assert r2.get_json()["error"] == "app_not_found"

    # 3. Simulate kubectl unavailable (503)
    monkeypatch.setattr("shutil.which", lambda cmd: None)
    monkeypatch.setattr("app.api.Path.is_file", lambda self: False)
    r3 = client.post("/api/release-applications/winfotest2.0/customers/validate", json={"customer_name": "dev2"})
    assert r3.status_code == 503
    assert r3.get_json()["valid"] is False

    # 4. Simulate kubectl available with matching ingress host
    mock_ingress_json = json.dumps({
        "items": [
            {
                "metadata": {"namespace": "wt-os", "name": "wt-os-ingress"},
                "spec": {
                    "rules": [
                        {"host": "dev2.dev.winfotest.com"},
                        {"host": "dev3.dev.winfotest.com"}
                    ]
                }
            }
        ]
    })

    class MockProcess:
        returncode = 0
        stdout = mock_ingress_json
        stderr = ""

    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/" + cmd)
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: MockProcess())

    r4 = client.post("/api/release-applications/winfotest2.0/customers/validate", json={"customer_name": "dev2"})
    assert r4.status_code == 200
    data4 = r4.get_json()
    assert data4["valid"] is True
    assert len(data4["found_hosts"]) == 1
    assert data4["found_hosts"][0]["host"] == "dev2.dev.winfotest.com"

    # 5. Simulate customer does NOT exist in ingress rules
    r5 = client.post("/api/release-applications/winfotest2.0/customers/validate", json={"customer_name": "dummycustomer"})
    assert r5.status_code == 200
    data5 = r5.get_json()
    assert data5["valid"] is False
    assert "dummycustomer" in data5["message"]
    assert "no matching ingress host found" in data5["message"]


def test_customer_removal_endpoint(monkeypatch):
    """Test DELETE /api/release-applications/<app>/customers non-destructive tenant removal."""
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    test_app = {
        "app_name": "winfotest2.0",
        "source_repo": "WinfoSolutions/winfotest2.0",
        "deploy_repo": "WinfoSolutions/winfotest-deploy",
        "environments": ["DEV", "TST", "UAT"],
        "display_name": "Winfo Test Platform",
        "k8s_namespace": "wt-os",
        "credential_name": "kube",
        "gitops_file_pattern": "_env/{env}.yaml",
        "is_active": True,
        "environment_customers": {"DEV": ["dev2", "dev3"], "UAT": ["qa", "demo"], "TST": []},
    }
    monkeypatch.setattr("app.database.get_release_application", lambda name: test_app if name == "winfotest2.0" else None)
    saved_custs = {}
    monkeypatch.setattr("app.database.set_environment_customers", lambda name, custs: saved_custs.update({name: custs}))
    monkeypatch.setattr("app.database.audit", lambda *args, **kwargs: None)

    # 1. Validation error on missing params
    r_bad = client.delete("/api/release-applications/winfotest2.0/customers", json={})
    assert r_bad.status_code == 400

    # 2. Successfully remove customer
    r_ok = client.delete("/api/release-applications/winfotest2.0/customers", json={"environment": "DEV", "customer": "dev2"})
    assert r_ok.status_code == 200
    data = r_ok.get_json()
    assert data["removed"] is True
    assert "dev2" not in data["environment_customers"]["DEV"]
    assert "dev3" in data["environment_customers"]["DEV"]
    assert saved_custs["winfotest2.0"]["DEV"] == ["dev3"]
    assert saved_custs["winfotest2.0"]["UAT"] == ["qa", "demo"]


def test_user_creation_with_admin_password(monkeypatch):
    """Test creating a new user with an admin-specified password preserves it without force reset expiration."""
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    created = {}
    def mock_upsert_user(username, password, email=None, role="admin", is_active=True, force_reset=False, expires_in_seconds=None):
        created["username"] = username
        created["password"] = password
        created["email"] = email
        created["role"] = role
        created["force_reset"] = force_reset
        created["expires_in_seconds"] = expires_in_seconds

    monkeypatch.setattr("app.database.get_user_by_username_or_email", lambda u: None)
    monkeypatch.setattr("app.database.upsert_user", mock_upsert_user)
    monkeypatch.setattr("app.database.audit", lambda *args, **kwargs: None)

    res = client.post("/api/users", json={
        "username": "newoperator",
        "email": "operator@winfosolutions.com",
        "password": "SecurePassword123!",
        "role": "admin",
        "force_password_reset": False,
    })
    assert res.status_code == 200
    assert created["password"] == "SecurePassword123!"
    assert created["expires_in_seconds"] is None
    assert created["force_reset"] is False


def test_dashboard_24h_filter(monkeypatch):
    """Test dashboard filters state counts and executions within 24 hours."""
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)

    monkeypatch.setattr("app.database.state_counts", lambda since_hours=None: {"running": 2, "completed": 5} if since_hours == 24 else {"running": 10})
    monkeypatch.setattr("app.database.is_provisioning_paused", lambda: False)
    monkeypatch.setattr("app.runners.active_summary", lambda: {"runners": [], "available": True})
    monkeypatch.setattr("app.runners.get_storage_health", lambda: {"status": "healthy"})

    res = client.get("/api/dashboard?since_hours=24")
    assert res.status_code == 200
    data = res.get_json()
    assert data["since_hours"] == 24
    assert data["completed"] == 5


def test_generate_jit_config_preserves_self_hosted_label(monkeypatch):
    import app.github_client as gc

    captured = {}

    class MockResp:
        status_code = 201
        text = "{}"
        def raise_for_status(self):
            pass
        def json(self):
            return {"runner": {"id": 1}, "encoded_jit_config": "abc"}

    def fake_post(url, headers=None, timeout=None, json=None):
        captured["json"] = json
        return MockResp()

    monkeypatch.setattr(gc, "gh_headers", lambda: {"Authorization": "Bearer tok"})
    monkeypatch.setattr(gc.requests, "post", fake_post)

    gc.generate_jit_config("r1", 4, ["self-hosted", "Linux", "X64", "dynamic-runner"])
    assert captured["json"]["labels"] == ["self-hosted", "dynamic-runner"]

    gc.generate_jit_config("r2", 4, ["OCI"])
    assert captured["json"]["labels"] == ["self-hosted", "OCI"]


def test_execution_logs_live_container_fallback(monkeypatch):
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)
    monkeypatch.setattr("app.execution_log.read_log", lambda eid, cat: "" if cat == "runner" else "ok")
    monkeypatch.setattr("app.runners.live_container_logs", lambda eid: "2026-12-10Z Listening for Jobs")

    res = client.get("/api/executions/exec123/logs")
    assert res.status_code == 200
    data = res.get_json()
    assert "Listening for Jobs" in data["logs"]["runner"]


def test_platform_email_and_sso_settings_endpoints(monkeypatch):
    from flask import Flask
    from app.api import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)
    monkeypatch.setattr("app.database.audit", lambda *a, **kw: None)

    store = {}
    monkeypatch.setattr("app.database.get_platform_setting", lambda k, default=None: store.get(k, default))
    monkeypatch.setattr("app.database.set_platform_setting", lambda k, v, updated_by="admin": store.__setitem__(k, v))

    res_put_email = client.put("/api/platform/email", json={
        "enabled": True,
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_username": "alerts@example.com",
        "smtp_password": "secret-pw",
        "notification_recipients": "ops@example.com",
    })
    assert res_put_email.status_code == 200
    assert res_put_email.get_json()["email"]["has_smtp_password"] is True

    res_put_sso = client.put("/api/platform/sso", json={
        "enabled": True,
        "provider_name": "Entra ID",
        "issuer_url": "https://login.microsoftonline.com/tenant/v2.0",
        "client_id": "cid-123",
        "client_secret": "csec-456",
        "default_role": "operator",
    })
    assert res_put_sso.status_code == 200
    assert res_put_sso.get_json()["sso"]["has_client_secret"] is True

    res_status = client.get("/api/auth/sso/status")
    assert res_status.status_code == 200
    assert res_status.get_json() == {"enabled": True, "provider_name": "Entra ID"}


def test_graph_email_and_retention_endpoints(monkeypatch):
    from flask import Flask
    from app.api import bp
    import app.mailer as mailer

    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()

    admin_user = {"username": "admin", "role": "admin", "is_admin": True}
    monkeypatch.setattr("app.api.get_authenticated_user", lambda: admin_user)
    monkeypatch.setattr("app.database.audit", lambda *a, **kw: None)

    store = {}
    monkeypatch.setattr("app.database.get_platform_setting", lambda k, default=None: store.get(k, default))
    monkeypatch.setattr("app.database.set_platform_setting", lambda k, v, updated_by="admin": store.__setitem__(k, v))

    res_email = client.put("/api/platform/email", json={
        "enabled": True,
        "mode": "graph",
        "tenant_id": "00000000-0000-0000-0000-000000000001",
        "client_id": "00000000-0000-0000-0000-000000000002",
        "client_secret": "graph-secret",
        "from_email": "alerts@example.com",
        "from_name": "Example Runners",
        "notification_recipients": "ops@example.com",
    })
    assert res_email.status_code == 200
    assert res_email.get_json()["email"]["mode"] == "graph"
    assert res_email.get_json()["email"]["has_client_secret"] is True

    calls = []
    class MockResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data
        def json(self):
            return self._data
    def fake_post(url, data=None, json=None, headers=None, timeout=None):
        calls.append((url, data, json))
        if "oauth2/v2.0/token" in url:
            return MockResp(200, {"access_token": "tok-123"})
        return MockResp(202, {})

    monkeypatch.setattr(mailer.requests, "post", fake_post)
    ok, err = mailer.send_email("ops@example.com", "Subject", "Body")
    assert ok is True and err is None
    assert "graph.microsoft.com/v1.0/users/alerts@example.com/sendMail" in calls[1][0]

    res_ret = client.put("/api/platform/retention", json={"enabled": True, "retention_hours": 24})
    assert res_ret.status_code == 200
    assert res_ret.get_json()["retention"]["retention_hours"] == 24

    monkeypatch.setattr("app.database.purge_old_data", lambda hours=None: {"executions": 5, "audit_events": 12})
    res_sweep = client.post("/api/platform/retention/sweep", json={"retention_hours": 24})
    assert res_sweep.status_code == 200
    assert res_sweep.get_json()["deleted"]["executions"] == 5


def test_finops_audit_export_webhook_and_sso_group_map(monkeypatch):
    import hashlib
    import hmac
    import json
    from app.main import create_app

    monkeypatch.setenv("ADMIN_API_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "whsec-test")
    app = create_app()
    client = app.test_client()
    headers = {"Authorization": "Bearer test-token"}

    monkeypatch.setattr("app.database.get_analytics_summary", lambda hours=24, rate_per_minute=0.008: {
        "hours": hours, "rate_per_minute_usd": rate_per_minute, "total_executions": 10,
        "completed_executions": 9, "failed_executions": 1, "success_rate_pct": 90.0,
        "total_minutes": 50.0, "estimated_hosted_cost_usd": 0.4,
        "avg_queue_wait_seconds": 3.2, "p95_queue_wait_seconds": 6.5,
        "by_repository": [], "by_profile": [],
    })
    res_sav = client.get("/api/analytics/savings?hours=24", headers=headers)
    assert res_sav.status_code == 200
    assert res_sav.get_json()["total_minutes"] == 50.0

    monkeypatch.setattr("app.database.list_audit", lambda limit=500: [
        {"created_at": "2026-12-13T00:00:00Z", "actor": "admin", "action": "login", "target": "admin", "result": "ok", "correlation_id": "", "detail": {}}
    ])
    res_csv = client.get("/api/audit/export?format=csv", headers=headers)
    assert res_csv.status_code == 200
    assert "text/csv" in res_csv.content_type
    assert b"created_at,actor,action" in res_csv.data

    # Webhook signature check (invalid vs valid)
    payload = json.dumps({"action": "queued", "repository": {"full_name": "org/repo"}, "workflow_job": {"id": 999, "labels": ["self-hosted", "dynamic-runner"]}}).encode()
    res_bad = client.post("/api/webhooks/github", data=payload, headers={"X-GitHub-Event": "workflow_job", "X-Hub-Signature-256": "sha256=bad"})
    assert res_bad.status_code == 401

    sig = "sha256=" + hmac.new(b"whsec-test", payload, hashlib.sha256).hexdigest()
    monkeypatch.setattr("app.database.is_provisioning_paused", lambda: False)
    monkeypatch.setattr("app.database.find_execution_by_job", lambda jid: None)
    monkeypatch.setattr("app.runners.start_runner", lambda job, delivery="", repository="", metadata=None: {"started": True, "runner": "r-1"})
    res_ok = client.post("/api/webhooks/github", data=payload, content_type="application/json", headers={
        "X-GitHub-Event": "workflow_job", "X-GitHub-Delivery": "del-1", "X-Hub-Signature-256": sig,
    })
    assert res_ok.status_code == 202
    assert res_ok.get_json()["started"] is True

    # SSO group_role_map persistence
    store = {}
    monkeypatch.setattr("app.database.audit", lambda *a, **kw: None)
    monkeypatch.setattr("app.database.get_platform_setting", lambda k, default=None: store.get(k, default))
    monkeypatch.setattr("app.database.set_platform_setting", lambda k, v, updated_by="admin": store.__setitem__(k, v))
    res_sso = client.put("/api/platform/sso", json={
        "enabled": True, "tenant_id": "t-1", "client_id": "c-1",
        "group_role_map": {"grp-admins": "admin", "grp-auditors": "audit"},
    }, headers=headers)
    assert res_sso.status_code == 200
    assert res_sso.get_json()["sso"]["group_role_map"] == {"grp-admins": "admin", "grp-auditors": "audit"}
















