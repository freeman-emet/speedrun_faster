"""Tier 0 resolvers for verification questions.

Each resolver is a pure function: no network caching, no state. Returns a
Result declaring whether the question was fully answered, partially answered,
or failed, along with a short answer string and evidence URL.
"""

from __future__ import annotations

import re

import httpx
import trafilatura

from provisioner.verify.harness import Result

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


def _extract_linkedin_hq(text: str) -> str:
    """LinkedIn about-section HQ appears as: `- Headquarters\n-\n<City, Region>\n- Type`."""
    m = re.search(r"-\s*Headquarters\s*\n-\s*\n([^\n]+)", text)
    if m:
        return m.group(1).strip()
    # Fallback: the first line after the header banner usually has the city
    m = re.search(r"\n([A-Z][A-Za-z .\-]+,\s*[A-Za-z .\-]+)\s+[\d,]+\s+followers", text)
    if m:
        return m.group(1).strip()
    return ""


def linkedin_company_scrape(
    slug: str,
    *,
    want_description: bool = True,
    want_employees: bool = True,
    want_hq: bool = False,
    want_url: bool = False,
) -> Result:
    """Fetch a public LinkedIn company page and extract description, headcount bracket, HQ, URL."""
    url = f"https://www.linkedin.com/company/{slug}"
    with httpx.Client(timeout=25.0, headers=_HEADERS, follow_redirects=True) as c:
        r = c.get(url)
    if r.status_code != 200:
        return Result(
            status="failed",
            answer="",
            notes=f"HTTP {r.status_code} on {url} — public LinkedIn page unavailable for this slug.",
            evidence_url=url,
        )

    text = trafilatura.extract(r.text) or ""
    size = re.search(r"(\d[\d,]*\s*-\s*\d[\d,]*\s+employees|\d[\d,]+\+?\s*employees)", text)
    hq = _extract_linkedin_hq(text) if want_hq else ""
    m_about = re.search(
        r"About us\s*\n+(.+?)(?=\n\s*-?\s*\n?Website|\n\s*Industry|\n\s*Company size|$)",
        text, flags=re.S,
    )
    description = ""
    if m_about:
        description = re.sub(r"\s+", " ", m_about.group(1)).strip()
        if len(description) > 600:
            description = description[:600] + "..."

    parts = []
    if want_url:
        parts.append(f"LinkedIn URL: {url}")
    if want_employees:
        parts.append(f"Employee count (LinkedIn size bracket): {size.group(1) if size else 'not exposed on public page'}")
    if want_hq:
        parts.append(f"HQ location: {hq or 'not extractable from public HTML'}")
    if want_description:
        parts.append(f"Description: {description or 'not cleanly extractable from public page'}")
    answer = "\n".join(parts)

    # Status grading
    required_ok = True
    missing_notes = []
    if want_employees and not size:
        required_ok = False
        missing_notes.append("employee bracket missing")
    if want_hq and not hq:
        required_ok = False
        missing_notes.append("HQ missing")
    if want_description and not description:
        required_ok = False
        missing_notes.append("description missing")
    if want_url:
        pass  # URL is always available by construction

    if not required_ok:
        return Result(
            status="failed",
            answer=answer,
            notes="; ".join(missing_notes),
            evidence_url=url,
        )

    # If all requested fields were extracted, grade PARTIAL when we only returned
    # the employee bracket (not a precise count).
    if want_employees and size:
        status = "partial"
        notes = (
            "Tier 0 public LinkedIn page exposes only the size bracket (not a precise count). "
            "Precise headcount requires logged-in LinkedIn (Tier 3 / Sales Nav API)."
        )
    else:
        status = "completed"
        notes = ""
    return Result(status=status, answer=answer, notes=notes, evidence_url=url)


