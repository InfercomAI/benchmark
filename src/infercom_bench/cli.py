"""infercom-bench: run an Infercom benchmark scenario from your own machine."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from . import DEFAULT_BASE_URL, __version__
from .catalogue import chat_models
from .runner import run_scenario
from .scenarios import NO_CACHING, SCENARIOS, build_steps, estimate_input_tokens, parse_own_prompts


def _fmt(value, unit="", digits=0):
    if value is None:
        return "not reported"
    if unit == "s":
        return f"{value / 1000:.2f} s"
    return f"{value:,.{digits}f}{(' ' + unit) if unit else ''}"


def _print_summary(result: dict) -> None:
    s = result["summary"]
    print()
    print(f"{result['scenario_name']} - {result['model']} - {result['status']}")
    if result.get("error"):
        print(f"  {result['error']}")
    if result["scenario"] == "long-context":
        for step in s.get("steps", []):
            print(f"  {step['label']:>22}: TTFT {_fmt(step['ttft_ms'], 's')} (server {_fmt(step['server_ttft_ms'], 's')})")
    elif result["scenario"] == "prompt-caching":
        print(f"  Prompt caching:   {s.get('status')}")
        print(f"  Cold TTFT:        {_fmt(s.get('cold_ttft_ms'), 's')} (server {_fmt(s.get('cold_server_ttft_ms'), 's')})")
        print(f"  Cached TTFT:      {_fmt(s.get('warm_ttft_ms'), 's')} (server {_fmt(s.get('warm_server_ttft_ms'), 's')})")
        print(f"  Hits:             {s.get('hits')} of {s.get('requests')}, first at request {s.get('first_hit')}")
        share = s.get("cached_share")
        print(f"  Input from cache: {'not reported' if share is None else f'{share:.0%}'}")
    else:
        print(f"  TTFT median:      {_fmt(s.get('ttft_ms'), 's')} (p90 {_fmt(s.get('ttft_p90_ms'), 's')}, server {_fmt(s.get('server_ttft_ms'), 's')})")
        print(f"  Tokens/s (user):  {_fmt(s.get('tps'))} (server {_fmt(s.get('server_tps'))})")
        print(f"  Total time:       {_fmt(s.get('latency_ms'), 's')} (server {_fmt(s.get('server_latency_ms'), 's')})")
    print("  Client values cover the whole way to the model and back. Indicative only, subject to change with model and platform updates.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="infercom-bench", description=__doc__)
    parser.add_argument("--version", action="version", version=f"infercom-bench {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List the scenarios and the chat models")

    run = sub.add_parser("run", help="Run a scenario")
    run.add_argument("scenario", choices=sorted(SCENARIOS))
    run.add_argument("--model", required=True)
    run.add_argument("--file", help="JSONL file with your prompts (own-prompts)")
    run.add_argument("--base-url", default=DEFAULT_BASE_URL)
    run.add_argument("--out", default="result.json", help="Where to write the full result (JSON)")
    run.add_argument("--keep", help="Keep aiperf's own output files in this folder")
    run.add_argument("--force", action="store_true", help="Run prompt-caching on a model without prompt caching")

    args = parser.parse_args(argv)

    if args.command == "list":
        for s in SCENARIOS.values():
            print(f"{s.key:16} {s.question}")
        print()
        for m in chat_models():
            where = "EU sovereign" if m["eu"] else "processed outside the EU"
            caching = "prompt caching" if m.get("caching") else ""
            print(f"{m['id']:24} {where:26} {caching}")
        return 0

    api_key = os.environ.get("INFERCOM_API_KEY")
    if not api_key:
        print("Set INFERCOM_API_KEY first.", file=sys.stderr)
        return 2
    models = {m["id"]: m for m in chat_models(args.base_url)}
    if args.model not in models:
        print(f"Unknown model {args.model}. Run: infercom-bench list", file=sys.stderr)
        return 2
    if args.scenario == "prompt-caching" and not models[args.model].get("caching") and not args.force:
        with tempfile.TemporaryDirectory() as tmp:
            steps = build_steps(args.scenario, context_length=models[args.model]["context_length"], workdir=Path(tmp))
        print(NO_CACHING.format(model=args.model, tokens=estimate_input_tokens(steps)), file=sys.stderr)
        print("Add --force to run it anyway.", file=sys.stderr)
        return 2
    prompts = None
    if SCENARIOS[args.scenario].needs_file:
        if not args.file:
            print("This scenario needs --file my-prompts.jsonl", file=sys.stderr)
            return 2
        prompts = parse_own_prompts(Path(args.file).read_text(encoding="utf-8"))

    last = {"text": ""}

    def progress(p):
        text = f"  {p['step']}: {p['done']} of {p['total']} requests" if p["step"] else ""
        if text and text != last["text"]:
            print("\r" + text, end="", flush=True)
            last["text"] = text

    with tempfile.TemporaryDirectory(prefix="infercom-bench-") as tmp:
        workdir = Path(args.keep) if args.keep else Path(tmp)
        result = asyncio.run(
            run_scenario(
                args.scenario,
                args.model,
                api_key,
                workdir=workdir,
                context_length=models[args.model]["context_length"],
                eu=models[args.model]["eu"],
                base_url=args.base_url,
                prompts=prompts,
                on_progress=progress,
            )
        )
    Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    _print_summary(result)
    print(f"  Full result: {args.out}")
    return 0 if result["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
