import time
from pathlib import Path
from typing import Dict

import jwt
import requests

from app.config import S


def github_app_token() -> str:
    key = Path(S.app_key_path).read_text(encoding="utf-8")
    now = int(time.time())
    app_jwt = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": S.app_id}, key, algorithm="RS256")
    response = requests.post(
        f"{S.github_api_url}/app/installations/{S.installation_id}/access_tokens",
        headers={"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    response.raise_for_status()
    return response.json()["token"]


def api_token() -> str:
    if S.auth_mode == "github_app":
        return github_app_token()
    if S.auth_mode == "pat" and S.pat:
        return S.pat
    raise RuntimeError("No valid GitHub authentication configured")


def gh_headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {api_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def registration_token() -> str:
    response = requests.post(
        f"{S.github_api_url}/orgs/{S.github_org}/actions/runners/registration-token",
        headers=gh_headers(), timeout=20,
    )
    response.raise_for_status()
    return response.json()["token"]
