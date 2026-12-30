"""Rippling ATS job boards (ats.rippling.com/{board}).

The board list has one row per job and location, with no description; each
job's own endpoint has the description, all locations, employment type and
pay. Boards are small, so details are fetched on every run.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import get

API = "https://api.rippling.com/platform/api/ats/v1/board/{board}/jobs"


def _description(d: dict) -> str:
    desc = d.get("description") or {}
    if isinstance(desc, str):
        return html_to_text(desc)
    # "role" is the posting itself; "company" is the board's shared blurb.
    parts = [html_to_text(desc.get("role")), html_to_text(desc.get("company"))]
    return "\n\n".join(p for p in parts if p)


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, API.format(board=board))
    resp.raise_for_status()
    rows: dict[str, dict] = {}
    for row in resp.json():
        rows.setdefault(row["uuid"], row)

    def detail(uuid: str) -> dict | None:
        resp = get(client, f"{API.format(board=board)}/{uuid}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        details = list(pool.map(detail, rows))

    jobs = []
    for (uuid, row), d in zip(rows.items(), details):
        if not d:
            continue
        locations = d.get("workLocations") or [
            r["workLocation"]["label"] for r in [row] if (r.get("workLocation") or {}).get("label")
        ]
        dept = d.get("department") or {}
        etype = d.get("employmentType") or {}
        employment = employment_type_from_text(etype.get("id") or etype.get("label"))
        remote = [loc for loc in locations if "remote" in loc.lower()]
        job = Job(
            source_id=uuid,
            title=(d.get("name") or row["name"]).strip(),
            url=d.get("url") or row["url"],
            department=dept.get("base_department") or dept.get("name") or (row.get("department") or {}).get("label"),
            team=dept.get("name") if dept.get("name") != dept.get("base_department") else None,
            locations=locations,
            workplace_type="remote" if remote and len(remote) == len(locations) else None,
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=_description(d),
            posted_at=to_utc_iso(d.get("createdOn")),
            raw={k: v for k, v in d.items() if k not in ("activeJobApplication", "board")},
        )
        pay = d.get("payRangeDetails") or []
        if pay:
            p = pay[0]
            job.comp_min, job.comp_max = p.get("rangeStart"), p.get("rangeEnd")
            job.comp_currency = p.get("currency")
            job.comp_interval = (p.get("frequency") or "").lower() or None
            job.comp_summary = "; ".join(
                f"{x.get('location')}: {x.get('currency')} {x.get('rangeStart'):,.0f}-{x.get('rangeEnd'):,.0f}"
                f" per {(x.get('frequency') or '').lower()}"
                for x in pay
                if x.get("rangeStart") is not None and x.get("rangeEnd") is not None
            ) or None
        jobs.append(job)
    return jobs
