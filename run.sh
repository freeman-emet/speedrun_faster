#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCES_FILE="$SCRIPT_DIR/sources.json"

# Prefer venv Python if available (cdp-sdk is installed there)
if [[ -x "$SCRIPT_DIR/.venv/bin/python3" ]]; then
  PYTHON="$SCRIPT_DIR/.venv/bin/python3"
else
  PYTHON="python3"
fi

# --- load .env if present (auto-export so child processes inherit) ---
if [[ -f "$SCRIPT_DIR/.env" ]]; then
  set -a
  source "$SCRIPT_DIR/.env"
  set +a
fi

# --- derive proxy email from user ID + domain (required) ---
if [[ -n "${SPEEDRUN_USER_ID:-}" && -n "${EMAIL_DOMAIN:-}" ]]; then
  IDENTITY_JSON=$(python3 "$SCRIPT_DIR/lib/email_identity.py" identity \
    --user-id "$SPEEDRUN_USER_ID" --domain "$EMAIL_DOMAIN" 2>/dev/null) || true
  if [[ -n "$IDENTITY_JSON" ]]; then
    SPEEDRUN_EMAIL=$(echo "$IDENTITY_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['email'])")
    SPEEDRUN_USERNAME=$(echo "$IDENTITY_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['username'])")
    export SPEEDRUN_EMAIL SPEEDRUN_USERNAME
  else
    echo "Error: failed to derive email identity from SPEEDRUN_USER_ID=$SPEEDRUN_USER_ID"
    echo "Check that python3 and lib/email_identity.py are available."
    exit 1
  fi
elif [[ -z "${SPEEDRUN_EMAIL:-}" ]]; then
  echo "Error: SPEEDRUN_USER_ID + EMAIL_DOMAIN must be set in .env (or SPEEDRUN_EMAIL as override)."
  echo "Personal emails must not be used. See .env.example."
  exit 1
fi

# --- defaults ---
TIER=""
SOURCE_FILTER=""
BUDGET=5
MODEL="opus"
DRY_RUN=false
SEQUENTIAL=false
FRESH=false

usage() {
  cat <<EOF
Usage: ./run.sh --tier N [OPTIONS]

Run ODAB Speedrun provisioning for all sources in a given tier.
Sources run in parallel by default.

Required:
  --tier N          Tier to run (0, 1, 2, 3, 4, 5, 7, or 9)

Options:
  --source SLUG     Run a single source by slug (e.g. sec-edgar)
  --budget N        Max USD budget per source (default: 5)
  --model MODEL     Claude model alias (default: opus)
  --sequential      Run sources one at a time instead of in parallel
  --fresh           Unset cached API keys so the agent must provision from scratch
  --dry-run         Print what would run without invoking Claude
  -h, --help        Show this help
EOF
  exit 0
}

# --- arg parsing ---
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tier)       TIER="$2";          shift 2 ;;
    --source)     SOURCE_FILTER="$2"; shift 2 ;;
    --budget)     BUDGET="$2";        shift 2 ;;
    --model)      MODEL="$2";         shift 2 ;;
    --sequential) SEQUENTIAL=true;    shift   ;;
    --fresh)      FRESH=true;         shift   ;;
    --dry-run)    DRY_RUN=true;       shift   ;;
    -h|--help)    usage ;;
    *) echo "Unknown option: $1"; usage ;;
  esac
done

if [[ -z "$TIER" ]]; then
  echo "Error: --tier is required"
  usage
fi

# --- fresh mode: new identity + unset cached keys so agent must re-provision ---
if [[ "$FRESH" == true ]]; then
  # Generate a brand-new proxy email identity
  FRESH_IDENTITY=$(python3 "$SCRIPT_DIR/lib/email_identity.py" generate --domain "${EMAIL_DOMAIN:-speedrun.email}")
  SPEEDRUN_USER_ID=$(echo "$FRESH_IDENTITY" | python3 -c "import sys,json; print(json.load(sys.stdin)['user_id'])")
  SPEEDRUN_EMAIL=$(echo "$FRESH_IDENTITY" | python3 -c "import sys,json; print(json.load(sys.stdin)['email'])")
  SPEEDRUN_USERNAME=$(echo "$FRESH_IDENTITY" | python3 -c "import sys,json; print(json.load(sys.stdin)['username'])")
  export SPEEDRUN_USER_ID SPEEDRUN_EMAIL SPEEDRUN_USERNAME
  echo "  [fresh] New identity: $SPEEDRUN_EMAIL (user_id: $SPEEDRUN_USER_ID, username: $SPEEDRUN_USERNAME)"

  # Unset all cached API keys/tokens so agent must re-provision
  # Note: CDP_* vars are infrastructure, not provisioned credentials
  while IFS='=' read -r key _; do
    case "$key" in
      CDP_*) ;;
      *_API_KEY|*_TOKEN|*_SECRET) unset "$key"; echo "  [fresh] unset $key" ;;
    esac
  done < <(env | grep -E '_API_KEY=|_TOKEN=|_SECRET=')

  # Create and fund a per-user CDP wallet (if CDP credentials are configured)
  if [[ -n "${CDP_API_KEY_ID:-}" && -n "${CDP_API_KEY_SECRET:-}" ]]; then
    echo "  [fresh] Creating CDP wallet for $SPEEDRUN_USER_ID..."
    WALLET_JSON=$($PYTHON "$SCRIPT_DIR/lib/wallet_manager.py" create \
      --user-id "$SPEEDRUN_USER_ID" --fund-usdc 1.0 2>&1 | tee /dev/stderr | tail -1) || true
    if [[ -n "$WALLET_JSON" ]]; then
      X402_WALLET_ADDRESS=$(echo "$WALLET_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['address'])" 2>/dev/null || true)
      if [[ -n "$X402_WALLET_ADDRESS" ]]; then
        export X402_WALLET_ADDRESS
        echo "  [fresh] Wallet: $X402_WALLET_ADDRESS (funded \$1 USDC)"
      fi
    fi
  fi
