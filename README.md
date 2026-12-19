# Infercom benchmark

Workload scenarios for [api.infercom.ai](https://docs.infercom.ai), measured with
[NVIDIA aiperf](https://github.com/ai-dynamo/aiperf) (Apache-2.0). We write the
scenarios; aiperf sends the requests and takes the timings.

The same code runs the hosted site at benchmark.infercom.ai and the command line on
your own machine. From your machine, the network time in the results is yours.

## Run it yourself

Python 3.11 to 3.13.

```bash
pip install "git+https://github.com/InfercomAI/benchmark@v1.0.6"
export INFERCOM_API_KEY=...          # from https://cloud.infercom.ai
infercom-bench list                  # scenarios, live models, which ones cache prompts
infercom-bench run quick-check --model gpt-oss-120b --out result.json
```

## Scenarios

| Scenario | Question | Requests |
|---|---|---|
| `quick-check` | How fast does one answer start, and how fast does it stream? | 2 warm-up + 8 measured, 1,000 in / 500 out tokens |
| `long-context` | How long do I wait when I send a large document? | 2 each at 4,000, 32,000 and 100,000 input tokens, 200 out. Lengths that do not fit the model's context are skipped |
| `prompt-caching` | How much faster is a request when the prompt starts the same way? | 13 requests with the same long start (about 18,500 tokens, unique to the run) and a different short question. Only on models with a price for cached input in the live model list; on others the CLI stops unless you add `--force` |
| `own-prompts` | How fast is it with my real prompts? | Up to 20 prompts. On the site: typed into boxes or loaded from a file. CLI: a JSONL file, one `{"prompt": "..."}` per line |

All requests run one at a time (concurrency 1), streaming, against
`/v1/chat/completions`. Token counts come from the server's `usage` fields.

```bash
infercom-bench run own-prompts --model gpt-oss-120b --file my-prompts.jsonl
infercom-bench run long-context --model gpt-oss-120b --keep ./raw   # keep aiperf's raw output
```

## Client and server values

Every result shows two kinds of numbers:

- **Client** (orange on the site): measured by aiperf where it runs, network included.
- **Server**: reported by the API itself in the `usage` object of each streamed
  response (`time_to_first_token`, `completion_tokens_after_first_per_sec`,
  `total_latency`, `prompt_tokens_details.cached_tokens`).

The difference between the two is the time between the client and the model server:
Infercom's API gateway, the forwarding to the processing region for models outside the EU,
and any wait before the model starts. Network transfer is a small part: aiperf measured
63 ms or less to send a 100,000-token request (432 KB).

Prompt caching works in blocks of 4,096 tokens, and each serving instance keeps its
own cache. A model that returns no `cached_tokens` field is shown as "not reported".

## Hosted site

```bash
pip install ".[server]"
uvicorn infercom_bench.server.app:app --port 8000
```

Or build the `Dockerfile`. One aiperf run needs about 1 GB of memory, so the site
runs `MAX_PARALLEL` runs at once (default 1) and puts the others in a line with a
waiting page. The server holds a visitor's API key in memory for that run only. It is
never written to disk or to a log, and it is not part of the saved result. The page
keeps the key in the browser tab (sessionStorage, gone when the tab closes) so a
second test needs no new paste, and a strict Content Security Policy allows no script
but the page's own. Before each run the page shows the requests and the input and
output tokens the run will use. Prompts from
`own-prompts` are deleted with the run's work folder.

| Setting | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` | Where completed results are saved (`results/<id>.json`) |
| `MAX_PARALLEL` | `1` | aiperf runs at the same time |
| `MAX_WAITING` | `10` | Runs that can wait in line |
| `RUNS_PER_HOUR` | `10` | Runs one IP address can start in an hour |
| `FORWARDED_HOPS` | `1` | Reverse proxies in front of the app that add `X-Forwarded-For` |
| `CLIENT_LABEL` | `benchmark server` | Where the measuring client runs, shown on every result |
| `INFERCOM_BASE_URL` | `https://api.infercom.ai` | The API under test |

## Development

```bash
uv venv && uv pip install -e ".[dev]"
pytest
```

`tests/make_fixtures.py` turns a real run (`--keep DIR`) into small test fixtures
without prompts or answers.

## Licence

Apache-2.0. aiperf is Apache-2.0, copyright NVIDIA. The bundled Roboto and Roboto Mono
fonts are under the SIL Open Font License 1.1 (`src/infercom_bench/web/fonts/OFL.txt`).

The Infercom name and logo are not covered by the Apache License. See `NOTICE`.

Results are indicative only, subject to change with model and platform updates.
