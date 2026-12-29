"""OIDC bearer-token verification for non-local deployments (lane B item B-e).

Verifies signed JWT access tokens from any standards-based identity provider
(Amazon Cognito, Okta, Entra ID, Keycloak) against its published JWKS. Only
asymmetric algorithms are accepted, so the API never holds a shared signing
secret. A token maps to one of the two existing API roles through an explicit
scope; a valid token without either scope is authenticated but not authorized.
Static bearer tokens stay restricted to local/test environments.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import re
import time
from urllib.parse import urlsplit

import httpx
import jwt

ALGORITHMS = ("RS256", "ES256")
JWKS_MAX_BYTES = 64 * 1024
REFRESH_INTERVAL_SECONDS = 30
HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*")
SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,199}")
PRODUCER, OPERATOR = "producer", "operator"
APPROVER = "approver"
ADMIN = "admin"


class TokenRejected(Exception):
    """The bearer token is missing, malformed, unsigned, expired or for another audience."""


class ScopeMissing(Exception):
    """A valid token that carries neither SentinelOps scope."""


class VerifierUnavailable(Exception):
    """The identity provider's JWKS could not be fetched or parsed."""


def _https(url, name):
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError(f"{name} must be a credential-free https URL")


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    audience: str
    jwks_url: str
    producer_scope: str = "sentinelops/incidents.write"
    operator_scope: str = "sentinelops/incidents.read"
    audience_claim: str = "aud"
    leeway_seconds: int = 60
    jwks_ttl_seconds: int = 300
    approval_scope: str = "sentinelops/remediation.approve"
    login_domain: str | None = None
    admin_scope: str = "sentinelops/admin.write"
    workspace_id: str | None = None

    def __post_init__(self):
        _https(self.issuer, "OIDC issuer")
        _https(self.jwks_url, "OIDC JWKS URL")
        if not isinstance(self.audience, str) or not self.audience.strip():
            raise ValueError("OIDC audience is required")
        # Cognito access tokens carry the app client in client_id instead of aud.
        if self.audience_claim not in ("aud", "client_id"):
            raise ValueError("OIDC audience claim must be aud or client_id")
        if self.workspace_id is not None and (
            self.workspace_id not in ("ecommerce", "education") or not self.login_domain
        ):
            raise ValueError("Hosted workspaces require a known ID and Cognito login")
        scopes = (self.producer_scope, self.operator_scope, self.approval_scope, self.admin_scope)
        if any(not isinstance(s, str) or not s or any(c.isspace() for c in s) for s in scopes) or len(set(scopes)) != 4:
            raise ValueError("OIDC producer, operator, approval and admin scopes must be distinct single tokens")
        if self.login_domain is not None:
            if not isinstance(self.login_domain, str):
                raise ValueError('Cognito login domain must be an HTTPS origin')
            parts = urlsplit(self.login_domain)
            issuer_parts = urlsplit(self.issuer)
            try:
                issuer_port = issuer_parts.port
            except ValueError:
                raise ValueError('OIDC issuer must have a valid HTTPS origin') from None
            issuer_host = issuer_parts.hostname or ''
            expected_netloc = f'{issuer_host}:{issuer_port}' if issuer_port is not None else issuer_host
            if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.path or parts.query or parts.fragment
                or parts.port is not None or not re.fullmatch(r'[A-Za-z0-9.-]+', parts.hostname)
                or self.login_domain != 'https://' + parts.hostname
                or issuer_parts.username is not None or issuer_parts.password is not None
                or (issuer_port is not None and not 1 <= issuer_port <= 65535)
                or not HOSTNAME.fullmatch(issuer_host)
                or issuer_parts.netloc.lower() != expected_netloc
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in self.issuer)
                or issuer_parts.query or issuer_parts.fragment
                or self.jwks_url != self.issuer.rstrip('/') + '/.well-known/jwks.json'
                or self.audience_claim != 'client_id'
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', self.audience)):
                raise ValueError('Cognito login requires an HTTPS domain origin and client_id audience binding')
        if not 0 <= self.leeway_seconds <= 300 or not 30 <= self.jwks_ttl_seconds <= 86400:
            raise ValueError("OIDC leeway or JWKS cache lifetime is out of bounds")


async def fetch_jwks(url):
    async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
        response = await client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        if len(response.content) > JWKS_MAX_BYTES:
            raise ValueError("JWKS document is too large")
        return response.json()


# Largest integer a float holds exactly; far beyond any real token time (year ~285 million).
MAX_NUMERIC_DATE = 2 ** 53


