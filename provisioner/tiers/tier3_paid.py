"""Tier 3 executor -- signup + credit card payment.

Everything from Tier 2 plus:
  - Virtual card issuance via card service (Privacy.com interface)
  - Per-vendor card with hard spend limit
  - 3DS handling: emit user_intervention if challenge appears
  - Subscription detection: blocker if recurring charge unless batch allows it
  - Receipt capture from email
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import (
    Evidence,
    Outcome,
    OutcomeStatus,
    PlanTier,
    ProbeResult,
    Source,
)
from provisioner.tiers.tier2_signup import Tier2Executor

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class Tier3Executor:
    """Paid signup provisioner -- everything in Tier 2 plus card payment."""

    def __init__(self):
        self._tier2 = Tier2Executor()

    def probe(self, source: Source) -> ProbeResult:
        return ProbeResult(
            classified_tier=PlanTier.PAID,
            reason="Signup + credit card payment required",
            requires_browser=True,
            requires_email=True,
            requires_card=True,
        )

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        last_node = emitter.events[-1].node_id if emitter.events else None

        # Phase 1: Check for card service availability
        card_node = emitter.step(
            "Phase 1: Card Service Check",
            "Checking virtual card availability",
            parent=last_node,
        )

        card_available = self._check_card_service()

        if not card_available:
            emitter.blocker(
                "Phase 1: Card Service Check",
                "No card service configured (Privacy.com API not set up)",
                parent=card_node,
                next_action="Configure PRIVACY_API_KEY in .env",
            )
            # Fall through to Tier 2 flow -- we can still do the signup
            emitter.step(
                "Phase 1: Card Service Check",
                "Proceeding with signup-only flow (payment step will be flagged)",
                parent=card_node,
            )

        # Phase 2-5: Run the Tier 2 signup flow
        signup_outcome = self._tier2.execute(source, emitter)

        if signup_outcome.status == OutcomeStatus.PROVISIONED:
            # If signup alone got us provisioned (free tier), we're done
            return signup_outcome

        if signup_outcome.status == OutcomeStatus.FAILED:
            return signup_outcome

        # Phase 6: Payment required
        payment_node = emitter.step(
            "Phase 6: Payment",
            f"Account created but payment required for {source.name}",
            parent=emitter.events[-1].node_id,
        )

        if not card_available:
            emitter.intervention(
                "Phase 6: Payment",
                "PAYMENT REQUIRED but no virtual card service. Human must pay manually.",
                parent=payment_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=3,
                method="Signup completed, payment pending",
                api_key=signup_outcome.api_key,
                error="Payment required but no card service configured",
                notes=f"Pricing: {source.pricing or 'unknown'}",
            )

        # Issue virtual card
        card_info = self._issue_card(source)
        if not card_info:
            emitter.failure(
                "Phase 6: Payment",
                "Failed to issue virtual card",
                parent=payment_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=3,
                error="Virtual card issuance failed",
            )

        card_node_2 = emitter.step(
            "Phase 6: Payment",
            f"Virtual card issued: ****{card_info.get('last4', '????')} (limit: ${card_info.get('limit', 10)})",
            parent=payment_node,
        )

        # Detect subscription vs one-time
        if self._is_subscription(source):
            emitter.blocker(
                "Phase 6: Payment",
                "SUBSCRIPTION DETECTED -- recurring charge requires explicit approval",
                parent=card_node_2,
                next_action="owner_approval_required",
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=3,
                method="Signup + card issued",
                error="Subscription detected. Requires explicit batch approval for recurring charges.",
                notes=f"Pricing: {source.pricing or 'unknown'}",
            )

        # In a full implementation, the browser would navigate to the payment
        # page and enter the card details. For now, emit the intent.
        emitter.step(
            "Phase 6: Payment",
            "Browser payment flow would execute here",
            parent=card_node_2,
        )

        emitter.intervention(
            "Phase 6: Payment",
            "3DS challenge check (would pause for human if 3DS appears)",
            parent=card_node_2,
        )

        return Outcome(
            source_id=source.display_id,
            status=OutcomeStatus.BLOCKED,
            tier=3,
            method="Signup completed, payment flow scaffolded",
            api_key=signup_outcome.api_key,
            notes="Full payment automation requires Privacy.com API integration (Phase 6)",
        )

    def _check_card_service(self) -> bool:
        """Check if a virtual card service is configured."""
        return bool(os.environ.get("PRIVACY_API_KEY", ""))

    def _issue_card(self, source: Source) -> dict | None:
        """Issue a per-vendor virtual card. Returns card info dict or None."""
        # Placeholder -- real implementation delegates to provisioner/services/cards.py
        api_key = os.environ.get("PRIVACY_API_KEY", "")
        if not api_key:
            return None

        # Would call Privacy.com API here
        return {
            "card_id": f"card_{source.display_id}",
            "last4": "0000",
            "limit": 10,
            "vendor": source.display_id,
        }

    def _is_subscription(self, source: Source) -> bool:
        """Detect if the pricing model is subscription-based."""
        pricing = (source.pricing or "").lower()
        return any(term in pricing for term in ["/mo", "/month", "/yr", "/year", "subscription", "recurring"])
