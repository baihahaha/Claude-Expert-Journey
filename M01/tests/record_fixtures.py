"""Re-record the replay cassettes in tests/fixtures (live API, ~$0.0002).

Run only when a recording must change:  python tests/record_fixtures.py
"""
from pathlib import Path

import anthropic
from dotenv import find_dotenv, load_dotenv

from claudekit.testing import recorded_client

FIX = Path(__file__).parent / "fixtures"
MODEL = "claude-haiku-5-5"
LOW = {"effort": "low"}

REQUESTS = {
    "message_ok": dict(model=MODEL, max_tokens=200, output_config=LOW, messages=[
        {"role": "user", "content": "In one sentence: what does a data catalog do?"}]),
    "truncated": dict(model=MODEL, max_tokens=8, output_config=LOW, messages=[
        {"role": "user", "content": "List five lakehouse table formats with one line each."}]),
    "tool_use": dict(model=MODEL, max_tokens=300, output_config=LOW,
        tools=[{"name": "get_row_count", "description": "Return the row count of a lakehouse table.",
                "input_schema": {"type": "object", "properties": {"table": {"type": "string"}},
                                 "required": ["table"]}}],
        messages=[{"role": "user", "content": "How many rows are in sales.orders? Use the tool."}]),
    "not_found": dict(model="claude-haiku-9-9", max_tokens=10, messages=[
        {"role": "user", "content": "hi"}]),
}
STREAM = dict(model=MODEL, max_tokens=200, output_config=LOW, messages=[
    {"role": "user", "content": "In two sentences: what is a medallion architecture?"}])


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    for name, params in REQUESTS.items():
        c = recorded_client(FIX / f"{name}.json", "record")
        try:
            m = c.messages.create(**params)
            print(name, "->", m.stop_reason)
        except anthropic.APIStatusError as e:
            print(name, "->", e.status_code, e.type)
    c = recorded_client(FIX / "stream_ok.json", "record")
    with c.messages.stream(**STREAM) as s:
        print("stream_ok ->", s.get_final_message().stop_reason)


if __name__ == "__main__":
    main()
