"""Offline tests for M04.4: OAuth 2.1 authorization for the finance MCP server, in-process over https URLs."""
import logging
import time

import anyio
import jwt
import mcp
import mcp_types as mt
import pytest
from mcp.client.oauth import OAuthError

from integrationkit import bank_idp as bi
from integrationkit import finance_tools as ft
from integrationkit import mcp_auth as ma

logging.getLogger("mcp").setLevel(logging.CRITICAL)
WRITE = {"company_id": "ALDR", "case_id": "CR-3107", "new_limit_musd": 900, "explanation": "capex"}
READ = ("tools/call", {"name": "filings_get_section", "arguments": {"company_id": "BRWF", "section": "revenue"}})


async def approve(ctx, params):
    return mt.ElicitResult(action="accept", content={"approve": True})


def leaf(e):
    while hasattr(e, "exceptions"):
        e = e.exceptions[0]
    return e


def test_full_flow_follows_the_spec_order():
    async def go():
        async with ma.Lab() as lab:
            async with mcp.Client(lab.as_user("alice")) as c:
                await c.list_tools()
            return lab.router.trace, lab.idp.log
    trace, log = anyio.run(go)
    steps = [(t["method"], t["url"].split("?")[0], t["status"]) for t in trace[:6]]
    assert steps == [("POST", ma.FINANCE, 401),
                     ("GET", ma.PRM_URL, 200),
                     ("GET", f"{bi.ISSUER}/.well-known/oauth-authorization-server", 200),
                     ("GET", ma.CIMD_URL, 200),                                   # CIMD: AS fetches the client_id URL
                     ("GET", f"{bi.ISSUER}/authorize", 302),
                     ("POST", f"{bi.ISSUER}/token", 200)]
    assert 'resource_metadata="' in trace[0]["www_authenticate"]
    assert "resource=https://finance.bank.test/mcp" in trace[4]["url"] and "code_challenge_method=S256" in trace[4]["url"]
    assert all(t["auth"] == "Bearer" for t in trace[6:])
    assert log[0]["scopes"] == ma.BASELINE_SCOPES                                # least privilege first


def test_token_claims_audience_and_lifetime():
    async def go():
        async with ma.Lab() as lab:
            async with mcp.Client(lab.as_user("bob")) as c:
                await c.list_tools()
            return await lab.oauth.auth(ma.FINANCE, user_id="bob").get_tokens()
    tok = anyio.run(go)
    c = ma.claims(tok.access_token)
    assert c["aud"] == ma.FINANCE and c["iss"] == bi.ISSUER and c["sub"] == "bob" and c["client_id"] == ma.CIMD_URL
    assert c["exp"] - c["iat"] == 300 and set(c["scope"].split()) == set(ma.BASELINE_SCOPES) and tok.refresh_token


def test_resource_server_rejects_bad_tokens_and_header_lies():
    async def go():
        async with ma.Lab() as lab:
            async with mcp.Client(lab.as_user("alice")) as c:
                await c.list_tools()
            at = (await lab.oauth.auth(ma.FINANCE, user_id="alice").get_tokens()).access_token
            body, h = ma.mcp_request(*READ, name="filings_get_section")
            out = {"valid": (await lab.raw("POST", ma.FINANCE, token=at, body=body, headers=h)).status_code,
                   "none": (await lab.raw("POST", ma.FINANCE, body=body, headers=h)).status_code}
            out["tampered"] = (await lab.raw("POST", ma.FINANCE, token=at[:-3] + "xyz", body=body, headers=h)).status_code
            other = lab.idp.mint(sub="alice", client_id="x", resource="https://payments.bank.test/mcp",
                                 scopes=["filings:read"], claims={})
            out["wrong_aud"] = (await lab.raw("POST", ma.FINANCE, token=other, body=body, headers=h)).status_code
            forged = jwt.encode({"iss": bi.ISSUER, "sub": "carol", "aud": ma.FINANCE, "client_id": "x",
                                 "scope": "credit:write", "exp": int(time.time()) + 60}, bi.new_key(),
                                algorithm="ES256", headers={"kid": "bank-1"})
            out["forged"] = (await lab.raw("POST", ma.FINANCE, token=forged, body=body, headers=h)).status_code
            wb, wh = ma.mcp_request("tools/call", {"name": "credit_request_limit_change", "arguments": WRITE},
                                    name="filings_get_section")
            lie = await lab.raw("POST", ma.FINANCE, token=at, body=wb, headers=wh)
            wh["mcp-name"] = "credit_request_limit_change"
            honest = await lab.raw("POST", ma.FINANCE, token=at, body=wb, headers=wh)
            return out, lie, honest, lab.verifier.rejections, lab.system.effects
    out, lie, honest, rej, effects = anyio.run(go)
    assert out == {"valid": 200, "none": 401, "tampered": 401, "wrong_aud": 401, "forged": 401}
    assert "InvalidAudienceError" in rej
    assert lie.status_code == 400 and lie.json()["error"]["code"] == -32020
    assert honest.status_code == 403 and 'error="insufficient_scope"' in honest.headers["www-authenticate"]
    assert 'scope="credit:write"' in honest.headers["www-authenticate"] and effects == 0


