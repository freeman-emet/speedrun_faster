"""Provisioning runner -- the orchestrator.

Accepts a batch JSON, classifies each source, dispatches to the appropriate
tier executor, and collects results. This is the only component that knows
about the full pipeline.

Usage:
    python -m provisioner.runner --batch provisioner/sources/example_batch.json
    python -m provisioner.runner --batch provisioner/sources/example_batch.json --source fred
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import (
    BatchInput,
    Outcome,
    OutcomeStatus,
    PlanTier,
    Source,
)
from provisioner.tiers.base import TierExecutor, classify_tier

# Max concurrency per tier (Tier 0 is embarrassingly parallel; Tier 3/4 are serial)
TIER_CONCURRENCY = {
    PlanTier.OPEN: 5,
    PlanTier.X402: 3,
    PlanTier.SIGNUP: 2,
    PlanTier.PAID: 1,
    PlanTier.SALES: 1,
}

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = REPO_ROOT / "provisioner" / "runs"


def _make_run_id(batch_id: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{batch_id}-{ts}"


_EXECUTOR_CACHE: dict[PlanTier, TierExecutor] = {}


def _get_executor(tier: PlanTier) -> TierExecutor | None:
    """Return the executor for a given plan tier, or None if not yet built."""
    if tier not in _EXECUTOR_CACHE:
        if tier == PlanTier.OPEN:
            from provisioner.tiers.tier0_open import Tier0Executor
            _EXECUTOR_CACHE[tier] = Tier0Executor()
        elif tier == PlanTier.X402:
            from provisioner.tiers.tier1_x402 import Tier1Executor
            _EXECUTOR_CACHE[tier] = Tier1Executor()
        elif tier == PlanTier.SIGNUP:
            from provisioner.tiers.tier2_signup import Tier2Executor
            _EXECUTOR_CACHE[tier] = Tier2Executor()
        elif tier == PlanTier.PAID:
            from provisioner.tiers.tier3_paid import Tier3Executor
            _EXECUTOR_CACHE[tier] = Tier3Executor()
        elif tier == PlanTier.SALES:
            from provisioner.tiers.tier4_sales import Tier4Executor
            _EXECUTOR_CACHE[tier] = Tier4Executor()
        else:
            return None
    return _EXECUTOR_CACHE.get(tier)


def run_source(
    source: Source,
    run_id: str,
    run_dir: Path,
) -> Outcome:
    """Run a single source through classification and execution."""
    probe = classify_tier(source)
    source_dir = run_dir / source.display_id
    source_dir.mkdir(parents=True, exist_ok=True)

    with EventEmitter(run_id, source.display_id, tier=probe.classified_tier.value, run_dir=source_dir) as emitter:
        start_node = emitter.start_session()

        classify_node = emitter.tier_classified(
            "Phase 1: Classification",
            expected=source.expected_tier,
            actual=probe.classified_tier.value,
            parent=start_node,
            reason=probe.reason,
        )

        executor = _get_executor(probe.classified_tier)
        if executor is None:
            no_exec = emitter.blocker(
                "Phase 1: Classification",
                f"No executor for Tier {probe.classified_tier.value} (not yet implemented)",
                parent=classify_node,
                next_action="skip",
            )
            end_node = emitter.end_session(
                summary=f"{source.display_id}: SKIPPED (no executor)",
            )

            outcome = Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=probe.classified_tier.value,
                method="none",
                notes=f"Tier {probe.classified_tier.value} executor not yet implemented",
            )
        else:
            outcome = executor.execute(source, emitter)
            emitter.end_session(
                summary=f"{source.display_id}: {outcome.status.value.upper()}",
            )

    # Write outcome as status.json for compatibility with run.sh conventions
    status_path = source_dir / "status.json"
    status_path.write_text(
        outcome.model_dump_json(indent=2, exclude_none=True),
        encoding="utf-8",
    )

    return outcome


def run_batch(
    batch: BatchInput,
    *,
    source_filter: str | None = None,
    parallel: bool = False,
) -> dict[str, Outcome]:
    """Run all sources in a batch, optionally with per-tier concurrency."""
    run_id = _make_run_id(batch.batch_id)
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    sources = batch.sources
    if source_filter:
        sources = [s for s in sources if s.display_id == source_filter or s.id == source_filter]
        if not sources:
            print(f"No source matching '{source_filter}' in batch '{batch.batch_id}'")
            sys.exit(1)

    # Write batch metadata
    meta = {
        "run_id": run_id,
        "batch_id": batch.batch_id,
        "source_count": len(sources),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "parallel": parallel,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    mode = "parallel" if parallel else "sequential"
    print(f"=== Provisioner Run: {run_id} ===")
    print(f"Batch: {batch.batch_id} | Sources: {len(sources)} | Mode: {mode}")
    print(f"Run dir: {run_dir}")
    print()

    results: dict[str, Outcome] = {}

    if parallel and len(sources) > 1:
        # Group sources by tier for concurrency limits
        tier_groups: dict[PlanTier, list[Source]] = defaultdict(list)
        for source in sources:
            probe = classify_tier(source)
            tier_groups[probe.classified_tier].append(source)

        # Print tier distribution
        for tier, group in sorted(tier_groups.items(), key=lambda x: x[0].value):
            limit = TIER_CONCURRENCY.get(tier, 1)
            print(f"  Tier {tier.value}: {len(group)} source(s), concurrency={limit}")
        print()

        def _run_one(src: Source) -> tuple[str, Outcome, float]:
            t0 = time.monotonic()
            outcome = run_source(src, run_id, run_dir)
            elapsed = time.monotonic() - t0
            return src.display_id, outcome, elapsed

        # Submit per-tier groups with their concurrency limits
        with ThreadPoolExecutor(max_workers=max(TIER_CONCURRENCY.values())) as pool:
            futures = {}
            for tier, group in tier_groups.items():
                for src in group:
                    f = pool.submit(_run_one, src)
                    futures[f] = src.display_id

            for future in as_completed(futures):
                sid, outcome, elapsed = future.result()
                icon = {
                    OutcomeStatus.PROVISIONED: "OK",
                    OutcomeStatus.FAILED: "FAIL",
                    OutcomeStatus.CAMPAIGN_ACTIVE: "ACTIVE",
                    OutcomeStatus.BLOCKED: "BLOCKED",
                }.get(outcome.status, "?")
                print(f"  [{sid}] {icon} ({elapsed:.1f}s)")
                results[sid] = outcome
    else:
        for i, source in enumerate(sources, 1):
            print(f"[{i}/{len(sources)}] {source.display_id} ({source.name})")
            t0 = time.monotonic()
            outcome = run_source(source, run_id, run_dir)
            elapsed = time.monotonic() - t0
            status_icon = {
                OutcomeStatus.PROVISIONED: "OK",
                OutcomeStatus.FAILED: "FAIL",
                OutcomeStatus.CAMPAIGN_ACTIVE: "ACTIVE",
                OutcomeStatus.BLOCKED: "BLOCKED",
            }.get(outcome.status, "?")
            print(f"  -> {status_icon} ({elapsed:.1f}s)")
            results[source.display_id] = outcome

    # Write batch summary
    summary = {
        "run_id": run_id,
        "batch_id": batch.batch_id,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "results": {
            sid: {"status": o.status.value, "tier": o.tier, "notes": o.notes}
            for sid, o in results.items()
        },
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Print scorecard
    print()
    print("=== Results ===")
    provisioned = sum(1 for o in results.values() if o.status == OutcomeStatus.PROVISIONED)
    print(f"Provisioned: {provisioned}/{len(results)}")
    for sid, o in results.items():
        print(f"  {sid}: {o.status.value} (tier {o.tier})")
    # Generate HTML report with Mermaid diagram
    try:
        from provisioner.reporting.report import generate_and_save
        want_pdf = os.environ.get("SPEEDRUN_PDF", "").lower() in ("1", "true", "yes")
        report_path = generate_and_save(run_dir, pdf=want_pdf)
        print(f"Report: {report_path}")
        if want_pdf and (run_dir / "report.pdf").exists():
            print(f"PDF:    {run_dir / 'report.pdf'}")
    except Exception as e:
        print(f"Report generation failed: {e}")

    print(f"Run artifacts: {run_dir}")

    return results


def load_batch(path: Path) -> BatchInput:
    """Load a batch JSON file, supporting both the plan format and sources.json format."""
    raw = json.loads(path.read_text(encoding="utf-8"))

    # Plan format: {"batch_id": "...", "sources": [...]}
    if "batch_id" in raw and "sources" in raw:
        return BatchInput.model_validate(raw)

    # sources.json format: bare array of source objects
    if isinstance(raw, list):
        sources = []
        for entry in raw:
            sources.append(Source(
                id=entry.get("slug", entry.get("id", "")),
                slug=entry.get("slug"),
                name=entry.get("name", ""),
                url=entry.get("docs_url") or entry.get("endpoint", ""),
                expected_tier=entry.get("tier"),
                endpoint=entry.get("endpoint"),
                docs_url=entry.get("docs_url"),
                signup_url=entry.get("signup_url"),
                pricing=entry.get("pricing"),
                description=entry.get("description"),
                notes=entry.get("notes", ""),
            ))
        return BatchInput(batch_id=path.stem, sources=sources)

    raise ValueError(f"Unrecognized batch format in {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Provisioning agent runner")
    parser.add_argument("--batch", type=Path, required=True, help="Path to batch JSON file")
    parser.add_argument("--source", type=str, default=None, help="Run a single source by ID/slug")
    parser.add_argument("--tier", type=int, default=None, help="Filter by sources.json tier number")
    parser.add_argument("--parallel", action="store_true", help="Run with per-tier concurrency")
    args = parser.parse_args()

    if not args.batch.exists():
        print(f"Batch file not found: {args.batch}")
        sys.exit(1)

    batch = load_batch(args.batch)

    if args.tier is not None:
        batch.sources = [s for s in batch.sources if s.expected_tier == args.tier]
        if not batch.sources:
            print(f"No sources with tier={args.tier}")
            sys.exit(1)

    run_batch(batch, source_filter=args.source, parallel=args.parallel)


if __name__ == "__main__":
    main()
