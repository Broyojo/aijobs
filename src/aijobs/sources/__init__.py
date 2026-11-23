"""Source adapters: one per hiring platform, each returning unified Job records."""

from __future__ import annotations

from typing import Callable

import httpx

from ..models import Job
from . import ashby, google, greenhouse, lever

Fetcher = Callable[[httpx.Client, str], list[Job]]

SOURCES: dict[str, Fetcher] = {
    "greenhouse": greenhouse.fetch,
    "ashby": ashby.fetch,
    "lever": lever.fetch,
    "google": google.fetch,
}
