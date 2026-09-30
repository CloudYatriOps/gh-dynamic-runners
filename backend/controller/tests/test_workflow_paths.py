import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO / ".github" / "workflows"


def _build_steps(text):
    steps = re.split(r"\n\s*-\s+(?:name|uses|id):", text)
    return [s for s in steps if "docker/build-push-action" in s]


def _with_value(step, key):
    match = re.search(rf"^\s+{key}:\s*(.+?)\s*$", step, re.M)
    return match.group(1) if match else None


def test_docker_build_steps_point_at_existing_files():
    checked = 0
    for workflow in sorted(WORKFLOWS.glob("*.y*ml")):
        for step in _build_steps(workflow.read_text(encoding="utf-8")):
            context = _with_value(step, "context") or "."
            dockerfile = _with_value(step, "file") or f"{context}/Dockerfile"
            if "${{" in context or "${{" in dockerfile:
                continue
            assert (REPO / context).is_dir(), f"{workflow.name}: build context {context} does not exist"
            assert (REPO / dockerfile).is_file(), f"{workflow.name}: Dockerfile {dockerfile} does not exist"
            checked += 1
    assert checked, "expected at least one docker build step to validate"


def test_release_build_context_contains_what_the_controller_dockerfile_copies():
    release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    step = _build_steps(release)[0]
    context = REPO / _with_value(step, "context")
    dockerfile = (REPO / _with_value(step, "file")).read_text(encoding="utf-8")
    for source in re.findall(r"^COPY\s+(?!--)(\S+)\s+\S+\s*$", dockerfile, re.M):
        assert (context / source).exists(), f"COPY {source} is not inside build context {context}"


def test_gha_cache_export_cannot_fail_the_build():
    for workflow in sorted(WORKFLOWS.glob("*.y*ml")):
        for step in _build_steps(workflow.read_text(encoding="utf-8")):
            cache_to = _with_value(step, "cache-to")
            if cache_to and "type=gha" in cache_to:
                assert "ignore-error=true" in cache_to, f"{workflow.name}: a cache export failure would fail the image build"


def _embedded_script(step_name, filename):
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    start = text.index(f"cat << 'EOF' > {filename}")
    body = text[start:text.index("\n          EOF\n", start)].split("\n")[1:]
    return "\n".join(line[10:] for line in body)


def _run_embedded(script, tmp_path, **env):
    path = tmp_path / "step.py"
    path.write_text(script, encoding="utf-8")
    base = {k: v for k, v in os.environ.items() if not k.startswith(("GHA_", "ADMIN_"))}
    base.update(APP_NAME="app", VERSION="0.0.8", IMAGE="ghcr.io/o/app:0.0.8", DIGEST="sha256:abc", **env)
    return subprocess.run([sys.executable, str(path)], env=base, capture_output=True, text=True, timeout=60)


def test_artifact_registration_skips_without_a_reachable_controller(tmp_path):
    script = _embedded_script("Update GHA Control Plane", "update_artifact.py")
    for env in ({"GHA_URL": "http://127.0.0.1:8889", "ADMIN_TOKEN": "t"}, {"GHA_URL": "https://controller.invalid", "ADMIN_TOKEN": ""}):
        result = _run_embedded(script, tmp_path, **env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "was NOT registered" in result.stdout


def test_artifact_registration_still_fails_when_a_configured_controller_is_unreachable(tmp_path):
    script = _embedded_script("Update GHA Control Plane", "update_artifact.py")
    result = _run_embedded(script, tmp_path, GHA_URL="https://controller.invalid", ADMIN_TOKEN="t")
    assert result.returncode == 1
    assert "Failed to update GHA control plane" in result.stdout
