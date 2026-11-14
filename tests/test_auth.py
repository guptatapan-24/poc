"""Token validation, offline: a local RSA key plays the issuer through httpx's mock transport."""

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from adk.auth import Authenticator
from adk.errors import AuthError, ConfigError
from adk.spec import AgentSpec

ISSUER = "https://issuer.example"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk():
    data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    return {**data, "kid": "k1", "use": "sig", "alg": "RS256"}


def issuer_client(*, issuer=ISSUER, hits=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if hits is not None:
            hits.append(str(request.url))
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"issuer": issuer, "jwks_uri": ISSUER + "/jwks",
                                             "token_endpoint": ISSUER + "/token"})
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [_jwk()]})
        if request.url.path == "/token":
            assert b"grant_type=client_credentials" in request.content
            assert request.headers["authorization"].startswith("Basic ")
            return httpx.Response(200, json={"access_token": "abc", "expires_in": 600})
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def oidc_spec(**extra):
    return AgentSpec(name="a", prompt="p", permissions=["file:read"], auth={
        "mode": "oidc", "issuer": ISSUER, "audience": "agents", "client_id": "agent-1",
        "client_secret_env": "TEST_CLIENT_SECRET", **extra})


def sign(key=KEY, kid="k1", alg="RS256", **claims):
    body = {"iss": ISSUER, "aud": "agents", "exp": time.time() + 600, "sub": "alice", **claims}
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm=alg, headers={"kid": kid})


async def test_delegated_token_sub_is_human_act_is_agent():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    p = await auth.principal(sign(act={"sub": "agent-1"}, roles=["reader"], permissions=["file:read"]))
    assert p.human.id == "alice" and p.human.roles == ["reader"] and p.delegation == "act"
    assert p.agent.id == "agent-1" and p.agent.permissions == ["file:read"]
    assert p.human.expires_at is not None


async def test_nested_act_uses_the_current_actor():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    p = await auth.principal(sign(act={"sub": "agent-1", "act": {"sub": "earlier"}}))
    assert p.human.id == "alice"


async def test_act_for_another_agent_is_rejected():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    with pytest.raises(AuthError, match="act_mismatch"):
        await auth.principal(sign(act={"sub": "someone-else"}))


async def test_agent_own_token_is_autonomous():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    p = await auth.principal(sign(sub="agent-1"))
    assert p.human is None


async def test_human_direct_token():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    p = await auth.principal(sign())
    assert p.human.id == "alice" and p.delegation == "direct"


@pytest.mark.parametrize("claims,reason", [
    ({"aud": "others"}, "wrong_audience"),
    ({"iss": "https://evil.example"}, "wrong_issuer"),
    ({"exp": time.time() - 3600}, "token_expired"),
    ({"exp": None}, "invalid_token"),
    ({"sub": None}, "invalid_token"),
])
async def test_bad_claims_are_rejected(claims, reason):
    auth = Authenticator(oidc_spec(), http=issuer_client())
    with pytest.raises(AuthError, match=reason):
        await auth.principal(sign(**claims))


async def test_wrong_key_unknown_kid_and_garbage_are_rejected():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    with pytest.raises(AuthError, match="invalid_token"):
        await auth.principal(sign(key=OTHER_KEY))
    with pytest.raises(AuthError, match="unknown_signing_key"):
        await auth.principal(sign(kid="nope"))
    with pytest.raises(AuthError, match="malformed_token"):
        await auth.principal("garbage")


async def test_symmetric_and_none_algorithms_are_refused_for_jwks():
    auth = Authenticator(oidc_spec(), http=issuer_client())
    await auth.principal(sign())  # keys are loaded
    forged = jwt.encode({"iss": ISSUER, "aud": "agents", "exp": time.time() + 60, "sub": "alice"},
                        "x" * 40, algorithm="HS256", headers={"kid": "k1"})
    with pytest.raises(AuthError, match="invalid_token"):
        await auth.principal(forged)
    unsigned = jwt.encode({"iss": ISSUER, "aud": "agents", "exp": time.time() + 60, "sub": "alice"},
                          None, algorithm="none", headers={"kid": "k1"})
    with pytest.raises(AuthError, match="invalid_token"):
        await auth.principal(unsigned)


