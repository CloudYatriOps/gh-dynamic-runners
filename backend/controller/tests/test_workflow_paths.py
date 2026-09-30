import re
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
