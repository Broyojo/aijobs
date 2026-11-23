"""Microsoft Careers (hosted on Eightfold).

The search endpoint is heavily rate limited, so the list of open jobs comes
from the site's sitemap instead (one request). Each job's details come from
the position endpoint, cached by job id and the sitemap's last-modified time
so later runs only request new or changed postings.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text
from ._util import DetailCache, get

SITE = "https://apply.careers.microsoft.com"
_ENTRY = re.compile(r"<loc>[^<]*/careers/job/(\d+)[^<]*</loc>(?:(?!</url>).)*?<lastmod>([^<]+)</lastmod>", re.S)
_ANY_JOB = re.compile(r"/careers/job/(\d+)")


def _first(value) -> str | None:
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _workplace(d: dict) -> str | None:
    """Microsoft marks every job "onsite"; the real answer is in its work-site text,
    e.g. "3 days / week in-office" or "0 days / week in-office – remote"."""
    site = (_first(d.get("efcustomTextWorkSite")) or "").lower()
    if "remote" in site:
        return "remote"
    if "days / week" in site or "day / week" in site:
        return "hybrid"
    if "on-site" in site:
        return "onsite"
    return workplace_from_text(d.get("workLocationOption"))


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, f"{SITE}/careers/sitemap.xml", params={"domain": board})
    resp.raise_for_status()
    modified = dict(_ENTRY.findall(resp.text))
    ids = sorted(set(_ANY_JOB.findall(resp.text)))
    if not ids:
        raise ValueError("Microsoft careers sitemap listed no jobs")

    cache = DetailCache(f"microsoft-{board}")

    def detail(job_id: str) -> dict | None:
        key = f"{job_id}:{modified.get(job_id, '')}"
        cached = cache.get(key)
        if cached:
            return cached
        resp = get(client, f"{SITE}/api/pcsx/position_details", params={"position_id": job_id, "domain": board, "hl": "en"})
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()["data"]
        data.pop("positionExtraDetails", None)  # promotional videos, identical on every job
        data.pop("positionUserActions", None)
        cache.set(key, data)
        return data

    with ThreadPoolExecutor(max_workers=3) as pool:
        details = [d for d in pool.map(detail, ids) if d]
    cache.save()
    if len(details) < len(ids) * 0.95:
        raise ValueError(f"Microsoft careers: only {len(details)} of {len(ids)} job pages loaded")

    jobs = []
    for d in details:
        employment = employment_type_from_text(_first(d.get("efcustomTextEmploymentType")))
        jobs.append(
            Job(
                source_id=str(d["id"]),
                title=d["name"].strip(),
                url=d.get("publicUrl") or f"{SITE}{d['positionUrl']}",
                department=d.get("department"),
                team=_first(d.get("efcustomTextTaDisciplineName")),
                locations=d.get("locations") or [],
                workplace_type=_workplace(d),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=html_to_text(d.get("jobDescription")),
                posted_at=to_utc_iso(d["creationTs"] * 1000) if d.get("creationTs") else None,
                source_updated_at=to_utc_iso(d["postedTs"] * 1000) if d.get("postedTs") else None,
                raw=d,
            )
        )
    return jobs
