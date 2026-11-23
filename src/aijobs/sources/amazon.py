"""Amazon Jobs.

The search endpoint returns full job records but stops at 10,000 results per
query, and Amazon lists more than that, so the fetch goes one job category
at a time (each is well under the limit).
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import httpx

from ..models import Job, employment_type_from_text, html_to_text
from ._util import get

SITE = "https://www.amazon.jobs"
SEARCH = f"{SITE}/en/search.json"
PAGE_SIZE = 100
QUERY_LIMIT = 10_000


def _search(client: httpx.Client, params: dict) -> dict:
    resp = get(client, SEARCH, params=params)
    resp.raise_for_status()
    return resp.json()


def _date(value: str | None) -> str | None:
    try:
        return datetime.strptime(value or "", "%B %d, %Y").strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return None


def _locations(j: dict) -> list[str]:
    names = []
    for item in j.get("locations") or []:
        loc = json.loads(item) if isinstance(item, str) else item
        name = loc.get("normalizedLocation") or loc.get("location")
        if name and name not in names:
            names.append(name)
    return names or ([j["normalized_location"]] if j.get("normalized_location") else [])


def fetch(client: httpx.Client, board: str) -> list[Job]:
    facets = _search(client, {"result_limit": 10, "offset": 0, "facets[]": "category"})
    categories = [(name, count) for c in facets["facets"]["category_facet"] for name, count in c.items()]
    expected = sum(count for _, count in categories)
    requests = []
    for name, count in categories:
        if count > QUERY_LIMIT:
            raise ValueError(f"Amazon category {name!r} has {count} jobs, over the per-query limit")
        requests += [
            {"result_limit": PAGE_SIZE, "offset": offset, "category[]": name, "sort": "recent"}
            for offset in range(0, count, PAGE_SIZE)
        ]

    rows: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for data in pool.map(lambda p: _search(client, p), requests):
            rows.update((j["id_icims"], j) for j in data["jobs"])
    if len(rows) < expected * 0.95:
        raise ValueError(f"Amazon jobs returned {len(rows)} of {expected} jobs")

    jobs = []
    for j in rows.values():
        sections = [
            html_to_text(j.get("description")),
            "Basic qualifications:\n" + html_to_text(j.get("basic_qualifications")) if j.get("basic_qualifications") else "",
            "Preferred qualifications:\n" + html_to_text(j.get("preferred_qualifications")) if j.get("preferred_qualifications") else "",
        ]
        employment = "intern" if j.get("is_intern") else employment_type_from_text(j.get("job_schedule_type"))
        business = j.get("business_category")
        jobs.append(
            Job(
                source_id=str(j["id_icims"]),
                title=j["title"].strip(),
                url=SITE + j["job_path"],
                apply_url=j.get("url_next_step"),
                department=j.get("job_category"),
                team=business if business and business != "no-business-category" else None,
                locations=_locations(j),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description="\n\n".join(s for s in sections if s),
                posted_at=_date(j.get("posted_date")),
                raw=j,
            )
        )
    return jobs
