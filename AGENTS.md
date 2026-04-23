# AGENTS.md — Speedrun Provisioning Playbook

Operational guidance for any agent working inside this repo. Read this *before*
adding a new source, resolver, or runner path. These are learnings from real
speedruns — every bullet has a scar behind it.

---

## 1. Tier classification reality vs. spreadsheet

The speedrun spreadsheet declares a tier per source. **Treat it as an intent,
not a fact.** When the agent actually hits the endpoint, tiers shift:

| Sheet claims | Reality (sales vertical, Tier 0 row) | Real tier |
|---|---|---|
| Companies House "Free, no key" | JSON API returns HTTP 401 without Basic-auth key | Tier 2 (free key required) |
| OpenCorporates "Free limited; no key for basic" | JSON API 401; website Cloudflare-walled | Tier 2+ |
| LinkedIn public profiles | Public company page is A/B tested — sometimes full "About" block, sometimes login wall | Tier 0 with retry + fallback |
| Crunchbase public | All `crunchbase.com/*` and `news.crunchbase.com/*` Cloudflare-403 non-browser clients | Tier 7 (scraping only) |
| USASpending.gov | Open REST API, no auth | Tier 0 (genuine) |

**Rule:** Run the real endpoint first, record the actual tier in notes, then
substitute a Tier 0 proxy if one exists. Document the substitution in the
source's `notes` field so the scorecard doesn't lie.

### Proven Tier 0 proxies

When the declared source is bot-walled, these endpoints are reliably open:

- **DuckDuckGo Instant Answer JSON** (`https://api.duckduckgo.com/?q=<x>&format=json&no_html=1`) — Wikipedia-sourced Abstract, RelatedTopics, occasional Infobox. No auth, no rate-limits observed at low volume. Returns empty fields for compound queries; use a single-topic query string like `"Stripe company"`.
- **GLEIF open LEI API** (`https://api.gleif.org/api/v1/lei-records?filter[entity.legalName]=<name>`) — global legal-entity registry. Functional replacement for OpenCorporates on LEI-registered companies.
- **Direct REST APIs** (USASpending, OFR, Treasury Fiscal Data, FRED without key) — open.
- **Public search sites that still render without auth** (e.g. `find-and-update.company-information.service.gov.uk`) — pair with `trafilatura` for extraction.

### Dead paths — don't retry

- `api.duckduckgo.com/?q=<compound+term>` — returns empty fields. Use single-topic queries.
- `html.duckduckgo.com/html/?q=...` — captcha-walls after ~2 requests.
- `www.bing.com/search?q=...` — captcha-walls fast.
- `en.wikipedia.org/api/rest_v1/page/summary/<x>` — 403 "respect our robot policy" on any non-approved UA.
- `www.wikidata.org/w/api.php?action=...` — same 403.
- `news.crunchbase.com/*` — Cloudflare 403 even with real Chrome UA.

---

## 2. HTTP client baseline for Tier 0 fetches

`provisioner/tiers/tier0_open.py` enforces these. Any new client code
should match them:

```python
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.5",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",     # NOT "br" — httpx has no built-in brotli decoder
}
```

**Rules:**

- Real Chrome UA, not `Mozilla/5.0 (compatible; MyBot/1.0; +http://...)`. The honest bot UA is trivially Cloudflare-blocked.
- `Accept-Encoding: gzip, deflate` only. Adding `br` makes servers return brotli-compressed bodies which `httpx` does not auto-decompress without the `brotli` package — you get binary garbage.
- Always `follow_redirects=True`.
- 25 s client timeout, 10 s connect timeout for public HTML pages.

---

## 3. Resolver pattern for verification questions

`provisioner/verify/` is the harness for question-answering. A resolver is a
zero-arg callable returning `Result(status, answer, notes, evidence_url)`.

### Status grading

| Status | When |
|---|---|
| `completed` | All requested fields extracted at full fidelity at Tier 0 |
| `partial`   | All requested fields extracted but at reduced fidelity (e.g. LinkedIn size bracket instead of precise count), OR a subset of requested fields was extractable |
| `failed`    | None of the requested fields extractable at Tier 0 |
| `error`     | Resolver threw an exception (captured automatically by the harness) |

**Rule:** Label PARTIAL when the answer is honest-but-bounded by tier. Don't
inflate to COMPLETED and don't understate to FAILED — the distinction is the
whole point of the speedrun benchmark.

### Fallback chain pattern

For any LinkedIn-centric question, use `company_profile_tier0()`:

1. Try LinkedIn public company page (`/company/<slug>`) + trafilatura extract.
2. If key fields missing, fall back to DuckDuckGo Instant Answer JSON.
3. Compose answer with provenance (`Sources probed: ...`) so the evidence trail is in the record.

### Registering a new question

Add to `provisioner/verify/questions_<batch>.py`:

```python
dict(
    question_id="q-<company>-<topic>-001",
    source_id="<provisioned-source-id>",
    tier=0,
    question="<the natural-language question>",
    resolver=lambda: my_resolver(...),
),
```

Then run:

```bash
python -m provisioner.verify.questions_<batch> provisioner/runs/<run_id>
python -m provisioner.reporting.report --pdf provisioner/runs/<run_id>
```

The report's `II.b Verification Q&A` section appears automatically when
`verification.jsonl` is present.

---

## 4. Diagram conventions

`provisioner/reporting/diagram.py` has two renderers:

