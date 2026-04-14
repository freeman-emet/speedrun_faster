#!/usr/bin/env python3
"""
Browser Signup/Login Helper for ODAB Speedrun
===============================================
Automates signup and login forms on JavaScript SPAs using Patchright (stealth Playwright fork),
including modal dialogs, Cloudflare Turnstile solving, and Angular/React SPA compatibility.

Supports two modes:
  - signup (default): find and fill a registration form
  - login: find and fill a login form

If the given URL has no form, automatically retries on the site root URL.

Usage (CLI):
    python3 lib/browser_signup.py \
        --url https://example.com/signup \
        --fields '{"email":"user@example.com","password":"secret","username":"user1"}' \
        [--mode signup|login] \
        [--screenshot-dir /path/to/dir] \
        [--timeout 30000]

Usage (Python import):
    from lib.browser_signup import signup
    result = signup("https://example.com/signup", {"email": "...", "password": "..."})

Returns JSON on stdout:
    {"success": true, "page_url": "...", "cookies": [...], "screenshots": [...]}
"""

import argparse
import json
import os
import subprocess
import sys
import time
from urllib.parse import urlparse


def _ensure_patchright():
    """Install patchright + chromium if not already present."""
    try:
        from patchright.sync_api import sync_playwright  # noqa: F401
        return True
    except ImportError:
        pass

    print("Installing patchright (stealth Playwright fork)...", file=sys.stderr)
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "--break-system-packages", "patchright"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    print("Installing chromium browser...", file=sys.stderr)
    subprocess.check_call(
        [sys.executable, "-m", "patchright", "install", "chromium"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True


_MODAL_SELECTORS = [
    "[role='dialog']",
    "[aria-modal='true']",
    ".modal:visible",
    ".modal-dialog:visible",
    ".modal-content:visible",
    "[class*='modal']:visible:not(body):not(html)",
    "[class*='Modal']:visible:not(body):not(html)",
    "[class*='overlay']:visible:not(body):not(html)",
    "[class*='Overlay']:visible:not(body):not(html)",
    "[class*='popup']:visible:not(body):not(html)",
    "[class*='Popup']:visible:not(body):not(html)",
    "dialog[open]",
]

_FIELD_HEURISTICS = {
    "email": {
        "selectors": [
            "input[type='email']",
            "input[name*='email' i]",
            "input[id*='email' i]",
            "input[placeholder*='email' i]",
            "input[autocomplete='email']",
        ],
    },
    "password": {
        "selectors": [
            "input[type='password']",
            "input[name*='password' i]",
            "input[id*='password' i]",
            "input[placeholder*='password' i]",
            "input[autocomplete='new-password']",
            "input[autocomplete='current-password']",
        ],
    },
    "username": {
        "selectors": [
            "input[name*='username' i]",
            "input[id*='username' i]",
            "input[placeholder*='username' i]",
            "input[name*='user_name' i]",
            "input[name*='userName' i]",
            "input[autocomplete='username']",
        ],
    },
    "first_name": {
        "selectors": [
            "input[name*='first' i][name*='name' i]",
            "input[id*='first' i][id*='name' i]",
            "input[placeholder*='first name' i]",
            "input[autocomplete='given-name']",
        ],
    },
    "last_name": {
        "selectors": [
            "input[name*='last' i][name*='name' i]",
            "input[id*='last' i][id*='name' i]",
            "input[placeholder*='last name' i]",
            "input[autocomplete='family-name']",
        ],
    },
    "confirm_password": {
        "selectors": [
            "input[name*='confirm' i][name*='password' i]",
            "input[name*='password' i][name*='confirm' i]",
            "input[id*='confirm' i]",
            "input[placeholder*='confirm' i]",
            "input[name*='password2' i]",
            "input[name*='re_password' i]",
            "input[name*='repassword' i]",
        ],
    },
}

_SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Sign Up')",
    "button:has-text('Sign up')",
    "button:has-text('Register')",
    "button:has-text('Create Account')",
    "button:has-text('Create account')",
    "button:has-text('Get Started')",
    "button:has-text('Submit')",
    "button:has-text('Join')",
    "a:has-text('Sign Up')",
    "a:has-text('Register')",
]

_LOGIN_SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Log in')",
    "button:has-text('Login')",
    "button:has-text('Sign in')",
    "button:has-text('Sign In')",
    "button:has-text('Submit')",
    "a:has-text('Log in')",
    "a:has-text('Login')",
    "a:has-text('Sign in')",
]

