"""Jibe (iCIMS) careers sites, e.g. careers.amd.com.

The board is the careers host. Its search API returns full job records,
descriptions included, 100 at a time, so there is no detail step.

Pay sits in numbered "tags" fields whose meaning each site configures. On
AMD's site, tags5/tags6 are the range the job page shows ("Hiring Target
Min/Max", US and Canada only) and tags2/tags3 an "expected salary range"
present on every job; the shown range is preferred.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import get

PAGE_SIZE = 100
_PAY = re.compile(r"^([A-Z]{3})\s*\D*?([\d,]+(?:\.\d+)?)\s*/\s*(\w+)")
_INTERVALS = {"yr": "year", "year": "year", "hr": "hour", "hour": "hour", "mo": "month", "month": "month"}


def _pay(value: list | None) -> tuple[str, float, str | None] | None:
    """Parse e.g. "USD $175,000.00/Yr." into (currency, amount, interval)."""
    match = _PAY.match((value or [""])[0].strip())
    if not match:
        return None
    amount = float(match.group(2).replace(",", ""))
    if amount <= 0:
        return None
    return match.group(1), amount, _INTERVALS.get(match.group(3).lower().rstrip("."))


def _location(d: dict) -> str | None:
    parts = [d.get("city"), d.get("state"), d.get("country")]
    text = ", ".join(p.strip() for p in parts if p and p.strip())
    return text or d.get("full_location") or d.get("location_name") or None


def fetch(client: httpx.Client, board: str) -> list[Job]:
    site = f"https://{board}"

    def page(n: int) -> dict:
        resp = get(
            client,
            f"{site}/api/jobs",
            params={"page": n, "limit": PAGE_SIZE, "sortBy": "relevance", "descending": "false", "internal": "false"},
        )
        resp.raise_for_status()
        return resp.json()

    first = page(1)
    total = first["totalCount"]
    rows = [j["data"] for j in first["jobs"]]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for data in pool.map(page, range(2, -(-total // PAGE_SIZE) + 1)):
            rows += [j["data"] for j in data["jobs"]]
    listed = {r["req_id"]: r for r in rows}
    if len(listed) < total * 0.95:
        raise ValueError(f"{board} returned {len(listed)} of {total} jobs")

    jobs = []
    for d in listed.values():
        description = html_to_text(d.get("description"))
        # Some sites split the posting into these fields; AMD's description
        # already contains the responsibilities and its qualifications are boilerplate.
        for extra in ("responsibilities", "qualifications"):
            text = html_to_text(d.get(extra))
            if text and text[:200] not in description:
                description += "\n\n" + text
        employment = employment_type_from_text(d.get("employment_type"))
        location = _location(d)
        categories = [c["name"] for c in d.get("categories") or [] if c.get("name")]
        job = Job(
            source_id=str(d["req_id"]),
            title=d["title"].strip(),
            url=f"{site}/careers-home/jobs/{d['slug']}",
            apply_url=d.get("apply_url"),
            department=d.get("department") or (categories[0] if categories else None),
            locations=[location] if location else [],
            workplace_type="remote" if "remote" in (d.get("location_name") or "").lower() else None,
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=description.strip(),
            posted_at=to_utc_iso(_iso(d.get("posted_date") or d.get("create_date"))),
            source_updated_at=to_utc_iso(_iso(d.get("update_date"))),
            raw={k: v for k, v in d.items() if k != "meta_data"},
        )
        shown = (_pay(d.get("tags5")), _pay(d.get("tags6")))
        low, high = shown if all(shown) else (_pay(d.get("tags2")), _pay(d.get("tags3")))
        if low and high and low[0] == high[0]:
            job.comp_currency, job.comp_min, job.comp_max = low[0], low[1], high[1]
            job.comp_interval = low[2]
            job.comp_summary = f"{low[0]} {low[1]:,.0f}-{high[1]:,.0f}" + (f" per {low[2]}" if low[2] else "")
        jobs.append(job)
    return jobs


def _iso(value: str | None) -> str | None:
    """Jibe dates end in "+0000", which fromisoformat only accepts from Python 3.11."""
    if not value:
        return None
    return re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", value)
