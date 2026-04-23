"""Secret scrubber -- redacts sensitive data before fixtures are committed.

Patterns scrubbed:
  - API keys, bearer tokens, session cookies matching known auth patterns
  - Email addresses from our catch-all domain (replaced with synthetic)
  - Card PANs and CVVs (never hit disk via the card service, but belt-and-suspenders)

The scrubber runs on the replay directory after a run completes and before
any fixture is committed to the repo.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# Patterns that indicate sensitive values
_AUTH_PATTERNS = [
    re.compile(r'(?i)(api[_-]?key|apikey|token|bearer|authorization|secret|password|session[_-]?id)\s*[=:]\s*["\']?([A-Za-z0-9_\-/.+=]{16,})["\']?'),
    re.compile(r'(?i)Bearer\s+([A-Za-z0-9_\-/.+=]{16,})'),
    re.compile(r'(?i)(sk-[A-Za-z0-9_\-]{20,})'),  # OpenAI-style keys
]

_EMAIL_PATTERN = re.compile(r'[a-zA-Z0-9_.+-]+@speedrun\.email')
_CARD_PAN = re.compile(r'\b(?:4[0-9]{12}(?:[0-9]{3})?|5[1-5][0-9]{14}|3[47][0-9]{13})\b')
_CVV = re.compile(r'(?i)\b(cvv|cvc|cvn)["\s:=]+(\d{3,4})\b')

REDACTED_PREFIX = "<REDACTED:"
_SYNTH_EMAIL_COUNTER = 0


def _synth_email() -> str:
    global _SYNTH_EMAIL_COUNTER
    _SYNTH_EMAIL_COUNTER += 1
    return f"fixture-user-{_SYNTH_EMAIL_COUNTER}@example.test"


def scrub_text(text: str) -> str:
    """Scrub sensitive patterns from a text string."""
    for pat in _AUTH_PATTERNS:
        text = pat.sub(lambda m: m.group(0)[:len(m.group(1)) + 1] + f'{REDACTED_PREFIX}auth>', text)

    text = _EMAIL_PATTERN.sub(lambda m: _synth_email(), text)
    text = _CARD_PAN.sub(f"{REDACTED_PREFIX}card>", text)
    text = _CVV.sub(lambda m: m.group(1) + f'={REDACTED_PREFIX}cvv>', text)

    return text


def scrub_json(data: Any) -> Any:
    """Recursively scrub sensitive values in a JSON-like structure."""
    if isinstance(data, str):
        return scrub_text(data)
    if isinstance(data, dict):
        return {k: scrub_json(v) for k, v in data.items()}
    if isinstance(data, list):
        return [scrub_json(item) for item in data]
    return data


def scrub_file(path: Path) -> bool:
    """Scrub a single file in place. Returns True if changes were made."""
    if path.suffix == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            scrubbed = scrub_json(data)
            new_text = json.dumps(scrubbed, indent=2)
            old_text = json.dumps(data, indent=2)
            if new_text != old_text:
                path.write_text(new_text, encoding="utf-8")
                return True
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
    elif path.suffix in (".html", ".har", ".txt", ".log", ".jsonl"):
        try:
            text = path.read_text(encoding="utf-8")
            scrubbed = scrub_text(text)
            if scrubbed != text:
                path.write_text(scrubbed, encoding="utf-8")
                return True
        except UnicodeDecodeError:
            pass
    return False


def scrub_directory(replay_dir: Path) -> list[str]:
    """Scrub all files in a replay directory. Returns list of modified file names."""
    global _SYNTH_EMAIL_COUNTER
    _SYNTH_EMAIL_COUNTER = 0

    modified = []
    for path in replay_dir.rglob("*"):
        if path.is_file() and not path.name.startswith("."):
            if scrub_file(path):
                modified.append(path.name)
    return modified
