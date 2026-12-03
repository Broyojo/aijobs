"""ByteDance and TikTok careers sites.

Both run the same job-search service. The search endpoint returns full job
records (description and requirements included), paged by offset. `board`
picks the site: "bytedance" (the international site, jobs.bytedance.com/en)
or "tiktok" (lifeattiktok.com).
"""

from __future__ import annotations

import time

import httpx

from ..models import Job, employment_type_from_text

PATH = "/api/v1/public/supplier/search/job/posts"
SITES = {
    # board: (search endpoint, website-path header, job page URL)
    "bytedance": ("https://jobs.bytedance.com" + PATH, "en", "https://jobs.bytedance.com/en/position/{id}/detail"),
    "tiktok": ("https://api.lifeattiktok.com" + PATH, "tiktok", "https://lifeattiktok.com/search/{id}"),
}
PAGE_SIZE = 100


def _page(client: httpx.Client, url: str, site: str, offset: int) -> dict:
    body = {
        "keyword": "",
        "limit": PAGE_SIZE,
        "offset": offset,
        "recruitment_id_list": [],
        "job_category_id_list": [],
        "subject_id_list": [],
        "location_code_list": [],
        "tag_id_list": [],
    }
    headers = {"website-path": site, "accept-language": "en-US", "user-agent": "Mozilla/5.0"}
    for attempt in range(6):
        try:
            resp = client.post(url, json=body, headers=headers)
        except httpx.TransportError:
            if attempt == 5:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 5:
            time.sleep(min(2 ** (attempt + 1), 30))
            continue
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 0:
            raise ValueError(f"{site} job search returned code {data.get('code')}")
        return data["data"]
    raise AssertionError("unreachable")


def _name(node: dict | None) -> str | None:
    return (node or {}).get("en_name") or (node or {}).get("name")


def _location(city: dict | None) -> str | None:
    """'San Jose, California, United States of America' from the nested city record."""
    parts = []
    while city:
        name = _name(city)
        if name and name not in parts:
            parts.append(name)
        city = city.get("parent")
    return ", ".join(parts) or None


def fetch(client: httpx.Client, board: str) -> list[Job]:
    url, site, page_url = SITES[board]
    first = _page(client, url, site, 0)
    expected = first["count"]
    rows = {j["id"]: j for j in first["job_post_list"]}
    for offset in range(PAGE_SIZE, expected, PAGE_SIZE):
        rows.update((j["id"], j) for j in _page(client, url, site, offset)["job_post_list"])
    if len(rows) < expected * 0.95:
        raise ValueError(f"{board} job search returned {len(rows)} of {expected} jobs")

    jobs = []
    for j in rows.values():
        sections = [
            (j.get("description") or "").strip(),
            "Requirements:\n" + j["requirement"].strip() if (j.get("requirement") or "").strip() else "",
        ]
        employment = employment_type_from_text(_name(j.get("recruit_type")))
        location = _location(j.get("city_info"))
        jobs.append(
            Job(
                source_id=str(j["id"]),
                title=j["title"].strip(),
                url=page_url.format(id=j["id"]),
                department=_name(j.get("job_category")),
                team=_name(j.get("job_subject")),
                locations=[location] if location else [],
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                description="\n\n".join(s for s in sections if s),
                raw=j,
            )
        )
    return jobs
