"""Tier 2 executor -- API signup with key retrieval (no payment).

Handles sources that require account creation to obtain an API key:
  - Browser-based signup via lib/browser_signup.py (Patchright)
  - Email verification via lib/email_client.py
  - Key extraction from post-signup pages or welcome emails
  - Validation: one test API call with the retrieved key

Falls back to Tier 0 if the source turns out to be open.
"""

from __future__ import annotations

import json
import os
import sys
import time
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


class Tier2Executor:
    """Signup-based provisioner -- browser automation + email verification."""

    def probe(self, source: Source) -> ProbeResult:
        has_signup = bool(source.signup_url)
        return ProbeResult(
            classified_tier=PlanTier.SIGNUP,
            reason="Signup URL present" if has_signup else "Expected tier indicates signup required",
            requires_browser=True,
            requires_email=True,
        )

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        last_node = emitter.events[-1].node_id if emitter.events else None

        # Phase 1: Recon
        recon = emitter.step(
            "Phase 1: Reconnaissance",
            f"Signup required for {source.name}",
            parent=last_node,
        )

        signup_url = source.signup_url
        if not signup_url:
            emitter.blocker(
                "Phase 1: Reconnaissance",
                "No signup URL provided",
                parent=recon,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=2,
                error="No signup_url in source definition",
            )

        # Check environment for credentials
        email = os.environ.get("SPEEDRUN_EMAIL", "")
        password = os.environ.get("SPEEDRUN_PASSWORD", "")
        username = os.environ.get("SPEEDRUN_USERNAME", "")

        if not email:
            emitter.intervention(
                "Phase 2: Signup",
                "No SPEEDRUN_EMAIL configured -- cannot register",
                parent=recon,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=2,
                error="SPEEDRUN_EMAIL not set. Configure .env before running Tier 2.",
            )

        creds_node = emitter.step(
            "Phase 2: Signup",
            f"Using identity: {email}",
            parent=recon,
        )

        # Phase 2: Browser signup
        signup_node = emitter.step(
            "Phase 2: Signup",
            f"Launching browser signup: {signup_url}",
            parent=creds_node,
        )

        screenshot_dir = emitter.run_dir / "screenshots"
        screenshot_dir.mkdir(parents=True, exist_ok=True)

        fields = {"email": email, "password": password}
        if username:
            fields["username"] = username

        signup_result = self._browser_signup(signup_url, fields, screenshot_dir)

        if signup_result is None:
            emitter.blocker(
                "Phase 2: Signup",
                "Browser signup helper not available (patchright not installed)",
                parent=signup_node,
                next_action="install patchright",
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=2,
                error="Browser automation (patchright) not available",
            )

        if not signup_result.get("success", False):
            error_msg = signup_result.get("error", "Unknown signup failure")
            emitter.blocker(
                "Phase 2: Signup",
                f"Signup failed: {error_msg[:80]}",
                parent=signup_node,
                evidence=Evidence(extra=signup_result),
            )

            # Try login mode if signup fails (account may already exist)
            login_node = emitter.step(
                "Phase 2: Signup",
                "Trying login mode (account may exist)",
                parent=signup_node,
            )
            login_result = self._browser_signup(signup_url, fields, screenshot_dir, mode="login")
            if login_result and login_result.get("success"):
                emitter.success(
                    "Phase 2: Signup",
                    "Login successful -- account already exists",
                    parent=login_node,
                )
            else:
                emitter.failure(
                    "Phase 2: Signup",
                    f"Both signup and login failed",
                    parent=login_node,
                )
                return Outcome(
                    source_id=source.display_id,
                    status=OutcomeStatus.FAILED,
                    tier=2,
                    error=f"Signup failed: {error_msg}",
                )
        else:
            emitter.success(
                "Phase 2: Signup",
                "Account created successfully",
                parent=signup_node,
            )

        # Phase 3: Email verification (if needed)
        user_id = os.environ.get("SPEEDRUN_USER_ID", "")
        if user_id:
            verify_node = emitter.step(
                "Phase 3: Email Verification",
                "Checking inbox for verification emails",
                parent=signup_node,
            )
            verification = self._check_email_verification(user_id, source.display_id)
            if verification:
                emitter.step(
                    "Phase 3: Email Verification",
                    f"Found verification link: {verification[:60]}...",
                    parent=verify_node,
                )
            else:
                emitter.step(
                    "Phase 3: Email Verification",
                    "No verification email found (may not be required)",
                    parent=verify_node,
                )

        # Phase 4: Key extraction
        key_node = emitter.step(
            "Phase 4: Key Retrieval",
            "Attempting to extract API key",
            parent=signup_node,
        )

        api_key = self._extract_key(user_id, source)

        if not api_key:
            emitter.blocker(
                "Phase 4: Key Retrieval",
                "Could not extract API key from emails or signup page",
                parent=key_node,
                next_action="Check inbox manually or wait for approval",
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=2,
                error="API key not found. May need email verification or manual approval.",
                notes="Check SPEEDRUN_EMAIL inbox for API key delivery",
            )

        emitter.success(
            "Phase 4: Key Retrieval",
            f"API key obtained: {api_key[:8]}...{api_key[-4:]}",
            parent=key_node,
        )

        # Phase 5: Validation
        validate_node = emitter.step(
            "Phase 5: Validation",
            "Testing API key with a sample request",
            parent=key_node,
        )

        endpoint = source.endpoint or source.url
        if not endpoint.startswith("http"):
            endpoint = f"https://{endpoint}"

        test_ok = self._test_key(endpoint, api_key, source)

        if test_ok:
            sample_dir = emitter.run_dir / "samples"
            sample_dir.mkdir(parents=True, exist_ok=True)

            emitter.success(
                "Phase 5: Validation",
                f"{source.name}: LIVE -- API key validated",
                parent=validate_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.PROVISIONED,
                tier=2,
                method="Browser signup + key retrieval",
                api_key=api_key,
                notes="API key obtained and validated",
            )
        else:
            emitter.blocker(
                "Phase 5: Validation",
                "API key test call failed",
                parent=validate_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.BLOCKED,
                tier=2,
                method="Browser signup",
                api_key=api_key,
                error="Key obtained but test call failed",
            )

    def _browser_signup(
        self,
        url: str,
        fields: dict,
        screenshot_dir: Path,
        mode: str = "signup",
    ) -> dict | None:
        """Run the browser signup helper from lib/browser_signup.py."""
        signup_script = LIB_DIR / "browser_signup.py"
        if not signup_script.exists():
            return None

        import subprocess
        cmd = [
            sys.executable, str(signup_script),
            "--url", url,
            "--mode", mode,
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
                        return json.loads(line)
                    except json.JSONDecodeError:
                        continue
            return {"success": False, "error": result.stderr[:500] or "No output"}
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Browser signup timed out (120s)"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _check_email_verification(self, user_id: str, source_slug: str) -> str | None:
        """Check for verification links in the inbox."""
        email_script = LIB_DIR / "email_client.py"
        if not email_script.exists():
            return None

        import subprocess
        try:
            result = subprocess.run(
                [sys.executable, str(email_script), "verify-links", "--user-id", user_id],
                capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT),
            )
            if result.stdout.strip():
                for line in result.stdout.strip().split("\n"):
                    if "http" in line.lower():
                        return line.strip()
        except Exception:
            pass
        return None

    def _extract_key(self, user_id: str, source: Source) -> str | None:
        """Try to extract an API key from emails."""
        # Check environment first (cached keys)
        slug_upper = source.display_id.upper().replace("-", "_")
        for suffix in ("_API_KEY", "_TOKEN", "_KEY"):
            env_key = os.environ.get(f"{slug_upper}{suffix}", "")
            if env_key:
                return env_key

        if not user_id:
            return None

        email_script = LIB_DIR / "email_client.py"
        if not email_script.exists():
            return None

        import subprocess
        try:
            result = subprocess.run(
                [sys.executable, str(email_script), "api-keys", "--user-id", user_id],
                capture_output=True, text=True, timeout=30, cwd=str(REPO_ROOT),
            )
            if result.stdout.strip():
                for line in result.stdout.strip().split("\n"):
                    candidate = line.strip()
                    if len(candidate) >= 16 and candidate.isalnum():
                        return candidate
        except Exception:
            pass
        return None

    def _test_key(self, endpoint: str, api_key: str, source: Source) -> bool:
        """Make a test API call with the obtained key."""
        headers = {"Authorization": f"Bearer {api_key}"}
        params = {"api_key": api_key}

        try:
            with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as client:
                # Try query param first (most common for data APIs)
                r = client.get(endpoint, params=params)
                if r.status_code == 200:
                    return True
                # Try header auth
                r = client.get(endpoint, headers=headers)
                if r.status_code == 200:
                    return True
        except Exception:
            pass
        return False