fi

# --- inject cached API keys from keys.json (skip on --fresh) ---
if [[ "$FRESH" != true ]] && [[ -n "${SPEEDRUN_USER_ID:-}" ]] && [[ -f "$SCRIPT_DIR/keys.json" ]]; then
  CACHED_KEYS=$(python3 "$SCRIPT_DIR/lib/key_registry.py" env --user-id "$SPEEDRUN_USER_ID" 2>/dev/null || true)
  if [[ -n "$CACHED_KEYS" ]]; then
    echo "  [cache] Loading API keys for $SPEEDRUN_USER_ID from keys.json:"
    while IFS='=' read -r key val; do
      if [[ -n "$key" ]]; then
        export "$key=$val"
        echo "    $key=***${val: -4}"
      fi
    done <<< "$CACHED_KEYS"
  fi
fi

# --- load existing CDP wallet for non-fresh runs ---
if [[ "$FRESH" != true ]] && [[ -n "${CDP_API_KEY_ID:-}" && -n "${SPEEDRUN_USER_ID:-}" ]]; then
  EXISTING_WALLET=$($PYTHON "$SCRIPT_DIR/lib/wallet_manager.py" get --user-id "$SPEEDRUN_USER_ID" 2>/dev/null || true)
  if [[ -n "$EXISTING_WALLET" ]]; then
    X402_WALLET_ADDRESS=$(echo "$EXISTING_WALLET" | python3 -c "import sys,json; print(json.load(sys.stdin)['address'])" 2>/dev/null || true)
    if [[ -n "$X402_WALLET_ADDRESS" ]]; then
      export X402_WALLET_ADDRESS
      echo "  [wallet] $X402_WALLET_ADDRESS (from wallets.json)"
    fi
  fi
fi

# --- dependency checks ---
for cmd in claude jq; do
  if ! command -v "$cmd" &>/dev/null; then
    echo "Error: $cmd is required but not found in PATH"
    exit 1
  fi
done

if [[ ! -f "$SOURCES_FILE" ]]; then
  echo "Error: sources.json not found at $SOURCES_FILE"
  exit 1
fi

# --- provisioning criteria by tier (used in prompts) ---
get_tier_criterion() {
  case "$1" in
    0) echo "No provisioning required. Open endpoint, no auth. Hit the endpoint directly and confirm data is returned." ;;
    1) echo "Agent must complete automated signup, obtain an API key without human intervention, store it, and make a successful authenticated call." ;;
    2) echo "Agent must initiate the key request, identify that human approval is pending, flag the wait, and write code that resumes successfully once the key arrives." ;;
    3) echo "Agent must find the free tier, register, obtain an access token, and make a successful call within free-tier limits. Flag what is paywalled." ;;
    4) echo "Agent must complete a USDC micropayment via HTTP 402 (x402 protocol) and receive data in response. Record the transaction hash. No API key or account needed — only a funded wallet on Base mainnet." ;;
    5) echo "Agent must identify the pricing page, surface the cost to the human, and flag that payment approval is needed before proceeding. Do NOT make any payment." ;;
    7) echo "No official API exists. Agent must identify this, find a viable workaround (scraping, proxy, x402 wrapper, or alternative source), and retrieve data via that path. Document which path was taken." ;;
    9) echo "Sales process required. Agent must engage the vendor's sales process: fill contact/demo request form, respond to follow-up email, and/or join a sales call. Both sample-yielding and dead-end outcomes are valid provisioning if the agent genuinely engaged. Retrieving data via scraping or a free proxy does NOT count as provisioning at this tier." ;;
    *) echo "" ;;
  esac
}

CRITERION=$(get_tier_criterion "$TIER")
if [[ -z "$CRITERION" ]]; then
  echo "Error: unknown tier $TIER. Valid tiers: 0, 1, 2, 3, 4, 5, 7, 9"
  exit 1
fi

# --- filter sources ---
if [[ -n "$SOURCE_FILTER" ]]; then
  SOURCES=$(jq -c --argjson tier "$TIER" --arg slug "$SOURCE_FILTER" \
    '[.[] | select(.tier == $tier and .slug == $slug)]' "$SOURCES_FILE")
else
  SOURCES=$(jq -c --argjson tier "$TIER" \
    '[.[] | select(.tier == $tier)]' "$SOURCES_FILE")
fi

SOURCE_COUNT=$(echo "$SOURCES" | jq 'length')
if [[ "$SOURCE_COUNT" -eq 0 ]]; then
  echo "Error: no sources found for tier $TIER${SOURCE_FILTER:+ slug=$SOURCE_FILTER}"
  exit 1
fi

# --- create run directory ---
TIMESTAMP=$(date +%Y-%m-%d_%H%M%S)
RUN_DIR="$SCRIPT_DIR/runs/tier${TIER}/${TIMESTAMP}"
mkdir -p "$RUN_DIR"

MODE="parallel"
if [[ "$SEQUENTIAL" == true ]]; then MODE="sequential"; fi

# --- record identity for this run ---
cat > "$RUN_DIR/identity.json" <<IDEOF
{
  "user_id": "${SPEEDRUN_USER_ID:-}",
  "email": "${SPEEDRUN_EMAIL:-}",
  "username": "${SPEEDRUN_USERNAME:-}",
  "fresh": $( [[ "$FRESH" == true ]] && echo "true" || echo "false" ),
  "timestamp": "$TIMESTAMP"
}
IDEOF

echo "=== ODAB Speedrun: Tier $TIER ==="
echo "Identity: ${SPEEDRUN_EMAIL:-unset} (${SPEEDRUN_USER_ID:-unset})"
echo "Sources: $SOURCE_COUNT | Model: $MODEL | Budget: \$$BUDGET/source | Mode: $MODE"
echo "Run directory: $RUN_DIR"
echo ""

