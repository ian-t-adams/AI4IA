// Browser-side API client. All calls are same-origin to the Next.js proxy
// (src/app/api/[...path]/route.ts), which forwards to the backend API.
import type {
  ActivityStep,
  AgentSummary,
  ChatParams,
  ChatRequestRestrictions,
  DeletionPage,
  DeletionStatus,
  DocumentSummary,
  ImageEditRequest,
  ImageEditResponse,
  ImageGenerationPreferences,
  ImageOptionsResponse,
  CompareOptions,
  ComparisonRequest,
  GenerationRequest,
  InitializationPage,
  Message,
  MessageAttachment,
  ModelCatalog,
  PendingToolApprovalPrompt,
  RetrievedSource,
  Session,
  ToolApprovalDecision,
  ToolOverrides,
  UserAgent,
  UserAgentCreate,
  UserAgentUpdate,
  ToolCatalogItem,
  AttachmentCapabilities,
  VoiceTurnInput,
  Workflow,
  WorkflowCreate,
  WorkflowListResult,
  WorkflowRunAccepted,
  WorkflowRunOutcome,
  WorkflowRunResult,
  WorkflowRunRequest,
  WorkflowRunStatus,
  WorkflowUpdate,
} from "./types";
import type { VoiceLiveProviderCatalogResponse } from "./voiceLive";
import type {
  DocumentAnnotation,
  ForgetFromMemoryResult,
  LibraryAnalyzer,
  LibraryAnalysisDetails,
  LibraryDocument,
  MediaTimeline,
  SaveToMemoryResult,
  ShareState,
  ShareVisibility,
} from "./library";
import type {
  UserMcpServer,
  UserMcpServerCreate,
  UserMcpServerTest,
  UserMcpServerUpdate,
} from "./customTools";
import { apiFetch } from "./auth";
import type {
  AutomationConfig, AutomationReview, AutomationRun, AutomationStart,
  ScheduleWrite, WorkflowSchedule,
} from "./workflowAutomation";
import { validateAutomationMoney, validateWorkflowSpend } from "./workflowAutomation";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    // The API's stable error code (`migration_required`, …) when it sent one.
    readonly code: string | null = null,
  ) {
    super(`${status}: ${detail}`);
    this.name = "ApiError";
  }
}

export function apiErrorDetail(reason: unknown): string {
  return reason instanceof ApiError
    ? reason.detail
    : reason instanceof Error
      ? reason.message
      : "Something went wrong.";
}

