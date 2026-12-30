"""D. E. Shaw careers (www.deshaw.com/careers).

The careers page is a Next.js page whose embedded data (__NEXT_DATA__) holds
every open job with its full description, so one request covers the board.
`internalJobs` in the same data are hidden placeholders, not listed roles.
"""

from __future__ import annotations

import json
import re

import httpx

from ..models import Job, employment_type_from_text, html_to_text
from ._util import get

SITE = "https://www.deshaw.com"
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _description(d: dict) -> str:
    desc = d.get("jobDescription") or {}
    sections = [html_to_text(desc.get("websiteDescription"))]
    if desc.get("responsibilitiesHtml") or desc.get("responsibilities"):
        sections.append("What you'll do:\n" + html_to_text(desc.get("responsibilitiesHtml") or desc["responsibilities"]))
    people = desc.get("peopleWeAreLookingFor") or []
    if people:
        sections.append("Who we're looking for:\n" + "\n".join(f"- {html_to_text(p)}" for p in people))
    elif desc.get("peopleWeAreLookingForHtml"):
        sections.append("Who we're looking for:\n" + html_to_text(desc["peopleWeAreLookingForHtml"]))
    return "\n\n".join(s.strip() for s in sections if s and s.strip())


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, f"{SITE}/careers")
    resp.raise_for_status()
    match = _NEXT_DATA.search(resp.text)
    if not match:
        raise ValueError("D. E. Shaw careers page had no job data")
    props = json.loads(match.group(1))["props"]["pageProps"]
    if props.get("jobsFetchingError"):
        raise ValueError("D. E. Shaw careers page reported a job loading error")

    listed: dict[int, dict] = {}
    for entry in (props.get("regularJobs") or []) + (props.get("internships") or []):
        d = entry.get("data") or {}
        if d.get("activeOnJobsListing") and d.get("id"):
            listed[d["id"]] = d

    jobs = []
    for d in listed.values():
        meta = d.get("jobMetadata") or {}
        status = meta.get("workStatus") or d.get("status")
        employment = employment_type_from_text(status)
        headers = d.get("jobHeaders") or []
        categories = [c["name"] for c in d.get("jobCategory") or [] if c.get("name")]
        jobs.append(
            Job(
                source_id=str(d["id"]),
                title=d["displayName"].strip(),
                url=f"{SITE}/careers/{d['jobUrl'].lower()}",
                department=headers[0].title() if headers else None,
                team=(d.get("department") or {}).get("name") or (categories[0] if categories else None),
                locations=[loc["name"] for loc in meta.get("jobLocations") or [] if loc.get("name")],
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=_description(d),
                raw=d,
            )
        )
    return jobs
