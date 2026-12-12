"""Domain models for the per-user document library.

The manifest carries fields populated by ingest, retrieval, compute, media,
sharing, annotations, and memory save/forget so those features can evolve without
container migrations.

Sharing: ``visibility`` may be ``shared`` (read access to
the principals in ``acl``, by email) or ``public`` (every authenticated user in
the tenant). Mutations remain owner-only, and annotations/memories never travel
with a shared document. The fields are additive with inert defaults, so enabling
sharing was not a schema change.
"""
from __future__ import annotations

from ..trace_summary import TraceSummary

import uuid
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field, PrivateAttr


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return uuid.uuid4().hex


# userId stamped on the built-in analyzers. A real user id is never this value,
# so built-ins can never collide with or be mutated by a user's custom analyzers.
SYSTEM_OWNER = "__system__"


class DocumentStatus(str, Enum):
    # Manifest created; bytes not yet persisted.
    pending = "pending"
    # Raw bytes stored (blob); not yet cracked by Content Understanding.
    stored = "stored"
    # Content Understanding ingest in flight.
    analyzing = "analyzing"
    # Cracked + indexed; available for retrieval.
    ready = "ready"
    # Ingest failed; ``error`` carries the reason.
    failed = "failed"


class Modality(str, Enum):
    document = "document"
    image = "image"
    audio = "audio"
    video = "video"
    text = "text"
    other = "other"


class Visibility(str, Enum):
    # Owner-only (the default).
    private = "private"
    # Owner plus the principals listed in ``acl``.
    shared = "shared"
    # Owner plus every authenticated user. The app authenticates against a single
    # Entra tenant (and dev auth is local), so "public" is tenant-walled by
    # construction: there is no unauthenticated path to a document. No public,
    # unauthenticated URLs are ever minted.
    public = "public"


class AnalyzerKind(str, Enum):
    # A Content Understanding prebuilt analyzer surfaced to every user.
    builtin = "builtin"
    # A user-defined analyzer stored in the per-user registry.
    custom = "custom"


class AnalyzerProvider(str, Enum):
    content_understanding = "content_understanding"
    mistral = "mistral"


class AnalyzerOperation(str, Enum):
    asynchronous = "asynchronous"
    synchronous = "synchronous"


class Analyzer(BaseModel):
    """A selectable Content Understanding analyzer.

    Built-ins are constants (see :data:`BUILTIN_ANALYZERS`) returned to every
    user and never persisted. Custom analyzers are stored per-user (PK
    ``/userId``) and selectable at upload. The CU config is consumed by the ingest
    worker.
    """

    id: str = Field(default_factory=_new_id)
    userId: str
    name: str
    description: str = ""
    kind: AnalyzerKind = AnalyzerKind.custom
    provider: AnalyzerProvider = AnalyzerProvider.content_understanding
    modelId: str | None = None
    modelVersion: str | None = None
    serviceAnalyzerId: str | None = None
    apiVersion: str | None = None
    operation: AnalyzerOperation = AnalyzerOperation.asynchronous
    preview: bool = False
    # Modalities this analyzer is appropriate for (UI filtering + validation).
    modalities: list[Modality] = Field(default_factory=lambda: [Modality.document])
    # CU base analyzer id this one derives from (e.g. a prebuilt). Used by the
    # 11B ingest worker; unset for a from-scratch custom analyzer.
    baseAnalyzerId: str | None = None
    # Opaque CU analyzer configuration (field schema, etc.). Validated/consumed
    # in 11B; kept as a free-form dict so the registry isn't coupled to the CU
    # schema version.
    config: dict = Field(default_factory=dict)
    createdAt: datetime = Field(default_factory=_now)
    updatedAt: datetime = Field(default_factory=_now)

    @property
    def builtin(self) -> bool:
        return self.kind == AnalyzerKind.builtin