// Builds the ApiError for a non-2xx response from the API's JSON error body
// (`detail`, `code`), keeping `fallback` as the detail when the body is empty,
// not JSON or has no detail.
async function apiErrorFrom(resp: Response, fallback: string): Promise<ApiError> {
  let detail = fallback;
  let code: string | null = null;
  try {
    const body = await resp.json();
    detail = body?.detail ?? detail;
    if (typeof body?.code === "string") code = body.code;
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(resp.status, String(detail), code);
}

async function jsonOrThrow<T>(resp: Response): Promise<T> {
  if (!resp.ok) throw await apiErrorFrom(resp, resp.statusText);
  return (await resp.json()) as T;
}

async function deleteOrThrow(
  path: string,
  label: string,
  action = "delete",
): Promise<void> {
  const resp = await apiFetch(path, { method: "DELETE" });
  if (!resp.ok) throw await apiErrorFrom(resp, `failed to ${action} ${label}`);
}

export async function listModels(): Promise<ModelCatalog> {
  return jsonOrThrow(await apiFetch("/api/models", { cache: "no-store" }));
}

export async function getVoiceLiveConfig(): Promise<VoiceLiveProviderCatalogResponse> {
  return jsonOrThrow(
    await apiFetch("/api/voice/live/config", {
      cache: "no-store",
    }),
  );
}

export async function getImageOptions(): Promise<ImageOptionsResponse> {
  return jsonOrThrow(
    await apiFetch("/api/images/options", { cache: "no-store" }),
  );
}

export async function getCompareOptions(): Promise<CompareOptions> {
  return jsonOrThrow(await apiFetch("/api/chat/compare/options", { cache: "no-store" }));
}

async function postTurn<T>(path: string, body: object): Promise<T> {
  return jsonOrThrow(await apiFetch(path, {
    method: "POST",
    redirect: "error",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }));
}

export function generateSessionImage(body: GenerationRequest & { sessionId: string; intentId: string }) {
  return postTurn<{ messages: Message[] }>("/api/images/session-generations", body);
}

export function compareModels(body: ComparisonRequest & { sessionId: string; intentId: string }) {
  return postTurn<{ comparisonId: string; messages: Message[] }>("/api/chat/compare", body);
}

export function selectComparison(sessionId: string, comparisonId: string, candidate: "A" | "B") {
  return postTurn<{ messages: Message[] }>(
    `/api/chat/compare/${encodeURIComponent(comparisonId)}/select`, { sessionId, candidate },
  );
}

export async function listAgents(): Promise<AgentSummary[]> {
  const data = await jsonOrThrow<{ agents: AgentSummary[] }>(
    await apiFetch("/api/agents", { cache: "no-store" }),
  );
  return data.agents;
}

// --- Studio: user-defined agents & workflows ---

export async function listMyAgents(): Promise<UserAgent[]> {
  const data = await jsonOrThrow<{ agents: UserAgent[] }>(
    await apiFetch("/api/agents/mine", { cache: "no-store" }),
  );
  return data.agents;
}

export async function createAgent(input: UserAgentCreate): Promise<UserAgent> {
  return jsonOrThrow(
    await apiFetch("/api/agents", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export async function updateAgent(
  name: string,
  patch: UserAgentUpdate,
): Promise<UserAgent> {
  return jsonOrThrow(
    await apiFetch(`/api/agents/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
}

export function deleteAgent(name: string): Promise<void> {
  return deleteOrThrow(`/api/agents/${encodeURIComponent(name)}`, "agent");
}

const AUTOMATION_PATH = "/api/workflows/automation";

export async function getWorkflowAutomationConfig(signal?: AbortSignal): Promise<AutomationConfig> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/config`, { cache: "no-store", signal }));
}

export async function listWorkflowApprovals(signal?: AbortSignal): Promise<{ runs: AutomationRun[] }> {
  const value = await jsonOrThrow<{ runs: AutomationRun[] }>(await apiFetch(`${AUTOMATION_PATH}/approvals`, { cache: "no-store", signal }));
  value.runs.forEach(validateAutomationMoney);
  return value;
}

export async function startResumableWorkflow(body: AutomationStart): Promise<AutomationRun> {
  return validateAutomationMoney(await jsonOrThrow<AutomationRun>(await apiFetch(`${AUTOMATION_PATH}/runs`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  })));
}

export async function getAutomationRun(runId: string, signal?: AbortSignal): Promise<AutomationRun> {
  return validateAutomationMoney(await jsonOrThrow<AutomationRun>(await apiFetch(`${AUTOMATION_PATH}/runs/${encodeURIComponent(runId)}`, {
    cache: "no-store", signal,
  })));
}

export async function cancelAutomationRun(runId: string): Promise<AutomationRun> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" }));
}

export async function recoverAutomationRun(runId: string): Promise<AutomationRun> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/runs/${encodeURIComponent(runId)}/recover-start`, { method: "POST" }));
}

export async function reviewWorkflowApproval(
  runId: string, draftId: string, refreshSpendQuote = false,
): Promise<AutomationReview> {
  const value = await jsonOrThrow<AutomationReview>(await apiFetch(
    `${AUTOMATION_PATH}/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(draftId)}/review`,
    {
      method: "POST", cache: "no-store",
      ...(refreshSpendQuote ? {
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ refreshSpendQuote: true }),
      } : {}),
    },
  ));
  if (value.spendEvidence !== undefined) validateWorkflowSpend(value.spendEvidence);
  return validateAutomationMoney(value);
}

export async function decideWorkflowApproval(
  runId: string, draftId: string, decision: "approve" | "deny",
  challenge?: Pick<AutomationReview, "requestId" | "grant">,
): Promise<AutomationRun> {
  return jsonOrThrow(await apiFetch(
    `${AUTOMATION_PATH}/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(draftId)}/decision`,
    {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, ...(decision === "approve" ? challenge : {}) }),
    },
  ));
}

export async function listWorkflowSchedules(signal?: AbortSignal): Promise<{ schedules: WorkflowSchedule[] }> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/schedules`, { cache: "no-store", signal }));
}

export async function saveWorkflowSchedule(body: ScheduleWrite, scheduleId?: string): Promise<WorkflowSchedule> {
  return jsonOrThrow(await apiFetch(
    `${AUTOMATION_PATH}/schedules${scheduleId ? `/${encodeURIComponent(scheduleId)}` : ""}`,
    { method: scheduleId ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
  ));
}

export async function disableWorkflowSchedule(id: string, revision: number): Promise<WorkflowSchedule> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/schedules/${encodeURIComponent(id)}/disable`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expectedRevision: revision }),
  }));
}

export async function recoverWorkflowSchedule(id: string): Promise<WorkflowSchedule> {
  return jsonOrThrow(await apiFetch(`${AUTOMATION_PATH}/schedules/${encodeURIComponent(id)}/recover-start`, { method: "POST" }));
}

export async function listWorkflows(): Promise<WorkflowListResult> {
  const data = await jsonOrThrow<{
    workflows: Workflow[];
    durableAvailable?: boolean;
    toolAutoApproveAvailable?: boolean;
  }>(await apiFetch("/api/workflows", { cache: "no-store" }));
  // Default false, not true: an older API that does not send the field cannot
  // honour a durable request either, and offering the control anyway would turn
  // a missing capability into a 422 in the user's face.
  return {
    workflows: data.workflows,
    durableAvailable: data.durableAvailable === true,
    toolAutoApproveAvailable: data.toolAutoApproveAvailable === true,
  };
}

export async function createWorkflow(input: WorkflowCreate): Promise<Workflow> {
  return jsonOrThrow(
    await apiFetch("/api/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export async function updateWorkflow(
  name: string,
  patch: WorkflowUpdate,
): Promise<Workflow> {
  return jsonOrThrow(
    await apiFetch(`/api/workflows/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
}

