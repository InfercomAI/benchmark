"""Scenario definitions.

A scenario is one or more aiperf runs ("steps"). Each step is described by the aiperf
flags it adds to the common flags in runner.py, so every result can show the exact
command that produced it.
"""

from __future__ import annotations

import json
import random
import secrets
from dataclasses import dataclass, field
from pathlib import Path

# Prompt caching works in blocks of 4,096 tokens. The shared start must fill four
# blocks (16,384 tokens) on every model's own tokenizer. aiperf's built-in tokenizer
# (o200k) counts about 5% more tokens than MiniMax does, so we aim above that.
SHARED_PROMPT_TOKENS = 18_500
LONG_CONTEXT_LENGTHS = (4_000, 32_000, 100_000)
MAX_OWN_PROMPTS = 20
MAX_OWN_PROMPT_CHARS = 60_000


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    args: tuple[str, ...]
    warmup: int
    measured: int
    params: dict = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.warmup + self.measured


@dataclass(frozen=True)
class Scenario:
    key: str
    name: str
    question: str
    meta: str
    est_seconds: int
    needs_file: bool = False


SCENARIOS: dict[str, Scenario] = {
    s.key: s
    for s in (
        Scenario(
            "quick-check",
            "Quick check",
            "How fast does one answer start, and how fast does it stream?",
            "10 requests - 1,000 in / 500 out tokens",
            40,
        ),
        Scenario(
            "long-context",
            "Long context",
            "How long do I wait when I send a large document?",
            "6 requests - 4k, 32k, 100k in",
            75,
        ),
        Scenario(
            "prompt-caching",
            "Prompt caching",
            "How much faster is a request when the prompt starts the same way?",
            "13 requests - 18k shared start",
            45,
        ),
        Scenario(
            "own-prompts",
            "Your own prompts",
            "How fast is it with my real prompts?",
            "Up to 20 requests - typed or from a file",
            60,
            needs_file=True,
        ),
    )
}


def _shared_prompt(path: Path, marker: str) -> None:
    """Write a system prompt of about SHARED_PROMPT_TOKENS tokens.

    It starts with a marker unique to the run, so this run never reads a cache that
    another run (or another account) wrote, and never warms one for anybody else.
    """
    import tiktoken

    enc = tiktoken.get_encoding("o200k_base")
    words = (
        "system service request policy customer account invoice report model data region "
        "token latency cache answer document contract record audit schedule review support "
        "ticket update release network storage compute memory queue partner market product "
        "order delivery quality safety compliance legal finance planning operations engineering"
    ).split()
    rng = random.Random(7)
    head = f"Run {marker}. You are a helpful assistant for an operations team.\n\n"
    parts, count = [head], len(enc.encode(head))
    while count < SHARED_PROMPT_TOKENS:
        sentence = " ".join(rng.choice(words) for _ in range(rng.randint(8, 18))).capitalize() + ". "
        parts.append(sentence)
        count += len(enc.encode(sentence))
    path.write_text("".join(parts), encoding="utf-8")


def parse_own_prompts(text: str) -> list[str]:
    """Read a JSONL file: one JSON object per line with "prompt" or "text"."""
    prompts: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Line {number} is not valid JSON.") from exc
        value = obj.get("prompt", obj.get("text")) if isinstance(obj, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'Line {number} needs a "prompt" field with text.')
        if len(value) > MAX_OWN_PROMPT_CHARS:
            raise ValueError(f"Line {number} is longer than {MAX_OWN_PROMPT_CHARS:,} characters.")
        prompts.append(value)
    if not prompts:
        raise ValueError("The file holds no prompts.")
    if len(prompts) > MAX_OWN_PROMPTS:
        raise ValueError(f"The file holds {len(prompts)} prompts. The limit is {MAX_OWN_PROMPTS}.")
    return prompts


def estimate_input_tokens(steps: list[Step]) -> int | None:
    """About how many input tokens a run sends (aiperf's tokenizer; models count +-10%)."""
    total = 0
    for step in steps:
        if "isl" not in step.params:
            return None
        total += step.total * (step.params["isl"] + step.params.get("shared_tokens", 0))
    return total


def estimate_output_tokens(steps: list[Step]) -> int:
    """The most output tokens a run can produce (max tokens per request; reasoning counts)."""
    return sum(step.total * step.params.get("osl", 0) for step in steps)


NO_CACHING = (
    "{model} offers no prompt caching today, so this test would only use your tokens "
    "(about {tokens:,} input tokens) and show no cache hits."
)


def build_steps(
    scenario: str,
    *,
    context_length: int,
    workdir: Path,
    prompts: list[str] | None = None,
) -> list[Step]:
    """Return the aiperf steps for a scenario. Writes any input files into workdir."""
    if scenario == "quick-check":
        return [
            Step(
                "main",
                "Quick check",
                (
                    "--synthetic-input-tokens-mean", "1000", "--synthetic-input-tokens-stddev", "0",
                    "--output-tokens-mean", "500", "--output-tokens-stddev", "0",
                    "--warmup-request-count", "2", "--request-count", "8",
                    "--cache-bust", "first-turn-prefix",
                ),
                warmup=2,
                measured=8,
                params={"isl": 1000, "osl": 500},
            )
        ]

    if scenario == "long-context":
        steps = []
        for isl in LONG_CONTEXT_LENGTHS:
            # Leave room for a tokenizer that counts up to 20% more, plus the output.
            if isl * 1.2 + 700 > context_length:
                continue
            steps.append(
                Step(
                    f"isl-{isl}",
                    f"{isl:,} input tokens",
                    (
                        "--synthetic-input-tokens-mean", str(isl), "--synthetic-input-tokens-stddev", "0",
                        "--output-tokens-mean", "200", "--output-tokens-stddev", "0",
                        "--request-count", "2",
                        "--cache-bust", "first-turn-prefix",
                    ),
                    warmup=0,
                    measured=2,
                    params={"isl": isl, "osl": 200},
                )
            )
        return steps

    if scenario == "prompt-caching":
        system_file = workdir / "shared-start.txt"
        _shared_prompt(system_file, secrets.token_hex(8))
        return [
            Step(
                "main",
                "Prompt caching",
                (
                    "--system-prompt-file", str(system_file),
                    "--synthetic-input-tokens-mean", "50", "--synthetic-input-tokens-stddev", "0",
                    "--output-tokens-mean", "50", "--output-tokens-stddev", "0",
                    "--request-count", "13",
                ),
                warmup=0,
                measured=13,
                params={"shared_tokens": SHARED_PROMPT_TOKENS, "isl": 50, "osl": 50},
            )
        ]

    if scenario == "own-prompts":
        if not prompts:
            raise ValueError("This scenario needs your prompts.")
        input_file = workdir / "own-prompts.jsonl"
        with input_file.open("w", encoding="utf-8") as fh:
            for prompt in prompts:
                fh.write(json.dumps({"text": prompt}) + "\n")
        return [
            Step(
                "main",
                "Your own prompts",
                (
                    "--input-file", str(input_file), "--custom-dataset-type", "single_turn",
                    "--output-tokens-mean", "500", "--output-tokens-stddev", "0",
                    "--request-count", str(len(prompts)),
                ),
                warmup=0,
                measured=len(prompts),
                params={"prompts": len(prompts), "osl": 500},
            )
        ]

    raise ValueError(f"Unknown scenario: {scenario}")
