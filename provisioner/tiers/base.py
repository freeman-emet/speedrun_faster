"""Base protocol and utilities for tier executors.

Each tier executor implements probe() for classification and execute() for
the actual provisioning attempt. Tiers are swappable -- the runner selects
the executor based on the classifier's output.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import Outcome, PlanTier, ProbeResult, Source


SOURCES_JSON_TO_PLAN_TIER: dict[int, PlanTier] = {
    0: PlanTier.OPEN,
    1: PlanTier.SIGNUP,
    2: PlanTier.SIGNUP,
    3: PlanTier.SIGNUP,
    4: PlanTier.X402,
    5: PlanTier.PAID,
    7: PlanTier.OPEN,
    9: PlanTier.SALES,
}


def classify_tier(source: Source) -> ProbeResult:
    """Default tier classification from sources.json tier numbers."""
    if source.expected_tier is not None:
        plan_tier = SOURCES_JSON_TO_PLAN_TIER.get(source.expected_tier)
        if plan_tier is not None:
            return ProbeResult(
                classified_tier=plan_tier,
                reason=f"Mapped from sources.json tier {source.expected_tier}",
                requires_browser=plan_tier in (PlanTier.SIGNUP, PlanTier.PAID, PlanTier.SALES),
                requires_email=plan_tier in (PlanTier.SIGNUP, PlanTier.PAID, PlanTier.SALES),
                requires_wallet=plan_tier == PlanTier.X402,
                requires_card=plan_tier == PlanTier.PAID,
                requires_campaign=plan_tier == PlanTier.SALES,
            )
    return ProbeResult(
        classified_tier=PlanTier.OPEN,
        confidence=0.5,
        reason="No expected_tier or unknown mapping; defaulting to open",
    )


@runtime_checkable
class TierExecutor(Protocol):
    """Contract that every tier executor must implement."""

    def probe(self, source: Source) -> ProbeResult:
        """Lightweight classification -- can this executor handle this source?"""
        ...

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        """Run the provisioning attempt. Emits events throughout."""
        ...