- `events_to_mermaid(events)` — per-phase grouping (one trace, or phases shared across sources).
- `events_to_universal_mermaid(events)` — **default for multi-source runs.** Emits one LR outer subgraph, one TB column per source, with timing metadata per column + per step + at Final State.

**When modifying the universal renderer:**

- The outer container **must** be `direction LR`; each child column **must** be `direction TB`. That is what produces the swim-lane layout.
- Node IDs must be prefixed with `<safe_source_id>__` to avoid collisions across columns.
- Columns are driven by `SessionEvent.source_id` — skip events where `source_id == "batch"`.
- Put the per-source `start / finish / duration` node at the top of each column. It doubles as the Phase-2-header's target edge.
- `Final State` node aggregates: `N/M PROVISIONED`, counts, and `wall-clock · serial-equivalent · Nx parallel speedup`.

---

## 5. PDF rendering on Windows

`provisioner/reporting/report.py::render_pdf()` uses headless Edge (or Chrome).
Windows-specific gotchas baked in:

1. **Post-exit write race.** `subprocess.run(msedge --print-to-pdf=...)` returns *before* the PDF is flushed to disk. Poll for up to 10 s (50 × 200 ms) after the call.
2. **Absolute paths only.** Edge silently writes to CWD if you pass a relative path. Call `Path.resolve()` on the output target.
3. **IDE file-lock fallback.** If Cursor / any PDF viewer holds the target path open, `unlink()` raises `PermissionError`. The helper detects this and writes to `report-<unix_ts>.pdf` instead.
4. **Browser discovery.** `_find_chromium()` checks `shutil.which("msedge"/"chrome")`, then well-known Windows install paths (`%ProgramFiles(x86)%\Microsoft\Edge\...`), then macOS/Linux app bundles. If it returns `None`, `render_pdf` no-ops (never crashes a run).
5. **Verbose debug.** Set `SPEEDRUN_PDF_DEBUG=1` to print Edge's return code + stderr tail when the PDF doesn't materialize.

Auto-emit on every run:

```powershell
$env:SPEEDRUN_PDF = "1"
python -m provisioner.runner --batch <batch>.json --parallel
```

---

## 6. PowerShell / Windows shell gotchas

This repo is developed on Windows + PowerShell. Rules to avoid dead 10-second
shell round-trips:

- **No bash heredoc.** `cat <<'EOF' … EOF` doesn't parse — PS treats `<` as a redirection operator. Use `git commit -F message.txt` or `$msg = @"…"@; git commit -m $msg`.
- **No `tail` / `head`.** Not available by default. Use `Select-Object -Last N` or `Select-Object -First N`, or do the slicing inside the Python you're invoking.
- **F-string colons are tricky in `-c`.** `python -c "print(f'{x:10}')"` confuses the PS parser on the `:`. If you need a one-liner, write a tiny script file instead and delete it after.
- **Quote your paths.** `c:\Users\Admin\Desktop\Brickroad\Cursor Projects\...` contains a space — wrap it when passing to external tools.

---

## 7. Git identity

Project convention: `freeman-emet <freeman@emetresearch.ai>`.

If `git commit` fails with `Author identity unknown`, either:

1. (Preferred) Set once globally: `git config --global user.name "freeman-emet" && git config --global user.email "freeman@emetresearch.ai"`.
2. (Per-commit, no global state) Export env vars: `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`.

---

## 8. Commit message style

Existing commit style in this repo is short imperative title + bullet body.
Examples to match:

- `Add verification harness, universal parallel diagram, PDF export`
- `Add provisioner framework for tiered data access runs`
- `Add per-user CDP Server Wallets for x402 micropayments`

---

## 9. Directory layout & what's gitignored

```
provisioner/
├── runner.py                  # Orchestrator
├── sources/                   # Batch JSON files (committed)
│   ├── example_batch.json
│   └── sales_tier0.json
├── tiers/                     # Tier executors (0=open, 1=x402, 2=signup, 3=paid, 4=sales)
├── logging/                   # Session event schema + emitter
├── reporting/                 # Mermaid diagram + HTML/PDF report
├── verify/                    # Verification harness + resolvers
│   ├── harness.py             # Timed resolver wrapper → verification.jsonl
│   ├── resolvers.py           # Reusable Tier 0 resolvers
│   └── questions_<batch>.py   # Canonical question set per batch
└── runs/                      # Per-run artifacts — GITIGNORED (do not commit)
```

**Never commit `provisioner/runs/`.** It contains per-run HTML, PDFs, events
logs, and sample data that would bloat the repo. The framework is
reproducible — the batch JSON + the code re-generates the artifacts.

---

## 10. Tier 0 ceiling — know when to stop

Some question classes genuinely cannot be answered at Tier 0 no matter what
clever fallback you add. Know the ceiling and report PARTIAL honestly instead
of adding another epicycle:

| Question class | Tier 0 ceiling | Upgrade path |
|---|---|---|
| Precise employee headcount | LinkedIn size bracket (e.g. 1,001-5,000) | Tier 3 logged-in LinkedIn / Sales Nav API |
| Current-role decision-maker list | Public search snippets (unverified) | Tier 3 LinkedIn Sales Nav search |
| Private company financials | Wikipedia abstract, industry articles | Tier 4 ZoomInfo / D&B Hoovers sales |
| Intent-to-buy signals | None | Tier 4 6sense / Bombora sales |

When you hit a ceiling, write the note into the resolver's `Result.notes`
field so the scorecard row explains *why* it's PARTIAL. That's how the
speedrun produces its own tier-escalation recommendations.
