"""Build small test fixtures from a real run's aiperf output (--keep DIR).

Keeps request metadata, the metrics parse.py reads and the final usage packet.
Drops prompts, model output and headers. Replace the request IDs before you commit
the fixtures.

    python tests/make_fixtures.py <kept-dir>/out-main tests/fixtures/<name>
"""

import json
import sys
from pathlib import Path

METRICS = {
    "time_to_first_token", "time_to_first_output_token", "request_latency",
    "output_token_throughput_per_user", "usage_prompt_tokens", "usage_completion_tokens",
    "usage_reasoning_tokens", "usage_prompt_cache_read_tokens",
    "input_sequence_length", "output_sequence_length", "reasoning_token_count",
}
META = {"x_request_id", "request_start_ns", "benchmark_phase"}


def main(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    with (src / "profile_export.jsonl").open() as fh, (dst / "profile_export.jsonl").open("w") as out:
        for line in fh:
            rec = json.loads(line)
            slim = {
                "metadata": {k: v for k, v in rec["metadata"].items() if k in META},
                "metrics": {k: v for k, v in rec.get("metrics", {}).items() if k in METRICS},
            }
            if rec.get("error"):
                slim["error"] = rec["error"]
            out.write(json.dumps(slim) + "\n")
    raw_path = src / "profile_export_raw.jsonl"
    if not raw_path.exists():
        return
    with raw_path.open() as fh, (dst / "profile_export_raw.jsonl").open("w") as out:
        for line in fh:
            raw = json.loads(line)
            packet = None
            for response in reversed(raw.get("responses") or []):
                for p in response.get("packets") or []:
                    if '"usage"' in (p.get("value") or ""):
                        usage = json.loads(p["value"]).get("usage")
                        if usage:
                            packet = {"name": "data", "value": json.dumps({"choices": [], "usage": usage})}
                            break
                if packet:
                    break
            slim = {
                "metadata": {"x_request_id": raw["metadata"]["x_request_id"]},
                "responses": [{"packets": [packet]}] if packet else [],
            }
            out.write(json.dumps(slim) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
