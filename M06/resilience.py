"""M06.8 Resilience engineering: system-level controls around the desk assistant.

    SLOS, slo_report, burn_rate        -> what "working" means, measured; error budget and burn-rate alerts
    RetryBudget                        -> retries capped at a share of traffic, so retries cannot become the outage
    CircuitBreaker                     -> closed / open / half-open per route
    FAILURE_POLICY, REFUSAL_POLICY     -> which failure triggers retry, failover, degrade or stop
    Route, Router                      -> ordered model/surface routes + breakers + budget + degradation ladder
    template_answer, PolicyCache       -> degraded levels that need no model
    simulate                           -> offline outage simulation: naive retries vs budget vs breaker+failover
M01.8 owns one call (SDK retries, timeouts, refusal fallback on one request). This module owns the fleet.
"""
from __future__ import annotations

import json
import math
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

import anthropic
from claudekit.resilient_client import classify_error
from claudekit.token_budget import UsageRecord, price
from evalkit import strategy as st
from evalkit.rca import _resolve

# --------------------------------------------------------------------------- #
# 1. SLOs and error budgets
# --------------------------------------------------------------------------- #
SLOS = [  # (name, target, how measured)
    ("availability", 0.995, "share of questions that got a usable answer (full or degraded) within 30 s"),
    ("full_quality", 0.97, "share answered by an evaluated LLM route (not a degraded level)"),
    ("latency_p95_s", 12.0, "95th percentile end-to-end latency (M06.1 budget)"),
]


def _p95(xs: Sequence[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(math.ceil(0.95 * len(xs))) - 1)] if xs else 0.0


def slo_report(events: Sequence[dict]) -> list[dict]:
    """events: {level: 0..4 (0 full, 1 fallback model, 2 cache, 3 template, 4 unavailable), latency_s}."""
    n = len(events)
    avail = sum(e["level"] < 4 for e in events) / n
    full = sum(e["level"] <= 1 for e in events) / n
    p95 = _p95([e["latency_s"] for e in events])
    rows = []
    for name, target, how in SLOS:
        v = {"availability": avail, "full_quality": full, "latency_p95_s": p95}[name]
        ok = v <= target if name.startswith("latency") else v >= target
        budget = None if name.startswith("latency") else round((1 - v) / (1 - target), 2)
        rows.append({"slo": name, "target": target, "actual": round(v, 4), "met": ok,
                     "error_budget_used": budget})
    return rows


def burn_rate(events: Sequence[dict], target: float, key: Callable[[dict], bool]) -> float:
    """Error rate / allowed error rate. 1.0 burns the budget exactly over the SLO period; 14.4 burns a
    30-day budget in ~2 days (the classic fast-burn page threshold, checked on a long AND a short window)."""
    if not events:
        return 0.0
    bad = sum(1 for e in events if not key(e)) / len(events)
    return bad / (1 - target)


# --------------------------------------------------------------------------- #
# 2. Retry budget and circuit breaker
# --------------------------------------------------------------------------- #
class RetryBudget:
    """Allow retries only while retries <= ratio * requests over a rolling window (plus a small floor)."""

    def __init__(self, ratio: float = 0.1, window_s: float = 10.0, floor: int = 3, clock=time.monotonic):
        self.ratio, self.window, self.floor, self.clock = ratio, window_s, floor, clock
        self.req, self.ret = deque(), deque()

    def _trim(self):
        now = self.clock()
        for q in (self.req, self.ret):
            while q and now - q[0] > self.window:
                q.popleft()

    def on_request(self):
        self.req.append(self.clock())

    def try_retry(self) -> bool:
        self._trim()
        if len(self.ret) < self.floor + self.ratio * len(self.req):
            self.ret.append(self.clock())
            return True
        return False


class CircuitBreaker:
    """closed -> open when failure rate >= threshold over the last `window` calls (min_calls seen);
    open -> half_open after cooldown; half_open lets `probes` calls through; success closes, failure re-opens."""

    def __init__(self, name: str, window: int = 10, min_calls: int = 4, threshold: float = 0.5,
                 cooldown_s: float = 20.0, probes: int = 1, clock=time.monotonic):
        self.name, self.window, self.min_calls, self.threshold = name, window, min_calls, threshold
        self.cooldown, self.probes, self.clock = cooldown_s, probes, clock
        self.state, self.calls, self.opened_at, self.in_flight = "closed", deque(maxlen=window), 0.0, 0
        self.log: list[tuple] = []

    def _set(self, s):
        if s != self.state:
            self.log.append((round(self.clock(), 2), self.state, s))
            self.state = s

    def allow(self) -> bool:
        if self.state == "open" and self.clock() - self.opened_at >= self.cooldown:
            self._set("half_open"); self.in_flight = 0
        if self.state == "closed":
            return True
        if self.state == "half_open" and self.in_flight < self.probes:
            self.in_flight += 1
            return True
        return False

    def record(self, ok: bool):
        if self.state == "half_open":
            if ok:
                self._set("closed"); self.calls.clear()
            else:
                self._set("open"); self.opened_at = self.clock()
            return
        self.calls.append(ok)
        fails = self.calls.count(False)
        if len(self.calls) >= self.min_calls and fails / len(self.calls) >= self.threshold:
            self._set("open"); self.opened_at = self.clock()


