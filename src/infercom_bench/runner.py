"""Run a scenario: one aiperf process per step, with progress, stop and timeout."""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from . import AIPERF_VERSION, DEFAULT_BASE_URL, __version__
from .parse import KEY_REJECTED, RATE_LIMITED, count_records, read_step
from .scenarios import SCENARIOS, build_steps
from .summarize import summarize

ProgressFn = Callable[[dict], Awaitable[None] | None]


class RunStopped(Exception):
    pass


def aiperf_binary() -> str:
    """aiperf from the same environment as this package."""
    candidate = Path(sys.executable).with_name("aiperf")
    return str(candidate) if candidate.exists() else "aiperf"


def common_args(model: str, base_url: str) -> list[str]:
    return [
        "profile",
        "--model", model,
        "--url", base_url,
        "--endpoint-type", "chat",
        "--streaming",
        # Prompts are built with aiperf's built-in tokenizer (no download); token
        # counts in the results come from the server's usage fields.
        "--tokenizer", "builtin",
        "--use-server-token-count",
        "--concurrency", "1",
        "--workers-max", "1",
        "--record-processors", "1",
        "--ui", "none",
        "--export-level", "raw",
    ]


def display_command(model: str, base_url: str, step_args: tuple[str, ...], workdir: Path) -> str:
    """The aiperf command as a reader can run it: no key, no local paths."""
    args = ["aiperf"] + common_args(model, base_url)[:1] + ["--api-key", "$INFERCOM_API_KEY"] + common_args(model, base_url)[1:]
    for arg in step_args:
        args.append(Path(arg).name if arg.startswith(str(workdir)) else arg)
    text = " ".join(shlex.quote(a) if not a.startswith("$") else a for a in args)
    return text


async def _maybe(fn: ProgressFn | None, payload: dict) -> None:
    if fn is None:
        return
    out = fn(payload)
    if asyncio.iscoroutine(out):
        await out


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


async def run_scenario(
    scenario: str,
    model: str,
    api_key: str,
    *,
    workdir: Path,
    context_length: int = 131_072,
    eu: bool | None = None,
    base_url: str = DEFAULT_BASE_URL,
    prompts: list[str] | None = None,
    on_progress: ProgressFn | None = None,
    stop: asyncio.Event | None = None,
    step_timeout: float = 600,
) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    steps = build_steps(scenario, context_length=context_length, workdir=workdir, prompts=prompts)
    total = sum(s.total for s in steps)
    started = time.monotonic()
    created = datetime.now(timezone.utc)
    done_before = 0
    results, commands, status, error = [], [], "done", None

    for step in steps:
        outdir = workdir / f"out-{step.key}"
        cmd = [aiperf_binary(), *common_args(model, base_url), "--api-key", api_key, *step.args, "--artifact-dir", str(outdir)]
        commands.append(display_command(model, base_url, step.args, workdir))
        log = (workdir / f"aiperf-{step.key}.log").open("wb")
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=log, stderr=asyncio.subprocess.STDOUT, start_new_session=True, cwd=str(workdir)
        )
        step_start = time.monotonic()
        try:
            while proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                if stop is not None and stop.is_set():
                    _kill(proc)
                    status = "stopped"
                    break
                if time.monotonic() - step_start > step_timeout:
                    _kill(proc)
                    status, error = "failed", f"The step took longer than {int(step_timeout)} seconds and was stopped."
                    break
                rows = read_step(outdir)
                rejected = next((r["error"] for r in rows if r["error"] in (KEY_REJECTED, RATE_LIMITED)), None)
                if rejected:
                    # A rejected key will not start to work, and a rate-limited account would only
                    # collect more rejections: stop at once, do not use up time or tokens.
                    _kill(proc)
                    status, error = "failed", rejected
                    break
                await _maybe(
                    on_progress,
                    {
                        "done": done_before + count_records(outdir),
                        "total": total,
                        "step": step.label,
                        "rows": rows,
                        # A copy: the list grows when this step ends, while the view
                        # still holds this step's rows; the page would count them twice.
                        "done_steps": list(results),
                    },
                )
        finally:
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=10)
                except asyncio.TimeoutError:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await proc.wait()
            log.close()

        rows = read_step(outdir)
        results.append({"key": step.key, "label": step.label, "params": step.params, "requests": rows})
        done_before += step.total
        if status != "done":
            break
        # The step can end between two checks: look once more at the finished rows.
        rejected = next((r["error"] for r in rows if r["error"] in (KEY_REJECTED, RATE_LIMITED)), None)
        if rejected:
            status, error = "failed", rejected
            break
        measured = [r for r in rows if r["phase"] != "warmup"]
        if not measured:
            status = "failed"
            error = _log_tail(workdir / f"aiperf-{step.key}.log") or "aiperf returned no results."
            break
        if all(r["error"] for r in measured):
            status, error = "failed", measured[0]["error"]
            break

    await _maybe(on_progress, {"done": done_before, "total": total, "step": None, "rows": [], "done_steps": list(results)})
    return {
        "schema": 1,
        "scenario": scenario,
        "scenario_name": SCENARIOS[scenario].name,
        "model": model,
        "eu": eu,
        "base_url": base_url,
        "created_at": created.isoformat(timespec="seconds"),
        "duration_s": round(time.monotonic() - started, 1),
        "aiperf_version": AIPERF_VERSION,
        "bench_version": __version__,
        "commands": commands,
        "steps": results,
        "summary": summarize(scenario, results) if results else {},
        "status": status,
        "error": error,
    }


def _log_tail(path: Path) -> str | None:
    """A short reason from aiperf's log, without anything that looks like a key."""
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        text = line.strip(" │╭╮╰╯─")
        if any(word in text.lower() for word in ("error", "invalid", "failed")) and "key" not in text.lower():
            return text[:200]
    return None
