"""
state.py  –  Persistent job state tracker (status.json).

Schema per entry:
  {
    "status": "pending" | "submitted" | "completed" | "failed",
    "job_id": str | null,
    "required_cores": int | null,
    "partition": str | null,
    "converged": bool | null,      # only meaningful for relax
    "retry_count": int,
    "submitted_at": str | null,
    "completed_at": str | null,
    "failure_reason": str | null
  }

Writes are atomic (temp file + os.replace) to survive crashes.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_DEFAULT_ENTRY: dict = {
    "status": "pending",
    "job_id": None,
    "required_cores": None,
    "partition": None,
    "converged": None,
    "retry_count": 0,
    "submitted_at": None,
    "completed_at": None,
    "failure_reason": None,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateTracker:
    """Tracks calculation status in a JSON file for resume support."""

    def __init__(self, state_file: str = "status.json"):
        self._file = state_file
        self._data: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Load / save
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Load state from disk (call once at startup)."""
        if not os.path.isfile(self._file):
            logger.info(f"No existing state file at {self._file}, starting fresh.")
            return
        with open(self._file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self._data = raw.get("calculations", {})
        logger.info(f"Loaded state for {len(self._data)} calculations from {self._file}")

    def save(self) -> None:
        """Atomically write state to disk."""
        payload = {"schema_version": 1, "saved_at": _now(), "calculations": self._data}
        dir_ = os.path.dirname(os.path.abspath(self._file)) or "."
        with tempfile.NamedTemporaryFile("w", dir=dir_, delete=False, suffix=".tmp", encoding="utf-8") as tmp:
            json.dump(payload, tmp, indent=2)
            tmp_path = tmp.name
        os.replace(tmp_path, self._file)

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def get(self, calc_dir: str) -> dict:
        return dict(self._data.get(calc_dir, _DEFAULT_ENTRY))

    def is_done(self, calc_dir: str) -> bool:
        return self._data.get(calc_dir, {}).get("status") == "completed"

    def get_status(self, calc_dir: str) -> str:
        return self._data.get(calc_dir, {}).get("status", "pending")

    def get_active_jobs(self) -> dict[str, str]:
        """Return {calc_dir: job_id} for all submitted (not yet completed) jobs."""
        return {
            d: entry["job_id"]
            for d, entry in self._data.items()
            if entry.get("status") == "submitted" and entry.get("job_id")
        }

    # ------------------------------------------------------------------
    # Mutations  (each call saves to disk)
    # ------------------------------------------------------------------

    def _set(self, calc_dir: str, updates: dict) -> None:
        entry = dict(self._data.get(calc_dir, _DEFAULT_ENTRY))
        entry.update(updates)
        self._data[calc_dir] = entry
        self.save()

    def mark_submitted(
        self, calc_dir: str, job_id: str, required_cores: int, partition: str
    ) -> None:
        self._set(calc_dir, {
            "status": "submitted",
            "job_id": job_id,
            "required_cores": required_cores,
            "partition": partition,
            "submitted_at": _now(),
            "completed_at": None,
            "failure_reason": None,
        })

    def mark_completed(self, calc_dir: str, converged: bool | None = None) -> None:
        self._set(calc_dir, {
            "status": "completed",
            "completed_at": _now(),
            "converged": converged,
            "failure_reason": None,
        })

    def mark_failed(self, calc_dir: str, reason: str) -> None:
        self._set(calc_dir, {
            "status": "failed",
            "completed_at": _now(),
            "failure_reason": reason,
        })

    def mark_retry(self, calc_dir: str) -> None:
        """Reset to pending for re-submission; increment retry_count."""
        entry = dict(self._data.get(calc_dir, _DEFAULT_ENTRY))
        entry["status"] = "pending"
        entry["job_id"] = None
        entry["retry_count"] = entry.get("retry_count", 0) + 1
        entry["converged"] = None
        self._data[calc_dir] = entry
        self.save()

    def ensure_entry(self, calc_dir: str) -> None:
        """Ensure an entry exists (initializes to pending if absent)."""
        if calc_dir not in self._data:
            self._data[calc_dir] = dict(_DEFAULT_ENTRY)
