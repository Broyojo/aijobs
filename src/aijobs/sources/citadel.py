"""Citadel and Citadel Securities careers (one site design, two domains).

`board` is the domain: "citadel.com" or "citadelsecurities.com". The open
opportunities page embeds every open job (title, locations, section, level,
publish time) in its Next.js payload; the description is on each job's own
page, alongside a schema.org JobPosting record. Job pages are cached by job id
and publish time, so only new or republished jobs are requested.

The sites sit behind Cloudflare, which now and then answers with a 403
challenge page; those requests are retried. robots.txt asks for a 10 second
crawl delay, so job pages are read one at a time with that pause (a first run
takes about 15 minutes per board; later runs only read new jobs).
"""

from __future__ import annotations

import json
import re
import time

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import DetailCache, get

CRAWL_DELAY = 10
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', re.S)
_LD_JSON = re.compile(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', re.S)


def _get(client: httpx.Client, url: str) -> httpx.Response:
    """GET, retrying Cloudflare's intermittent 403 challenge pages."""
    for attempt in range(6):
        resp = get(client, url)
        if resp.status_code != 403 or attempt == 5:
            return resp
        time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def _listing(page: str) -> list[dict]:
    flight = "".join(json.loads(f'"{chunk}"') for chunk in _FLIGHT.findall(page))
    at = flight.find('"careers":[')
    if at < 0:
        raise ValueError("no job list in the open opportunities page")
    careers, _ = json.JSONDecoder().raw_decode(flight, at + len('"careers":'))
    return careers


def _detail(page: str) -> dict | None:
    posting = None
    for block in _LD_JSON.findall(page):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            posting = data
    start = page.find('data-career-details-description="true"')
    if start < 0:
        return None
    end = min(i for i in (page.find("<button", start), page.find("</article>", start), len(page)) if i >= 0)
    body = page[page.find(">", start) + 1 : end]
    return {"posting": posting or {}, "description_html": body}


def _address(place: dict) -> str | None:
    a = place.get("address") or {}
    parts = [a.get("addressLocality"), a.get("addressRegion"), a.get("addressCountry")]
    text = ", ".join(p.strip().rstrip(",") for p in parts if p and p.strip())
    return text or None


def fetch(client: httpx.Client, board: str) -> list[Job]:
    site = f"https://www.{board}"
    resp = _get(client, f"{site}/careers/open-opportunities/")
    resp.raise_for_status()
    listed = {c["_id"]: c for c in _listing(resp.text) if c.get("href")}
    if not listed:
        raise ValueError(f"{board} open opportunities page listed no jobs")

    cache = DetailCache(f"citadel-{board}")
    results = []
    first_request = True
    for job_id, row in listed.items():
        key = f"{job_id}:{row.get('publishedAt', '')}"
        data = cache.get(key)
        if not data:
            if not first_request:
                time.sleep(CRAWL_DELAY)
            first_request = False
            resp = _get(client, f"{site}{row['href'].rstrip('/')}/")
            if resp.status_code == 404:
                results.append((row, None))
                continue
            resp.raise_for_status()
            data = _detail(resp.text)
            if data:
                cache.set(key, data)
        results.append((row, data))
    cache.save()
    missing = sum(1 for _, d in results if not d)
    if missing > len(results) * 0.05:
        raise ValueError(f"{missing} of {len(results)} {board} job pages had no job data")

    jobs = []
    for row, d in results:
        if not d:
            continue
        posting = d["posting"]
        level = row.get("experience") or ""
        employment = "intern" if "intern" in level.lower() else employment_type_from_text(posting.get("employmentType"))
        places = posting.get("jobLocation") or []
        if isinstance(places, dict):
            places = [places]
        locations = [a for a in map(_address, places) if a] or [
            loc["city"] for loc in row.get("locations") or [] if loc.get("city")
        ]
        sections = row.get("sections") or []
        jobs.append(
            Job(
                source_id=row["_id"].split("-com-", 1)[-1],
                title=row["title"].strip(),
                url=f"{site}{row['href'].rstrip('/')}/",
                department=", ".join(sections) or None,
                locations=locations,
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                # List items wrap their text in a <div>, which would put it on its own line.
                description=html_to_text(re.sub(r"<li([^>]*)>\s*<div>", r"<li\1>", d["description_html"])),
                posted_at=to_utc_iso(row.get("publishedAt")),
                raw={"listing": row, "posting": {k: v for k, v in posting.items() if k != "description"}},
            )
        )
    return jobs
