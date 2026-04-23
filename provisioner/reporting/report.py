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
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import Outcome, OutcomeStatus, SessionEvent
from provisioner.reporting.diagram import events_to_mermaid, events_to_universal_mermaid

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
  .status-completed {{ color: #5cb85c; font-weight: 600; }}
  .status-partial {{ color: var(--intervention); font-weight: 600; }}
  .status-error {{ color: #d9534f; font-weight: 600; }}
  .q-answer {{ white-space: pre-wrap; font-family: 'Consolas', 'Monaco', monospace; font-size: 0.85rem; color: #cfd3dc; background: rgba(0,0,0,0.25); padding: 0.5rem 0.75rem; border-radius: 4px; margin-top: 0.3rem; }}
  .q-notes {{ color: var(--text-muted); font-size: 0.85rem; margin-top: 0.3rem; }}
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

{verification_block}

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


def _verification_block(run_dir: Path) -> str:
    """Render a Verification Q&A table if verification.jsonl exists."""
    from provisioner.verify.harness import load_records
    records = load_records(run_dir)
    if not records:
        return ""

    def _esc(s: str) -> str:
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    rows = []
    for r in records:
        cls = {
            "completed": "status-completed",
            "partial": "status-partial",
            "failed": "status-failed",
            "error": "status-error",
        }.get(r.status, "")
        evidence_cell = (
            f'<a class="evidence-link" href="{_esc(r.evidence_url)}">link</a>'
            if r.evidence_url else "-"
        )
        answer_html = f'<div class="q-answer">{_esc(r.answer)}</div>' if r.answer else ""
        notes_html = f'<div class="q-notes">{_esc(r.notes)}</div>' if r.notes else ""
        error_html = f'<div class="q-notes" style="color:#d9534f">error: {_esc(r.error)}</div>' if r.error else ""
        rows.append(
            "    <tr>"
            f"<td>{_esc(r.question_id)}</td>"
            f"<td>{_esc(r.source_id)}</td>"
            f"<td class=\"{cls}\">{r.status.upper()}</td>"
            f"<td>{r.duration_s:.2f}s</td>"
            f"<td>{_esc(r.question)}{answer_html}{notes_html}{error_html}</td>"
            f"<td>{evidence_cell}</td>"
            "</tr>"
        )

    total = len(records)
    completed = sum(1 for r in records if r.status == "completed")
    partial = sum(1 for r in records if r.status == "partial")
    failed = sum(1 for r in records if r.status in ("failed", "error"))
    total_s = sum(r.duration_s for r in records)
    header_summary = (
        f'<p class="meta"><span><strong>Questions:</strong> {total}</span>'
        f'<span><strong>Completed:</strong> {completed}</span>'
        f'<span><strong>Partial:</strong> {partial}</span>'
        f'<span><strong>Failed:</strong> {failed}</span>'
        f'<span><strong>Total time:</strong> {total_s:.2f}s</span></p>'
    )

    return (
        "\n<h2>II.b Verification Q&amp;A</h2>\n"
        + header_summary
        + "\n<table>\n  <thead><tr>"
        "<th>ID</th><th>Source</th><th>Status</th><th>Duration</th>"
        "<th>Question / Answer</th><th>Evidence</th>"
        "</tr></thead>\n  <tbody>\n"
        + "\n".join(rows)
        + "\n  </tbody>\n</table>\n"
    )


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

    mermaid = events_to_universal_mermaid(all_events, title=batch_id or run_id) if all_events else "flowchart TD\n    EMPTY[No events]"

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
        verification_block=_verification_block(run_dir),
        summary_text=summary_text,
        artifact_rows="\n".join(artifact_lines),
    )
    return html


def _find_chromium() -> str | None:
    """Locate a Chromium-family binary for headless PDF rendering."""
    for exe in ("msedge", "chrome", "google-chrome", "chromium"):
        path = shutil.which(exe)
        if path:
            return path
    candidates = [
        os.environ.get("ProgramFiles(x86)", "") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("ProgramFiles", "") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("ProgramFiles", "") + r"\Google\Chrome\Application\chrome.exe",
        os.environ.get("ProgramFiles(x86)", "") + r"\Google\Chrome\Application\chrome.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def render_pdf(html_path: Path, pdf_path: Path | None = None) -> Path | None:
    """Render an HTML file to PDF via headless Chromium. Returns the PDF path or None if no browser found/wrote."""
    import time as _t
    browser = _find_chromium()
    if not browser:
        return None
    pdf_path = pdf_path or html_path.with_suffix(".pdf")
    # Delete stale copy so we can detect whether a new write succeeded
    try:
        if pdf_path.exists():
            pdf_path.unlink()
    except PermissionError:
        # File is locked (e.g. open in IDE preview); pick a fallback name
        pdf_path = pdf_path.with_name(pdf_path.stem + f"-{int(_t.time())}.pdf")
    uri = "file:///" + str(html_path.resolve()).replace("\\", "/")
    # Absolute path is required; convert and ensure forward/backslash consistency for Edge on Windows
    pdf_abs = str(pdf_path.resolve())
    proc = subprocess.run(
        [
            browser, "--headless=new", "--disable-gpu", "--no-sandbox",
            f"--print-to-pdf={pdf_abs}", "--print-to-pdf-no-header",
            "--virtual-time-budget=6000", "--run-all-compositor-stages-before-draw",
            uri,
        ],
        capture_output=True, timeout=60, text=True,
    )
    # Poll for up to 10s: Edge occasionally flushes after the parent process exits
    for _ in range(50):
        if pdf_path.exists() and pdf_path.stat().st_size > 0:
            return pdf_path
        _t.sleep(0.2)
    if os.environ.get("SPEEDRUN_PDF_DEBUG"):
        print(f"[render_pdf] rc={proc.returncode}")
        if proc.stderr:
            print(proc.stderr[-800:])
    return pdf_path if pdf_path.exists() else None


def generate_and_save(run_dir: Path, *, pdf: bool = False) -> Path:
    """Generate report and save as diagram.html in the run directory. If pdf=True, also emit report.pdf."""
    html = generate_report(run_dir)
    out = run_dir / "diagram.html"
    out.write_text(html, encoding="utf-8")
    if pdf:
        render_pdf(out, run_dir / "report.pdf")
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    pdf_flag = "--pdf" in args
    args = [a for a in args if a != "--pdf"]
    if not args:
        print("Usage: python -m provisioner.reporting.report [--pdf] <run_dir>", file=sys.stderr)
        sys.exit(1)
    rd = Path(args[0])
    if not rd.is_dir():
        print(f"Not a directory: {rd}", file=sys.stderr)
        sys.exit(1)
    out = generate_and_save(rd, pdf=pdf_flag)
    print(f"Report written to {out}")
    if pdf_flag:
        pdf_out = rd / "report.pdf"
        print(f"PDF written to {pdf_out}" if pdf_out.exists() else "PDF generation skipped (no Chromium binary found)")
