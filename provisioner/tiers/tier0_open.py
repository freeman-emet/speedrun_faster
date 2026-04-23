"""Tier 0 executor -- open internet access (no auth required).

Handles sources that provide data without any authentication:
  - REST API endpoints (JSON, XML)
  - CSV/TSV downloads
  - Web page scraping (rendered JS via Playwright)
  - PDF extraction
  - Proxy/workaround discovery (e.g., FRED proxy for LME metals)

This is a forced dependency: every higher tier starts with a Tier 0 recon pass.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from provisioner.logging.events import EventEmitter
from provisioner.logging.schema import (
    Evidence,
    Outcome,
    OutcomeStatus,
    PlanTier,
    ProbeResult,
    Source,
)

_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.5",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


class Tier0Executor:
    """Open internet provisioner -- no auth, no payment, just fetch."""

    def probe(self, source: Source) -> ProbeResult:
        return ProbeResult(
            classified_tier=PlanTier.OPEN,
            reason="Open endpoint, no auth required",
        )

    def execute(self, source: Source, emitter: EventEmitter) -> Outcome:
        # NOTE: start_session() and end_session() are called by the runner,
        # not the executor. The executor receives the emitter mid-session.
        last_node = emitter.events[-1].node_id if emitter.events else None

        # Phase 1: Reconnaissance
        recon = emitter.step(
            "Phase 1: Reconnaissance",
            f"Probing {source.name}",
            parent=last_node,
        )

        endpoint = source.endpoint or source.url
        if not endpoint:
            emitter.failure(
                "Phase 1: Reconnaissance",
                "No endpoint or URL provided",
                parent=recon,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error="No endpoint or URL to probe",
            )

        # Normalize endpoint to full URL
        if not endpoint.startswith("http"):
            endpoint = f"https://{endpoint}"

        # Phase 2: Fetch attempt
        fetch_node = emitter.step(
            "Phase 2: Data Retrieval",
            f"GET {endpoint}",
            parent=recon,
        )

        try:
            response = self._fetch(endpoint)
        except Exception as e:
            emitter.blocker(
                "Phase 2: Data Retrieval",
                f"Request failed: {type(e).__name__}: {str(e)[:100]}",
                parent=fetch_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error=str(e),
            )

        status_node = emitter.step(
            "Phase 2: Data Retrieval",
            f"HTTP {response.status_code}, Content-Type: {response.headers.get('content-type', 'unknown')[:60]}",
            parent=fetch_node,
        )

        if response.status_code == 402:
            emitter.blocker(
                "Phase 2: Data Retrieval",
                "HTTP 402 Payment Required -- this is an x402 endpoint, not Tier 0",
                parent=status_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error="Endpoint requires payment (HTTP 402). Reclassify as Tier 1.",
                notes="x402 payment required",
            )

        if response.status_code in (401, 403):
            emitter.blocker(
                "Phase 2: Data Retrieval",
                f"HTTP {response.status_code} -- authentication required, not Tier 0",
                parent=status_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error=f"Authentication required (HTTP {response.status_code}). Reclassify as Tier 2+.",
            )

        if response.status_code >= 400:
            emitter.blocker(
                "Phase 2: Data Retrieval",
                f"HTTP {response.status_code}: {response.text[:100]}",
                parent=status_node,
                evidence=Evidence(extra={"status_code": response.status_code}),
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error=f"HTTP {response.status_code}",
            )

        # Phase 3: Parse and extract
        content_type = response.headers.get("content-type", "")
        sample_data, parse_method = self._extract(response, content_type, source, emitter, status_node)

        if sample_data is None:
            emitter.failure(
                "Phase 3: Extraction",
                "Could not extract usable data from response",
                parent=status_node,
            )
            return Outcome(
                source_id=source.display_id,
                status=OutcomeStatus.FAILED,
                tier=0,
                error="Extraction failed",
            )

        # Phase 4: Save sample
        sample_dir = emitter.run_dir / "samples"
        sample_dir.mkdir(parents=True, exist_ok=True)
        sample_path = sample_dir / f"{source.display_id}_sample.json"

        if isinstance(sample_data, (dict, list)):
            sample_path.write_text(json.dumps(sample_data, indent=2, default=str), encoding="utf-8")
        else:
            sample_path.write_text(str(sample_data)[:10000], encoding="utf-8")

        save_node = emitter.success(
            "Phase 4: Save",
            f"{source.name}: LIVE -- sample saved ({parse_method})",
            parent=status_node,
            evidence=Evidence(extra={"sample_path": str(sample_path)}),
        )

        return Outcome(
            source_id=source.display_id,
            status=OutcomeStatus.PROVISIONED,
            tier=0,
            method=parse_method,
            data_sample_path=str(sample_path),
            notes=f"Data retrieved via {parse_method}",
        )

    def _fetch(self, url: str) -> httpx.Response:
        with httpx.Client(timeout=_TIMEOUT, headers=_HEADERS, follow_redirects=True) as client:
            return client.get(url)

    def _extract(
        self,
        response: httpx.Response,
        content_type: str,
        source: Source,
        emitter: EventEmitter,
        parent_node: str,
    ) -> tuple[Any, str]:
        """Try to extract structured data from the response."""

        # JSON
        if "json" in content_type or "javascript" in content_type:
            try:
                data = response.json()
                emitter.step("Phase 3: Extraction", "Parsed as JSON", parent=parent_node)
                # Truncate large responses
                if isinstance(data, list) and len(data) > 50:
                    data = data[:50]
                return data, "REST API (JSON)"
            except Exception:
                pass

        # CSV/TSV
        if "csv" in content_type or "tab-separated" in content_type or response.text[:100].count(",") > 3:
            try:
                lines = response.text.strip().split("\n")
                if len(lines) > 1:
                    emitter.step(
                        "Phase 3: Extraction",
                        f"Parsed as CSV ({len(lines)} lines)",
                        parent=parent_node,
                    )
                    return {"format": "csv", "line_count": len(lines), "preview": lines[:10]}, "CSV download"
            except Exception:
                pass

        # XML
        if "xml" in content_type:
            emitter.step("Phase 3: Extraction", "Content is XML", parent=parent_node)
            return {"format": "xml", "size_bytes": len(response.content), "preview": response.text[:500]}, "XML response"

        # HTML -- try trafilatura extraction
        if "html" in content_type:
            try:
                import trafilatura
                extracted = trafilatura.extract(response.text)
                if extracted and len(extracted) > 50:
                    emitter.step("Phase 3: Extraction", "Extracted text from HTML via trafilatura", parent=parent_node)
                    return {"format": "text", "content": extracted[:5000]}, "HTML scrape (trafilatura)"
            except ImportError:
                pass

            # Fallback: BeautifulSoup for structured data
            try:
                from bs4 import BeautifulSoup
                soup = BeautifulSoup(response.text, "html.parser")
                tables = soup.find_all("table")
                if tables:
                    emitter.step(
                        "Phase 3: Extraction",
                        f"Found {len(tables)} table(s) in HTML",
                        parent=parent_node,
                    )
                    return {"format": "html_tables", "table_count": len(tables), "preview": str(tables[0])[:500]}, "HTML table scrape"
            except ImportError:
                pass

            emitter.step("Phase 3: Extraction", "HTML page, no structured data found", parent=parent_node)
            return {"format": "html", "preview": response.text[:1000]}, "HTML (raw)"

        # PDF
        if "pdf" in content_type:
            try:
                import pdfplumber
                pdf = pdfplumber.open(io.BytesIO(response.content))
                pages = []
                for i, page in enumerate(pdf.pages[:5]):
                    text = page.extract_text()
                    if text:
                        pages.append({"page": i + 1, "text": text[:2000]})
                pdf.close()
                if pages:
                    emitter.step(
                        "Phase 3: Extraction",
                        f"Extracted text from {len(pages)} PDF page(s)",
                        parent=parent_node,
                    )
                    return {"format": "pdf", "pages": pages}, "PDF extraction"
            except ImportError:
                pass

        # Binary / unknown
        emitter.step(
            "Phase 3: Extraction",
            f"Unknown content type: {content_type[:60]}",
            parent=parent_node,
        )
        return {"format": "unknown", "content_type": content_type, "size_bytes": len(response.content)}, "raw bytes"
