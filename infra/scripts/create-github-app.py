#!/usr/bin/env python3
"""Create a GitHub App for Dynamic Runners using the official Manifest flow.

GitHub does not provide a REST API to create a GitHub App directly from a token
or `gh` CLI. This script automates everything except the single browser click
to confirm App creation: it starts a temporary localhost callback server,
pre-fills the exact required permissions in GitHub's manifest form, exchanges
the one-time code for the App ID and RSA private key, writes the PEM file with
mode 600, and optionally uploads GH_APP_ID and GH_APP_PRIVATE_KEY via `gh`.

Zero third-party dependencies. Zero hardcoded organizations or domains.

Usage:
    python3 infra/scripts/create-github-app.py \\
        --org <your-org> \\
        --app-url https://runners.example.com \\
        [--repo <your-org>/<your-repo>] \\
        [--name dynamic-runners-<your-org>] \\
        [--with-releases] \\
        [--with-activity] \\
        [--output ./github-app.pem] \\
        [--set-gh-secrets]
"""
import argparse
import html
import http.server
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

MAX_APP_NAME_LENGTH = 34


def validate_app_url(app_url: str) -> str:
    value = app_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"--app-url must be a valid http(s) URL (got: {app_url!r})")
    if any(ch in value for ch in "<> \t\r\n"):
        raise ValueError(f"--app-url contains invalid characters or placeholders (got: {app_url!r})")
    return value


def sanitize_app_name(name: str, max_len: int = MAX_APP_NAME_LENGTH) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "-", name.strip()).strip(" -")
    if not cleaned:
        cleaned = "dynamic-runners"
    return cleaned[:max_len].rstrip(" -")


def build_manifest(name: str, app_url: str, redirect_url: str, with_releases: bool, with_activity: bool) -> dict:
    clean_url = validate_app_url(app_url)
    permissions = {
        "organization_self_hosted_runners": "write",
        "actions": "write" if with_releases else "read",
        "metadata": "read",
    }
    if with_releases or with_activity:
        permissions["contents"] = "read"
    if with_activity:
        permissions["pull_requests"] = "read"

    return {
        "name": sanitize_app_name(name),
        "url": clean_url,
        "hook_attributes": {
            "url": clean_url,
            "active": False,
        },
        "redirect_url": redirect_url,
        "public": False,
        "default_permissions": permissions,
        "default_events": [],
    }


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for cafile in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if os.path.isfile(cafile):
            try:
                ctx.load_verify_locations(cafile=cafile)
                return ctx
            except ssl.SSLError:
                pass
    try:
        import certifi  # type: ignore
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


