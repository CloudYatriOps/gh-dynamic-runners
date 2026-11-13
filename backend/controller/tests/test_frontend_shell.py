import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
HTML = (SRC / "index.html").read_text(encoding="utf-8")
JS = (SRC / "app.js").read_text(encoding="utf-8")


def test_a_boot_screen_is_in_the_initial_html_and_login_starts_hidden():
    assert 'id="boot-screen"' in HTML
    assert re.search(r'id="login-view"[^>]*\bhidden\b', HTML)
    assert "hideBootScreen" in JS


def test_web_fonts_cannot_block_the_first_paint():
    stylesheets = [tag for tag in re.findall(r"<link[^>]+>", re.sub(r"<noscript>.*?</noscript>", "", HTML, flags=re.S)) if "fonts.googleapis.com/css" in tag]
    assert stylesheets
    for tag in stylesheets:
        if "rel=\"stylesheet\"" in tag:
            assert 'media="print"' in tag and "onload" in tag, f"render-blocking font stylesheet: {tag}"


def test_the_login_screen_has_no_theme_switch():
    login = HTML[HTML.index('id="login-view"'):HTML.index("<!-- Password Reset Modal -->")]
    assert "icon-btn" not in login and "theme" not in login.lower()


def test_every_page_gets_a_title_and_subtitle():
    assert 'id="page-title"' in HTML and 'id="page-desc"' in HTML
    meta = JS[JS.index("const PAGE_META = {"):]
    meta = meta[:meta.index("\n};")]
    for page in ("dashboard", "runners", "executions", "releases", "applications", "config", "users", "cleanup", "audit", "docs"):
        assert re.search(rf"{page}: \{{ title: '[^']+', desc: '[^']+' \}}", meta), page


def test_the_header_health_indicator_is_computed_not_hardcoded():
    assert "refreshHealthIndicator" in JS and "summarizeHealth" in JS
    indicator = HTML[HTML.index('id="system-status-indicator"'):]
    assert "Controller: ok, Docker: ok, GitHub App: ok" not in indicator[:400]


def test_no_raw_underscore_status_and_no_native_dialogs():
    assert "replace(/_/g, ' ')" in JS[JS.index("const pill ="):JS.index("const pill =") + 200]
    assert not re.search(r"(?<![\w.])(confirm|alert)\(", JS)


CSS = (SRC / "style.css").read_text(encoding="utf-8")
API = (SRC.parents[1] / "backend" / "controller" / "app" / "api.py").read_text(encoding="utf-8")


def test_buttons_respond_to_a_click_on_their_icon_or_label():
    listeners = [part for part in JS.split("document.addEventListener(")[1:] if part.startswith("'click'")]
    assert any("const clicked = event.target.closest('button, a, [role=\"button\"]') || event.target;" in part for part in listeners)
    for listener in listeners:
        assert ".target.id ===" not in listener and ".target.dataset." not in listener


def test_user_and_password_controls_call_endpoints_that_exist():
    toggle = JS[JS.index("const toggleUserBtn"):JS.index("const delUserBtn")]
    assert "/toggle" not in toggle and "method: 'PUT'" in toggle and "is_active: !currentActive" in toggle
    for route, call in (
        ('@bp.put("/api/users/<username>")', "api(`/api/users/${encodeURIComponent(username)}`, {"),
        ('@bp.post("/api/auth/forgot-password")', "api('/api/auth/forgot-password'"),
        ('@bp.post("/api/auth/reset-password-confirm")', "api('/api/auth/reset-password-confirm'"),
        ('@bp.post("/api/auth/logout")', "api('/api/auth/logout'"),
    ):
        assert route in API and call in JS, route


def test_static_markup_has_unique_ids_and_no_orphan_dialog():
    ids = re.findall(r'\bid="([^"]+)"', HTML)
    assert sorted({i for i in ids if ids.count(i) > 1}) == []
    assert "trigger-release-modal" not in HTML and "nav-runners-badge" not in HTML
    for generated in ("btn-open-add-profile", "btn-open-add-cred"):
        assert JS.count(f'id="{generated}"') == 1, generated


def test_sign_out_stays_reachable_on_small_screens_and_design_tokens_are_defined():
    assert not re.search(r"\.sidebar-foot\s*\{[^}]*display:\s*none", CSS)
    for token in sorted(set(re.findall(r"var\((--[a-z0-9-]+)", CSS + JS + HTML))):
        assert f"{token}:" in CSS, f"{token} is used but never defined"


def test_secrets_typed_into_dialogs_are_cleared_when_they_close():
    close = JS[JS.index("function closeOverlay(el)"):JS.index("function visibleOverlays()")]
    assert 'input[type="password"], [data-secret]' in close and "selectedCredContent = null" in close
    assert "data-secret" in HTML[HTML.index('id="admin-reset-pwd-temp"'):][:200]
