"""DirectEmployers (jobsyn) microsites, e.g. jobs.sw.siemens.com.

The board is the microsite host. The shared search API picks the site from the
x-origin header and returns full jobs, descriptions in Markdown included, at
most ten per page; there is no detail step.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, to_utc_iso, workplace_from_text
from ._util import get

API = "https://prod-search-api.jobsyn.org/api/v1/solr/search"
PAGE_SIZE = 10  # the API's cap
_JOB_TYPE = re.compile(r"\*\*Job Type:\*\*\s*([^\n]+)")


def _text(markdown: str | None) -> str:
    text = (markdown or "").replace("**", "").replace("\\#", "#").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def fetch(client: httpx.Client, board: str) -> list[Job]:
    def page(n: int) -> dict:
        resp = get(client, API, params={"page": n, "num_items": PAGE_SIZE}, headers={"x-origin": board})
        resp.raise_for_status()
        return resp.json()

    first = page(1)
    total = first["pagination"]["total"]
    rows = list(first["jobs"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for data in pool.map(page, range(2, first["pagination"]["total_pages"] + 1)):
            rows += data["jobs"]
    listed = {r["guid"]: r for r in rows}
    if len(listed) < total * 0.95:
        raise ValueError(f"{board} search returned {len(listed)} of {total} jobs")

    jobs = []
    for guid, d in listed.items():
        try:
            other = json.loads(d.get("other") or "{}")
        except ValueError:
            other = {}
        if not isinstance(other, dict):
            other = {}
        job_type = _JOB_TYPE.search(d.get("description") or "")
        employment = employment_type_from_text(job_type.group(1)) if job_type else None
        location = d.get("location_exact") or ""
        title = d.get("title_exact") or ""
        jobs.append(
            Job(
                source_id=guid,
                title=title.strip(),
                url=f"https://{board}/{_slug(location) or 'none'}/{d.get('title_slug') or _slug(title)}/{guid}/job/",
                department=d.get("job_category") or None,
                locations=[location] if location else [],
                workplace_type=workplace_from_text(other.get("work_type"))
                or ("remote" if re.match(r"(virtual|remote)\b", location, re.I) else None),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=_text(d.get("description")),
                posted_at=to_utc_iso(d.get("date_new") or d.get("date_added")),
                source_updated_at=to_utc_iso(d.get("date_updated")),
                raw=d,
            )
        )
    return jobs