_SIGNUP_LINK_SELECTORS = [
    "a:has-text('Sign Up')",
    "a:has-text('Sign up')",
    "a:has-text('Sign-up')",
    "a:has-text('Register')",
    "a:has-text('Create Account')",
    "a:has-text('Create account')",
    "a:has-text('Get Started')",
    "button:has-text('Sign Up')",
    "button:has-text('Sign up')",
    "button:has-text('Sign-up')",
    "button:has-text('Register')",
    "button:has-text('Create Account')",
    "button:has-text('Get Started')",
]

_LOGIN_LINK_SELECTORS = [
    "a:has-text('Log in')",
    "a:has-text('Login')",
    "a:has-text('Sign in')",
    "a:has-text('Sign In')",
    "button:has-text('Log in')",
    "button:has-text('Login')",
    "button:has-text('Sign in')",
    "button:has-text('Sign In')",
]


def _get_root_url(url):
    """Extract the root URL (scheme + netloc) from a full URL."""
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def detect_modal(page):
    """
    Check for a visible modal/dialog overlay on the page.
    Returns the modal Locator if found, otherwise None.
    """
    for selector in _MODAL_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.is_visible(timeout=500):
                return loc
        except Exception:
            continue
    return None


def solve_turnstile(page, timeout=15000):
    """
    Detect and solve a Cloudflare Turnstile challenge on the page.

    Patchright's stealth patches make the browser appear non-automated,
    so clicking the Turnstile checkbox typically succeeds without further
    intervention.

    Returns the turnstile token string if solved, or None if no Turnstile found.
    """
    turnstile_selectors = [
        "iframe[src*='challenges.cloudflare.com']",
        "iframe[src*='turnstile']",
    ]

    turnstile_frame = None
    for sel in turnstile_selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=2000):
                turnstile_frame = loc
                break
        except Exception:
            continue

    if not turnstile_frame:
        return None

    try:
        frame = turnstile_frame.content_frame()
        if not frame:
            return None

        checkbox = frame.locator("input[type='checkbox']").first
        if checkbox.is_visible(timeout=3000):
            checkbox.click()

        start = time.time()
        while (time.time() - start) * 1000 < timeout:
            token_input = page.locator(
                "input[name='cf-turnstile-response'], "
                "textarea[name='cf-turnstile-response']"
            ).first
            try:
                val = token_input.input_value(timeout=1000)
                if val and len(val) > 10:
                    return val
            except Exception:
                pass
            page.wait_for_timeout(500)

        try:
            token = page.evaluate(
                "() => window.turnstile?.getResponse?.() || "
                "document.querySelector('[name=\"cf-turnstile-response\"]')?.value || null"
            )
            if token and len(token) > 10:
                return token
        except Exception:
            pass

    except Exception:
        pass

    return None


