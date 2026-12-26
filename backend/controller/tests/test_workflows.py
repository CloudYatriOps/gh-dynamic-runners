import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO / ".github" / "workflows"
RUNTIME_PATHS = [".github", "infra", "config", "runner", "frontend/src", "backend/controller/app", "backend/controller/Dockerfile"]
FORBIDDEN = re.compile(r"(?i)winfo|/home/oci|\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(workflow):
    return workflow.get("on") or workflow[True]


def test_exactly_two_operational_workflows():
    assert sorted(p.name for p in WORKFLOWS.glob("*.y*ml")) == ["build.yml", "deploy.yml"]


def test_deploy_supports_pr_merge_autodeploy_and_manual_protected_deploy():
    deploy = _load("deploy.yml")
    triggers = _triggers(deploy)
    assert set(triggers) == {"workflow_dispatch", "workflow_run"}
    assert triggers["workflow_run"]["workflows"] == ["Build"]
    assert triggers["workflow_run"]["branches"] == ["main"]
    assert triggers["workflow_run"]["types"] == ["completed"]
    assert deploy["jobs"]["deploy"]["environment"] == "production"
    assert "build_run_id" in triggers["workflow_dispatch"]["inputs"]
    assert deploy["jobs"]["deploy"]["permissions"].get("packages") == "read"
    host = deploy["jobs"]["deploy-host"]
    assert host["environment"] == "production" and host["runs-on"] == ["self-hosted", "Actions"] and host["permissions"].get("packages") == "read"
    assert "inputs.mode == 'ssh'" in deploy["jobs"]["deploy"]["if"]
    assert "inputs.mode == 'host-runner'" in host["if"]
    assert "vars.DEPLOY_MODE" in deploy["jobs"]["deploy"]["if"]
    assert "vars.DEPLOY_MODE" in host["if"]


def test_build_never_deploys_and_publishes_only_on_main_or_explicit_request():
    text = (WORKFLOWS / "build.yml").read_text(encoding="utf-8")
    build = _load("build.yml")
    assert set(_triggers(build)) == {"pull_request", "push", "workflow_dispatch"}
    assert _triggers(build)["push"]["branches"] == ["main"]
    assert _triggers(build)["workflow_dispatch"]["inputs"]["publish"]["default"] is False
    publish = build["jobs"]["images"]["env"]["PUBLISH"]
    assert "refs/heads/main" in publish and "pull_request" not in publish
    for forbidden in ("ssh ", "StrictHostKeyChecking", "environment:", ":latest", "gh release", "git tag", "git push"):
        assert forbidden not in text, forbidden
    assert build["jobs"]["validate"]["permissions"] if "permissions" in build["jobs"]["validate"] else True
    assert build["permissions"] == {"contents": "read"}


def test_every_action_is_pinned_to_a_commit():
    for workflow in WORKFLOWS.glob("*.y*ml"):
        for use in re.findall(r"^\s*-?\s*uses:\s*(\S+)", workflow.read_text(encoding="utf-8"), re.M):
            assert re.search(r"@[0-9a-f]{40}$", use), f"{workflow.name}: {use} is not pinned to a commit SHA"


def test_deployment_never_builds_or_destroys_on_the_host():
    paths = [WORKFLOWS / "deploy.yml", REPO / "infra/scripts/remote-deploy.sh", REPO / "infra/scripts/existing-host-deploy.sh", REPO / "infra/docker/docker-compose.yml", REPO / "infra/docker/docker-compose.existing-host.yml"]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for forbidden in ("docker build", "compose build", "docker system prune", "volume prune", "container prune", "docker rm", "StrictHostKeyChecking no", "--force-recreate", "volume rm", "compose down", "--remove-orphans"):
            assert forbidden not in text, f"{path.name}: {forbidden}"
    compose = yaml.safe_load((REPO / "infra/docker/docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        assert "build" not in service, name


def test_compose_exposes_only_the_proxy():
    compose = yaml.safe_load((REPO / "infra/docker/docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["caddy"]["ports"] == ["${PROXY_HTTP_PORT:-80}:80", "${PROXY_HTTPS_PORT:-443}:443"]
    for name in ("controller", "postgres"):
        assert "ports" not in services[name], name
    assert services["controller"]["pull_policy"] == "never"
    assert "@sha256" not in services["controller"]["image"] and "CONTROLLER_IMAGE" in services["controller"]["image"]
    for name, service in services.items():
        assert service.get("security_opt") == ["no-new-privileges:true"], name
    assert services["caddy"]["user"] == "10002:10002" and services["postgres"]["user"] == "70:70"


def test_runtime_files_contain_no_organisation_specific_values():
    offenders = []
    for root in RUNTIME_PATHS:
        base = REPO / root
        files = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if FORBIDDEN.search(line):
                    offenders.append(f"{path.relative_to(REPO)}:{number}: {line.strip()[:90]}")
    assert not offenders, "\n".join(offenders)


def test_runner_template_loads_with_the_values_the_deploy_script_renders(monkeypatch, tmp_path):
    from app.platform_config import ConfigError, load_platform_config

    template = (REPO / "config/runners.example.yml").read_text(encoding="utf-8")
    image = "ghcr.io/acme/tools-runner@sha256:" + "a" * 64
    rendered = template.replace("${RUNNER_IMAGE}", image).replace("${RUNNER_GROUP}", "Default")
    path = tmp_path / "runners.yml"
    path.write_text(rendered, encoding="utf-8")
    cfg = load_platform_config(str(path), "/srv/host-home")
    assert cfg.profiles["base"].image == image and cfg.profiles["base"].runner_group == "Default"
    assert cfg.profiles["base"].docker_socket is False and cfg.profiles["base"].app_token is False

    raw = tmp_path / "raw.yml"
    raw.write_text(template, encoding="utf-8")
    monkeypatch.delenv("RUNNER_IMAGE", raising=False)
    try:
        load_platform_config(str(raw), "/srv/host-home")
    except ConfigError as exc:
        assert "RUNNER_" in str(exc)
    else:
        raise AssertionError("an unrendered template must not load")


def test_the_generated_bundle_contains_everything_compose_and_the_deploy_script_use(tmp_path):
    import shutil
    import subprocess

    bash = shutil.which("bash")
    if not bash:
        import pytest
        pytest.skip("bash is required")
    subprocess.run([bash, "infra/scripts/make-bundle.sh", str(tmp_path).replace("\\", "/")], cwd=REPO, check=True)
    for expected in ("docker-compose.yml", "Caddyfile", "runners.template.yml", "frontend/src/index.html", "frontend/src/app.js", "infra/scripts/remote-deploy.sh"):
        assert (tmp_path / expected).is_file(), expected
    compose = yaml.safe_load((tmp_path / "docker-compose.yml").read_text(encoding="utf-8"))
    for service in compose["services"].values():
        for volume in service.get("volumes", []):
            source = str(volume).split(":")[0]
            if source.startswith("./") and "${" not in source and not source.endswith(("secrets", "config", "caddy-data", "caddy-config")):
                assert (tmp_path / source[2:]).exists(), f"{source} is not in the bundle"
    script = (tmp_path / "infra/scripts/remote-deploy.sh").read_text(encoding="utf-8")
    assert "runners.template.yml" in script and "docker-compose.yml" in script
    rendered = (tmp_path / "runners.template.yml").read_text(encoding="utf-8")
    assert "${RUNNER_IMAGE}" in rendered and "${RUNNER_GROUP}" in rendered


def test_the_deployment_guide_names_only_things_that_exist():
    guide = (REPO / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    deploy = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    script = (REPO / "infra/scripts/remote-deploy.sh").read_text(encoding="utf-8")
    for name in ("DEPLOY_SSH_PRIVATE_KEY", "DEPLOY_KNOWN_HOSTS", "GH_APP_PRIVATE_KEY", "INITIAL_ADMIN_PASSWORD"):
        assert f"secrets.{name}" in deploy, name
    for name in ("DEPLOY_HOST", "DEPLOY_USER", "DEPLOY_PORT", "DEPLOY_PATH", "APP_DOMAIN", "ACME_EMAIL", "GH_APP_ID", "GH_APP_INSTALLATION_ID", "RUNNER_GROUP"):
        assert f"vars.{name}" in deploy, name
    documented = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", guide))
    used = set(re.findall(r"(?:secrets|vars)\.([A-Z][A-Z0-9_]+)", deploy))
    assert used <= documented, used - documented
    for path in re.findall(r"`(\.github/workflows/[a-z.]+|infra/scripts/[a-z.-]+)`", guide):
        assert (REPO / path).is_file(), path
    for word in ("state/secrets.env", "backups/", "state/deployments.log", "pull_policy: never", "runners.template.yml"):
        assert word in script or word in (REPO / "infra/docker/docker-compose.yml").read_text(encoding="utf-8"), word
    readme = (REPO / "README.md").read_text(encoding="utf-8").lower()
    for stale in ("8888", "nginx", "winfo", "/home/oci", "controller_github_app", "winfo_gh_pat", "render-env"):
        assert stale not in readme, stale
        assert stale in ("8888",) or stale not in guide.lower(), stale
    assert "winfo" not in guide.lower()
    for doc in (REPO / "docs").glob("*.md"):
        text = doc.read_text(encoding="utf-8")
        for gone in ("GITHUB_APP.md", "PREREQUISITES.md", "OPERATIONS.md", "TROUBLESHOOTING.md", "RELEASE_CHECKPOINTS.md", "release.yml", "validate.yml", "build-runner-images.yml"):
            assert gone not in text, f"{doc.name} references {gone}"


def test_a_fresh_fork_renders_only_its_own_names(tmp_path):
    import shutil
    import subprocess

    repo, owner, domain, deploy_path = "acme-labs/ci-runners", "acme-labs", "runners.acme-labs.example", "/srv/ci-runners"
    sha, digest_a, digest_b = "f" * 40, "sha256:" + "a" * 64, "sha256:" + "b" * 64
    build = (WORKFLOWS / "build.yml").read_text(encoding="utf-8")
    deploy = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    for text in (build, deploy):
        assert "ghcr.io/winfo" not in text.lower()
        assert not re.search(r"ghcr\.io/(?!example/)[a-z0-9-]+/", text), "a fixed GHCR namespace is hardcoded"
    assert "github_repository" in build.lower() and "ghcr.io/" not in deploy
    base = f"ghcr.io/{repo}"
    controller, runner = f"{base}-controller@{digest_a}", f"{base}-runner@{digest_b}"

    bash = shutil.which("bash")
    if not bash:
        import pytest
        pytest.skip("bash is required")
    subprocess.run([bash, "infra/scripts/make-bundle.sh", str(tmp_path).replace("\\", "/")], cwd=REPO, check=True)
    template = (tmp_path / "runners.template.yml").read_text(encoding="utf-8")
    rendered = template.replace("${RUNNER_IMAGE}", runner).replace("${RUNNER_GROUP}", "ci-pool")
    assert "${" not in rendered.replace("${HOST_HOME}", "")
    (tmp_path / "runners.yml").write_text(rendered, encoding="utf-8")
    from app.platform_config import load_platform_config
    cfg = load_platform_config(str(tmp_path / "runners.yml"), f"{deploy_path}/host-home")
    assert cfg.profiles["base"].image == runner and cfg.profiles["base"].runner_group == "ci-pool"
    assert cfg.credentials["git"].source == f"{deploy_path}/host-home/.gitconfig"

    env = {
        "CONTROLLER_IMAGE": controller, "RUNNER_IMAGE": runner, "RUNNER_GROUP": "ci-pool", "GITHUB_ORG": owner,
        "GITHUB_ORG_URL": f"https://github.com/{owner}", "APP_DOMAIN": domain, "ACME_EMAIL": "ops@acme-labs.example",
        "HOST_HOME": f"{deploy_path}/host-home", "CONTROLLER_GIT_SHA": sha,
    }
    script = (tmp_path / "infra/scripts/remote-deploy.sh").read_text(encoding="utf-8")
    for key, value in env.items():
        assert f'echo "{key}=' in script or key in ("GITHUB_ORG_URL",), key
    assert 'echo "GITHUB_ORG_URL=https://github.com/$GITHUB_OWNER"' in script
    blob = "\n".join(f"{k}={v}" for k, v in env.items()) + "\n" + (tmp_path / "docker-compose.yml").read_text(encoding="utf-8") + (tmp_path / "Caddyfile").read_text(encoding="utf-8")
    assert "winfo" not in blob.lower() and "/home/oci" not in blob and "8888" not in blob
    assert owner in blob and domain in blob and controller in blob


def test_both_deploy_paths_verify_the_build_run_with_the_tested_verifier_before_using_its_commit():
    deploy = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text(encoding="utf-8"))
    for name in ("deploy", "deploy-host"):
        steps = deploy["jobs"][name]["steps"]
        runs = [step.get("run", "") for step in steps]
        verify = next(i for i, run in enumerate(runs) if "infra/scripts/verify_build.py" in run)
        checkout_sha = next(i for i, step in enumerate(steps) if "checkout" in step.get("uses", "") and "verify.outputs.sha" in str(step.get("with", {})))
        assert verify < checkout_sha, name
    text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    assert "BUILD_RUN_ID" in text and "gh run download" not in text and "jq -e --arg repo" not in text


def test_existing_host_mode_never_removes_containers_or_touches_the_database_container():
    script = (REPO / "infra/scripts/existing-host-deploy.sh").read_text(encoding="utf-8")
    for forbidden in ("docker rm", "docker kill", "prune", "volume", "docker rmi", "compose down", "pg_restore", "DROP ", "docker restart", "--force-recreate"):
        assert forbidden not in script, forbidden
    assert script.count("docker stop ") == 1 and 'docker stop "$name"' in script
    assert 'for name in "$OLD_CONTROLLER" "$OLD_FRONTEND"' in script
    assert "--no-deps controller caddy" in script
    overlay = yaml.safe_load((REPO / "infra/docker/docker-compose.existing-host.yml").read_text(encoding="utf-8").replace("!reset", "").replace("!override", ""))
    assert overlay["services"]["postgres"]["profiles"] == ["bundled-database"]
    assert overlay["networks"]["existing"]["external"] is True
    external = (REPO / "infra/docker/Caddyfile.external").read_text(encoding="utf-8")
    assert "auto_https off" in external and "{$APP_DOMAIN}" not in external
