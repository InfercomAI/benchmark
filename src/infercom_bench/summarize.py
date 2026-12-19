"""Turn per-request rows into the headline numbers of each scenario.

Only measured requests count: warm-up requests are shown but never summarised.
A value is None when no request delivered it, so the page can say "not reported".
"""

from __future__ import annotations


def pct(values, q: float):
    vals = sorted(v for v in values if isinstance(v, (int, float)))
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * q
    low = int(pos)
    high = min(low + 1, len(vals) - 1)
    return vals[low] + (vals[high] - vals[low]) * (pos - low)


def median(values):
    return pct(values, 0.5)


def _ok(rows):
    return [r for r in rows if r["phase"] != "warmup" and not r["error"]]


def _server(rows, key):
    return [r["server"].get(key) for r in rows if r["server"].get("reported")]


def caching_status(rows) -> str:
    """'active' when any request read or wrote the cache, 'inactive' when the fields
    are reported but always 0, 'not_reported' when the model returns no cache fields."""
    reported = [r for r in rows if r["server"].get("cached_tokens") is not None]
    if not reported:
        return "not_reported"
    if any((r["server"].get("cached_tokens") or 0) > 0 or (r["server"].get("cache_write_tokens") or 0) > 0 for r in reported):
        return "active"
    return "inactive"


def basic(rows) -> dict:
    ok = _ok(rows)
    return {
        "requests": len([r for r in rows if r["phase"] != "warmup"]),
        "errors": len([r for r in rows if r["phase"] != "warmup" and r["error"]]),
        "ttft_ms": median(r["ttft_ms"] for r in ok),
        "ttft_p90_ms": pct((r["ttft_ms"] for r in ok), 0.9),
        "ttfo_ms": median(r["ttfo_ms"] for r in ok),
        "tps": median(r["tps"] for r in ok),
        "latency_ms": median(r["latency_ms"] for r in ok),
        "input_tokens": median(r["input_tokens"] for r in ok),
        "output_tokens": median(r["output_tokens"] for r in ok),
        "server_ttft_ms": median(_server(ok, "ttft_ms")),
        "server_tps": median(_server(ok, "tps")),
        "server_latency_ms": median(_server(ok, "latency_ms")),
    }


def long_context(steps: list[dict]) -> dict:
    out = []
    for step in steps:
        b = basic(step["requests"])
        server_ttft = b["server_ttft_ms"]
        out.append(
            {
                "label": step["label"],
                "isl": step["params"].get("isl"),
                **b,
                # Prefill speed: input tokens per second before the first token.
                "prefill_tps": (b["input_tokens"] / (b["ttft_ms"] / 1000)) if b["input_tokens"] and b["ttft_ms"] else None,
                "server_prefill_tps": (b["input_tokens"] / (server_ttft / 1000)) if b["input_tokens"] and server_ttft else None,
            }
        )
    return {"steps": out}


def prompt_caching(rows) -> dict:
    ok = _ok(rows)
    status = caching_status(ok)
    cold = ok[0] if ok else None
    rest = ok[1:]
    hits = [r for r in rest if (r["server"].get("cached_tokens") or 0) > 0]
    first_hit = next((r["n"] for r in rest if (r["server"].get("cached_tokens") or 0) > 0), None)
    compare = hits if hits else rest
    warm_client = median(r["ttft_ms"] for r in compare)
    warm_server = median(_server(compare, "ttft_ms"))
    cold_server = cold["server"].get("ttft_ms") if cold else None
    prompt_sum = sum((r["server"].get("prompt_tokens") or 0) for r in ok)
    cached_sum = sum((r["server"].get("cached_tokens") or 0) for r in ok)
    return {
        "status": status,
        "requests": len(ok),
        "cold_ttft_ms": cold["ttft_ms"] if cold else None,
        "cold_server_ttft_ms": cold_server,
        "warm_ttft_ms": warm_client,
        "warm_server_ttft_ms": warm_server,
        "warm_basis": "hits" if hits else "repeats",
        "gain": (cold["ttft_ms"] / warm_client) if cold and warm_client and hits else None,
        "server_gain": (cold_server / warm_server) if cold_server and warm_server and hits else None,
        "hits": len(hits),
        "first_hit": first_hit,
        "cached_per_hit": median(r["server"].get("cached_tokens") for r in hits),
        "cached_share": (cached_sum / prompt_sum) if status != "not_reported" and prompt_sum else None,
        "input_tokens": median(r["input_tokens"] for r in ok),
    }


def summarize(scenario: str, steps: list[dict]) -> dict:
    if scenario == "long-context":
        return long_context(steps)
    rows = steps[0]["requests"] if steps else []
    if scenario == "prompt-caching":
        return prompt_caching(rows)
    return basic(rows)
