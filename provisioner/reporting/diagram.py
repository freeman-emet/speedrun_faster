"""Generate Mermaid flowcharts from events.jsonl.

Reads a session's events and produces a Mermaid `flowchart TD` matching the
visual vocabulary from the Tier 7 and Tier 9 reference diagrams:

  - Legend row at top
  - SESSION START node
  - Phase subgraphs with timestamps
  - Parallel branches per source within phases
  - classDef for 5 node types (no inline style directives)
  - Final State summary at bottom

Usage:
    from provisioner.reporting.diagram import events_to_mermaid
    mermaid_str = events_to_mermaid(events)

    # Or from CLI:
    python -m provisioner.reporting.diagram path/to/events.jsonl
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import NodeType, SessionEvent

CLASS_DEFS = """
    classDef step fill:#4a4a4a,color:#fff,stroke:#6b6b6b
    classDef blocker fill:#cc7a00,color:#fff,stroke:#a36200
    classDef intervention fill:#d4a017,color:#000,stroke:#b8860b
    classDef success fill:#2d6a2d,color:#fff,stroke:#1e4d1e
    classDef failure fill:#8b0000,color:#fff,stroke:#5c0000
""".strip()

NODE_TYPE_TO_CLASS = {
    NodeType.AGENT_STEP: "step",
    NodeType.BLOCKER: "blocker",
    NodeType.USER_INTERVENTION: "intervention",
    NodeType.SUCCESS: "success",
    NodeType.FAILURE: "failure",
}

LEGEND = """    subgraph LEGEND[" "]
        direction LR
        L1["Agent Step"]:::step ~~~ L2["Blocker"]:::blocker ~~~ L3["User Intervention"]:::intervention ~~~ L4["Success"]:::success ~~~ L5["Failure"]:::failure
    end"""


def _safe_label(text: str) -> str:
    """Escape characters that break Mermaid node labels."""
    text = text.replace('"', "'")
    text = text.replace("\n", "<br/>")
    if len(text) > 80:
        text = text[:77] + "..."
    return text


def _safe_id(node_id: str) -> str:
    """Ensure node IDs are valid Mermaid identifiers."""
    return re.sub(r"[^a-zA-Z0-9_]", "_", node_id)


def _phase_id(phase: str) -> str:
    """Generate a subgraph-safe ID from a phase name."""
    clean = re.sub(r"[^a-zA-Z0-9]", "_", phase).strip("_")
    return f"phase_{clean}" if clean else "phase_unknown"


def events_to_mermaid(events: list[SessionEvent]) -> str:
    """Convert a list of SessionEvents into a Mermaid flowchart TD string."""
    if not events:
        return "flowchart TD\n    EMPTY[No events recorded]"

    # Group events by phase, preserving order of first appearance
    phase_order: list[str] = []
    phase_events: dict[str, list[SessionEvent]] = defaultdict(list)
    for ev in events:
        if ev.phase not in phase_events:
            phase_order.append(ev.phase)
        phase_events[ev.phase].append(ev)

    lines = ["flowchart TD"]
    lines.append("")
    lines.append(LEGEND)
    lines.append("")

    # Separate "Session" phase (contains SESSION START) from content phases
    session_start_id = None
    for ev in phase_events.get("Session", []):
        if "SESSION START" in ev.label:
            sid = _safe_id(ev.node_id)
            lines.append(f'    {sid}["{_safe_label(ev.label)}"]:::step')
            session_start_id = sid

    # Build subgraphs for each non-Session, non-Final-State phase
    content_phases = [p for p in phase_order if p not in ("Session", "Final State")]
    final_phase_events = phase_events.get("Final State", [])

    last_phase_nodes: list[str] = []
    if session_start_id:
        last_phase_nodes = [session_start_id]

    for phase in content_phases:
        pid = _phase_id(phase)
        phase_evs = phase_events[phase]

        # Add timestamp range to phase label if available
        timestamps = [ev.timestamp for ev in phase_evs if ev.timestamp]
        time_suffix = ""
        if timestamps:
            t_start = min(timestamps).strftime("%H:%M")
            t_end = max(timestamps).strftime("%H:%M")
            if t_start != t_end:
                time_suffix = f" ({t_start}-{t_end})"
            else:
                time_suffix = f" ({t_start})"

        lines.append(f'    subgraph {pid}["{_safe_label(phase)}{time_suffix}"]')

        phase_node_ids: list[str] = []
        first_in_phase: list[str] = []

        for ev in phase_evs:
            nid = _safe_id(ev.node_id)
            cls = NODE_TYPE_TO_CLASS.get(ev.node_type, "step")
            label = _safe_label(ev.label)
            lines.append(f'        {nid}["{label}"]:::{cls}')
            phase_node_ids.append(nid)

            # Track which nodes have no parents within this phase
            parent_in_phase = any(
                _safe_id(pid_ref) in phase_node_ids
                for pid_ref in ev.parent_ids
            )
            if not parent_in_phase and not ev.parent_ids:
                first_in_phase.append(nid)
            elif not parent_in_phase and ev.parent_ids:
                # Parent is in a previous phase -- this is a phase entry point
                first_in_phase.append(nid)

        # Intra-phase edges (parent within same phase)
        for ev in phase_evs:
            nid = _safe_id(ev.node_id)
            for pid_ref in ev.parent_ids:
                safe_parent = _safe_id(pid_ref)
                if safe_parent in phase_node_ids:
                    lines.append(f"        {safe_parent} --> {nid}")

        lines.append("    end")
        lines.append("")

        # Cross-phase edges: explicit parent references that cross phase boundaries
        cross_phase_edges_emitted = set()
        for ev in phase_evs:
            nid = _safe_id(ev.node_id)
            for pid_ref in ev.parent_ids:
                safe_parent = _safe_id(pid_ref)
                if safe_parent not in phase_node_ids:
                    edge = (safe_parent, nid)
                    if edge not in cross_phase_edges_emitted:
                        lines.append(f"    {safe_parent} --> {nid}")
                        cross_phase_edges_emitted.add(edge)

        # Fallback: if no explicit cross-phase edges, connect previous phase to first entry
        if not cross_phase_edges_emitted and last_phase_nodes and first_in_phase:
            for prev in last_phase_nodes:
                for entry in first_in_phase[:1]:
                    lines.append(f"    {prev} --> {entry}")

        if cross_phase_edges_emitted or (last_phase_nodes and first_in_phase):
            lines.append("")

        # Track leaf nodes (no children within this phase) for next phase linking
        children_in_phase = set()
        for ev in phase_evs:
            for pid_ref in ev.parent_ids:
                children_in_phase.add(_safe_id(pid_ref))
        last_phase_nodes = [
            _safe_id(ev.node_id) for ev in phase_evs
            if _safe_id(ev.node_id) not in children_in_phase
        ]

    # Final State subgraph
    if final_phase_events:
        lines.append('    subgraph finalState["Final State"]')
        lines.append("        direction LR")
        for ev in final_phase_events:
            nid = _safe_id(ev.node_id)
            cls = NODE_TYPE_TO_CLASS.get(ev.node_type, "step")
            label = _safe_label(ev.label)
            lines.append(f'        {nid}["{label}"]:::{cls}')
        lines.append("    end")
        lines.append("")

        final_ids = [_safe_id(ev.node_id) for ev in final_phase_events]
        for prev in last_phase_nodes:
            for fid in final_ids[:1]:
                lines.append(f"    {prev} --> {fid}")
        lines.append("")

    # classDef declarations
    lines.append(CLASS_DEFS)

    return "\n".join(lines)


def events_to_mermaid_from_file(path: Path) -> str:
    """Load events.jsonl and produce Mermaid."""
    events = EventEmitter.load_events(path)
    return events_to_mermaid(events)


# ---------------------------------------------------------------------------
# Universal (multi-source parallel) renderer
# ---------------------------------------------------------------------------

def _terminal_event(evs: list[SessionEvent]) -> SessionEvent | None:
    """Return the terminal outcome event for a source (success/failure/blocker)."""
    for ev in reversed(evs):
        if ev.node_type in (NodeType.SUCCESS, NodeType.FAILURE, NodeType.BLOCKER):
            return ev
    return evs[-1] if evs else None


def _terminal_summary(ev: SessionEvent) -> tuple[str, str]:
    """Return (short_label, class) for a source's terminal node."""
    label = _safe_label(ev.label)
    if ev.node_type == NodeType.SUCCESS:
        return (f"LIVE<br/>{label}", "success")
    if ev.node_type == NodeType.FAILURE:
        return (f"FAILED<br/>{label}", "failure")
    if ev.node_type == NodeType.BLOCKER:
        return (f"BLOCKED<br/>{label}", "blocker")
    return (label, "step")