def _ddg_instant_answer(name: str) -> dict:
    """Fetch the DuckDuckGo Instant Answer JSON for a company name. Returns {} on failure."""
    import urllib.parse
    url = f"https://api.duckduckgo.com/?q={urllib.parse.quote_plus(name + ' company')}&format=json&no_html=1"
    try:
        with httpx.Client(timeout=15.0, headers=_HEADERS, follow_redirects=True) as c:
            r = c.get(url)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return {}


def _parse_hq_from_abstract(abstract: str) -> str:
    """Extract a city/region pair from a DDG/Wikipedia abstract."""
    if not abstract:
        return ""
    patterns = [
        r"(?:dual-)?headquartered in\s+([^.]+?)(?=[,.]|\s+and\s|$)",
        r"based in\s+([^.]+?)(?=[,.]|$)",
        r"Headquartered in\s+([^.]+?)(?=[,.]|$)",
    ]
    for p in patterns:
        m = re.search(p, abstract, flags=re.I)
        if m:
            hq = re.sub(r"\s+", " ", m.group(1)).strip()
            return hq[:120]
    return ""


def company_profile_tier0(
    slug: str,
    display_name: str | None = None,
    *,
    want_employees: bool = True,
    want_hq: bool = True,
    want_description: bool = False,
    want_url: bool = False,
) -> Result:
    """Robust Tier 0 company profile: try LinkedIn first, fall back to DDG IA / Wikipedia Abstract.

    Always records provenance for each field in the answer.
    """
    name = display_name or slug.capitalize()
    li_url = f"https://www.linkedin.com/company/{slug}"
    sources_used: list[str] = []

    # Phase A — LinkedIn public
    li_size = ""
    li_hq = ""
    li_desc = ""
    try:
        with httpx.Client(timeout=25.0, headers=_HEADERS, follow_redirects=True) as c:
            r = c.get(li_url)
        if r.status_code == 200:
            t = trafilatura.extract(r.text) or ""
            m_size = re.search(r"(\d[\d,]*\s*-\s*\d[\d,]*\s+employees|\d[\d,]+\+?\s*employees)", t)
            li_size = m_size.group(1) if m_size else ""
            li_hq = _extract_linkedin_hq(t)
            m_about = re.search(
                r"About us\s*\n+(.+?)(?=\n\s*-?\s*\n?Website|\n\s*Industry|\n\s*Company size|$)",
                t, flags=re.S,
            )
            if m_about:
                li_desc = re.sub(r"\s+", " ", m_about.group(1)).strip()[:600]
            if li_size or li_hq or li_desc:
                sources_used.append("linkedin.com/company (public page)")
    except Exception:
        pass

    # Phase B — DuckDuckGo Instant Answer fallback
    ia = _ddg_instant_answer(name) if (not li_hq or not li_desc) else {}
    ia_abstract = ia.get("AbstractText") or ia.get("Abstract") or ""
    ia_hq = _parse_hq_from_abstract(ia_abstract)
    ia_desc = ia_abstract
    if ia_abstract:
        sources_used.append("duckduckgo.com Instant Answer (Wikipedia-sourced)")

    # Merge fields (prefer LinkedIn where present)
    employees = li_size  # only LinkedIn exposes bracket
    hq = li_hq or ia_hq
    description = li_desc or (ia_desc[:600] + ("..." if len(ia_desc) > 600 else ""))

    # Compose answer
    parts = []
    if want_url:
        parts.append(f"LinkedIn URL: {li_url}")
    if want_employees:
        parts.append(
            "Employee count (LinkedIn size bracket): " +
            (employees if employees else "not exposed on public LinkedIn this request (A/B login wall)")
        )
    if want_hq:
        parts.append("HQ location: " + (hq if hq else "not extractable at Tier 0"))
    if want_description:
        parts.append("Description: " + (description if description else "not extractable at Tier 0"))
    parts.append("Sources probed: " + ("; ".join(sources_used) if sources_used else "none returned usable data"))
    answer = "\n".join(parts)

    # Grading: count fully answered fields vs requested
    requested: list[tuple[str, bool]] = []
    if want_employees:
        requested.append(("employees", bool(employees)))
    if want_hq:
        requested.append(("hq", bool(hq)))
    if want_description:
        requested.append(("description", bool(description)))
    if want_url:
        requested.append(("url", True))

    got = sum(1 for _, ok in requested if ok)
    total = len(requested) or 1
    missing = [k for k, ok in requested if not ok]

    if got == 0:
        status = "failed"
        notes = f"No requested fields extractable at Tier 0: {', '.join(missing)}"
    elif got < total:
        status = "partial"
        notes = (
            f"Answered {got}/{total} requested fields at Tier 0. "
            f"Missing: {', '.join(missing)}. "
            "LinkedIn login wall / Wikimedia robot policy limits remaining fields — require Tier 2+ (API key) or Tier 3 (logged-in session)."
        )
    else:
        # All fields answered — PARTIAL when any depended on LinkedIn's size bracket
        if want_employees and employees:
            status = "partial"
            notes = "All requested fields answered. Employee count is LinkedIn's public size bracket — precise headcount requires Tier 3."
        else:
            status = "completed"
            notes = ""
    return Result(status=status, answer=answer, notes=notes, evidence_url=li_url)


