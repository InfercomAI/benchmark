"""The live model list of the Infercom API."""

from __future__ import annotations

import json
import urllib.request

from . import DEFAULT_BASE_URL


def chat_models(base_url: str = DEFAULT_BASE_URL, timeout: float = 10) -> list[dict]:
    """Active chat models: no embedding or audio models.

    eu is True when the model runs on Infercom's EU sovereign platform in Munich,
    False when its requests are processed outside the EU.
    caching is True when the live price list has a price for cached input
    (pricing.input_cache_read): only those models offer prompt caching.
    """
    url = base_url.rstrip("/") + "/v1/models?verbose=true"
    req = urllib.request.Request(url, headers={"User-Agent": "infercom-bench"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp).get("data", [])
    models = []
    for item in data:
        meta = item.get("sn_metadata") or {}
        caps = set(meta.get("capabilities") or [])
        if caps & {"embedding", "audio"} or meta.get("status", "active") != "active":
            continue
        external = meta.get("is_external")
        models.append(
            {
                "id": item["id"],
                "eu": None if external is None else not external,
                "context_length": item.get("context_length") or 8192,
                "reasoning": "reasoning" in caps,
                "caching": "input_cache_read" in (item.get("pricing") or {}),
            }
        )
    # EU sovereign models first, then by name.
    models.sort(key=lambda m: (m["eu"] is not True, m["id"].lower()))
    return models
