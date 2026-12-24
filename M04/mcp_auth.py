"""mcp_auth: MCP authorization end to end (M04.4), entirely in-process over real HTTPS URLs.

    https://idp.bank.test          bank_idp.BankIdP            the authorization server (OAuth 2.1)
    https://finance.bank.test/mcp  protected finance_server    the MCP server = OAuth resource server
    https://host.bank.test         the Project A host          hosts its Client ID Metadata Document (CIMD)

`Lab` routes all three through one `httpx2` transport (`Router`) and records every HTTP exchange, so the whole
spec flow is visible: 401 -> Protected Resource Metadata -> AS metadata -> CIMD -> PKCE -> code -> token -> call.

Resource-server side:  JWTVerifier (signature, iss, aud = this server, exp), ScopeGate (per-tool scopes ->
                       403 insufficient_scope + WWW-Authenticate scope=..., the step-up trigger).
Client side:           OAuthApp (one store, tokens per user) for delegated access; ClientCredentialsAuth with a
                       private_key_jwt assertion for a workload with no user.
"""
from __future__ import annotations

import json
import secrets
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import mcp
from mcp.client.oauth import ClientCredentialsAuth, InMemoryOAuthStore, OAuthApp
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route

try:
    from . import bank_idp as idp_mod, finance_server as fs, lakehouse
except ImportError:
    import bank_idp as idp_mod
    import finance_server as fs
    import lakehouse

IDP = idp_mod.ISSUER
FINANCE = "https://finance.bank.test/mcp"
HOST = "https://host.bank.test"
CIMD_URL = f"{HOST}/oauth/client.json"
REDIRECT = f"{HOST}/oauth/{{issuer_hash}}/callback"          # the SDK puts "cimd" in place of {issuer_hash}
PRM_URL = "https://finance.bank.test/.well-known/oauth-protected-resource/mcp"
BASELINE_SCOPES = ["filings:read", "exposures:read"]          # minimal set; credit:write only by step-up


# ---------------------------------------------------------------------------
# Transport: one in-process router for every https://*.bank.test host, with a trace of each exchange
# ---------------------------------------------------------------------------
def _redact(url: str) -> str:
    parts = urlsplit(url)
    if not parts.query:
        return url
    q = {k: ("…" if k in ("code", "code_challenge", "state", "code_verifier") else v[0])
         for k, v in parse_qs(parts.query).items()}
    return f"{parts.scheme}://{parts.netloc}{parts.path}?" + "&".join(f"{k}={v}" for k, v in q.items())


class Router(httpx2.AsyncBaseTransport):
    def __init__(self) -> None:
        self.apps: dict[str, httpx2.ASGITransport] = {}
        self.trace: list[dict] = []

    def mount(self, host: str, app: Any) -> None:
        self.apps[host] = httpx2.ASGITransport(app=app)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        t = self.apps.get(request.url.host)
        if t is None:
            raise httpx2.ConnectError(f"no route to {request.url.host}", request=request)
        resp = await t.handle_async_request(request)
        auth = request.headers.get("authorization", "")
        self.trace.append({"method": request.method, "url": _redact(str(request.url)),
                           "mcp": request.headers.get("mcp-method", ""), "auth": auth.split(" ")[0] if auth else "",
                           "status": resp.status_code,
                           "www_authenticate": resp.headers.get("www-authenticate", "")})
        return resp


# ---------------------------------------------------------------------------
# Resource server: token verification and per-tool scopes
# ---------------------------------------------------------------------------
class JWTVerifier:
    """Validates the access token locally: ES256 signature from the IdP's JWKS, issuer, expiry, and the audience
    = THIS server (RFC 8707 / spec 'Token Handling'). Any failure -> None -> the SDK answers 401."""

    def __init__(self, idp: idp_mod.BankIdP, audience: str = FINANCE) -> None:
        self.idp, self.audience, self.rejections = idp, audience, []

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        try:
            keys = {k["kid"]: jwt.PyJWK(k) for k in self.idp.jwks()["keys"]}    # in production: fetch + cache jwks_uri
            kid = jwt.get_unverified_header(token).get("kid")
            c = jwt.decode(token, keys[kid].key, algorithms=["ES256"], audience=self.audience, issuer=IDP,
                           options={"require": ["exp", "iss", "aud", "sub"]})
        except Exception as e:
            self.rejections.append(type(e).__name__)
            return None
        return AccessToken(token=token, client_id=c["client_id"], scopes=c["scope"].split(), expires_at=c["exp"],
                           resource=c["aud"], subject=c["sub"], claims=c)