def _wait_for_cloudflare(page, screenshot_dir=None):
    """
    Handle Cloudflare interstitial ("Just a moment..." / "Checking your browser")
    challenge pages. Waits for auto-resolve, then falls back to Turnstile solving.

    Returns a list of note strings describing what happened.
    """
    notes = []

    cf_indicators = [
        "Just a moment",
        "Checking your browser",
        "Verify you are human",
        "cf-challenge",
        "challenge-platform",
    ]

    try:
        body_text = page.locator("body").inner_text(timeout=2000)
    except Exception:
        return notes

    is_challenge = any(indicator.lower() in body_text.lower() for indicator in cf_indicators)

    if not is_challenge:
        try:
            html = page.content()
            is_challenge = "challenge-platform" in html or "cf-challenge" in html
        except Exception:
            pass

    if not is_challenge:
        return notes

    notes.append("Cloudflare challenge page detected, waiting for auto-resolve...")

    for wait_step in range(6):
        page.wait_for_timeout(2500)
        try:
            body_text = page.locator("body").inner_text(timeout=2000)
            still_challenge = any(
                ind.lower() in body_text.lower() for ind in cf_indicators
            )
            if not still_challenge:
                notes.append(f"Cloudflare challenge auto-resolved after ~{(wait_step + 1) * 2.5:.0f}s")
                return notes
        except Exception:
            pass

    notes.append("Auto-resolve timed out, attempting Turnstile solve...")
    token = solve_turnstile(page)
    if token:
        notes.append(f"Turnstile solved (token: {token[:20]}...)")
        page.wait_for_timeout(3000)
    else:
        notes.append("No Turnstile widget found after interstitial timeout")
        if screenshot_dir:
            _take_screenshot(page, screenshot_dir, "cloudflare_stuck")

    return notes


def _fill_angular_safe(locator, value):
    """
    Fill an input in a way compatible with Angular/React/Vue two-way binding.

    Standard fill() sets the DOM value directly, which bypasses framework
    event listeners. This uses click + clear + type() to dispatch real
    keystroke events, then fires input/change events as a safety net.
    """
    locator.click()
    locator.press("Control+a")
    locator.press("Backspace")
    locator.type(value, delay=20)

    try:
        locator.dispatch_event("input")
        locator.dispatch_event("change")
    except Exception:
        pass


def _find_input(context, field_name):
    """
    Find an input element matching the field name using heuristics.
    `context` is either a Page or a Locator (modal).
    """
    heuristics = _FIELD_HEURISTICS.get(field_name)
    if heuristics:
        for sel in heuristics["selectors"]:
            try:
                loc = context.locator(sel).first
                if loc.is_visible(timeout=500):
                    return loc
            except Exception:
                continue

    try:
        loc = context.locator(f"label:has-text('{field_name}') + input").first
        if loc.is_visible(timeout=500):
            return loc
    except Exception:
        pass

    try:
        loc = context.get_by_label(field_name, exact=False).first
        if loc.is_visible(timeout=500):
            return loc
    except Exception:
        pass

    try:
        loc = context.get_by_placeholder(field_name, exact=False).first
        if loc.is_visible(timeout=500):
            return loc
    except Exception:
        pass

    return None


def fill_form(context, fields):
    """
    Fill form inputs within a context (page or modal locator).
    Uses Angular/React-safe typing by default.
    Returns dict of {field_name: "filled" | "not_found"}.
    """
    results = {}
    for field_name, value in fields.items():
        inp = _find_input(context, field_name)
        if inp:
            try:
                _fill_angular_safe(inp, value)
                results[field_name] = "filled"
            except Exception as e:
                results[field_name] = f"error: {e}"
        else:
            results[field_name] = "not_found"
    return results


def _try_check_agreements(context):
    """Check any terms/agreement checkboxes."""
    agreement_selectors = [
        "input[type='checkbox'][name*='agree' i]",
        "input[type='checkbox'][name*='terms' i]",
        "input[type='checkbox'][name*='tos' i]",
        "input[type='checkbox'][name*='accept' i]",
        "input[type='checkbox'][id*='agree' i]",
        "input[type='checkbox'][id*='terms' i]",
        "input[type='checkbox'][id*='tos' i]",
    ]
    for sel in agreement_selectors:
        try:
            cb = context.locator(sel).first
            if cb.is_visible(timeout=500) and not cb.is_checked():
                cb.check()
        except Exception:
            continue


def _find_submit(context, mode="signup"):
    """Find a submit button in the context."""
    selectors = _LOGIN_SUBMIT_SELECTORS if mode == "login" else _SUBMIT_SELECTORS
    for sel in selectors:
        try:
            btn = context.locator(sel).first
            if btn.is_visible(timeout=500) and btn.is_enabled():
                return btn
        except Exception:
            continue
    return None