# Built-in analyzers surfaced to every user. These are logical descriptors; the
# concrete CU prebuilt-analyzer ids are configured in Settings so deployments can
# override them without changing manifests.
BUILTIN_ANALYZERS: tuple[Analyzer, ...] = (
    Analyzer(
        id="builtin-document",
        userId=SYSTEM_OWNER,
        name="Document",
        description="General document understanding (PDF, Office, text): layout, "
        "sections, tables, and a summary.",
        kind=AnalyzerKind.builtin,
        modalities=[Modality.document, Modality.text],
    ),
    Analyzer(
        id="builtin-image",
        userId=SYSTEM_OWNER,
        name="Image",
        description="Image understanding: caption, OCR text, and detected content.",
        kind=AnalyzerKind.builtin,
        modalities=[Modality.image],
    ),
    Analyzer(
        id="builtin-audio",
        userId=SYSTEM_OWNER,
        name="Audio",
        description="Audio transcription with speaker diarization.",
        kind=AnalyzerKind.builtin,
        modalities=[Modality.audio],
    ),
    Analyzer(
        id="builtin-video",
        userId=SYSTEM_OWNER,
        name="Video",
        description="Video understanding: transcript, key frames, and segments.",
        kind=AnalyzerKind.builtin,
        modalities=[Modality.video],
    ),
    Analyzer(
        id="cu-read-sync",
        userId=SYSTEM_OWNER,
        name="Content Understanding Read (synchronous preview)",
        description=(
            "Low-latency in-memory OCR for small documents and images "
            "(preview; 10 MB, first 5 PDF pages)."
        ),
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-read",
        apiVersion="2026-06-01-preview",
        operation=AnalyzerOperation.synchronous,
        preview=True,
        modalities=[Modality.document, Modality.text, Modality.image],
    ),
    Analyzer(
        id="cu-layout-sync",
        userId=SYSTEM_OWNER,
        name="Content Understanding Layout (synchronous preview)",
        description=(
            "Low-latency in-memory layout, tables, figures, signatures, and "
            "document metadata (preview; 10 MB, first 5 PDF pages)."
        ),
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-layout",
        apiVersion="2026-06-01-preview",
        operation=AnalyzerOperation.synchronous,
        preview=True,
        modalities=[Modality.document, Modality.text, Modality.image],
    ),
    Analyzer(
        id="cu-agentic-document",
        userId=SYSTEM_OWNER,
        name="Content Understanding Agentic document (preview)",
        description=(
            "Operator-configured multistep document reasoning for calculations, "
            "validation, and evidence spread across a document (preview; higher "
            "latency/cost and approximately 400K TPM per job)."
        ),
        kind=AnalyzerKind.builtin,
        modelId="gpt-5.2",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document],
        config={"workflow": "agentic"},
    ),
    Analyzer(
        id="cu-tax-1041-k1",
        userId=SYSTEM_OWNER,
        name="CU Tax: 1041 Schedule K-1 (preview)",
        description="Estate and trust Schedule K-1 structured extraction.",
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-tax.us.1041ScheduleK1",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document, Modality.image],
        config={"workflow": "advanced"},
    ),
    Analyzer(
        id="cu-tax-1120s-k1",
        userId=SYSTEM_OWNER,
        name="CU Tax: 1120-S Schedule K-1 (preview)",
        description="S-corporation Schedule K-1 structured extraction.",
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-tax.us.1120SScheduleK1",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document, Modality.image],
        config={"workflow": "advanced"},
    ),
    Analyzer(
        id="cu-tax-1065-k1",
        userId=SYSTEM_OWNER,
        name="CU Tax: 1065 Schedule K-1 (preview)",
        description="Partnership Schedule K-1 structured extraction.",
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-tax.us.1065ScheduleK1",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document, Modality.image],
        config={"workflow": "advanced"},
    ),
    Analyzer(
        id="cu-tax-8865-k1",
        userId=SYSTEM_OWNER,
        name="CU Tax: 8865 Schedule K-1 (preview)",
        description="Foreign partnership Schedule K-1 structured extraction.",
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-tax.us.8865ScheduleK1",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document, Modality.image],
        config={"workflow": "advanced"},
    ),
    Analyzer(
        id="cu-tax-mn-m1",
        userId=SYSTEM_OWNER,
        name="CU Tax: Minnesota M1 (preview)",
        description="Minnesota individual income tax return structured extraction.",
        kind=AnalyzerKind.builtin,
        serviceAnalyzerId="prebuilt-tax.us.mn.m1",
        apiVersion="2026-06-01-preview",
        preview=True,
        modalities=[Modality.document, Modality.image],
        config={"workflow": "advanced"},
    ),
    Analyzer(
        id="mistral-document-ai",
        userId=SYSTEM_OWNER,
        name="Mistral Document AI",
        description="Structured PDF/image extraction to Markdown (GA; 30 pages / 30 MB).",
        kind=AnalyzerKind.builtin,
        provider=AnalyzerProvider.mistral,
        modelId="mistral-document-ai-2512",
        modelVersion="1",
        modalities=[Modality.document, Modality.image],
    ),
    Analyzer(
        id="mistral-ocr",
        userId=SYSTEM_OWNER,
        name="Mistral OCR 4",
        description="OCR to Markdown with table structure (Preview; 30 pages / 30 MB).",
        kind=AnalyzerKind.builtin,
        provider=AnalyzerProvider.mistral,
        modelId="mistral-ocr-4-0",
        modelVersion="1",
        modalities=[Modality.document, Modality.image],
    ),
)

