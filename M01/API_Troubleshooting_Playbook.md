# Claude API Troubleshooting Playbook (M01 deliverable)

Use this when a Claude API integration misbehaves. Work **top to bottom**: each layer assumes the one above it is fine. Every check names the `claudekit` tool that answers it and the lesson that teaches it.

```python
from claudekit import resilient_client, completion_classifier, token_budget, context_diagnostics
```

---

## 0. Triage in five questions

| # | Question | How to answer | If "no" → |
|---|---|---|---|
| 1 | Did an HTTP response arrive? | exception is `APIConnectionError` / `APITimeoutError` | §1 Network & timeouts |
| 2 | Was it 2xx? | `APIStatusError.status_code` | §2 HTTP errors |
| 3 | Did generation finish normally? | `stop_reason == "end_turn"` (or an expected `stop_sequence`) | §3 Stop reasons |
| 4 | Is the content what the code expects? | `completion_classifier.classify(msg)` | §4 Content & parsing |
| 5 | Are cost and latency as planned? | `token_budget.UsageRecord.from_message(msg)`, timings | §5 Cost & latency |

Always capture the **request id** first (`e.request_id`, `msg._request_id`). It is the only key Anthropic support can use.

---

## 1. Network and timeouts (no HTTP response)

| Symptom | Likely cause | Check | Fix | Lesson |
|---|---|---|---|---|
| `APITimeoutError` after long wait | read timeout (default 600 s) hit on a long generation | `worst_case_seconds(max_retries, timeout)` | stream long outputs; set timeout from expected generation time | M0111 §4 |
| `ValueError: Streaming is required…` before any request | SDK's long-request guard: non-streaming call with a large `max_tokens` | the exception is local, nothing was sent | use `messages.stream()` or lower `max_tokens` | M0111 §4 |
| `APIConnectionError` | DNS, proxy, TLS, egress firewall | `AttemptLog` shows `error` and no status | fix network path; the SDK already retried | M0111 §3 |
| `APIConnectionError` in tests | replay cassette mismatch, wrapped by the SDK | `testing.drift_of(e)` | re-record, or fix the code that changed the request | M0112 |
| Billed twice for one logical call | client timeout fired after the server finished, then the retry succeeded | two request ids, both 200 | longer timeout or streaming; don't stack retry loops | M0111 §3 |

## 2. HTTP errors

Branch on `error_code` → `error.type` → status. Never on the message text. `resilient_client.classify_error(e)` gives kind, owner and retryability.

| Status / type | Common causes on current models | Fix | Lesson |
|---|---|---|---|
| 400 `invalid_request_error` | `temperature`/`top_p`/`top_k` sent on API version 2026-10-21 | remove them | M0100, M0101 |
| | `budget_tokens` or `thinking: {type: "disabled"}` where the model forbids it (Opus 5.5; Haiku 5.5 only allows disabled at effort ≤ `high`) | adaptive thinking + `output_config.effort` | M0102 |
| | assistant **prefill** (last message is `assistant`) on Claude 4.6+ models | end with a user turn; use structured outputs | M0101, M0103 |
| | forced `tool_choice` `any`/`tool` on Opus 5.5 / Sonnet 5.5 / Fable 5.x | `auto` + `strict: true` + name the tool in the prompt | M0106 |
| | `prompt is too long` (context window exceeded) | `count_tokens` before sending; `token_budget.AdmissionController` | M0104 |
| | `tool_use` without a matching `tool_result` in the next user turn, or ids don't match | `tool_exchange` transcript checks | M0107 |
| | edited history replayed with thinking blocks (signature/binding error) | keep history append-only | M0102, M0105 |
| | unsupported param for the endpoint (`speed`, `stream` in a batch → errored result instead) | `batch_runner.check_params` | M0110 |
| 401 `authentication_error` | key revoked/missing; OAuth token sent as `x-api-key`; stale key shadowing a valid token | `platform_access.credential_source()` | M0100 |
| 403 `permission_error` | workspace / region / verification restriction | Console access settings | M0100 |
| 404 `not_found_error` | model ID typo, retired model, **or model not enabled for your org** | `client.models.list()` / `CapabilityMatrix` | M0100 |
| 413 `request_too_large` | HTTP body over the size limit (large images/PDFs inline) | Files API; resize; chunk | M0109 |
| 429 `rate_limit_error` | RPM / ITPM / OTPM exhausted | `RateLimitSnapshot.from_headers(...).tightest()` | M0111 §5 |
| 429 + `enforced_spend_limit_reached` | monthly spend cap: **not retryable** | raise tier / wait | M0111 §2 |
| 500 `api_error`, 504 `timeout_error`, 529 `overloaded_error` | transient platform issue | SDK retries; if persistent: shed load, another model, status page | M0111 §3 |
| `APIStatusError` with status **200** | error **event** inside a stream: not retried by the SDK | `classify_error(e).in_stream` | M0110 §4, M0111 |

