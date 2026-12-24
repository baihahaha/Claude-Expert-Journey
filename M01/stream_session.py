"""stream_session.py: M01.7 toolkit module.

Production streaming helpers:

    record_events()          consume a raw SSE event stream; count event types,
                             measure time to first token and output speed, and
                             keep unknown event types instead of crashing on them
    stream_with_recovery()   stream text; if the stream breaks after some text has
                             arrived, resume with a continuation request
                             (the documented pattern for Claude 4.6+ models) and
                             stitch the parts together

Recovery covers TEXT only: thinking and tool_use blocks cannot be partially recovered.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

KNOWN_EVENTS = {"message_start", "content_block_start", "content_block_delta",
                "content_block_stop", "message_delta", "message_stop", "ping", "error"}


@dataclass
class StreamStats:
    events: Counter = field(default_factory=Counter)        # event type -> count
    deltas: Counter = field(default_factory=Counter)        # delta type -> count
    unknown: list = field(default_factory=list)             # event types we didn't expect
    ttft_s: Optional[float] = None                          # first text_delta
    total_s: Optional[float] = None
    output_tokens: Optional[int] = None                     # from the LAST message_delta (cumulative)
    stop_reason: Optional[str] = None

    @property
    def output_tps(self) -> Optional[float]:
        """Output tokens per second after the first token (what fast mode improves)."""
        if self.output_tokens and self.ttft_s is not None and self.total_s and self.total_s > self.ttft_s:
            return self.output_tokens / (self.total_s - self.ttft_s)
        return None


def record_events(events: Iterable[Any], clock: Callable[[], float] = time.monotonic,
                  on_text: Optional[Callable[[str], None]] = None,
                  start: Optional[float] = None) -> StreamStats:
    """Consume raw stream events (client.messages.create(..., stream=True)).

    Pass `start=clock()` taken BEFORE create(): create() returns only once the
    response headers arrive, so starting the clock inside would hide most of the TTFT.
    """
    st = StreamStats()
    t0 = clock() if start is None else start
    for ev in events:
        etype = getattr(ev, "type", None)
        st.events[etype] += 1
        if etype not in KNOWN_EVENTS:
            st.unknown.append(etype)                   # new event types may appear: never crash
            continue
        if etype == "content_block_delta":
            dtype = ev.delta.type
            st.deltas[dtype] += 1
            if dtype == "text_delta":
                if st.ttft_s is None:
                    st.ttft_s = clock() - t0
                if on_text:
                    on_text(ev.delta.text)
        elif etype == "message_delta":
            # usage in message_delta is CUMULATIVE: overwrite, never add
            st.output_tokens = ev.usage.output_tokens
            st.stop_reason = ev.delta.stop_reason or st.stop_reason
    st.total_s = clock() - t0
    return st


class SimulatedDrop(ConnectionError):
    """Raised by tests to imitate a connection that dies mid-stream."""


CONTINUE_PROMPT = ("Your previous response was interrupted. It ended with the text inside <partial>:\n"
                   "<partial>\n{tail}\n</partial>\n"
                   "Write ONLY the rest of that response, starting with the very next word after the "
                   "partial text. Do not repeat any of it, do not comment on the interruption, and do not "
                   "add an introduction.")


def clean_cut(text: str) -> str:
    """Drop a half-written trailing word so the continuation starts at a word boundary."""
    if not text or text[-1].isspace():
        return text
    cut = max(text.rfind(" "), text.rfind("\n"))
    return text[: cut + 1] if cut > 0 else text


@dataclass
class RecoveryResult:
    text: str
    attempts: list                 # one dict per attempt: chars received, error, kind
    final_message: Any = None


def stream_with_recovery(client, params: dict, max_resumes: int = 2,
                         drop_after_chars: Optional[int] = None,
                         recoverable: tuple = (ConnectionError,),
                         tail_chars: int = 400) -> RecoveryResult:
    """Stream a text answer and survive interruptions.

    * No text received yet  -> plain retry of the original request.
    * Some text received    -> continuation request: original messages + a user
      message quoting the tail of the partial text, asking to continue.
    `drop_after_chars` simulates a dropped connection on the FIRST attempt only.
    `recoverable` should include anthropic.APIConnectionError / APIStatusError in real use.
    """
    import anthropic
    recoverable = tuple(set(recoverable) | {anthropic.APIConnectionError, SimulatedDrop})
    text, attempts, final = "", [], None
    for attempt in range(max_resumes + 1):
        req = dict(params)
        kind = "original"
        if text:
            kind = "continuation"
            req["messages"] = list(params["messages"]) + [
                {"role": "user", "content": CONTINUE_PROMPT.format(tail=text[-tail_chars:])}]
        got = ""
        try:
            with client.messages.stream(**req) as stream:
                for chunk in stream.text_stream:
                    got += chunk
                    if drop_after_chars and attempt == 0 and len(got) >= drop_after_chars:
                        raise SimulatedDrop(f"connection dropped after {len(got)} chars")
                final = stream.get_final_message()
            text += got
            attempts.append({"kind": kind, "chars": len(got), "error": None,
                             "stop_reason": final.stop_reason})
            return RecoveryResult(text, attempts, final)
        except recoverable as e:
            text = clean_cut(text + got)              # keep what arrived, minus a half word
            attempts.append({"kind": kind, "chars": len(got), "error": type(e).__name__})
    raise RuntimeError(f"stream failed after {len(attempts)} attempts: {attempts}")


# ---------------------------------------------------------------------------
# Offline tests (fake event objects)
# ---------------------------------------------------------------------------
def self_test() -> None:
    from types import SimpleNamespace as NS

    def delta(t, **kw):
        return NS(type="content_block_delta", delta=NS(type=t, **kw))

    events = [NS(type="message_start"), NS(type="content_block_start"), NS(type="ping"),
              delta("text_delta", text="Hel"), delta("text_delta", text="lo"),
              NS(type="content_block_stop"),
              NS(type="message_delta", delta=NS(stop_reason=None), usage=NS(output_tokens=1)),
              NS(type="brand_new_event"),
              NS(type="message_delta", delta=NS(stop_reason="end_turn"), usage=NS(output_tokens=5)),
              NS(type="message_stop")]
    ticks = iter([0.0, 0.5, 2.5])
    seen = []
    st = record_events(events, clock=lambda: next(ticks), on_text=seen.append)
    assert "".join(seen) == "Hello"
    assert st.events["ping"] == 1 and st.deltas["text_delta"] == 2
    assert st.unknown == ["brand_new_event"]
    assert st.output_tokens == 5, "cumulative usage must be overwritten, not summed"
    assert st.stop_reason == "end_turn" and st.ttft_s == 0.5 and st.output_tps == 2.5
    assert "<partial>" in CONTINUE_PROMPT.format(tail="abc")
    assert clean_cut("Iceberg snapshots exp") == "Iceberg snapshots " and clean_cut("done. ") == "done. "
    print("stream_session self_test: all checks passed")


if __name__ == "__main__":
    self_test()
