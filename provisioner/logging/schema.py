"""Pydantic models for the provisioning agent.

Every agent action, blocker, intervention, success, and failure emits a typed
SessionEvent. The diagram generator reads these events and nothing else.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class NodeType(str, Enum):
    AGENT_STEP = "agent_step"
    BLOCKER = "blocker"
    USER_INTERVENTION = "user_intervention"
    SUCCESS = "success"
    FAILURE = "failure"


class PlanTier(int, Enum):
    """Provisioner tier taxonomy (not the sources.json numbering)."""
    OPEN = 0
    X402 = 1
    SIGNUP = 2
    PAID = 3
    SALES = 4


class CampaignState(str, Enum):
    RECON = "recon"
    OUTREACH_SENT = "outreach_sent"
    AWAITING_VENDOR = "awaiting_vendor"
    IN_CONVERSATION = "in_conversation"
    OWNER_GATE = "owner_gate"
    FOLLOW_UP_DUE = "follow_up_due"
    OUTCOME = "outcome"
    DEAD_END = "dead_end"


class OutcomeStatus(str, Enum):
    PROVISIONED = "provisioned"
    FAILED = "failed"
    CAMPAIGN_ACTIVE = "campaign_active"
    BLOCKED = "blocked"


# ---------------------------------------------------------------------------
# Source & batch input
# ---------------------------------------------------------------------------

class Source(BaseModel):
    """A single data source target from a batch file."""
    id: str
    name: str
    url: str
    expected_tier: int | None = None
    goal: str = "data_sample"
    notes: str = ""

    # Fields carried over from sources.json for compatibility
    slug: str | None = None
    endpoint: str | None = None
    docs_url: str | None = None
    signup_url: str | None = None
    pricing: str | None = None
    description: str | None = None

    @property
    def display_id(self) -> str:
        return self.slug or self.id


class BatchInput(BaseModel):
    """A batch of sources to provision."""
    batch_id: str
    sources: list[Source]


# ---------------------------------------------------------------------------
# Session events (the critical schema -- drives all diagrams)
# ---------------------------------------------------------------------------

class Evidence(BaseModel):
    """Supporting evidence attached to an event node."""
    screenshot: str | None = None
    dom_snippet: str | None = None
    network_log: str | None = None
    har_entry: str | None = None
    email_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class SessionEvent(BaseModel):
    """A single node in the session flow graph.

    Every meaningful agent action emits one of these. The diagram generator
    reads events.jsonl and produces the flow diagram from these alone.
    """
    run_id: str
    source_id: str
    tier: int
    phase: str
    node_id: str
    parent_ids: list[str] = Field(default_factory=list)
    node_type: NodeType
    label: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    evidence: Evidence = Field(default_factory=Evidence)
    next_action: str | None = None
    duration_ms: int | None = None


# ---------------------------------------------------------------------------
# Probe & outcome
# ---------------------------------------------------------------------------

class ProbeResult(BaseModel):
    """Result of a tier executor's probe() -- lightweight classification."""
    classified_tier: PlanTier
    confidence: float = 1.0
    reason: str = ""
    requires_browser: bool = False
    requires_email: bool = False
    requires_wallet: bool = False
    requires_card: bool = False
    requires_campaign: bool = False


class Outcome(BaseModel):
    """Terminal result of a tier executor's execute()."""
    source_id: str
    status: OutcomeStatus
    tier: int
    method: str = ""
    api_key: str | None = None
    tx_hash: str | None = None
    data_sample_path: str | None = None
    cost_usd: float = 0.0
    patterns: list[str] = Field(default_factory=list)
    notes: str = ""
    error: str | None = None
    campaign_id: str | None = None
    outcome_score: int | None = None


# ---------------------------------------------------------------------------
# Campaign state (Tier 4 persistence)
# ---------------------------------------------------------------------------

class CampaignMessage(BaseModel):
    direction: str  # "outbound" | "inbound" | "owner"
    timestamp: datetime
    summary: str
    email_id: str | None = None


class OwnerApproval(BaseModel):
    requested_at: datetime
    action_proposed: str
    response: str | None = None
    responded_at: datetime | None = None


class Campaign(BaseModel):
    """Persistent state for a Tier 4 sales campaign."""
    campaign_id: str
    source_id: str
    state: CampaignState = CampaignState.RECON
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_activity: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    next_action_at: datetime | None = None
    email_thread_id: str | None = None
    outreach_method: str | None = None
    confirmation_text: str | None = None
    vendor_class: str | None = None
    messages: list[CampaignMessage] = Field(default_factory=list)
    owner_approvals: list[OwnerApproval] = Field(default_factory=list)
    outcome: Outcome | None = None
    events_file: str | None = None
