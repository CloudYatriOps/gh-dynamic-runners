import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from flask import Blueprint, jsonify, request

from app import github_client
from app.api import require_auth
from app.platform_config import settings

bp = Blueprint("activity", __name__)

CACHE_SECONDS = 60.0
MAX_PER_PAGE = 100
_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_BRANCH = re.compile(r"^[A-Za-z0-9_./-]*$")
_CONVENTIONAL = re.compile(r"^(\w+)(\([^)]*\))?(!)?:")
_cache: Dict[str, Tuple[float, Any]] = {}
_lock = threading.Lock()


class GitHubFailure(Exception):
    def __init__(self, status: int, message: str, needs: str = ""):
        super().__init__(message)
        self.status, self.message, self.needs = status, message, needs


def _github(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    response = requests.get(
        f"{settings().github_api_url}{path}", headers=github_client.gh_headers(), params=params, timeout=20,
    )
    if response.status_code >= 400:
        try:
            message = str(response.json().get("message", ""))
        except ValueError:
            message = ""
        raise GitHubFailure(response.status_code, message, response.headers.get("X-Accepted-GitHub-Permissions", ""))
    body = response.json()
    with _lock:
        _cache[key] = (now, body)
    return body


def _failure(exc: GitHubFailure):
    if exc.status == 404:
        return jsonify({"error": "not_found", "detail": "GitHub does not show this repository to the App."}), 404
    if exc.status == 403:
        needs = f" The call needs: {exc.needs}." if exc.needs else ""
        return jsonify({
            "error": "github_permission",
            "detail": f"GitHub refused the request ({exc.message or 'forbidden'}).{needs} "
                      "Grant the GitHub App the missing repository permission as read-only and accept the update on the installation.",
        }), 502
    return jsonify({"error": "github_error", "detail": f"GitHub answered HTTP {exc.status}: {exc.message}"}), 502


def _repo(owner: str, repo: str) -> Optional[Tuple[Any, int]]:
    if owner.lower() != settings().github_org.lower() or not _NAME.match(repo):
        return jsonify({"error": "invalid_repository", "detail": "Only repositories of the configured organization can be shown."}), 400
    return None


def _per_page() -> int:
    try:
        return max(1, min(MAX_PER_PAGE, int(request.args.get("per_page", 30))))
    except ValueError:
        return 30


def classify(message: str) -> Dict[str, Any]:
    first = (message or "").split("\n", 1)[0].strip()
    match = _CONVENTIONAL.match(first)
    return {
        "type": match.group(1).lower() if match else "other",
        "breaking": bool(match and match.group(3)) or "BREAKING CHANGE" in (message or ""),
        "revert": first.lower().startswith("revert"),
        "title": first,
    }


def _commit(item: Dict[str, Any]) -> Dict[str, Any]:
    commit = item.get("commit") or {}
    info = classify(commit.get("message", ""))
    author = (item.get("author") or {}).get("login") or (commit.get("author") or {}).get("name") or ""
    return {
        "sha": item.get("sha", ""),
        "short": (item.get("sha") or "")[:7],
        "title": info["title"],
        "type": info["type"],
        "breaking": info["breaking"],
        "revert": info["revert"],
        "author": author,
        "date": (commit.get("author") or {}).get("date"),
        "merge": len(item.get("parents") or []) > 1,
        "url": item.get("html_url", ""),
    }


def _pull(item: Dict[str, Any]) -> Dict[str, Any]:
    state = "merged" if item.get("merged_at") else item.get("state", "")
    return {
        "number": item.get("number"),
        "title": item.get("title", ""),
        "state": state,
        "draft": bool(item.get("draft")),
        "author": (item.get("user") or {}).get("login", ""),
        "base": (item.get("base") or {}).get("ref", ""),
        "head": (item.get("head") or {}).get("ref", ""),
        "labels": [label.get("name", "") for label in item.get("labels") or []],
        "reviewers": [r.get("login", "") for r in item.get("requested_reviewers") or []],
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "merged_at": item.get("merged_at"),
        "closed_at": item.get("closed_at"),
        "url": item.get("html_url", ""),
    }


def _run(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item.get("id"),
        "name": item.get("name", ""),
        "title": item.get("display_title", ""),
        "event": item.get("event", ""),
        "branch": item.get("head_branch", ""),
        "sha": (item.get("head_sha") or "")[:7],
        "status": item.get("status", ""),
        "conclusion": item.get("conclusion"),
        "actor": (item.get("triggering_actor") or item.get("actor") or {}).get("login", ""),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "url": item.get("html_url", ""),
    }


@bp.get("/api/activity/repos")
@require_auth
def get_repos():
    try:
        repos: List[Dict[str, Any]] = []
        page = 1
        while page <= 10:
            body = _github("/installation/repositories", {"per_page": 100, "page": page})
            batch = body.get("repositories", [])
            repos.extend(batch)
            if len(batch) < 100:
                break
            page += 1
    except GitHubFailure as exc:
        return _failure(exc)
    repos.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)
    return jsonify({"repositories": [{
        "name": r.get("name"), "full_name": r.get("full_name"), "private": bool(r.get("private")),
        "archived": bool(r.get("archived")), "default_branch": r.get("default_branch"),
        "pushed_at": r.get("pushed_at"), "language": r.get("language"),
    } for r in repos]})


@bp.get("/api/activity/commits/<owner>/<repo>")
@require_auth
def get_commits(owner, repo):
    rejected = _repo(owner, repo)
    if rejected:
        return rejected
    branch = request.args.get("branch", "").strip()
    if not _BRANCH.match(branch):
        return jsonify({"error": "invalid_branch"}), 400
    params: Dict[str, Any] = {"per_page": _per_page()}
    if branch:
        params["sha"] = branch
    try:
        items = _github(f"/repos/{owner}/{repo}/commits", params)
    except GitHubFailure as exc:
        return _failure(exc)
    return jsonify({"commits": [_commit(c) for c in items]})


@bp.get("/api/activity/pulls/<owner>/<repo>")
@require_auth
def get_pulls(owner, repo):
    rejected = _repo(owner, repo)
    if rejected:
        return rejected
    state = request.args.get("state", "all")
    if state not in ("open", "closed", "all"):
        return jsonify({"error": "invalid_state"}), 400
    try:
        items = _github(f"/repos/{owner}/{repo}/pulls", {"state": state, "sort": "updated", "direction": "desc", "per_page": _per_page()})
    except GitHubFailure as exc:
        return _failure(exc)
    return jsonify({"pulls": [_pull(p) for p in items]})


@bp.get("/api/activity/runs/<owner>/<repo>")
@require_auth
def get_runs(owner, repo):
    rejected = _repo(owner, repo)
    if rejected:
        return rejected
    try:
        body = _github(f"/repos/{owner}/{repo}/actions/runs", {"per_page": _per_page()})
    except GitHubFailure as exc:
        return _failure(exc)
    return jsonify({"runs": [_run(r) for r in body.get("workflow_runs", [])]})
