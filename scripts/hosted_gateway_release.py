"""Shared hosted OIDC ARM transport for the gateway release and inspection scripts.

``scripts/apps_gateway_release.py`` and ``scripts/hosted_gateway_permissions.py`` import
this module for the fixed production identity/app constants, the bounded direct-TLS
``http_request``, the GitHub OIDC -> ARM token exchange and ``Arm`` URL/read helpers.
It performs no writes of its own and has no entry point.
"""

from __future__ import annotations

import http.client
import http.client as http_client
import importlib.util
import json
import logging
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

logging.disable(logging.CRITICAL)

ROOT = Path(__file__).resolve().parents[1]
TENANT = "6907d2a4-685a-4aea-92ab-d930217467f1"
SUBSCRIPTION = "e852113b-6cb5-441c-ac68-26cff884e479"
CLIENT = "ac8d62b9-904f-4c84-9444-c41512acf74f"
REPOSITORY = "ian-t-adams/AI4IA"
RG = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-ai4ia-slurmfactory"
APPS = {
    "api": RG + "/providers/Microsoft.App/containerApps/ca-api-private-slurmfactory",
    "web": RG + "/providers/Microsoft.App/containerApps/ca-web-slurmfactory",
}
APP_API = "2025-01-01"
ARM_HOST = "management.azure.com"
TOKEN_HOST = "login.microsoftonline.com"
MAX_BODY = 4 * 1024 * 1024


class Refused(Exception):
    """A deliberate stop. ``phase`` is an allowlisted label, never response text."""

    def __init__(self, phase: str, status: int | None = None, detail: dict | None = None):
        super().__init__(phase)
        self.phase = phase
        self.status = status if type(status) is int and 100 <= status <= 599 else None
        self.detail = detail


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _oidc():
    return _load("_ai4ia_hosted_oidc_read", ROOT / "scripts" / "hosted_oidc_read.py")


# --------------------------------------------------------------------------- HTTP


def _url_parts(url: str, hosts: set[str]) -> tuple[str, str]:
    p = urlsplit(url)
    if (p.scheme != "https" or p.hostname not in hosts or p.port not in (None, 443)
            or p.username or p.password or p.fragment or "\\" in url):
        raise Refused("url")
    return p.hostname, (p.path or "/") + ("?" + p.query if p.query else "")


def tls_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def http_request(method: str, url: str, *, hosts: set[str], headers: dict[str, str] | None = None,
                 body: bytes | None = None, limit: int = MAX_BODY, timeout: float = 30,
                 phase: str = "arm") -> tuple[int, dict[str, str], bytes]:
    """Direct TLS request: no proxy, no redirect, identity encoding, bounded body."""
    host, target = _url_parts(url, hosts)
    conn = http.client.HTTPSConnection(host, 443, timeout=timeout,
                                       context=tls_context())
    try:
        conn.request(method, target, body=body,
                     headers={**(headers or {}), "Accept-Encoding": "identity"})
        response = conn.getresponse()
        status = response.status
        lowered = {k.lower(): v for k, v in response.getheaders()}
        if lowered.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
            raise Refused(phase, status)
        data = response.read(limit + 1)
        if len(data) > limit:
            raise Refused(phase, status)
        return status, lowered, data
    finally:
        conn.close()


def acquire_arm_token(env: dict[str, str], now: float, http=http_request) -> str:
    oidc = _oidc()
    try:
        url = oidc.oidc_url(env.get("ACTIONS_ID_TOKEN_REQUEST_URL"))
    except oidc.Refused as e:
        raise Refused(e.phase) from None
    runtime = env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not runtime or len(runtime) > 16384:
        raise Refused("assertion-runtime-token")
    try:
        status, _, body = http("GET", url, hosts={urlsplit(url).hostname}, limit=65536,
                               phase="assertion-response",
                               headers={"Authorization": "Bearer " + runtime})
    except (OSError, http_client.HTTPException):
        raise Refused("assertion-transport") from None
    if status != 200:
        raise Refused("assertion-response", status)
    try:
        value = json.loads(body)["value"]
    except (ValueError, TypeError, KeyError):
        raise Refused("assertion-response", status) from None
    try:
        assertion = oidc.check_assertion(value, env["GITHUB_SHA"], int(now))
    except oidc.Refused as e:
        raise Refused(e.phase, status) from None
    form = urlencode({
        "client_assertion": assertion,
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_id": CLIENT,
        "grant_type": "client_credentials",
        "scope": "https://management.azure.com/.default",
    }).encode("ascii")
    try:
        status, _, body = http("POST", f"https://{TOKEN_HOST}/{TENANT}/oauth2/v2.0/token",
                               hosts={TOKEN_HOST}, body=form, limit=32768, phase="credential",
                               headers={"Content-Type": "application/x-www-form-urlencoded"})
    except (OSError, http_client.HTTPException):
        raise Refused("credential") from None
    if status != 200:
        raise Refused("credential", status)
    try:
        token = json.loads(body)["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise Refused("credential", status) from None
    return token


class Arm:
    def __init__(self, token: str, http=http_request, sleep=time.sleep, clock=time.monotonic):
        self._token = token
        self._http = http
        self.sleep = sleep
        self.clock = clock
        self.writes = 0

    def _call(self, method, url, body=None, phase="arm"):
        headers = {"Authorization": "Bearer " + self._token}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        return self._http(method, url, hosts={ARM_HOST}, headers=headers, body=payload,
                          phase=phase)

    @staticmethod
    def url(path: str, api: str = APP_API, **query: str) -> str:
        return f"https://{ARM_HOST}{path}?" + urlencode({"api-version": api, **query})

    def get(self, path: str, api: str = APP_API, phase: str = "arm", **query: str) -> dict:
        status, _, body = self._call("GET", self.url(path, api, **query), phase=phase)
        if status != 200:
            raise Refused(phase, status)
        try:
            value = json.loads(body)
        except ValueError:
            raise Refused(phase, status) from None
        if not isinstance(value, dict):
            raise Refused(phase, status)
        return value

    def list(self, path: str, api: str = APP_API, phase: str = "arm", pages: int = 20) -> list:
        url, rows = self.url(path, api), []
        for _ in range(pages):
            status, _, body = self._call("GET", url, phase=phase)
            if status != 200:
                raise Refused(phase, status)
            try:
                page = json.loads(body)
                rows.extend(page["value"])
            except (ValueError, KeyError, TypeError):
                raise Refused(phase, status) from None
            url = page.get("nextLink")
            if not url:
                return rows
            _url_parts(url, {ARM_HOST})
        raise Refused(phase)
