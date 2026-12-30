"""The unified job record every source adapter produces."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

EMPLOYMENT_TYPES = {"full_time", "part_time", "intern", "contract", "temporary", "fellowship"}
WORKPLACE_TYPES = {"onsite", "hybrid", "remote"}


@dataclass
class Job:
    source_id: str
    title: str
    url: str
    department: str | None = None
    team: str | None = None
    locations: list[str] = field(default_factory=list)
    workplace_type: str | None = None  # onsite | hybrid | remote
    employment_type: str | None = None  # see EMPLOYMENT_TYPES
    employment_type_source: str | None = None  # "ats" (platform said so) | "title" (inferred)
    comp_min: float | None = None
    comp_max: float | None = None
    comp_currency: str | None = None
    comp_interval: str | None = None  # year | hour | month ...
    comp_summary: str | None = None
    apply_url: str | None = None
    description: str = ""
    posted_at: str | None = None  # ISO 8601 UTC
    source_updated_at: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


_TITLE_TYPE_PATTERNS = [
    ("intern", re.compile(r"\b(intern|interns|internship|internships|co-?op)\b", re.I)),
    ("fellowship", re.compile(r"\b(fellow|fellows|fellowship|residency|resident)\b", re.I)),
    # Bare "contract" also appears in titles like "Contract Manager", so only
    # count it when it is set apart as a label: "[Contract]", "- Contract".
    ("contract", re.compile(r"\b(contractor|freelance)\b|[\[(,–-]\s*contract\b|\bcontract\s*(\]|\)|$)", re.I)),
    ("part_time", re.compile(r"\bpart[- ]time\b", re.I)),
    ("temporary", re.compile(r"\b(temporary|temp|seasonal)\b", re.I)),
]

# Chip and tech companies use "Fellow" as a senior engineering rank (AMD "Senior Fellow",
# "Fellow, GPU Architecture"); those are permanent roles.
_RANK_FELLOW = re.compile(
    r"\b(senior|sr\.?|corporate|distinguished|technical|principal|smts|associate)\s+fellow\b|^\s*fellow\b(?!ship)", re.I
)

_FREE_TEXT_TYPES = [
    ("intern", re.compile(r"intern|co-?op", re.I)),
    ("fellowship", re.compile(r"fellow|residen", re.I)),
    ("part_time", re.compile(r"part", re.I)),
    ("contract", re.compile(r"contract|freelance", re.I)),
    ("temporary", re.compile(r"temp|seasonal|fixed", re.I)),
    ("full_time", re.compile(r"full|permanent|regular", re.I)),
]


def employment_type_from_text(value: str | None) -> str | None:
    """Map a platform's free-text employment label onto our vocabulary."""
    if not value:
        return None
    for kind, pattern in _FREE_TEXT_TYPES:
        if pattern.search(value):
            return kind
    return None


def finalize_employment_type(job: Job) -> None:
    """Fill in or refine employment type from the title.

    Platforms often label internships and fellowships as plain full-time (or
    say nothing), so a title that names one of those wins over the platform.
    """
    for kind, pattern in _TITLE_TYPE_PATTERNS:
        if pattern.search(job.title):
            if kind == "fellowship" and _RANK_FELLOW.search(job.title):
                continue  # "Senior Fellow" and the like is a job title, not a fellowship
            if job.employment_type in (None, "full_time") or kind in ("intern", "fellowship"):
                if job.employment_type != kind:
                    job.employment_type = kind
                    job.employment_type_source = "title"
            return


def workplace_from_text(value: str | None) -> str | None:
    if not value:
        return None
    v = value.lower()
    if "remote" in v:
        return "remote"
    if "hybrid" in v:
        return "hybrid"
    if "site" in v or "office" in v:
        return "onsite"
    return None


def to_utc_iso(value: str | int | float | None) -> str | None:
    """Normalize an ISO string or epoch-milliseconds value to ISO 8601 UTC."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def unescape_html(value: str | None) -> str:
    return html.unescape(value or "")
