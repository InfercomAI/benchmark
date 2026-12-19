import asyncio
import importlib
import json
import time

import pytest
from fastapi.testclient import TestClient

KEY = "test-key-1234567890"
MODELS = [
    {"id": "gpt-oss-120b", "eu": True, "context_length": 131072, "reasoning": True, "caching": False},
    {"id": "MiniMax-M3.1-Flash", "eu": False, "context_length": 1000000, "reasoning": True, "caching": True},
]


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MAX_PARALLEL", "1")
    monkeypatch.setenv("RUNS_PER_HOUR", "3")
    from infercom_bench.server import app as app_module
    from infercom_bench.server import jobs

    app_module = importlib.reload(app_module)
    monkeypatch.setattr(app_module, "chat_models", lambda base_url: MODELS)
    seen = {}

    async def fake_run(scenario, model, api_key, *, workdir, stop, on_progress, **kw):
        seen[model] = {"key": api_key, "workdir": workdir, "prompts": kw.get("prompts")}
        (workdir / "prompt.txt").write_text("secret prompt")
        for n in range(4):
            if stop.is_set():
                return _result(scenario, model, "stopped")
            on_progress({"done": n, "total": 4, "step": "Quick check", "rows": [], "done_steps": []})
            await asyncio.sleep(0.1)
        return _result(scenario, model, "done")

    monkeypatch.setattr(jobs, "run_scenario", fake_run)
    with TestClient(app_module.app) as client:
        yield client, app_module, seen, tmp_path


def _result(scenario, model, status):
    return {"scenario": scenario, "scenario_name": "Quick check", "model": model, "eu": False, "status": status,
            "error": None, "duration_s": 0.4, "steps": [], "summary": {}}


def post(client, ip, **body):
    payload = {"scenario": "quick-check", "model": "MiniMax-M3.1-Flash", "api_key": KEY, **body}
    return client.post("/api/runs", json=payload, headers={"X-Forwarded-For": ip})


def wait_for(client, job_id, states, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        view = client.get(f"/api/runs/{job_id}").json()
        if view["state"] in states:
            return view
        time.sleep(0.05)
    raise AssertionError(f"run {job_id} stayed {view['state']}")


def test_pages_and_meta(server):
    client, *_ = server
    assert client.get("/").status_code == 200
    assert client.get("/r/abc").status_code == 200
    assert client.get("/healthz").json()["ok"] is True
    assert [s["key"] for s in client.get("/api/meta").json()["scenarios"]][0] == "quick-check"
    assert client.get("/api/models").json()["models"][0]["id"] == "gpt-oss-120b"


def test_queue_order_and_result(server):
    client, app_module, seen, data = server
    first = post(client, "1.1.1.1").json()
    second = post(client, "2.2.2.2", model="gpt-oss-120b").json()
    assert second["state"] == "queued"
    assert second["ahead"] >= 1
    assert second["starts_in_s"] > 0
    assert "control" in second

    done = wait_for(client, second["id"], {"done"})
    assert done["result"]["status"] == "done"
    assert wait_for(client, first["id"], {"done"})
    # The key reached the runner, and the work folder with the prompts is gone.
    assert seen["gpt-oss-120b"]["key"] == KEY
    assert not seen["gpt-oss-120b"]["workdir"].exists()
    # The saved result has no key, and it is served after the job leaves memory.
    saved = (data / "results" / f"{second['id']}.json").read_text()
    assert KEY not in saved
    app_module.queue.jobs.clear()
    assert client.get(f"/api/runs/{second['id']}").json()["result"]["model"] == "gpt-oss-120b"
    assert client.get("/api/runs/doesnotexist").status_code == 404


def test_one_active_run_per_ip(server):
    client, *_ = server
    first = post(client, "3.3.3.3").json()
    again = post(client, "3.3.3.3")
    assert again.status_code == 409
    assert again.json()["detail"]["id"] == first["id"]
    wait_for(client, first["id"], {"done"})


def test_rate_limit(server):
    client, *_ = server
    for _ in range(3):
        job = post(client, "4.4.4.4").json()
        wait_for(client, job["id"], {"done"})
    assert post(client, "4.4.4.4").status_code == 429


def test_full_line_is_refused_with_a_message(server):
    client, app_module, *_ = server
    app_module.queue.max_waiting = 1
    running = post(client, "6.6.6.1").json()
    wait_for(client, running["id"], {"running"})
    waiting = post(client, "6.6.6.2").json()
    assert waiting["state"] == "queued"
    full = post(client, "6.6.6.3")
    assert full.status_code == 503
    assert full.json()["detail"] == "The line is full right now. Please try again in a few minutes."
    wait_for(client, waiting["id"], {"done"})
    # A refused run does not count against the visitor's hourly limit or block a new try.
    again = post(client, "6.6.6.3")
    assert again.status_code == 201
    wait_for(client, again.json()["id"], {"done"})


def test_stop_needs_control_token(server):
    client, *_ = server
    running = post(client, "5.5.5.5").json()
    queued = post(client, "6.6.6.6").json()
    assert client.post(f"/api/runs/{queued['id']}/stop", json={"control": "wrong"}).status_code == 404
    view = client.post(f"/api/runs/{queued['id']}/stop", json={"control": queued["control"]}).json()
    assert view["state"] == "stopped"
    wait_for(client, running["id"], {"running"})
    client.post(f"/api/runs/{running['id']}/stop", json={"control": running["control"]})
    assert wait_for(client, running["id"], {"stopped", "done"})["state"] == "stopped"


def test_validation_never_echoes_the_key(server):
    client, *_ = server
    bad = client.post("/api/runs", json={"model": "x", "api_key": KEY})
    assert bad.status_code == 422
    assert KEY not in bad.text
    assert post(client, "7.7.7.7", model="not-a-model").status_code == 422
    assert post(client, "7.7.7.7", api_key="short").status_code == 422


def test_own_prompts_are_validated(server):
    client, _, seen, _ = server
    assert post(client, "8.8.8.8", scenario="own-prompts", prompts="no json").status_code == 422
    job = post(client, "8.8.8.8", scenario="own-prompts", prompts='{"prompt":"hello"}').json()
    wait_for(client, job["id"], {"done"})
    assert seen["MiniMax-M3.1-Flash"]["prompts"] == ["hello"]


def test_prompt_caching_only_on_caching_models(server):
    client, *_ = server
    refused = post(client, "9.9.9.1", scenario="prompt-caching", model="gpt-oss-120b")
    assert refused.status_code == 422
    assert "no prompt caching" in refused.json()["detail"]
    assert "241,150" in refused.json()["detail"]
    job = post(client, "9.9.9.2", scenario="prompt-caching", model="MiniMax-M3.1-Flash").json()
    wait_for(client, job["id"], {"done"})


def test_usage_estimates(server):
    client, *_ = server
    quick = client.get("/api/commands", params={"scenario": "quick-check", "model": "gpt-oss-120b"}).json()
    assert (quick["requests"], quick["input_tokens"], quick["output_tokens"]) == (10, 10000, 5000)
    long = client.get("/api/commands", params={"scenario": "long-context", "model": "gpt-oss-120b"}).json()
    assert (long["requests"], long["input_tokens"], long["output_tokens"]) == (6, 272000, 1200)
    own = client.get("/api/commands", params={"scenario": "own-prompts", "model": "gpt-oss-120b"}).json()
    assert own["input_tokens"] is None and own["output_tokens"] == 500


def test_security_headers(server):
    client, *_ = server
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
