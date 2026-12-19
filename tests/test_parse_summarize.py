import json
from pathlib import Path

import pytest

from infercom_bench import parse, summarize
from infercom_bench.scenarios import build_steps, parse_own_prompts

FIX = Path(__file__).parent / "fixtures"


def test_quick_rows():
    rows = parse.read_step(FIX / "quick")
    assert len(rows) == 10
    assert [r["n"] for r in rows] == list(range(1, 11))
    assert [r["phase"] for r in rows[:2]] == ["warmup", "warmup"]
    assert all(r["server"]["reported"] for r in rows)
    assert all(r["error"] is None for r in rows)
    # gpt-style models without cache fields report None, MiniMax reports a number.
    assert rows[0]["server"]["ttft_ms"] > 0


def test_quick_summary_ignores_warmup():
    rows = parse.read_step(FIX / "quick")
    s = summarize.summarize("quick-check", [{"requests": rows}])
    assert s["requests"] == 8
    assert s["errors"] == 0
    assert s["ttft_ms"] > s["server_ttft_ms"] > 0
    assert s["tps"] > 0


def test_caching_summary():
    rows = parse.read_step(FIX / "caching")
    s = summarize.summarize("prompt-caching", [{"requests": rows}])
    assert s["status"] == "active"
    assert s["requests"] == 13
    assert s["hits"] >= 10
    assert s["first_hit"] is not None and s["first_hit"] >= 2
    assert s["cached_per_hit"] % 4096 == 0
    assert s["warm_basis"] == "hits"
    assert s["warm_ttft_ms"] < s["cold_ttft_ms"]
    assert 0 < s["cached_share"] < 1


def test_long_context_summary():
    steps = [
        {"label": name, "params": {"isl": int(name)}, "requests": parse.read_step(FIX / f"long-isl-{name}")}
        for name in ("4000", "32000", "100000")
    ]
    s = summarize.summarize("long-context", steps)
    ttfts = [step["ttft_ms"] for step in s["steps"]]
    assert ttfts == sorted(ttfts)
    assert all(step["prefill_tps"] > 0 for step in s["steps"])


def test_missing_dir_gives_no_rows(tmp_path):
    assert parse.read_step(tmp_path) == []
    assert parse.count_records(tmp_path) == 0
    s = summarize.basic([])
    assert s["requests"] == 0 and s["ttft_ms"] is None


def test_error_record(tmp_path):
    message = json.dumps({"error": {"message": "Invalid API key"}})
    rec = {
        "metadata": {"x_request_id": "a", "request_start_ns": 1, "benchmark_phase": "profiling"},
        "metrics": {},
        "error": {"code": 401, "type": "UNAUTHORIZED", "message": message},
    }
    (tmp_path / parse.RECORDS).write_text(json.dumps(rec) + "\n")
    rows = parse.read_step(tmp_path)
    assert rows[0]["error"] == "The API key was not accepted (HTTP 401)."
    assert rows[0]["server"] == {"reported": False}
    assert summarize.basic(rows)["errors"] == 1


def test_half_written_line_is_skipped(tmp_path):
    good = (FIX / "quick" / parse.RECORDS).read_text().splitlines()[0]
    (tmp_path / parse.RECORDS).write_text(good + "\n" + good[:40])
    assert parse.count_records(tmp_path) == 1
    assert len(parse.read_step(tmp_path)) == 1


def test_caching_status_not_reported():
    rows = [{"phase": "profiling", "error": None, "server": {"reported": True, "cached_tokens": None}}]
    assert summarize.caching_status(rows) == "not_reported"
    rows[0]["server"]["cached_tokens"] = 0
    assert summarize.caching_status(rows) == "inactive"


def test_pct():
    assert summarize.pct([], 0.5) is None
    assert summarize.median([3, 1, 2]) == 2
    assert summarize.pct([0, 10], 0.9) == 9


def test_own_prompts_parsing():
    assert parse_own_prompts('{"prompt":"a"}\n\n{"text":"b"}\n') == ["a", "b"]
    with pytest.raises(ValueError):
        parse_own_prompts("not json")
    with pytest.raises(ValueError):
        parse_own_prompts("")
    with pytest.raises(ValueError):
        parse_own_prompts("\n".join('{"prompt":"x"}' for _ in range(21)))


def test_long_context_skips_steps_over_context(tmp_path):
    steps = build_steps("long-context", context_length=32768, workdir=tmp_path)
    assert [s.params["isl"] for s in steps] == [4000]
    steps = build_steps("long-context", context_length=1_000_000, workdir=tmp_path)
    assert len(steps) == 3


def test_caching_prompt_is_unique_per_run(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = build_steps("prompt-caching", context_length=131072, workdir=tmp_path / "a")
    b = build_steps("prompt-caching", context_length=131072, workdir=tmp_path / "b")
    first_a = (tmp_path / "a" / "shared-start.txt").read_text()[:30]
    first_b = (tmp_path / "b" / "shared-start.txt").read_text()[:30]
    assert first_a != first_b
    assert a[0].measured == 13 and b[0].measured == 13


def test_429_rate_limit_and_busy_queue_are_told_apart():
    limit = {"code": 429, "message": json.dumps({"error": {"message": "Rate limit exceeded: 5 requests per minute"}})}
    assert parse.error_text(limit) == parse.RATE_LIMITED
    full = {"code": 429, "message": json.dumps({"error": {"message": "Model queue is full, please retry"}})}
    assert parse.error_text(full) == "The model was busy and did not accept the request (HTTP 429)."
    assert parse.error_text({"code": 401, "message": "Unauthorized"}) == parse.KEY_REJECTED
