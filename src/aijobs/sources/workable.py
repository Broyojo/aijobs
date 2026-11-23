from __future__ import annotations

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import get

URL = "https://apply.workable.com/api/v1/widget/accounts/{board}"


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, URL.format(board=board), params={"details": "true"})
    resp.raise_for_status()
    jobs = []
    for j in resp.json()["jobs"]:
        locations = [
            ", ".join(p for p in (loc.get("city"), loc.get("region"), loc.get("country")) if p)
            for loc in j.get("locations") or []
        ]
        employment = employment_type_from_text(j.get("employment_type"))
        jobs.append(
            Job(
                source_id=j["shortcode"],
                title=j["title"].strip(),
                url=j["url"],
                apply_url=j.get("application_url"),
                department=j.get("department") or None,
                team=j.get("function") or None,
                locations=[loc for loc in locations if loc],
                workplace_type="remote" if j.get("telecommuting") else None,
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description=html_to_text(j.get("description")),
                posted_at=to_utc_iso(j.get("published_on")),
                raw=j,
            )
        )
    return jobs
