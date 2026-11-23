from __future__ import annotations

import re

import httpx

from ..models import (
    Job,
    employment_type_from_text,
    html_to_text,
    to_utc_iso,
    unescape_html,
    workplace_from_text,
)

URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
_EMPLOYMENT_FIELD = re.compile(r"employment|job type|time type|worker type|commitment", re.I)
_WORKPLACE_FIELD = re.compile(r"location type|workplace|remote", re.I)


def _meta_value(value: object) -> str | None:
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    return str(value) if value not in (None, "") else None


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = client.get(URL.format(board=board), params={"content": "true", "pay_transparency": "true"})
    resp.raise_for_status()
    jobs = []
    for j in resp.json()["jobs"]:
        offices = [o["name"] for o in j.get("offices") or [] if o.get("name")]
        location = (j.get("location") or {}).get("name")
        # The location string is what the company displays; offices are a fallback.
        locations = [p.strip() for p in re.split(r"[|;]", location) if p.strip()] if location else offices
        departments = [d["name"] for d in j.get("departments") or [] if d.get("name")]

        job = Job(
            source_id=str(j["id"]),
            title=j["title"].strip(),
            url=j["absolute_url"],
            department=departments[0] if departments else None,
            locations=locations,
            description=html_to_text(unescape_html(j.get("content"))),
            posted_at=to_utc_iso(j.get("first_published")),
            source_updated_at=to_utc_iso(j.get("updated_at")),
            raw=j,
        )
        # Greenhouse has no standard employment or workplace field; companies add
        # their own custom metadata, so look for fields that are named like one.
        for m in j.get("metadata") or []:
            name, value = m.get("name") or "", _meta_value(m.get("value"))
            if not value:
                continue
            if _EMPLOYMENT_FIELD.search(name) and not job.employment_type:
                job.employment_type = employment_type_from_text(value)
                job.employment_type_source = "ats" if job.employment_type else None
            elif _WORKPLACE_FIELD.search(name) and not job.workplace_type:
                job.workplace_type = workplace_from_text(value)
        if not job.workplace_type and location and "remote" in location.lower():
            job.workplace_type = "remote"

        ranges = j.get("pay_input_ranges") or []
        if ranges:
            r = ranges[0]
            if r.get("min_cents") is not None:
                job.comp_min = r["min_cents"] / 100
            if r.get("max_cents") is not None:
                job.comp_max = r["max_cents"] / 100
            job.comp_currency = r.get("currency_type")
            job.comp_summary = (r.get("title") or "").strip(": ") or None
        jobs.append(job)
    return jobs
