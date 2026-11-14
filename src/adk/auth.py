"""Authentication: `none` (development only), `oidc` (any standards-based issuer), `token` (host-issued run token)."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
import jwt

from .authz import Identity, Principal
from .errors import AuthError, ConfigError
from .spec import AgentSpec

#: Asymmetric only for anything checked against a JWKS: `none` and HS* can never be accepted there.
JWKS_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512", "EdDSA"]
JWKS_REFRESH_SECONDS = 60
MIN_SECRET_BYTES = 32
LEEWAY_SECONDS = 30


def is_production() -> bool:
    return os.environ.get("ADK_ENV", "").strip().lower() == "production"


def agent_identity(spec: AgentSpec) -> Identity:
    return Identity(id=(spec.auth.client_id or spec.name), permissions=spec.permissions, denied=spec.deny)


def holder_identity(spec: AgentSpec) -> Identity | None:
    return Identity(**spec.holder.model_dump()) if spec.holder else None


def _claim_list(claims: dict[str, Any], name: str) -> list[str]:
    value = claims.get(name)
    if isinstance(value, str):
        return value.split()
    return [str(v) for v in value] if isinstance(value, list) else []


class Jwks:
    """Keys from a JWKS URL, refreshed when an unknown `kid` shows up, at most once a minute."""

    def __init__(self, client: httpx.AsyncClient | None, url: str | None = None) -> None:
        self.client = client
        self.url = url
        self.keys: dict[str, jwt.PyJWK] = {}
        self.fetched_at = 0.0

    async def _fetch(self) -> None:
        async with _client(self.client) as http:
            response = await http.get(self.url or "")
            response.raise_for_status()
            data = response.json()
        keys = {}
        for raw in data.get("keys", []):
            try:
                keys[raw.get("kid", "")] = jwt.PyJWK.from_dict(raw)
            except jwt.PyJWTError:
                continue  # a key type we do not use must not hide the others
        self.keys = keys
        self.fetched_at = time.time()

    async def key_for(self, token: str) -> jwt.PyJWK:
        try:
            kid = jwt.get_unverified_header(token).get("kid", "")
        except jwt.PyJWTError as e:
            raise AuthError("malformed_token") from e
        if kid not in self.keys and time.time() - self.fetched_at > JWKS_REFRESH_SECONDS:
            try:
                await self._fetch()
            except (httpx.HTTPError, ValueError) as e:
                raise AuthError("issuer_unreachable") from e
        key = self.keys.get(kid)
        if key is None:
            raise AuthError("unknown_signing_key")
        return key


class _client:
    """The injected client (kept open), or a short-lived one."""

    def __init__(self, client: httpx.AsyncClient | None) -> None:
        self.client = client
        self.own: httpx.AsyncClient | None = None

    async def __aenter__(self) -> httpx.AsyncClient:
        if self.client:
            return self.client
        self.own = httpx.AsyncClient(timeout=10)
        return self.own

    async def __aexit__(self, *exc: Any) -> None:
        if self.own:
            await self.own.aclose()


class Authenticator:
    """Turns a bearer token into a `Principal`. One per agent."""

    def __init__(self, spec: AgentSpec, *, http: httpx.AsyncClient | None = None) -> None:
        self.spec = spec
        self.auth = spec.auth
        self.http = http
        self._discovery: dict[str, Any] | None = None
        self._jwks = Jwks(http, spec.auth.jwks_url)
        self._client_token: tuple[str, float] | None = None
        self.check_environment()

    def check_environment(self) -> None:
        """Refuses a setup that is unsafe where it is about to run. Called at start-up, so it fails early."""
        auth = self.auth
        if auth.mode == "none" and is_production():
            raise ConfigError(
                'ADK_ENV=production does not allow auth mode "none". Set [auth] mode to "oidc" or "token" in the spec.')
        if is_production():
            for url in (auth.issuer, auth.jwks_url):
                if url and not url.startswith("https://"):
                    raise ConfigError(f"ADK_ENV=production needs https, but the spec has {url}.")
        if auth.mode == "token" and auth.secret_env and not auth.jwks_url:
            secret = os.environ.get(auth.secret_env, "")
            if len(secret.encode()) < MIN_SECRET_BYTES:
                raise ConfigError(f"Set the env var {auth.secret_env} to a secret of {MIN_SECRET_BYTES} bytes or more.")

    # ---- incoming tokens --------------------------------------------------------------------------------
    async def principal(self, token: str | None) -> Principal:
        """The principal of a caller. `token=None` is an autonomous run of this process, in any mode."""
        if token is None or self.auth.mode == "none":
            return Principal(agent=agent_identity(self.spec), holder=holder_identity(self.spec))
        if self.auth.mode == "oidc":
            return await self._from_oidc(token)
        return await self._from_run_token(token)

    def _decode(self, token: str, key: Any, algorithms: list[str], *, issuer: str | None) -> dict[str, Any]:
        options = {"require": ["exp", "sub"] if issuer else ["exp"], "verify_aud": bool(self.auth.audience)}
        try:
            return jwt.decode(token, key, algorithms=algorithms, audience=self.auth.audience, issuer=issuer,
                              options=options, leeway=LEEWAY_SECONDS)
        except jwt.ExpiredSignatureError as e:
            raise AuthError("token_expired") from e
        except jwt.InvalidAudienceError as e:
            raise AuthError("wrong_audience") from e
        except jwt.InvalidIssuerError as e:
            raise AuthError("wrong_issuer") from e
        except jwt.PyJWTError as e:
            raise AuthError("invalid_token") from e

    def _person(self, subject: str, claims: dict[str, Any]) -> Identity:
        return Identity(id=subject, roles=_claim_list(claims, self.auth.roles_claim),
                        permissions=_claim_list(claims, self.auth.permissions_claim),
                        expires_at=float(claims["exp"]))

    def _holder(self, claims: dict[str, Any]) -> Identity | None:
        """The holder from the token if it names one, and the spec's. Two different holders is an error."""
        configured = holder_identity(self.spec)
        raw = claims.get("holder")
        if raw is None:
            return configured
        fields = raw if isinstance(raw, dict) else {"id": str(raw)}
        try:
            named = Identity(id=str(fields["id"]), roles=list(fields.get("roles", [])),
                             permissions=list(fields.get("permissions", [])), denied=list(fields.get("denied", [])))
        except (KeyError, TypeError) as e:
            raise AuthError("invalid_holder_claim") from e
        if configured is not None and configured.id != named.id:
            raise AuthError("holder_mismatch")
        return named

    async def _discover(self) -> dict[str, Any]:
        if self._discovery is None:
            url = (self.auth.issuer or "").rstrip("/") + "/.well-known/openid-configuration"
            try:
                async with _client(self.http) as http:
                    response = await http.get(url)
                    response.raise_for_status()
                    meta = response.json()
            except (httpx.HTTPError, ValueError) as e:
                raise AuthError("issuer_unreachable") from e
            if meta.get("issuer", "").rstrip("/") != (self.auth.issuer or "").rstrip("/"):  # OIDC Discovery section 4.3
                raise AuthError("issuer_mismatch")
            self._discovery = meta
            self._jwks.url = meta.get("jwks_uri")
        return self._discovery

    async def _from_oidc(self, token: str) -> Principal:
        await self._discover()
        key = await self._jwks.key_for(token)
        claims = self._decode(token, key, JWKS_ALGORITHMS, issuer=self.auth.issuer)
        subject, act = str(claims["sub"]), claims.get("act")
        agent, me = agent_identity(self.spec), self.auth.client_id
        if act is not None:  # RFC 8693: sub is the human, act.sub the party acting right now
            if not isinstance(act, dict) or str(act.get("sub", "")) != me:
                raise AuthError("act_mismatch")
            return Principal(agent=agent, human=self._person(subject, claims), holder=self._holder(claims),
                             delegation="act")
        if subject == me or claims.get("azp") == me and subject == claims.get("client_id"):  # the agent's own token
            return Principal(agent=agent, holder=self._holder(claims))
        return Principal(agent=agent, human=self._person(subject, claims), holder=self._holder(claims),
                         delegation="direct")

    async def _from_run_token(self, token: str) -> Principal:
        """A host-issued JWT: `agent` (this agent's name), optional `sub` + `roles` + `permissions` for the human,
        optional `holder` (an id or an object), `exp`, and `aud` when the spec sets an audience."""
        if self.auth.jwks_url:
            claims = self._decode(token, await self._jwks.key_for(token), JWKS_ALGORITHMS, issuer=None)
        else:
            secret = os.environ.get(self.auth.secret_env or "", "")
            if len(secret.encode()) < MIN_SECRET_BYTES:  # never verify against an empty or weak key, anyone could sign with it
                raise AuthError("server_misconfigured")
            claims = self._decode(token, secret, ["HS256"], issuer=None)
        if claims.get("agent") != self.spec.name:
            raise AuthError("token_for_another_agent")
        agent = agent_identity(self.spec)
        subject = claims.get("sub")
        human = self._person(str(subject), claims) if subject else None
        return Principal(agent=agent, human=human, holder=self._holder(claims), delegation="token" if human else "none")

    # ---- the agent's own token --------------------------------------------------------------------------
    async def client_token(self) -> str:
        """OAuth2 client_credentials against the issuer; cached until a minute before it runs out."""
        if self.auth.mode != "oidc":
            raise ConfigError('A client token needs [auth] mode = "oidc".')
        if self._client_token and self._client_token[1] > time.time() + 60:
            return self._client_token[0]
        secret = os.environ.get(self.auth.client_secret_env or "", "")
        if not secret:
            raise ConfigError("Set [auth] client_secret_env to an env var that holds the client secret.")
        meta = await self._discover()
        form = {"grant_type": "client_credentials"}
        if self.auth.scope:
            form["scope"] = self.auth.scope
        if self.auth.audience:
            form["audience"] = self.auth.audience
        try:
            async with _client(self.http) as http:
                response = await http.post(meta["token_endpoint"], data=form, auth=(self.auth.client_id or "", secret))
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise AuthError("client_credentials_failed") from e
        self._client_token = (data["access_token"], time.time() + float(data.get("expires_in", 300)))
        return data["access_token"]

    # ---- self-description -------------------------------------------------------------------------------
    def requirements(self) -> dict[str, Any]:
        auth = self.auth
        out: dict[str, Any] = {"mode": auth.mode, "agent": self.spec.name}
        if auth.mode == "none":
            out["note"] = "No authentication. Development only: refused when ADK_ENV=production."
        elif auth.mode == "oidc":
            out |= {"scheme": "Bearer", "issuer": auth.issuer, "audience": auth.audience,
                    "discovery": (auth.issuer or "").rstrip("/") + "/.well-known/openid-configuration",
                    "delegation": {"standard": "RFC 8693", "sub": "the human", "act.sub": auth.client_id},
                    "roles_claim": auth.roles_claim, "permissions_claim": auth.permissions_claim}
        else:
            out |= {"scheme": "Bearer", "format": "JWT", "audience": auth.audience,
                    "claims": {"agent": self.spec.name, "exp": "required", "sub": "the human, absent if autonomous",
                               auth.roles_claim: "optional", auth.permissions_claim: "optional",
                               "holder": "id or object, optional when the spec names one"}}
        return json.loads(json.dumps(out))