export function deleteWorkflow(name: string): Promise<void> {
  return deleteOrThrow(`/api/workflows/${encodeURIComponent(name)}`, "workflow");
}

export function newWorkflowRunIdempotencyKey(): string {
  return crypto.randomUUID();
}

// Runs a saved workflow against a chat session. The backend persists the user
// input + the pipeline's assistant result to the session like a normal turn.
//
// `durable` opts THIS run into orchestrated execution so it survives a replica
// restart, scale-in, or crash. It is a per-request opt-in rather than a mode the
// server flips, so the response shape only changes when the caller asked for it:
// a durable run answers 202 with a run id and no message, because the assistant
// turn genuinely does not exist yet. Asking for durability on a deployment that
// cannot provide it is a 422, never a silent downgrade.
const DURABLE_RECOVERY_MAX_RETRIES = 3;
const DURABLE_RECOVERY_MIN_DELAY_MS = 100;
const DURABLE_RECOVERY_MAX_DELAY_MS = 35_000;

function durableRetryDelayMs(resp: Response, run: WorkflowRunAccepted): number {
  const bodySeconds = Number(run.retryAfterSeconds);
  const headerSeconds = Number(resp.headers.get("Retry-After"));
  const leaseDelay =
    typeof run.leaseExpiresAt === "string"
      ? Date.parse(run.leaseExpiresAt) - Date.now()
      : Number.NaN;
  const requested = Number.isFinite(bodySeconds) && bodySeconds > 0
    ? bodySeconds * 1000
    : Number.isFinite(headerSeconds) && headerSeconds > 0
      ? headerSeconds * 1000
      : Number.isFinite(leaseDelay) && leaseDelay > 0
        ? leaseDelay
        : 1000;
  return Math.max(
    DURABLE_RECOVERY_MIN_DELAY_MS,
    Math.min(Math.ceil(requested), DURABLE_RECOVERY_MAX_DELAY_MS),
  );
}

function waitForDurableRetry(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) {
    return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  }
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      reject(signal?.reason ?? new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export async function runWorkflow(
  name: string,
  input: WorkflowRunRequest,
  signal?: AbortSignal,
): Promise<WorkflowRunOutcome> {
  // Capture the opt-in with the invocation key once, before any recovery retry.
  const body = JSON.stringify({ ...input, autoApproveTools: input.autoApproveTools === true });
  const request = () =>
    apiFetch(`/api/workflows/${encodeURIComponent(name)}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      signal,
    });
  const requestWithTransportRecovery = async () => {
    try {
      return await request();
    } catch (error) {
      if (signal?.aborted || !input.durable || !input.idempotencyKey) throw error;
      // Every durable transport failure is acceptance-ambiguous. Retrying once
      // is safe because this closure reuses the byte-identical body and key.
      return request();
    }
  };
  let resp = await requestWithTransportRecovery();
  for (let recovery = 0; resp.status === 202; recovery += 1) {
    const run = await jsonOrThrow<WorkflowRunAccepted>(resp);
    if (run.status !== "pending" && run.status !== "acceptance_unknown") {
      return { scheduled: true, run };
    }
    if (recovery >= DURABLE_RECOVERY_MAX_RETRIES) {
      throw new Error("Durable workflow scheduling recovery timed out.");
    }
    await waitForDurableRetry(durableRetryDelayMs(resp, run), signal);
    resp = await requestWithTransportRecovery();
  }
  return { scheduled: false, result: await jsonOrThrow<WorkflowRunResult>(resp) };
}

// Terminal orchestration states, upper-cased to match the durabletask runtime
// status names the API forwards verbatim. An UNRECOGNISED status is treated as
// still-running on purpose: the caller's poll is attempt-bounded, so an unknown
// state degrades to "took too long" rather than reporting a run finished when it
// has not.
const TERMINAL_RUN_STATUSES = new Set(["COMPLETED", "FAILED", "TERMINATED"]);

export function isTerminalRunStatus(status: string): boolean {
  return TERMINAL_RUN_STATUSES.has(status.trim().toUpperCase());
}

// Polls a durable run started with `durable: true`. Distinguishes "still running"
// from "finished and failed" without diffing the transcript.
export async function getWorkflowRun(runId: string, sessionId?: string): Promise<WorkflowRunStatus> {
  const query = sessionId ? `?${new URLSearchParams({ sessionId })}` : "";
  return jsonOrThrow(
    await apiFetch(`/api/workflows/runs/${encodeURIComponent(runId)}${query}`, {
      cache: "no-store",
    }),
  );
}

// Cancellation revokes the run's consent and stops future steps. It does not
// roll back already in-flight calls; keep reading their result/receipt response.
export async function cancelWorkflowRun(runId: string, sessionId: string): Promise<WorkflowRunStatus> {
  return jsonOrThrow(
    await apiFetch(`/api/workflows/runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sessionId }),
    }),
  );
}

