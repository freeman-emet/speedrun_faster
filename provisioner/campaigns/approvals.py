"""Owner approval gates for Tier 4 campaigns.

When the agent needs to commit (schedule a call, discuss pricing, share
requirements), it pauses the campaign, emails the owner a digest with the
proposed action, and waits for approve/reject/edit.
"""

from __future__ import annotations

import os

from provisioner.campaigns.state import CampaignStore
from provisioner.campaigns.threads import build_thread_context, notify_owner


def request_owner_approval(
    store: CampaignStore,
    campaign_id: str,
    proposed_action: str,
) -> bool:
    """Pause campaign and notify owner for approval.

    Returns True if the notification was sent successfully.
    """
    campaign = store.get(campaign_id)
    if campaign is None:
        return False

    owner_email = os.environ.get("OWNER_EMAIL", os.environ.get("SPEEDRUN_EMAIL", ""))
    user_id = os.environ.get("SPEEDRUN_USER_ID", "")

    if not owner_email or not user_id:
        store.request_approval(campaign_id, proposed_action)
        return False

    thread_summary = build_thread_context(
        [m.model_dump() for m in campaign.messages]
    )

    sent = notify_owner(
        owner_email=owner_email,
        user_id=user_id,
        vendor_name=campaign.source_id,
        thread_summary=thread_summary,
        proposed_action=proposed_action,
    )

    store.request_approval(campaign_id, proposed_action)
    return sent


def check_owner_response(
    store: CampaignStore,
    campaign_id: str,
) -> str | None:
    """Check if the owner has responded to the pending approval.

    Returns the response text ("approve", "reject", or "edit: ...") or None.
    """
    campaign = store.get(campaign_id)
    if campaign is None:
        return None

    if not campaign.owner_approvals:
        return None

    latest = campaign.owner_approvals[-1]
    return latest.response
