import uuid

import httpx
from pydantic import AnyUrl

from app.schemas.context import (
    EvidenceSource,
    Portfolio,
    PortfolioRequest,
    PortfolioSource,
)


def _readme_excerpt(github: httpx.Client, repository: str) -> str:
    with github.stream(
        "GET", f"/repos/{repository}/readme",
        headers={"Accept": "application/vnd.github.raw+json", "Accept-Encoding": "identity"},
    ) as readme:
        if readme.status_code == 404:
            return ""
        readme.raise_for_status()
        chunk = next(readme.iter_bytes(chunk_size=8192), b"")
    return chunk.decode("utf-8-sig", errors="replace").replace("\0", "").strip()[:2000]


def read_portfolio(payload: PortfolioRequest) -> Portfolio:
    evidence: list[EvidenceSource] = []
    sources: list[PortfolioSource] = []
    with httpx.Client(base_url="https://api.github.com", timeout=5) as github:
        for repository_url in payload.repository_urls:
            repository = repository_url.removeprefix("https://github.com/")
            source = PortfolioSource(
                repository_url=repository_url, status="failed", evidence_ids=[], reason="provider_unavailable",
            )
            sources.append(source)
            try:
                metadata = github.get(f"/repos/{repository}")
                if metadata.status_code == 404:
                    source.status, source.reason = "unavailable", "not_found"
                    continue
                metadata.raise_for_status()
                if metadata.json()["private"] is not False:
                    source.status, source.reason = "unavailable", "not_public"
                    continue

                excerpt = _readme_excerpt(github, repository)
                if not excerpt:
                    source.status, source.reason = "unavailable", "missing_readme"
                    continue

                item = EvidenceSource(
                    evidence_id=uuid.uuid4(), source_url=AnyUrl(f"{repository_url}#readme"), title=repository,
                    excerpt=excerpt,
                )
                evidence.append(item)
                source.status, source.reason = "ready", None
                source.evidence_ids.append(item.evidence_id)
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                continue

    return Portfolio(evidence=evidence, sources=sources, topics=[item.title for item in evidence])
