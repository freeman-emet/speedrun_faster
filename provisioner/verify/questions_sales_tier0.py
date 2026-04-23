"""Canonical verification question set for the sales Tier 0 batch.

Invoke as::

    python -m provisioner.verify.questions_sales_tier0 <run_dir>
"""
from __future__ import annotations

import sys
from pathlib import Path

from provisioner.verify.harness import run_question
from provisioner.verify.resolvers import (
    company_profile_tier0,
    ddg_people_search,
    linkedin_company_scrape,
)

QUESTIONS = [
    dict(
        question_id="q-stripe-hq-001",
        source_id="linkedin-public",
        tier=0,
        question="Find the employee count and HQ location for Stripe.",
        resolver=lambda: company_profile_tier0(
            "stripe", "Stripe", want_employees=True, want_hq=True,
        ),
    ),
    dict(
        question_id="q-snowflake-dm-001",
        source_id="linkedin-public",
        tier=0,
        question='Find 5 decision-makers at Snowflake with title containing "Director" or "VP".',
        resolver=lambda: ddg_people_search("Snowflake", ["Director", "VP"], k=5),
    ),
    dict(
        question_id="q-databricks-url-001",
        source_id="linkedin-public",
        tier=0,
        question="Find the LinkedIn company URL and employee count for Databricks.",
        resolver=lambda: linkedin_company_scrape(
            "databricks",
            want_description=False,
            want_employees=True,
            want_url=True,
        ),
    ),
    dict(
        question_id="q-canva-desc-001",
        source_id="linkedin-public",
        tier=0,
        question="Scrape the company description and employee count for Canva from LinkedIn.",
        resolver=lambda: linkedin_company_scrape(
            "canva",
            want_description=True,
            want_employees=True,
        ),
    ),
]


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python -m provisioner.verify.questions_sales_tier0 <run_dir>", file=sys.stderr)
        sys.exit(1)
    run_dir = Path(sys.argv[1])
    if not run_dir.is_dir():
        print(f"Not a directory: {run_dir}", file=sys.stderr)
        sys.exit(1)

    vf = run_dir / "verification.jsonl"
    if vf.exists():
        vf.unlink()

    print(f"{'ID':<28}{'Status':<12}{'Duration':>10}")
    print("-" * 56)
    for q in QUESTIONS:
        rec = run_question(run_dir=run_dir, **q)
        print(f"{rec.question_id:<28}{rec.status.upper():<12}{rec.duration_s:>8.2f}s")


if __name__ == "__main__":
    main()
