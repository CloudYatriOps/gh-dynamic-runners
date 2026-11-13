"""Per-execution log files, classified by component, redacted on write.

Layout under LOG_DIR (a plain filesystem path - the controller neither knows
nor cares whether the host backs it with local disk, NFS or an object-storage
mount):

    <LOG_DIR>/executions/YYYY/MM/DD/<execution_id>/
        metadata.json
        webhook.log
        provisioning.log
        runner.log
        cleanup.log
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

from app.platform_config import logger, settings
from app.redact import redact, redact_text

CATEGORIES = ("poller", "provisioning", "runner", "execution", "cleanup")


def execution_dir(execution_id: str, created: Optional[datetime] = None) -> Path:
    created = created or datetime.now(timezone.utc)
    return (
        Path(settings().log_dir) / "executions"
        / f"{created.year:04d}" / f"{created.month:02d}" / f"{created.day:02d}"
        / execution_id
    )


def _safe_category(category: str) -> str:
    # Never let a caller-supplied category escape the execution directory.
    return category if category in CATEGORIES else "execution"


def append(execution_id: str, category: str, message: str, **fields) -> None:
    """Append one redacted JSON line to <execution>/<category>.log."""
    if not execution_id:
        return
    try:
        directory = execution_dir(execution_id)
        directory.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "execution_id": execution_id,
            "component": _safe_category(category),
            "message": redact_text(message),
            **redact(fields),
        }
        with (directory / f"{_safe_category(category)}.log").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except Exception:
        logger.exception("execution_log_write_failed", extra={"execution_id": execution_id})


def write_metadata(execution_id: str, metadata: Dict) -> None:
    try:
        directory = execution_dir(execution_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "metadata.json").write_text(
            json.dumps(redact(metadata), indent=2, default=str), encoding="utf-8"
        )
    except Exception:
        logger.exception("execution_metadata_write_failed", extra={"execution_id": execution_id})


def write_container_logs(execution_id: str, raw: bytes) -> Optional[str]:
    """Persist a finished container's stdout/stderr, redacted.

    Job output routinely echoes tokens; this is the one place raw runner output
    reaches disk, so it must not land unfiltered.
    """
    try:
        directory = execution_dir(execution_id)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "runner.log"
        text = raw.decode("utf-8", errors="replace")
        with target.open("a", encoding="utf-8") as handle:
            handle.write(redact_text(text))
        return str(target)
    except Exception:
        logger.exception("container_log_write_failed", extra={"execution_id": execution_id})
        return None


def read_log(execution_id: str, category: str, max_bytes: int = 512_000) -> str:
    path = execution_dir(execution_id) / f"{_safe_category(category)}.log"
    if not path.is_file():
        # The execution may predate today's date partition; search for it.
        found = _find_existing(execution_id)
        if found is None:
            return ""
        path = found / f"{_safe_category(category)}.log"
        if not path.is_file():
            return ""
    data = path.read_bytes()
    if len(data) > max_bytes:
        data = data[-max_bytes:]
    return redact_text(data.decode("utf-8", errors="replace"))


def _find_existing(execution_id: str) -> Optional[Path]:
    root = Path(settings().log_dir) / "executions"
    if not root.is_dir() or not re.fullmatch(r"[A-Za-z0-9-]+", execution_id or ""):
        return None
    matches = list(root.glob(f"*/*/*/{execution_id}"))
    return matches[0] if matches else None
