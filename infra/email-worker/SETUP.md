# Cloudflare Email Worker Setup

This worker receives all inbound email for the catch-all domain, stores raw
messages in R2, and exposes an HTTP API for the agent to read them.

## Prerequisites

- Cloudflare account (free tier works)
- A domain managed by Cloudflare DNS (e.g. `speedrun.email`)
- `wrangler` CLI installed: `npm install -g wrangler`

## Steps

### 1. Create R2 Bucket

```bash
wrangler r2 bucket create speedrun-emails
```

### 2. Create KV Namespace

```bash
wrangler kv namespace create EMAIL_INDEX
```

Copy the output `id` into `wrangler.toml` replacing `REPLACE_WITH_KV_NAMESPACE_ID`.

### 3. Set API Secret

```bash
wrangler secret put API_SECRET
# Enter a strong random string -- this goes in .env as EMAIL_API_SECRET
```

### 4. Deploy the Worker

```bash
cd infra/email-worker
npm install
wrangler deploy
```

### 5. Configure Email Routing

In the Cloudflare dashboard for your domain:

1. Go to **Email > Email Routing > Routes**
2. Enable **Catch-all** and set action to **Send to Worker**
3. Select `speedrun-email-worker`

This means `anything@speedrun.email` routes to the worker.

### 6. Configure DNS for Email Authentication (SPF / DKIM / DMARC)

These records prevent your proxy emails from landing in spam and ensure
API providers trust your domain as a legitimate sender.

**SPF** -- tells receivers which servers may send for your domain:

```
TXT  @  "v=spf1 include:_spf.mx.cloudflare.net include:amazonses.com ~all"
```

Adjust the `include:` directives based on your outbound provider:
- AWS SES: `include:amazonses.com`
- Resend: `include:resend.com`
- Mailgun: `include:mailgun.org`
- Postmark: `include:spf.mtasv.net`

**DKIM** -- cryptographic signature proving the sender:

Each outbound provider gives you a CNAME or TXT record to add. For example,
AWS SES will provide three CNAME records like:

```
CNAME  abc123._domainkey  abc123.dkim.amazonses.com
CNAME  def456._domainkey  def456.dkim.amazonses.com
CNAME  ghi789._domainkey  ghi789.dkim.amazonses.com
```

Follow your provider's verification flow to get your specific values.

**DMARC** -- policy for handling authentication failures:

```
TXT  _dmarc  "v=DMARC1; p=quarantine; rua=mailto:dmarc-reports@speedrun.email; pct=100"
```

Start with `p=none` while testing, then tighten to `p=quarantine` or
`p=reject` once delivery is confirmed.

### 7. Anti-Detection Measures

The `lib/email_identity.py` module generates realistic-looking email
local parts (e.g. `sarah.chen.k7x2@speedrun.io` instead of
`u-abc123@speedrun.io`) to avoid pattern-based blocking by API providers.

Additional recommendations:
- Use 2-3 domains (e.g. `speedrun.email`, `odab-data.com`) and rotate
- Avoid signing up for the same provider more than once per minute
  (enforced by `email_identity.py rate-check`)
- Monitor bounce rates per domain via DMARC aggregate reports

### 7. Outbound Email (SMTP)

The Cloudflare worker handles *inbound* only. For outbound (sending replies,
responding to sales emails), use one of:

- **Cloudflare Email Workers (send)**: Available via `message.forward()` or
  Workers-for-Platforms send API (limited).
- **AWS SES**: Highly recommended for outbound. Set up a verified domain identity
  and use SMTP credentials in `.env`.
- **Resend**: Simple API, good free tier (100 emails/day).
- **Mailgun / Postmark**: Alternatives with SMTP + API access.

Set `EMAIL_SMTP_HOST`, `EMAIL_SMTP_USER`, `EMAIL_SMTP_PASS` in `.env` for
whichever provider you choose.

## API Reference

All endpoints require `Authorization: Bearer <API_SECRET>` header.

### List Emails

```
GET /api/emails?userId=<local-part>&since=<ISO-datetime>&limit=50
```

### Read Email (raw .eml + metadata)

```
GET /api/emails/<id>?userId=<local-part>
```

### Delete Email

```
DELETE /api/emails/<id>?userId=<local-part>
```

## Architecture

```
Inbound mail → Cloudflare Email Routing (catch-all)
             → Email Worker
             → Store raw .eml in R2 (emails/{userId}/{date}/{uuid}.eml)
             → Index metadata in KV (user:{userId}:{uuid})

Agent        → HTTP API (authenticated)
             → List/Read/Delete emails by userId
```
