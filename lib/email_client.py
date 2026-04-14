#!/usr/bin/env python3
"""
Email Client for ODAB Speedrun
================================
Provides send, receive, poll, and verification-link extraction for the
catch-all proxy email domain.

Inbound email is read via the Cloudflare Email Worker HTTP API.
Outbound email is sent via SMTP (any provider: SES, Resend, Mailgun, etc.).

Usage (CLI):
    # List recent emails for a user
    python3 lib/email_client.py list --user-id agent-u7k2x

    # Poll until an email from a specific sender arrives
    python3 lib/email_client.py poll --user-id agent-u7k2x --from-filter noreply@alphavantage.co --timeout 300

    # Read a specific email by ID
    python3 lib/email_client.py read --user-id agent-u7k2x --email-id <uuid>

    # Send an email
    python3 lib/email_client.py send --user-id agent-u7k2x --to sales@vendor.com --subject "Demo request" --body "..."

    # Extract verification links from recent emails
    python3 lib/email_client.py verify-links --user-id agent-u7k2x

Usage (Python import):
    from lib.email_client import EmailClient
    client = EmailClient()
    emails = client.list_emails("agent-u7k2x")
    client.send_email("agent-u7k2x", "to@example.com", "Subject", "Body text")
"""

import argparse
import json
import os
import smtplib
import subprocess
import sys
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


def _ensure_requests():
    try:
        import requests  # noqa: F401
        return
    except ImportError:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--break-system-packages", "requests"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


_ensure_requests()
import requests  # noqa: E402


