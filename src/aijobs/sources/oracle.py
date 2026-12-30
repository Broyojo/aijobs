"""Oracle Recruiting Cloud (Oracle Fusion HCM "Candidate Experience") career sites.

`board` is "<host>/<siteNumber>", e.g. "jpmc.fa.oraclecloud.com/CX_1001".

The search endpoint pages through every posting (at most 200 per request) but
has only a one-line summary, so each job's description comes from the detail
endpoint, one request per job. Those are cached by job id and posting date and
re-read every REFRESH_DAYS.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text
from ._util import DetailCache, get

PAGE_SIZE = 200
REFRESH_DAYS = 14
_AMOUNT = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)")


def _pay(job: Job, flex: list[dict]) -> None:
    """Some sites (JPMorgan) put US pay in a flex field, e.g. "Palo Alto,CA $171,000.00-$260,000.00"."""
    for field in flex:
        prompt = (field.get("Prompt") or "").lower()
        value = field.get("Value") or ""
        if not ("pay" in prompt or "salary" in prompt) or not value:
            continue
        amounts = [float(a.replace(",", "")) for a in _AMOUNT.findall(value)]
        job.comp_summary = value.strip()
        if amounts:
            job.comp_min, job.comp_max = min(amounts), max(amounts)
            job.comp_currency = "USD"
            job.comp_interval = "hour" if job.comp_max < 1000 else "year"
        return


def fetch(client: httpx.Client, board: str) -> list[Job]:
    host, site = board.split("/")
    api = f"https://{host}/hcmRestApi/resources/latest"

    def page(offset: int) -> dict:
        finder = f"findReqs;siteNumber={site},limit={PAGE_SIZE},offset={offset},sortBy=POSTING_DATES_DESC"
        resp = get(
            client,
            f"{api}/recruitingCEJobRequisitions",
            params={"onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": finder},
        )
        resp.raise_for_status()
        return resp.json()["items"][0]

    first = page(0)
    total = first["TotalJobsCount"]
    rows = list(first["requisitionList"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for data in pool.map(page, range(PAGE_SIZE, total, PAGE_SIZE)):
            rows += data["requisitionList"]
    listed = {r["Id"]: r for r in rows}
    if len(listed) < total * 0.95:
        raise ValueError(f"Oracle {board}: search returned {len(listed)} of {total} jobs")

    cache = DetailCache(f"oracle-{host.split('.')[0]}")

    def detail(row: dict) -> tuple[dict, dict | None]:
        key = f"{row['Id']}:{row.get('PostedDate') or ''}"
        data = cache.get_fresh(key, REFRESH_DAYS)
        if not data:
            resp = get(
                client,
                f"{api}/recruitingCEJobRequisitionDetails",
                params={"expand": "all", "onlyData": "true", "finder": f'ById;Id="{row["Id"]}",siteNumber={site}'},
            )
            if resp.status_code == 404:
                return row, None
            resp.raise_for_status()
            items = resp.json().get("items") or []
            if not items:
                return row, None
            data = items[0]
            data.pop("media", None)
            cache.set_dated(key, data)
        return row, data

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(detail, listed.values()))
    cache.save()
    missing = sum(1 for _, d in results if not d)
    if missing > len(results) * 0.05:
        raise ValueError(f"Oracle {board}: {missing} of {len(results)} job details failed to load")

    jobs = []
    for row, d in results:
        if not d:
            continue
        sections = [
            d.get("ExternalDescriptionStr"),
            d.get("ExternalResponsibilitiesStr"),
            d.get("ExternalQualificationsStr"),
            d.get("OrganizationDescriptionStr"),
        ]
        locations = [d.get("PrimaryLocation") or row.get("PrimaryLocation")]
        locations += [loc.get("Name") for loc in d.get("secondaryLocations") or row.get("secondaryLocations") or []]
        employment = employment_type_from_text(d.get("JobSchedule")) or employment_type_from_text(d.get("JobType"))
        job = Job(
            source_id=str(row["Id"]),
            title=(d.get("Title") or row["Title"]).strip(),
            url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{row['Id']}",
            apply_url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{row['Id']}/apply/email",
            department=d.get("BusinessUnit") or d.get("Department") or d.get("Organization"),
            team=d.get("Category") or row.get("JobFamily"),
            locations=list(dict.fromkeys(loc for loc in locations if loc)),
            workplace_type=workplace_from_text(d.get("WorkplaceType") or row.get("WorkplaceType")),
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description="\n\n".join(html_to_text(s) for s in sections if s and s.strip()),
            posted_at=to_utc_iso(d.get("ExternalPostedStartDate") or row.get("PostedDate")),
            raw=d,
        )
        _pay(job, d.get("requisitionFlexFields") or [])
        jobs.append(job)
    return jobs
