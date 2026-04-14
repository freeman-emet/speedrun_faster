#!/usr/bin/env python3
"""Extract a condensed event timeline from a Claude Code trace.jsonl file.

Reads a stream-json trace and outputs a Markdown timeline suitable for feeding
into a summary-generation prompt. Reduces ~100-400KB traces down to ~2-4KB of
structured events grouped by phase.

Usage:
    python3 extract_events.py <trace.jsonl> [--source-name NAME]
"""
import json
import sys
import re
from datetime import datetime

ERROR_PATTERNS = re.compile(
    r'error|403|401|404|429|500|502|503|denied|forbidden|unauthorized'
    r'|timeout|captcha|rate.?limit|failed|refused|blocked',
    re.IGNORECASE,
)

PHASE_KEYWORDS = {
    "discovery": ["documentation", "docs", "api", "endpoint", "overview", "search"],
    "auth_signup": [
        "signup", "register", "login", "token", "key", "auth", "credential",
        "password", "account", "api_key", "api-key", "apikey",
    ],
    "data_retrieval": [
        "fetch", "query", "sample", "data", "series", "price", "quote",
        "response", "json", "result",
    ],
    "code_writing": ["provision.py", "write", "script", "status.json"],
}


def classify_phase(tool_name, detail):
    """Heuristic: guess which phase a tool call belongs to."""
    combined = f"{tool_name} {detail}".lower()
    if any(k in combined for k in PHASE_KEYWORDS["code_writing"]):
        return "code_writing"
    if any(k in combined for k in PHASE_KEYWORDS["auth_signup"]):
        return "auth_signup"
    if any(k in combined for k in PHASE_KEYWORDS["data_retrieval"]):
        return "data_retrieval"
    if any(k in combined for k in PHASE_KEYWORDS["discovery"]):
        return "discovery"
    return "discovery"


def summarize_tool(name, inp):
    """Return a short one-line summary of a tool call."""
    if name == "Bash":
        cmd = inp.get("command", "")
        first_line = cmd.split("\n")[0][:120]
        return f"`{first_line}`"
    if name == "WebFetch":
        return inp.get("url", "?")
    if name == "WebSearch":
        return f'search: "{inp.get("query", "?")}"'
    if name in ("Write", "Edit"):
        path = inp.get("file_path", inp.get("path", ""))
        parts = path.rsplit("/", 2)
        short = "/".join(parts[-2:]) if len(parts) >= 2 else path
        return f"write {short}"
    if name in ("Read", "Glob", "Grep"):
        target = str(inp.get("file_path", inp.get("path", inp.get("pattern", ""))))
        return f"{name.lower()}: {target[-60:]}"
    if name == "ToolSearch":
        return f'tool lookup: {inp.get("query", "?")}'
    if name == "TodoWrite":
        return None  # skip internal bookkeeping
    return f"{name}: {str(inp)[:60]}"


def extract(trace_path, source_name=None):
    events = []
    first_ts = None
    last_ts = None
    result_info = None

    with open(trace_path) as f:
        for line in f:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            t = obj.get("type")

            if t == "user" and "timestamp" in obj:
                ts = obj["timestamp"]
                if first_ts is None:
                    first_ts = ts
                last_ts = ts

            elif t == "assistant" and "message" in obj:
                msg = obj["message"]
                for c in msg.get("content", []):
                    ct = c.get("type")
                    if ct == "tool_use":
                        name = c.get("name", "?")
                        inp = c.get("input", {})
                        summary = summarize_tool(name, inp)
                        if summary is None:
                            continue
                        phase = classify_phase(name, summary)
                        events.append({
                            "kind": "tool",
                            "phase": phase,
                            "tool": name,
                            "detail": summary,
                        })
                    elif ct == "text":
                        txt = c.get("text", "").strip()
                        if txt and len(txt) > 15:
                            events.append({
                                "kind": "reasoning",
                                "phase": "reasoning",
                                "detail": txt[:200],
                            })

            elif t == "tool_result":
                content = str(obj.get("content", ""))
                is_err = obj.get("is_error", False)
                if is_err:
                    events.append({
                        "kind": "error",
                        "phase": "blocker",
                        "detail": content[:200],
                    })
                elif ERROR_PATTERNS.search(content[:500]):
                    snippet = content[:200]
                    events.append({
                        "kind": "notable",
                        "phase": "blocker",
                        "detail": snippet,
                    })

            elif t == "result":
                result_info = {
                    "cost": obj.get("total_cost_usd"),
                    "duration_ms": obj.get("duration_ms"),
                    "turns": obj.get("num_turns"),
                    "is_error": obj.get("is_error", False),
                }

    return events, first_ts, last_ts, result_info


