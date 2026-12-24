"""platform_access.py: M01.1 toolkit module.

Three small, reusable pieces for the first layer of any Claude integration:

* credential_source()   which credential the SDK would pick, without printing it
* CapabilityMatrix      Models API metadata -> "can model X do feature Y?" at runtime
* request_trace()       the facts worth logging from a raw HTTP exchange

Pure Python, no network calls, so it is testable offline (see self_test()).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

# --------------------------------------------------------------------------
# 1. Credential resolution
# --------------------------------------------------------------------------
# The SDKs resolve credentials in this order; the first match wins.
WIF_REQUIRED = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID")
WIF_TOKEN = ("ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_IDENTITY_TOKEN")


def credential_source(env: Optional[Mapping[str, str]] = None) -> str:
    """Return the name of the credential source the SDK would use."""
    env = os.environ if env is None else env
    if env.get("ANTHROPIC_API_KEY"):
        return "api_key (ANTHROPIC_API_KEY)"
    if env.get("ANTHROPIC_AUTH_TOKEN"):
        return "auth_token (ANTHROPIC_AUTH_TOKEN)"
    if env.get("ANTHROPIC_PROFILE"):
        return f"profile '{env['ANTHROPIC_PROFILE']}' (ant auth login)"
    if all(env.get(k) for k in WIF_REQUIRED) and any(env.get(k) for k in WIF_TOKEN):
        return "workload_identity_federation (JWT exchanged at /v1/oauth/token)"
    return "default profile on disk, if any (else: no credentials)"


def redact(secret: Optional[str], keep: int = 7) -> str:
    """Show only a safe prefix of a secret, e.g. 'sk-ant-…(108 chars)'."""
    if not secret:
        return "<unset>"
    return f"{secret[:keep]}…({len(secret)} chars)"


# --------------------------------------------------------------------------
# 2. Capability matrix from the Models API
# --------------------------------------------------------------------------
def _dig(d: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(d, Mapping):
            return None
        d = d.get(part)
    return d


@dataclass
class CapabilityMatrix:
    """Index of model metadata returned by GET /v1/models."""
    models: dict = field(default_factory=dict)   # id -> model dict

    @classmethod
    def from_models(cls, models: Iterable[Any]) -> "CapabilityMatrix":
        out = {}
        for m in models:
            d = m.to_dict() if hasattr(m, "to_dict") else dict(m)
            out[d["id"]] = d
        return cls(out)

    def supports(self, model_id: str, capability: str) -> Optional[bool]:
        """True / False, or None when the model or capability is unknown.

        `capability` is a dotted path under `capabilities`, e.g. "batch" or
        "context_management.clear_thinking_20251015".
        """
        m = self.models.get(model_id)
        if m is None:
            return None
        node = _dig(m.get("capabilities") or {}, capability)
        if isinstance(node, Mapping):
            node = node.get("supported")
        return node if isinstance(node, bool) else None

    def missing(self, model_id: str, required: Iterable[str]) -> list:
        """Capabilities in `required` the model does not confirm (False or unknown)."""
        return [c for c in required if self.supports(model_id, c) is not True]

    def models_with(self, *required: str) -> list:
        return [mid for mid in self.models if not self.missing(mid, required)]

    def limits(self, model_id: str) -> dict:
        m = self.models.get(model_id, {})
        return {"max_input_tokens": m.get("max_input_tokens"), "max_tokens": m.get("max_tokens")}

    def rows(self, capabilities: Iterable[str]) -> list:
        caps = list(capabilities)
        return [{"model": mid, **self.limits(mid), **{c: self.supports(mid, c) for c in caps}}
                for mid in self.models]


# --------------------------------------------------------------------------
# 3. Request trace: what to log for every call
# --------------------------------------------------------------------------
def request_trace(raw: Any) -> dict:
    """Extract loggable facts from an SDK `with_raw_response` object (or an httpx.Response).

    Never logs credential headers.
    """
    http = getattr(raw, "http_response", raw)
    req = http.request
    return {
        "status": http.status_code,
        "method": req.method,
        "url": str(req.url),
        "anthropic_version": req.headers.get("anthropic-version"),
        "anthropic_beta": req.headers.get("anthropic-beta"),
        "request_id": http.headers.get("request-id"),
        "auth_scheme": ("x-api-key" if "x-api-key" in req.headers
                        else "bearer" if "authorization" in req.headers else None),
    }


# --------------------------------------------------------------------------
# Offline tests
# --------------------------------------------------------------------------
def self_test() -> None:
    # credential order
    assert credential_source({}).startswith("default profile")
    assert credential_source({"ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "t"}).startswith("api_key")
    assert credential_source({"ANTHROPIC_AUTH_TOKEN": "t"}).startswith("auth_token")
    wif = {"ANTHROPIC_FEDERATION_RULE_ID": "r", "ANTHROPIC_ORGANIZATION_ID": "o",
           "ANTHROPIC_IDENTITY_TOKEN_FILE": "/var/run/token"}
    assert credential_source(wif).startswith("workload_identity")
    assert credential_source({**wif, "ANTHROPIC_API_KEY": "k"}).startswith("api_key")  # key outranks WIF
    assert credential_source({k: v for k, v in wif.items() if "TOKEN" not in k}).startswith("default")
    assert redact(None) == "<unset>" and redact("sk-ant-abcdef1234").startswith("sk-ant-…")

    # capability matrix
    fake = [
        {"id": "m-big", "max_input_tokens": 1_000_000, "max_tokens": 128_000,
         "capabilities": {"batch": {"supported": True}, "pdf_input": {"supported": True},
                          "context_management": {"clear_thinking_20251015": {"supported": True}}}},
        {"id": "m-small", "max_input_tokens": 200_000, "max_tokens": 64_000,
         "capabilities": {"batch": {"supported": True}, "pdf_input": {"supported": False}}},
    ]
    cm = CapabilityMatrix.from_models(fake)
    assert cm.supports("m-big", "pdf_input") is True
    assert cm.supports("m-small", "pdf_input") is False
    assert cm.supports("m-small", "citations") is None          # unknown, not False
    assert cm.supports("nope", "batch") is None
    assert cm.supports("m-big", "context_management.clear_thinking_20251015") is True
    assert cm.missing("m-small", ["batch", "pdf_input", "citations"]) == ["pdf_input", "citations"]
    assert cm.models_with("batch", "pdf_input") == ["m-big"]
    assert cm.limits("m-small") == {"max_input_tokens": 200_000, "max_tokens": 64_000}
    print("platform_access self_test: all checks passed")


if __name__ == "__main__":
    self_test()
