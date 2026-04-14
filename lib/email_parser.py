#!/usr/bin/env python3
"""
Email Parser for ODAB Speedrun
================================
Extracts structured data from raw email content (.eml strings):
  - Verification / confirmation links
  - API keys delivered inline
  - Sales engagement signals (demo confirmations, follow-ups)

Operates on raw RFC 822 email strings (as stored by the Cloudflare Worker).

Usage (CLI):
    # Parse a raw .eml file
    python3 lib/email_parser.py parse --file /path/to/email.eml

    # Extract verification links from stdin
    echo "<raw email>" | python3 lib/email_parser.py links

Usage (Python import):
    from lib.email_parser import extract_verification_links, extract_api_keys
    links = extract_verification_links(raw_email_string)
    keys = extract_api_keys(raw_email_string)
"""

import argparse
import email
import json
import re
import sys
from email import policy
from html.parser import HTMLParser


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_email_text_parts(raw_email):
    """
    Parse a raw RFC 822 email and return (plain_text, html_text) bodies.
    Handles multipart messages; returns the first plain and first HTML part found.
    """
    msg = email.message_from_string(raw_email, policy=policy.default)

    plain_text = ""
    html_text = ""

    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            if ct == "text/plain" and not plain_text:
                plain_text = part.get_content()
            elif ct == "text/html" and not html_text:
                html_text = part.get_content()
    else:
        ct = msg.get_content_type()
        body = msg.get_content()
        if ct == "text/html":
            html_text = body
        else:
            plain_text = body

    return plain_text, html_text


class _LinkExtractor(HTMLParser):
    """Extracts href values from <a> tags."""

    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self.links.append(value)


def _extract_urls_from_html(html):
    """Extract all href URLs from HTML content."""
    parser = _LinkExtractor()
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.links


def _extract_urls_from_text(text):
    """Extract URLs from plain text using regex."""
    url_pattern = re.compile(
        r'https?://[^\s<>"\')\]]+',
        re.IGNORECASE,
    )
    return url_pattern.findall(text)


# ---------------------------------------------------------------------------
# Verification link extraction
# ---------------------------------------------------------------------------

_VERIFY_URL_PATTERNS = [
    re.compile(r"verify", re.IGNORECASE),
    re.compile(r"confirm", re.IGNORECASE),
    re.compile(r"activate", re.IGNORECASE),
    re.compile(r"validation", re.IGNORECASE),
    re.compile(r"email[_-]?confirm", re.IGNORECASE),
    re.compile(r"token=", re.IGNORECASE),
    re.compile(r"auth/callback", re.IGNORECASE),
    re.compile(r"registration", re.IGNORECASE),
    re.compile(r"click[_-]?here", re.IGNORECASE),
]

_VERIFY_EXCLUDE_PATTERNS = [
    re.compile(r"unsubscribe", re.IGNORECASE),
    re.compile(r"privacy", re.IGNORECASE),
    re.compile(r"terms", re.IGNORECASE),
    re.compile(r"preferences", re.IGNORECASE),
    re.compile(r"\.(png|jpg|gif|css|ico)", re.IGNORECASE),
]


def extract_verification_links(raw_email):
    """
    Extract likely verification/confirmation URLs from a raw email.

    Returns list of URL strings, scored by likelihood (best first).
    """
    plain_text, html_text = _get_email_text_parts(raw_email)

    all_urls = set()
    if html_text:
        all_urls.update(_extract_urls_from_html(html_text))
    if plain_text:
        all_urls.update(_extract_urls_from_text(plain_text))

    scored = []
    for url in all_urls:
        if any(p.search(url) for p in _VERIFY_EXCLUDE_PATTERNS):
            continue

        score = sum(1 for p in _VERIFY_URL_PATTERNS if p.search(url))
        if score > 0:
            scored.append((score, url))

    scored.sort(key=lambda x: -x[0])
    return [url for _, url in scored]


# ---------------------------------------------------------------------------
# API key extraction
# ---------------------------------------------------------------------------

_API_KEY_PATTERNS = [
    re.compile(r"(?:api[_\s-]*key|token|access[_\s-]*key|secret[_\s-]*key)\s*[:=]\s*([A-Za-z0-9_\-]{16,128})", re.IGNORECASE),
    re.compile(r"(?:your|new)\s+(?:api\s+)?key\s+(?:is|:)\s*([A-Za-z0-9_\-]{16,128})", re.IGNORECASE),
    re.compile(r"key:\s*<code>([A-Za-z0-9_\-]{16,128})</code>", re.IGNORECASE),
    re.compile(r"<code[^>]*>\s*([A-Za-z0-9_\-]{20,128})\s*</code>", re.IGNORECASE),
    re.compile(r"`([A-Za-z0-9_\-]{20,128})`"),
    re.compile(r"(?:^|\s)([A-Fa-f0-9]{32,64})(?:\s|$)"),
]

_API_KEY_FALSE_POSITIVES = {
    "unsubscribe",
    "tracking",
    "pixel",
    "click",
    "open",
    "redirect",
}


def extract_api_keys(raw_email):
    """
    Extract likely API keys/tokens from a raw email.

    Returns list of dicts: {"key": ..., "context": ...} where context
    is the surrounding text snippet.
    """
    plain_text, html_text = _get_email_text_parts(raw_email)
    combined = f"{plain_text}\n{html_text}"

    found = []
    seen = set()

    for pattern in _API_KEY_PATTERNS:
        for match in pattern.finditer(combined):
            key = match.group(1) if match.lastindex else match.group(0)
            key = key.strip()

            if key in seen:
                continue
            if len(key) < 16:
                continue
            if any(fp in key.lower() for fp in _API_KEY_FALSE_POSITIVES):
                continue

            start = max(0, match.start() - 50)
            end = min(len(combined), match.end() + 50)
            context = combined[start:end].strip()
            context = re.sub(r"\s+", " ", context)

            seen.add(key)
            found.append({"key": key, "context": context})

    return found


