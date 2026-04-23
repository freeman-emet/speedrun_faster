"""Session recorder -- captures artifacts for deterministic replay.

Records per run:
  - Network traffic as HAR (Playwright native)
  - events.jsonl (already handled by EventEmitter)
  - DOM snapshots at blocker/intervention/failure events
  - Browser storage state at session end (cookies, localStorage)
  - Emails received during the run (body + headers)

All artifacts are saved under runs/<run_id>/<source_id>/replay/.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class SessionRecorder:
    """Records session artifacts for later replay."""

    def __init__(self, run_dir: Path, source_id: str):
        self.replay_dir = run_dir / "replay"
        self.replay_dir.mkdir(parents=True, exist_ok=True)
        self.source_id = source_id
        self._dom_snapshots: list[dict] = []
        self._emails: list[dict] = []
        self._har_path: Path | None = None
        self._storage_state: dict | None = None
        self._metadata: dict[str, Any] = {
            "source_id": source_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "dom_snapshot_count": 0,
            "email_count": 0,
            "has_har": False,
            "has_storage_state": False,
        }

    @property
    def har_path(self) -> Path:
        """Path where Playwright should write the HAR file."""
        return self.replay_dir / "network.har"

    def record_dom_snapshot(
        self,
        node_id: str,
        node_type: str,
        html: str,
        url: str = "",
    ) -> Path:
        """Save a DOM snapshot, typically at blocker/intervention/failure events."""
        snap_path = self.replay_dir / f"dom_{node_id}.html"
        snap_path.write_text(html, encoding="utf-8")
        self._dom_snapshots.append({
            "node_id": node_id,
            "node_type": node_type,
            "url": url,
            "path": snap_path.name,
        })
        self._metadata["dom_snapshot_count"] = len(self._dom_snapshots)
        return snap_path

    def record_email(
        self,
        email_id: str,
        headers: dict[str, str],
        body: str,
    ) -> Path:
        """Save an email received during the run."""
        email_path = self.replay_dir / f"email_{email_id}.json"
        record = {
            "email_id": email_id,
            "headers": headers,
            "body": body,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        email_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        self._emails.append({"email_id": email_id, "path": email_path.name})
        self._metadata["email_count"] = len(self._emails)
        return email_path

    def record_storage_state(self, state: dict) -> Path:
        """Save browser storage state (cookies, localStorage) at session end."""
        state_path = self.replay_dir / "storage_state.json"
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        self._storage_state = state
        self._metadata["has_storage_state"] = True
        return state_path

    def set_har_recorded(self) -> None:
        """Mark that a HAR file was recorded (Playwright writes it directly)."""
        self._metadata["has_har"] = self.har_path.exists()

    def finalize(self) -> Path:
        """Write replay metadata and return the replay directory."""
        # Write manifest
        manifest = {
            **self._metadata,
            "finalized_at": datetime.now(timezone.utc).isoformat(),
            "dom_snapshots": self._dom_snapshots,
            "emails": self._emails,
        }
        manifest_path = self.replay_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return self.replay_dir