## 3. Stop reasons (HTTP 200, but not done)

| `stop_reason` | Meaning | Fix | Lesson |
|---|---|---|---|
| `max_tokens` | output cut off (thinking counts toward `max_tokens`) | raise `max_tokens`, lower effort, or continue | M0101, M0102 |
| `model_context_window_exceeded` | context full during generation | reduce context, compaction | M0105 |
| `tool_use` | Claude wants your tool: run it and send `tool_result` | `tool_exchange` | M0107 |
| `pause_turn` | server-tool turn paused: re-send to continue | `server_tools.anatomy` | M0108 |
| `refusal` | safety classifier declined; `stop_details.category` says why | `resilient_client.refusal_info`; server-side `fallbacks` / `BetaRefusalFallbackMiddleware` / own retry | M0111 §7 |
| `stop_sequence` | hit a custom stop sequence | expected only if you set one | M0101 |

## 4. Content and parsing

| Symptom | Likely cause | Fix | Lesson |
|---|---|---|---|
| `AttributeError` on `content[0].text` | first block is `thinking` (adaptive thinking), or content is empty (refusal) | join `text` blocks; check `stop_reason` first | M0100, M0102 |
| Empty answer, no error logged | `refusal` (HTTP 200) | refusal branch + monitor stop reasons | M0111 §7 |
| JSON parse fails | no structured outputs, truncated output, or schema unsupported | `output_config.format` / `structured_adapter`; `lint_schema` | M0103 |
| Tool input missing fields with `eager_input_streaming` | server stopped validating: client must validate | validate before running the tool | M0110 §4.5 |
| Model "forgets" earlier reasoning after a model switch | thinking blocks from another model are dropped | expected; keep blocks, don't strip | M0102 |

## 5. Cost and latency

| Symptom | Likely cause | Check | Fix | Lesson |
|---|---|---|---|---|
| `cache_read_input_tokens` always 0 | prefix changes (timestamp, unsorted JSON, tool set), below minimum cacheable length, breakpoint placement | `context_diagnostics.lint_cache_layout`, `CacheDiagnosis` | stabilise the prefix | M0105 |
| Bill higher than estimate | long-context tier (Haiku 5.5 prompt > 100k), thinking tokens, server-tool fees, `inference_geo: "us"` 1.1x | `token_budget.price(...)` lines and tier | right-size context; effort; caching | M0104 |
| 429 at modest request rate | OTPM admission from oversized `max_tokens`, or ITPM from uncached long prompts | `RateLimitSnapshot.tightest()` | right-size `max_tokens`; cache the prefix | M0111 §5 |
| Slow first token | large uncached prompt, high effort | TTFT via `stream_session.record_events` | caching, lower effort, streaming UI | M0110 |
| Slow tokens/s | model choice | output tok/s | fast mode (Opus 5.5) with standard fallback | M0110 §5 |
| Bulk job too expensive | synchronous calls for non-interactive work | — | Message Batches (50%) | M0110 §3 |
| Batch results missing | `errored` / `expired` / `canceled` results | `batch_runner.classify` | resubmit only retryable ones | M0110 §3.7 |

## 6. Surface-specific failures

| Symptom | Cause | Fix |
|---|---|---|
| Feature works on Claude API, fails on Bedrock/Vertex | feature not available there (Batches, Files, Models API, server-side `fallbacks`) | `resilient_client.SURFACES`; choose surface by required features |
| 404 on Bedrock with a correct model name | missing `anthropic.` prefix | `model_id_for("bedrock", model)` |
| `speed` rejected on Foundry | fast mode is a separate `-fast` deployment there | call the `-fast` deployment |

---

## Evidence to collect before escalating

1. Request id(s) of every attempt (`AttemptLog.rows()`).
2. Surface, model ID, SDK version, `anthropic-version` header (`platform_access.request_trace`).
3. The verdict: `classify_error(e)` or `classify(msg)`.
4. Rate-limit snapshot at failure time.
5. A **replay cassette** of the failing exchange (`claudekit.testing.recorded_client(path, "record")`), so the bug can be reproduced offline and kept as a regression test.
