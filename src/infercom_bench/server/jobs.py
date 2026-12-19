"""The run queue of the hosted site.

At most `max_parallel` runs use aiperf at the same time (one aiperf run needs about
1 GB of memory). Every other run waits in line, and its page shows how many runs are
ahead and when it should start.

A visitor's API key lives only in the Job object, in memory, until the run ends. It is
never written to disk or to a log, and it is not part of the saved result.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import secrets
import shutil
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from ..runner import run_scenario
from ..scenarios import SCENARIOS

log = logging.getLogger("infercom_bench.jobs")

# A waiting page polls every 2 seconds. When a queued run's page has not polled for
# this long, the visitor has left: the run is dropped instead of using their key.
ABANDONED_AFTER_S = 90
# Finished runs stay in memory this long, for their page. Done runs are also on disk.
KEEP_FINISHED_S = 3600


def estimate_seconds(scenario: str, prompts: list[str] | None) -> int:
    """About how long a run takes, from runs on MiniMax-M3.1-Flash (2026-12-19).

    aiperf needs about 10 seconds to start for every step.
    """
    if scenario == "own-prompts":
        return 10 + 4 * len(prompts or [])
    return SCENARIOS[scenario].est_seconds


@dataclass
class Job:
    scenario: str
    model: str
    eu: bool | None
    context_length: int
    ip: str
    api_key: str | None = field(repr=False)
    prompts: list[str] | None = field(default=None, repr=False)
    id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    control: str = field(default_factory=lambda: secrets.token_urlsafe(16), repr=False)
    state: str = "queued"  # queued, running, done, failed, stopped
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    last_seen: float = field(default_factory=time.monotonic)
    est_seconds: int = 60
    progress: dict = field(default_factory=dict)
    result: dict | None = None
    error: str | None = None
    stop_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def active(self) -> bool:
        return self.state in ("queued", "running")


class JobQueue:
    def __init__(self, data_dir: Path, base_url: str, max_parallel: int = 1, max_waiting: int = 10,
                 client_label: str = "benchmark server"):
        self.client_label = client_label
        self.data_dir = data_dir
        self.results_dir = data_dir / "results"
        self.tmp_dir = data_dir / "tmp"
        self.base_url = base_url
        self.max_parallel = max(1, max_parallel)
        self.max_waiting = max_waiting
        self.jobs: dict[str, Job] = {}
        self.waiting: deque[Job] = deque()
        self.running: dict[str, Job] = {}
        self._wake = asyncio.Event()
        self._workers: list[asyncio.Task] = []

    # -- life cycle ---------------------------------------------------------

    async def start(self) -> None:
        self.results_dir.mkdir(parents=True, exist_ok=True)
        # Work folders of runs that a restart interrupted. They can hold prompts.
        shutil.rmtree(self.tmp_dir, ignore_errors=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self._workers = [asyncio.create_task(self._worker(n)) for n in range(self.max_parallel)]

    async def stop(self) -> None:
        for job in list(self.running.values()):
            job.stop_event.set()
        for job in list(self.waiting):
            self._finish(job, "stopped", "The service restarted before the run started.")
        self.waiting.clear()
        # Give running aiperf processes time to end; the runner kills them on stop.
        deadline = time.monotonic() + 15
        while self.running and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        for task in self._workers:
            task.cancel()

    # -- queue --------------------------------------------------------------

    def submit(self, job: Job) -> None:
        if len(self.waiting) >= self.max_waiting:
            raise QueueFull()
        job.est_seconds = estimate_seconds(job.scenario, job.prompts)
        self.jobs[job.id] = job
        self.waiting.append(job)
        self._wake.set()
        self._prune()

    def active_for_ip(self, ip: str) -> Job | None:
        return next((j for j in self.jobs.values() if j.ip == ip and j.active), None)

    def place(self, job: Job) -> dict:
        """Runs ahead of a waiting job, and seconds until it should start."""
        if job not in self.waiting:
            return {"position": 0, "ahead": 0, "starts_in_s": 0}
        index = self.waiting.index(job)
        now = time.time()
        # Each slot frees up when its run ends; waiting runs take the first free slot.
        slots = [max(5.0, r.est_seconds - (now - (r.started or now))) for r in self.running.values()]
        slots += [0.0] * (self.max_parallel - len(slots))
        heapq.heapify(slots)
        for ahead in list(self.waiting)[:index]:
            heapq.heappush(slots, heapq.heappop(slots) + ahead.est_seconds)
        return {
            "position": index + 1,
            "ahead": index + len(self.running),
            "starts_in_s": round(slots[0]),
        }

    def request_stop(self, job: Job) -> None:
        if job.state == "queued":
            try:
                self.waiting.remove(job)
            except ValueError:
                pass
            self._finish(job, "stopped", "You stopped the run before it started.")
        elif job.state == "running":
            job.stop_event.set()

    # -- results ------------------------------------------------------------

    def saved_result(self, job_id: str) -> dict | None:
        if not job_id.replace("-", "").replace("_", "").isalnum():
            return None
        path = self.results_dir / f"{job_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    # -- internals ----------------------------------------------------------

    async def _worker(self, number: int) -> None:
        while True:
            while not self.waiting:
                self._wake.clear()
                await self._wake.wait()
            job = self.waiting.popleft()
            if time.monotonic() - job.last_seen > ABANDONED_AFTER_S:
                self._finish(job, "stopped", "The run did not start because its page was closed.")
                continue
            self.running[job.id] = job
            try:
                await self._run(job)
            except Exception:  # noqa: BLE001 - one broken run must not stop the queue
                log.exception("run %s crashed", job.id)
                self._finish(job, "failed", "The run failed on our side. Please try again.")
            finally:
                self.running.pop(job.id, None)

    async def _run(self, job: Job) -> None:
        job.state = "running"
        job.started = time.time()
        workdir = Path(tempfile.mkdtemp(prefix=f"{job.id}-", dir=self.tmp_dir))

        def on_progress(p: dict) -> None:
            job.progress = p

        try:
            result = await run_scenario(
                job.scenario,
                job.model,
                job.api_key or "",
                workdir=workdir,
                context_length=job.context_length,
                eu=job.eu,
                base_url=self.base_url,
                prompts=job.prompts,
                on_progress=on_progress,
                stop=job.stop_event,
            )
        finally:
            # The work folder holds the prompts and the raw answers: never keep it.
            shutil.rmtree(workdir, ignore_errors=True)
            job.api_key = None
            job.prompts = None
        result["id"] = job.id
        result["client"] = self.client_label
        job.result = result
        if result["status"] == "done":
            path = self.results_dir / f"{job.id}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)
        message = result.get("error")
        if result["status"] == "stopped":
            message = "You stopped the run."
        self._finish(job, result["status"], message)
        log.info("run %s %s: %s on %s, %.0f s", job.id, job.state, job.scenario, job.model, result["duration_s"])

    def _finish(self, job: Job, state: str, error: str | None) -> None:
        job.state = state
        job.error = error
        job.finished = time.time()
        job.api_key = None
        job.prompts = None

    def _prune(self) -> None:
        now = time.time()
        for job_id, job in list(self.jobs.items()):
            if not job.active and job.finished and now - job.finished > KEEP_FINISHED_S:
                del self.jobs[job_id]


class QueueFull(Exception):
    pass
