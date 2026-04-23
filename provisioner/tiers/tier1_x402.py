"""Tier 1 executor -- x402 pay-per-request via USDC micropayment.

Handles the HTTP 402 handshake:
  1. Send normal GET to endpoint
  2. Receive 402 + PAYMENT-REQUIRED header (base64 JSON: price, network, payee)
  3. Check price against spending cap
  4. Sign USDC transfer via CDP wallet
  5. Retry with X-PAYMENT header
  6. Validate response and save data

Uses lib/cdp_x402_signer.py and lib/wallet_manager.py.
"""

from __future__ import annotations

import base64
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

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_DIR = REPO_ROOT / "lib"

_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class Tier1Executor:
    """x402 micropayment provisioner -- wallet signing + 402 handshake."""

    def probe(self, source: Source) -> ProbeResult:
        return ProbeResult(
            classified_tier=PlanTier.X402,
            reason="x402 pay-per-request endpoint",
            requires_wallet=True,
        )

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        last_node = emitter.events[-1].node_id if emitter.events else None

        # Phase 1: Pre-flight checks
        wallet_addr = os.environ.get("X402_WALLET_ADDRESS", "")
        max_spend = float(os.environ.get("X402_MAX_SPEND_USD", "0.01"))
        cdp_key = os.environ.get("CDP_API_KEY_ID", "")

        if not wallet_addr or not cdp_key:
            missing = []
            if not wallet_addr:
                missing.append("X402_WALLET_ADDRESS")
            if not cdp_key:
                missing.append("CDP_API_KEY_ID")
            emitter.blocker(
                "Phase 1: Wallet Check",
                f"Missing env vars: {', '.join(missing)}",
                parent=last_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=1,
                error=f"Missing: {', '.join(missing)}. Configure .env for x402.",
            )

        wallet_node = emitter.step(
            "Phase 1: Wallet Check",
            f"Wallet: {wallet_addr[:10]}...{wallet_addr[-6:]} | Cap: ${max_spend}",
            parent=last_node,
        )

        # Phase 2: Probe endpoint for 402
        endpoint = source.endpoint or source.url
        if not endpoint.startswith("http"):
            endpoint = f"https://{endpoint}"

        probe_node = emitter.step(
            "Phase 2: Price Discovery",
            f"GET {endpoint} (expecting 402)",
            parent=wallet_node,
        )

        try:
            with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as client:
                r = client.get(endpoint)
        except Exception as e:
            emitter.failure(
                "Phase 2: Price Discovery",
                f"Request failed: {e}",
                parent=probe_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=str(e),
            )

        if r.status_code == 200:
            # Endpoint is actually open -- no payment needed
            emitter.step(
                "Phase 2: Price Discovery",
                "HTTP 200 -- endpoint is open (no payment required)",
                parent=probe_node,
            )
            sample_dir = emitter.run_dir / "samples"
            sample_dir.mkdir(parents=True, exist_ok=True)
            sample_path = sample_dir / f"{source.display_id}_sample.json"
            try:
                data = r.json()
                sample_path.write_text(json.dumps(data, indent=2, default=str)[:10000], encoding="utf-8")
            except Exception:
                sample_path.write_text(r.text[:10000], encoding="utf-8")

            emitter.success(
                "Phase 2: Price Discovery",
                f"{source.name}: LIVE -- no payment needed",
                parent=probe_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.PROVISIONED,
                tier=1,
                method="x402 endpoint returned 200 (open access)",
                data_sample_path=str(sample_path),
            )

        if r.status_code != 402:
            emitter.failure(
                "Phase 2: Price Discovery",
                f"Unexpected HTTP {r.status_code} (expected 402)",
                parent=probe_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=f"Expected 402, got {r.status_code}",
            )

        # Parse PAYMENT-REQUIRED header
        pr_raw = r.headers.get("payment-required", "")
        if not pr_raw:
            emitter.failure(
                "Phase 2: Price Discovery",
                "HTTP 402 but no PAYMENT-REQUIRED header",
                parent=probe_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error="402 without PAYMENT-REQUIRED header",
            )

        try:
            padded = pr_raw + "=" * (-len(pr_raw) % 4)
            payment_req = json.loads(base64.b64decode(padded))
        except Exception as e:
            emitter.failure(
                "Phase 2: Price Discovery",
                f"Failed to decode PAYMENT-REQUIRED: {e}",
                parent=probe_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=f"PAYMENT-REQUIRED decode error: {e}",
            )

        cost_raw = payment_req.get("maxAmountRequired", 0)
        cost_usd = int(cost_raw) / 1_000_000  # USDC has 6 decimals

        price_node = emitter.step(
            "Phase 2: Price Discovery",
            f"Price: ${cost_usd:.6f} | Cap: ${max_spend}",
            parent=probe_node,
            evidence=Evidence(extra={"payment_required": payment_req}),
        )

        # Price gate
        if cost_usd > max_spend:
            emitter.blocker(
                "Phase 3: Payment",
                f"SKIP: ${cost_usd:.4f} exceeds cap ${max_spend}",
                parent=price_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=1,
                error=f"Request costs ${cost_usd:.4f}, cap is ${max_spend}",
                cost_usd=cost_usd,
                notes="Endpoint too expensive for current spending cap",
            )

        # Phase 3: Sign and pay
        sign_node = emitter.step(
            "Phase 3: Payment",
            f"Signing USDC payment (${cost_usd:.6f}) via CDP wallet",
            parent=price_node,
        )

        try:
            payment_header = self._sign_payment(payment_req)
        except Exception as e:
            emitter.failure(
                "Phase 3: Payment",
                f"Signing failed: {e}",
                parent=sign_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=f"Payment signing failed: {e}",
                cost_usd=cost_usd,
            )

        # Phase 4: Retry with payment
        retry_node = emitter.step(
            "Phase 4: Paid Request",
            f"Retrying GET with X-PAYMENT header",
            parent=sign_node,
        )

        try:
            with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as client:
                r2 = client.get(endpoint, headers={"X-PAYMENT": payment_header})
        except Exception as e:
            emitter.failure(
                "Phase 4: Paid Request",
                f"Paid request failed: {e}",
                parent=retry_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=str(e),
                cost_usd=cost_usd,
            )

        if r2.status_code != 200:
            emitter.failure(
                "Phase 4: Paid Request",
                f"Paid request returned HTTP {r2.status_code}",
                parent=retry_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=1,
                error=f"Paid request returned {r2.status_code}",
                cost_usd=cost_usd,
            )

        # Save sample
        sample_dir = emitter.run_dir / "samples"
        sample_dir.mkdir(parents=True, exist_ok=True)
        sample_path = sample_dir / f"{source.display_id}_sample.json"
        try:
            data = r2.json()
            sample_path.write_text(json.dumps(data, indent=2, default=str)[:10000], encoding="utf-8")
        except Exception:
            sample_path.write_text(r2.text[:10000], encoding="utf-8")

        tx_hash = r2.headers.get("x-payment-response", r2.headers.get("payment-response", ""))

        emitter.success(
            "Phase 4: Paid Request",
            f"{source.name}: LIVE -- paid ${cost_usd:.6f} USDC",
            parent=retry_node,
            evidence=Evidence(extra={"tx_hash": tx_hash, "cost_usd": cost_usd}),
        )

        return Outcome(
            source_id=source.display_id,
            status=OutcomeStatus.PROVISIONED,
            tier=1,
            method=f"x402 payment (${cost_usd:.6f} USDC)",
            tx_hash=tx_hash or None,
            cost_usd=cost_usd,
            data_sample_path=str(sample_path),
        )

    def _sign_payment(self, payment_req: dict) -> str:
        """Sign the x402 payment using CDP. Returns the X-PAYMENT header value."""
        sys.path.insert(0, str(REPO_ROOT))
        from lib.cdp_x402_signer import CdpEvmSigner

        try:
            from cdp import CdpClient
        except ImportError:
            raise RuntimeError("cdp-sdk not installed. Run: pip install cdp-sdk 'x402[evm,requests]'")

        user_id = os.environ.get("SPEEDRUN_USER_ID", "")
        cdp = CdpClient()
        signer = CdpEvmSigner(cdp, account_name=user_id)

        # The actual signing depends on the x402 scheme version.
        # This is a simplified placeholder -- real implementation would use
        # x402's ExactEvmScheme or build the EIP-3009 payload.
        sig = signer.sign_typed_data(
            domain=payment_req.get("domain", {}),
            types=payment_req.get("types", {}),
            primary_type=payment_req.get("primaryType", ""),
            message=payment_req.get("message", {}),
        )
        return base64.b64encode(sig).decode("ascii")