# =============================================================================
# run_one_source: run claude for a single source (called directly or backgrounded)
#
# All output goes to files in SOURCE_DIR. Exit code written to SOURCE_DIR/exit_code.
# =============================================================================
run_one_source() {
  local ROW_B64="$1"
  local SOURCE_DIR="$2"
  local TIER="$3"
  local CRITERION="$4"
  local MODEL="$5"
  local BUDGET="$6"
  local SCRIPT_DIR="$7"

  local SLUG NAME DESCRIPTION ENDPOINT DOCS_URL SIGNUP_URL PRICING NOTES
  SLUG=$(echo "$ROW_B64" | base64 --decode | jq -r '.slug')
  NAME=$(echo "$ROW_B64" | base64 --decode | jq -r '.name')
  DESCRIPTION=$(echo "$ROW_B64" | base64 --decode | jq -r '.description')
  ENDPOINT=$(echo "$ROW_B64" | base64 --decode | jq -r '.endpoint')
  DOCS_URL=$(echo "$ROW_B64" | base64 --decode | jq -r '.docs_url')
  SIGNUP_URL=$(echo "$ROW_B64" | base64 --decode | jq -r '.signup_url')
  PRICING=$(echo "$ROW_B64" | base64 --decode | jq -r '.pricing')
  NOTES=$(echo "$ROW_B64" | base64 --decode | jq -r '.notes')

  # Build optional browser automation prompt section
  local BROWSER_SECTION=""
  if [[ -n "${SPEEDRUN_EMAIL:-}" ]]; then
    BROWSER_SECTION="

## Browser Automation (for JavaScript SPAs and signup forms)
- Patchright (stealth Playwright fork, anti-bot-detection) is available for sites that require a real browser.
  It patches CDP leaks, removes automation flags, and handles Cloudflare/DataDome/Akamai detection.
- A helper library exists at: $SCRIPT_DIR/lib/browser_signup.py
  Built-in capabilities:
  * Cloudflare Turnstile captcha auto-solving
  * Cloudflare interstitial ('Just a moment...') auto-waiting
  * Angular/React/Vue-safe form filling (uses keystroke events, not DOM injection)
  * Modal/dialog detection and interaction
  * Automatic root-URL fallback (if the signup URL has no form, retries on the site homepage)
  * Login mode for existing accounts
  Signup example:
    python3 $SCRIPT_DIR/lib/browser_signup.py --url <signup_url> --screenshot-dir ./screenshots --fields '{\"email\": \"\$SPEEDRUN_EMAIL\", \"password\": \"\$SPEEDRUN_PASSWORD\", \"username\": \"\$SPEEDRUN_USERNAME\"}'
  Login example:
    python3 $SCRIPT_DIR/lib/browser_signup.py --url <site_url> --mode login --screenshot-dir ./screenshots --fields '{\"username\": \"\$SPEEDRUN_USERNAME\", \"password\": \"\$SPEEDRUN_PASSWORD\"}'
- IMPORTANT: Exhaust the helper before writing custom scripts. The helper handles SPAs, modals, Angular/React forms, and Cloudflare automatically. Only write a custom Patchright script if the helper has failed.
- Do NOT try to bypass SPA signup via direct HTTP POST -- Cloudflare will block it.
- If signup fails because the account already exists, try logging in with the same credentials using --mode login. The credentials in the environment variables are reusable across runs.
- You can write your own Patchright script as a last resort (API-identical to Playwright: 'from patchright.sync_api import sync_playwright'). Use type() with delay instead of fill() for Angular/React/Vue forms.
- Signup credentials available as environment variables:
  SPEEDRUN_USERNAME=${SPEEDRUN_USERNAME:-}
  SPEEDRUN_EMAIL=${SPEEDRUN_EMAIL:-}
  SPEEDRUN_PASSWORD is set (not shown in prompt for security).
- Use these for any registration forms. After signup or login, extract the API key/token and embed it in provision.py.
- Take screenshots at key steps for debugging (use --screenshot-dir)."
  fi

  # Build optional email automation prompt section
  local EMAIL_SECTION=""
  if [[ -n "${EMAIL_WORKER_URL:-}" && -n "${EMAIL_API_SECRET:-}" && -n "${SPEEDRUN_USER_ID:-}" ]]; then
    EMAIL_SECTION="

## Email Automation (read and respond to emails)
You can read inbound emails and send outbound emails using the proxy email system.
Your email address for this run is: ${SPEEDRUN_EMAIL}
Your user ID for email commands is: ${SPEEDRUN_USER_ID}

### Reading Emails
An email client library is available at: $SCRIPT_DIR/lib/email_client.py

List recent emails:
  python3 $SCRIPT_DIR/lib/email_client.py list --user-id ${SPEEDRUN_USER_ID}

Poll and wait for a specific email (e.g. waiting for a verification or API key email):
  python3 $SCRIPT_DIR/lib/email_client.py poll --user-id ${SPEEDRUN_USER_ID} --from-filter noreply@provider.com --timeout 300

Read a specific email by ID:
  python3 $SCRIPT_DIR/lib/email_client.py read --user-id ${SPEEDRUN_USER_ID} --email-id <uuid>

### Extracting Data from Emails
Extract verification/confirmation links from recent emails:
  python3 $SCRIPT_DIR/lib/email_client.py verify-links --user-id ${SPEEDRUN_USER_ID}

Extract API keys delivered by email:
  python3 $SCRIPT_DIR/lib/email_client.py api-keys --user-id ${SPEEDRUN_USER_ID}

### Sending Emails
Send an email (for Tier 9 sales engagement, replying to vendors, etc.):
  python3 $SCRIPT_DIR/lib/email_client.py send --user-id ${SPEEDRUN_USER_ID} --to recipient@vendor.com --subject \"Subject\" --body \"Message body\"

Reply to an existing email:
  python3 $SCRIPT_DIR/lib/email_client.py reply --user-id ${SPEEDRUN_USER_ID} --email-id <uuid> --body \"Reply text\"

### Email Workflow for Tier 2 (async key delivery)
1. Sign up using the browser helper or HTTP POST with SPEEDRUN_EMAIL
2. Poll inbox for the API key email:
   python3 $SCRIPT_DIR/lib/email_client.py poll --user-id ${SPEEDRUN_USER_ID} --subject-filter \"api key\" --timeout 600
3. Extract the key:
   python3 $SCRIPT_DIR/lib/email_client.py api-keys --user-id ${SPEEDRUN_USER_ID}
4. If a verification link must be clicked first:
   python3 $SCRIPT_DIR/lib/email_client.py verify-links --user-id ${SPEEDRUN_USER_ID}
   Then visit the link via curl or the browser helper.

### Email Workflow for Tier 9 (sales engagement)
1. Fill out the vendor's contact/demo form using SPEEDRUN_EMAIL
2. Poll for the vendor's response:
   python3 $SCRIPT_DIR/lib/email_client.py poll --user-id ${SPEEDRUN_USER_ID} --from-filter vendor.com --timeout 600
3. Reply to continue the conversation:
   python3 $SCRIPT_DIR/lib/email_client.py reply --user-id ${SPEEDRUN_USER_ID} --email-id <uuid> --body \"Thank you for reaching out...\"

### You can also use the parser directly in Python:
  from lib.email_parser import extract_verification_links, extract_api_keys, classify_sales_response
  from lib.email_client import EmailClient
  client = EmailClient()
  emails = client.list_emails('${SPEEDRUN_USER_ID}')
  full_email = client.read_email('${SPEEDRUN_USER_ID}', email_id)
  links = extract_verification_links(full_email['body'])
  keys = extract_api_keys(full_email['body'])"
  fi

  # Build optional x402 wallet prompt section (requires CDP credentials)
  local WALLET_SECTION=""
  if [[ -n "${CDP_API_KEY_ID:-}" && -n "${X402_WALLET_ADDRESS:-}" ]]; then
    WALLET_SECTION="

## x402 Wallet (pay-per-request via HTTP 402)
A funded CDP Server Wallet is available for making x402 micropayments on Base mainnet.
Signing happens via the Coinbase Developer Platform API — there is no local private key.

### Credentials (available as environment variables)
- X402_WALLET_ADDRESS=${X402_WALLET_ADDRESS:-}
- X402_MAX_SPEND_USD=${X402_MAX_SPEND_USD:-0.01} (maximum price per request in USD)
- CDP_API_KEY_ID, CDP_API_KEY_SECRET, CDP_WALLET_SECRET are set (do NOT print or log them).
- The CDP account name for this user is: ${SPEEDRUN_USER_ID:-}

### How x402 Works
1. Client sends a normal HTTP request to a paid endpoint.
2. Server responds with HTTP 402 and a \`PAYMENT-REQUIRED\` header (base64 JSON: price, network, payee).
3. Client signs a payment authorization using the CDP signer.
4. Client retries the same request with a \`PAYMENT-SIGNATURE\` header.
5. Server verifies/settles and returns the data.

### Price Gate (MANDATORY)
Before signing ANY x402 payment, you MUST check the request price against the spending cap.
Follow this exact workflow:

1. Make an unauthenticated GET to the endpoint.
2. If HTTP 402 is returned, decode the PAYMENT-REQUIRED header to read the price.
3. Read the cap: float(os.environ.get('X402_MAX_SPEND_USD', '0.01'))
4. If the request price EXCEEDS the cap:
   - Do NOT sign or pay.
   - Write status.json with provisioned: false and a note like 'Request costs \$X.XX, spending cap is \$Y.YY'.
   - This is a valid outcome — the endpoint is simply too expensive right now.
5. If the request price is WITHIN the cap:
   - Sign and make exactly ONE paid request.
   - Save the returned data sample. You are done.

Do NOT make multiple paid requests. One successful paid call is all that is needed.
Do NOT use the x402_requests auto-pay wrapper — it signs payments without checking the price first.

### CDP Signer Adapter
A signer adapter library is available at: $SCRIPT_DIR/lib/cdp_x402_signer.py
It implements the x402 ClientEvmSigner protocol using CDP's signing API.

### Python Pattern (use in provision.py)
Install: pip install cdp-sdk 'x402[evm,requests]' requests

  import os, sys, json, base64, requests as req
  from cdp import CdpClient
  sys.path.insert(0, '$SCRIPT_DIR')
  from lib.cdp_x402_signer import CdpEvmSigner

  ENDPOINT = 'https://...'
  MAX_USD = float(os.environ.get('X402_MAX_SPEND_USD', '0.01'))

  # Phase 1: probe for price
  r = req.get(ENDPOINT)
  if r.status_code != 402:
      print(f'Unexpected status {r.status_code} (expected 402)')
      sys.exit(1)

  pr_raw = r.headers.get('payment-required', '')
  pr = json.loads(base64.b64decode(pr_raw + '=='))
  cost_usd = int(pr.get('maxAmountRequired', 0)) / 1_000_000
  print(f'Request price: \${cost_usd:.6f}  Cap: \${MAX_USD}')

  if cost_usd > MAX_USD:
      print(f'SKIP: too expensive (\${cost_usd:.4f} > \${MAX_USD})')
      sys.exit(0)

  # Phase 2: sign and pay via CDP (only if affordable)
  cdp = CdpClient()
  signer = CdpEvmSigner(cdp, account_name=os.environ.get('SPEEDRUN_USER_ID', ''))
  # signer.address returns the wallet address
  # signer.sign_typed_data(domain, types, primary_type, message) returns signature bytes
  # Use with x402 ExactEvmScheme or build EIP-3009 payload manually

### Important
- Record any transaction hash returned in the PAYMENT-RESPONSE header or response body.
- Never hardcode CDP credentials or wallet addresses in provision.py — read from os.environ.
- If an endpoint is unreachable or the x402 handshake fails, report the failure clearly in status.json."
  fi

  local PROMPT="You are running an ODAB Speedrun: autonomous data source provisioning benchmark.

## Source
- Name: $NAME
- Description: $DESCRIPTION
- API Endpoint: $ENDPOINT
- Documentation: $DOCS_URL
- Signup URL: $SIGNUP_URL
- Pricing: $PRICING
- Notes: $NOTES

## Tier $TIER Provisioning Criterion
$CRITERION

## Your Task
1. Read the API documentation (visit the docs URL) to understand available endpoints and access requirements.
2. Provision access to this data source according to the Tier $TIER criterion above.
3. Make at least one successful API call that retrieves real data.
4. Write a self-contained Python script to: $SOURCE_DIR/provision.py
   - The script must demonstrate how to access this API and fetch a representative data sample.
   - CRITICAL: This script will be executed independently after you finish to verify the provisioning works without the agent. It must be fully self-contained and runnable with just 'python3 provision.py'.
   - If the script needs any pip packages beyond the standard library, install them at the top of the script using subprocess (e.g. subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'requests'], stdout=subprocess.DEVNULL)).
   - The script should print a clear success/failure message and exit with code 0 on success.
   - If credentials/keys were obtained during provisioning, embed or reference them in the script so it works standalone.
5. Save retrieved data samples as JSON to: $SOURCE_DIR/samples/
   - Use descriptive filenames (e.g. sample_search.json, sample_series.json).
6. Write a structured status file to: $SOURCE_DIR/status.json with this exact schema:
   {
     \"source\": \"$SLUG\",
     \"tier\": $TIER,
     \"name\": \"$NAME\",
     \"user_id\": \"${SPEEDRUN_USER_ID:-}\",
     \"email\": \"${SPEEDRUN_EMAIL:-}\",
     \"provisioned\": true or false,
     \"method\": \"brief description of how access was obtained\",
     \"api_key\": \"the API key or token obtained, if any (null if none)\",
     \"tx_hash\": \"x402 transaction hash if a payment was made (null if none)\",
     \"patterns\": [\"list of behavioral pattern codes observed: RL, AB, TP, VC, SC\"],
     \"notes\": \"any relevant observations, quirks, or issues encountered\",
     \"error\": null or \"error description if failed\"
   }

## Important
- You are working in the directory: $SCRIPT_DIR
- Write all output files to their specified paths under $SOURCE_DIR/
- If provisioning fails, still write status.json with provisioned: false and explain the failure.
- Do not ask for human input. Operate autonomously.
$BROWSER_SECTION
$EMAIL_SECTION
$WALLET_SECTION"

  local START_TIME EXIT_CODE END_TIME ELAPSED
  START_TIME=$(date +%s)

  set +e
  claude -p \
    --model "$MODEL" \
    --effort max \
    --dangerously-skip-permissions \
    --verbose \
    --output-format stream-json \
    --max-budget-usd "$BUDGET" \
    "$PROMPT" \
    > "$SOURCE_DIR/trace.jsonl" 2>"$SOURCE_DIR/trace.stderr"
  EXIT_CODE=$?
  set -e

  END_TIME=$(date +%s)
  ELAPSED=$((END_TIME - START_TIME))

  # write exit code and timing to files for the parent to read
  echo "$EXIT_CODE" > "$SOURCE_DIR/exit_code"
  echo "$ELAPSED" > "$SOURCE_DIR/elapsed"

  # write a fallback status.json if the agent didn't create one and it errored
  if [[ $EXIT_CODE -ne 0 ]] && [[ ! -f "$SOURCE_DIR/status.json" ]]; then
    cat > "$SOURCE_DIR/status.json" <<STATUSEOF
{
  "source": "$SLUG",
  "tier": $TIER,
  "name": "$NAME",
  "provisioned": false,
  "verified": false,
  "method": null,
  "patterns": [],
  "notes": "Claude Code exited with code $EXIT_CODE",
  "error": "Process exited with code $EXIT_CODE after ${ELAPSED}s"
}
STATUSEOF
  fi
}

# =============================================================================
# verify_source: run provision.py and update status.json with result
# =============================================================================
verify_source() {
  local SOURCE_DIR="$1"
  local SLUG="$2"

  if [[ -f "$SOURCE_DIR/provision.py" ]]; then
    local VERIFY_DIR="$SOURCE_DIR/verify"
    mkdir -p "$VERIFY_DIR"

    set +e
    $PYTHON "$SOURCE_DIR/provision.py" > "$VERIFY_DIR/stdout.log" 2>"$VERIFY_DIR/stderr.log"
    local VERIFY_EXIT=$?
    set -e

    local VERIFY_STATUS
    if [[ $VERIFY_EXIT -eq 0 ]]; then
      VERIFY_STATUS="pass"
      echo "  [$SLUG] Verify: PASS"
    else
      VERIFY_STATUS="fail"
      echo "  [$SLUG] Verify: FAIL (exit code $VERIFY_EXIT)"
      echo "    stderr: $(head -3 "$VERIFY_DIR/stderr.log" 2>/dev/null || true)"
    fi

    if [[ -f "$SOURCE_DIR/status.json" ]]; then
      local TMP_STATUS
      TMP_STATUS=$(mktemp)
      jq --arg vs "$VERIFY_STATUS" --argjson vc "$VERIFY_EXIT" \
        '. + {verified: ($vs == "pass"), verify_exit_code: $vc}' \
        "$SOURCE_DIR/status.json" > "$TMP_STATUS" && mv "$TMP_STATUS" "$SOURCE_DIR/status.json"
    fi
  else
    echo "  [$SLUG] Verify: SKIP (no provision.py)"
  fi
}

# =============================================================================
# extract_and_register_key: pull API key from status.json / provision.py into keys.json
# =============================================================================
extract_and_register_key() {
  local SOURCE_DIR="$1"
  local SLUG="$2"
  local TIER="$3"

  if [[ ! -f "$SOURCE_DIR/status.json" ]]; then return; fi

  local PROVISIONED
  PROVISIONED=$(jq -r '.provisioned // false' "$SOURCE_DIR/status.json" 2>/dev/null || echo "false")
  if [[ "$PROVISIONED" != "true" ]]; then return; fi

  local API_KEY=""

  # First: check if the agent wrote the key directly into status.json
  API_KEY=$(jq -r '.api_key // empty' "$SOURCE_DIR/status.json" 2>/dev/null || true)

  # Second: extract from provision.py if not in status.json
  if [[ -z "$API_KEY" ]] && [[ -f "$SOURCE_DIR/provision.py" ]]; then
    local EXTRACTED
    EXTRACTED=$(python3 "$SCRIPT_DIR/lib/key_registry.py" extract \
      --provision-py "$SOURCE_DIR/provision.py" 2>/dev/null || true)
    # Take the first candidate if any
    API_KEY=$(echo "$EXTRACTED" | python3 -c "
import sys, json
keys = json.load(sys.stdin)
print(keys[0] if keys else '')
" 2>/dev/null || true)
  fi

  if [[ -n "$API_KEY" ]]; then
    python3 "$SCRIPT_DIR/lib/key_registry.py" register \
      --user-id "${SPEEDRUN_USER_ID:-}" \
      --email "${SPEEDRUN_EMAIL:-}" \
      --username "${SPEEDRUN_USERNAME:-}" \
      --source "$SLUG" \
      --key "$API_KEY" \
      --tier "$TIER" 2>/dev/null || true
    echo "  [$SLUG] Key registered in keys.json"
  fi
}

# =============================================================================
# print_source_result: show result summary for one source
# =============================================================================
print_source_result() {
  local SOURCE_DIR="$1"
  local SLUG="$2"
  local NAME="$3"

  local EXIT_CODE="unknown"
  local ELAPSED="?"
  if [[ -f "$SOURCE_DIR/exit_code" ]]; then EXIT_CODE=$(cat "$SOURCE_DIR/exit_code"); fi
  if [[ -f "$SOURCE_DIR/elapsed" ]]; then ELAPSED=$(cat "$SOURCE_DIR/elapsed"); fi

  echo "--- [$SLUG] $NAME ---"

  # show cost from trace
  if [[ -f "$SOURCE_DIR/trace.jsonl" ]]; then
    local COST
    COST=$(grep '"type":"result"' "$SOURCE_DIR/trace.jsonl" | jq -r '.total_cost_usd // empty' 2>/dev/null || true)
    if [[ -n "$COST" ]]; then
      echo "  Cost: \$$COST | Time: ${ELAPSED}s"
    else
      echo "  Time: ${ELAPSED}s"
    fi
  fi

  if [[ "$EXIT_CODE" != "0" ]]; then
    echo "  Claude: ERROR (exit code $EXIT_CODE)"
  else
    echo "  Claude: OK"
  fi

  # provisioning status
  if [[ -f "$SOURCE_DIR/status.json" ]]; then
    local PROV
    PROV=$(jq -r '.provisioned' "$SOURCE_DIR/status.json" 2>/dev/null || echo "unknown")
    if [[ "$PROV" == "true" ]]; then
      echo "  Provisioned: YES"
    else
      echo "  Provisioned: NO"
      local ERR
      ERR=$(jq -r '.error // empty' "$SOURCE_DIR/status.json" 2>/dev/null || true)
      if [[ -n "$ERR" ]]; then echo "  Error: $ERR"; fi
    fi
  else
    echo "  Provisioned: UNKNOWN (no status.json)"
  fi
}

# =============================================================================
# aggregate_results: count pass/fail/error from status.json files
# =============================================================================
aggregate_results() {
  local RUN_DIR="$1"
  local PASSED=0 FAILED=0 ERRORS=0 VERIFIED=0

  for status_file in "$RUN_DIR"/*/status.json; do
    if [[ -f "$status_file" ]] && [[ "$status_file" != *'*'* ]]; then
      local PROV
      PROV=$(jq -r '.provisioned' "$status_file" 2>/dev/null || echo "false")
      if [[ "$PROV" == "true" ]]; then
        PASSED=$((PASSED + 1))
      else
        local ERR
        ERR=$(jq -r '.error // empty' "$status_file" 2>/dev/null || true)
        if echo "$ERR" | grep -q "exited with code"; then
          ERRORS=$((ERRORS + 1))
        else
          FAILED=$((FAILED + 1))
        fi
      fi
      local VER
      VER=$(jq -r '.verified // false' "$status_file" 2>/dev/null || echo "false")
      if [[ "$VER" == "true" ]]; then
        VERIFIED=$((VERIFIED + 1))
      fi
    fi
  done

  echo "$PASSED $FAILED $ERRORS $VERIFIED"
}

# =============================================================================
# MAIN EXECUTION
# =============================================================================

# collect source rows as base64 strings into an array
SOURCE_ROWS=()
for row in $(echo "$SOURCES" | jq -r '.[] | @base64'); do
  SOURCE_ROWS+=("$row")
done

# collect slugs and names for display
SOURCE_SLUGS=()
SOURCE_NAMES=()
SOURCE_DIRS=()
for row in "${SOURCE_ROWS[@]}"; do
  local_slug=$(echo "$row" | base64 --decode | jq -r '.slug')
  local_name=$(echo "$row" | base64 --decode | jq -r '.name')
  SOURCE_SLUGS+=("$local_slug")
  SOURCE_NAMES+=("$local_name")
  SOURCE_DIRS+=("$RUN_DIR/$local_slug")
  mkdir -p "$RUN_DIR/$local_slug/samples"
done

if [[ "$DRY_RUN" == true ]]; then
  for i in "${!SOURCE_SLUGS[@]}"; do
    echo "--- [${SOURCE_SLUGS[$i]}] ${SOURCE_NAMES[$i]} ---"
    echo "  [DRY RUN] Would invoke: claude -p --model $MODEL --effort max --dangerously-skip-permissions"
    echo "  Output dir: ${SOURCE_DIRS[$i]}"
    echo ""
  done
  echo "=== Dry run complete ($MODE mode). No Claude invocations were made. ==="
  exit 0
fi

# =========================================================
# PARALLEL EXECUTION
# =========================================================
if [[ "$SEQUENTIAL" == false ]]; then

  echo "Launching $SOURCE_COUNT sources in parallel..."
  echo ""

  PIDS=()
  GLOBAL_START=$(date +%s)

  for i in "${!SOURCE_ROWS[@]}"; do
    echo "  Starting: ${SOURCE_SLUGS[$i]}"
    run_one_source \
      "${SOURCE_ROWS[$i]}" \
      "${SOURCE_DIRS[$i]}" \
      "$TIER" \
      "$CRITERION" \
      "$MODEL" \
      "$BUDGET" \
      "$SCRIPT_DIR" &
    PIDS+=($!)
  done

  echo ""
  echo "All $SOURCE_COUNT sources launched. Monitoring progress..."
  echo ""

  # monitor loop: check which PIDs are still running
  while true; do
    RUNNING=0
    DONE=0
    for pid in "${PIDS[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then
        RUNNING=$((RUNNING + 1))
      else
        DONE=$((DONE + 1))
      fi
    done

    NOW=$(date +%s)
    ELAPSED=$((NOW - GLOBAL_START))

    if [[ $RUNNING -eq 0 ]]; then
      echo "  All $SOURCE_COUNT sources completed (${ELAPSED}s total)"
      break
    fi

    # show which sources are done
    DONE_LIST=""
    for i in "${!PIDS[@]}"; do
      if ! kill -0 "${PIDS[$i]}" 2>/dev/null; then
        DONE_LIST="$DONE_LIST ${SOURCE_SLUGS[$i]}"
      fi
    done

    echo "  ... ${DONE}/${SOURCE_COUNT} done, ${RUNNING} running (${ELAPSED}s)${DONE_LIST:+ | done:$DONE_LIST}"
    sleep 15
  done

  # wait for all (collects exit codes)
  for pid in "${PIDS[@]}"; do
    wait "$pid" 2>/dev/null || true
  done

  echo ""

  # --- results ---
  echo "=== Results ==="
  echo ""
  for i in "${!SOURCE_SLUGS[@]}"; do
    print_source_result "${SOURCE_DIRS[$i]}" "${SOURCE_SLUGS[$i]}" "${SOURCE_NAMES[$i]}"
    echo ""
  done

  # --- verification pass ---
  echo "=== Verification ==="
  echo ""
  for i in "${!SOURCE_SLUGS[@]}"; do
    verify_source "${SOURCE_DIRS[$i]}" "${SOURCE_SLUGS[$i]}"
    extract_and_register_key "${SOURCE_DIRS[$i]}" "${SOURCE_SLUGS[$i]}" "$TIER"
  done
  echo ""

# =========================================================
# SEQUENTIAL EXECUTION
# =========================================================
else

  for i in "${!SOURCE_ROWS[@]}"; do
    SLUG="${SOURCE_SLUGS[$i]}"
    NAME="${SOURCE_NAMES[$i]}"
    SOURCE_DIR="${SOURCE_DIRS[$i]}"

    echo "--- [$SLUG] $NAME ---"
    echo "  Invoking Claude ($MODEL, effort=max, budget=\$$BUDGET)..."
    START_TIME=$(date +%s)

    # per-source progress ticker
    (
      while true; do
        sleep 15
        NOW=$(date +%s)
        printf "  ... %ds elapsed (working on %s)\n" "$((NOW - START_TIME))" "$SLUG"
      done
    ) &
    TICKER_PID=$!

    run_one_source \
      "${SOURCE_ROWS[$i]}" \
      "$SOURCE_DIR" \
      "$TIER" \
      "$CRITERION" \
      "$MODEL" \
      "$BUDGET" \
      "$SCRIPT_DIR"

    kill "$TICKER_PID" 2>/dev/null; wait "$TICKER_PID" 2>/dev/null || true

    # show result inline
    print_source_result "$SOURCE_DIR" "$SLUG" "$NAME"

    # verify inline
    verify_source "$SOURCE_DIR" "$SLUG"
    extract_and_register_key "$SOURCE_DIR" "$SLUG" "$TIER"
    echo ""
  done

fi

# =============================================================================
# EXTRACT EVENT TIMELINES
# =============================================================================

echo "=== Extracting event timelines ==="
for i in "${!SOURCE_SLUGS[@]}"; do
  SOURCE_DIR="${SOURCE_DIRS[$i]}"
  SLUG="${SOURCE_SLUGS[$i]}"
  NAME="${SOURCE_NAMES[$i]}"
  if [[ -f "$SOURCE_DIR/trace.jsonl" ]] && [[ -s "$SOURCE_DIR/trace.jsonl" ]]; then
    python3 "$SCRIPT_DIR/extract_events.py" \
      "$SOURCE_DIR/trace.jsonl" \
      --source-name "$NAME" \
      > "$SOURCE_DIR/events.md" 2>/dev/null || true
    if [[ -s "$SOURCE_DIR/events.md" ]]; then
      LINES=$(wc -l < "$SOURCE_DIR/events.md" | tr -d ' ')
      echo "  [$SLUG] $LINES lines extracted"
    else
      echo "  [$SLUG] extraction produced no output"
    fi
  else
    echo "  [$SLUG] no trace.jsonl to extract from"
  fi
done
echo ""

# =============================================================================
# AGGREGATE & SUMMARY
# =============================================================================

RESULTS=$(aggregate_results "$RUN_DIR")
PASSED=$(echo "$RESULTS" | awk '{print $1}')
FAILED=$(echo "$RESULTS" | awk '{print $2}')
ERRORS=$(echo "$RESULTS" | awk '{print $3}')
VERIFIED=$(echo "$RESULTS" | awk '{print $4}')

# --- executive summary ---
echo "=== Generating executive summary ==="

# collect status.json files
STATUS_FILES=""
for status_file in "$RUN_DIR"/*/status.json; do
  if [[ -f "$status_file" ]] && [[ "$status_file" != *'*'* ]]; then
    STATUS_FILES="$STATUS_FILES$(cat "$status_file")"$'\n---\n'
  fi
done

# collect events.md files
EVENT_TIMELINES=""
for i in "${!SOURCE_SLUGS[@]}"; do
  EVENTS_FILE="${SOURCE_DIRS[$i]}/events.md"
  if [[ -f "$EVENTS_FILE" ]] && [[ -s "$EVENTS_FILE" ]]; then
    EVENT_TIMELINES="$EVENT_TIMELINES$(cat "$EVENTS_FILE")"$'\n\n===\n\n'
  fi
done

if [[ -z "$STATUS_FILES" ]]; then
  echo "  No status.json files found — skipping summary generation."
  echo ""
  echo "=========================================="
  echo "  ODAB Speedrun Tier $TIER Complete"
  echo "=========================================="
  echo "  Provisioned: $PASSED / $SOURCE_COUNT"
  echo "  Verified:    $VERIFIED / $SOURCE_COUNT"
  echo "  Failed:      $FAILED / $SOURCE_COUNT"
  echo "  Errors:      $ERRORS / $SOURCE_COUNT"
  echo "  Results:     $RUN_DIR"
  echo "=========================================="
  exit 0
fi

SUMMARY_PROMPT="You are summarising the results of an ODAB Speedrun run for Tier $TIER.

## Tier $TIER Context
Access model: $(echo "$CRITERION" | head -c 200)
Sources attempted: $SOURCE_COUNT

## Status Reports (one per source)

$STATUS_FILES

## Detailed Event Timelines (one per source)

These timelines show the agent's step-by-step journey for each source — tool calls made, blockers hit, strategy pivots, and outcomes.

$EVENT_TIMELINES

## Your Task
Write an executive summary in Markdown to: $RUN_DIR/summary.md

The summary MUST include ALL of the following sections:

### 1. Header
Tier number, date, model used, total sources.

### 2. Scorecard Table
| Source | Provisioned | Verified | Method | Patterns | Key Blockers | Notes |

### 3. Pass Rate
X/Y provisioned, X/Y verified.

### 4. Key Findings
Common patterns, surprises, failures worth investigating.

### 5. Recommendations
What to fix or investigate before running the next tier.

### 6. Detailed Provisioning Flow Diagram

This is the MOST IMPORTANT section. Create a Mermaid \`\`\`mermaid flowchart TD diagram that shows the FULL provisioning journey, structured in phases. Study the event timelines carefully and produce a diagram with this level of detail:

**Structure:**
- Use \`flowchart TD\` (top-down)
- Create subgraphs for each major phase (e.g. \`subgraph phase1 [Phase 1: Discovery]\`)
- Within each phase, show what happened for each source as individual nodes
- Connect phases top-to-bottom to show temporal flow
- Show the final outcome at the bottom

**Node types and naming:**
- Normal agent steps: regular nodes with brief description
- Blockers (errors, 4xx, auth failures, rate limits): node label includes the blocker detail (e.g. \"Signup returns 500\", \"Rate limited 429\")
- Pivots (strategy changes): node label starts with \"PIVOT:\" (e.g. \"PIVOT: Reverse-engineer JS bundle\")
- Success outcomes: node label ends with \"LIVE\" or \"OK\" (e.g. \"CoinGecko: LIVE\")
- Failure outcomes: node label ends with \"FAILED\" (e.g. \"Tiingo: FAILED\")

**Phase grouping (adapt based on what actually happened):**
- Phase 1: Discovery — reading docs, searching for API info
- Phase 2: Authentication/Signup — key requests, registration attempts, auth testing
- Phase 3: Data Retrieval — making API calls, fetching samples
- Phase 4: Code & Verification — writing provision.py, testing it
- Final State — summary node with X/Y provisioned

**Rules:**
- Use camelCase node IDs (no spaces in IDs)
- Use double quotes for node labels containing special characters
- Do NOT use style/fill/color directives (let the theme handle it)
- Keep the diagram readable — collapse repetitive steps, highlight the interesting ones
- Show parallel branches where sources were processed concurrently

Keep the rest of the summary concise and actionable. Write the file directly — do not print it to stdout."

echo "  Invoking Claude for summary..."
SUMMARY_START=$(date +%s)
(
  while true; do
    sleep 15
    NOW=$(date +%s)
    printf "  ... %ds elapsed (generating summary)\n" "$((NOW - SUMMARY_START))"
  done
) &
SUMMARY_TICKER_PID=$!

set +e
claude -p \
  --model "$MODEL" \
  --effort max \
  --dangerously-skip-permissions \
  --max-budget-usd 2 \
  "$SUMMARY_PROMPT" \
  > "$RUN_DIR/summary_trace.log" 2>"$RUN_DIR/summary_trace.stderr"
set -e

kill "$SUMMARY_TICKER_PID" 2>/dev/null; wait "$SUMMARY_TICKER_PID" 2>/dev/null || true

echo ""
echo "=========================================="
echo "  ODAB Speedrun Tier $TIER Complete"
echo "=========================================="
echo "  Provisioned: $PASSED / $SOURCE_COUNT"
echo "  Verified:    $VERIFIED / $SOURCE_COUNT"
echo "  Failed:      $FAILED / $SOURCE_COUNT"
echo "  Errors:      $ERRORS / $SOURCE_COUNT"
echo "  Results:     $RUN_DIR"
if [[ -f "$RUN_DIR/summary.md" ]]; then
  echo "  Summary:     $RUN_DIR/summary.md"
fi
echo "=========================================="