BUILTIN_ANALYZER_IDS: frozenset[str] = frozenset(a.id for a in BUILTIN_ANALYZERS)


class DocumentAnnotation(BaseModel):
    """An owner's note attached to a library document.

    Annotations are additive, owner-private metadata: free-form notes the owner
    pins to a document, optionally anchored to a location (a page label, an
    ``mm:ss`` timestamp, a quoted span, etc.). They live on the manifest like
    :class:`DocumentVersion`, default empty so adding them is not a breaking
    migration, and round-trip through both the in-memory and Cosmos stores
    unchanged. They are presentation metadata for the owner only — never injected
    into the model's retrieval context — so they carry no prompt-injection surface.
    Mutations are owner-only (``require_owner``); reads use ``can_access`` (which is
    owner-only in v1).
    """

    id: str = Field(default_factory=_new_id)
    # The note text (multi-line allowed). Sanitized + length-capped at the API edge.
    body: str
    # Optional free-form anchor (single line): a page label, "mm:ss", a short quote.
    anchor: str = ""
    createdAt: datetime = Field(default_factory=_now)
    updatedAt: datetime = Field(default_factory=_now)

    def touch(self) -> None:
        self.updatedAt = _now()


class DocumentVersion(BaseModel):
    """An "adjust & return" derived artifact of a library document.

    Each export writes a **new** versioned blob under
    ``{userId}/{documentId}/versions/{n}/...`` and appends one of these to the
    owning :class:`UserDocument`. The original artifacts (raw + parsed) are never
    overwritten, so the source stays immutable and every adjustment is an additive
    pointer. ``n`` is 1-based and dense (the manifest's next version is
    ``len(versions) + 1``). The field is additive with an inert default so adding
    it is not a breaking manifest migration and round-trips through both the
    in-memory and Cosmos stores unchanged.
    """

    n: int
    # Stored blob path of this version's artifact (under the versions/ prefix).
    path: str
    # Sanitized filename surfaced to the user/UI (already ``_safe_filename``-d).
    filename: str
    contentType: str = "text/markdown"
    size: int = 0
    # Short, single-line provenance (e.g. "totals by quarter"); sanitized before
    # it is ever shown to the model or the user.
    note: str = ""
    createdAt: datetime = Field(default_factory=_now)


class DocumentAnalysis(BaseModel):
    """One analyzer invocation's compact, provider-neutral provenance."""

    provider: str
    model: str
    version: str | None = None
    pages: int | None = None
    deployment: str | None = None
    region: str | None = None
    sku: str | None = None
    dataZone: str | None = None
    residency: str | None = None
    apiVersion: str | None = None
    operation: str | None = None
    workflow: str | None = None
    completionModel: str | None = None
    usage: dict = Field(default_factory=dict)
    confidenceCount: int = 0
    groundedFieldCount: int = 0
    averageConfidence: float | None = None
    minimumConfidence: float | None = None
    contentFilterCount: int = 0