// Direct runs have this handle before their response/run id is available.
// A 404 means cancellation is NOT confirmed; the caller may retry only while
// its matching start request is still pending.
export async function cancelWorkflowRunByKey(
  name: string,
  sessionId: string,
  idempotencyKey: string,
): Promise<WorkflowRunStatus> {
  return jsonOrThrow(
    await apiFetch(`/api/workflows/${encodeURIComponent(name)}/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sessionId, idempotencyKey }),
    }),
  );
}

// --- Custom tools: bring-your-own remote MCP servers ---
//
// All endpoints are flag-gated server-side: when custom tools are disabled the
// whole surface 404s, so these are only ever called from the (inert-when-off)
// custom-tools UI. They go through the same-origin Next proxy like every other call.

export async function listMcpServers(): Promise<UserMcpServer[]> {
  const data = await jsonOrThrow<{ servers: UserMcpServer[] }>(
    await apiFetch("/api/agents/mcp-servers", { cache: "no-store" }),
  );
  return data.servers;
}

// The curated **official** MCP servers (APIM-fronted, app-global). Read-only and
// always present: the endpoint returns an empty list when the plane is off, so
// the agent builder can call this unconditionally and simply render nothing.
export async function listOfficialMcpServers(): Promise<UserMcpServer[]> {
  const data = await jsonOrThrow<{ servers: UserMcpServer[] }>(
    await apiFetch("/api/agents/official-mcp-servers", { cache: "no-store" }),
  );
  return data.servers;
}

export async function createMcpServer(
  input: UserMcpServerCreate,
): Promise<UserMcpServer> {
  return jsonOrThrow(
    await apiFetch("/api/agents/mcp-servers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export async function updateMcpServer(
  name: string,
  patch: UserMcpServerUpdate,
): Promise<UserMcpServer> {
  return jsonOrThrow(
    await apiFetch(`/api/agents/mcp-servers/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
}

export function deleteMcpServer(name: string): Promise<void> {
  return deleteOrThrow(
    `/api/agents/mcp-servers/${encodeURIComponent(name)}`,
    "MCP server",
  );
}

// Re-connects to a saved server and refreshes its cached tools / lastError. An
// authed server may re-use its stored secret; pass one only to override it.
export async function testMcpServer(
  name: string,
  payload?: UserMcpServerTest,
): Promise<UserMcpServer> {
  return jsonOrThrow(
    await apiFetch(`/api/agents/mcp-servers/${encodeURIComponent(name)}/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload ?? {}),
    }),
  );
}

// Synthesizes speech (text-to-speech via gpt-4o-mini-tts). Returns the raw audio
// blob; callers wrap it in an object URL for playback.
//
// A 200 response is not necessarily playable audio: a misconfigured gateway/
// proxy hop, an auth interstitial, or a truncated stream can all return
// `resp.ok === true` with an HTML/JSON body or an empty payload. Left
// unchecked, that blob gets handed straight to an <audio> element, which fails
// with an opaque browser decode error surfaced to users as "Couldn't play the
// synthesized audio." with no way to tell a bad response from a real playback
// problem. Validating content-type + size here, before any object URL or
// <audio> element exists, gives an actionable, specific error instead.
export async function synthesizeSpeech(
  text: string,
  opts?: { model?: string; voice?: string; format?: string },
): Promise<Blob> {
  const resp = await apiFetch("/api/voice/speech", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input: text, ...opts }),
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = body?.detail ?? detail;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(`${resp.status}: ${detail}`);
  }
  const contentType = (resp.headers.get("content-type") ?? "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (!contentType.startsWith("audio/")) {
    throw new Error(
      contentType
        ? `Speech synthesis returned ${contentType} instead of audio. Try again.`
        : "Speech synthesis returned an unrecognized response. Try again.",
    );
  }
  const blob = await resp.blob();
  if (blob.size === 0) {
    throw new Error("Speech synthesis returned an empty audio clip. Try again.");
  }
  return blob;
}

async function fetchBlob(url: string, errorMsg: string): Promise<Blob> {
  const resp = await apiFetch(url, { cache: "no-store" });
  if (!resp.ok) throw new Error(`${resp.status}: ${errorMsg}`);
  return resp.blob();
}

// Fetches a tool-generated image's bytes from the authenticated serve endpoint.
// A raw <img src> would not carry the bearer token, so (like synthesizeSpeech) we
// fetch via apiFetch and hand back a Blob the caller wraps in an object URL.
export async function fetchImageArtifact(artifactId: string): Promise<Blob> {
  return fetchBlob(`/api/images/artifacts/${artifactId}`, "failed to load image");
}

// Preview of an owned, editable library image for the edit dialog. The server
// serves only the caller's own ready PNG/JPEG image documents, and only while
// image editing is available.
export async function fetchLibraryImageSource(documentId: string): Promise<Blob> {
  return fetchBlob(
    `/api/images/sources/library/${encodeURIComponent(documentId)}`,
    "failed to load image",
  );
}

// Edits an image the caller owns and returns the persisted user + assistant
// messages. Exactly one request: a lost response is never retried automatically,
// because the provider may already have produced (and billed) the edit.
export async function editImage(request: ImageEditRequest): Promise<ImageEditResponse> {
  return jsonOrThrow(
    await apiFetch("/api/images/edits", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }),
  );
}

// Fetches an over-cap process_document result's markdown text from the
// authenticated serve endpoint (mirrors fetchImageArtifact). Returns text rather
// than a Blob since the result is rendered inline as Markdown.
export async function fetchDocumentArtifact(artifactId: string): Promise<string> {
  const resp = await apiFetch(`/api/documents/artifacts/${artifactId}`, {
    cache: "no-store",
  });
  if (!resp.ok) {
    throw new Error(`${resp.status}: failed to load document`);
  }
  return await resp.text();
}

// Deep-link player: fetches the ORIGINAL audio/video bytes of a ready
// library document (owner + ready gated server-side). Fetched via apiFetch so the
// bearer token rides along — a raw <video src> URL could not carry it — then the
// caller wraps the Blob in an object URL, which also gives client-side seeking.
export async function fetchLibraryMedia(documentId: string): Promise<Blob> {
  return fetchBlob(`/api/library/documents/${documentId}/media`, "failed to load media");
}

// The scene/keyframe timeline for an audio/video document, used to draw
// clickable deep-link markers on the player. A missing analyzer sidecar degrades to
// an empty segments list server-side rather than erroring.
export async function fetchLibraryTimeline(
  documentId: string,
): Promise<MediaTimeline> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/timeline`, {
      cache: "no-store",
    }),
  );
}

export async function listSessions(): Promise<Session[]> {
  return jsonOrThrow(await apiFetch("/api/sessions", { cache: "no-store" }));
}

export async function createSession(
  input: {
    title?: string;
    model?: string | null;
    systemPrompt?: string | null;
    agentName?: string | null;
    toolOverrides?: ToolOverrides;
    toolsEnabled?: boolean;
    libraryDocumentIds?: string[] | null;
    imagePreferences?: ImageGenerationPreferences;
  },
  signal?: AbortSignal,
): Promise<Session> {
  return jsonOrThrow(
    await apiFetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
      signal,
    }),
  );
}