# --------------------------------------------------------------------------- #
# 3. Policies: what each failure triggers
# --------------------------------------------------------------------------- #
FAILURE_POLICY = {  # M01.8 error kind -> (retry same route?, fail over?, why)
    "rate_limit": (True, True, "retry after retry-after within budget; sustained 429 = capacity: shift load"),
    "overloaded": (False, True, "529: the service is shedding load; retrying the same route adds load"),
    "server": (True, True, "one budgeted retry, then fail over"),
    "timeout": (False, True, "already waited the timeout; fail over, don't wait twice"),
    "connection": (True, True, "transient network; one budgeted retry"),
    "invalid_request": (False, False, "caller bug: every route will reject it; failing over hides the bug"),
    "authentication": (False, False, "operator fix; page"),
    "permission": (False, False, "operator fix; page"),
    "not_found": (False, False, "wrong or retired model id: page (model lifecycle, M06.10)"),
    "billing": (False, False, "operator fix; page"),
    "too_large": (False, False, "shrink the request"),
    "spend_cap": (False, False, "spend cap reached: every route on this org fails; degrade and page"),
    "gateway_timeout": (False, True, "server-side timeout: fail over (stream long requests)"),
    "conflict": (True, False, "resource state; retry once"),
    "unknown": (False, True, "unclassified: log request-id, fail over"),
}
REFUSAL_POLICY = [  # (model family, mechanism, what to do) - from the platform docs, Dec 2026
    ("claude-sonnet-5-5", "server-side fallbacks: \"default\" (beta server-side-fallback-2026-07-01)",
     "cyber / frontier_llm declines retried on Claude Sonnet 5; bio, reasoning_extraction, general_harms not retried"),
    ("claude-opus-5-5", "server-side fallbacks: \"default\" or array of allowed_fallback_models",
     "routed by refusal category; fallback runs without the original thinking blocks"),
    ("claude-haiku-5-5", "none server-side: the `fallbacks` param is a 400",
     "handle stop_reason=refusal in the client: show a clear decline, route to a human; do not silently retry on "
     "another model"),
    ("Bedrock / Vertex / Foundry", "SDK BetaRefusalFallbackMiddleware + BetaFallbackState", "client-side analogue"),
]


def failure_kind(exc: BaseException) -> str:
    return classify_error(exc).kind


# --------------------------------------------------------------------------- #
# 4. Routes, degradation, router
# --------------------------------------------------------------------------- #
LEVELS = {0: "primary model", 1: "fallback model", 2: "cached (static data only)", 3: "template (no model)",
          4: "unavailable"}


def llm_answer(client: Any, model: str, question: str, system: str = st.PROMPT_V2, max_turns: int = 4,
               timeout: float = 30.0) -> tuple[str, float]:
    """The desk SUT, raising on API failure (the router needs the exception, not a string)."""
    msgs, cost = [{"role": "user", "content": question}], 0.0
    for _ in range(max_turns):
        m = client.with_options(timeout=timeout, max_retries=0).messages.create(
            model=model, max_tokens=1200, system=system, tools=st.TOOLS, messages=msgs, output_config={"effort": "low"})
        cost += price(UsageRecord.from_message(m)).total
        if m.stop_reason == "refusal":
            raise RefusalStop(m)
        msgs.append({"role": "assistant", "content": m.content})
        uses = [b for b in m.content if b.type == "tool_use"]
        if not uses:
            return "".join(b.text for b in m.content if b.type == "text").strip(), cost
        msgs.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": u.id,
                                                  "content": json.dumps(st.tool_exec(u.name, u.input))} for u in uses]})
    return "", cost


class RefusalStop(Exception):
    def __init__(self, msg):
        self.msg = msg
        super().__init__("refusal")


