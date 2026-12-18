"""Managed identity bearer for the direct Azure Speech transport.

``AI4IA_SPEECH_TRANSPORT=direct`` sends photo avatar REST and the Speech Voice
Live WebSocket handshake to one validated Speech endpoint. The only credential
is an Entra token for the API's managed identity; no Speech or gateway key is
ever sent on this transport.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from .config import SPEECH_DIRECT_SCOPE, Settings

SpeechTokenProvider = Callable[[], Awaitable[str]]


class SpeechDirectCredential:
    """One managed identity credential shared by the direct Speech callers."""

    def __init__(self, settings: Settings) -> None:
        from azure.identity.aio import ManagedIdentityCredential, get_bearer_token_provider

        self._credential = ManagedIdentityCredential(client_id=settings.api_identity_client_id)
        # The bearer policy caches and refreshes the token before expiry.
        self._provider = get_bearer_token_provider(self._credential, SPEECH_DIRECT_SCOPE)

    @property
    def token_provider(self) -> SpeechTokenProvider:
        return self._provider

    async def close(self) -> None:
        await self._credential.close()
