"""bank_idp: a small, real OAuth 2.1 authorization server for the M04.4 lab (the bank's identity provider).

It implements what the MCP authorization spec (2026-07-28) asks of an authorization server, and no more:

    GET  /.well-known/oauth-authorization-server   RFC 8414 metadata: S256 PKCE, iss parameter, CIMD support
    GET  /jwks                                      public keys for the ES256 access tokens
    GET  /authorize                                 authorization code flow (PKCE S256 required, resource required)
                                                    the "browser" proves who is signed in with the X-Lab-User header
    POST /token                                     authorization_code, refresh_token (rotation + reuse detection),
                                                    client_credentials with a private_key_jwt assertion (workloads)

Clients register by Client ID Metadata Document (CIMD): the client_id IS an https URL; the server fetches it and
checks redirect_uri against it. Pre-registered workload clients carry a public key.

Access tokens are JWTs: iss, sub, aud (= the RFC 8707 resource), client_id, scope, exp, jti, plus the bank's
entitlement claims (desks, role). The MCP server validates them with the JWKS; it never calls back here.

Lab only: no real login, consent is a policy table, keys live in memory. Never deploy this.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

ISSUER = "https://idp.bank.test"
SCOPES = ["filings:read", "exposures:read", "credit:write"]

# Who may be granted what. The IdP is the policy decision point for scopes; the MCP server enforces them.
USERS = {
    "alice": {"role": "analyst", "desks": ["corporate_lending"], "scopes": ["filings:read", "exposures:read"]},
    "bob": {"role": "analyst", "desks": ["trade_finance"], "scopes": ["filings:read", "exposures:read"]},
    "carol": {"role": "credit_officer", "desks": ["corporate_lending", "trade_finance", "markets", "treasury_services"],
              "scopes": ["filings:read", "exposures:read", "credit:write"]},
}


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def jwk(key: ec.EllipticCurvePrivateKey, kid: str) -> dict:
    d = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    return {**d, "kid": kid, "use": "sig", "alg": "ES256"}


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


@dataclass
class Workload:
    client_id: str
    public_key: Any                      # verifies its private_key_jwt assertions
    scopes: list[str]
    desks: list[str]


@dataclass
class BankIdP:
    fetch: Callable[[str], Any] = None   # async (url) -> dict: how the IdP fetches CIMD documents (the lab router)
    token_ttl: int = 300
    pkce: bool = True                    # False = drop code_challenge_methods_supported (clients MUST refuse)
    send_iss: bool = True
    iss_value: str = ISSUER              # a malicious/mixed-up AS would send another issuer here
    workloads: dict[str, Workload] = field(default_factory=dict)
    key: Any = field(default_factory=new_key)
    kid: str = "bank-1"
    codes: dict[str, dict] = field(default_factory=dict)
    refresh: dict[str, dict] = field(default_factory=dict)     # token -> {family, active, grant}
    revoked_families: set = field(default_factory=set)
    log: list[dict] = field(default_factory=list)

    # ------------------------------------------------------------------ metadata
    def metadata(self) -> dict:
        md = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token",
              "jwks_uri": f"{ISSUER}/jwks", "response_types_supported": ["code"],
              "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
              "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
              "token_endpoint_auth_signing_alg_values_supported": ["ES256"],
              "scopes_supported": SCOPES, "client_id_metadata_document_supported": True,
              "authorization_response_iss_parameter_supported": self.send_iss}
        if self.pkce:
            md["code_challenge_methods_supported"] = ["S256"]
        return md

    def jwks(self) -> dict:
        return {"keys": [jwk(self.key, self.kid)]}

    # ------------------------------------------------------------------ tokens
    def mint(self, *, sub: str, client_id: str, resource: str, scopes: list[str], claims: dict) -> str:
        now = int(time.time())
        body = {"iss": ISSUER, "sub": sub, "aud": resource, "client_id": client_id, "scope": " ".join(scopes),
                "iat": now, "exp": now + self.token_ttl, "jti": secrets.token_hex(8), **claims}
        return jwt.encode(body, self.key, algorithm="ES256", headers={"kid": self.kid, "typ": "at+jwt"})

    def _issue(self, grant: dict, *, with_refresh: bool, family: Optional[str] = None) -> dict:
        user = USERS[grant["user"]]
        tok = {"access_token": self.mint(sub=grant["user"], client_id=grant["client_id"], resource=grant["resource"],
                                         scopes=grant["scopes"],
                                         claims={"desks": user["desks"], "role": user["role"]}),
               "token_type": "Bearer", "expires_in": self.token_ttl, "scope": " ".join(grant["scopes"])}
        if with_refresh:
            rt = secrets.token_urlsafe(24)
            self.refresh[rt] = {"family": family or secrets.token_hex(6), "active": True, "grant": grant}
            tok["refresh_token"] = rt
        return tok

    def _event(self, **e: Any) -> None:
        self.log.append({"t": round(time.time(), 3), **e})

    # ------------------------------------------------------------------ HTTP
    async def authorize(self, request: Request) -> Response:
        q = dict(request.query_params)
        user = request.headers.get("x-lab-user")                   # stand-in for the user's IdP login session
        client_id, redirect_uri = q.get("client_id", ""), q.get("redirect_uri", "")
        try:
            doc = await self.fetch(client_id) if client_id.startswith("https://") else None
        except Exception:
            doc = None
        if not doc or doc.get("client_id") != client_id or redirect_uri not in doc.get("redirect_uris", []):
            self._event(endpoint="authorize", outcome="invalid_client", client_id=client_id)
            return JSONResponse({"error": "invalid_client", "error_description": "unknown client or redirect_uri"}, 400)

        def back(**params: str) -> Response:              # never redirect anywhere but a registered redirect_uri
            if self.send_iss:
                params["iss"] = self.iss_value
            params["state"] = q.get("state", "")
            return RedirectResponse(f"{redirect_uri}?{urlencode(params)}", status_code=302)

        if self.pkce and (q.get("code_challenge_method") != "S256" or not q.get("code_challenge")):
            return back(error="invalid_request", error_description="PKCE S256 required")
        if not q.get("resource"):
            return back(error="invalid_target", error_description="resource parameter required (RFC 8707)")
        if user not in USERS:
            return back(error="access_denied", error_description="user not signed in")
        asked = (q.get("scope") or " ".join(USERS[user]["scopes"])).split()
        granted = [s for s in asked if s in USERS[user]["scopes"]]
        if not granted or set(asked) - set(granted):
            self._event(endpoint="authorize", outcome="access_denied", user=user, asked=asked)
            return back(error="access_denied", error_description=f"policy: {user} may not be granted {sorted(set(asked) - set(granted))}")
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"user": user, "client_id": client_id, "redirect_uri": redirect_uri,
                            "challenge": q.get("code_challenge"), "resource": q["resource"], "scopes": granted,
                            "exp": time.time() + 60}
        self._event(endpoint="authorize", outcome="code", user=user, scopes=granted, resource=q["resource"])
        return back(code=code)

    async def token(self, request: Request) -> Response:
        f = dict(await request.form())
        gt = f.get("grant_type")
        err = lambda e, d, s=400: JSONResponse({"error": e, "error_description": d}, s)   # noqa: E731
        if gt == "authorization_code":
            c = self.codes.pop(f.get("code", ""), None)              # single use
            if not c or c["exp"] < time.time():
                return err("invalid_grant", "unknown, used or expired code")
            if f.get("client_id") != c["client_id"] or f.get("redirect_uri") != c["redirect_uri"]:
                return err("invalid_grant", "client or redirect_uri mismatch")
            if self.pkce and s256(f.get("code_verifier", "")) != c["challenge"]:
                self._event(endpoint="token", outcome="pkce_fail")
                return err("invalid_grant", "PKCE verification failed")
            if f.get("resource") != c["resource"]:
                return err("invalid_target", "resource differs from the authorization request")
            self._event(endpoint="token", grant=gt, user=c["user"], outcome="ok")
            return JSONResponse(self._issue(c, with_refresh=True))
        if gt == "refresh_token":
            r = self.refresh.get(f.get("refresh_token", ""))
            if not r or r["family"] in self.revoked_families:
                return err("invalid_grant", "unknown or revoked refresh token")
            if not r["active"]:                                        # reuse of a rotated token: assume theft
                self.revoked_families.add(r["family"])
                self._event(endpoint="token", grant=gt, outcome="reuse_detected_family_revoked", family=r["family"])
                return err("invalid_grant", "refresh token reuse detected; all tokens in this family revoked")
            r["active"] = False
            self._event(endpoint="token", grant=gt, outcome="rotated", family=r["family"])
            return JSONResponse(self._issue(r["grant"], with_refresh=True, family=r["family"]))
        if gt == "client_credentials":
            return self._client_credentials(f, err)
        return err("unsupported_grant_type", str(gt))

    def _client_credentials(self, f: dict, err: Callable) -> Response:
        if f.get("client_assertion_type") != "urn:ietf:params:oauth:client-assertion-type:jwt-bearer":
            return err("invalid_client", "private_key_jwt required", 401)
        try:
            unverified = jwt.decode(f.get("client_assertion", ""), options={"verify_signature": False})
            w = self.workloads[unverified["iss"]]
            jwt.decode(f["client_assertion"], w.public_key, algorithms=["ES256"], audience=ISSUER,
                       issuer=w.client_id, options={"require": ["exp", "iat", "sub", "aud", "iss"]})
        except Exception as e:
            self._event(endpoint="token", grant="client_credentials", outcome="bad_assertion", why=type(e).__name__)
            return err("invalid_client", f"client assertion rejected: {type(e).__name__}", 401)
        asked = (f.get("scope") or "").split()
        if not asked or set(asked) - set(w.scopes):
            return err("invalid_scope", f"{w.client_id} may only be granted {w.scopes}")
        if not f.get("resource"):
            return err("invalid_target", "resource parameter required (RFC 8707)")
        self._event(endpoint="token", grant="client_credentials", client=w.client_id, outcome="ok", scopes=asked)
        tok = self.mint(sub=w.client_id, client_id=w.client_id, resource=f["resource"], scopes=asked,
                        claims={"desks": w.desks, "role": "workload"})
        return JSONResponse({"access_token": tok, "token_type": "Bearer", "expires_in": self.token_ttl,
                             "scope": " ".join(asked)})

    def app(self) -> Starlette:
        return Starlette(routes=[
            Route("/.well-known/oauth-authorization-server", lambda r: JSONResponse(self.metadata())),
            Route("/jwks", lambda r: JSONResponse(self.jwks())),
            Route("/authorize", self.authorize),
            Route("/token", self.token, methods=["POST"]),
        ])