async def test_discovery_with_another_issuer_is_refused():
    auth = Authenticator(oidc_spec(), http=issuer_client(issuer="https://evil.example"))
    with pytest.raises(AuthError, match="issuer_mismatch"):
        await auth.principal(sign())


async def test_jwks_refresh_is_rate_limited():
    hits = []
    auth = Authenticator(oidc_spec(), http=issuer_client(hits=hits))
    await auth.principal(sign())
    for _ in range(3):
        with pytest.raises(AuthError):
            await auth.principal(sign(kid="nope"))
    assert sum(u.endswith("/jwks") for u in hits) == 1


async def test_client_credentials_is_cached(monkeypatch):
    monkeypatch.setenv("TEST_CLIENT_SECRET", "a-client-secret")
    hits = []
    auth = Authenticator(oidc_spec(), http=issuer_client(hits=hits))
    assert await auth.client_token() == "abc"
    assert await auth.client_token() == "abc"
    assert sum(u.endswith("/token") for u in hits) == 1


def test_none_is_refused_in_production(monkeypatch):
    monkeypatch.setenv("ADK_ENV", "production")
    with pytest.raises(ConfigError, match="does not allow"):
        Authenticator(AgentSpec(name="a", prompt="p"))


def test_plain_http_issuer_is_refused_in_production(monkeypatch):
    monkeypatch.setenv("ADK_ENV", "production")
    spec = AgentSpec(name="a", prompt="p", auth={"mode": "oidc", "issuer": "http://x", "audience": "a", "client_id": "c"})
    with pytest.raises(ConfigError, match="https"):
        Authenticator(spec)


SECRET = "s" * 40


def token_spec(**extra):
    return AgentSpec(name="a", prompt="p", auth={"mode": "token", "secret_env": "TEST_RUN_SECRET"}, **extra)


def run_token(secret=SECRET, **claims):
    body = {"agent": "a", "exp": time.time() + 600, **claims}
    return jwt.encode({k: v for k, v in body.items() if v is not None}, secret, algorithm="HS256")


async def test_run_token(monkeypatch):
    monkeypatch.setenv("TEST_RUN_SECRET", SECRET)
    auth = Authenticator(token_spec())
    p = await auth.principal(run_token(sub="alice", permissions=["file:read"], holder={"id": "h", "permissions": ["*"]}))
    assert p.human.id == "alice" and p.holder.permissions == ["*"] and p.delegation == "token"
    autonomous = await auth.principal(run_token(holder="h"))
    assert autonomous.human is None and autonomous.holder.id == "h"


async def test_run_token_rejections(monkeypatch):
    monkeypatch.setenv("TEST_RUN_SECRET", SECRET)
    auth = Authenticator(token_spec(holder={"id": "h"}))
    with pytest.raises(AuthError, match="token_for_another_agent"):
        await auth.principal(run_token(agent="b"))
    with pytest.raises(AuthError, match="invalid_token"):
        await auth.principal(run_token(secret="t" * 40))
    with pytest.raises(AuthError, match="invalid_token"):
        await auth.principal(run_token(exp=None))
    with pytest.raises(AuthError, match="holder_mismatch"):
        await auth.principal(run_token(holder="another"))


def test_short_run_token_secret_is_refused(monkeypatch):
    monkeypatch.setenv("TEST_RUN_SECRET", "short")
    with pytest.raises(ConfigError, match="32 bytes"):
        Authenticator(token_spec())


async def test_run_token_refuses_a_key_that_is_no_longer_usable(monkeypatch):
    monkeypatch.setenv("TEST_RUN_SECRET", SECRET)
    auth = Authenticator(token_spec())
    forged = run_token(secret="short", sub="alice", permissions=["*"])
    for weak in ("", "short"):
        monkeypatch.setenv("TEST_RUN_SECRET", weak)
        with pytest.raises(AuthError, match="server_misconfigured"):
            await auth.principal(forged)


# Expectation: oidc can't run without an audience, so a token issued for another service is never accepted.
@pytest.mark.parametrize("audience", [None, ""])
def test_oidc_spec_refuses_a_missing_audience(audience):
    with pytest.raises(ValueError, match="oidc needs issuer, audience and client_id"):
        AgentSpec(name="a", prompt="p", auth={"mode": "oidc", "issuer": ISSUER, "audience": audience, "client_id": "c"})
