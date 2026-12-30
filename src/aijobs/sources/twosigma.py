"""Two Sigma careers (careers.twosigma.com, an Avature portal).

`board` is the portal's job list URL without the scheme:
"careers.twosigma.com/careers/OpenRoles". The list pages carry 10 jobs each
and no descriptions (the RSS feed ignores paging and stops at 20), so every
job's own page is read; pages are cached and re-read every REFRESH_DAYS.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, workplace_from_text
from ._util import DetailCache, get

PAGE_SIZE = 10
REFRESH_DAYS = 14
_JOB_LINK = re.compile(r'href="(https?://[^"]+/JobDetail/[^"]+/(\d+))"')
_FIELD = re.compile(
    r'<div class="article__content__view__field[^"]*">\s*'
    r'(?:<div class="article__content__view__field__label">(.*?)</div>\s*)?'
    r'<div class="article__content__view__field__value">(.*?)</div>\s*</div>',
    re.S,
)


def _text(value: str) -> str:
    return re.sub(r"\s+", " ", html_to_text(value)).strip()


def _parse(page: str) -> dict:
    """Split a job page into its labelled side fields and its description."""
    main_at = page.find("grid__item--main")
    side, main = (page[:main_at], page[main_at:]) if main_at >= 0 else ("", page)
    side = side[side.find("<main") :]
    fields = [(_text(label) if label else None, _text(value)) for label, value in _FIELD.findall(side)]
    end = main.find('<ul class="list list--links')
    body = main[main.find(">") + 1 : end if end >= 0 else None]
    return {"fields": fields, "description": html_to_text(body)}


def _locations(fields: list) -> list[str]:
    """Location fields read "NY New York" (region code, city), followed by an
    unlabelled country field; turn them into "New York, NY, United States"."""
    out = []
    for i, (label, value) in enumerate(fields):
        if label != "Location" or not value:
            continue
        country = fields[i + 1][1] if i + 1 < len(fields) and fields[i + 1][0] is None else ""
        for place in value.split(";"):
            place = place.strip()
            m = re.match(r"([A-Z]{2,3}) (.+)", place)
            parts = [m.group(2), m.group(1)] if m else [place]
            out.append(", ".join(p for p in parts + [country] if p))
    return out


def fetch(client: httpx.Client, board: str) -> list[Job]:
    host = board.split("/")[0]
    list_url = f"https://{board.rstrip('/')}/"
    listed: dict[str, str] = {}
    for offset in range(0, 10_000, PAGE_SIZE):
        resp = get(client, list_url, params={"jobRecordsPerPage": PAGE_SIZE, "jobOffset": offset})
        resp.raise_for_status()
        page = {job_id: url for url, job_id in _JOB_LINK.findall(resp.text)}
        if not page.keys() - listed.keys():
            break
        listed.update(page)
    if not listed:
        raise ValueError(f"{board} listed no jobs")

    cache = DetailCache("twosigma")

    def detail(item: tuple[str, str]) -> tuple[str, str, dict | None]:
        job_id, url = item
        data = cache.get_fresh(job_id, REFRESH_DAYS)
        if not data:
            resp = get(client, url)
            if resp.status_code == 404:
                return job_id, url, None
            resp.raise_for_status()
            data = _parse(resp.text)
            if not data["fields"] or not data["description"]:
                return job_id, url, None
            cache.set_dated(job_id, data)
        return job_id, url, data

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(detail, listed.items()))
    cache.save()
    missing = sum(1 for *_, d in results if not d)
    if missing > len(results) * 0.05:
        raise ValueError(f"{missing} of {len(results)} {board} job pages had no job data")

    jobs = []
    for job_id, url, d in results:
        if not d:
            continue
        fields = d["fields"]
        labelled = {label: value for label, value in fields if label}
        level = labelled.get("Experience Level") or ""
        employment = "intern" if "intern" in level.lower() else employment_type_from_text(labelled.get("Employment Type"))
        title = fields[0][1] if fields[0][0] is None else url.rsplit("/", 2)[-2].replace("-", " ")
        jobs.append(
            Job(
                source_id=job_id,
                title=title,
                url=url,
                department=labelled.get("Function"),
                team=labelled.get("Business"),
                locations=_locations(fields),
                workplace_type=workplace_from_text(labelled.get("Workplace Type")),
                employment_type=employment,
                employment_type_source="ats" if employment else None,
                apply_url=f"https://{host}/careers/Login?jobId={job_id}",
                description=re.sub(r"^Position Summary\s*", "", d["description"]),
                raw={"id": job_id, **labelled, "fields": fields},
            )
        )
    return jobs
