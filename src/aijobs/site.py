"""Export the AI roles to the static site in docs/ (served by GitHub Pages)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .classify import is_candidate, title_names_ai_work

# How the model's kinds and topics are named on the site.
KINDS = {
    "research": "Research",
    "ml_engineering": "ML engineering",
    "ml_infrastructure": "ML infrastructure",
    "applied_ai": "Applied AI and agents",
    "data_science": "Data science",
}
FAMILIES = list(KINDS.values())
TOPICS = {
    "llms": "LLMs",
    "agents": "Agents",
    "coding_agents": "Coding agents",
    "computer_use": "Computer use",
    "reinforcement_learning": "Reinforcement learning",
    "training": "Training",
    "inference_performance": "Inference and performance",
    "evals_benchmarks": "Evals and benchmarks",
    "datasets": "Datasets",
    "ml_platform": "ML platform",
    "safety_alignment": "Safety and alignment",
    "interpretability": "Interpretability",
    "ai_security": "AI security",
    "multimodal": "Multimodal",
    "computer_vision": "Computer vision",
    "speech_audio": "Speech and audio",
    "generative_media": "Generative media",
    "world_models_simulation": "World models and simulation",
    "robotics": "Robotics",
    "autonomous_driving": "Autonomous driving",
    "recommendation_search": "Recommendation and search",
    "ai_for_science": "AI for science",
    "formal_methods": "Formal methods",
    "ai_hardware": "AI hardware",
    "quantitative_finance": "Quantitative finance",
    "causal_inference_experimentation": "Causal inference and experimentation",
}
# Non-AI types the model can assign that still count when an earlier, more lenient reading said yes.
NEAR_MISS_KINDS = {"software_engineering", "ai_hardware"}
SENIORITY = {
    "intern": "Intern", "new_grad": "New grad", "mid": "Mid-level", "senior": "Senior",
    "staff_principal": "Staff or principal", "manager": "Manager", "executive": "Executive",
}
DEGREES = {"bachelors": "Bachelor's", "masters": "Master's", "phd": "PhD"}
RECORD_TYPES = {"full_time": "Full-time", "internship": "Internship", "fellowship_residency": "Fellowship", "contract": "Contract", "part_time": "Part-time"}

TYPES = {
    "full_time": "Full-time",
    "intern": "Internship",
    "fellowship": "Fellowship",
    "contract": "Contract",
    "temporary": "Temporary",
    "part_time": "Part-time",
}


def _clean(value: str | None, limit: int) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plausible_salary(low: float, high: float) -> bool:
    """A yearly US-dollar range worth showing. Postings sometimes carry typos (an extra digit)
    or placeholder ranges, which would otherwise top the highest-pay sort."""
    return 30_000 <= low <= high <= 1_500_000 and high <= 6 * low


def _annual_usd(row: sqlite3.Row) -> tuple[int | None, int | None]:
    low, high = row["comp_min"], row["comp_max"]
    if not low or not high or row["employment_type"] in ("intern", "fellowship"):
        return None, None
    if (row["comp_currency"] or "USD") != "USD" or row["comp_interval"] not in (None, "year"):
        return None, None
    if not _plausible_salary(low, high):
        return None, None
    return round(low), round(high)


def _posting_url(row: sqlite3.Row, companies: dict[str, dict]) -> str:
    """Link to the specific posting.

    Some companies point their Greenhouse links at their own careers page. When that link has
    the job id in its path (careers.airbnb.com/positions/123) it is that job's own page, so it
    is used. When the id is only a query parameter the page is often just the full list of
    jobs; for those, Greenhouse's embeddable page is used instead, which always shows the
    job's description followed by the application form.
    """
    own_page = str(row["source_id"]) in row["url"].split("?")[0]
    if row["source"] == "greenhouse" and "greenhouse.io" not in row["url"] and not own_page:
        board = companies[row["company"]]["board"]
        return f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={row['source_id']}"
    return row["url"]


def export(conn: sqlite3.Connection, companies: dict[str, dict], out_dir: Path) -> dict:
    """Write docs/data/jobs.json and return a summary of what was written."""
    rows = conn.execute(
        "SELECT id, company, source, source_id, title, description, content_hash, location, employment_type, workplace_type, posted_at, first_seen,"
        " url, comp_min, comp_max, comp_currency, comp_interval, last_seen FROM jobs WHERE closed_at IS NULL"
    ).fetchall()
    slugs = sorted({r["company"] for r in rows if r["company"] in companies}, key=lambda s: companies[s]["name"].lower())
    # A board with no posting dates gives no way to date the roles already on it when
    # tracking began; only roles that appear on a later fetch can be dated (by first_seen).
    first_fetch = dict(conn.execute("SELECT company, substr(min(first_seen), 1, 10) FROM jobs GROUP BY company"))
    index = {slug: i for i, slug in enumerate(slugs)}
    scanned_per_company = dict.fromkeys(slugs, 0)

    verdicts = {
        r["job_id"]: r
        for r in conn.execute("SELECT job_id, ai_job, kind, topics, record, prior_yes, prior_kind, pay_fix FROM ai_verdicts")
    }
    topic_keys = list(TOPICS)
    judged = unjudged = 0

    jobs = []
    for r in rows:
        if r["company"] not in index or not r["url"].startswith("https://"):
            continue
        scanned_per_company[r["company"]] += 1
        verdict = verdicts.get(r["id"])
        record = json.loads(verdict["record"]) if verdict and verdict["record"] else {}
        if verdict:
            # The model read this role. It is listed when the model says yes or gives it an AI kind,
            # or when an earlier, more lenient reading said yes and this one only moved it to a near miss.
            judged += 1
            kind = verdict["kind"]
            if kind not in KINDS:
                if not (verdict["ai_job"] or (verdict["prior_yes"] and kind in NEAR_MISS_KINDS)):
                    continue
                kind = verdict["prior_kind"] if verdict["prior_kind"] in KINDS else "applied_ai"
            family = KINDS[kind]
            topics = [topic_keys.index(t) for t in json.loads(verdict["topics"]) if t in TOPICS][:2]
        else:
            # No verdict. Roles the rules never sent to the model have no ML signal and stay out;
            # a candidate the model has not answered for yet is kept only if its title names AI work.
            group = companies[r["company"]].get("group")
            if not (title_names_ai_work(r["title"]) and is_candidate(r["title"], r["description"], group)):
                continue
            unjudged += 1
            family = "Research" if "research" in r["title"].lower() or "scientist" in r["title"].lower() else "ML engineering"
            topics = []
        low, high = _annual_usd(r)
        pay_text = ""
        fix = json.loads(verdict["pay_fix"]) if verdict and verdict["pay_fix"] else None
        if fix:
            # The posting states several ranges; use the one picked for this role's location.
            if fix["suspect"] or not fix["pay_max"]:
                record = record | {"pay_max": 0}
            else:
                record = record | {k: fix[k] for k in ("pay_min", "pay_max", "pay_currency", "pay_period")}
                if low is None or fix["pay_period"] == "year":
                    low = high = None
        if low is None and record.get("pay_max", 0) > 0 and record.get("pay_currency") == "USD":
            # The board gave no pay; use what the posting text states.
            lo, hi, period = record.get("pay_min") or record["pay_max"], record["pay_max"], record.get("pay_period")
            if period == "year" and _plausible_salary(lo, hi) and r["employment_type"] not in ("intern", "fellowship"):
                low, high = round(lo), round(hi)
            elif period in ("hour", "week", "month") and 0 < lo <= hi:
                amount = f"${lo:,.0f}" if lo == hi else f"${lo:,.0f}–${hi:,.0f}"
                pay_text = f"{amount} per {period}"
        term = ""
        if record.get("term_year"):
            season = record.get("term_season")
            term = f"{season.capitalize()} {record['term_year']}" if season and season != "not_stated" else str(record["term_year"])
        jobs.append([
            index[r["company"]],
            _clean(r["title"], 140),
            _clean(r["location"], 200),
            TYPES.get(r["employment_type"]) or RECORD_TYPES.get(record.get("employment_type"), ""),
            FAMILIES.index(family),
            (r["posted_at"] or ("" if r["first_seen"][:10] == first_fetch[r["company"]] else r["first_seen"]))[:10],
            _posting_url(r, companies),
            low,
            high,
            r["workplace_type"] or (record.get("work_arrangement") if record.get("work_arrangement") != "not_stated" else "") or "",
            topics,
            _clean(record.get("summary"), 220),
            record.get("keywords", [])[:8],
            term,
            pay_text,
            SENIORITY.get(record.get("seniority"), ""),
            DEGREES.get(record.get("degree_required"), ""),
        ])
    jobs.sort(key=lambda j: j[5], reverse=True)

    data = {
        "updated": max(r["last_seen"] for r in rows)[:10],
        "scanned": {"jobs": len(rows), "companies": len(slugs)},
        "families": FAMILIES,
        "topics": list(TOPICS.values()),
        "companies": [[companies[s]["name"], companies[s].get("group", ""), scanned_per_company[s]] for s in slugs],
        "jobs": jobs,
    }
    target = out_dir / "data" / "jobs.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return {
        "jobs": len(jobs), "scanned": len(rows), "companies": len(slugs), "judged": judged, "unjudged": unjudged,
        "bytes": target.stat().st_size, "path": target,
    }
