import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

# Set before any app import: config is read from the environment.
os.environ.setdefault("GITHUB_ORG", "test-org")
os.environ.setdefault("GITHUB_ORG_URL", "https://github.com/test-org")
os.environ.setdefault("WEBHOOK_SECRET", "test-webhook-secret")
os.environ.setdefault("CONTROLLER_START_BACKGROUND", "0")
os.environ.setdefault("HOST_HOME", "/nonexistent-host-home")

FIXTURE = Path(__file__).parent / "fixtures" / "runners.test.yml"
os.environ.setdefault("RUNNER_CONFIG_PATH", str(FIXTURE))


@pytest.fixture()
def cfg():
    from app.platform_config import load_platform_config
    return load_platform_config(str(FIXTURE), "/nonexistent-host-home")