def exchange_code(api_url: str, code: str) -> dict:
    endpoint = f"/app-manifests/{urllib.parse.quote(code, safe='')}/conversions"

    # Prefer `gh api` when available so OS certificate stores (e.g. macOS)
    # and custom GitHub Enterprise hosts work without extra Python CA setup.
    if shutil.which("gh") and api_url.rstrip("/") == "https://api.github.com":
        proc = subprocess.run(
            ["gh", "api", "-X", "POST", endpoint, "-H", "Accept: application/vnd.github+json"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        stderr = (proc.stderr or "").strip()
        if stderr:
            print(f"WARN: `gh api` exchange failed ({stderr}); falling back to urllib.", file=sys.stderr, flush=True)

    url = f"{api_url.rstrip('/')}{endpoint}"
    req = urllib.request.Request(
        url,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "gh-dynamic-runners-setup",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub returned HTTP {exc.code}: {body}") from exc


def write_private_key(path: str, pem: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(pem if pem.endswith("\n") else pem + "\n")
    os.chmod(path, 0o600)


def set_gh_values(repo: str, app_id: int, pem_path: str) -> None:
    if not shutil.which("gh"):
        print("WARN: `gh` CLI not found; skipping repository variable/secret upload.", file=sys.stderr, flush=True)
        return
    subprocess.run(["gh", "variable", "set", "GH_APP_ID", "-R", repo, "--body", str(app_id)], check=True)
    with open(pem_path, "rb") as handle:
        subprocess.run(["gh", "secret", "set", "GH_APP_PRIVATE_KEY", "-R", repo], stdin=handle, check=True)
    print(f"Set GH_APP_ID variable and GH_APP_PRIVATE_KEY secret on {repo}.", flush=True)


def render_start_page(action: str, manifest: dict) -> bytes:
    payload = json.dumps(manifest)
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Create GitHub App</title></head>"
        "<body style='font-family:system-ui,sans-serif;max-width:42rem;margin:3rem auto;padding:0 1rem'>"
        "<h2>Create Dynamic Runners GitHub App</h2>"
        "<p>Redirecting to GitHub to review and confirm App creation. "
        "If nothing happens automatically, click the button below:</p>"
        f"<form id='f' method='post' action='{html.escape(action, quote=True)}'>"
        f"<input type='hidden' name='manifest' value='{html.escape(payload, quote=True)}'>"
        "<button type='submit' style='padding:.6rem 1.2rem;font-size:1rem;cursor:pointer'>"
        "Continue to GitHub</button>"
        "</form>"
        "<script>window.addEventListener('DOMContentLoaded',function(){document.getElementById('f').submit();});</script>"
        "</body></html>"
    )
    return page.encode("utf-8")


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a GitHub App for Dynamic Runners via the Manifest flow.")
    parser.add_argument("--org", required=True, help="GitHub organization login that will own the App.")
    parser.add_argument("--app-url", required=True, help="Console homepage URL (e.g. https://runners.example.com).")
    parser.add_argument("--repo", default="", help="Repository (owner/repo) for --set-gh-secrets.")
    parser.add_argument("--name", default="", help="GitHub App display name (defaults to dynamic-runners-<org>).")
    parser.add_argument("--github-url", default="https://github.com", help="GitHub web URL (default: https://github.com).")
    parser.add_argument("--api-url", default="https://api.github.com", help="GitHub API URL (default: https://api.github.com).")
    parser.add_argument("--with-releases", action="store_true", help="Include optional Releases permissions (Contents: read, Actions: write).")
    parser.add_argument("--with-activity", action="store_true", help="Include optional Activity tab permissions (Contents: read, Pull requests: read).")
    parser.add_argument("--output", default="", help="Path to write the downloaded .pem private key (mode 600).")
    parser.add_argument("--set-gh-secrets", action="store_true", help="Set GH_APP_ID variable and GH_APP_PRIVATE_KEY secret using `gh`.")
    parser.add_argument("--no-browser", action="store_true", help="Print the local setup URL instead of opening a browser automatically.")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds to wait for callback completion (default: 300).")
    args = parser.parse_args()

    try:
        app_url = validate_app_url(args.app_url)
    except ValueError as exc:
        parser.error(str(exc))

    if any(ch in args.org for ch in "<> /"):
        parser.error(f"--org must be a valid GitHub organization login (got: {args.org!r})")

    app_name = sanitize_app_name(args.name.strip() or f"dynamic-runners-{args.org}")
    pem_path = args.output.strip() or os.path.expanduser(f"~/.config/gh-dynamic-runners/{args.org}-app.pem")
    if args.set_gh_secrets and not args.repo:
        parser.error("--repo owner/name is required when using --set-gh-secrets")

    state_token = secrets.token_urlsafe(24)
    result: dict = {}
    done = threading.Event()
    server_ref: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *a):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/start"):
                port = server_ref[0].server_address[1]
                redirect_url = f"http://127.0.0.1:{port}/callback"
                manifest = build_manifest(app_name, app_url, redirect_url, args.with_releases, args.with_activity)
                action = (
                    f"{args.github_url.rstrip('/')}/organizations/"
                    f"{urllib.parse.quote(args.org, safe='')}/settings/apps/new"
                    f"?state={urllib.parse.quote(state_token, safe='')}"
                )
                print(f"Browser opened {parsed.path}; forwarding manifest for '{app_name}' to GitHub...", flush=True)
                body = render_start_page(action, manifest)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/callback":
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("state", [""])[0] != state_token:
                    msg = f"Invalid state parameter (received keys: {sorted(qs.keys())})."
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(msg.encode("utf-8"))
                    result["error"] = msg
                    done.set()
                    return
                code = qs.get("code", [""])[0]
                if not code:
                    msg = "Missing code parameter in callback."
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(msg.encode("utf-8"))
                    result["error"] = msg
                    done.set()
                    return
                result["code"] = code
                body = (
                    b"<!doctype html><html><body style='font-family:system-ui,sans-serif;padding:2rem'>"
                    b"<h2>GitHub App created!</h2>"
                    b"<p>You can close this tab and return to your terminal to finish installing the App.</p>"
                    b"</body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                print("Received callback code from GitHub; exchanging for App credentials...", flush=True)
                done.set()
                return

            self.send_response(404)
            self.end_headers()

    server = ReusableThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_ref.append(server)
    port = server.server_address[1]
    start_url = f"http://127.0.0.1:{port}/start"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"Open this URL in your browser to create '{app_name}' in organization '{args.org}':", flush=True)
    print(f"  {start_url}", flush=True)
    print(f"(Keep this terminal running; waiting up to {args.timeout}s for GitHub callback...)", flush=True)
    if not args.no_browser:
        webbrowser.open(start_url)

    try:
        if not done.wait(args.timeout):
            server.shutdown()
            print("ERROR: Timed out waiting for GitHub callback.", file=sys.stderr, flush=True)
            return 1
    except KeyboardInterrupt:
        server.shutdown()
        print("\nCancelled.", file=sys.stderr, flush=True)
        return 130
    server.shutdown()

    if "error" in result:
        print(f"ERROR: {result['error']}", file=sys.stderr, flush=True)
        return 1

    app = exchange_code(args.api_url, result["code"])
    app_id = app["id"]
    slug = app["slug"]
    pem = app["pem"]
    write_private_key(pem_path, pem)

    print("", flush=True)
    print("GitHub App created successfully!", flush=True)
    print(f"  Name              : {app.get('name', app_name)}", flush=True)
    print(f"  App ID (GH_APP_ID): {app_id}", flush=True)
    print(f"  Private key saved : {pem_path} (mode 600)", flush=True)
    print(f"  Install URL       : {args.github_url.rstrip('/')}/apps/{slug}/installations/new", flush=True)
    print("", flush=True)
    if args.set_gh_secrets:
        set_gh_values(args.repo, app_id, pem_path)
    print("Next steps:", flush=True)
    print(f"  1. Open the Install URL above and install the App on '{args.org}'.", flush=True)
    print("  2. Note the numeric Installation ID from the final URL (/installations/<id>).", flush=True)
    if args.repo:
        print(f"  3. Set it with: gh variable set GH_APP_INSTALLATION_ID -R {args.repo} --body <id>", flush=True)
        if not args.set_gh_secrets:
            print("  4. Set App ID and key with:", flush=True)
            print(f"       gh variable set GH_APP_ID -R {args.repo} --body {app_id}", flush=True)
            print(f"       gh secret set GH_APP_PRIVATE_KEY -R {args.repo} < {pem_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
