"""Microsoft Entra ID (JWT) auth provider.

Validates bearer tokens against the issuing tenant's JWKS with strict checks:
signature (RS256), ``aud``, ``iss``, ``tid`` (against an allowed set), and
``exp``/``nbf`` with a small clock skew. JWKS are fetched per tenant and cached.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import jwt

from .base import (
    AuthCredentials,
    AuthError,
    AuthenticatedUser,
    IdentityProviderUnavailableError,
    TokenValidationError,
)
from .policy_claims import verified_policy_claims
from .userid import InternalUserIdProvider

_PROVIDER = "entra"
_JWKS_TTL_SECONDS = 3600
_JWKS_FORCED_REFRESH_COOLDOWN_SECONDS = 60
_ALLOWED_ALGS = ("RS256",)


def _canonical_guid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class EntraPilotAdmission:
    tenant_id: str
    oid: str
    azp: str
    required_scope: str = "access_as_user"

    def __post_init__(self) -> None:
        if not all(
            _canonical_guid(value)
            for value in (self.tenant_id, self.oid, self.azp)
        ):
            raise ValueError("pilot tenant, object, and client IDs must be GUIDs")
        if not self.required_scope:
            raise ValueError("pilot delegated scope is required")


class EntraAuthProvider:
    def __init__(
        self,
        *,
        audience: str,
        allowed_tenants: list[str],
        pilot_admission: EntraPilotAdmission | None = None,
        user_ids: InternalUserIdProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not audience:
            raise ValueError("audience is required")
        if not allowed_tenants:
            raise ValueError("at least one allowed tenant is required")
        self._audience = audience
        # An app registration with requestedAccessTokenVersion=2 issues v2.0
        # access tokens whose ``aud`` is the bare client-ID GUID, while the v1
        # audience shape is ``api://<guid>``. Both are canonical identifiers for
        # the SAME app registration, so accept either form regardless of which
        # was configured. This is not a security loosening — any other audience
        # is still rejected below.
        accepted = {audience}
        if audience.startswith("api://"):
            accepted.add(audience[len("api://"):])
        else:
            accepted.add(f"api://{audience}")
        self._accepted_audiences = accepted
        self._allowed_tenants = {t.lower() for t in allowed_tenants}
        self._pilot_admission = pilot_admission
        self._pilot_tenant_id = (
            _canonical_guid(pilot_admission.tenant_id)
            if pilot_admission is not None
            else None
        )
        self._pilot_oid = (
            _canonical_guid(pilot_admission.oid)
            if pilot_admission is not None
            else None
        )
        self._pilot_azp = (
            _canonical_guid(pilot_admission.azp)
            if pilot_admission is not None
            else None
        )
        configured_audience = audience.removeprefix("api://")
        self._pilot_audience = (
            _canonical_guid(configured_audience)
            if pilot_admission is not None
            else None
        )
        if pilot_admission is not None and self._pilot_audience is None:
            raise ValueError("pilot v2 audience must be the API client-ID GUID")
        if pilot_admission is not None and self._pilot_oid in {
            self._pilot_azp,
            self._pilot_audience,
        }:
            raise ValueError("pilot user object ID must differ from client IDs")
        self._user_ids = user_ids or InternalUserIdProvider()
        self._http = http_client
        self._jwks_cache: dict[str, tuple[float, dict]] = {}
        self._jwks_locks: dict[str, asyncio.Lock] = {}
        self._jwks_last_forced_refresh: dict[str, float] = {}

    async def _fetch_jwks(self, tenant_id: str) -> dict:
        url = f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
        client = self._http or httpx.AsyncClient(timeout=10.0)
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            keys = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IdentityProviderUnavailableError(
                f"JWKS fetch failed ({type(exc).__name__})"
            ) from exc
        finally:
            if self._http is None:
                await client.aclose()
        if not isinstance(keys, dict):
            raise IdentityProviderUnavailableError("JWKS response is not a JSON object")
        self._jwks_cache[tenant_id] = (time.time() + _JWKS_TTL_SECONDS, keys)
        return keys

    def _jwks_lock(self, tenant_id: str) -> asyncio.Lock:
        lock = self._jwks_locks.get(tenant_id)
        if lock is None:
            lock = asyncio.Lock()
            self._jwks_locks[tenant_id] = lock
        return lock

    async def _jwks(self, tenant_id: str) -> dict:
        now = time.time()
        cached = self._jwks_cache.get(tenant_id)
        if cached and cached[0] > now:
            return cached[1]
        async with self._jwks_lock(tenant_id):
            cached = self._jwks_cache.get(tenant_id)
            if cached and cached[0] > time.time():
                return cached[1]
            return await self._fetch_jwks(tenant_id)

    async def _refresh_jwks(self, tenant_id: str, stale_keys: dict) -> dict:
        """Refresh once per cooldown unless another waiter already replaced the keys."""
        async with self._jwks_lock(tenant_id):
            cached = self._jwks_cache.get(tenant_id)
            if cached is not None and cached[1] is not stale_keys:
                return cached[1]
            now = time.time()
            last_refresh = self._jwks_last_forced_refresh.get(tenant_id)
            if (
                last_refresh is not None
                and now - last_refresh < _JWKS_FORCED_REFRESH_COOLDOWN_SECONDS
            ):
                return cached[1] if cached is not None else stale_keys
            # Record the attempt before IO so an unavailable endpoint cannot be
            # hammered by a stream of attacker-controlled unknown kids.
            self._jwks_last_forced_refresh[tenant_id] = now
            return await self._fetch_jwks(tenant_id)

    def _signing_key(self, token: str, jwks: dict) -> Any:
        """Resolve the RSA public key for ``token`` from a tenant JWKS by ``kid``.

        Raises a :class:`jwt.PyJWTError` subclass when no key matches, so the
        caller's ``except jwt.PyJWTError`` maps it to an ``AuthError`` (fail closed).
        """
        kid = jwt.get_unverified_header(token).get("kid")
        for raw in jwks.get("keys", []):
            if raw.get("kid") == kid:
                return jwt.PyJWK.from_dict(raw).key
        raise jwt.InvalidKeyError("no matching signing key for token kid")

    async def authenticate(self, credentials: AuthCredentials) -> AuthenticatedUser:
        token = credentials.token
        if not token:
            raise AuthError("Missing bearer token")
        try:
            unverified = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError as exc:  # malformed token
            raise TokenValidationError(f"Invalid token: {exc}") from exc

        unverified_tenant = unverified.get("tid")
        if self._pilot_admission is not None and not isinstance(unverified_tenant, str):
            raise AuthError("Token tenant is not allowed")
        tenant_id = str(unverified_tenant or "").lower()
        if tenant_id not in self._allowed_tenants:
            raise AuthError("Token tenant is not allowed")
        if (
            self._pilot_admission is not None
            and _canonical_guid(unverified_tenant) != self._pilot_tenant_id
        ):
            raise AuthError("Token tenant is not allowed")

        keys = await self._jwks(tenant_id)
        issuer = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
        try:
            # Select the signing key from the tenant JWKS by the token's ``kid``.
            try:
                signing_key = self._signing_key(token, keys)
            except jwt.InvalidKeyError:
                keys = await self._refresh_jwks(tenant_id, keys)
                signing_key = self._signing_key(token, keys)
            # PyJWT's ``audience`` only accepts a single string, so we disable its
            # check (verify_aud=False) and validate the audience ourselves against
            # the set of accepted forms below. Signature (RS256 only), issuer, and
            # the presence + validity of exp/iat are enforced here.
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=list(_ALLOWED_ALGS),
                issuer=issuer,
                options={"require": ["exp", "iat"], "verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise TokenValidationError(f"Token validation failed: {exc}") from exc

        aud = claims.get("aud")
        if self._pilot_admission is not None:
            if not isinstance(aud, str) or aud != self._pilot_audience:
                raise AuthError("Token does not satisfy the pilot identity contract")
        else:
            token_auds = [aud] if isinstance(aud, str) else list(aud or [])
            if not any(a in self._accepted_audiences for a in token_auds):
                raise AuthError("Token validation failed: Invalid audience")

        oid = claims.get("oid")
        if self._pilot_admission is not None:
            if (
                _canonical_guid(claims.get("tid")) != self._pilot_tenant_id
                or claims.get("iss") != issuer
                or claims.get("ver") != "2.0"
                or _canonical_guid(oid) != self._pilot_oid
                or _canonical_guid(claims.get("azp")) != self._pilot_azp
            ):
                raise AuthError("Token does not satisfy the pilot identity contract")
            scopes = claims.get("scp")
            if (
                not isinstance(scopes, str)
                or self._pilot_admission.required_scope not in scopes.split(" ")
            ):
                raise AuthError("Token does not satisfy the pilot delegated scope")
            subject = oid
        else:
            subject = str(claims.get("oid") or claims.get("sub") or "")
        if not subject:
            raise AuthError("Token has no subject (oid/sub)")

        return AuthenticatedUser(
            internal_user_id=self._user_ids.derive(
                provider=_PROVIDER, issuer=issuer, subject=subject, tenant_id=tenant_id
            ),
            subject=subject,
            issuer=issuer,
            tenant_id=tenant_id,
            provider=_PROVIDER,
            name=claims.get("name"),
            email=claims.get("preferred_username") or claims.get("email"),
            claims={k: claims.get(k) for k in ("roles", "scp") if k in claims},
            oid=oid if isinstance(oid, str) else None,
            tid=claims.get("tid") if isinstance(claims.get("tid"), str) else None,
            iss=claims.get("iss") if isinstance(claims.get("iss"), str) else None,
            ver=claims.get("ver") if isinstance(claims.get("ver"), str) else None,
            azp=claims.get("azp") if isinstance(claims.get("azp"), str) else None,
            policy_claims=verified_policy_claims(claims),
        )
