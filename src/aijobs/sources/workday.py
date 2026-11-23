"""Workday-hosted career sites.

`board` is "<host>/<tenant>/<site>", e.g.
"nvidia.wd5.myworkdayjobs.com/nvidia/NVIDIAExternalCareerSite".

The job list has no descriptions, so each job needs a second request; those
are cached and re-read every REFRESH_DAYS. A single query returns at most
2,000 jobs, so larger sites are fetched one facet value (e.g. one job family)
at a time.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text
from ._util import DetailCache, get

PAGE_SIZE = 20
QUERY_LIMIT = 2000
REFRESH_DAYS = 14


def fetch(client: httpx.Client, board: str) -> list[Job]:
    host, tenant, site = board.split("/")
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    headers = {"Accept": "application/json"}

    def page(args: tuple[dict, int]) -> dict:
        facets, offset = args
        body = {"appliedFacets": facets, "limit": PAGE_SIZE, "offset": offset, "searchText": ""}
        for attempt in range(6):
            try:
                resp = client.post(f"{api}/jobs", json=body, headers=headers)
            except httpx.TransportError:
                if attempt == 5:
                    raise
            else:
                if resp.status_code < 500 and resp.status_code != 429:
                    break
            time.sleep(2**attempt)
        resp.raise_for_status()
        return resp.json()

    first = page(({}, 0))
    total = first["total"]
    if total < QUERY_LIMIT:
        queries = [({}, total)]
    else:
        # Split on the first facet whose every value fits in one query.
        for facet in first.get("facets") or []:
            values = facet.get("values") or []
            if values and all("count" in v and v["count"] < QUERY_LIMIT for v in values):
                queries = [({facet["facetParameter"]: [v["id"]]}, v["count"]) for v in values]
                total = sum(v["count"] for v in values)
                break
        else:
            raise ValueError(f"Workday {tenant}: {total}+ jobs and no facet small enough to split on")

    requests = [(facets, offset) for facets, count in queries for offset in range(0, count, PAGE_SIZE)]
    postings: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for data in pool.map(page, requests):
            postings.update((r["externalPath"], r) for r in data.get("jobPostings") or [] if r.get("externalPath"))
    if len(postings) < total * 0.95:
        raise ValueError(f"Workday {tenant}: listed {len(postings)} of {total} jobs")

    cache = DetailCache(f"workday-{tenant}")

    def detail(path: str) -> dict | None:
        data = cache.get_fresh(path, REFRESH_DAYS)
        if not data:
            resp = get(client, api + path, headers=headers)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()["jobPostingInfo"]
            cache.set_dated(path, data)
        return data

    with ThreadPoolExecutor(max_workers=6) as pool:
        details = [d for d in pool.map(detail, postings) if d]
    cache.save()
    if len(details) < len(postings) * 0.95:
        raise ValueError(f"Workday {tenant}: only {len(details)} of {len(postings)} job pages loaded")

    jobs = []
    for d in details:
        locations = [d["location"]] if d.get("location") else []
        locations += [loc for loc in d.get("additionalLocations") or [] if loc not in locations]
        employment = employment_type_from_text(d.get("timeType"))
        jobs.append(
            Job(
                source_id=d.get("jobReqId") or d["id"],
                title=d["title"].strip(),
                url=d["externalUrl"],
                locations=locations,
                workplace_type=workplace_from_text(d.get("remoteType")),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=html_to_text(d.get("jobDescription")),
                posted_at=to_utc_iso(d.get("startDate")),
                raw=d,
            )
        )
    return jobs
