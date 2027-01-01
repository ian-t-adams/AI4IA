"""Per-model, short-lived qualification gates in the private video store.

Default off: nothing here runs unless ``AI4IA_APPS_VIDEO_QUALIFICATION_RELEASE``
names the one release under qualification. Each approval is a separate,
operator-written, create-only private Blob naming one canonical model. It binds
that release and a one-way digest of the sole pilot identity, never the identity
itself, and expires within 30 minutes. All gates share one release window: the
first model's gate fixes its cutoff (at most 30 minutes after that gate's issue),
every later gate repeats that exact cutoff, lies inside it and is issued only
after the previous gate was accepted, so no gate extends the window and none is
scheduled ahead. Nothing is admitted before a gate's issue time or at or after
its expiry or the cutoff. The API closes an open gate exactly once,
by ETag compare-and-swap, before the allowance claim and before any egress, and
re-reads the whole history in the final pre-egress hook. Only the operator moves
a consumed gate to ``accepted``, by conditional overwrite after verified private
playback and accounting; every later model needs every earlier gate accepted,
its job delivered and the ledger matching exactly. The separate signed, expiring
browser profile permits that same operator to start once and confirm playback
from the authenticated app. Neither path can reopen or extend a gate. Anything
malformed, missing, foreign, expired, revoked, unaccepted, concurrent or
uncertain halts qualification.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from ..policy.models import ClaimRule, DomainRule, StrictRecord
from .contract import _unique_object
from .profiles import PROFILES

GATE_SCHEMA = "ai4ia.video-qualification-gate/v1"
GATE_PREFIX = "_ai4ia-control/video-jobs/qualification/v1/"
PRINCIPAL_CONTEXT = "ai4ia.video-qualification/v1"
# Approved synthetic qualification prompt, byte-exact (final period included).
PROMPT = "A red paper boat floats across a calm pond in daylight."
# The first approved attempt; every other model needs its consumed gate first.
FIRST_MODEL = "fal-minimax-h3-max-turbo"
# One attempt per canonical model, scoped to qualification only.
MAX_ATTEMPTS = len(PROFILES)
PILOT_ORDER = (FIRST_MODEL, *(item.id for item in PROFILES if item.id != FIRST_MODEL))
MAX_GATE_LIFETIME = timedelta(minutes=30)
# The single, short release window, fixed by the first model's gate.
MAX_WINDOW = timedelta(minutes=30)
MAX_GATE_BYTES = 2048
RELEASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{6,63}$")

Hex64 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Handle = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


def gate_path(model: str, window: PilotWindow | None = None) -> str:
    prefix = window.control_prefix if window else GATE_PREFIX
    return f"{prefix}{model}.json"


def usage_id(handle: str) -> str:
    return f"video-qualification-{handle}"


def principal_digest(release: str, tenant: str, obj: str) -> str:
    """One-way binding of a release to the sole pilot (lowercase GUIDs)."""
    text = f"{PRINCIPAL_CONTEXT}\n{release}\n{tenant.lower()}\n{obj.lower()}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def valid_release(value: str | None) -> bool:
    return value is not None and bool(RELEASE_RE.fullmatch(value))


class SubjectRule(DomainRule):
    """A release-specific positive selector, never a general policy claim."""
    claim: Literal["subject"]
    value: Hex64 = Field(repr=False)

    def matches(self, release: str, tenant: str, oid: str) -> bool:
        text = f"ai4ia.video-subject/v1\n{release}\n{tenant}\n{oid}"
        return hmac.compare_digest(self.value, hashlib.sha256(text.encode()).hexdigest())


class _PilotDomain(StrictRecord):
    default: DomainRule
    mappings: tuple[ClaimRule | SubjectRule]


@dataclass(frozen=True, slots=True)
class PilotWindow:
    release: str
    principal: str = field(repr=False)
    authorization: str = field(repr=False)
    start: datetime
    end: datetime
    video_grant: ClaimRule | SubjectRule = field(repr=False)
    raw: str = field(repr=False)

    @classmethod
    def parse(cls, raw: str) -> PilotWindow:
        if len(raw.encode()) > 4096:
            raise ValueError("Oversized qualification window.")
        value = json.loads(raw, object_pairs_hook=_unique_object)
        if (
            not isinstance(value, dict)
            or set(value) != {"version", "release", "principal", "authorization", "startsAt", "expiresAt", "domains"}
            or type(value["version"]) is not int or value["version"] != 2
            or any(not isinstance(value[k], str) or not re.fullmatch("[a-f0-9]{64}", value[k])
                   for k in ("release", "principal", "authorization"))
            or any(not isinstance(value[k], str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z", value[k])
                   for k in ("startsAt", "expiresAt"))
        ):
            raise ValueError("Invalid qualification window.")
        start, end = (datetime.fromisoformat(value[k]) for k in ("startsAt", "expiresAt"))
        domains = value["domains"]
        if (
            not timedelta(0) < end - start <= MAX_WINDOW or len(PILOT_ORDER) != 5
            or not isinstance(domains, dict) or set(domains) != {"models", "videoModels"}
        ):
            raise ValueError("Invalid qualification scope.")
        rules: dict[str, ClaimRule | SubjectRule] = {}
        for name, data in domains.items():
            domain = _PilotDomain.model_validate(data)
            rule = domain.mappings[0]
            scopes = ({"video"},) if name == "models" else ({FIRST_MODEL}, set(PILOT_ORDER))
            if (
                domain.default.model_fields_set or rule.model_fields_set != {"claim", "value", "allow"}
                or "*" in rule.value or set(rule.allow) not in scopes
            ):
                raise ValueError("Invalid qualification mapping.")
            rules[name] = rule
        if len({(rule.claim, rule.value) for rule in rules.values()}) != 1:
            raise ValueError("Inconsistent qualification scope.")
        return cls(value["release"], value["principal"], value["authorization"], start, end, rules["videoModels"], raw)

    @property
    def control_prefix(self) -> str:
        # A new producer receipt changes the release, not the operator's budget.
        return f"_ai4ia-control/video-jobs/qualification/v2/{self.authorization}/"

    def active(self, now: datetime) -> bool:
        return self.start <= now < self.end

    def marker(self) -> bytes:
        # Create-only, independent of the first gate. Even a removed gate is not restartable.
        return json.dumps({"release": self.release, "approval": hashlib.sha256(self.raw.encode()).hexdigest()}).encode()


class Gate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_id: Literal["ai4ia.video-qualification-gate/v1"] = Field(alias="schema")
    app: Literal["ai4ia"]
    release: str = Field(min_length=7, max_length=64)
    model: str = Field(min_length=1, max_length=64)
    principal: Hex64
    issuedAt: AwareDatetime
    expiresAt: AwareDatetime
    # The release window cutoff: the first model's gate sets it, every later
    # gate must repeat it exactly.
    windowEndsAt: AwareDatetime
    state: Literal["open", "consumed", "accepted", "revoked"]
    handle: Handle | None = None
    consumedAt: AwareDatetime | None = None
    # Written only by the operator, by conditional overwrite, after verified
    # private playback and accounting of this gate's attempt.
    acceptedAt: AwareDatetime | None = None

    def bound(self, *, model: str, release: str, principal: str, now: datetime) -> bool:
        """Exact model/release/identity, issued already, before its expiry and the cutoff."""
        return (
            self.model == model and self.release == release
            and hmac.compare_digest(self.principal, principal)
            and self.inside_window() and self.live(now)
        )

    def live(self, now: datetime) -> bool:
        """Admissible at ``now``: never before issue, never at or after expiry.

        ``inside_window`` guarantees expiry never passes the release cutoff.
        """
        return self.issuedAt <= now < self.expiresAt

    def inside_window(self) -> bool:
        """A short explicit lifetime ending no later than the window cutoff."""
        return (
            timedelta(0) < self.expiresAt - self.issuedAt <= MAX_GATE_LIFETIME
            and self.expiresAt <= self.windowEndsAt
            and (self.consumedAt is None or self.issuedAt <= self.consumedAt < self.expiresAt)
        )

    def dump(self) -> bytes:
        return self.model_dump_json(by_alias=True).encode("utf-8")


MALFORMED = "malformed"


def parse_gate(raw: bytes, model: str) -> Gate | None:
    if len(raw) > MAX_GATE_BYTES:
        return None
    try:
        gate = Gate.model_validate(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object))
    except (ValidationError, ValueError, RecursionError):
        return None
    used = gate.handle is not None
    if gate.model != model or used != (gate.consumedAt is not None):
        return None
    if (gate.state in {"consumed", "accepted"} and not used) or (gate.state == "open" and used):
        return None
    if (gate.acceptedAt is not None) != (gate.state == "accepted"):
        return None
    if gate.acceptedAt is not None and gate.consumedAt is not None and gate.acceptedAt < gate.consumedAt:
        return None
    return gate


def one_window(prior: Iterable[Gate], target: Gate) -> bool:
    """Every gate inside the first model's window, each issued after the previous acceptance.

    The first model's gate is the earliest and fixes the cutoff; a later gate can
    neither move nor outlive it, nor be issued before its predecessor was
    accepted. ``prior`` gates are already required to be accepted.
    """
    ordered = [*sorted(prior, key=lambda gate: gate.issuedAt), target]
    anchor = ordered[0]
    start, cutoff = anchor.issuedAt, anchor.windowEndsAt
    if anchor.model != FIRST_MODEL or not timedelta(0) < cutoff - start <= MAX_WINDOW:
        return False
    previous: Gate | None = None
    for gate in ordered:
        if gate.windowEndsAt != cutoff or gate.issuedAt < start or not gate.inside_window():
            return False
        if previous is not None and (previous.acceptedAt is None or gate.issuedAt < previous.acceptedAt):
            return False
        previous = gate
    return True


@dataclass(frozen=True, slots=True)
class OpenGate:
    gate: Gate
    etag: str


Busy = Literal["busy"]
Malformed = Literal["malformed"]
