"""GitHub App authentication and the runner-management calls the controller makes.

GitHub App only. There is deliberately no PAT path: a PAT carries the whole
user's access, while an installation token is scoped to the App's permissions
(organization "Self-hosted runners: read and write" is all this needs).
"""
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

import jwt
import requests

from app.platform_config import ConfigError, logger, settings

# Installation tokens last an hour; refresh early so a long request never
# starts with a token that expires mid-flight.
_REFRESH_MARGIN_SECONDS = 300

_token: Optional[str] = None
_token_expiry: float = 0.0
_token_lock = threading.Lock()


def _app_jwt() -> str:
    s = settings()
    if not s.app_id or not s.installation_id:
        raise ConfigError("GITHUB_APP_ID and GITHUB_APP_INSTALLATION_ID must be set")
    key_path = Path(s.app_key_path)
    if not key_path.is_file():
        raise ConfigError(f"GitHub App private key not found at {s.app_key_path}")
    key = key_path.read_text(encoding="utf-8")
    now = int(time.time())
    # iat backdated 60s to tolerate clock skew; GitHub rejects exp > 10 min.
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": s.app_id}, key, algorithm="RS256")


def _mint_installation_token() -> Tuple[str, float]:
    s = settings()
    response = requests.post(
        f"{s.github_api_url}/app/installations/{s.installation_id}/access_tokens",
        headers={"Authorization": f"Bearer {_app_jwt()}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    response.raise_for_status()
    body = response.json()
    # expires_at is ISO8601 Z; fall back to the documented 1h if absent.
    expiry = time.time() + 3600
    raw_expiry = body.get("expires_at")
    if raw_expiry:
        try:
            from datetime import datetime, timezone
            parsed = datetime.strptime(raw_expiry, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            expiry = parsed.timestamp()
        except ValueError:
            pass
    return body["token"], expiry


def api_token() -> str:
    """Cached installation access token, refreshed before expiry."""
    global _token, _token_expiry
    with _token_lock:
        if _token and time.time() < _token_expiry - _REFRESH_MARGIN_SECONDS:
            return _token
        _token, _token_expiry = _mint_installation_token()
        logger.info("github_app_token_refreshed", extra={"component": "github"})
        return _token


def gh_headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {api_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def list_runner_groups() -> list:
    """GET /orgs/{org}/actions/runner-groups.

    Source of truth for which runner groups actually exist - app.routing
    validates every requested group name against this before anything is
    provisioned. Requires organization "Self-hosted runners" read/write, the
    same permission runner management already needs (no extra permission).
    """
    s = settings()
    response = requests.get(
        f"{s.github_api_url}/orgs/{s.github_org}/actions/runner-groups",
        headers=gh_headers(), params={"per_page": 100}, timeout=20,
    )
    if response.status_code != 200:
        logger.warning("list_runner_groups_failed", extra={"status": response.status_code, "body": response.text})
    response.raise_for_status()
    return response.json().get("runner_groups", [])


def generate_jit_config(name: str, runner_group_id: int, labels: list, work_folder: str = "_work") -> Dict:
    """POST /orgs/{org}/actions/runners/generate-jitconfig.

    Returns {"runner": {...}, "encoded_jit_config": "<base64>"}. The blob is
    handed to `run.sh --jitconfig` in the container and is self-contained: no
    separate registration token, no config.sh handshake, and the runner is
    ephemeral by construction (GitHub enforces this for JIT-configured
    runners; there is no separate --ephemeral flag to set).

    Requires organization "Self-hosted runners" write - the same permission
    the old registration-token endpoint needed.
    """
    s = settings()
    # Keep "self-hosted" so JIT runners match workflows specifying
    # `runs-on: [self-hosted, ...]`; GitHub's generate-jitconfig endpoint does
    # not add it automatically when omitted.
    reserved_os_arch = {"linux", "x64", "arm64", "windows", "macos"}
    custom_labels = [lbl for lbl in labels if isinstance(lbl, str) and lbl.lower() not in reserved_os_arch]
    if "self-hosted" not in [lbl.lower() for lbl in custom_labels]:
        custom_labels = ["self-hosted", *custom_labels]
    if not custom_labels:
        custom_labels = labels

    response = requests.post(
        f"{s.github_api_url}/orgs/{s.github_org}/actions/runners/generate-jitconfig",
        headers=gh_headers(), timeout=20,
        json={"name": name, "runner_group_id": runner_group_id, "labels": custom_labels, "work_folder": work_folder},
    )
    if response.status_code != 201:
        logger.error("generate_jit_config_failed", extra={"status": response.status_code, "body": response.text})
    response.raise_for_status()
    return response.json()


def list_org_runners() -> list:
    """GET /orgs/{org}/actions/runners - used by cleanup reconciliation."""
    s = settings()
    runners, page = [], 1
    while True:
        response = requests.get(
            f"{s.github_api_url}/orgs/{s.github_org}/actions/runners",
            headers=gh_headers(), params={"per_page": 100, "page": page}, timeout=20,
        )
        response.raise_for_status()
        body = response.json()
        batch = body.get("runners", [])
        runners.extend(batch)
        if len(runners) >= body.get("total_count", 0) or not batch:
            break
        page += 1
    return runners


def delete_org_runner(runner_id: int) -> None:
    """DELETE /orgs/{org}/actions/runners/{id} - removes an offline registration."""
    s = settings()
    response = requests.delete(
        f"{s.github_api_url}/orgs/{s.github_org}/actions/runners/{runner_id}",
        headers=gh_headers(), timeout=20,
    )
    if response.status_code not in (204, 404):
        response.raise_for_status()


def list_installation_repos() -> list:
    """GET /installation/repositories - repos this App installation can see."""
    s = settings()
    repos, page = [], 1
    try:
        while True:
            response = requests.get(
                f"{s.github_api_url}/installation/repositories",
                headers=gh_headers(), params={"per_page": 100, "page": page}, timeout=20,
            )
            response.raise_for_status()
            body = response.json()
            batch = body.get("repositories", [])
            repos.extend(batch)
            if len(repos) >= body.get("total_count", 0) or not batch:
                break
            page += 1
    except Exception as exc:
        logger.warning("list_installation_repos_failed", extra={"component": "github", "error": str(exc)})

    if not repos and s.github_org:
        try:
            response = requests.get(
                f"{s.github_api_url}/orgs/{s.github_org}/repos",
                headers=gh_headers(), params={"per_page": 100}, timeout=20,
            )
            if response.status_code == 200:
                repos = response.json()
        except Exception as exc:
            logger.warning("list_org_repos_failed", extra={"component": "github", "error": str(exc)})

    # Ensure the primary repo is always first in polling
    if s.github_org:
        main_repo = f"{s.github_org}/gh-dynamic-runners"
        repos = [r for r in repos if r.get("full_name") != main_repo]
        repos.insert(0, {"full_name": main_repo})

    return repos


def list_queued_runs(owner: str, repo: str) -> list:
    """GET /repos/{owner}/{repo}/actions/runs for active runs with queued jobs."""
    s = settings()
    runs = []
    seen_ids = set()
    for st in ("in_progress", "queued", "waiting"):
        try:
            response = requests.get(
                f"{s.github_api_url}/repos/{owner}/{repo}/actions/runs",
                headers=gh_headers(), params={"status": st, "per_page": 20}, timeout=10,
            )
            response.raise_for_status()
            for r in response.json().get("workflow_runs", []):
                if r["id"] not in seen_ids:
                    seen_ids.add(r["id"])
                    runs.append(r)
        except Exception as exc:
            logger.warning("list_queued_runs_failed", extra={"component": "github", "status": st, "error": str(exc)})
    return runs


def list_jobs_for_run(owner: str, repo: str, run_id: int) -> list:
    """GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs.

    Job objects here have the same shape as the workflow_job webhook payload
    (id, name, run_id, status, labels, ...), so app.runners.start_runner can
    consume them unchanged.
    """
    s = settings()
    response = requests.get(
        f"{s.github_api_url}/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
        headers=gh_headers(), params={"per_page": 100}, timeout=20,
    )
    response.raise_for_status()
    return response.json().get("jobs", [])


def verify_app_credentials() -> Dict[str, object]:
    """Startup/health probe. Never raises - returns a status dict."""
    try:
        api_token()
        return {"connected": True}
    except Exception as exc:
        return {"connected": False, "error": type(exc).__name__}
