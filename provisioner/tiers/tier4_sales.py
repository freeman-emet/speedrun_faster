"""Tier 4 executor -- Wall of Death (sales campaign required).

Multi-session executor for sources that require engaging a sales process:
  - Contact form submission or initial email
  - Multi-day email back-and-forth with vendor
  - Owner approval gates for commitments
  - Follow-up scheduling (day 3, 7, 14; dead-end at day 21)
  - Outcome scoring using vendor-outreach rubric (0-5)

Unlike Tiers 0-3, this executor returns intermediate outcomes with
status=campaign_active. The runner resumes campaigns on subsequent invocations.

Uses vendor-outreach-agent SKILL.md patterns for form fills and scoring.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from provisioner.campaigns.approvals import check_owner_response, request_owner_approval
from provisioner.campaigns.state import CampaignStore, DEAD_END_DAY
from provisioner.campaigns.threads import build_thread_context, check_inbox, send_email
from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import (
    CampaignState,
    Evidence,
    Outcome,
    OutcomeStatus,
    PlanTier,
    ProbeResult,
    Source,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_DIR = REPO_ROOT / "lib"

# Vendor-outreach rubric (from SKILL.md)
OUTCOME_SCORES = {
    "SAMPLE-OBTAINED": 5,
    "CALL-BOOKED": 4,
    "FORM-SUBMITTED": 3,
    "PRICING-REVEALED": 2,
    "DEAD-END-GATED": 1,
    "DEAD-END-NO-PATH": 0,
}


class Tier4Executor:
    """Sales campaign provisioner -- multi-session, multi-party."""

    def __init__(self):
        self._store = CampaignStore()

    def probe(self, source: Source) -> ProbeResult:
        return ProbeResult(
            classified_tier=PlanTier.SALES,
            reason="Sales process required (contact form, demo request, or email outreach)",
            requires_browser=True,
            requires_email=True,
            requires_campaign=True,
        )

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        last_node = emitter.events[-1].node_id if emitter.events else None

        # Check for existing campaign
        existing = self._store.get_by_source(source.display_id)
        if existing:
            return self._resume_campaign(existing, source, emitter, last_node)

        return self._start_campaign(source, emitter, last_node)

    def _start_campaign(self, source: Source, emitter: EventEmitter, parent: str | None) -> Outcome:
        """Start a new sales campaign."""
        campaign_id = f"tier4-{source.display_id}-{datetime.now(timezone.utc).strftime('%Y%m%d')}"
        campaign = self._store.create(
            campaign_id, source.display_id,
            events_file=str(emitter.events_path),
        )

        # Phase 1: Reconnaissance
        recon = emitter.step(
            "Phase 1: Vendor Reconnaissance",
            f"Analyzing {source.name} for sales engagement path",
            parent=parent,
        )

        signup_url = source.signup_url or source.url
        if not signup_url:
            emitter.failure(
                "Phase 1: Vendor Reconnaissance",
                "No URL to engage vendor",
                parent=recon,
            )
            self._store.transition(campaign_id, CampaignState.DEAD_END)
            return self._score_outcome(campaign, "DEAD-END-NO-PATH", source, emitter)

        # Classify vendor type
        vendor_class = self._classify_vendor(source)
        campaign.vendor_class = vendor_class
        self._store.update(campaign)

        class_node = emitter.step(
            "Phase 1: Vendor Reconnaissance",
            f"Vendor classified as: {vendor_class}",
            parent=recon,
            evidence=Evidence(extra={"vendor_class": vendor_class, "url": signup_url}),
        )

        if vendor_class == "dead-end":
            emitter.failure(
                "Phase 1: Vendor Reconnaissance",
                f"No viable engagement path for {source.name}",
                parent=class_node,
            )
            self._store.transition(campaign_id, CampaignState.DEAD_END)
            return self._score_outcome(campaign, "DEAD-END-NO-PATH", source, emitter)

        # Phase 2: Outreach
        outreach = emitter.step(
            "Phase 2: Outreach",
            f"Preparing outreach for {source.name} ({vendor_class})",
            parent=class_node,
        )

        # Attempt form fill via browser
        form_result = self._submit_form(signup_url, source, emitter, outreach)

        if form_result.get("submitted"):
            campaign.outreach_method = form_result.get("method", "form")
            campaign.confirmation_text = form_result.get("confirmation", "")
            self._store.add_message(campaign_id, "outbound", f"Form submitted: {form_result.get('method', 'form')}")
            self._store.transition(campaign_id, CampaignState.OUTREACH_SENT)

            emitter.success(
                "Phase 2: Outreach",
                f"Outreach sent via {form_result.get('method', 'form')}",
                parent=outreach,
                evidence=Evidence(extra=form_result),
            )

            # Schedule first follow-up
            self._store.transition(campaign_id, CampaignState.AWAITING_VENDOR)
            next_fu = self._store.schedule_follow_up(campaign_id)

            if next_fu:
                emitter.step(
                    "Phase 2: Outreach",
                    f"Follow-up scheduled: {next_fu.strftime('%Y-%m-%d')}",
                    parent=outreach,
                )

            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.CAMPAIGN_ACTIVE,
                tier=4,
                method=f"Outreach via {form_result.get('method', 'form')}",
                campaign_id=campaign_id,
                outcome_score=OUTCOME_SCORES.get("FORM-SUBMITTED", 3),
                notes=f"Campaign active. Awaiting vendor response. Next follow-up: {next_fu}",
            )
        else:
            # Form submission failed
            error = form_result.get("error", "Unknown")
            blocker_node = emitter.blocker(
                "Phase 2: Outreach",
                f"Form submission failed: {error[:60]}",
                parent=outreach,
                evidence=Evidence(extra=form_result),
            )

            # Try direct email as fallback
            email_sent = self._send_direct_email(source, emitter, blocker_node)
            if email_sent:
                self._store.add_message(campaign_id, "outbound", "Direct email sent as fallback")
                self._store.transition(campaign_id, CampaignState.AWAITING_VENDOR)
                self._store.schedule_follow_up(campaign_id)

                return Outcome(
                    source_id=source.display_id,
                    status=OutcomeStatus.CAMPAIGN_ACTIVE,
                    tier=4,
                    method="Direct email (form failed)",
                    campaign_id=campaign_id,
                    outcome_score=OUTCOME_SCORES.get("FORM-SUBMITTED", 3),
                    notes="Form failed, fell back to direct email",
                )

            self._store.transition(campaign_id, CampaignState.DEAD_END)
            return self._score_outcome(campaign, "DEAD-END-GATED", source, emitter)

    def _resume_campaign(
        self, campaign: Campaign, source: Source, emitter: EventEmitter, parent: str | None
    ) -> Outcome:
        """Resume an existing campaign."""
        resume_node = emitter.step(
            "Campaign Resume",
            f"Resuming campaign {campaign.campaign_id} (state: {campaign.state.value})",
            parent=parent,
        )

        days_elapsed = (datetime.now(timezone.utc) - campaign.created_at).days

        if campaign.state == CampaignState.OWNER_GATE:
            response = check_owner_response(self._store, campaign.campaign_id)
            if response:
                emitter.step(
                    "Campaign Resume",
                    f"Owner responded: {response[:40]}",
                    parent=resume_node,
                )
                self._store.resolve_approval(campaign.campaign_id, response)

                if response.lower().startswith("reject"):
                    self._store.transition(campaign.campaign_id, CampaignState.DEAD_END)
                    return self._score_outcome(campaign, "DEAD-END-GATED", source, emitter)
            else:
                emitter.intervention(
                    "Campaign Resume",
                    f"Waiting for owner approval (requested {campaign.owner_approvals[-1].requested_at.strftime('%Y-%m-%d')})",
                    parent=resume_node,
                )
                return Outcome(
                    source_id=source.display_id,
                    status=OutcomeStatus.CAMPAIGN_ACTIVE,
                    tier=4,
                    campaign_id=campaign.campaign_id,
                    notes="Awaiting owner approval",
                )

        if campaign.state in (CampaignState.AWAITING_VENDOR, CampaignState.FOLLOW_UP_DUE):
            # Check for vendor replies
            user_id = os.environ.get("SPEEDRUN_USER_ID", "")
            if user_id:
                new_emails = check_inbox(user_id)
                vendor_replies = [e for e in new_emails if self._is_from_vendor(e, source)]

                if vendor_replies:
                    emitter.success(
                        "Campaign Resume",
                        f"Vendor replied! ({len(vendor_replies)} new message(s))",
                        parent=resume_node,
                    )
                    self._store.transition(campaign.campaign_id, CampaignState.IN_CONVERSATION)
                    for reply in vendor_replies:
                        self._store.add_message(
                            campaign.campaign_id, "inbound",
                            reply.get("subject", "Vendor reply"),
                            email_id=reply.get("id"),
                        )

                    # Vendor replied -- request owner approval before responding
                    thread_ctx = build_thread_context([m.model_dump() for m in campaign.messages])
                    request_owner_approval(
                        self._store, campaign.campaign_id,
                        f"Vendor {source.name} has replied. Proposed: acknowledge and continue conversation.",
                    )
                    emitter.intervention(
                        "Campaign Resume",
                        "Owner approval requested for response",
                        parent=resume_node,
                    )
                    return Outcome(
                        source_id=source.display_id,
                        status=OutcomeStatus.CAMPAIGN_ACTIVE,
                        tier=4,
                        campaign_id=campaign.campaign_id,
                        notes="Vendor replied. Awaiting owner approval to respond.",
                    )

            # No reply -- check if follow-up is due
            if days_elapsed >= DEAD_END_DAY:
                emitter.failure(
                    "Campaign Resume",
                    f"No response after {days_elapsed} days -- marking as dead end",
                    parent=resume_node,
                )
                self._store.transition(campaign.campaign_id, CampaignState.DEAD_END)
                return self._score_outcome(campaign, "DEAD-END-GATED", source, emitter)

            next_fu = self._store.schedule_follow_up(campaign.campaign_id)
            if next_fu and next_fu <= datetime.now(timezone.utc):
                emitter.step(
                    "Campaign Resume",
                    f"Sending follow-up (day {days_elapsed})",
                    parent=resume_node,
                )
                self._send_follow_up(campaign, source)
                self._store.add_message(campaign.campaign_id, "outbound", f"Follow-up sent (day {days_elapsed})")

            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.CAMPAIGN_ACTIVE,
                tier=4,
                campaign_id=campaign.campaign_id,
                notes=f"Awaiting vendor response. Day {days_elapsed}. Next action: {next_fu}",
            )

        # Default: campaign is in some other state
        return Outcome(
            source_id=source.display_id,
            status=OutcomeStatus.CAMPAIGN_ACTIVE,
            tier=4,
            campaign_id=campaign.campaign_id,
            notes=f"Campaign state: {campaign.state.value}",
        )

    def _classify_vendor(self, source: Source) -> str:
        """Classify vendor type from source metadata."""
        notes = (source.notes or "").lower()
        pricing = (source.pricing or "").lower()

        if "contact" in notes or "sales" in notes or "demo" in notes:
            return "demo-required"
        if "form" in notes:
            return "quote-only"
        if "free" in pricing and ("signup" in notes or source.signup_url):
            return "self-serve"
        if not source.signup_url and "contact" not in notes:
            return "dead-end"
        return "demo-required"

    def _submit_form(
        self, url: str, source: Source, emitter: EventEmitter, parent: str
    ) -> dict:
        """Attempt to submit a contact/demo form via browser."""
        signup_script = LIB_DIR / "browser_signup.py"
        if not signup_script.exists():
            return {"submitted": False, "error": "browser_signup.py not found"}

        email = os.environ.get("SPEEDRUN_EMAIL", "")
        if not email:
            return {"submitted": False, "error": "SPEEDRUN_EMAIL not set"}

        import subprocess
        fields = {
            "email": email,
            "name": "Freeman Lewin",
            "company": "Brickroad",
            "title": "CEO",
            "message": (
                f"I'm evaluating {source.name} for potential inclusion in the Brickroad Network. "
                f"We're a data infrastructure company building agentic procurement tooling for AI labs "
                f"and financial firms. Could we discuss access options for {source.description or 'your data'}?"
            ),
        }

        screenshot_dir = emitter.run_dir / "screenshots"
        screenshot_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable, str(signup_script),
            "--url", url,
            "--mode", "signup",
            "--screenshot-dir", str(screenshot_dir),
            "--fields", json.dumps(fields),
        ]

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120, cwd=str(REPO_ROOT),
            )
            if result.stdout.strip():
                for line in reversed(result.stdout.strip().split("\n")):
                    try:
                        data = json.loads(line)
                        return {
                            "submitted": data.get("success", False),
                            "method": "browser_form",
                            "confirmation": str(data.get("page_url", "")),
                            "error": data.get("error", ""),
                        }
                    except json.JSONDecodeError:
                        continue
            return {"submitted": False, "error": result.stderr[:200] or "No output"}
        except subprocess.TimeoutExpired:
            return {"submitted": False, "error": "Form submission timed out"}
        except Exception as e:
            return {"submitted": False, "error": str(e)}

    def _send_direct_email(self, source: Source, emitter: EventEmitter, parent: str) -> bool:
        """Send a direct email to the vendor as a fallback."""
        user_id = os.environ.get("SPEEDRUN_USER_ID", "")
        if not user_id:
            return False

        # Try to find a vendor email from source metadata
        vendor_email = None
        for field in [source.signup_url, source.notes]:
            if field and "@" in field:
                import re
                match = re.search(r'[\w.+-]+@[\w-]+\.[\w.]+', field)
                if match:
                    vendor_email = match.group()
                    break

        if not vendor_email:
            emitter.step(
                "Phase 2: Outreach",
                "No vendor email found for direct outreach",
                parent=parent,
            )
            return False

        body = (
            f"Hi,\n\n"
            f"I'm Freeman Lewin, CEO at Brickroad. We're a data infrastructure company "
            f"building agentic procurement tooling for AI labs and financial firms.\n\n"
            f"I'm reaching out because we're evaluating {source.name} for potential "
            f"inclusion in the Brickroad Network. Could we discuss access options?\n\n"
            f"Best,\nFreeman"
        )

        sent = send_email(user_id, vendor_email, f"Data access inquiry: {source.name}", body)
        if sent:
            emitter.success(
                "Phase 2: Outreach",
                f"Direct email sent to {vendor_email}",
                parent=parent,
            )
        return sent

    def _send_follow_up(self, campaign: Campaign, source: Source) -> bool:
        """Send a follow-up email."""
        user_id = os.environ.get("SPEEDRUN_USER_ID", "")
        if not user_id or not campaign.messages:
            return False

        last_outbound = None
        for msg in reversed(campaign.messages):
            if msg.direction == "outbound" and msg.email_id:
                last_outbound = msg
                break

        from provisioner.campaigns.threads import reply_to_email
        if last_outbound and last_outbound.email_id:
            return reply_to_email(
                user_id, last_outbound.email_id,
                f"Hi, just following up on my earlier message about {source.name}. "
                f"Would love to connect when you have a moment.",
            )
        return False

    def _is_from_vendor(self, email: dict, source: Source) -> bool:
        """Check if an email is from the vendor."""
        sender = email.get("from", "").lower()
        url = (source.url or source.signup_url or "").lower()
        from urllib.parse import urlparse
        domain = urlparse(url).netloc.replace("www.", "") if url.startswith("http") else ""
        return domain and domain in sender

    def _score_outcome(
        self, campaign: Campaign, outcome_class: str, source: Source, emitter: EventEmitter
    ) -> Outcome:
        """Score the campaign using the vendor-outreach rubric."""
        score = OUTCOME_SCORES.get(outcome_class, 0)
        emitter.step(
            "Final State",
            f"Score: {score} ({outcome_class})",
            parent=emitter.events[-1].node_id if emitter.events else None,
        )

        campaign.state = CampaignState.OUTCOME
        self._store.update(campaign)

        return Outcome(
            source_id=source.display_id,
            status=OutcomeStatus.FAILED if score <= 1 else OutcomeStatus.CAMPAIGN_ACTIVE,
            tier=4,
            method=campaign.outreach_method or "none",
            campaign_id=campaign.campaign_id,
            outcome_score=score,
            notes=f"Outcome: {outcome_class} (score {score}/5)",
        )