class UserDocument(BaseModel):
    """A document in a user's cross-session library (manifest; PK ``/userId``).

    The raw bytes and any parsed artifacts live in blob storage (added with the
    11B ingest path); this manifest holds identity, status, dedupe hash, and the
    artifact pointers. ``userId`` is the partition key *and* is ownership-checked
    on every access (defense in depth).
    """

    id: str = Field(default_factory=_new_id)
    userId: str
    filename: str
    contentType: str = ""
    # Size of the original uploaded bytes.
    size: int = 0
    # sha256 of the raw bytes (hex). Combined with ``analyzerId`` it is the
    # dedupe key: re-uploading identical bytes for the same analyzer reuses the
    # existing manifest instead of re-cracking.
    contentHash: str = ""
    modality: Modality = Modality.other
    status: DocumentStatus = DocumentStatus.pending
    # Analyzer selected/used to crack this document (a builtin or custom id).
    analyzerId: str | None = None
    analysis: DocumentAnalysis | None = None
    traceSummary: TraceSummary | None = Field(default=None, exclude_if=lambda value: value is None)
    # Legacy flat fields remain readable for manifests written before analysis
    # provenance was compacted into one Cosmos patch operation.
    analysisProvider: str | None = None
    analysisModel: str | None = None
    analysisVersion: str | None = None
    analysisPages: int | None = None
    analysisDeployment: str | None = None
    analysisRegion: str | None = None
    analysisSku: str | None = None
    analysisDataZone: str | None = None
    analysisResidency: str | None = None
    # One-line summary produced by Content Understanding (filled in 11B).
    summary: str = ""
    # Blob artifact paths (filled by the 11B ingest path): raw upload, parsed
    # markdown, and the chunk sidecar. Kept as nullable pointers so the manifest
    # is valid the moment it is created, before any artifact exists.
    rawPath: str | None = None
    parsedPath: str | None = None
    chunksPath: str | None = None
    analysisPath: str | None = None
    # Number of embedded chunks indexed for retrieval (filled in 11B).
    chunkCount: int = 0
    # Failure reason when ``status == failed``.
    error: str | None = None
    # --- Sharing ---
    # ``visibility`` governs who may *read* this document; mutations always stay
    # owner-only. ``acl`` is the grant list for ``visibility == shared``: it holds
    # normalized grantee *emails* (lowercased), not internal user ids — sharing is
    # done by email (the universal collaboration primitive) while ownership and
    # partitioning stay keyed on the owner's ``userId``. Both fields are additive
    # with inert defaults (``private`` / empty), so enabling sharing is not a
    # breaking manifest migration. Annotations and saved memories never travel
    # with a shared document (owner-private by design).
    visibility: Visibility = Visibility.private
    acl: list[str] = Field(default_factory=list)
    # Sessions that reference this library document (for cascade/usage views).
    sessionLinks: list[str] = Field(default_factory=list)
    # "Adjust & return" derived artifacts. Additive, default empty so
    # the manifest contract is unchanged for documents that were never exported.
    # The original raw/parsed artifacts are never mutated; each export appends one
    # dense, 1-based entry here.
    versions: list[DocumentVersion] = Field(default_factory=list)
    # Owner-private notes pinned to this document. Additive, default
    # empty so the manifest contract is unchanged for un-annotated documents, and
    # deliberately excluded from the model-facing summary so notes never leak into
    # the retrieval/prompt context.
    annotations: list[DocumentAnnotation] = Field(default_factory=list)
    createdAt: datetime = Field(default_factory=_now)
    updatedAt: datetime = Field(default_factory=_now)
    _etag: str | None = PrivateAttr(default=None)

    def touch(self) -> None:
        self.updatedAt = _now()

    @property
    def version_count(self) -> int:
        return len(self.versions)

    @property
    def next_version(self) -> int:
        """1-based number for the next export (dense; one past the current max)."""
        return (max((v.n for v in self.versions), default=0)) + 1

    @property
    def latest_version(self) -> DocumentVersion | None:
        if not self.versions:
            return None
        return max(self.versions, key=lambda v: v.n)