def ddg_people_search(company: str, titles: list[str], k: int = 5) -> Result:
    """Tier 0 decision-maker search via DuckDuckGo HTML results for site:linkedin.com/in.

    Returns PARTIAL because results are public search snippets (not verified current-role data)
    and LinkedIn login is required to confirm employment status.
    """
    title_clause = " OR ".join(f'"{t}"' for t in titles)
    q = f'site:linkedin.com/in "{company}" ({title_clause})'
    import urllib.parse
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(q)}"
    with httpx.Client(timeout=25.0, headers=_HEADERS, follow_redirects=True) as c:
        r = c.get(url)
    if r.status_code != 200:
        return Result(status="failed", answer="", notes=f"HTTP {r.status_code} from DuckDuckGo HTML endpoint", evidence_url=url)

    html = r.text
    if "Unfortunately, bots use DuckDuckGo too" in html or "CAPTCHA" in html.upper():
        return Result(
            status="failed",
            answer="",
            notes="DuckDuckGo served a bot-challenge CAPTCHA; cannot complete without search access or logged-in LinkedIn.",
            evidence_url=url,
        )

    # Parse result cards — DDG HTML uses <a class="result__a"> for titles and <a class="result__snippet"> for body
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    hits = []
    for res in soup.select("div.result")[:25]:
        a = res.select_one("a.result__a")
        snip = res.select_one("a.result__snippet")
        if not a:
            continue
        href = a.get("href", "")
        # DDG wraps links in a tracking redirect; extract the uddg= param
        if "uddg=" in href:
            import urllib.parse as _u
            href = _u.unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
        if "linkedin.com/in/" not in href:
            continue
        name = a.get_text(strip=True)
        body = snip.get_text(" ", strip=True) if snip else ""
        hits.append({"name": name, "url": href, "snippet": body})
        if len(hits) >= k:
            break

    if not hits:
        return Result(
            status="failed",
            answer="",
            notes="No LinkedIn /in/ profiles found in DuckDuckGo snippets for this query.",
            evidence_url=url,
        )

    lines = [f"Top {len(hits)} candidate profiles matching '{company}' + {titles}:"]
    for i, h in enumerate(hits, 1):
        lines.append(f"{i}. {h['name']}")
        lines.append(f"   {h['url']}")
        if h["snippet"]:
            snippet = (h["snippet"][:180] + "...") if len(h["snippet"]) > 180 else h["snippet"]
            lines.append(f"   \"{snippet}\"")
    answer = "\n".join(lines)

    return Result(
        status="partial" if len(hits) >= k else "partial",
        answer=answer,
        notes=(
            f"Returned {len(hits)} candidate(s) from DuckDuckGo public search snippets. "
            "Role currency + employment status cannot be verified from Tier 0 — "
            "confirmation requires logged-in LinkedIn (Tier 3+)."
        ),
        evidence_url=url,
    )
