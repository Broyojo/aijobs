from __future__ import annotations

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text

URL = "https://api.lever.co/v0/postings/{board}"


def fetch(client: httpx.Client, board: str) -> list[Job]:
    resp = client.get(URL.format(board=board), params={"mode": "json"})
    resp.raise_for_status()
    jobs = []
    for j in resp.json():
        cats = j.get("categories") or {}
        locations = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        employment = employment_type_from_text(cats.get("commitment"))

        sections = [j.get("descriptionPlain") or ""]
        for item in j.get("lists") or []:
            sections.append(f"{item.get('text', '')}\n{html_to_text(item.get('content'))}")
        sections.append(j.get("additionalPlain") or "")

        job = Job(
            source_id=j["id"],
            title=j["text"].strip(),
            url=j["hostedUrl"],
            apply_url=j.get("applyUrl"),
            department=cats.get("department"),
            team=cats.get("team"),
            locations=locations,
            workplace_type=workplace_from_text(j.get("workplaceType")),
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description="\n\n".join(s.strip() for s in sections if s.strip()),
            posted_at=to_utc_iso(j.get("createdAt")),
            raw=j,
        )
        salary = j.get("salaryRange") or {}
        if salary:
            job.comp_min, job.comp_max = salary.get("min"), salary.get("max")
            job.comp_currency = salary.get("currency")
            interval = (salary.get("interval") or "").lower()
            job.comp_interval = interval.replace("per-", "").replace("-salary", "") or None
        jobs.append(job)
    return jobs
