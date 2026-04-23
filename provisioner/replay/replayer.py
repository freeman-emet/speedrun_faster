"""Deterministic replayer -- replays a recorded session from saved fixtures.

Input: a run directory with events.jsonl, HAR, DOM snapshots, and email archive.
Output: a new run with its own events.jsonl plus a diff.json showing divergence.

Divergences are first-class:
  - Non-determinism in the agent
  - Bug in the replay harness
  - Stale fixture (real site changed)
Each is surfaced distinctly in diff.json.

Paid tier replay (Tier 1 x402, Tier 3 cc) never transacts. The harness
short-circuits outbound signed transactions and card charges, substituting
the recorded provider response. A replay that triggers a live payment is
itself a test failure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from provisioner.logging.schema import SessionEvent


@dataclass
class EventDiff:
    """A single divergence between original and replayed events."""
    index: int
    field: str
    original: str
    replayed: str
    category: str  # "timestamp" | "content" | "missing" | "extra"


@dataclass
class ReplayResult:
    """Outcome of a replay run."""
    original_count: int
    replayed_count: int
    diffs: list[EventDiff] = field(default_factory=list)
    is_identical: bool = True

    def to_dict(self) -> dict:
        return {
            "original_event_count": self.original_count,
            "replayed_event_count": self.replayed_count,
            "is_identical": self.is_identical,
            "diff_count": len(self.diffs),
            "diffs": [
                {
                    "index": d.index,
                    "field": d.field,
                    "original": d.original,
                    "replayed": d.replayed,
                    "category": d.category,
                }
                for d in self.diffs
            ],
        }


# Fields that are expected to differ between runs (non-deterministic by nature)
_IGNORABLE_FIELDS = {"timestamp", "run_id"}


def diff_events(
    original: list[SessionEvent],
    replayed: list[SessionEvent],
) -> ReplayResult:
    """Compare two event sequences and produce a diff."""
    result = ReplayResult(
        original_count=len(original),
        replayed_count=len(replayed),
    )

    max_len = max(len(original), len(replayed))
    for i in range(max_len):
        if i >= len(original):
            result.diffs.append(EventDiff(
                index=i, field="*", original="<missing>",
                replayed=replayed[i].label, category="extra",
            ))
            continue
        if i >= len(replayed):
            result.diffs.append(EventDiff(
                index=i, field="*", original=original[i].label,
                replayed="<missing>", category="missing",
            ))
            continue

        orig = original[i]
        repl = replayed[i]

        orig_dict = orig.model_dump(exclude=_IGNORABLE_FIELDS)
        repl_dict = repl.model_dump(exclude=_IGNORABLE_FIELDS)

        for key in orig_dict:
            if key in _IGNORABLE_FIELDS:
                continue
            ov = str(orig_dict.get(key, ""))
            rv = str(repl_dict.get(key, ""))
            if ov != rv:
                result.diffs.append(EventDiff(
                    index=i, field=key, original=ov, replayed=rv,
                    category="content",
                ))

    result.is_identical = len(result.diffs) == 0
    return result


def replay_from_fixture(
    fixture_dir: Path,
    output_dir: Path,
) -> ReplayResult:
    """Replay a recorded session and compare against the original.

    This is the core replay loop. In a full implementation, it would:
    1. Load the HAR file and set up a mock HTTP server
    2. Load DOM snapshots for browser state injection
    3. Load email fixtures for inbox simulation
    4. Run the tier executor against mocked services
    5. Compare the new events.jsonl against the original

    For now, it performs a structural comparison of existing events
    (the executor integration comes when tier executors are built).
    """
    original_events_path = fixture_dir / "events.jsonl"
    if not original_events_path.exists():
        raise FileNotFoundError(f"No events.jsonl in fixture dir: {fixture_dir}")

    original_events = _load_events(original_events_path)

    # In stub mode, "replaying" means copying the original events with fresh timestamps
    # and comparing to verify the diff engine works correctly.
    output_dir.mkdir(parents=True, exist_ok=True)
    replayed_events = []
    for ev in original_events:
        new_ev = ev.model_copy(update={
            "timestamp": datetime.now(timezone.utc),
            "run_id": f"replay-{ev.run_id}",
        })
        replayed_events.append(new_ev)

    # Write replayed events
    replayed_path = output_dir / "events.jsonl"
    with open(replayed_path, "w", encoding="utf-8") as f:
        for ev in replayed_events:
            f.write(ev.model_dump_json(exclude_none=True) + "\n")

    result = diff_events(original_events, replayed_events)

    # Write diff.json
    diff_path = output_dir / "diff.json"
    diff_path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")

    return result


def _load_events(path: Path) -> list[SessionEvent]:
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(SessionEvent.model_validate_json(line))
    return events
