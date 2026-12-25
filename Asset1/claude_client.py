"""One place for all Claude API calls of Asset1: client, model setting, prices, cost log and the budget stop."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

import anthropic
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")                # the API key of the course; never printed
MODEL = os.environ.get("ASSET1_MODEL", "claude-haiku-5-5")
EFFORT = os.environ.get("ASSET1_EFFORT", "medium")      # how much Claude thinks: low, medium, high
COST_LOG = HERE / "api_costs.jsonl"
STOP_AT_USD = 7.50                               # the budget for all of Asset1 is USD 8.00
# USD per million tokens: input, cache write, cache read, output. Haiku costs five times more above 100,000 input tokens.
PRICES = {"claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50), "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00)}


class BudgetReached(Exception):
    pass


def spent() -> float:
    return sum(json.loads(line)["usd"] for line in COST_LOG.read_text().splitlines()) if COST_LOG.exists() else 0.0


def cost(model: str, u: Any) -> float:
    write, read = u.cache_creation_input_tokens or 0, u.cache_read_input_tokens or 0
    p = PRICES[model]
    usd = (u.input_tokens * p[0] + write * p[1] + read * p[2] + u.output_tokens * p[3]) / 1e6
    return usd * 5 if "haiku" in model and u.input_tokens + write + read > 100_000 else usd


def ask(purpose: str, model: str = MODEL, **request: Any) -> tuple[Any, float]:
    """Sends one request, writes its cost to the log and returns the message and the cost."""
    if spent() >= STOP_AT_USD:
        raise BudgetReached(f"Asset1 has used USD {spent():.2f} of its API budget. No more calls.")
    with anthropic.Anthropic().messages.stream(model=model, **request) as stream:
        message = stream.get_final_message()
    usd = cost(model, message.usage)
    with COST_LOG.open("a") as fh:
        fh.write(json.dumps({"time": dt.datetime.now().isoformat(timespec="seconds"), "purpose": purpose, "model": model, "usd": round(usd, 6),
                             "input": message.usage.input_tokens, "output": message.usage.output_tokens}) + "\n")
    return message, usd
