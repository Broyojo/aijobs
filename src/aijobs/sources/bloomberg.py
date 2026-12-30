"""Bloomberg Careers (an Avature site).

`board` is "<host>/<portal>": "bloomberg.avature.net/careers". Other Avature
sites lay out their pages differently, so this is Bloomberg's adapter only.

Avature has no JSON API. The search pages list 12 jobs each, with title and
location. Each job's own page has the description and labelled fields
(business area, ref #), so it takes one request per job; those pages are
cached and re-read every REFRESH_DAYS. Neither shows a posting date (the
site's RSS feed has one, but only for a fixed 20 jobs; it ignores paging).
"""

from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, workplace_from_text
from ._util import DetailCache, get

REFRESH_DAYS = 14
SEARCH_PAGE = 12  # fixed by the site

_TOTAL = re.compile(r'aria-label="(\d+) results?"')
_RESULT_ARTICLE = re.compile(r'<article class="article article--result"[^>]*>(.*?)</article>', re.S)
_RESULT_LINK = re.compile(r'<a class="link" href="(?P<url>https://[^"]+/JobDetail/[^"]*?/(?P<id>\d+))">\s*(?P<title>.*?)\s*</a>', re.S)
_RESULT_LOCATION = re.compile(r'<span class="list-item-location">\s*(.*?)\s*</span>', re.S)
_ARTICLE = re.compile(r'<article class="article article--details[^"]*"[^>]*>(.*?)</article>', re.S)
_FIELD = re.compile(
    r'<div class="article__content__view__field__label">\s*(.*?)\s*</div>\s*'
    r'<div class="article__content__view__field__value">\s*(.*?)\s*</div>',
    re.S,
)
_VALUE = re.compile(r'<div class="article__content__view__field__value">(.*)</div>', re.S)
_HEADER = re.compile(r'<h2 class="article__header__text__title[^"]*">\s*(.*?)\s*</h2>', re.S)
_PAY = re.compile(
    r"(?:Salary|Pay) Range\s*[=:]\s*([\d,.]+)\s*-\s*([\d,.]+)\s*([A-Z]{3})\s*(Annual|Annually|Hourly|Monthly)?", re.I
)


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment)).replace("\xa0", " ").strip()


def _parse_detail(page: str) -> dict:
    """Pull the labelled fields and rich-text sections out of a job page."""
    fields: dict[str, str] = {}
    sections: list[str] = []
    title = None
    for article in _ARTICLE.findall(page):
        labelled = _FIELD.findall(article)
        if labelled:
            for label, value in labelled:
                fields[_text(label)] = re.sub(r"\s+", " ", _text(value))
            continue
        value = _VALUE.search(article)
        if not value:
            continue
        header = _HEADER.search(article)
        if "field--rich-text" in article or header:
            sections.append(str(value.group(1)))
        elif title is None:
            title = re.sub(r"\s+", " ", _text(value.group(1)))
    return {"title": title, "fields": fields, "sections": sections}


def fetch(client: httpx.Client, board: str) -> list[Job]:
    host, portal = board.split("/")
    base = f"https://{host}/{portal}"

    def search(offset: int) -> str:
        resp = get(client, f"{base}/SearchJobs/", params={"jobRecordsPerPage": SEARCH_PAGE, "jobOffset": offset})
        resp.raise_for_status()
        return resp.text

    first = search(0)
    match = _TOTAL.search(first)
    if not match:
        raise ValueError(f"Avature {board}: no result count on the search page")
    total = int(match.group(1))
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = [first, *pool.map(search, range(SEARCH_PAGE, total, SEARCH_PAGE))]

    listed: dict[str, dict] = {}
    for page in pages:
        for article in _RESULT_ARTICLE.findall(page):
            link = _RESULT_LINK.search(article)
            if not link:
                continue
            location = _RESULT_LOCATION.search(article)
            listed[link["id"]] = {
                "id": link["id"],
                "url": html.unescape(link["url"]),
                "title": _text(link["title"]),
                "location": _text(location.group(1)) if location else None,
            }
    if len(listed) < total * 0.95:
        raise ValueError(f"Avature {board}: listed {len(listed)} of {total} jobs")

    cache = DetailCache("bloomberg")

    def detail(row: dict) -> tuple[dict, dict | None]:
        data = cache.get_fresh(row["id"], REFRESH_DAYS)
        if not data:
            resp = get(client, row["url"])
            if resp.status_code == 404:
                return row, None
            resp.raise_for_status()
            data = _parse_detail(resp.text)
            if not data["sections"]:
                return row, None
            cache.set_dated(row["id"], data)
        return row, data

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(detail, listed.values()))
    cache.save()
    missing = sum(1 for _, d in results if not d)
    if missing > len(results) * 0.05:
        raise ValueError(f"Avature {board}: {missing} of {len(results)} job pages had no description")

    jobs = []
    for row, d in results:
        if not d:
            continue
        fields = d["fields"]
        sections = d["sections"]
        description = "\n\n".join(html_to_text(s) for s in sections)
        employment_label = fields.get("Employment Type") or fields.get("Job Type") or fields.get("Type")
        employment = employment_type_from_text(employment_label)
        location = row.get("location") or fields.get("Location")
        job = Job(
            source_id=row["id"],
            title=d.get("title") or row.get("title") or "",
            url=row["url"],
            apply_url=f"{base}/Login?jobId={row['id']}",
            department=fields.get("Business Area") or fields.get("Department") or fields.get("Business Unit"),
            team=fields.get("Team") or fields.get("Job Family"),
            locations=[location] if location else [],
            workplace_type=workplace_from_text(fields.get("Work Arrangement") or fields.get("Workplace Type")),
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=description,
            raw={**row, **fields},
        )
        pay = _PAY.search(description)
        if pay:
            job.comp_min = float(pay.group(1).replace(",", ""))
            job.comp_max = float(pay.group(2).replace(",", ""))
            job.comp_currency = pay.group(3)
            interval = (pay.group(4) or "").lower()
            job.comp_interval = "hour" if interval.startswith("hour") else "month" if interval.startswith("month") else "year"
            job.comp_summary = pay.group(0).strip()
        jobs.append(job)
    return jobs
