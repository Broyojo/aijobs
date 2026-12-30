"""Uber Careers (jobs.uber.com).

The site's own search API returns every job, description included, in one
request when asked for a large enough page. Applications go through Uber's
Oracle Recruiting site, which uses the same job ids.
"""

from __future__ import annotations

import re

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso
from ._util import get

SITE = "https://jobs.uber.com"
APPLY = "https://iaziqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/UberCareers/jobs/preview/{id}/apply/email"
PAGE_SIZE = 1000

_HEAD = re.compile(r"<head>.*?</head>", re.S | re.I)
_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR"}
_RANGE = re.compile(
    r"(?:\b(?P<cur1>[A-Z]{3})\s*)?(?P<sym1>[$€£¥₹])?\s*(?P<low>\d[\d,.]*\d)(?:\s*(?:per|/)\s*(?:year|hour|month))?"
    r"\s*[-–]\s*"
    r"(?:\b(?P<cur2>[A-Z]{3})\s*)?(?P<sym2>[$€£¥₹])?\s*(?P<high>\d[\d,.]*\d)(?:\s*(?:per|/)\s*(?:year|hour|month))?"
)


def _number(text: str) -> float | None:
    # "302,000", "60.000" (dot as thousands separator), "45.50"
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def _pay(job: Job, text: str) -> None:
    """Uber states pay in prose, one range per city, e.g. "The base salary range for this role is
    USD $131,000 per year - USD $145,000 per year." Sales roles also give on-target earnings and an
    incentive target; only base pay ranges are kept, the widest span over all cities."""
    if not text:
        return
    job.comp_summary = text
    ranges = []
    for m in _RANGE.finditer(text):
        before = text[max(0, m.start() - 60) : m.start()].lower()
        if not re.search(r"base|hourly|pay rate|salary", before) or re.search(r"incentive|bonus|on-target|\bote\b", before.split("base")[-1]):
            continue
        low, high = _number(m["low"]), _number(m["high"])
        if low is None or high is None:
            continue
        currency = m["cur1"] or m["cur2"] or _SYMBOLS.get(m["sym1"] or m["sym2"] or "")
        after = text[m.end() : m.end() + 20].lower()
        interval = "hour" if "hour" in before[-25:] + m[0].lower() + after else "month" if "month" in m[0].lower() + after else "year"
        ranges.append((low, high, currency, interval))
    if not ranges:
        return
    currency, interval = ranges[0][2], ranges[0][3]
    same = [r for r in ranges if r[2] == currency and r[3] == interval]
    job.comp_min, job.comp_max = min(r[0] for r in same), max(r[1] for r in same)
    job.comp_currency, job.comp_interval = currency, interval


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = get(client, f"{SITE}/api/jobs/search/", params={"pagesize": PAGE_SIZE, "page": 1})
    resp.raise_for_status()
    data = resp.json()
    rows = list(data["jobs"])
    page = 1
    while len(rows) < data["totalJobs"] and page < data["totalPages"]:
        page += 1
        resp = get(client, f"{SITE}/api/jobs/search/", params={"pagesize": PAGE_SIZE, "page": page})
        resp.raise_for_status()
        rows += resp.json()["jobs"]
    if len({r["Id"] for r in rows}) < data["totalJobs"] * 0.95:
        raise ValueError(f"Uber jobs returned {len(rows)} of {data['totalJobs']} listings")

    jobs = {}
    for r in rows:
        teams = r.get("Teams") or []
        department = teams[0] if teams else None
        extra = (r.get("AdditionalText") or "").strip()
        team = extra[len(department) :].strip() if department and extra.startswith(department) else extra
        employment = employment_type_from_text(r.get("WorkPattern")) or employment_type_from_text(r.get("ContractType"))
        url = next((u["Url"] for u in r.get("Urls") or [] if u.get("IsDefault")), f"/en/jobs/{r['Id']}/")
        job = Job(
            source_id=str(r["Id"]),
            title=r["Title"].strip(),
            url=f"{SITE}{url}",
            apply_url=APPLY.format(id=r["Id"]),
            department=department,
            team=team or None,
            locations=list(dict.fromkeys(loc["Address"] for loc in r.get("Locations") or [] if loc.get("Address"))),
            workplace_type="remote" if r.get("Remote") else None,
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=html_to_text(_HEAD.sub("", r.get("Description") or "")),
            posted_at=to_utc_iso(r.get("DisplayDate")),
            raw=r,
        )
        salary = r.get("Salary") or {}
        _pay(job, html_to_text(salary.get("Description")))
        if salary.get("MinValue") or salary.get("MaxValue"):  # structured pay; empty on every job so far
            job.comp_min, job.comp_max = salary.get("MinValue"), salary.get("MaxValue")
            job.comp_currency = salary.get("Currency") or job.comp_currency
            job.comp_interval = (salary.get("Period") or "").lower() or job.comp_interval
        jobs[job.source_id] = job
    return list(jobs.values())
