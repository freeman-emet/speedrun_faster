"""Campaign state machine and persistence.

Manages the lifecycle of Tier 4 sales campaigns. State is persisted in
campaigns.json at the provisioner root so campaigns survive across sessions.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from provisioner.logging.schema import (
    Campaign,
    CampaignMessage,
    CampaignState,
    OwnerApproval,
)

CAMPAIGNS_FILE = Path(__file__).resolve().parent.parent / "campaigns.json"

# Follow-up schedule: days after initial outreach
FOLLOW_UP_DAYS = [3, 7, 14]
DEAD_END_DAY = 21


class CampaignStore:
    """Persists campaign state to campaigns.json."""

    def __init__(self, path: Path = CAMPAIGNS_FILE):
        self.path = path
        self._campaigns: dict[str, Campaign] = {}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for cid, data in raw.items():
                self._campaigns[cid] = Campaign.model_validate(data)

    def _save(self) -> None:
        data = {cid: json.loads(c.model_dump_json()) for cid, c in self._campaigns.items()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def get(self, campaign_id: str) -> Campaign | None:
        return self._campaigns.get(campaign_id)

    def get_by_source(self, source_id: str) -> Campaign | None:
        for c in self._campaigns.values():
            if c.source_id == source_id and c.state not in (CampaignState.OUTCOME, CampaignState.DEAD_END):
                return c
        return None

    def create(self, campaign_id: str, source_id: str, events_file: str = "") -> Campaign:
        now = datetime.now(timezone.utc)
        campaign = Campaign(
            campaign_id=campaign_id,
            source_id=source_id,
            state=CampaignState.RECON,
            created_at=now,
            last_activity=now,
            events_file=events_file,
        )
        self._campaigns[campaign_id] = campaign
        self._save()
        return campaign

    def update(self, campaign: Campaign) -> None:
        campaign.last_activity = datetime.now(timezone.utc)
        self._campaigns[campaign.campaign_id] = campaign
        self._save()

    def transition(self, campaign_id: str, new_state: CampaignState) -> Campaign:
        campaign = self._campaigns[campaign_id]
        campaign.state = new_state
        campaign.last_activity = datetime.now(timezone.utc)
        self._save()
        return campaign

    def add_message(self, campaign_id: str, direction: str, summary: str, email_id: str | None = None) -> None:
        campaign = self._campaigns[campaign_id]
        campaign.messages.append(CampaignMessage(
            direction=direction,
            timestamp=datetime.now(timezone.utc),
            summary=summary,
            email_id=email_id,
        ))
        campaign.last_activity = datetime.now(timezone.utc)
        self._save()

    def request_approval(self, campaign_id: str, action_proposed: str) -> None:
        campaign = self._campaigns[campaign_id]
        campaign.owner_approvals.append(OwnerApproval(
            requested_at=datetime.now(timezone.utc),
            action_proposed=action_proposed,
        ))
        campaign.state = CampaignState.OWNER_GATE
        campaign.last_activity = datetime.now(timezone.utc)
        self._save()

    def resolve_approval(self, campaign_id: str, response: str) -> None:
        campaign = self._campaigns[campaign_id]
        if campaign.owner_approvals:
            latest = campaign.owner_approvals[-1]
            latest.response = response
            latest.responded_at = datetime.now(timezone.utc)
        campaign.state = CampaignState.IN_CONVERSATION
        campaign.last_activity = datetime.now(timezone.utc)
        self._save()

    def schedule_follow_up(self, campaign_id: str) -> datetime | None:
        """Calculate and set the next follow-up time based on the schedule."""
        campaign = self._campaigns[campaign_id]
        days_elapsed = (datetime.now(timezone.utc) - campaign.created_at).days
        for day in FOLLOW_UP_DAYS:
            if days_elapsed < day:
                next_time = campaign.created_at + timedelta(days=day)
                campaign.next_action_at = next_time
                self._save()
                return next_time
        # Past all follow-ups -- mark for dead end evaluation
        if days_elapsed >= DEAD_END_DAY:
            campaign.state = CampaignState.DEAD_END
            self._save()
        return None

    def list_active(self) -> list[Campaign]:
        return [
            c for c in self._campaigns.values()
            if c.state not in (CampaignState.OUTCOME, CampaignState.DEAD_END)
        ]

    def list_due(self) -> list[Campaign]:
        """Return campaigns with follow-up actions due now."""
        now = datetime.now(timezone.utc)
        return [
            c for c in self._campaigns.values()
            if c.next_action_at and c.next_action_at <= now
            and c.state in (CampaignState.AWAITING_VENDOR, CampaignState.FOLLOW_UP_DUE)
        ]

    @property
    def all_campaigns(self) -> dict[str, Campaign]:
        return dict(self._campaigns)
