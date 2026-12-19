"""The hosted site: one page to set up a run, a queue, and a permanent link per result.

Run it with:  uvicorn infercom_bench.server.app:app --host 0.0.0.0 --port 8000

Settings (environment):
  DATA_DIR              where results are saved (default ./data)
  MAX_PARALLEL          aiperf runs at the same time (default 1; about 1 GB each)
  MAX_WAITING           runs that can wait in line (default 10)
  RUNS_PER_HOUR         runs one IP address can start in an hour (default 10)
  FORWARDED_HOPS        reverse proxies in front of the app that add X-Forwarded-For (default 1)
  INFERCOM_BASE_URL     the API that is measured (default https://api.infercom.ai)
  CLIENT_LABEL          where the measuring client runs, shown on every result
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import tempfile
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import AIPERF_VERSION, DEFAULT_BASE_URL, __version__
from ..catalogue import chat_models
from ..runner import display_command
from ..scenarios import (
    NO_CACHING,
    SCENARIOS,
    build_steps,
    estimate_input_tokens,
    estimate_output_tokens,
    parse_own_prompts,
)
from .jobs import Job, JobQueue, QueueFull

WEB = Path(__file__).resolve().parent.parent / "web"
DATA_DIR = Path(os.environ.get("DATA_DIR", "data")).resolve()
BASE_URL = os.environ.get("INFERCOM_BASE_URL", DEFAULT_BASE_URL)
MAX_PARALLEL = int(os.environ.get("MAX_PARALLEL", "1"))
MAX_WAITING = int(os.environ.get("MAX_WAITING", "10"))
RUNS_PER_HOUR = int(os.environ.get("RUNS_PER_HOUR", "10"))
FORWARDED_HOPS = int(os.environ.get("FORWARDED_HOPS", "1"))
CLIENT_LABEL = os.environ.get("CLIENT_LABEL", "benchmark server")
MAX_BODY = 2 * 1024 * 1024
CATALOGUE_TTL = 300

queue = JobQueue(DATA_DIR, BASE_URL, max_parallel=MAX_PARALLEL, max_waiting=MAX_WAITING, client_label=CLIENT_LABEL)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Run events only (id, scenario, model, status). No IP addresses, no keys, no prompts.
    if not logging.getLogger("infercom_bench").handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger("infercom_bench").addHandler(handler)
        logging.getLogger("infercom_bench").setLevel(logging.INFO)
    await queue.start()
    yield
    await queue.stop()


app = FastAPI(title="Infercom benchmark", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    # FastAPI's default answer repeats the request body, and the body holds the API key.
    fields = sorted({".".join(str(p) for p in e.get("loc", [])[1:]) for e in exc.errors()})
    return JSONResponse({"detail": f"Missing or invalid: {', '.join(fields) or 'request'}."}, status_code=422)


@app.middleware("http")
async def limits(request: Request, call_next):
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY:
        return JSONResponse({"detail": "The request is too large."}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    # The page keeps the visitor's key in sessionStorage: allow no script but our own.
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    )
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# -- helpers ----------------------------------------------------------------

def client_ip(request: Request) -> str:
    forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if FORWARDED_HOPS and len(forwarded) >= FORWARDED_HOPS:
        # The last entries come from our own proxies; anything before them is the client's say.
        return forwarded[-FORWARDED_HOPS]
    return request.client.host if request.client else "unknown"


_catalogue: dict = {"at": 0.0, "models": []}


async def models() -> list[dict]:
    if time.monotonic() - _catalogue["at"] > CATALOGUE_TTL or not _catalogue["models"]:
        try:
            _catalogue["models"] = await asyncio.to_thread(chat_models, BASE_URL)
            _catalogue["at"] = time.monotonic()
        except Exception:  # noqa: BLE001 - serve the last list if the API is slow
            if not _catalogue["models"]:
                raise HTTPException(503, "The model list is not available. Please try again in a minute.")
    return _catalogue["models"]


_starts: dict[str, deque] = defaultdict(deque)


def rate_limited(ip: str) -> bool:
    now = time.monotonic()
    starts = _starts[ip]
    while starts and now - starts[0] > 3600:
        starts.popleft()
    return len(starts) >= RUNS_PER_HOUR


def job_view(job: Job) -> dict:
    view = {
        "id": job.id,
        "state": job.state,
        "scenario": job.scenario,
        "scenario_name": SCENARIOS[job.scenario].name,
        "model": job.model,
        "eu": job.eu,
        "est_seconds": job.est_seconds,
        "error": job.error,
    }
    if job.state == "queued":
        view.update(queue.place(job))
    elif job.state == "running":
        p = job.progress
        view.update(
            elapsed_s=round(time.time() - (job.started or time.time())),
            done=p.get("done", 0),
            total=p.get("total"),
            step=p.get("step"),
            rows=p.get("rows", []),
            done_steps=p.get("done_steps", []),
        )
    elif job.result:
        view["result"] = job.result
    return view


# -- pages ------------------------------------------------------------------

@app.get("/", include_in_schema=False)
@app.get("/r/{job_id}", include_in_schema=False)
async def page(job_id: str | None = None):
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True, "running": len(queue.running), "waiting": len(queue.waiting), "version": __version__}


# -- API --------------------------------------------------------------------

@app.get("/api/meta")
async def meta():
    return {
        "version": __version__,
        "aiperf_version": AIPERF_VERSION,
        "base_url": BASE_URL,
        "max_parallel": queue.max_parallel,
        "client_label": CLIENT_LABEL,
        "scenarios": [
            {
                "key": s.key,
                "name": s.name,
                "question": s.question,
                "meta": s.meta,
                "est_seconds": s.est_seconds,
                "needs_file": s.needs_file,
            }
            for s in SCENARIOS.values()
        ],
    }


@app.get("/api/models")
async def list_models():
    return {"models": await models()}


_commands: dict[tuple[str, str], dict] = {}


@app.get("/api/commands")
async def commands(scenario: str, model: str):
    """The aiperf commands a run would use, for the setup page."""
    if scenario not in SCENARIOS:
        raise HTTPException(422, "Choose one of the scenarios.")
    found = next((m for m in await models() if m["id"] == model), None)
    if found is None:
        raise HTTPException(422, "This model is not in the live model list.")
    key = (scenario, model)
    if key not in _commands:
        with tempfile.TemporaryDirectory() as tmp:
            steps = build_steps(scenario, context_length=found["context_length"], workdir=Path(tmp), prompts=["x"])
            _commands[key] = {
                "commands": [display_command(model, BASE_URL, s.args, Path(tmp)) for s in steps],
                "requests": sum(s.total for s in steps),
                "input_tokens": estimate_input_tokens(steps),
                # Per request for own-prompts: the page multiplies by the visitor's prompt count.
                "output_tokens": estimate_output_tokens(steps),
            }
    return _commands[key]


class RunRequest(BaseModel):
    scenario: str
    model: str
    api_key: str = Field(repr=False)
    prompts: str | None = Field(default=None, repr=False)


@app.post("/api/runs", status_code=201)
async def create_run(body: RunRequest, request: Request):
    if body.scenario not in SCENARIOS:
        raise HTTPException(422, "Choose one of the scenarios.")
    model = next((m for m in await models() if m["id"] == body.model), None)
    if model is None:
        raise HTTPException(422, "This model is not in the live model list.")
    if body.scenario == "prompt-caching" and not model.get("caching"):
        tokens = (await commands(body.scenario, model["id"]))["input_tokens"] or 0
        raise HTTPException(422, NO_CACHING.format(model=model["id"], tokens=tokens))
    key = body.api_key.strip()
    if not 8 <= len(key) <= 256 or any(c.isspace() for c in key):
        raise HTTPException(422, "Enter your Infercom API key.")
    prompts = None
    if SCENARIOS[body.scenario].needs_file:
        try:
            prompts = parse_own_prompts(body.prompts or "")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    ip = client_ip(request)
    current = queue.active_for_ip(ip)
    if current:
        raise HTTPException(409, {"message": "You already have a run in progress.", "id": current.id})
    if rate_limited(ip):
        raise HTTPException(429, f"You started {RUNS_PER_HOUR} runs in the last hour. Please try again later.")

    job = Job(
        scenario=body.scenario,
        model=model["id"],
        eu=model["eu"],
        context_length=model["context_length"],
        ip=ip,
        api_key=key,
        prompts=prompts,
    )
    try:
        queue.submit(job)
    except QueueFull:
        raise HTTPException(503, "The line is full right now. Please try again in a few minutes.") from None
    _starts[ip].append(time.monotonic())
    return {"id": job.id, "control": job.control, **job_view(job)}


@app.get("/api/runs/{job_id}")
async def get_run(job_id: str):
    job = queue.jobs.get(job_id)
    if job:
        job.last_seen = time.monotonic()
        return job_view(job)
    result = queue.saved_result(job_id)
    if result:
        return {"id": job_id, "state": "done", "scenario": result["scenario"], "scenario_name": result["scenario_name"],
                "model": result["model"], "eu": result.get("eu"), "result": result}
    raise HTTPException(404, "This result does not exist, or it was not saved.")


class StopRequest(BaseModel):
    control: str = Field(repr=False)


@app.post("/api/runs/{job_id}/stop")
async def stop_run(job_id: str, body: StopRequest):
    job = queue.jobs.get(job_id)
    if not job or not secrets_equal(job.control, body.control):
        raise HTTPException(404, "This run cannot be stopped from here.")
    queue.request_stop(job)
    return job_view(job)


def secrets_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