export async function updateSession(
  id: string,
  patch: {
    title?: string;
    model?: string | null;
    systemPrompt?: string | null;
    agentName?: string | null;
    toolOverrides?: ToolOverrides;
    toolsEnabled?: boolean;
    libraryDocumentIds?: string[] | null;
    imagePreferences?: ImageGenerationPreferences;
  },
): Promise<Session> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    }),
  );
}

// Dedicated consent mutation: generic PATCH must never write server-owned grants.
export async function setSessionToolConsent(
  sessionId: string,
  enabled: boolean,
): Promise<Session> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/tool-consent`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    }),
  );
}

export async function getToolCatalog(
  sessionId?: string | null,
  agentName?: string | null,
): Promise<{ tools: ToolCatalogItem[]; inheritedTools: string[]; readOnlyTools?: string[]; requiresTools?: boolean }> {
  const query = new URLSearchParams();
  if (sessionId) query.set("sessionId", sessionId);
  if (agentName) query.set("agentName", agentName);
  const suffix = query.size ? `?${query.toString()}` : "";
  return jsonOrThrow(
    await apiFetch(`/api/tools${suffix}`, { cache: "no-store" }),
  );
}

export async function getAttachmentCapabilities(): Promise<AttachmentCapabilities> {
  return jsonOrThrow(
    await apiFetch("/api/attachments/capabilities", { cache: "no-store" }),
  );
}

export async function associateLibraryDocument(
  sessionId: string,
  documentId: string,
): Promise<Session> {
  return jsonOrThrow(
    await apiFetch(
      `/api/sessions/${encodeURIComponent(sessionId)}/library-documents/${encodeURIComponent(documentId)}`,
      { method: "POST" },
    ),
  );
}

export async function disassociateLibraryDocument(
  sessionId: string,
  documentId: string,
): Promise<Session> {
  return jsonOrThrow(
    await apiFetch(
      `/api/sessions/${encodeURIComponent(sessionId)}/library-documents/${encodeURIComponent(documentId)}`,
      { method: "DELETE" },
    ),
  );
}

export async function deleteSession(id: string): Promise<DeletionStatus | undefined> {
  const response = await apiFetch(`/api/sessions/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (response.status === 204) return undefined;
  return jsonOrThrow<DeletionStatus>(response);
}

export async function listSessionDeletions(cursor?: string | null): Promise<DeletionPage> {
  const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
  return jsonOrThrow(
    await apiFetch(`/api/sessions/deletions${query}`, { cache: "no-store" }),
  );
}

function isInitializationPage(value: unknown): value is InitializationPage {
  return typeof value === "object" && value !== null
    && "observation" in value && value.observation === "not_completion_evidence"
    && "hasMore" in value && typeof value.hasMore === "boolean"
    && "nextCursor" in value && (value.nextCursor === null || typeof value.nextCursor === "string")
    && (!value.hasMore || (typeof value.nextCursor === "string" && value.nextCursor.length > 0))
    && "items" in value && Array.isArray(value.items) && value.items.length <= 50
    && value.items.every((item: unknown) => typeof item === "object" && item !== null
      && "sessionId" in item && typeof item.sessionId === "string" && item.sessionId.length > 0
      && "state" in item && item.state === "initializing"
      && "createdAt" in item && typeof item.createdAt === "string"
      && /^\d{4}-\d{2}-\d{2}T/.test(item.createdAt)
      && Number.isFinite(Date.parse(item.createdAt)));
}

