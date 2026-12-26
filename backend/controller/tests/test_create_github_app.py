import importlib.util
import json
from pathlib import Path
import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "infra" / "scripts" / "create-github-app.py"


def _load():
    spec = importlib.util.spec_from_file_location("create_github_app", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_manifest_defaults_and_hook_disabled():
    mod = _load()
    m = mod.build_manifest("dynamic-runners-example", "https://runners.example.com/", "http://127.0.0.1:9999/callback", False, False)
    assert m["url"] == "https://runners.example.com"
    assert m["hook_attributes"] == {"url": "https://runners.example.com", "active": False}
    assert m["default_permissions"] == {
        "organization_self_hosted_runners": "write",
        "actions": "read",
        "metadata": "read",
    }
    assert "administration" not in m["default_permissions"]
    assert m["default_events"] == []


def test_build_manifest_optional_permissions():
    mod = _load()
    m = mod.build_manifest("my-app", "https://runners.example.com", "http://127.0.0.1:9999/callback", True, True)
    assert m["default_permissions"] == {
        "organization_self_hosted_runners": "write",
        "actions": "write",
        "metadata": "read",
        "contents": "read",
        "pull_requests": "read",
    }


def test_validate_app_url_and_sanitize_name():
    mod = _load()
    assert mod.validate_app_url("https://runners.example.com/") == "https://runners.example.com"
    for bad in ("runners.example.com", "https://<your-domain>", "ftp://example.com", ""):
        with pytest.raises(ValueError):
            mod.validate_app_url(bad)
    long_name = mod.sanitize_app_name("dynamic-runners-with-an-extremely-long-organization-name")
    assert len(long_name) <= mod.MAX_APP_NAME_LENGTH
    assert not long_name.endswith("-")


def test_render_start_page_escapes_manifest_and_action():
    mod = _load()
    m = mod.build_manifest("my-app", "https://runners.example.com", "http://127.0.0.1:9999/callback", False, False)
    html_bytes = mod.render_start_page("https://github.com/organizations/acme/settings/apps/new?state=abc", m)
    text = html_bytes.decode("utf-8")
    assert "method='post'" in text
    assert "https://github.com/organizations/acme/settings/apps/new?state=abc" in text
    assert "hook_attributes" in text
    assert json.dumps(m) not in text  # must be HTML-escaped inside the attribute