def test_delegated_access_row_level_and_step_up():
    async def go():
        async with ma.Lab() as lab:
            out = {}
            for user in ("alice", "carol"):
                async with mcp.Client(lab.as_user(user), elicitation_callback=approve) as c:
                    r = await c.call_tool("exposures_query", {"company_id": "BRWF", "group_by": "desk"})
                    out[user] = r.content[0].text
                    try:
                        w = await c.call_tool("credit_request_limit_change", WRITE)
                        out[user + "_write"] = "ok" if not w.is_error else "tool_error"
                    except OAuthError as e:
                        out[user + "_write"] = type(e).__name__
            return out, lab.consents, lab.system.effects, lab.audit
    out, consents, effects, audit = anyio.run(go)
    assert '"entitled_desks": ["corporate_lending"]' in out["alice"] and '"drawn_musd": 294.9}' in out["alice"]
    assert "1011.2" in out["carol"] and "entitled_desks" not in out["carol"]
    assert out["alice_write"] == "AuthorizationFailedError" and out["carol_write"] == "ok" and effects == 1
    assert [c["result"] for c in consents] == ["code", "access_denied", "code", "code"]   # login, step-up x2
    assert any(a.get("principal") == f"{bi.ISSUER}|carol" and a.get("outcome") == "ok" for a in audit)


def test_silent_filtering_switch():
    ft.ANNOUNCE_COVERAGE = False
    try:
        async def go():
            async with ma.Lab() as lab:
                async with mcp.Client(lab.as_user("alice")) as c:
                    return (await c.call_tool("exposures_query", {"company_id": "BRWF", "group_by": "desk"})).content[0].text
        text = anyio.run(go)
    finally:
        ft.ANNOUNCE_COVERAGE = True
    assert "entitled_desks" not in text and "294.9" in text


def test_workload_client_credentials():
    async def go():
        async with ma.Lab() as lab:
            key = lab.register_workload("nightly-batch", scopes=["exposures:read"], desks=list(fs_all()))
            async with mcp.Client(lab.as_workload("nightly-batch", key, ["exposures:read"])) as c:
                r = await c.call_tool("exposures_query", {"company_id": "BRWF", "group_by": "desk"})
                with pytest.raises(OAuthError):
                    await c.call_tool("filings_get_section", {"company_id": "BRWF", "section": "revenue"})
            bad = ma.sign_assertion(bi.new_key(), "nightly-batch", bi.ISSUER)   # signed with the wrong key
            async with lab.http() as h:
                r2 = await h.post(f"{bi.ISSUER}/token", data={
                    "grant_type": "client_credentials", "scope": "exposures:read", "resource": ma.FINANCE,
                    "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                    "client_assertion": bad})
            return r, r2, [e for e in lab.idp.log if e.get("grant") == "client_credentials"]
    r, r2, log = anyio.run(go)
    assert not r.is_error and "1011.2" in r.content[0].text
    assert r2.status_code == 401 and log[0]["outcome"] == "ok" and log[-1]["outcome"] == "bad_assertion"


def fs_all():
    from integrationkit import finance_server as fs
    return fs.ALL_DESKS


def test_refresh_rotation_reuse_and_auto_refresh():
    async def go():
        async with ma.Lab(idp=bi.BankIdP(token_ttl=1)) as lab:
            async with mcp.Client(lab.as_user("bob")) as c:
                await c.list_tools()
                await anyio.sleep(1.5)
                await c.list_tools()                                    # SDK refreshes on its own
            rt = (await lab.oauth.auth(ma.FINANCE, user_id="bob").get_tokens()).refresh_token
            form = {"grant_type": "refresh_token", "refresh_token": rt, "client_id": ma.CIMD_URL}
            async with lab.http() as h:
                first = await h.post(f"{bi.ISSUER}/token", data=form)
                reuse = await h.post(f"{bi.ISSUER}/token", data=form)
                after = await h.post(f"{bi.ISSUER}/token", data={**form, "refresh_token": first.json()["refresh_token"]})
            return [e["outcome"] for e in lab.idp.log], first.status_code, reuse.json(), after.status_code
    outcomes, first, reuse, after = anyio.run(go)
    assert outcomes[:3] == ["code", "ok", "rotated"] and first == 200
    assert "reuse detected" in reuse["error_description"] and after == 400


@pytest.mark.parametrize("kw,expect", [(dict(pkce=False), "PKCE"), (dict(iss_value="https://evil.test"), "iss")])
def test_client_refuses_unsafe_authorization_servers(kw, expect):
    async def go():
        async with ma.Lab(idp=bi.BankIdP(**kw)) as lab:
            try:
                async with mcp.Client(lab.as_user("alice")) as c:
                    await c.list_tools()
            except BaseException as e:   # noqa: BLE001
                return leaf(e), lab.router.trace
            return None, lab.router.trace
    err, trace = anyio.run(go)
    assert isinstance(err, OAuthError) and expect in str(err)
    assert not any(t["url"].endswith("/token") for t in trace)          # no code was ever redeemed


def test_handoff_builders():
    class T:
        access_token, refresh_token, expires_at = "at", "rt", 1_800_000_000
    assert ma.connector_server(T)["authorization_token"] == "at"
    v = ma.vault_credential(T)["auth"]
    assert v["type"] == "mcp_oauth" and v["mcp_server_url"] == ma.FINANCE and v["refresh"]["refresh_token"] == "rt"