def _numeric_date(value) -> bool:
    """A finite JSON number in [0, 2**53). Checked without converting an int to float,
    so an arbitrary-precision integer such as 10**400 cannot raise OverflowError."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value < MAX_NUMERIC_DATE
    return isinstance(value, float) and math.isfinite(value) and 0 <= value < MAX_NUMERIC_DATE


class OidcVerifier:
    def __init__(self, config: OidcConfig, *, fetch=fetch_jwks, clock=time.monotonic):
        self.config, self._fetch, self._clock = config, fetch, clock
        self._keys, self._loaded_at, self._forced_at, self._retry_after = {}, None, None, None
        self._lock = asyncio.Lock()

    def _usable(self, now):
        # Keys outlive one failed refresh, but never 4 cache lifetimes: a revoked key must stop working.
        return self._loaded_at is not None and now - self._loaded_at < 4 * self.config.jwks_ttl_seconds

    async def _refresh(self, *, forced):
        async with self._lock:
            now = self._clock()
            if not forced and self._loaded_at is not None and now - self._loaded_at < self.config.jwks_ttl_seconds:
                return
            # Failed fetches back off, and unknown key IDs (rotation) refresh at most once per
            # interval, so neither an outage nor forged kids turn the API into a JWKS amplifier.
            backing_off = self._retry_after is not None and now < self._retry_after
            if backing_off or (forced and self._forced_at is not None
                               and now - self._forced_at < REFRESH_INTERVAL_SECONDS):
                if not self._usable(now):
                    raise VerifierUnavailable("identity provider keys are unavailable")
                return
            if forced:
                self._forced_at = now
            try:
                keys = {item.key_id: item for item in jwt.PyJWKSet.from_dict(await self._fetch(self.config.jwks_url)).keys
                        if item.key_id and item.algorithm_name in ALGORITHMS and item.public_key_use in (None, "sig")}
            except Exception:
                keys = {}
            if not keys:
                self._retry_after = now + REFRESH_INTERVAL_SECONDS
                if not self._usable(now):
                    raise VerifierUnavailable("identity provider keys are unavailable")
                return  # keep the last good key set; an unknown kid still fails closed
            self._keys, self._loaded_at, self._retry_after = keys, now, None

    async def identify(self, token: str, *, required_scope: str | None = None) -> tuple[str, str]:
        """Return (role, subject) for a verified token; role is producer or operator."""
        if not token or len(token) > 8192:
            raise TokenRejected("bearer token is missing or too long")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise TokenRejected("bearer token is not a JWT") from None
        kid, algorithm = header.get("kid"), header.get("alg")
        if algorithm not in ALGORITHMS or not isinstance(kid, str) or not kid:
            raise TokenRejected("token algorithm or key ID is not accepted")
        await self._refresh(forced=False)
        if kid not in self._keys:
            await self._refresh(forced=True)  # key rotation
        key = self._keys.get(kid)
        if key is None or key.algorithm_name != algorithm:
            raise TokenRejected("token was not signed by a published key")
        config = self.config
        by_aud = config.audience_claim == "aud"
        try:
            claims = jwt.decode(token, key.key, algorithms=[algorithm], issuer=config.issuer,
                                audience=config.audience if by_aud else None, leeway=config.leeway_seconds,
                                options={"require": ["exp", "iat", "iss", "sub"] + (["aud"] if by_aud else []),
                                         "verify_aud": by_aud})
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            # TypeError/ValueError: claims of the wrong JSON shape (e.g. an object as iat).
            # OverflowError: Infinity as a NumericDate.
            raise TokenRejected("token signature or claims are invalid") from None
        # RFC 7519 NumericDate is a JSON number. PyJWT coerces numeric strings with int(), so a
        # string exp/iat/nbf would otherwise pass; reject any non-number or non-finite value.
        for name in ("exp", "iat", "nbf"):
            if name in claims and not _numeric_date(claims[name]):
                raise TokenRejected("token time claims are not NumericDate values")
        if not by_aud:
            # Compatibility only for unbound Cognito access tokens: explicit token_use=access and no
            # aud at all. A token bound to another resource (any aud) is never accepted by client_id.
            if "aud" in claims or claims.get("token_use") != "access" or claims.get("client_id") != config.audience:
                raise TokenRejected("token is not an unbound access token of this client")
        elif claims.get("token_use", "access") != "access":
            raise TokenRejected("only access tokens are accepted")
        subject = claims["sub"]
        if not isinstance(subject, str) or not SUBJECT.fullmatch(subject):
            raise TokenRejected("token subject is not a bounded identifier")
        raw = claims.get("scope", claims.get("scp", ""))
        if isinstance(raw, str):
            scopes = set(raw.split())
        elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
            scopes = set(raw)
        else:
            raise TokenRejected("token scope claim has an invalid shape")
        if config.workspace_id:
            # Cognito client scopes are available to every pool user. Membership
            # must come from signed claims, including on reads without a scope override.
            groups = claims.get("cognito:groups")
            if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
                raise ScopeMissing("Workspace membership required")
            admin = config.workspace_id + "-admins" in groups
            if not admin and (required_scope == config.admin_scope or config.workspace_id + "-operators" not in groups):
                raise ScopeMissing("Workspace role required")
            if config.producer_scope in scopes or (
                config.workspace_id == "education" and config.approval_scope in scopes
            ):
                raise ScopeMissing("Unexpected workspace scope")
        if required_scope is not None:
            roles = {config.producer_scope: PRODUCER, config.operator_scope: OPERATOR,
                     config.approval_scope: APPROVER, config.admin_scope: ADMIN}
            if required_scope not in roles:
                raise ValueError('unsupported server-required scope')
            if required_scope not in scopes or (required_scope == config.approval_scope and config.operator_scope not in scopes):
                raise ScopeMissing('token does not carry the required scope')
            return roles[required_scope], subject
        if config.producer_scope in scopes:
            return PRODUCER, subject
        if config.operator_scope in scopes:
            return OPERATOR, subject
        raise ScopeMissing("token carries no SentinelOps scope")
