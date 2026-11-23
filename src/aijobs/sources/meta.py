"""Meta Careers.

The site publishes a sitemap of every open job; each job page carries a
schema.org JobPosting block. Pages are large and there is one per job, so
they are cached and only re-read every REFRESH_DAYS.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, to_utc_iso
from ._util import DetailCache, get

SITEMAP = "https://www.metacareers.com/jobsearch/sitemap.xml"
REFRESH_DAYS = 14
_LOC = re.compile(r"<loc>(https://www\.metacareers\.com/profile/job_details/(\d+)/?)</loc>")
_LD = re.compile(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', re.S)


def _posting(client: httpx.Client, url: str) -> dict | None:
    resp = get(client, url)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    for match in _LD.finditer(resp.text):
        data = json.loads(match.group(1))
        if data.get("@type") == "JobPosting":
            return data
    return None


def _bullets(value: str | None) -> str:
    """Meta separates list items with &nbsp; inside one string."""
    items = [html.unescape(i).strip() for i in (value or "").split("&nbsp;")]
    return "\n".join(f"- {i}" for i in items if i)


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, SITEMAP)
    resp.raise_for_status()
    urls = {job_id: url for url, job_id in _LOC.findall(resp.text)}
    if not urls:
        raise ValueError("Meta careers sitemap listed no jobs")

    cache = DetailCache("meta")

    def posting(item: tuple[str, str]) -> tuple[str, str, dict | None]:
        job_id, url = item
        data = cache.get_fresh(job_id, REFRESH_DAYS)
        if not data:
            data = _posting(client, url)
            if data:
                cache.set_dated(job_id, data)
        return job_id, url, data

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(posting, urls.items()))
    cache.save()

    missing = sum(1 for _, _, data in results if not data)
    if missing > len(results) * 0.05:
        raise ValueError(f"{missing} of {len(results)} Meta job pages had no job data")

    jobs = []
    for job_id, url, d in results:
        if not d:
            continue
        sections = [
            html.unescape(d.get("description") or "").strip(),
            "Responsibilities:\n" + _bullets(d.get("responsibilities")) if d.get("responsibilities") else "",
            "Qualifications:\n" + _bullets(d.get("qualifications")) if d.get("qualifications") else "",
        ]
        employment = employment_type_from_text((d.get("employmentType") or "").replace("_", " "))
        jobs.append(
            Job(
                source_id=job_id,
                title=html.unescape(d["title"]).strip(),
                url=url,
                locations=[p["name"] for p in d.get("jobLocation") or [] if p.get("name")],
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description="\n\n".join(s for s in sections if s),
                posted_at=to_utc_iso(d.get("datePosted")),
                raw=d,
            )
        )
    return jobs
