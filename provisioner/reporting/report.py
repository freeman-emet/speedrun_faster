"""Executive report generator.

Produces HTML reports matching the Tier 7/9 reference visual style:
dark theme, embedded Mermaid diagram, header metadata, scorecard table,
and evidence links.

Usage:
    from provisioner.reporting.report import generate_report
    html = generate_report(run_dir)
    # or from CLI:
    python -m provisioner.reporting.report path/to/run_dir
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import Outcome, OutcomeStatus, SessionEvent
from provisioner.reporting.diagram import events_to_mermaid

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<style>
  :root {{
    --bg: #1a1a2e;
    --surface: #16213e;
    --text: #e0e0e0;
    --text-muted: #888;
    --accent: #0f3460;
    --border: #333;
    --success: #2d6a2d;
    --failure: #8b0000;
    --blocker: #cc7a00;
    --intervention: #d4a017;
  }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.6;
    padding: 2rem;
    max-width: 1400px;
    margin: 0 auto;
  }}
  h1 {{ font-size: 1.8rem; margin-bottom: 0.5rem; }}
  h2 {{ font-size: 1.3rem; margin: 2rem 0 1rem; border-bottom: 1px solid var(--border); padding-bottom: 0.5rem; }}
  .meta {{ color: var(--text-muted); margin-bottom: 2rem; }}
  .meta span {{ margin-right: 1.5rem; }}
  .meta a {{ color: #6ea8fe; }}
  hr {{ border: none; border-top: 2px solid var(--accent); margin: 2rem 0; }}
  .diagram-container {{
    background: var(--surface);
    border-radius: 8px;
    padding: 1.5rem;
    margin: 1rem 0;
    overflow-x: auto;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    margin: 1rem 0;
  }}
  th, td {{
    text-align: left;
    padding: 0.6rem 1rem;
    border-bottom: 1px solid var(--border);
  }}
  th {{ background: var(--accent); font-weight: 600; }}
  tr:hover {{ background: rgba(255,255,255,0.03); }}
  .status-provisioned {{ color: #5cb85c; font-weight: 600; }}
  .status-failed {{ color: #d9534f; font-weight: 600; }}
  .status-blocked {{ color: var(--blocker); font-weight: 600; }}
  .status-active {{ color: var(--intervention); font-weight: 600; }}
  .evidence-link {{ color: #6ea8fe; text-decoration: none; }}
  .evidence-link:hover {{ text-decoration: underline; }}
</style>
</head>
<body>

<h1>{title}</h1>
<div class="meta">
  <span><strong>Date:</strong> {date}</span>
  <span><strong>Run ID:</strong> {run_id}</span>
  <span><strong>Sources:</strong> {source_count}</span>
</div>
<hr>

<h2>I. Flow Diagram</h2>
<div class="diagram-container">
<pre class="mermaid">
{mermaid_diagram}
</pre>
</div>

<h2>II. Scorecard</h2>
<table>
  <thead>
    <tr><th>Source</th><th>Tier</th><th>Status</th><th>Method</th><th>Notes</th><th>Evidence</th></tr>
  </thead>
  <tbody>
{scorecard_rows}
  </tbody>
</table>

<h2>III. Summary</h2>
<p>{summary_text}</p>

<h2>IV. Artifacts</h2>
<table>
  <thead><tr><th>Path</th><th>Description</th></tr></thead>
  <tbody>
{artifact_rows}
  </tbody>
</table>

<script>
mermaid.initialize({{
  startOnLoad: true,
  theme: 'dark',
  flowchart: {{ htmlLabels: true, curve: 'basis' }},
  themeVariables: {{
    primaryColor: '#4a4a4a',
    primaryTextColor: '#fff',
    primaryBorderColor: '#6b6b6b',
    lineColor: '#888',
    secondaryColor: '#16213e',
    tertiaryColor: '#0f3460'
  }}
}});
</script>
</body>
</html>
"""


def _status_class(status: OutcomeStatus) -> str:
    return {
        OutcomeStatus.PROVISIONED: "status-provisioned",
        OutcomeStatus.FAILED: "status-failed",
        OutcomeStatus.BLOCKED: "status-blocked",
        OutcomeStatus.CAMPAIGN_ACTIVE: "status-active",
    }.get(status, "")


