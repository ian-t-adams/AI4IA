"""Selects and constructs the document ingest pipeline.

Returns ``None`` when document understanding is disabled (or the library repo was
not built), so the upload endpoint refuses and nothing is constructed — the
default-OFF, zero-regression posture. When enabled, the backing IO mirrors the
rest of the app: an in-memory blob store + chunk store locally, and required
Azure Blob + Azure AI Search outside local. The Content Understanding client is
only wired when ``cu_base_url`` is set; without it in local mode, ``enrich`` is a
no-op and a document stays at ``stored`` with its instant quick-text summary.
"""
from __future__ import annotations

import logging

from ..catalog import ModelCatalog
from ..config import Environment, Settings
from ..content_understanding.client import ContentUnderstandingClient
from ..gateway.client import ModelGatewayClient
from ..memory.embedder import GatewayEmbedder
from ..usage.service import UsageService
from .blob_store import AzureBlobStore, BlobStore, InMemoryBlobStore
from .doc_chunks import DocChunkStore, InMemoryDocChunkStore
from .ingest import DocumentIngestor
from .mistral_document import MistralDocumentClient
from .repository import DocumentLibraryRepository
from .retrieval import DocumentRetrievalService

logger = logging.getLogger(__name__)


def _build_blob_store(settings: Settings) -> BlobStore:
    if settings.document_blob_account_url:
        return AzureBlobStore(
            settings.document_blob_account_url, settings.document_blob_container
        )
    return InMemoryBlobStore()


def _build_chunk_store(settings: Settings) -> DocChunkStore:
    endpoint = (settings.search_endpoint or "").strip()
    if endpoint:
        from .ai_search_chunks import AzureSearchDocChunkStore

        return AzureSearchDocChunkStore(
            endpoint=endpoint,
            index_name=settings.search_index_name,
            expected_dim=settings.memory_embedding_dimensions,
            semantic_ranking=settings.search_semantic_ranking,
            per_user_index=settings.search_index_per_user,
        )
    if settings.env != Environment.local:
        raise RuntimeError("AI4IA_SEARCH_ENDPOINT is required for document chunks outside local.")
    return InMemoryDocChunkStore(expected_dim=settings.memory_embedding_dimensions)


def build_document_ingestor(
    settings: Settings,
    *,
    library: DocumentLibraryRepository | None,
    gateway: ModelGatewayClient,
    catalog: ModelCatalog,
    usage: UsageService,
    entitlements=None,
) -> DocumentIngestor | None:
    if not settings.document_understanding_enabled or library is None:
        return None

    settings.validate_document_search(catalog)
    blob_store = _build_blob_store(settings)
    cu_client = None
    if settings.apps_content_understanding_enabled:
        # Only the issued apps route and lane token; never the legacy direct URL.
        cu_client = ContentUnderstandingClient(
            settings, token_provider=gateway.apps_content_understanding_token_provider(),
        )
    elif settings.cu_base_url:
        cu_client = ContentUnderstandingClient(settings)
    mistral_client = MistralDocumentClient(gateway, catalog)

    embedder: GatewayEmbedder | None = None
    chunk_store: DocChunkStore | None = None
    deployment = catalog.resolve_deployment(settings.memory_embedding_model)
    if deployment is None:
        # Local-only degraded mode; deployed configuration was checked above.
        logger.warning(
            "document ingest: embedding model %r has no deployment; chunks disabled",
            settings.memory_embedding_model,
        )
    else:
        embedder = GatewayEmbedder(gateway, deployment.deploymentName)
        chunk_store = _build_chunk_store(settings)

    return DocumentIngestor(
        library=library,
        blob_store=blob_store,
        settings=settings,
        usage=usage,
        cu_client=cu_client,
        mistral_client=mistral_client,
        embedder=embedder,
        chunk_store=chunk_store,
        entitlements=entitlements,
    )


def build_document_retrieval(
    settings: Settings,
    *,
    ingestor: DocumentIngestor | None,
) -> DocumentRetrievalService | None:
    """Construct the retrieval consumer that surfaces a user's
    *ready* library in chat.

    Returns ``None`` when document understanding is disabled (no ingestor was
    built) — the default-OFF, zero-regression posture: chat injects no library
    context and the ``fetch_document`` tool is never advertised.

    The service deliberately *reuses* the ingestor's backing IO (repository, blob
    store, chunk store, embedder) rather than constructing its own. For the
    in-memory stores used locally and in tests this is required for correctness
    (a document indexed by the producer must be visible to the consumer); for the
    Azure stores it keeps a single source of IO truth.
    """
    if ingestor is None:
        return None
    return DocumentRetrievalService(
        library=ingestor.library,
        blob_store=ingestor.blob,
        chunk_store=ingestor.chunks,
        embedder=ingestor.embedder,
        settings=settings,
    )