def template_answer(question: str) -> Optional[str]:
    """Level 3: no model. Straight from the lakehouse for single-counterparty lookups; None otherwise."""
    words = re.findall(r"[A-Za-z][A-Za-z.]+", question)
    cps = {c for n in (3, 2, 1) for i in range(len(words)) if (c := _resolve(" ".join(words[i:i + n])))}
    if len(cps) != 1:
        return None
    cp = cps.pop()
    e = st.EXPOSURES[cp]
    u = 100 * e["exposure_musd"] / e["limit_musd"]
    return (f"[Automated lookup: assistant degraded] {cp}: exposure ${e['exposure_musd']:.1f}m, limit "
            f"${e['limit_musd']:.1f}m, utilisation {u:.1f}%, as of {e['as_of']}. Policy guidance unavailable; "
            f"check CP-7.2/7.3 if above 80%.")


class PolicyCache:
    """Level 2: cache only answers built from static data (policy text). Exposure answers are never served from
    cache: a stale exposure number is worse than no number (M06.7 INC-003)."""

    def __init__(self):
        self.store: dict[str, tuple[str, float]] = {}

    @staticmethod
    def cacheable(question: str) -> bool:
        return bool(re.search(r"\bpolicy|rule|CP-\d", question, re.I)) and not _resolve_any(question)

    def put(self, q: str, a: str):
        if self.cacheable(q):
            self.store[q.strip().lower()] = (a, time.time())

    def get(self, q: str) -> Optional[str]:
        hit = self.store.get(q.strip().lower())
        return f"[Cached {time.strftime('%H:%M', time.localtime(hit[1]))}] {hit[0]}" if hit else None


def _resolve_any(q: str) -> bool:
    return any(_resolve(w) for w in re.findall(r"[A-Za-z]+", q))


@dataclass
class Route:
    name: str
    client: Any
    model: str
    level: int                      # 0 primary, 1 fallback
    eval_pass: Optional[float] = None  # the route must have passed the regression suite to be eligible


@dataclass
class Outcome:
    question: str
    level: int
    route: str
    text: str
    latency_s: float
    cost: float
    attempts: list = field(default_factory=list)   # [(route, kind or 'ok')]


class Router:
    def __init__(self, routes: Sequence[Route], *, budget: Optional[RetryBudget] = None, min_eval: float = 0.9,
                 breaker_kw: Optional[dict] = None, cache: Optional[PolicyCache] = None, clock=time.monotonic):
        self.routes = [r for r in routes if r.eval_pass is None or r.eval_pass >= min_eval]
        self.excluded = [r.name for r in routes if r not in self.routes]
        self.breakers = {r.name: CircuitBreaker(r.name, clock=clock, **(breaker_kw or {})) for r in self.routes}
        self.budget = budget or RetryBudget(clock=clock)
        self.cache = cache or PolicyCache()

    def ask(self, question: str) -> Outcome:
        t0, cost, att = time.perf_counter(), 0.0, []
        self.budget.on_request()
        for r in self.routes:
            br = self.breakers[r.name]
            if not br.allow():
                att.append((r.name, f"breaker {br.state}"))
                continue
            tries = 0
            while True:
                try:
                    text, c = llm_answer(r.client, r.model, question)
                    cost += c; br.record(True); att.append((r.name, "ok"))
                    self.cache.put(question, text)
                    return Outcome(question, r.level, r.name, text, time.perf_counter() - t0, cost, att)
                except RefusalStop:
                    att.append((r.name, "refusal"))     # a policy decision, not an outage: don't fail over
                    return Outcome(question, 4, r.name, "This request was declined. It has been routed to the "
                                   "desk's human reviewer.", time.perf_counter() - t0, cost, att)
                except Exception as e:
                    kind = failure_kind(e)
                    att.append((r.name, kind))
                    retry, failover, _ = FAILURE_POLICY.get(kind, (False, True, ""))
                    if kind == "spend_cap":           # org-wide: no LLM route can serve; go straight to degraded levels
                        return self._degrade(question, t0, cost, att)
                    if not failover and not retry:
                        raise
                    br.record(False)
                    if retry and tries == 0 and br.state == "closed" and self.budget.try_retry():
                        tries += 1
                        continue
                    break
        return self._degrade(question, t0, cost, att)

    def _degrade(self, question, t0, cost, att) -> Outcome:
        for level, fn in ((2, self.cache.get), (3, template_answer)):
            a = fn(question)
            if a:
                att.append((LEVELS[level], "ok"))
                return Outcome(question, level, LEVELS[level], a, time.perf_counter() - t0, cost, att)
        return Outcome(question, 4, "none", "The assistant is unavailable. Your question has been logged; the desk "
                       "data team will reply.", time.perf_counter() - t0, cost, att)


