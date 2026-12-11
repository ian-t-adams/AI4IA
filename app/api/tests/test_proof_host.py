"""Owner-only admission on Container Apps revision and label hosts."""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ai4ia_api.auth.base import AuthCredentials, AuthenticatedUser
from ai4ia_api.main import create_app
from ai4ia_api.proof_host import RevisionHostGuard, is_revision_host, owner_admitted
from tests.conftest import make_settings

OWNER = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
OTHER = "11111111-2222-3333-4444-555555555555"
LABEL = "ca-api-private-slurmfactory---proof.example.eastus2.azurecontainerapps.io"
REVISION = "ca-api-private-slurmfactory--gwon-aaaaaaa-456.example.eastus2.azurecontainerapps.io"
MAIN = "ca-api-private-slurmfactory.example.eastus2.azurecontainerapps.io"


class _Provider:
    """Authenticates ``Bearer <oid>`` as that object ID."""

    async def authenticate(self, credentials: AuthCredentials) -> AuthenticatedUser:
        oid = credentials.token or ""
        return AuthenticatedUser(
            internal_user_id="u-" + oid[:8], subject=oid, issuer="test",
            provider="test", oid=oid,
        )


@pytest.fixture
def client_for():
    clients = []

    def build(owner: str | None):
        client = TestClient(create_app(make_settings(proof_owner_oid=owner)))
        client.__enter__()
        client.app.state.auth_provider = _Provider()
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def _sessions(client, host: str, oid: str):
    return client.post("/api/sessions", json={}, headers={
        "Host": host, "Authorization": "Bearer " + oid})


def _chat(client, host: str, oid: str):
    return client.post("/api/chat", json={"sessionId": "proof-test", "content": "hi"}, headers={
        "Host": host, "Authorization": "Bearer " + oid})


def test_host_classification():
    assert is_revision_host(LABEL) and is_revision_host(REVISION)
    assert is_revision_host(LABEL + ":443")
    assert is_revision_host(LABEL + ".")
    assert is_revision_host(LABEL.upper())
    assert is_revision_host("app--x.contoso.com")
    assert not is_revision_host(MAIN)
    assert not is_revision_host(None)


def test_missing_host_header_passes_through_the_guard():
    received = []
    messages = []

    async def app(scope, receive, send):
        received.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "method": "GET", "path": "/health/live", "headers": []}
    asyncio.run(RevisionHostGuard(app)(scope, receive, send))
    assert received == [scope]
    assert messages[0]["status"] == 200


def test_owner_match_is_exact_uuid():
    assert owner_admitted(OWNER, OWNER.upper())
    assert not owner_admitted(OWNER, OTHER)
    assert not owner_admitted(None, OWNER)
    assert not owner_admitted("not-a-guid", "not-a-guid")


def test_label_host_admits_only_the_configured_owner(client_for):
    client = client_for(OWNER)
    assert _sessions(client, LABEL, OWNER).status_code == 201
    assert _sessions(client, LABEL, OTHER).status_code == 403
    assert _chat(client, LABEL, OTHER).status_code == 403
    # Control: the same non-owner is unaffected on the app's main host.
    assert _sessions(client, MAIN, OTHER).status_code == 201


def test_revision_hosts_without_configured_owner_admit_nobody(client_for):
    client = client_for(None)
    assert _sessions(client, REVISION, OWNER).status_code == 403
    assert _chat(client, REVISION, OWNER).status_code == 403
    assert _sessions(client, MAIN, OWNER).status_code == 201


def test_revision_host_exposes_only_health_and_proof_routes(client_for):
    client = client_for(OWNER)
    blocked = client.get("/api/sessions", headers={"Host": LABEL, "Authorization": "Bearer " + OWNER})
    assert blocked.status_code == 404
    assert blocked.json()["code"] == "revision_host_route_disabled"
    assert client.get("/api/sessions", headers={
        "Host": MAIN, "Authorization": "Bearer " + OWNER}).status_code == 200
    assert client.get("/health/live", headers={"Host": LABEL}).status_code == 200


def test_revision_host_refuses_websockets(client_for):
    client = client_for(OWNER)
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/realtime", headers={"Host": LABEL}):
            pass
    assert closed.value.code == 1008
