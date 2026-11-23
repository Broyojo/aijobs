"""Apple Jobs.

Search pages embed 20 jobs each as JSON, with only a summary; the full
description is on each job's own page. Job pages are cached and re-read
every REFRESH_DAYS.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, to_utc_iso
from ._util import DetailCache, get

SITE = "https://jobs.apple.com/en-us"
PAGE_SIZE = 20
REFRESH_DAYS = 14
_DATA = re.compile(r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\("(.*?)"\);', re.S)


def _loader_data(client: httpx.Client, url: str, **kwargs) -> dict | None:
    resp = get(client, url, **kwargs)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    match = _DATA.search(resp.text)
    if not match:
        return None
    return json.loads(json.loads(f'"{match.group(1)}"'))["loaderData"]


def fetch(client: httpx.Client, board: str) -> list[Job]:
    def search(page: int) -> dict:
        data = _loader_data(client, f"{SITE}/search", params={"page": page})
        if not data:
            raise ValueError(f"no job data on Apple search page {page}")
        return data["search"]

    first = search(1)
    total = first["totalRecords"]
    # A job open in several locations is listed once per location under the same
    # positionId; its own page names all of them, so keep one row per position.
    rows = list(first["searchResults"])
    with ThreadPoolExecutor(max_workers=6) as pool:
        for data in pool.map(search, range(2, -(-total // PAGE_SIZE) + 1)):
            rows += data["searchResults"]
    if len({r["id"] for r in rows}) < total * 0.95:
        raise ValueError(f"Apple jobs returned {len(rows)} of {total} listings")
    listed = {r["positionId"]: r for r in rows}

    cache = DetailCache("apple")

    def detail(row: dict) -> tuple[dict, dict | None]:
        data = cache.get_fresh(row["positionId"], REFRESH_DAYS)
        if not data:
            page = _loader_data(client, f"{SITE}/details/{row['positionId']}/{row['transformedPostingTitle']}")
            data = (page or {}).get("jobDetails", {}).get("jobsData")
            if data:
                for noise in ("translations", "localizations", "postingPostLocationData", "postingFooters"):
                    data.pop(noise, None)
                cache.set_dated(row["positionId"], data)
        return row, data

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(detail, listed.values()))
    cache.save()
    missing = sum(1 for _, d in results if not d)
    if missing > len(results) * 0.05:
        raise ValueError(f"{missing} of {len(results)} Apple job pages had no job data")

    jobs = []
    for row, d in results:
        if not d:
            continue
        sections = [
            d.get("jobSummary") or "",
            "Description:\n" + d["description"] if d.get("description") else "",
            "Minimum qualifications:\n" + d["minimumQualifications"] if d.get("minimumQualifications") else "",
            "Preferred qualifications:\n" + d["preferredQualifications"] if d.get("preferredQualifications") else "",
        ]
        teams = d.get("teamNames") or []
        jobs.append(
            Job(
                source_id=str(row["positionId"]),
                title=d["postingTitle"].strip(),
                url=f"{SITE}/details/{row['positionId']}/{row['transformedPostingTitle']}",
                department=teams[0] if teams else None,
                locations=[loc["name"] for loc in d.get("locations") or [] if loc.get("name")],
                workplace_type="remote" if d.get("homeOffice") else None,
                description="\n\n".join(s.strip() for s in sections if s.strip()),
                posted_at=to_utc_iso(d.get("postDateInGMT")),
                raw=d,
            )
        )
    return jobs