export async function listSessionInitializations(cursor?: string | null): Promise<InitializationPage> {
  const query = cursor === undefined || cursor === null ? "" : `?${new URLSearchParams({ cursor })}`;
  const page = await jsonOrThrow<unknown>(
    await apiFetch(`/api/sessions/initializations${query}`, { cache: "no-store" }),
  );
  if (!isInitializationPage(page)) {
    throw new Error("The server returned a malformed incomplete-creation response.");
  }
  return page;
}

export async function getSessionDeletion(id: string): Promise<DeletionStatus> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${encodeURIComponent(id)}/deletion`, {
      cache: "no-store",
    }),
  );
}

export async function reconcileSessionDeletion(id: string): Promise<DeletionStatus> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${encodeURIComponent(id)}/deletion/reconcile`, {
      method: "POST",
    }),
  );
}

export async function listMessages(sessionId: string, signal?: AbortSignal): Promise<Message[]> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages?includeComparisons=true`, {
      cache: "no-store",
      ...(signal ? { signal } : {}),
    }),
  );
}

// Persists a finalized Voice Live exchange back into a session's transcript so
// text chat and live voice share one conversation. The per-cycle conversation id
// makes a retry idempotent. Returns the created (or previously created) messages.
export async function appendVoiceTurns(
  sessionId: string,
  conversationId: string,
  turns: VoiceTurnInput[],
): Promise<Message[]> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${sessionId}/voice-turns`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversationId, turns }),
    }),
  );
}

// --- Documents ---

// Uploads a file to a session. The browser sets the multipart boundary, so we
// never set Content-Type ourselves. The backend extracts plain text locally and
// returns a summary (no full text). Large/binary/empty files are rejected
// (4xx with a `detail` message surfaced by jsonOrThrow).
export async function uploadDocument(
  sessionId: string,
  file: File,
): Promise<DocumentSummary> {
  const form = new FormData();
  form.append("file", file, file.name);
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${sessionId}/documents`, {
      method: "POST",
      body: form,
    }),
  );
}

export async function listDocuments(
  sessionId: string,
): Promise<DocumentSummary[]> {
  return jsonOrThrow(
    await apiFetch(`/api/sessions/${sessionId}/documents`, { cache: "no-store" }),
  );
}

export function deleteDocument(
  sessionId: string,
  documentId: string,
): Promise<void> {
  return deleteOrThrow(
    `/api/sessions/${sessionId}/documents/${documentId}`,
    "document",
  );
}

// --- Document library: the user's cross-session library. These go
// through the same Next HTTP proxy as the rest of the API; they 404 when the
// feature is disabled (the UI is hidden in that case, so they are never called).

export async function listLibraryDocuments(): Promise<LibraryDocument[]> {
  return jsonOrThrow(
    await apiFetch("/api/library/documents", { cache: "no-store" }),
  );
}

// Resolve one document the signed-in user may read. Unlike the owned-library
// listing, this also resolves explicitly shared and tenant-public documents by id.
export async function getLibraryDocument(
  documentId: string,
): Promise<LibraryDocument> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}`, {
      cache: "no-store",
    }),
  );
}

export async function uploadLibraryDocument(
  file: File,
  analyzerId?: string | null,
): Promise<LibraryDocument> {
  const form = new FormData();
  form.append("file", file, file.name);
  if (analyzerId) form.append("analyzerId", analyzerId);
  return jsonOrThrow(
    await apiFetch("/api/library/documents", { method: "POST", body: form }),
  );
}

export function deleteLibraryDocument(documentId: string): Promise<void> {
  return deleteOrThrow(`/api/library/documents/${documentId}`, "document");
}

export async function listLibraryAnalyzers(): Promise<LibraryAnalyzer[]> {
  return jsonOrThrow(
    await apiFetch("/api/library/analyzers", { cache: "no-store" }),
  );
}

export async function getLibraryAnalysis(
  documentId: string,
): Promise<LibraryAnalysisDetails> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/analysis`, {
      cache: "no-store",
    }),
  );
}

// Explicitly promote a ready document's gist into the caller's
// durable memory so the assistant can recall it across sessions. 409 when the
// memory store is disabled, 409 when the document is not yet ready.
export async function saveLibraryDocumentToMemory(
  documentId: string,
): Promise<SaveToMemoryResult> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/memory`, {
      method: "POST",
    }),
  );
}

// The explicit undo of saveLibraryDocumentToMemory. Erases exactly
// the memories saved from this document, leaving chat-sourced and other
// documents' memories intact. 404 when the library is off, 409 when the memory
// store is disabled. Idempotent — forgetting a document with nothing saved
// returns { forgotten: 0 }.
export async function forgetLibraryDocumentFromMemory(
  documentId: string,
): Promise<ForgetFromMemoryResult> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/memory`, {
      method: "DELETE",
    }),
  );
}

// Owner-private annotations pinned to a library document. These notes
// are presentation-only metadata — they are deliberately never surfaced to the
// model's retrieval/prompt context, and every operation is owner-only.
export async function listLibraryAnnotations(
  documentId: string,
): Promise<DocumentAnnotation[]> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/annotations`, {
      cache: "no-store",
    }),
  );
}