def compute_offset_sec(first_ts, ts_str):
    """Seconds elapsed from first_ts to ts_str."""
    try:
        t0 = datetime.fromisoformat(first_ts.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return int((t1 - t0).total_seconds())
    except Exception:
        return 0


def group_into_phases(events):
    """Group consecutive events into phases and collapse repetitive tool calls."""
    phases = []
    current_phase = None
    current_items = []

    for ev in events:
        phase = ev.get("phase", "other")
        if ev["kind"] == "reasoning":
            phase = current_phase or "discovery"
        if ev["kind"] in ("error", "notable"):
            phase = current_phase or "discovery"

        if phase != current_phase and ev["kind"] == "tool":
            if current_phase is not None:
                phases.append({"name": current_phase, "items": current_items})
            current_phase = phase
            current_items = []

        current_items.append(ev)

    if current_items:
        phases.append({"name": current_phase or "other", "items": current_items})

    return phases


PHASE_LABELS = {
    "discovery": "Discovery & Documentation",
    "auth_signup": "Authentication & Signup",
    "data_retrieval": "Data Retrieval & Testing",
    "code_writing": "Code & Status Generation",
    "other": "Other",
}


def render_markdown(phases, first_ts, last_ts, result_info, source_name):
    lines = []
    lines.append(f"# Event Timeline: {source_name or 'Unknown Source'}")
    lines.append("")

    if first_ts:
        lines.append(f"**Start:** {first_ts}")
    if last_ts:
        lines.append(f"**End:** {last_ts}")
    if result_info:
        dur = result_info.get("duration_ms")
        if dur:
            lines.append(f"**Duration:** {dur // 1000}s")
        cost = result_info.get("cost")
        if cost:
            lines.append(f"**Cost:** ${cost:.4f}")
        lines.append(f"**Turns:** {result_info.get('turns', '?')}")
        if result_info.get("is_error"):
            lines.append("**Outcome:** ERROR")
    lines.append("")

    blocker_count = 0
    pivot_count = 0

    for phase in phases:
        label = PHASE_LABELS.get(phase["name"], phase["name"])
        lines.append(f"## {label}")
        lines.append("")

        tool_calls = [i for i in phase["items"] if i["kind"] == "tool"]
        errors = [i for i in phase["items"] if i["kind"] in ("error", "notable")]
        reasoning = [i for i in phase["items"] if i["kind"] == "reasoning"]

        # show reasoning that indicates pivots or decisions
        for r in reasoning:
            detail = r["detail"]
            is_pivot = any(
                w in detail.lower()
                for w in ["instead", "try", "let me", "switch", "workaround",
                           "alternative", "fallback", "another", "different"]
            )
            if is_pivot:
                lines.append(f"- **PIVOT:** {detail}")
                pivot_count += 1
            else:
                lines.append(f"- *Agent:* {detail}")

        # collapse repeated tool types
        prev_tool = None
        repeat_count = 0
        for tc in tool_calls:
            tool = tc["tool"]
            detail = tc["detail"]
            if tool == prev_tool and tool == "Bash":
                repeat_count += 1
                if repeat_count <= 3:
                    lines.append(f"  - {tool}: {detail}")
                elif repeat_count == 4:
                    lines.append(f"  - ... (more {tool} calls)")
            else:
                if repeat_count > 4:
                    lines.append(f"  - ({repeat_count - 3} more {prev_tool} calls omitted)")
                repeat_count = 0 if tool != prev_tool else 0
                prev_tool = tool
                lines.append(f"- {tool}: {detail}")
                repeat_count = 1

        if repeat_count > 4:
            lines.append(f"  - ({repeat_count - 3} more {prev_tool} calls omitted)")

        for err in errors:
            kind = "BLOCKER" if err["kind"] == "error" else "WARNING"
            lines.append(f"- **{kind}:** {err['detail'][:150]}")
            blocker_count += 1

        lines.append("")

    lines.append("## Summary Stats")
    lines.append(f"- Tool calls: {sum(len([i for i in p['items'] if i['kind'] == 'tool']) for p in phases)}")
    lines.append(f"- Blockers/warnings: {blocker_count}")
    lines.append(f"- Pivots: {pivot_count}")
    lines.append("")

    return "\n".join(lines)


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 extract_events.py <trace.jsonl> [--source-name NAME]", file=sys.stderr)
        sys.exit(1)

    trace_path = sys.argv[1]
    source_name = None
    if "--source-name" in sys.argv:
        idx = sys.argv.index("--source-name")
        if idx + 1 < len(sys.argv):
            source_name = sys.argv[idx + 1]

    events, first_ts, last_ts, result_info = extract(trace_path, source_name)
    phases = group_into_phases(events)
    md = render_markdown(phases, first_ts, last_ts, result_info, source_name)
    print(md)


if __name__ == "__main__":
    main()
