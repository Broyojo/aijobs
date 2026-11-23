from __future__ import annotations

import httpx

from ..models import Job, html_to_text, to_utc_iso, workplace_from_text

URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"
_EMPLOYMENT = {
    "FullTime": "full_time",
    "PartTime": "part_time",
    "Intern": "intern",
    "Contract": "contract",
    "Temporary": "temporary",
}


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = client.get(URL.format(board=board), params={"includeCompensation": "true"})
    resp.raise_for_status()
    jobs = []
    for j in resp.json()["jobs"]:
        if j.get("isListed") is False:
            continue
        locations = [j["location"]] if j.get("location") else []
        locations += [s["location"] for s in j.get("secondaryLocations") or [] if s.get("location")]
        workplace = workplace_from_text(j.get("workplaceType"))
        if not workplace and j.get("isRemote"):
            workplace = "remote"
        employment = _EMPLOYMENT.get(j.get("employmentType") or "")

        job = Job(
            source_id=j["id"],
            title=j["title"].strip(),
            url=j["jobUrl"],
            apply_url=j.get("applyUrl"),
            department=j.get("department"),
            team=j.get("team"),
            locations=locations,
            workplace_type=workplace,
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
            posted_at=to_utc_iso(j.get("publishedAt")),
            raw=j,
        )
        comp = j.get("compensation") or {}
        job.comp_summary = comp.get("compensationTierSummary") or None
        for c in comp.get("summaryComponents") or []:
            if c.get("compensationType") == "Salary":
                job.comp_min, job.comp_max = c.get("minValue"), c.get("maxValue")
                job.comp_currency = c.get("currencyCode")
                interval = (c.get("interval") or "").split()
                job.comp_interval = interval[-1].lower() if interval else None
                break
        jobs.append(job)
    return jobs
