# provisioner/verify — Verification Harness

A timed resolver framework for answering natural-language questions against
already-provisioned sources. Designed for Tier 0 first, escalates explicitly.

## Module layout

| File | Role |
|---|---|
| `harness.py` | `run_question()` wraps a resolver in timing + exception handling; writes a JSONL record to `<run_dir>/verification.jsonl` |
| `resolvers.py` | Reusable Tier 0 resolvers: `linkedin_company_scrape`, `company_profile_tier0` (LinkedIn → DDG IA fallback), `ddg_people_search` |
| `questions_<batch>.py` | Canonical question set per provisioning batch |

## Result contract

```python
from provisioner.verify.harness import Result
Result(
    status="completed" | "partial" | "failed" | "error",
    answer="<human-readable answer, multi-line ok>",
    notes="<explanation of any gaps or why it's PARTIAL>",
    evidence_url="<single source URL the evidence came from>",
)
```

### Grading guidance (copy of AGENTS.md §3)

- `completed` — all requested fields at full fidelity at Tier 0
- `partial` — requested fields present but reduced fidelity, OR a subset extractable
- `failed` — nothing extractable
- `error` — resolver threw (harness catches)

**Honesty over optimism.** A LinkedIn answer using the public size bracket
(e.g. `1,001-5,000 employees`) is PARTIAL, not COMPLETED, because the question
typically implies a precise count.

## Adding a new question

1. If you need a new resolver, add it to `resolvers.py`. Keep the signature
   zero-arg for the harness — bind params via `lambda`.
2. Append to `questions_<batch>.py`:

   ```python
   dict(
       question_id="q-<company>-<topic>-001",
       source_id="<provisioned-source-id>",
       tier=0,
       question="<natural-language question>",
       resolver=lambda: my_resolver(arg1, arg2),
   ),
   ```

3. Run against an existing provisioning run directory:

   ```bash
   python -m provisioner.verify.questions_<batch> provisioner/runs/<run_id>
   python -m provisioner.reporting.report --pdf provisioner/runs/<run_id>
   ```

   The report auto-renders a `II.b Verification Q&A` section.

## Resolver patterns

### Fallback chain (LinkedIn → DDG IA)

`company_profile_tier0(slug, display_name)` probes LinkedIn first, then DDG
Instant Answer, composes a merged answer, and records which sources responded
in a `Sources probed: ...` trailer. Use this for HQ / description / employee
count questions.

### Public search snippet extraction

`ddg_people_search(company, titles, k=5)` queries `site:linkedin.com/in` via
DDG HTML, parses `uddg=` tracking redirects, returns top-k candidates as
evidence. Always labels PARTIAL because role currency cannot be verified from
snippets alone.

### Pure API fetch

`linkedin_company_scrape(slug, want_*)` — single endpoint, single extract.
Good when you want to treat each question independently and not chain
fallbacks.

## Output format

`verification.jsonl` — one JSON object per line:

```json
{
  "question_id": "q-canva-desc-001",
  "source_id": "linkedin-public",
  "tier": 0,
  "question": "Scrape the company description and employee count for Canva from LinkedIn.",
  "status": "partial",
  "answer": "Employee count (LinkedIn size bracket): 1,001-5,000 employees\nDescription: ...",
  "notes": "Tier 0 public LinkedIn page exposes only the size bracket (not a precise count). Precise headcount requires logged-in LinkedIn (Tier 3 / Sales Nav API).",
  "evidence_url": "https://www.linkedin.com/company/canva",
  "started_at": "2026-04-23T20:46:34.559970+00:00",
  "finished_at": "2026-04-23T20:46:35.740233+00:00",
  "duration_s": 1.18,
  "error": ""
}
```

Consumed by `provisioner/reporting/report.py::_verification_block()`.
