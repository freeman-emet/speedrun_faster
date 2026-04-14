#!/usr/bin/env python3
"""
Email Identity Generator for ODAB Speedrun
=============================================
Generates realistic-looking proxy email local parts from a user ID,
varying the format to avoid pattern-based detection by API providers.

The mapping is deterministic: the same (user_id, domain) always produces
the same local part, so the agent can reconstruct the address across runs.

Formats (selected by hashing user_id):
  0: firstname.lastname.hash     (e.g. sarah.chen.k7x2)
  1: firstlast.hash              (e.g. sarahchen.k7x2)
  2: f.lastname.hash             (e.g. s.chen.k7x2)
  3: firstname.l.hash            (e.g. sarah.c.k7x2)
  4: firstname_lastname_hash     (e.g. sarah_chen_k7x2)
  5: lastname.firstname.hash     (e.g. chen.sarah.k7x2)

The hash suffix ensures uniqueness. Names are drawn from a seed-stable
pool so the same user_id always gets the same name.

Usage (CLI):
    python3 lib/email_identity.py --user-id u-abc123 --domain speedrun.io

Usage (Python):
    from lib.email_identity import generate_email_address, generate_user_id
    user_id = generate_user_id()
    email = generate_email_address(user_id, "speedrun.io")
"""

import argparse
import hashlib
import json
import os
import secrets
import string

_FIRST_NAMES = [
    "alex", "blake", "cameron", "dana", "drew", "eden", "finley", "grey",
    "harper", "indigo", "jordan", "kai", "logan", "morgan", "nash", "olive",
    "parker", "quinn", "reese", "sage", "taylor", "uri", "val", "wren",
    "avery", "brooke", "casey", "devon", "ellis", "francis", "glen", "hayden",
    "iris", "jesse", "kendall", "lee", "mason", "noel", "orion", "peyton",
    "riley", "sam", "tatum", "vivian", "west", "yael", "zara", "miles",
    "aria", "felix", "clara", "leon", "maya", "oscar", "lena", "hugo",
    "nina", "ravi", "suki", "tomas", "vera", "wolf", "yuki", "zane",
]

_LAST_NAMES = [
    "adams", "baker", "chen", "diaz", "ernst", "foster", "garcia", "hayes",
    "ito", "james", "kim", "liu", "moore", "nakamura", "ortiz", "park",
    "quinn", "reed", "silva", "tran", "ueda", "vega", "wu", "xu",
    "young", "zhang", "bell", "cole", "dean", "evans", "ford", "grant",
    "hill", "irwin", "jones", "kent", "lane", "marsh", "neal", "owen",
    "price", "ross", "stone", "troy", "vale", "ward", "west", "york",
    "allen", "burke", "cross", "dale", "ellis", "frost", "glenn", "hart",
    "klein", "lowe", "miles", "north", "page", "roth", "shaw", "wolf",
]


def _stable_hash(value, mod):
    """Deterministic hash to an integer in [0, mod)."""
    h = hashlib.sha256(value.encode()).hexdigest()
    return int(h, 16) % mod


def _short_hash(user_id, length=4):
    """Short alphanumeric hash suffix for uniqueness."""
    h = hashlib.sha256(f"suffix:{user_id}".encode()).hexdigest()
    charset = string.ascii_lowercase + string.digits
    return "".join(charset[int(h[i * 2:(i + 1) * 2], 16) % len(charset)] for i in range(length))


def _pick_name(user_id):
    """Deterministically pick a first and last name for a user ID."""
    first_idx = _stable_hash(f"first:{user_id}", len(_FIRST_NAMES))
    last_idx = _stable_hash(f"last:{user_id}", len(_LAST_NAMES))
    return _FIRST_NAMES[first_idx], _LAST_NAMES[last_idx]


def generate_local_part(user_id):
    """
    Generate a realistic-looking email local part from a user ID.
    Deterministic: same user_id always yields the same local part.
    """
    first, last = _pick_name(user_id)
    suffix = _short_hash(user_id)
    fmt = _stable_hash(f"format:{user_id}", 6)

    if fmt == 0:
        return f"{first}.{last}.{suffix}"
    elif fmt == 1:
        return f"{first}{last}.{suffix}"
    elif fmt == 2:
        return f"{first[0]}.{last}.{suffix}"
    elif fmt == 3:
        return f"{first}.{last[0]}.{suffix}"
    elif fmt == 4:
        return f"{first}_{last}_{suffix}"
    else:
        return f"{last}.{first}.{suffix}"


