"""Structured event emitter for provisioning sessions.

Writes validated SessionEvent objects to events.jsonl, one JSON line per event.
Designed to make skipping events hard -- the emitter is the only way to record
what happened, and the diagram generator reads nothing else.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from .schema import Evidence, NodeType, SessionEvent


class EventEmitter:
    """Emits typed session events to an events.jsonl file.

    Usage:
        emitter = EventEmitter("run-001", "fred", tier=2, run_dir=Path("runs/..."))
        emitter.start_session()
        n1 = emitter.step("Phase 1: Recon", "Read API docs")
        n2 = emitter.step("Phase 1: Recon", "Found signup URL", parent=n1)
        n3 = emitter.blocker("Phase 2: Signup", "reCAPTCHA blocked", parent=n2)
        emitter.end_session()
    """

    def __init__(
        self,
        run_id: str,
        source_id: str,
        *,
        tier: int,
        run_dir: Path,
    ):
        self.run_id = run_id
        self.source_id = source_id
        self.tier = tier
        self.run_dir = run_dir
        self._counter = 0
        self._events: list[SessionEvent] = []
        self._file: TextIO | None = None
        self._events_path = run_dir / "events.jsonl"

    def _next_id(self) -> str:
        self._counter += 1
        return f"n_{self._counter}"

    def _write(self, event: SessionEvent) -> None:
        self._events.append(event)
        if self._file is None:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self._file = open(self._events_path, "a", encoding="utf-8")
        line = event.model_dump_json(exclude_none=True)
        self._file.write(line + "\n")
        self._file.flush()

    def _emit(
        self,
        phase: str,
        label: str,
        node_type: NodeType,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
        next_action: str | None = None,
        duration_ms: int | None = None,
    ) -> str:
        node_id = self._next_id()
        parent_ids = parents or ([parent] if parent else [])
        event = SessionEvent(
            run_id=self.run_id,
            source_id=self.source_id,
            tier=self.tier,
            phase=phase,
            node_id=node_id,
            parent_ids=parent_ids,
            node_type=node_type,
            label=label,
            evidence=evidence or Evidence(),
            next_action=next_action,
            duration_ms=duration_ms,
        )
        self._write(event)
        return node_id

    # ---- Convenience methods for each node type ----

    def step(
        self,
        phase: str,
        label: str,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
    ) -> str:
        return self._emit(phase, label, NodeType.AGENT_STEP, parent=parent, parents=parents, evidence=evidence)

    def blocker(
        self,
        phase: str,
        label: str,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
        next_action: str | None = None,
    ) -> str:
        return self._emit(
            phase, label, NodeType.BLOCKER,
            parent=parent, parents=parents, evidence=evidence, next_action=next_action,
        )

    def intervention(
        self,
        phase: str,
        label: str,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
    ) -> str:
        return self._emit(phase, label, NodeType.USER_INTERVENTION, parent=parent, parents=parents, evidence=evidence)

    def success(
        self,
        phase: str,
        label: str,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
        duration_ms: int | None = None,
    ) -> str:
        return self._emit(
            phase, label, NodeType.SUCCESS,
            parent=parent, parents=parents, evidence=evidence, duration_ms=duration_ms,
        )

    def failure(
        self,
        phase: str,
        label: str,
        *,
        parent: str | None = None,
        parents: list[str] | None = None,
        evidence: Evidence | None = None,
    ) -> str:
        return self._emit(phase, label, NodeType.FAILURE, parent=parent, parents=parents, evidence=evidence)

    # ---- Session lifecycle ----

    def start_session(self) -> str:
        return self.step("Session", "SESSION START")

    def end_session(self, *, summary: str = "") -> str:
        label = summary or "SESSION END"
        return self.step("Final State", label)

    # ---- Tier classification event ----

    def tier_classified(
        self,
        phase: str,
        expected: int | None,
        actual: int,
        *,
        parent: str | None = None,
        reason: str = "",
    ) -> str:
        if expected is not None and expected != actual:
            label = f"Tier reclassified: expected {expected}, actual {actual}"
            if reason:
                label += f" ({reason})"
            return self.step(phase, label, parent=parent)
        label = f"Classified as Tier {actual}"
        if reason:
            label += f" ({reason})"
        return self.step(phase, label, parent=parent)

    # ---- Access ----

    @property
    def events(self) -> list[SessionEvent]:
        return list(self._events)

    @property
    def events_path(self) -> Path:
        return self._events_path

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def load_events(path: Path) -> list[SessionEvent]:
        events = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    events.append(SessionEvent.model_validate_json(line))
        return events