export async function createLibraryAnnotation(
  documentId: string,
  body: string,
  anchor?: string,
): Promise<DocumentAnnotation> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/annotations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ body, anchor: anchor ?? "" }),
    }),
  );
}

export async function updateLibraryAnnotation(
  documentId: string,
  annotationId: string,
  changes: { body?: string; anchor?: string },
): Promise<DocumentAnnotation> {
  return jsonOrThrow(
    await apiFetch(
      `/api/library/documents/${documentId}/annotations/${annotationId}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes),
      },
    ),
  );
}

export function deleteLibraryAnnotation(
  documentId: string,
  annotationId: string,
): Promise<void> {
  return deleteOrThrow(
    `/api/library/documents/${documentId}/annotations/${annotationId}`,
    "annotation",
  );
}

// --- Document-level sharing. Grants are keyed on grantee EMAIL; the
// owner-only endpoints below set/read/revoke who a document is shared with. A
// non-owner gets a generic 404 from the API (never leaks existence). Annotations
// and saved memories deliberately do NOT travel with a shared document.

// Documents explicitly shared *with* the caller (by their email). Tenant-public
// documents are openable by id but intentionally not listed here.
export async function listSharedWithMe(): Promise<LibraryDocument[]> {
  return jsonOrThrow(
    await apiFetch("/api/library/shared", { cache: "no-store" }),
  );
}

// Read a document's sharing posture (owner-only). 404 if not owned.
export async function getDocumentShares(
  documentId: string,
): Promise<ShareState> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/shares`, {
      cache: "no-store",
    }),
  );
}

// Replace a document's sharing posture (owner-only). grantees only take effect
// for visibility === "shared"; they are normalized/validated/de-duped/capped
// server-side (422 on a malformed email or over the cap). 404 if not owned.
export async function setDocumentShares(
  documentId: string,
  visibility: ShareVisibility,
  grantees: string[],
): Promise<ShareState> {
  return jsonOrThrow(
    await apiFetch(`/api/library/documents/${documentId}/shares`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visibility, grantees }),
    }),
  );
}

export interface StreamHandlers {
  onDelta: (text: string) => void;
  onDone: () => void;
  onError: (
    message: string,
    info: {
      accepted: boolean;
      persistenceFailed: boolean;
      definitePreAcceptance?: boolean;
    },
  ) => void;
  onMetadata: (metadata: {
    userMessageId: string | null;
    assistantMessageId: string;
    content?: string;
    // The turn's span registry (audit P1-14), when retrieval ran. Absent on an
    // unattested turn, which is deliberately different from an empty array.
    sources?: RetrievedSource[] | null;
  }) => void;
  // Called for each live activity event during an agentic (tool-using) turn, so
  // the UI can show "Searching the web..." while it runs. Ignored by callers that
  // don't render activity.
  onStep?: (step: ActivityStep) => void;
  onMediaAttachment?: (attachment: MessageAttachment) => void;
  // Called when the server held one or more tool calls pending a per-invocation
  // human approval. Each prompt carries its one-time grant, delivered here and
  // nowhere else — it is not on the persisted message. Ignored by callers that
  // don't render approvals, which simply means those calls stay unexecuted.
  onApprovals?: (prompts: PendingToolApprovalPrompt[]) => void;
  // Called when the caller aborts the stream (e.g. Stop button). Lets the UI
  // reconcile with the server, which persists a `cancelled` assistant message.
  onAbort?: (info?: {
    accepted: boolean;
    persistenceFailed: boolean;
    definitePreAcceptance?: boolean;
  }) => void;
}

export async function reviewToolApproval(sessionId: string, prompt: PendingToolApprovalPrompt): Promise<PendingToolApprovalPrompt> {
  return jsonOrThrow(await apiFetch("/api/chat/continue", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessionId, messageId: prompt.messageId, requestId: prompt.id, action: "review" }),
  }));
}

export async function denyToolApproval(sessionId: string, prompt: PendingToolApprovalPrompt): Promise<{ message: Message }> {
  return jsonOrThrow(await apiFetch("/api/chat/continue", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessionId, messageId: prompt.messageId, requestId: prompt.id, action: "deny" }),
  }));
}

// The API's error body is JSON (`detail`, `code`, `correlation_id`); report its
// detail as jsonOrThrow does, and any other body (plain text, HTML) as sent.
function streamErrorDetail(body: string): string {
  try {
    const detail: unknown = JSON.parse(body)?.detail;
    if (typeof detail === "string") return detail;
  } catch {
    /* non-JSON error body */
  }
  return body;
}