class ScopeGate:
    """Per-operation scopes at the HTTP layer. Safe to key on the Mcp-Method / Mcp-Name headers because the
    server rejects any request whose headers differ from its body (-32020 HeaderMismatch, M04.2)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] == "/mcp" and isinstance(scope.get("user"), AuthenticatedUser):
            h = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            method, name = h.get("mcp-method", ""), h.get("mcp-name", "")
            need = fs.TOOL_SCOPES.get(name) if method == "tools/call" else (
                fs.RESOURCE_SCOPE if method == "resources/read" else None)
            if need and need not in scope["user"].scopes:
                body = json.dumps({"error": "insufficient_scope", "error_description": f"{name or method} needs {need}"}).encode()
                www = (f'Bearer error="insufficient_scope", scope="{need}", resource_metadata="{PRM_URL}", '
                       f'error_description="{name or method} needs {need}"')
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", www.encode()),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def protected_finance_app(idp: idp_mod.BankIdP, *, system: Optional[lakehouse.CreditSystem] = None,
                          audit: Optional[list] = None, verifier: Optional[JWTVerifier] = None) -> Starlette:
    server = fs.build_server(system, audit=(audit.append if audit is not None else None))
    app = server.streamable_http_app(
        json_response=True, host="finance.bank.test",
        auth=AuthSettings(issuer_url=IDP, resource_server_url=FINANCE, scopes_supported=BASELINE_SCOPES,
                          validate_token_resource=True),
        token_verifier=verifier or JWTVerifier(idp))
    app.user_middleware.append(Middleware(ScopeGate))       # innermost: runs after the SDK authenticated the token
    return app


def host_app() -> Starlette:
    """The MCP client's own website: its Client ID Metadata Document. The client_id IS this URL."""
    doc = {"client_id": CIMD_URL, "client_name": "Project A research host", "client_uri": HOST,
           "redirect_uris": [f"{HOST}/oauth/cimd/callback"], "grant_types": ["authorization_code", "refresh_token"],
           "response_types": ["code"], "token_endpoint_auth_method": "none"}
    return Starlette(routes=[Route("/oauth/client.json", lambda r: JSONResponse(doc))])


# ---------------------------------------------------------------------------
# The lab
# ---------------------------------------------------------------------------
def sign_assertion(key: Any, client_id: str, audience: str, ttl: int = 60) -> str:
    """RFC 7523 client assertion: iss = sub = client_id, aud = the AS issuer identifier, short-lived."""
    now = int(time.time())
    return jwt.encode({"iss": client_id, "sub": client_id, "aud": audience, "iat": now, "exp": now + ttl,
                       "jti": secrets.token_hex(8)}, key, algorithm="ES256")


