"""Source adapters: one per hiring platform, each returning unified Job records."""

from __future__ import annotations

from typing import Callable

import httpx

from ..models import Job
from . import alibaba, eightfold, jibe, jobsyn, rippling, talentbrew, amazon, apple, bloomberg, citadel, deshaw, twosigma, ibm, oracle, uber, ashby, bytedance, gem, google, greenhouse, lever, meta, microsoft, sakana, tencent, workable, workday

Fetcher = Callable[[httpx.Client, str], list[Job]]

SOURCES: dict[str, Fetcher] = {
    "greenhouse": greenhouse.fetch,
    "ashby": ashby.fetch,
    "lever": lever.fetch,
    "google": google.fetch,
    "meta": meta.fetch,
    "microsoft": microsoft.fetch,
    "amazon": amazon.fetch,
    "apple": apple.fetch,
    "workday": workday.fetch,
    "workable": workable.fetch,
    "gem": gem.fetch,
    "sakana": sakana.fetch,
    "bytedance": bytedance.fetch,
    "tencent": tencent.fetch,
    "alibaba": alibaba.fetch,
    "ibm": ibm.fetch,
    "bloomberg": bloomberg.fetch,
    "oracle": oracle.fetch,
    "uber": uber.fetch,
    "twosigma": twosigma.fetch,
    "citadel": citadel.fetch,
    "deshaw": deshaw.fetch,
    "rippling": rippling.fetch,
    "eightfold": eightfold.fetch,
    "jibe": jibe.fetch,
    "talentbrew": talentbrew.fetch,
    "jobsyn": jobsyn.fetch,
}
