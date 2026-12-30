"""Radancy TalentBrew careers sites, e.g. careers.synopsys.com.

The board is the careers host. The search page's AJAX endpoint returns the
result list as HTML; each job's own page carries a schema.org JobPosting
(description, date, locations) plus a few labelled facts such as category and
hire type. Job pages are cached by job id and listed post date, so later runs
only load new or reposted jobs.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import DetailCache, get

PAGE_SIZE = 500
_TOTAL = re.compile(r'data-total-job-results="(\d+)"')
_ITEM = re.compile(r'<a[^>]+href="(/job/[^"]+/(\d+))"[^>]*>(.*?)(?=<a[^>]+href="/job/|\Z)', re.S)
_ITEM_DATE = re.compile(r'job-date-posted[^>]*>(?:\s*<[^>]+>[^<]*</[^>]+>)?\s*([^<]+)<')
_LD_JSON = re.compile(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.S)
_FACT = re.compile(r'<span class="[^"]*\bjob-info\b[^"]*">\s*<b>([^<]+)</b>\s*([^<]*)</span>')
_APPLY = re.compile(r'<a[^>]+class="[^"]*\bjob-apply\b[^"]*"[^>]+href="([^"]+)"|<a[^>]+href="([^"]+)"[^>]*>\s*Apply Now', re.S)


def _place(p: dict) -> str | None:
    a = p.get("address") or {}
    parts = [a.get("addressLocality"), a.get("addressRegion"), a.get("addressCountry")]
    return ", ".join(x.strip() for x in parts if x and x.strip()) or None


def _page_data(text: str) -> dict | None:
    posting = None
    for block in _LD_JSON.findall(text):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            posting = data
    if not posting:
        return None
    facts = {html.unescape(k).strip(): html.unescape(v).strip() for k, v in _FACT.findall(text)}
    apply = _APPLY.search(text)
    return {
        "posting": posting,
        "facts": facts,
        "apply_url": html.unescape(apply.group(1) or apply.group(2)) if apply else None,
    }


def fetch(client: httpx.Client, board: str) -> list[Job]:
    site = f"https://{board}"

    def search(page: int) -> str:
        resp = get(
            client,
            f"{site}/search-jobs/results",
            params={
                "ActiveFacetID": 0,
                "CurrentPage": page,
                "RecordsPerPage": PAGE_SIZE,
                "Distance": 50,
                "RadiusUnitType": 0,
                "Keywords": "",
                "Location": "",
                "ShowRadius": "False",
                "IsPagination": "False" if page == 1 else "True",
                "CustomFacetName": "",
                "FacetTerm": "",
                "FacetType": 0,
                "SearchResultsModuleName": "Search Results",
                "SearchFiltersModuleName": "Search Filters",
                "SortCriteria": 0,
                "SortDirection": 0,
                "SearchType": 5,
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        resp.raise_for_status()
        return resp.json()["results"]

    first = search(1)
    match = _TOTAL.search(first)
    if not match:
        raise ValueError(f"{board} search results had no job count")
    total = int(match.group(1))
    pages = [first]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pages += list(pool.map(search, range(2, -(-total // PAGE_SIZE) + 1)))
    listed: dict[str, tuple[str, str]] = {}
    for results in pages:
        for path, job_id, rest in _ITEM.findall(results):
            date = _ITEM_DATE.search(rest)
            listed.setdefault(job_id, (path, date.group(1).strip() if date else ""))
    if len(listed) < total * 0.95:
        raise ValueError(f"{board} search listed {len(listed)} of {total} jobs")

    cache = DetailCache(f"talentbrew-{board}")

    def detail(item: tuple[str, tuple[str, str]]) -> tuple[str, str, dict | None]:
        job_id, (path, date) = item
        key = f"{job_id}:{date}"
        data = cache.get(key)
        if not data:
            resp = get(client, f"{site}{path}")
            if resp.status_code == 404:
                return job_id, path, None
            resp.raise_for_status()
            data = _page_data(resp.text)
            if data:
                cache.set(key, data)
        return job_id, path, data

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(detail, listed.items()))
    cache.save()
    loaded = [r for r in results if r[2]]
    if len(loaded) < len(results) * 0.95:
        raise ValueError(f"{board}: only {len(loaded)} of {len(results)} job pages had job data")

    jobs = []
    for job_id, path, data in loaded:
        p, facts = data["posting"], data["facts"]
        places = p.get("jobLocation") or []
        if isinstance(places, dict):
            places = [places]
        hire = facts.get("Hire Type") or facts.get("Employment Type") or facts.get("Job Type")
        employment = employment_type_from_text(hire)
        location_type = (p.get("jobLocationType") or "").upper()
        jobs.append(
            Job(
                source_id=job_id,
                title=html.unescape(p.get("title") or "").strip(),
                url=p.get("url") or f"{site}{path}",
                apply_url=data.get("apply_url"),
                department=facts.get("Category") or None,
                locations=[loc for loc in (_place(x) for x in places) if loc],
                workplace_type="remote" if location_type == "TELECOMMUTE" else None,
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=html_to_text(p.get("description")),
                posted_at=to_utc_iso(p.get("datePosted")),
                raw=data,
            )
        )
    return jobs