class FaultSwitch:
    """Wrap a real client: while `down` is true, every request gets a real SDK exception of `kind`
    (built by a mock transport, so it is exactly what the SDK raises)."""

    def __init__(self, real: Any, kind: str = "overloaded"):
        from claudekit.testing import error_response, fake_client
        status, etype = {"overloaded": (529, "overloaded_error"), "rate_limit": (429, "rate_limit_error"),
                         "server": (500, "api_error")}[kind]
        self.real, self.down = real, False
        self.fake = fake_client(lambda req: error_response(status, etype), max_retries=0)

    def with_options(self, **kw):
        return (self.fake if self.down else self.real).with_options(**kw)


# --------------------------------------------------------------------------- #
# 5. Offline outage simulation
# --------------------------------------------------------------------------- #
def simulate(strategy: str, *, seconds: int = 300, rate: float = 10.0, cap: float = 14.0, outage=(60, 150),
             outage_cap: float = 3.0, fb_cap: float = 6.0, seed: int = 7) -> dict:
    """Per-second model. Primary serves up to `cap` attempts/s (outage_cap during the outage); attempts beyond
    capacity fail fast with 529. Users re-ask (1 retry) after 5 s if they got nothing.
    strategies: naive (3 immediate-ish retries on primary), budget (retries <= 10% of requests),
    breaker (budget + breaker + fail over to a fallback model with fb_cap/s), degrade (breaker + template level)."""
    rng = random.Random(seed)
    pending: dict[int, list] = {}               # second -> list of (req_id, retry_no, user_retry)
    budget_win: deque = deque()
    br_state, br_open_at, recent = "closed", -1, deque(maxlen=20)
    out = {"requests": 0, "primary_attempts": 0, "levels": [0] * 5, "lat": [], "fb_used": 0}
    started: dict[int, int] = {}
    rid = 0
    for t in range(seconds):
        n_new = sum(1 for _ in range(int(rate * 2)) if rng.random() < 0.5) if t < seconds - 40 else 0
        jobs = pending.pop(t, [])
        for _ in range(n_new):
            jobs.append((rid, 0, False)); started[rid] = t; out["requests"] += 1; rid += 1
        rng.shuffle(jobs)
        capacity = outage_cap if outage[0] <= t < outage[1] else cap
        used, fb_used = 0, 0
        while budget_win and t - budget_win[0][0] > 10:
            budget_win.popleft()
        req_10s = sum(1 for _ in budget_win)
        for j, k, user_retry in jobs:
            # breaker
            if strategy in ("breaker", "degrade"):
                if br_state == "open" and t - br_open_at >= 15:
                    br_state = "half_open"
                use_primary = br_state == "closed" or (br_state == "half_open" and used == 0)
            else:
                use_primary = True
            ok = False
            if use_primary:
                out["primary_attempts"] += 1
                ok = used < capacity
                used += 1
                if strategy in ("breaker", "degrade"):
                    if br_state == "half_open":
                        br_state = "closed" if ok else "open"; br_open_at = t if not ok else br_open_at
                        recent.clear()
                    else:
                        recent.append(ok)
                        if len(recent) >= 10 and recent.count(False) / len(recent) >= 0.5:
                            br_state, br_open_at = "open", t
            if ok:
                out["levels"][0] += 1; out["lat"].append(t - started[j] + 2.0); continue
            # failed or skipped primary
            if strategy == "naive" and k < 3:
                pending.setdefault(t + 2 ** k, []).append((j, k + 1, user_retry)); continue
            if strategy in ("budget", "breaker", "degrade") and use_primary and k < 1:
                budget_win.append((t,))
                if len(budget_win) <= 3 + 0.1 * rate * 10:
                    pending.setdefault(t + 1, []).append((j, k + 1, user_retry)); continue
            if strategy in ("breaker", "degrade") and fb_used < fb_cap:
                fb_used += 1; out["fb_used"] += 1
                out["levels"][1] += 1; out["lat"].append(t - started[j] + 4.0); continue
            if strategy == "degrade" and rng.random() < 0.7:          # 70% of traffic are single-name lookups
                out["levels"][3] += 1; out["lat"].append(t - started[j] + 0.3); continue
            if not user_retry:                                          # the analyst asks again
                pending.setdefault(t + 5, []).append((j, 0, True)); continue
            out["levels"][4] += 1; out["lat"].append(t - started[j] + 0.3)
    n = out["requests"]
    lv = out["levels"]
    return {"strategy": strategy, "requests": n, "primary_load_x": round(out["primary_attempts"] / n, 2),
            "full_quality": round((lv[0] + lv[1]) / n, 3), "fallback_model": round(lv[1] / n, 3),
            "degraded": round(lv[3] / n, 3), "unavailable": round(lv[4] / n, 3),
            "availability": round(1 - lv[4] / n, 3), "p95_latency_s": _p95(out["lat"])}
