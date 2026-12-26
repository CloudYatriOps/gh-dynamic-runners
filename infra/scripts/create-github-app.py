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
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser


def build_manifest(name: str, app_url: str, redirect_url: str, with_releases: bool, with_activity: bool) -> dict:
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
        "name": name,
        "url": app_url,
        "redirect_url": redirect_url,
        "public": False,
        "default_permissions": permissions,
        "default_events": [],
    }


def exchange_code(api_url: str, code: str) -> dict:
    url = f"{api_url.rstrip('/')}/app-manifests/{urllib.parse.quote(code, safe='')}/conversions"
    req = urllib.request.Request(
        url,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "gh-dynamic-runners-setup",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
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
        print("WARN: `gh` CLI not found; skipping repository variable/secret upload.", file=sys.stderr)
        return
    subprocess.run(["gh", "variable", "set", "GH_APP_ID", "-R", repo, "--body", str(app_id)], check=True)
    with open(pem_path, "rb") as handle:
        subprocess.run(["gh", "secret", "set", "GH_APP_PRIVATE_KEY", "-R", repo], stdin=handle, check=True)
    print(f"Set GH_APP_ID variable and GH_APP_PRIVATE_KEY secret on {repo}.")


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

    app_name = args.name.strip() or f"dynamic-runners-{args.org}"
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
            if parsed.path == "/start":
                port = server_ref[0].server_address[1]
                redirect_url = f"http://127.0.0.1:{port}/callback"
                manifest = build_manifest(app_name, args.app_url, redirect_url, args.with_releases, args.with_activity)
                action = f"{args.github_url.rstrip('/')}/organizations/{urllib.parse.quote(args.org, safe='')}/settings/apps/new?state={urllib.parse.quote(state_token, safe='')}"
                page = (
                    "<!doctype html><html><body style='font-family:sans-serif;padding:2rem'>"
                    "<h2>Creating GitHub App</h2>"
                    "<p>Redirecting to GitHub to confirm App creation...</p>"
                    f"<form id='f' method='post' action='{html.escape(action)}'>"
                    f"<input type='hidden' name='manifest' value='{html.escape(json.dumps(manifest))}'>"
                    "<button type='submit'>Continue to GitHub</button>"
                    "</form><script>document.getElementById('f').submit();</script></body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(page.encode("utf-8"))
                return

            if parsed.path == "/callback":
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("state", [""])[0] != state_token:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Invalid state parameter.")
                    result["error"] = "Invalid state parameter in callback."
                    done.set()
                    return
                code = qs.get("code", [""])[0]
                if not code:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Missing code parameter.")
                    result["error"] = "Missing code parameter in callback."
                    done.set()
                    return
                result["code"] = code
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<!doctype html><html><body style='font-family:sans-serif;padding:2rem'>"
                    b"<h2>GitHub App created!</h2>"
                    b"<p>You can close this tab and return to your terminal to finish installing the App.</p>"
                    b"</body></html>"
                )
                done.set()
                return

            self.send_response(404)
            self.end_headers()

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server_ref.append(server)
    port = server.server_address[1]
    start_url = f"http://127.0.0.1:{port}/start"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"Open this URL in your browser to create '{app_name}' in organization '{args.org}':")
    print(f"  {start_url}")
    if not args.no_browser:
        webbrowser.open(start_url)

    if not done.wait(args.timeout):
        server.shutdown()
        print("ERROR: Timed out waiting for GitHub callback.", file=sys.stderr)
        return 1
    server.shutdown()

    if "error" in result:
        print(f"ERROR: {result['error']}", file=sys.stderr)
        return 1

    app = exchange_code(args.api_url, result["code"])
    app_id = app["id"]
    slug = app["slug"]
    pem = app["pem"]
    write_private_key(pem_path, pem)

    print("")
    print("GitHub App created successfully!")
    print(f"  Name             : {app.get('name', app_name)}")
    print(f"  App ID (GH_APP_ID): {app_id}")
    print(f"  Private key saved : {pem_path} (mode 600)")
    print(f"  Install URL       : {args.github_url.rstrip('/')}/apps/{slug}/installations/new")
    print("")
    if args.set_gh_secrets:
        set_gh_values(args.repo, app_id, pem_path)
    print("Next steps:")
    print(f"  1. Open the Install URL above and install the App on '{args.org}'.")
    print("  2. Note the numeric Installation ID from the final URL (/installations/<id>).")
    if args.repo:
        print(f"  3. Set it with: gh variable set GH_APP_INSTALLATION_ID -R {args.repo} --body <id>")
        if not args.set_gh_secrets:
            print(f"  4. Set App ID and key with:")
            print(f"       gh variable set GH_APP_ID -R {args.repo} --body {app_id}")
            print(f"       gh secret set GH_APP_PRIVATE_KEY -R {args.repo} < {pem_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