def generate_email_address(user_id, domain="speedrun.email"):
    """Generate the full proxy email address for a user ID."""
    local = generate_local_part(user_id)
    return f"{local}@{domain}"


def generate_user_id(prefix="u"):
    """Generate a new random user ID."""
    rand = secrets.token_hex(4)
    return f"{prefix}-{rand}"


def generate_display_name(user_id):
    """Generate a plausible display name for form fields."""
    first, last = _pick_name(user_id)
    return f"{first.capitalize()} {last.capitalize()}"


def generate_username(user_id):
    """Generate a plausible username for signup forms."""
    first, last = _pick_name(user_id)
    suffix = _short_hash(user_id, length=3)
    fmt = _stable_hash(f"uname:{user_id}", 4)

    if fmt == 0:
        return f"{first}{last}{suffix}"
    elif fmt == 1:
        return f"{first}_{last}_{suffix}"
    elif fmt == 2:
        return f"{first[0]}{last}{suffix}"
    else:
        return f"{first}.{last}.{suffix}"


# ---------------------------------------------------------------------------
# Per-provider signup rate limiting
# ---------------------------------------------------------------------------

_RATE_LIMIT_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".signup_rate_limits.json",
)

_DEFAULT_MIN_INTERVAL_SECONDS = 60


def check_rate_limit(provider_slug, min_interval=None):
    """
    Check if enough time has passed since the last signup for this provider.

    Returns (allowed: bool, wait_seconds: int). If not allowed, wait_seconds
    is how many seconds to wait before retrying.
    """
    import time

    if min_interval is None:
        min_interval = _DEFAULT_MIN_INTERVAL_SECONDS

    limits = {}
    if os.path.exists(_RATE_LIMIT_FILE):
        with open(_RATE_LIMIT_FILE) as f:
            limits = json.load(f)

    last_signup = limits.get(provider_slug, 0)
    elapsed = time.time() - last_signup
    if elapsed < min_interval:
        return False, int(min_interval - elapsed)
    return True, 0


def record_signup(provider_slug):
    """Record that a signup was just performed for this provider."""
    import time

    limits = {}
    if os.path.exists(_RATE_LIMIT_FILE):
        with open(_RATE_LIMIT_FILE) as f:
            limits = json.load(f)

    limits[provider_slug] = time.time()

    with open(_RATE_LIMIT_FILE, "w") as f:
        json.dump(limits, f, indent=2)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="ODAB Speedrun Email Identity Generator")
    sub = parser.add_subparsers(dest="command")

    p_gen = sub.add_parser("generate", help="Generate a new user identity")
    p_gen.add_argument("--domain", default="speedrun.email")

    p_addr = sub.add_parser("address", help="Get email address for existing user ID")
    p_addr.add_argument("--user-id", required=True)
    p_addr.add_argument("--domain", default="speedrun.email")

    p_id = sub.add_parser("identity", help="Full identity for a user ID (email, name, username)")
    p_id.add_argument("--user-id", required=True)
    p_id.add_argument("--domain", default="speedrun.email")

    p_rate = sub.add_parser("rate-check", help="Check signup rate limit for a provider")
    p_rate.add_argument("--provider", required=True)
    p_rate.add_argument("--min-interval", type=int, default=60)

    p_record = sub.add_parser("rate-record", help="Record a signup for rate limiting")
    p_record.add_argument("--provider", required=True)

    args = parser.parse_args()

    if args.command == "generate" or args.command is None:
        user_id = generate_user_id()
        domain = getattr(args, "domain", "speedrun.io")
        result = {
            "user_id": user_id,
            "email": generate_email_address(user_id, domain),
            "display_name": generate_display_name(user_id),
            "username": generate_username(user_id),
        }
        print(json.dumps(result, indent=2))

    elif args.command == "address":
        print(generate_email_address(args.user_id, args.domain))

    elif args.command == "identity":
        result = {
            "user_id": args.user_id,
            "email": generate_email_address(args.user_id, args.domain),
            "local_part": generate_local_part(args.user_id),
            "display_name": generate_display_name(args.user_id),
            "username": generate_username(args.user_id),
        }
        print(json.dumps(result, indent=2))

    elif args.command == "rate-check":
        allowed, wait = check_rate_limit(args.provider, args.min_interval)
        print(json.dumps({"allowed": allowed, "wait_seconds": wait}))

    elif args.command == "rate-record":
        record_signup(args.provider)
        print(json.dumps({"recorded": True}))


if __name__ == "__main__":
    main()
