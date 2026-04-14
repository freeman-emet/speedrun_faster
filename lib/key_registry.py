#!/usr/bin/env python3
"""
API Key Registry for ODAB Speedrun
=====================================
Persistent store linking provisioned API keys to email identities.

Each user ID maps to an email identity and a dict of source slug -> key info.
Stored in keys.json at the repo root.

Usage (CLI):
    python3 lib/key_registry.py list --user-id u-brickroad01
    python3 lib/key_registry.py get --user-id u-brickroad01 --source tiingo
    python3 lib/key_registry.py register --user-id u-brickroad01 --email x@speedrun.email --source tiingo --key abc123 --tier 3
    python3 lib/key_registry.py env --user-id u-brickroad01
    python3 lib/key_registry.py extract --provision-py /path/to/provision.py

Usage (Python):
    from lib.key_registry import KeyRegistry
    reg = KeyRegistry()
    reg.register_key("u-abc", "x@speedrun.email", "xuser", "tiingo", "abc123", tier=3)
    keys = reg.get_keys("u-abc")
    env_vars = reg.load_keys_as_env("u-abc")
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone


_DEFAULT_REGISTRY_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "keys.json",
)


class KeyRegistry:
    def __init__(self, path=None):
        self.path = path or _DEFAULT_REGISTRY_PATH
        self._data = self._load()

    def _load(self):
        if os.path.exists(self.path):
            with open(self.path) as f:
                return json.load(f)
        return {}

    def _save(self):
        with open(self.path, "w") as f:
            json.dump(self._data, f, indent=2, sort_keys=True)

    def register_key(self, user_id, email, username, slug, api_key, tier=None):
        """Register or update an API key for a source under a user identity."""
        if user_id not in self._data:
            self._data[user_id] = {"email": email, "username": username, "keys": {}}

        entry = self._data[user_id]
        entry["email"] = email
        entry["username"] = username
        entry["keys"][slug] = {
            "api_key": api_key,
            "provisioned_at": datetime.now(timezone.utc).isoformat(),
        }
        if tier is not None:
            entry["keys"][slug]["tier"] = tier

        self._save()

    def get_keys(self, user_id):
        """Return all keys for a user, or empty dict."""
        entry = self._data.get(user_id, {})
        return entry.get("keys", {})

    def get_key(self, user_id, slug):
        """Return key info for a specific source, or None."""
        return self.get_keys(user_id).get(slug)

    def get_identity(self, user_id):
        """Return {email, username} for a user, or None."""
        entry = self._data.get(user_id)
        if not entry:
            return None
        return {"email": entry.get("email"), "username": entry.get("username")}

    def load_keys_as_env(self, user_id):
        """
        Return a dict of environment variable names to API key values.
        Format: {SLUG_API_KEY: value} where slug is uppercased with hyphens as underscores.
        e.g. {"ALPHA_VANTAGE_API_KEY": "abc123", "TIINGO_API_KEY": "xyz"}
        """
        keys = self.get_keys(user_id)
        env = {}
        for slug, info in keys.items():
            env_name = slug.upper().replace("-", "_") + "_API_KEY"
            env[env_name] = info["api_key"]
        return env

    def list_users(self):
        """Return list of all user IDs in the registry."""
        return list(self._data.keys())


# ---------------------------------------------------------------------------
# Key extraction from provision.py files
# ---------------------------------------------------------------------------

_KEY_PATTERNS = [
    re.compile(r"""(?:api_?key|token|access_?key|secret_?key|AUTH_?KEY)\s*[=:]\s*['"]([\w\-]{16,128})['"]""", re.IGNORECASE),
    re.compile(r"""["']([A-Fa-f0-9]{32,64})["']"""),
    re.compile(r"""headers\s*.*?['"]([\w\-]{20,128})['"]""", re.IGNORECASE),
    re.compile(r"""["']x-api-key["']\s*:\s*["']([\w\-]{16,128})["']""", re.IGNORECASE),
    re.compile(r"""apikey=([\w\-]{16,128})""", re.IGNORECASE),
]

_FALSE_POSITIVE_PATTERNS = [
    re.compile(r"^https?://"),
    re.compile(r"^application/"),
    re.compile(r"^text/"),
    re.compile(r"^content-type$", re.IGNORECASE),
    re.compile(r"^user-agent$", re.IGNORECASE),
]


def extract_keys_from_provision_py(filepath):
    """
    Scan a provision.py file for embedded API keys.
    Returns list of candidate key strings.
    """
    if not os.path.exists(filepath):
        return []

    with open(filepath) as f:
        content = f.read()

    candidates = set()
    for pattern in _KEY_PATTERNS:
        for match in pattern.finditer(content):
            key = match.group(1) if match.lastindex else match.group(0)
            key = key.strip("'\"")

            if any(fp.search(key) for fp in _FALSE_POSITIVE_PATTERNS):
                continue
            if len(key) < 16:
                continue

            candidates.add(key)

    return list(candidates)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="ODAB Speedrun API Key Registry")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List all keys for a user")
    p_list.add_argument("--user-id", required=True)

    p_get = sub.add_parser("get", help="Get a specific key")
    p_get.add_argument("--user-id", required=True)
    p_get.add_argument("--source", required=True)

    p_reg = sub.add_parser("register", help="Register an API key")
    p_reg.add_argument("--user-id", required=True)
    p_reg.add_argument("--email", required=True)
    p_reg.add_argument("--username", default="")
    p_reg.add_argument("--source", required=True)
    p_reg.add_argument("--key", required=True)
    p_reg.add_argument("--tier", type=int, default=None)

    p_env = sub.add_parser("env", help="Output keys as env vars (KEY=VALUE lines)")
    p_env.add_argument("--user-id", required=True)

    p_extract = sub.add_parser("extract", help="Extract keys from a provision.py file")
    p_extract.add_argument("--provision-py", required=True)

    p_users = sub.add_parser("users", help="List all user IDs")

    args = parser.parse_args()
    reg = KeyRegistry()

    if args.command == "list":
        keys = reg.get_keys(args.user_id)
        identity = reg.get_identity(args.user_id)
        result = {"user_id": args.user_id, "identity": identity, "keys": keys}
        print(json.dumps(result, indent=2))

    elif args.command == "get":
        key = reg.get_key(args.user_id, args.source)
        if key:
            print(json.dumps(key, indent=2))
        else:
            print(json.dumps({"error": f"No key for {args.source}"}))
            sys.exit(1)

    elif args.command == "register":
        reg.register_key(args.user_id, args.email, args.username, args.source, args.key, args.tier)
        print(json.dumps({"registered": True, "source": args.source}))

    elif args.command == "env":
        env_vars = reg.load_keys_as_env(args.user_id)
        for k, v in sorted(env_vars.items()):
            print(f"{k}={v}")

    elif args.command == "extract":
        keys = extract_keys_from_provision_py(args.provision_py)
        print(json.dumps(keys, indent=2))

    elif args.command == "users":
        print(json.dumps(reg.list_users(), indent=2))


if __name__ == "__main__":
    main()