def _try_open_signup(page):
    """
    If the page doesn't have a visible signup form, try clicking a signup link/button
    that might open a modal or navigate to the form.
    """
    for sel in _SIGNUP_LINK_SELECTORS:
        try:
            link = page.locator(sel).first
            if link.is_visible(timeout=1000):
                link.click()
                page.wait_for_timeout(2000)
                return True
        except Exception:
            continue
    return False


def _try_open_login(page):
    """
    Try clicking a login link/button to open a login modal or navigate to the login form.
    """
    for sel in _LOGIN_LINK_SELECTORS:
        try:
            link = page.locator(sel).first
            if link.is_visible(timeout=1000):
                link.click()
                page.wait_for_timeout(2000)
                return True
        except Exception:
            continue
    return False


def _take_screenshot(page, screenshot_dir, name):
    """Save a screenshot and return the path, or None on failure."""
    if not screenshot_dir:
        return None
    os.makedirs(screenshot_dir, exist_ok=True)
    path = os.path.join(screenshot_dir, f"{name}.png")
    try:
        page.screenshot(path=path, full_page=True)
        return path
    except Exception:
        return None


def _run_form_flow(page, ctx, url, fields, screenshot_dir, timeout, mode, result, prefix=""):
    """
    Core form flow: navigate to URL, find form (or click signup/login link), fill, submit.
    Mutates `result` dict in place. Returns True if at least one field was filled.
    """
    page.goto(url, wait_until="networkidle", timeout=timeout)
    page.wait_for_timeout(2000)

    cf_notes = _wait_for_cloudflare(page, screenshot_dir)
    result["notes"].extend(cf_notes)

    ss = _take_screenshot(page, screenshot_dir, f"{prefix}01_initial")
    if ss:
        result["screenshots"].append(ss)

    turnstile_token = solve_turnstile(page)
    if turnstile_token:
        result["notes"].append(f"Pre-form Turnstile solved (token: {turnstile_token[:20]}...)")

    modal = detect_modal(page)
    form_context = modal if modal else page

    has_email = _find_input(form_context, "email")
    has_password = _find_input(form_context, "password")
    has_username = _find_input(form_context, "username")

    if not has_password and not has_email and not has_username:
        if mode == "login":
            result["notes"].append(f"{prefix}No form found, looking for login link...")
            clicked = _try_open_login(page)
        else:
            result["notes"].append(f"{prefix}No form found, looking for signup link...")
            clicked = _try_open_signup(page)

        if clicked:
            result["notes"].append(f"{prefix}Clicked {'login' if mode == 'login' else 'signup'} link/button")
            page.wait_for_timeout(2000)

            cf_notes = _wait_for_cloudflare(page, screenshot_dir)
            result["notes"].extend(cf_notes)

            modal = detect_modal(page)
            form_context = modal if modal else page

            ss = _take_screenshot(page, screenshot_dir, f"{prefix}02_after_link_click")
            if ss:
                result["screenshots"].append(ss)

    fill_results = fill_form(form_context, fields)
    result["fill_results"] = fill_results

    filled_count = sum(1 for v in fill_results.values() if v == "filled")
    if filled_count == 0:
        result["notes"].append(f"{prefix}Could not find any matching form fields")
        ss = _take_screenshot(page, screenshot_dir, f"{prefix}03_no_fields_found")
        if ss:
            result["screenshots"].append(ss)
        return False

    result["notes"].append(f"{prefix}Filled {filled_count}/{len(fields)} fields")

    if mode == "signup":
        _try_check_agreements(form_context)

    ss = _take_screenshot(page, screenshot_dir, f"{prefix}03_form_filled")
    if ss:
        result["screenshots"].append(ss)

    turnstile_token = solve_turnstile(page)
    if turnstile_token:
        result["notes"].append(f"Post-fill Turnstile solved (token: {turnstile_token[:20]}...)")

    submit_btn = _find_submit(form_context, mode=mode)
    if submit_btn:
        submit_btn.click()
        result["notes"].append(f"{prefix}Clicked submit button")
    else:
        for field_name in reversed(list(fields.keys())):
            inp = _find_input(form_context, field_name)
            if inp:
                inp.press("Enter")
                result["notes"].append(f"{prefix}Pressed Enter to submit (no submit button found)")
                break

    page.wait_for_timeout(5000)
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass

    cf_notes = _wait_for_cloudflare(page, screenshot_dir)
    result["notes"].extend(cf_notes)

    ss = _take_screenshot(page, screenshot_dir, f"{prefix}04_after_submit")
    if ss:
        result["screenshots"].append(ss)

    result["page_url"] = page.url
    result["cookies"] = ctx.cookies()
    result["success"] = True
    result["notes"].append(f"{prefix}Final URL: {page.url}")
    return True


