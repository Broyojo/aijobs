"""Sakana AI, which lists roles on its own site: an index page linking to one page per role."""

from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text
from ._util import get

SITE = "https://sakana.ai"
_LINK = re.compile(r'href="(/careers/([a-z0-9-]+)/)"')
_TITLE = re.compile(r"<h1>(.*?)</h1>", re.S)
_CATEGORY = re.compile(r'class="cat-badge[^"]*">(.*?)</span>', re.S)
_META = re.compile(r'<ul class="career-card-meta[^"]*">(.*?)</ul>', re.S)
_BODY = re.compile(r'<div class="career-detail-body">(.*?)</article>', re.S)


def fetch(client: httpx.Client, board: str) -> list[Job]:
    index = get(client, f"{SITE}/careers/")
    index.raise_for_status()
    paths = dict(_LINK.findall(index.text))  # path -> slug, de-duplicated
    if not paths:
        raise ValueError("Sakana careers page listed no roles")

    def role(item: tuple[str, str]) -> Job | None:
        path, slug = item
        resp = get(client, SITE + path)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        title = _TITLE.search(resp.text)
        body = _BODY.search(resp.text)
        if not title or not body:
            return None
        meta = _META.search(resp.text)
        facts = [html.unescape(f).strip() for f in re.findall(r"<li>(.*?)</li>", meta.group(1), re.S)] if meta else []
        category = _CATEGORY.search(resp.text)
        # A role open as "Full-time / Visiting Researcher / Internship" is listed as full-time.
        kinds = facts[1] if len(facts) > 1 else ""
        employment = "full_time" if "full" in kinds.lower() else employment_type_from_text(kinds)
        return Job(
            source_id=slug,
            title=html.unescape(title.group(1)).strip(),
            url=SITE + path,
            department=html.unescape(category.group(1)).strip() if category else None,
            locations=[facts[0]] if facts else [],
            employment_type=employment,
            employment_type_source="ats" if employment else None,
            description=html_to_text(body.group(1)),
            raw={"path": path, "facts": facts, "html": body.group(1)},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [j for j in pool.map(role, paths.items()) if j]
    if len(jobs) < len(paths) * 0.8:
        raise ValueError(f"Sakana: only {len(jobs)} of {len(paths)} role pages could be read")
    return jobs