// Streams a chat completion. Returns an abort function the caller can invoke
// to cancel the in-flight request (the backend persists a cancelled status).
export function streamChat(
  input: ChatRequestRestrictions & {
    sessionId: string;
    content: string;
    model?: string | null;
    region?: string | null;
    dataZone?: string | null;
    params?: ChatParams;
    // Per-invocation tool approvals redeemed on this turn. Opaque to the client:
    // the server re-derives what each one authorizes from its own record.
    approvals?: ToolApprovalDecision[];
    continuation?: { messageId: string; requestId: string; grant: string };
  },
  handlers: StreamHandlers,
  options: { rejectRedirects?: boolean } = {},
): () => void {
  const controller = new AbortController();

  (async () => {
    let sawDone = false;
    let sawMetadata = false;
    try {
      const resp = await apiFetch(input.continuation ? "/api/chat/continue" : "/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input.continuation ? {
          sessionId: input.sessionId, ...input.continuation, action: "approve",
        } : { ...input, stream: true }),
        signal: controller.signal,
        ...(options.rejectRedirects ? { redirect: "error" as const } : {}),
      });
      if (!resp.ok || !resp.body) {
        const body = await resp.text().catch(() => resp.statusText);
        handlers.onError(`${resp.status}: ${streamErrorDetail(body)}`, {
          accepted: false,
          persistenceFailed: false,
          definitePreAcceptance: resp.status >= 400 && resp.status < 500,
        });
        return;
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      const nextEvent = (): string | null => {
        const boundary = buffer.match(/(?:(?:\r\n)|\r(?!\n)|(?<!\r)\n){2}/);
        if (!boundary || boundary.index === undefined) return null;
        const event = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        return event;
      };
      while (true) {
        const { done, value } = await reader.read();
        buffer += done
          ? decoder.decode()
          : decoder.decode(value, { stream: true });
        let event: string | null;
        while ((event = nextEvent()) !== null) {
          const dataLines = event
            .split(/\r\n|\r|\n/)
            .filter((line) => line === "data" || line.startsWith("data:"))
            .map((line) =>
              line === "data" ? "" : line.slice("data:".length).replace(/^ /, ""),
            );
          if (dataLines.length === 0) continue;
          const payload = dataLines.join("\n").trim();
          if (payload === "[DONE]") {
            if (!sawMetadata) {
              handlers.onError("Stream completed without message metadata.", {
                accepted: false,
                persistenceFailed: false,
                definitePreAcceptance: false,
              });
              return;
            }
            sawDone = true;
            handlers.onDone();
            return;
          }
          try {
            const obj = JSON.parse(payload);
            if (obj.metadata) {
              const userMessageId = obj.metadata.userMessageId;
              const assistantMessageId = obj.metadata.assistantMessageId;
              if (
                (typeof userMessageId !== "string" && userMessageId !== null) ||
                typeof assistantMessageId !== "string"
              ) {
                handlers.onError("Stream returned invalid message metadata.", {
                  accepted: false,
                  persistenceFailed: false,
                  definitePreAcceptance: false,
                });
                return;
              }
              sawMetadata = true;
              // The registry is server-minted and rides frame 0. Shape-check it
              // the same way the ids are checked, and drop a malformed payload
              // rather than half-adopting it: a partial registry would report
              // honest citations as fabricated.
              const rawSources = obj.metadata.sources;
              const sources: RetrievedSource[] | null = Array.isArray(rawSources)
                ? rawSources.every(
                    (s: unknown) =>
                      typeof s === "object" &&
                      s !== null &&
                      typeof (s as RetrievedSource).spanId === "string" &&
                      typeof (s as RetrievedSource).documentId === "string" &&
                      typeof (s as RetrievedSource).filename === "string",
                  )
                  ? (rawSources as RetrievedSource[])
                  : null
                : null;
              handlers.onMetadata({
                userMessageId,
                assistantMessageId,
                sources,
                ...(typeof obj.metadata.content === "string" ? { content: obj.metadata.content } : {}),
              });
              continue;
            }
            if (obj.error) {
              handlers.onError(String(obj.error), {
                accepted: sawMetadata,
                persistenceFailed: obj.persistenceFailed === true,
                definitePreAcceptance: false,
              });
              return;
            }
            if (obj.step) {
              handlers.onStep?.(obj.step as ActivityStep);
              continue;
            }
            if (obj.mediaAttachment) {
              const item = obj.mediaAttachment;
              if (sawMetadata && typeof item.id === "string" && item.id &&
                (item.kind === "image" || (item.kind === "video_draft" && item.videoDraft?.settings &&
                  typeof item.videoDraft.prompt === "string"))) {
                handlers.onMediaAttachment?.(item);
              }
              continue;
            }
            if (Array.isArray(obj.approvals)) {
              handlers.onApprovals?.(
                obj.approvals as PendingToolApprovalPrompt[],
              );
              continue;
            }
            const delta: string =
              obj?.choices?.[0]?.delta?.content ?? "";
            if (delta) handlers.onDelta(delta);
          } catch {
            /* skip non-JSON keepalive lines */
          }
        }
        if (done) break;
      }
      // Reached EOF without a terminating [DONE]: treat as a truncated stream
      // rather than a clean completion so the UI can surface/reconcile it.
      if (sawDone) handlers.onDone();
      else {
        handlers.onError("Stream ended unexpectedly.", {
          accepted: sawMetadata,
          persistenceFailed: false,
          definitePreAcceptance: false,
        });
      }
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        handlers.onAbort?.({
          accepted: sawMetadata,
          persistenceFailed: false,
          definitePreAcceptance: false,
        });
        return;
      }
      handlers.onError((err as Error).message, {
        accepted: sawMetadata,
        persistenceFailed: false,
        definitePreAcceptance: false,
      });
    }
  })();

  return () => controller.abort();
}