@dataclass
class Lab:
    idp: idp_mod.BankIdP = field(default_factory=idp_mod.BankIdP)
    system: lakehouse.CreditSystem = field(default_factory=lakehouse.CreditSystem)
    router: Router = field(default_factory=Router)
    audit: list = field(default_factory=list)
    consents: list = field(default_factory=list)
    _stack: Optional[AsyncExitStack] = None

    async def __aenter__(self) -> "Lab":
        self.idp.fetch = self._fetch_json
        self.verifier = JWTVerifier(self.idp)
        self.finance = protected_finance_app(self.idp, system=self.system, audit=self.audit, verifier=self.verifier)
        for host, app in (("idp.bank.test", self.idp.app()), ("finance.bank.test", self.finance),
                          ("host.bank.test", host_app())):
            self.router.mount(host, app)
        self._stack = AsyncExitStack()
        await self._stack.enter_async_context(self.finance.router.lifespan_context(self.finance))
        self.store = InMemoryOAuthStore()
        self.oauth = OAuthApp("Project A research host", store=self.store, redirect_uri=REDIRECT,
                              authorization_handler=self._browser, client_metadata_url=CIMD_URL,
                              http_client_factory=self.http)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._stack.aclose()

    def http(self, **kw: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.router, **kw)

    async def _fetch_json(self, url: str) -> dict:
        async with self.http() as c:
            return (await c.get(url)).json()

    async def _browser(self, user_auth: Any, challenge: Any) -> None:
        """The authorization_handler: what a real app does by sending the user's browser to the IdP.
        Here the 'browser' is signed in to the IdP as user_auth.user_id."""
        req = await user_auth.start_authorization(challenge)
        async with self.http() as c:
            r = await c.get(req.url, headers={"x-lab-user": user_auth.user_id})
        callback = r.headers.get("location", "")
        self.consents.append({"user": user_auth.user_id, "status": r.status_code,
                              "result": "code" if "code=" in callback else
                              (parse_qs(urlsplit(callback).query).get("error", [r.text[:60]])[0])})
        await user_auth.finish_authorization(callback)

    # ---- connections ------------------------------------------------------------------
    def as_user(self, user: str, url: str = FINANCE) -> Any:
        """A Transport for mcp.Client: Streamable HTTP with this user's OAuth tokens (delegated access)."""
        return streamable_http_client(url, http_client=self.http(auth=self.oauth.auth(url, user_id=user)))

    def register_workload(self, client_id: str, *, scopes: list[str], desks: list[str]) -> Any:
        key = idp_mod.new_key()
        self.idp.workloads[client_id] = idp_mod.Workload(client_id, key.public_key(), scopes, desks)
        return key

    def as_workload(self, client_id: str, key: Any, scopes: list[str], url: str = FINANCE) -> Any:
        async def assertion(audience: str) -> str:
            return sign_assertion(key, client_id, audience)
        auth = ClientCredentialsAuth(url, issuer=IDP, client_id=client_id, assertion_provider=assertion,
                                     scopes=scopes, http_client_factory=self.http)
        return streamable_http_client(url, http_client=self.http(auth=auth))

    async def raw(self, method: str, url: str, *, token: Optional[str] = None, body: Optional[dict] = None,
                  headers: Optional[dict] = None) -> httpx2.Response:
        """One hand-made HTTP request (for tampering experiments)."""
        h = dict(headers or {})
        if token:
            h["authorization"] = f"Bearer {token}"
        async with self.http() as c:
            return await c.request(method, url, json=body, headers=h)

    def trace_rows(self, start: int = 0) -> list[dict]:
        return [{"#": i, "request": f"{t['method']} {t['url'][:95]}", "mcp": t["mcp"], "auth": t["auth"],
                 "status": t["status"], "challenge": t["www_authenticate"][:90]}
                for i, t in enumerate(self.router.trace[start:], start)]


def mcp_request(method: str, params: Optional[dict] = None, *, rid: int = 1, name: str = "") -> tuple[dict, dict]:
    """A raw 2026-07-28 request body and the headers that must mirror it."""
    try:
        from . import mcp_wire as w
    except ImportError:
        import mcp_wire as w
    body = w.request(rid, method, params or {})
    headers = {"content-type": "application/json", "accept": "application/json, text/event-stream",
               "mcp-protocol-version": w.MODERN, "mcp-method": method}
    if name:
        headers["mcp-name"] = name
    return body, headers


# ---------------------------------------------------------------------------
# Handing a user's token to Anthropic-run clients (built here, not sent: our lab hosts are not public)
# ---------------------------------------------------------------------------
def connector_server(tokens: Any, *, name: str = "finance", url: str = FINANCE) -> dict:
    """Messages API MCP connector entry: YOU ran the OAuth flow; the access token rides in authorization_token
    and Anthropic sends it as `Authorization: Bearer` to `url`. Its audience must be `url`. You refresh it."""
    return {"type": "url", "url": url, "name": name, "authorization_token": tokens.access_token}


def vault_credential(tokens: Any, *, client_id: str = CIMD_URL, url: str = FINANCE,
                     token_endpoint: str = f"{IDP}/token") -> dict:
    """Managed Agents vault credential (mcp_oauth): Anthropic stores it, injects it outside the sandbox and
    refreshes it with the refresh_token grant. One vault per user keeps delegation per user."""
    cred: dict = {"type": "mcp_oauth", "mcp_server_url": url, "access_token": tokens.access_token,
                  "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(tokens.expires_at))
                  if tokens.expires_at else None}
    if tokens.refresh_token:
        cred["refresh"] = {"refresh_token": tokens.refresh_token, "client_id": client_id,
                           "token_endpoint": token_endpoint, "token_endpoint_auth": {"type": "none"}}
    return {"display_name": f"finance ({url})", "auth": cred}


def claims(token: str) -> dict:
    """Decode WITHOUT verifying, for display only. Never authorize on this."""
    return jwt.decode(token, options={"verify_signature": False})