# ---------------------------------------------------------------------------
# Sales engagement detection
# ---------------------------------------------------------------------------

_SALES_POSITIVE_SIGNALS = [
    re.compile(r"demo\s+(is\s+)?scheduled", re.IGNORECASE),
    re.compile(r"call\s+(is\s+)?confirmed", re.IGNORECASE),
    re.compile(r"meeting\s+(has\s+been\s+)?booked", re.IGNORECASE),
    re.compile(r"follow[_\s-]?up", re.IGNORECASE),
    re.compile(r"thank\s+you\s+for\s+(your\s+)?interest", re.IGNORECASE),
    re.compile(r"trial\s+(has\s+been\s+)?activated", re.IGNORECASE),
    re.compile(r"access\s+(has\s+been\s+)?granted", re.IGNORECASE),
    re.compile(r"credentials\s+(are|below|attached)", re.IGNORECASE),
    re.compile(r"welcome\s+to", re.IGNORECASE),
    re.compile(r"getting\s+started", re.IGNORECASE),
]

_SALES_REJECTION_SIGNALS = [
    re.compile(r"not\s+(?:available|offering|accepting)", re.IGNORECASE),
    re.compile(r"no\s+longer\s+accept", re.IGNORECASE),
    re.compile(r"unfortunately", re.IGNORECASE),
    re.compile(r"unable\s+to\s+(?:provide|offer|grant)", re.IGNORECASE),
    re.compile(r"not\s+a\s+good\s+fit", re.IGNORECASE),
]


def classify_sales_response(raw_email):
    """
    Classify a sales/vendor email as positive engagement, rejection, or neutral.

    Returns dict:
        {
            "classification": "positive" | "rejection" | "neutral",
            "signals": ["matched signal descriptions..."],
            "action_items": ["suggested next steps..."]
        }
    """
    plain_text, html_text = _get_email_text_parts(raw_email)
    combined = f"{plain_text}\n{html_text}"

    positive = []
    negative = []

    for pattern in _SALES_POSITIVE_SIGNALS:
        m = pattern.search(combined)
        if m:
            start = max(0, m.start() - 30)
            end = min(len(combined), m.end() + 30)
            positive.append(combined[start:end].strip())

    for pattern in _SALES_REJECTION_SIGNALS:
        m = pattern.search(combined)
        if m:
            start = max(0, m.start() - 30)
            end = min(len(combined), m.end() + 30)
            negative.append(combined[start:end].strip())

    if positive and not negative:
        classification = "positive"
        action_items = _suggest_positive_actions(combined)
    elif negative:
        classification = "rejection"
        action_items = ["Log rejection and mark source as sales-blocked"]
    else:
        classification = "neutral"
        action_items = ["Review email manually for next steps"]

    return {
        "classification": classification,
        "signals": positive + negative,
        "action_items": action_items,
    }


def _suggest_positive_actions(text):
    """Suggest next steps based on positive sales response content."""
    actions = []

    if re.search(r"(calendar|meeting|call|zoom|teams|schedule)", text, re.IGNORECASE):
        actions.append("Join scheduled meeting / demo call")

    if re.search(r"(credentials|login|password|username)", text, re.IGNORECASE):
        actions.append("Extract credentials and test API access")

    if re.search(r"(trial|sandbox|test)", text, re.IGNORECASE):
        actions.append("Activate trial and write provision.py")

    if not actions:
        actions.append("Reply to continue engagement")

    return actions


# ---------------------------------------------------------------------------
# Unified parse
# ---------------------------------------------------------------------------

def parse_email(raw_email):
    """
    Full parse of a raw email: extract all structured data.

    Returns dict with verification_links, api_keys, and sales_classification.
    """
    msg = email.message_from_string(raw_email, policy=policy.default)

    return {
        "headers": {
            "from": str(msg.get("From", "")),
            "to": str(msg.get("To", "")),
            "subject": str(msg.get("Subject", "")),
            "date": str(msg.get("Date", "")),
            "message_id": str(msg.get("Message-ID", "")),
        },
        "verification_links": extract_verification_links(raw_email),
        "api_keys": extract_api_keys(raw_email),
        "sales_classification": classify_sales_response(raw_email),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="ODAB Speedrun Email Parser")
    sub = parser.add_subparsers(dest="command", required=True)

    p_parse = sub.add_parser("parse", help="Full parse of a .eml file")
    p_parse.add_argument("--file", required=True, help="Path to .eml file")

    p_links = sub.add_parser("links", help="Extract verification links (reads stdin)")
    p_keys = sub.add_parser("keys", help="Extract API keys (reads stdin)")
    p_sales = sub.add_parser("sales", help="Classify sales response (reads stdin)")

    args = parser.parse_args()

    if args.command == "parse":
        with open(args.file, "r", errors="replace") as f:
            raw = f.read()
        result = parse_email(raw)
        print(json.dumps(result, indent=2))

    elif args.command == "links":
        raw = sys.stdin.read()
        links = extract_verification_links(raw)
        print(json.dumps(links, indent=2))

    elif args.command == "keys":
        raw = sys.stdin.read()
        keys = extract_api_keys(raw)
        print(json.dumps(keys, indent=2))

    elif args.command == "sales":
        raw = sys.stdin.read()
        result = classify_sales_response(raw)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