def generate_report(run_dir: Path) -> str:
    """Generate an HTML executive report from a run directory."""
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

    run_id = meta.get("run_id", run_dir.name)
    batch_id = meta.get("batch_id", "")
    started_at = meta.get("started_at", "")

    # Collect all events across sources for a combined diagram
    all_events: list[SessionEvent] = []
    outcomes: dict[str, Outcome] = {}
    source_dirs: list[Path] = []

    for child in sorted(run_dir.iterdir()):
        if child.is_dir():
            events_file = child / "events.jsonl"
            status_file = child / "status.json"
            if events_file.exists():
                source_dirs.append(child)
                evts = EventEmitter.load_events(events_file)
                all_events.extend(evts)
            if status_file.exists():
                raw = json.loads(status_file.read_text(encoding="utf-8"))
                outcomes[child.name] = Outcome.model_validate(raw)

    mermaid = events_to_mermaid(all_events) if all_events else "flowchart TD\n    EMPTY[No events]"

    # Scorecard rows
    scorecard_lines = []
    for sid, outcome in outcomes.items():
        css = _status_class(outcome.status)
        evidence_link = f'<a class="evidence-link" href="{sid}/">evidence</a>'
        scorecard_lines.append(
            f'    <tr>'
            f'<td>{sid}</td>'
            f'<td>{outcome.tier}</td>'
            f'<td class="{css}">{outcome.status.value.upper()}</td>'
            f'<td>{outcome.method or "-"}</td>'
            f'<td>{outcome.notes or "-"}</td>'
            f'<td>{evidence_link}</td>'
            f'</tr>'
        )

    # Artifact rows
    artifact_lines = []
    for sd in source_dirs:
        for f in sorted(sd.iterdir()):
            if f.is_file():
                rel = f.relative_to(run_dir)
                desc = {
                    "events.jsonl": "Session event log",
                    "status.json": "Provisioning outcome",
                }.get(f.name, f.name)
                artifact_lines.append(f'    <tr><td>{rel}</td><td>{desc}</td></tr>')

    provisioned = sum(1 for o in outcomes.values() if o.status == OutcomeStatus.PROVISIONED)
    failed = sum(1 for o in outcomes.values() if o.status == OutcomeStatus.FAILED)
    blocked = sum(1 for o in outcomes.values() if o.status == OutcomeStatus.BLOCKED)
    active = sum(1 for o in outcomes.values() if o.status == OutcomeStatus.CAMPAIGN_ACTIVE)
    total = len(outcomes)

    # Tier distribution
    tier_counts: dict[int, int] = {}
    for o in outcomes.values():
        tier_counts[o.tier] = tier_counts.get(o.tier, 0) + 1
    tier_dist = ", ".join(f"Tier {t}: {c}" for t, c in sorted(tier_counts.items()))

    # Total cost
    total_cost = sum(o.cost_usd for o in outcomes.values())

    summary_parts = [
        f"Provisioned: {provisioned}/{total}",
        f"Failed: {failed}" if failed else "",
        f"Blocked: {blocked}" if blocked else "",
        f"Campaigns active: {active}" if active else "",
        f"Tier distribution: {tier_dist}" if tier_dist else "",
        f"Total cost: ${total_cost:.4f}" if total_cost > 0 else "",
    ]
    summary_text = " | ".join(p for p in summary_parts if p)

    date_str = started_at[:10] if started_at else datetime.now(timezone.utc).strftime("%Y-%m-%d")

    html = HTML_TEMPLATE.format(
        title=f"Provisioning Run -- {batch_id or run_id}",
        date=date_str,
        run_id=run_id,
        source_count=total,
        mermaid_diagram=mermaid,
        scorecard_rows="\n".join(scorecard_lines),
        summary_text=summary_text,
        artifact_rows="\n".join(artifact_lines),
    )
    return html


def generate_and_save(run_dir: Path) -> Path:
    """Generate report and save as diagram.html in the run directory."""
    html = generate_report(run_dir)
    out = run_dir / "diagram.html"
    out.write_text(html, encoding="utf-8")
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m provisioner.reporting.report <run_dir>", file=sys.stderr)
        sys.exit(1)
    rd = Path(sys.argv[1])
    if not rd.is_dir():
        print(f"Not a directory: {rd}", file=sys.stderr)
        sys.exit(1)
    out = generate_and_save(rd)
    print(f"Report written to {out}")
