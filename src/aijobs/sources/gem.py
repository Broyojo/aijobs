from __future__ import annotations

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text
from ._util import get

URL = "https://api.gem.com/job_board/v0/{board}/job_posts/"


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, URL.format(board=board))
    resp.raise_for_status()
    jobs = []
    for j in resp.json():
        location = (j.get("location") or {}).get("name")
        departments = [d["name"] for d in j.get("departments") or [] if d.get("name")]
        employment = employment_type_from_text((j.get("employment_type") or "").replace("_", " "))
        jobs.append(
            Job(
                source_id=j["id"],
                title=j["title"].strip(),
                url=j["absolute_url"],
                department=departments[0] if departments else None,
                locations=[location] if location else [],
                workplace_type=workplace_from_text((j.get("location_type") or "").replace("in_office", "onsite")),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=j.get("content_plain") or html_to_text(j.get("content")),
                posted_at=to_utc_iso(j.get("first_published_at")),
                source_updated_at=to_utc_iso(j.get("updated_at")),
                raw=j,
            )
        )
    return jobs
