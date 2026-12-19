"""Read aiperf's export files into one row per request.

Client values come from aiperf's per-request metrics (profile_export.jsonl). Server
values come from the `usage` object of the last streamed chunk, which aiperf keeps
verbatim in its raw export (profile_export_raw.jsonl). SambaNova's API reports its own
timing there: time_to_first_token, completion_tokens_after_first_per_sec, total_latency.
"""

from __future__ import annotations

import json
from pathlib import Path

RECORDS = "profile_export.jsonl"
RAW = "profile_export_raw.jsonl"
KEY_REJECTED = "The API key was not accepted (HTTP 401)."
RATE_LIMITED = "Your account reached a rate limit on this model (HTTP 429)."


def _lines(path: Path):
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                # The last line can be half written while aiperf is still running.
                continue


def count_records(outdir: Path) -> int:
    path = outdir / RECORDS
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as fh:
        return sum(1 for line in fh if line.endswith("\n"))


def _final_usage(raw: dict) -> dict | None:
    for response in reversed(raw.get("responses") or []):
        for packet in response.get("packets") or []:
            value = packet.get("value")
            if not isinstance(value, str) or '"usage"' not in value:
                continue
            try:
                usage = json.loads(value).get("usage")
            except json.JSONDecodeError:
                continue
            if usage:
                return usage
    return None


def _server(usage: dict | None) -> dict:
    if not usage:
        return {"reported": False}
    details = usage.get("prompt_tokens_details")
    ttft = usage.get("time_to_first_token")
    total = usage.get("total_latency")
    return {
        "reported": True,
        "ttft_ms": ttft * 1000 if isinstance(ttft, (int, float)) else None,
        "tps": usage.get("completion_tokens_after_first_per_sec"),
        "latency_ms": total * 1000 if isinstance(total, (int, float)) else None,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        # None means the model does not report caching at all; 0 means a miss.
        "cached_tokens": details.get("cached_tokens") if isinstance(details, dict) else None,
        "cache_write_tokens": details.get("cache_creation_tokens") if isinstance(details, dict) else None,
    }


def error_text(error: dict) -> str:
    code = error.get("code")
    message = error.get("message") or error.get("type") or "Request failed"
    try:
        inner = json.loads(message)
        message = inner.get("error", {}).get("message") or message
    except (json.JSONDecodeError, AttributeError, TypeError):
        pass
    if code == 401:
        return KEY_REJECTED
    if code == 429:
        # Before SambaStack 3.0.1 a full model queue also answers 429; that is not the account's limit.
        if any(w in str(message).lower() for w in ("queue", "overloaded", "capacity")):
            return "The model was busy and did not accept the request (HTTP 429)."
        return RATE_LIMITED
    if code == 503:
        return "The model was busy and did not accept the request (HTTP 503)."
    text = str(message).strip()
    return f"HTTP {code}: {text[:200]}" if code else text[:200]


def read_step(outdir: Path) -> list[dict]:
    usage_by_id = {}
    for raw in _lines(outdir / RAW):
        rid = (raw.get("metadata") or {}).get("x_request_id")
        if rid:
            usage_by_id[rid] = _final_usage(raw)

    rows = []
    for rec in _lines(outdir / RECORDS):
        meta = rec.get("metadata") or {}
        metrics = rec.get("metrics") or {}

        def value(name):
            item = metrics.get(name)
            return item.get("value") if isinstance(item, dict) else None

        error = rec.get("error")
        rows.append(
            {
                "phase": meta.get("benchmark_phase") or "profiling",
                "start_ns": meta.get("request_start_ns") or 0,
                "ttft_ms": value("time_to_first_token"),
                "ttfo_ms": value("time_to_first_output_token"),
                "latency_ms": value("request_latency"),
                "tps": value("output_token_throughput_per_user"),
                "input_tokens": value("usage_prompt_tokens") or value("input_sequence_length"),
                "output_tokens": value("usage_completion_tokens") or value("output_sequence_length"),
                "reasoning_tokens": value("usage_reasoning_tokens") or value("reasoning_token_count"),
                "server": _server(usage_by_id.get(meta.get("x_request_id"))),
                "error": error_text(error) if error else None,
            }
        )
    rows.sort(key=lambda r: r["start_ns"])
    for number, row in enumerate(rows, start=1):
        row["n"] = number
        del row["start_ns"]
    return rows
