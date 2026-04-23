"""Multi-party email thread management for Tier 4 campaigns.

Tracks three parties:
  - Agent (sends as Brickroad identity)
  - Vendor (replies to forms/emails)
  - Owner (approves/rejects via forwarded digests)

Thread context: maintains conversation history for coherent follow-ups.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_DIR = REPO_ROOT / "lib"
CONTEXT_WINDOW = 5  # last N messages for drafting replies


def check_inbox(user_id: str, *, from_filter: str = "", timeout: int = 5) -> list[dict]:
    """Poll inbox for new messages, optionally filtered by sender domain."""
    email_script = LIB_DIR / "email_client.py"
    if not email_script.exists():
        return []

    import subprocess
    cmd = [sys.executable, str(email_script), "list", "--user-id", user_id]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=str(REPO_ROOT),
        )
        if result.returncode != 0:
            return []
        # Parse output -- email_client.py list outputs JSON
        import json
        try:
            return json.loads(result.stdout)
        except (json.JSONDecodeError, ValueError):
            return []
    except Exception:
        return []


def send_email(
    user_id: str,
    to: str,
    subject: str,
    body: str,
) -> bool:
    """Send an email via the proxy email system."""
    email_script = LIB_DIR / "email_client.py"
    if not email_script.exists():
        return False

    import subprocess
    cmd = [
        sys.executable, str(email_script), "send",
        "--user-id", user_id,
        "--to", to,
        "--subject", subject,
        "--body", body,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT),
        )
        return result.returncode == 0
    except Exception:
        return False


def reply_to_email(
    user_id: str,
    email_id: str,
    body: str,
) -> bool:
    """Reply to an existing email thread."""
    email_script = LIB_DIR / "email_client.py"
    if not email_script.exists():
        return False

    import subprocess
    cmd = [
        sys.executable, str(email_script), "reply",
        "--user-id", user_id,
        "--email-id", email_id,
        "--body", body,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT),
        )
        return result.returncode == 0
    except Exception:
        return False


def build_thread_context(messages: list[dict], max_messages: int = CONTEXT_WINDOW) -> str:
    """Build a text summary of recent messages for LLM context."""
    recent = messages[-max_messages:]
    lines = []
    for msg in recent:
        direction = msg.get("direction", "?")
        summary = msg.get("summary", "")
        ts = msg.get("timestamp", "")
        lines.append(f"[{direction}] {ts}: {summary}")
    return "\n".join(lines)


def notify_owner(
    owner_email: str,
    user_id: str,
    vendor_name: str,
    thread_summary: str,
    proposed_action: str,
) -> bool:
    """Email the owner a digest requesting approval."""
    subject = f"[Brickroad Provisioner] Approval needed: {vendor_name}"
    body = f"""Campaign update for {vendor_name}:

Thread summary:
{thread_summary}

Proposed next action:
{proposed_action}

Reply with one of:
  - "approve" to proceed
  - "reject" to abandon
  - "edit: [your revised message]" to modify the proposed action

This is an automated message from the Brickroad Provisioning Agent.
"""
    return send_email(user_id, owner_email, subject, body)
