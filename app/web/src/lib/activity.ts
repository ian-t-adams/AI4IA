import { apiFetch } from "./auth";
import { apiErrorDetail, ApiError } from "./api";

export interface TraceSpan {
  spanId: string | null;
  parentSpanId: string | null;
  name: string | null;
  kind: "model" | "tool" | "mcp" | "gateway" | "decision" | "other" | null;
  operation: string | null;
  model: string | null;
  startedAt: string | null;
  durationMs: number | null;
  status: string | null;
  httpStatus: number | null;
  gwError: string | null;
  gateway: {
    xGwRequestId: string | null; apimRequestId: string | null;
    xGwPartition: string | null; xGwModel: string | null;
    xGwOperation: string | null; xGwBackend: string | null;
    xGwRegion: string | null; xGwAttempts: number | null; xGwOperationId: string | null;
    xGwSubscription?: string | null;
  } | null;
  usage: {
    inputTokens: number | null; outputTokens: number | null;
    cachedTokens: number | null; reasoningTokens: number | null;
    cacheWriteTokens?: number | null;
  } | null;
  decisions: { type: string | null; outcome: string | null }[] | null;
  toolKinds?: string[] | null;
  cost?: {
    microUsd: number | null; status: "priced" | "unpriced" | "unknown" | null; reason: string | null;
    pricingId: string | null; source: "gateway" | "gateway_rate_card" | "app_estimate" | "unknown" | null;
  } | null;
  serviceTier?: string | null;
  responseId?: string | null;
  bytesIn?: number | null;
  bytesOut?: number | null;
  promptCache?: { set: boolean | null; mode: string | null; ttl: string | null } | null;
  timing?: {
    apimMs: number | null; upstreamMs: number | null; s7pTotalMs: number | null;
    s7pQueueMs: number | null; s7pProcessMs: number | null; upstreamIncomplete: boolean | null;
  } | null;
  errorLayer?: string | null;
}

export interface ActivityAction {
  id: string;
  createdAt: string;
  surface: string;
  model: string | null;
  operation: string | null;
  status: string | null;
  durationMs: number | null;
  traceSummary: {
    schema: "gwtrace.summary/v1" | "ai4ia.traceSummary/v1";
    traceId: string;
    rootSpanName: string | null;
    surface?: string | null;
    job?: string | null;
    runId?: string | null;
    startedAt: string | null;
    durationMs: number | null;
    outcome: string | null;
    spans: TraceSpan[];
    spansTruncated: boolean;
  } | null;
  ledger: {
    source: "usage ledger"; records: number; truncated: boolean;
    inputTokens: number | null; outputTokens: number | null; totalTokens: number | null;
    usageComplete: boolean | null; costMicroUsd: number | null; currency: string;
  };
}

export interface ActivityPage {
  items: ActivityAction[];
  nextCursor: string | null;
  retainedSince: string;
  through: string;
}

async function activityJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await apiFetch(path, { signal, cache: "no-store" });
  if (!response.ok) {
    throw new ApiError(response.status, response.status === 404
      ? "Activity is unavailable or this action is no longer retained."
      : `Activity could not be loaded (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export const activityError = (reason: unknown): string => apiErrorDetail(reason);
export const listActivity = (cursor?: string | null, signal?: AbortSignal) =>
  activityJson<ActivityPage>(`/api/activity${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`, signal);
export const getActivity = (id: string, signal?: AbortSignal) =>
  activityJson<ActivityAction>(`/api/activity/${encodeURIComponent(id)}`, signal);

export const knownValue = (value: string | number | null | undefined): string => value == null ? "Unknown" : String(value);
export const durationLabel = (value: number | null | undefined): string => value == null ? "Unknown" : `${value.toLocaleString()} ms`;
export const ledgerCostLabel = (micro: number | null | undefined): string => micro == null
  ? "Unknown" : `$${(micro / 1_000_000).toFixed(6)}`;