def signup(url, fields, screenshot_dir=None, timeout=30000, headless=True, mode="signup"):
    """
    Navigate to a URL, find a signup or login form (including in modals), fill fields, and submit.
    If no form is found on the given URL, automatically retries on the site root URL.

    Uses Patchright (stealth Playwright) to avoid bot detection and handles Cloudflare
    Turnstile challenges automatically.

    Args:
        url: The page URL.
        fields: Dict of {field_name: value} -- e.g. {"email": "...", "password": "..."}.
        screenshot_dir: Optional directory to save before/after screenshots.
        timeout: Navigation timeout in milliseconds.
        headless: Run browser headlessly (default True).
        mode: "signup" (default) or "login".

    Returns:
        dict with keys: success, page_url, cookies, screenshots, fill_results, notes
    """
    _ensure_patchright()
    from patchright.sync_api import sync_playwright

    result = {
        "success": False,
        "page_url": "",
        "cookies": [],
        "screenshots": [],
        "fill_results": {},
        "notes": [],
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        page = ctx.new_page()

        try:
            filled = _run_form_flow(page, ctx, url, fields, screenshot_dir, timeout, mode, result)

            if not filled:
                root_url = _get_root_url(url)
                if root_url.rstrip("/") != url.rstrip("/"):
                    result["notes"].append(f"Retrying on site root: {root_url}")
                    result["fill_results"] = {}
                    filled = _run_form_flow(
                        page, ctx, root_url, fields, screenshot_dir, timeout, mode, result,
                        prefix="root_",
                    )

        except Exception as e:
            result["notes"].append(f"Error: {e}")
            _take_screenshot(page, screenshot_dir, "error")

        finally:
            browser.close()

    return result


def main():
    parser = argparse.ArgumentParser(
        description="Automate signup/login forms on JavaScript SPAs using Patchright (stealth Playwright)"
    )
    parser.add_argument("--url", required=True, help="Page URL")
    parser.add_argument(
        "--fields",
        required=True,
        help='JSON dict of field_name:value pairs, e.g. \'{"email":"a@b.com","password":"x"}\'',
    )
    parser.add_argument(
        "--mode",
        choices=["signup", "login"],
        default="signup",
        help="Mode: 'signup' (default) or 'login'",
    )
    parser.add_argument("--screenshot-dir", default=None, help="Directory for debug screenshots")
    parser.add_argument("--timeout", type=int, default=30000, help="Navigation timeout in ms")
    parser.add_argument("--no-headless", action="store_true", help="Run browser visibly")

    args = parser.parse_args()

    try:
        fields = json.loads(args.fields)
    except json.JSONDecodeError as e:
        print(json.dumps({"success": False, "error": f"Invalid --fields JSON: {e}"}))
        sys.exit(1)

    result = signup(
        url=args.url,
        fields=fields,
        screenshot_dir=args.screenshot_dir,
        timeout=args.timeout,
        headless=not args.no_headless,
        mode=args.mode,
    )

    print(json.dumps(result, indent=2, default=str))
    sys.exit(0 if result["success"] else 1)


if __name__ == "__main__":
    main()
