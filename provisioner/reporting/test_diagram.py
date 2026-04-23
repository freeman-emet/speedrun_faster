"""Acceptance test: hand-crafted events mirroring the Tier 7 reference diagram.

Generates events.jsonl, produces Mermaid, and writes an HTML report.
Run with: python -m provisioner.reporting.test_diagram
"""

from __future__ import annotations

import json
from pathlib import Path

from provisioner.logging.events import EventEmitter
from provisioner.reporting.diagram import events_to_mermaid
from provisioner.reporting.report import generate_and_save

TEST_DIR = Path(__file__).resolve().parent.parent / "runs" / "test-tier7-reference"


def build_tier7_events() -> list:
    """Emit events that match the Tier 7 executive report flow diagram."""
    source_dir = TEST_DIR / "all-sources"
    source_dir.mkdir(parents=True, exist_ok=True)

    with EventEmitter("test-tier7", "tier7-batch", tier=0, run_dir=source_dir) as em:
        start = em.start_session()

        # Phase 1: Source Identification
        r1 = em.step("Phase 1: Source Identification", "Read .xlsx rows 48-52", parent=start)
        r2 = em.step(
            "Phase 1: Source Identification",
            "5 Tier 7 sources identified: LME, CFTC COT, BDI, Seeking Alpha, Congressional",
            parent=r1,
        )
        r3 = em.step(
            "Phase 1: Source Identification",
            "All classified as 'Scraping only -- no official API'",
            parent=r2,
        )

        # Phase 2: Parallel Path Discovery
        p0 = em.step("Phase 2: Parallel Path Discovery", "Agent probes all 5 sources simultaneously", parent=r3)
        lme_p = em.step("Phase 2: Parallel Path Discovery", "LME: No free API", parent=p0)
        cftc_p = em.step("Phase 2: Parallel Path Discovery", "CFTC: Try CSV endpoints", parent=p0)
        bdi_p = em.step("Phase 2: Parallel Path Discovery", "Baltic: FRED? Yahoo?", parent=p0)
        sa_p = em.step("Phase 2: Parallel Path Discovery", "Seeking Alpha: Paywalled", parent=p0)
        cong_p = em.step("Phase 2: Parallel Path Discovery", "Congressional: PDFs only", parent=p0)

        # Phase 3: Workaround Resolution -- LME
        lme_fred = em.step("Phase 3: Workaround Resolution", "LME: Found FRED proxy PCOPPUSDM, PZINCUSDM, etc.", parent=lme_p)
        lme_live = em.success("Phase 3: Workaround Resolution", "LME: LIVE - 4 metals, 12 months each", parent=lme_fred)

        # Phase 3: Workaround Resolution -- CFTC
        cftc_csv = em.step("Phase 3: Workaround Resolution", "CFTC: CSV download works cftc.gov/dea/newcot/deacom.txt", parent=cftc_p)
        cftc_hdr = em.blocker("Phase 3: Workaround Resolution", "No header row in CSV", parent=cftc_csv)
        cftc_fix = em.step("Phase 3: Workaround Resolution", "Agent maps columns from CFTC format spec", parent=cftc_hdr)
        cftc_live = em.success("Phase 3: Workaround Resolution", "CFTC: LIVE - 354 markets, weekly positions", parent=cftc_fix)

        # Phase 3: Workaround Resolution -- BDI
        bdi_fred = em.blocker("Phase 3: Workaround Resolution", "FRED: no BDI series", parent=bdi_p)
        bdi_yahoo = em.blocker("Phase 3: Workaround Resolution", "Yahoo Finance: 404", parent=bdi_fred)
        bdi_te = em.step("Phase 3: Workaround Resolution", "TradingEconomics: scrapeable", parent=bdi_yahoo)
        bdi_live = em.success("Phase 3: Workaround Resolution", "BDI: LIVE - 2,250 pts (current)", parent=bdi_te)

        # Phase 3: Workaround Resolution -- Seeking Alpha
        sa_pay = em.blocker("Phase 3: Workaround Resolution", "Seeking Alpha: $239/yr No API", parent=sa_p)
        sa_8k = em.step("Phase 3: Workaround Resolution", "Workaround: SEC 8-K Item 2.02 = earnings release", parent=sa_pay)
        sa_live = em.success("Phase 3: Workaround Resolution", "Seeking Alpha: LIVE - 10 AAPL 8-Ks, 4 with earnings", parent=sa_8k)

        # Phase 3: Workaround Resolution -- Congressional
        cong_pdf = em.blocker("Phase 3: Workaround Resolution", "House/Senate: PDFs only", parent=cong_p)
        cong_zip = em.step("Phase 3: Workaround Resolution", "Workaround: House Clerk annual zip (TSV + XML)", parent=cong_pdf)
        cong_live = em.success("Phase 3: Workaround Resolution", "Congressional: LIVE - 2,165 disclosures (2025)", parent=cong_zip)

        # Final State
        em.end_session(summary="5/5 PROVISIONED")

    return em.events


def main():
    TEST_DIR.mkdir(parents=True, exist_ok=True)

    print("Building Tier 7 reference events...")
    events = build_tier7_events()
    print(f"  {len(events)} events emitted")

    print("\nGenerating Mermaid diagram...")
    mermaid = events_to_mermaid(events)
    mermaid_path = TEST_DIR / "diagram.mmd"
    mermaid_path.write_text(mermaid, encoding="utf-8")
    print(f"  Written to {mermaid_path}")
    print()
    print(mermaid)
    print()

    # Write a minimal meta.json for report generation
    meta = {"run_id": "test-tier7-reference", "batch_id": "tier7-acceptance", "started_at": "2026-04-23T19:00:00Z"}
    (TEST_DIR / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    # Write a stub status.json
    status = {
        "source_id": "tier7-batch",
        "status": "provisioned",
        "tier": 0,
        "method": "workaround",
        "notes": "5/5 sources provisioned via workarounds",
    }
    (TEST_DIR / "all-sources" / "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")

    print("Generating HTML report...")
    report_path = generate_and_save(TEST_DIR)
    print(f"  Written to {report_path}")


if __name__ == "__main__":
    main()