class EmailClient:
    """Client for the ODAB Speedrun catch-all email system."""

    def __init__(
        self,
        worker_url=None,
        api_secret=None,
        email_domain=None,
        smtp_host=None,
        smtp_port=None,
        smtp_user=None,
        smtp_pass=None,
    ):
        self.worker_url = (worker_url or os.environ.get("EMAIL_WORKER_URL", "")).rstrip("/")
        self.api_secret = api_secret or os.environ.get("EMAIL_API_SECRET", "")
        self.email_domain = email_domain or os.environ.get("EMAIL_DOMAIN", "speedrun.email")
        self.smtp_host = smtp_host or os.environ.get("EMAIL_SMTP_HOST", "")
        self.smtp_port = int(smtp_port or os.environ.get("EMAIL_SMTP_PORT", "587"))
        self.smtp_user = smtp_user or os.environ.get("EMAIL_SMTP_USER", "")
        self.smtp_pass = smtp_pass or os.environ.get("EMAIL_SMTP_PASS", "")

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.api_secret}",
            "Content-Type": "application/json",
        }

    def _user_email(self, user_id):
        return f"{user_id}@{self.email_domain}"

    # ---- Inbound (read) ----

    def list_emails(self, user_id, since=None, limit=50):
        """List email metadata for a user from the Worker API."""
        params = {"userId": user_id, "limit": str(limit)}
        if since:
            params["since"] = since

        resp = requests.get(
            f"{self.worker_url}/api/emails",
            headers=self._headers(),
            params=params,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json().get("emails", [])

    def read_email(self, user_id, email_id):
        """Fetch full email content (metadata + raw body) by ID."""
        resp = requests.get(
            f"{self.worker_url}/api/emails/{email_id}",
            headers=self._headers(),
            params={"userId": user_id},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def delete_email(self, user_id, email_id):
        """Delete an email by ID."""
        resp = requests.delete(
            f"{self.worker_url}/api/emails/{email_id}",
            headers=self._headers(),
            params={"userId": user_id},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()

    def poll_inbox(self, user_id, from_filter=None, subject_filter=None,
                   timeout=300, interval=10, since=None):
        """
        Poll inbox until an email matching filters arrives, or timeout.

        Returns the matching email metadata dict, or None on timeout.
        """
        start = time.time()
        poll_since = since or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        while time.time() - start < timeout:
            emails = self.list_emails(user_id, since=poll_since)
            for email in emails:
                if from_filter and from_filter.lower() not in email.get("from", "").lower():
                    continue
                if subject_filter and subject_filter.lower() not in email.get("subject", "").lower():
                    continue
                return email
            time.sleep(interval)

        return None

    # ---- Outbound (send) ----

    def send_email(self, user_id, to_addr, subject, body, html_body=None):
        """
        Send an email from {user_id}@{domain} via SMTP.

        Returns True on success, raises on failure.
        """
        from_addr = self._user_email(user_id)

        msg = MIMEMultipart("alternative")
        msg["From"] = from_addr
        msg["To"] = to_addr
        msg["Subject"] = subject

        msg.attach(MIMEText(body, "plain"))
        if html_body:
            msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(self.smtp_user, self.smtp_pass)
            server.sendmail(from_addr, [to_addr], msg.as_string())

        return True

    def reply_to(self, user_id, email_id, body, html_body=None):
        """
        Reply to an existing email. Reads the original to get From/Subject,
        then sends a reply with proper In-Reply-To header.
        """
        original = self.read_email(user_id, email_id)
        meta = original.get("meta", {})

        reply_to_addr = meta.get("from", "")
        subject = meta.get("subject", "")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"

        from_addr = self._user_email(user_id)

        msg = MIMEMultipart("alternative")
        msg["From"] = from_addr
        msg["To"] = reply_to_addr
        msg["Subject"] = subject
        msg["In-Reply-To"] = email_id
        msg["References"] = email_id

        msg.attach(MIMEText(body, "plain"))
        if html_body:
            msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(self.smtp_user, self.smtp_pass)
            server.sendmail(from_addr, [reply_to_addr], msg.as_string())

        return True

    # ---- Convenience: extract verification links ----

    def get_verification_links(self, user_id, since=None):
        """
        Scan recent emails for verification/confirmation links.
        Returns list of {"email_id": ..., "from": ..., "subject": ..., "links": [...]}.
        """
        from lib.email_parser import extract_verification_links

        emails = self.list_emails(user_id, since=since)
        results = []
        for email_meta in emails:
            full = self.read_email(user_id, email_meta["id"])
            raw_body = full.get("body", "")
            links = extract_verification_links(raw_body)
            if links:
                results.append({
                    "email_id": email_meta["id"],
                    "from": email_meta.get("from", ""),
                    "subject": email_meta.get("subject", ""),
                    "links": links,
                })
        return results

    def get_api_keys(self, user_id, since=None):
        """
        Scan recent emails for API keys delivered inline.
        Returns list of {"email_id": ..., "from": ..., "subject": ..., "keys": [...]}.
        """
        from lib.email_parser import extract_api_keys

        emails = self.list_emails(user_id, since=since)
        results = []
        for email_meta in emails:
            full = self.read_email(user_id, email_meta["id"])
            raw_body = full.get("body", "")
            keys = extract_api_keys(raw_body)
            if keys:
                results.append({
                    "email_id": email_meta["id"],
                    "from": email_meta.get("from", ""),
                    "subject": email_meta.get("subject", ""),
                    "keys": keys,
                })
        return results


def main():
    parser = argparse.ArgumentParser(description="ODAB Speedrun Email Client")
    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="List emails for a user")
    p_list.add_argument("--user-id", required=True)
    p_list.add_argument("--since", default=None)
    p_list.add_argument("--limit", type=int, default=50)

    # read
    p_read = sub.add_parser("read", help="Read a specific email")
    p_read.add_argument("--user-id", required=True)
    p_read.add_argument("--email-id", required=True)

    # poll
    p_poll = sub.add_parser("poll", help="Poll inbox until a matching email arrives")
    p_poll.add_argument("--user-id", required=True)
    p_poll.add_argument("--from-filter", default=None)
    p_poll.add_argument("--subject-filter", default=None)
    p_poll.add_argument("--timeout", type=int, default=300)
    p_poll.add_argument("--interval", type=int, default=10)

    # send
    p_send = sub.add_parser("send", help="Send an email")
    p_send.add_argument("--user-id", required=True)
    p_send.add_argument("--to", required=True)
    p_send.add_argument("--subject", required=True)
    p_send.add_argument("--body", required=True)

    # reply
    p_reply = sub.add_parser("reply", help="Reply to an email")
    p_reply.add_argument("--user-id", required=True)
    p_reply.add_argument("--email-id", required=True)
    p_reply.add_argument("--body", required=True)

    # verify-links
    p_vlinks = sub.add_parser("verify-links", help="Extract verification links from recent emails")
    p_vlinks.add_argument("--user-id", required=True)
    p_vlinks.add_argument("--since", default=None)

    # api-keys
    p_akeys = sub.add_parser("api-keys", help="Extract API keys from recent emails")
    p_akeys.add_argument("--user-id", required=True)
    p_akeys.add_argument("--since", default=None)

    args = parser.parse_args()
    client = EmailClient()

    if args.command == "list":
        result = client.list_emails(args.user_id, since=args.since, limit=args.limit)
        print(json.dumps(result, indent=2))

    elif args.command == "read":
        result = client.read_email(args.user_id, args.email_id)
        print(json.dumps(result, indent=2))

    elif args.command == "poll":
        result = client.poll_inbox(
            args.user_id,
            from_filter=args.from_filter,
            subject_filter=args.subject_filter,
            timeout=args.timeout,
            interval=args.interval,
        )
        if result:
            print(json.dumps(result, indent=2))
        else:
            print(json.dumps({"status": "timeout", "message": f"No matching email within {args.timeout}s"}))
            sys.exit(1)

    elif args.command == "send":
        client.send_email(args.user_id, args.to, args.subject, args.body)
        print(json.dumps({"status": "sent"}))

    elif args.command == "reply":
        client.reply_to(args.user_id, args.email_id, args.body)
        print(json.dumps({"status": "replied"}))

    elif args.command == "verify-links":
        result = client.get_verification_links(args.user_id, since=args.since)
        print(json.dumps(result, indent=2))

    elif args.command == "api-keys":
        result = client.get_api_keys(args.user_id, since=args.since)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