def _fmt_duration(seconds: float) -> str:
    """Format a duration in seconds as a short string."""
    if seconds < 1:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, secs = divmod(seconds, 60)
    return f"{int(mins)}m{int(secs):02d}s"


def _fmt_clock(ts) -> str:
    """Format a timestamp as HH:MM:SS.mmm in the timestamp's own tz."""
    return ts.strftime("%H:%M:%S.") + f"{ts.microsecond // 1000:03d}"


def events_to_universal_mermaid(
    events: list[SessionEvent],
    *,
    title: str = "Parallel Provisioning Paths",
    scope: str | None = None,
) -> str:
    """Render a single diagram with one swim-lane per source.

    Layout: SESSION START -> Phase 1 summary -> Phase 2 subgraph (LR direction,
    one TB column per source) -> Final State scorecard. Each column label shows
    its wall-clock duration; Final State shows overall batch timing.
    """
    if not events:
        return "flowchart TD\n    EMPTY[No events recorded]"

    per_source: dict[str, list[SessionEvent]] = defaultdict(list)
    for ev in events:
        if ev.source_id and ev.source_id != "batch":
            per_source[ev.source_id].append(ev)

    source_ids = sorted(per_source.keys())
    if not source_ids:
        return events_to_mermaid(events)

    # Per-source timings
    source_timings: dict[str, tuple[object, object, float]] = {}
    for sid in source_ids:
        evs = per_source[sid]
        timestamps = [ev.timestamp for ev in evs if ev.timestamp]
        if timestamps:
            t_start = min(timestamps)
            t_end = max(timestamps)
            source_timings[sid] = (t_start, t_end, (t_end - t_start).total_seconds())

    # Batch-wide timings
    all_ts = [ev.timestamp for ev in events if ev.timestamp]
    batch_start = min(all_ts) if all_ts else None
    batch_end = max(all_ts) if all_ts else None
    batch_total_s = (batch_end - batch_start).total_seconds() if batch_start and batch_end else 0

    lines = ["flowchart TD", "", LEGEND, ""]

    lines.append('    START["SESSION START"]:::step')
    p1_label = f"Phase 1: Source Identification<br/>{len(source_ids)} sources classified"
    lines.append(f'    P1["{p1_label}"]:::step')

    p2_header_label = "Phase 2: Parallel Path Discovery"
    if batch_start and batch_end:
        p2_header_label += f"<br/>started {_fmt_clock(batch_start)}"
    lines.append(f'    P2H["{p2_header_label}"]:::step')
    lines.append("    START --> P1 --> P2H")
    lines.append("")

    lines.append('    subgraph P2["Phase 2: Parallel Execution"]')
    lines.append("        direction LR")

    terminals: list[tuple[str, str, str]] = []

    for sid in source_ids:
        col_id = f"col_{_safe_id(sid)}"
        evs = per_source[sid]
        chain_evs = [ev for ev in evs if "SESSION START" not in ev.label]
        if not chain_evs:
            continue

        # Column title with duration
        if sid in source_timings:
            t_start, t_end, dur = source_timings[sid]
            col_title = f"{sid} ({_fmt_duration(dur)})"
        else:
            col_title = sid

        lines.append(f'        subgraph {col_id}["{_safe_label(col_title)}"]')
        lines.append("            direction TB")

        # Timing header node inside the column
        if sid in source_timings:
            t_start, t_end, dur = source_timings[sid]
            timing_nid = f"{_safe_id(sid)}__timing"
            timing_label = (
                f"start {_fmt_clock(t_start)}<br/>"
                f"finish {_fmt_clock(t_end)}<br/>"
                f"total {_fmt_duration(dur)}"
            )
            lines.append(f'            {timing_nid}["{timing_label}"]:::step')
        else:
            timing_nid = None

        node_ids_in_col: list[str] = []
        prev_ts = None
        for ev in chain_evs:
            nid = f"{_safe_id(sid)}__{_safe_id(ev.node_id)}"
            cls = NODE_TYPE_TO_CLASS.get(ev.node_type, "step")
            # Append delta-from-start to each step label
            label = _safe_label(ev.label)
            if ev.timestamp and sid in source_timings:
                t_start = source_timings[sid][0]
                delta = (ev.timestamp - t_start).total_seconds()
                label = f"{label}<br/><i>+{_fmt_duration(delta)}</i>"
            lines.append(f'            {nid}["{label}"]:::{cls}')
            node_ids_in_col.append(nid)

        # Linear chain within the column
        chain_head = [timing_nid] if timing_nid else []
        chain = chain_head + node_ids_in_col
        for a, b in zip(chain, chain[1:]):
            lines.append(f"            {a} --> {b}")

        lines.append("        end")

        term = _terminal_event(chain_evs)
        if term:
            tnid = f"{_safe_id(sid)}__{_safe_id(term.node_id)}"
            _, tcls = _terminal_summary(term)
            terminals.append((sid, tnid, tcls))

    lines.append("    end")
    lines.append("")

    # Link Phase 2 header to each column's entry node (timing node if present, else first event)
    for sid in source_ids:
        evs = [ev for ev in per_source[sid] if "SESSION START" not in ev.label]
        if not evs:
            continue
        if sid in source_timings:
            entry_nid = f"{_safe_id(sid)}__timing"
        else:
            entry_nid = f"{_safe_id(sid)}__{_safe_id(evs[0].node_id)}"
        lines.append(f"    P2H --> {entry_nid}")
    lines.append("")

    # Final State: aggregate scorecard with batch timing
    provisioned = sum(1 for _, _, c in terminals if c == "success")
    failed = sum(1 for _, _, c in terminals if c == "failure")
    blocked = sum(1 for _, _, c in terminals if c == "blocker")
    total = len(terminals)
    final_cls = "success" if provisioned == total else ("failure" if provisioned == 0 else "intervention")

    final_label_parts = [f"{provisioned}/{total} PROVISIONED"]
    if failed:
        final_label_parts.append(f"{failed} failed")
    if blocked:
        final_label_parts.append(f"{blocked} blocked")
    if batch_start and batch_end:
        final_label_parts.append(
            f"started {_fmt_clock(batch_start)} · finished {_fmt_clock(batch_end)}"
        )
        final_label_parts.append(f"total wall-clock {_fmt_duration(batch_total_s)}")
        # Sum of per-source durations (serial-equivalent) vs wall-clock (parallel speedup)
        serial_s = sum(d for _, _, d in source_timings.values())
        if serial_s > 0 and batch_total_s > 0:
            speedup = serial_s / batch_total_s
            final_label_parts.append(
                f"serial-equivalent {_fmt_duration(serial_s)} · {speedup:.1f}x parallel speedup"
            )
    final_label = "<br/>".join(final_label_parts)

    lines.append('    subgraph finalState["Final State"]')
    lines.append("        direction LR")
    lines.append(f'        FINAL["{final_label}"]:::{final_cls}')
    lines.append("    end")
    lines.append("")

    for _, tnid, _ in terminals:
        lines.append(f"    {tnid} --> FINAL")
    lines.append("")

    lines.append(CLASS_DEFS)
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m provisioner.reporting.diagram <events.jsonl>", file=sys.stderr)
        sys.exit(1)
    p = Path(sys.argv[1])
    if not p.exists():
        print(f"File not found: {p}", file=sys.stderr)
        sys.exit(1)
    print(events_to_mermaid_from_file(p))
