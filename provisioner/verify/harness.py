"""Timing + outcome harness for verification questions.

Contract: each question is a callable that returns a Result(status, answer,
notes, evidence_url). The harness wraps it with timing, catches exceptions,
and appends a JSONL record to <run_dir>/verification.jsonl.
"""

from __future__ import annotations

import json
import time
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal

Status = Literal["completed", "partial", "failed", "error"]


@dataclass
class Result:
    """Return value from a question resolver."""
    status: Status
    answer: str
    notes: str = ""
    evidence_url: str = ""


@dataclass
class VerificationRecord:
    question_id: str
    source_id: str
    tier: int
    question: str
    status: Status
    answer: str
    notes: str
    evidence_url: str
    started_at: str
    finished_at: str
    duration_s: float
    error: str = ""
    extras: dict = field(default_factory=dict)


def run_question(
    *,
    question_id: str,
    source_id: str,
    tier: int,
    question: str,
    resolver: Callable[[], Result],
    run_dir: Path,
) -> VerificationRecord:
    """Execute a resolver, time it, and append a record to verification.jsonl."""
    run_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    error = ""
    try:
        result = resolver()
    except Exception as e:
        elapsed = time.monotonic() - t0
        error = f"{type(e).__name__}: {e}"
        result = Result(status="error", answer="", notes=traceback.format_exc(limit=3))
        finished = datetime.now(timezone.utc)
    else:
        elapsed = time.monotonic() - t0
        finished = datetime.now(timezone.utc)

    record = VerificationRecord(
        question_id=question_id,
        source_id=source_id,
        tier=tier,
        question=question,
        status=result.status,
        answer=result.answer,
        notes=result.notes,
        evidence_url=result.evidence_url,
        started_at=started.isoformat(),
        finished_at=finished.isoformat(),
        duration_s=round(elapsed, 3),
        error=error,
    )

    out_path = run_dir / "verification.jsonl"
    with out_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")

    return record


def load_records(run_dir: Path) -> list[VerificationRecord]:
    """Load all verification records from a run directory."""
    path = run_dir / "verification.jsonl"
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        records.append(VerificationRecord(**json.loads(line)))
    return records
