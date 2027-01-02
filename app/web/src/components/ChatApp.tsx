"use client";

// Main chat application shell. Orchestrates session lifecycle, message streaming,
// model selection and chat parameters, and the voice / library / custom-tools /
// media surfaces. Feature panels are hidden here when their env flag is off, but
// enforcement is server-side — the API is the authority (see app/api).

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import * as api from "@/lib/api";
import { supportsAvatarVideo } from "@/lib/avatarVideo";
import type { PhotoAvatar } from "@/lib/photoAvatars";
import { inspectedSessionConsent, unverifiedSessionConsent, type SessionConsentView, type ToolConsentInspection } from "@/lib/toolConsent";
import type {
  ActivityStep,
  AgentSummary,
  AttachmentCapabilities,
  ChatRequestRestrictions,
  ConversationDraftDefaults,
  DeletionStatus,
  DocumentSummary,
  ImageEditSource,
  ImageOptionsResponse,
  Message,
  MessageAttachment,
  ModelEntry,
  PendingToolApprovalPrompt,
  RetrievedSource,
  Session,
  ToolApprovalDecision,
  VoiceTurnInput,
} from "@/lib/types";
import {
  keepMonotonicLibraryDocument,
  type LibraryDocument,
} from "@/lib/library";
import { Sidebar } from "./Sidebar";
import { ConversationDeletionNotice, ConversationDeletionPanel } from "./ConversationDeletionPanel";
import {
  CLEANUP_PASSES,
  CLEANUP_UNCONFIRMED,
  acceptedNoticePhase,
  cleanupProblem,
  deletionFeedbackFor,
  isDeletionStatusFor,
  shouldContinueCleanup,
  type DeletionFeedback,
  type DeletionNoticePhase,
} from "@/lib/conversationDeletion";
import { useCurrentOwner, type CurrentOwner } from "./MemoryPreferenceProvider";
import { ConversationInspector } from "./ConversationInspector";
import { SettingsPage } from "./SettingsPanel";
import { StudioPanel } from "./StudioPanel";
import { DecisionPlayground } from "./DecisionPlayground";
import { useDecisionsAvailable } from "./useDecisionsAvailable";
import {
  DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
  DEFAULT_SPEECH_MODEL_ID,
  realtimeModels,
  resolveAuthorizedVoiceProviders,
  type VoiceLiveProviderCatalogResponse,
} from "@/lib/voiceLive";
import {
  DEFAULT_VOICE_PREFERENCES,
  resolveEffectiveAgent,
  normalizeVoicePreferences,
  sanitizeVoicePreferencesForProviders,
  usePersistedVoicePreferences,
  type VoicePreferences,
} from "@/lib/voicePreferences";
import { LibraryPanel } from "./LibraryPanel";
import { ImageEditDialog } from "./ImageEditDialog";
import { PhotoAvatarsPanel } from "./PhotoAvatarsPanel";
import { PhotoAvatarVoiceCard } from "./PhotoAvatarVoiceCard";
import { usePhotoAvatarsEnabled } from "./usePhotoAvatarsEnabled";
import { useLiveAvatarChoices } from "./useLiveAvatarChoices";
import { LiveAvatarStage, type StageFit } from "./LiveAvatarStage";
import { MediaPlayer } from "./MediaPlayer";
import { MessageList, type DisplayMessage, type EmptyAction } from "./MessageList";
import type { CitationTarget } from "./Markdown";
import { Composer, type UploadItem } from "./Composer";
import { UnifiedComposer } from "./UnifiedComposer";
import { voiceChoices } from "./ModelFinder";
import { useComposerDraft } from "./useComposerDraft";
import { LinkedVideo, useVideoCatalog, VideoDraftCard } from "./VideoPrompt";
import { useComposerRun } from "./useComposerRun";
import { runClock, type RunClock } from "./RunSummary";
import { directModels, replayableMessages } from "@/lib/composer";
import { SessionToolConsentBanner, ToolConsentDetails } from "./ToolConsentControls";
import { ToolApprovalPanel } from "./ToolApprovalPanel";
import {
  InlineVoiceLiveStatus,
  mergeDisplayMessages,
  useInlineVoiceLive,
  voiceMessagesForSession,
} from "./InlineVoiceLive";
import { useVoiceLiveConfig } from "./VoiceLiveProvider";
import { useLibraryConfig } from "./LibraryProvider";
import { useCustomToolsConfig } from "./CustomToolsProvider";
import {
  isCurrentSessionGeneration,
  reconcileMessages,
  RECONCILIATION_DELAYS_MS,
  replaceTemporaryMessageId,
  terminalMessage,
  UNKNOWN_STREAM_OUTCOME,
} from "@/lib/sessionMutation";
import { performBoundUpload } from "@/lib/uploadSession";
import { reloadPage, useStaleWebBuild } from "@/lib/webBuild";
import { classifyPilotInput } from "@/lib/chatPilotInput";
import { ChatHeader } from "./ChatHeader";
import { StaleBuildBanner } from "./StaleBuildBanner";
import { WorkspacePage } from "./WorkspacePage";
import { ActivityPage } from "./ActivityPage";
import { useWorkspacePanels } from "./useWorkspacePanels";
import { VIEW_TITLES, type WorkspaceView } from "@/lib/workspaceView";

// Bounds how long ANY caller of ensureSession -- not just whichever one
// started the request -- will wait on a single pending session creation
// before giving up and evicting the shared cache entry. Without this, a
// hung createSession() network call (dropped connection, backend stall)
// left the entry cached forever: a later Retry (after voice's own
// PERSIST_TIMEOUT_MS fired) or a plain text send would join the exact same
// doomed promise and hang right along with it, with no way out short of a
// page reload. 20s matches voice's PERSIST_TIMEOUT_MS (InlineVoiceLive.tsx)
// so the two settle around the same time for voice's own call; send/upload
// have no timeout of their own today and rely entirely on this bound.
const SESSION_CREATION_TIMEOUT_MS = 20_000;
const NO_AGENTS: AgentSummary[] = [];

// A single in-flight (or just-settled but not yet evicted) lazy session
// creation, shared across every ensureSession() caller whose current
// generation + settings produce the identical intentKey. See the extensive
// rationale comments on creatingRef/ensureSession/abandonPendingSessionCreation
// in ChatApp for how each field is used.
type SessionCreationEntry = {
  intentKey: string;
  promise: Promise<string>;
  startedAt: number;
  sequence: number;
  controller: AbortController;
  mismatchClaimed: boolean;
  consumerClaimed: boolean;
  waiters: Set<symbol>;
};

// Rejects once `deadline` (a Date.now()-style absolute timestamp) has
// passed; never resolves. Racing this against a pending creation bounds how
// long a caller waits without affecting the underlying request itself --
// that keeps running in the background exactly as it does today unless
// abandonPendingSessionCreation() also aborts it. Deadline-based (rather
// than a fixed delay from "now") so a caller that joins an already-pending
// creation partway through still only waits out the REMAINDER of the
// original budget, not a fresh full timeout.
//
// Its own setTimeout is never cleared, so on the far more common path --
// entry.promise wins the race because creation succeeds well within the
// budget -- this promise is left pending and rejects on its own, unread,
// once the original deadline arrives. A bare `.catch(() => {})` here (on a
// throwaway derived promise, not the one actually returned/raced) keeps
// that inevitable, ignorable rejection from ever surfacing as an "Uncaught
// (in promise)" console warning; Promise.race still independently attaches
// its own handler to the very same returned promise, so the real caller
// racing against it is completely unaffected and still observes the
// rejection when this side of the race genuinely wins.
function sessionCreationDeadline(deadline: number): Promise<never> {
  const timeout = new Promise<never>((_, reject) => {
    const delay = Math.max(0, deadline - Date.now());
    setTimeout(() => {
      reject(
        new Error(
          "Creating the conversation is taking too long. Please try again.",
        ),
      );
    }, delay);
  });
  timeout.catch(() => {});
  return timeout;
}

function pickDefaultModel(models: ModelEntry[]): string | null {
  // Never default to a capability model: prefer a plain "chat" model, then any
  // conversational model, and only then give up.
  const conversational = conversationalModels(models);
  return (
    conversational.find((m) => m.category === "chat")?.id ??
    conversational[0]?.id ??
    null
  );
}

function conversationalModels(models: ModelEntry[]): ModelEntry[] {
  return models.filter((model) => model.conversational);
}

function providerModelRegion(models: ModelEntry[], modelId: string | null): string | null {
  if (!modelId) return null;
  const model = models.find((entry) => entry.id === modelId);
  return model?.options[0]?.region ?? null;
}

// MediaSource support never changes during a page's life; the store only keeps
// server rendering (no window) and hydration in agreement.
function subscribeAvatarVideoSupport(): () => void {
  return () => {};
}

// While a live voice call is connected, leaving the conversation would cut it
// off mid-reply, so navigation waits for the user to end it.
const LIVE_SESSION_LOCK_REASON =
  "End the live voice session before switching conversations. Its transcript is saved to this conversation when it ends.";

// Voice behavior lives in client code, so a tab running an older build than the
// one deployed asks for a reload before it starts a new live session.
const STALE_BUILD_VOICE_REASON =
  "A new version of AI4IA is available. Reload the page before starting a voice session.";

export function ChatApp({
  chatPilotCompatibilityEnabled = false,
  activityEnabled = false,
}: {
  chatPilotCompatibilityEnabled?: boolean;
  activityEnabled?: boolean;
}) {
  const owner = useCurrentOwner();
  const deletionOwnerRef = useRef(owner);
  const removedSessionIdsRef = useRef(new Set<string>());
  const filterRemovedSessions = useCallback(
    (items: Session[]) => items.filter((item) => !removedSessionIdsRef.current.has(item.id)),
    [],
  );
  const [deletionView, setDeletionView] = useState<{
    owner: CurrentOwner; sessionId: string | null;
  } | null>(null);
  const [deletionNotice, setDeletionNotice] = useState<{
    owner: CurrentOwner; sessionId: string; phase: DeletionNoticePhase;
    status?: DeletionStatus; problem?: string;
  } | null>(null);
  const updateDeletionNotice = useCallback(
    (forOwner: CurrentOwner, id: string, phase: DeletionNoticePhase, status?: DeletionStatus, problem?: string) => {
      // Only the notice about this conversation changes; a newer deletion's
      // notice is never overwritten by an older one's cleanup.
      setDeletionNotice((current) => current?.owner === forOwner && current.sessionId === id
        ? { owner: forOwner, sessionId: id, phase, status, problem }
        : current);
    },
    [],
  );
  const [deleting, setDeleting] = useState<{
    owner: CurrentOwner; ids: ReadonlySet<string>;
  } | null>(null);
  // Why a deletion didn't complete, kept on its row until it's resolved.
  const [deletionFeedback, setDeletionFeedback] = useState<{
    owner: CurrentOwner; byId: ReadonlyMap<string, DeletionFeedback>;
  } | null>(null);
  const updateDeletionFeedback = useCallback(
    (forOwner: CurrentOwner, id: string, next: (current?: DeletionFeedback) => DeletionFeedback | null) => {
      setDeletionFeedback((current) => {
        const byId = new Map(current?.owner === forOwner ? current.byId : []);
        const value = next(byId.get(id));
        if (value) byId.set(id, value);
        else byId.delete(id);
        return { owner: forOwner, byId };
      });
    },
    [],
  );
  const deletionRequestsRef = useRef(new Map<string, symbol>());
  const cleanupRunsRef = useRef(new Map<string, symbol>());
  const deletionNoticeRequestRef = useRef<symbol | null>(null);
  const deletionPanelOpen = deletionView?.owner === owner;
  useLayoutEffect(() => {
    deletionOwnerRef.current = owner;
    removedSessionIdsRef.current.clear();
    const requests = deletionRequestsRef.current;
    const cleanups = cleanupRunsRef.current;
    return () => { requests.clear(); cleanups.clear(); };
  }, [owner]);
  const voiceLiveConfig = useVoiceLiveConfig();
  const libraryConfig = useLibraryConfig();
  const customToolsConfig = useCustomToolsConfig();
  const customToolsEnabled = customToolsConfig.enabled;
  const {
    preferences: savedVoicePrefs,
    hasStoredPreferences: hasSavedVoicePrefs,
    updatePreferences: saveVoicePrefs,
  } = usePersistedVoicePreferences();
  const {
    view,
    mediaId,
    videoTaskRequest,
    navigate,
    phone,
    compact,
    sidebarMode,
    sidebarDrawerOpen,
    inspectorDrawerOpen,
    inspectorOpen,
    toggleLeftPanel,
    toggleRightPanel,
    openInspector,
  } = useWorkspacePanels({ chatOnly: chatPilotCompatibilityEnabled });
  const openAvatarsPage = useCallback(() => navigate("avatars"), [navigate]);
  const openLibraryPage = useCallback(() => navigate("library"), [navigate]);
  // The document library. When on, the Composer paperclip routes
  // uploads through the per-user library CU-ingest pipeline instead of the
  // session-scoped local-extract path, so the doc is parsed, surfaced to the
  // agent (retrieval tiers + fetch_document) and runnable via run_code.
  const libraryEnabled = libraryConfig.enabled;
  // Photo avatars follow the server's own /config (default off, and only for
  // the current owner). Visibility only: the API enforces the gate itself.
  const photoAvatarsEnabled = usePhotoAvatarsEnabled(
    chatPilotCompatibilityEnabled ? null : owner.key,
  );
  const decisionsAvailability = useDecisionsAvailable(
    chatPilotCompatibilityEnabled ? null : owner.key,
  );
  // Closing the gallery refreshes the avatars live voice may offer.
  const [liveAvatarRefresh, setLiveAvatarRefresh] = useState(0);
  const [liveAvatarFocusRequest, setLiveAvatarFocusRequest] = useState(0);
  const closePhotoAvatarGallery = useCallback(() => navigate("chat"), [navigate]);
  const previousViewRef = useRef<WorkspaceView>(view);
  useEffect(() => {
    if (previousViewRef.current === "avatars" && view !== "avatars") {
      setLiveAvatarRefresh((count) => count + 1);
    }
    previousViewRef.current = view;
  }, [view]);
  const [models, setModels] = useState<ModelEntry[]>([]);
  const [agentCatalog, setAgentCatalog] = useState<{ owner: CurrentOwner; list: AgentSummary[] } | null>(null);
  const agents = useMemo(
    () => (agentCatalog?.owner === owner ? agentCatalog.list : NO_AGENTS),
    [agentCatalog, owner],
  );
  const [sessions, setSessions] = useState<Session[]>([]);
  const [toolConsentInspection, setToolConsentInspection] = useState<{
    sessionId: string;
    view: SessionConsentView;
  } | null>(null);
  const consentInspectionRequestRef = useRef<symbol | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  // The account the open conversation was opened under. Try it in chat must not
  // pair one account's agent with another account's conversation.
  const [activeOwnerKey, setActiveOwnerKey] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [clocks, setClocks] = useState(new Map<string, RunClock>());
  const recordResultClocks = useCallback((created: Message[], start: number) => {
    const results = created.filter((m) => m.role === "assistant").map((m) => [m.id, runClock(start)] as const);
    setClocks((previous) => new Map([...previous, ...results]));
  }, []);
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  // Library docs attached via the paperclip this view (only used when
  // libraryEnabled). Transient: cleared on new chat / session switch, but the
  // doc itself persists in the user's library and stays available to the agent.
  const [libraryDocs, setLibraryDocs] = useState<LibraryDocument[]>([]);
  const [uploading, setUploading] = useState(false);
  const [attachmentCapabilities, setAttachmentCapabilities] =
    useState<AttachmentCapabilities | null>(null);
  const [attachmentCapabilitiesError, setAttachmentCapabilitiesError] =
    useState<string | null>(null);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const uploadTargetsRef = useRef(
    new Map<
      string,
      {
        file: File;
        sessionId: string | null;
        selectionGeneration: number;
      }
    >(),
  );
  const uploadChainRef = useRef<Promise<void>>(Promise.resolve());
  const activeUploadCountRef = useRef(0);
  const [inspectorVersion, setInspectorVersion] = useState(0);
  const [memoryTarget, setMemoryTarget] = useState<{
    sessionId: string | null; memoryId: string | null; request: number;
  } | null>(null);

  const { draft, update: updateDraft, activate: activateDraft, discard: discardDraft, hasDrafts } =
    useComposerDraft(activeOwnerKey ?? owner.key, activeId);
  const [sessionModel, setSelectedModel] = useState<string | null>(null);
  const selectedModel = draft.textModel ?? sessionModel;
  const params = draft.params;
  const voicePrefs = draft.voice ?? savedVoicePrefs;
  const updateVoicePrefs = useCallback((next: VoicePreferences) => {
    updateDraft({ voice: next });
    saveVoicePrefs(next);
  }, [saveVoicePrefs, updateDraft]);
  const [sessionPrompt, setSystemPrompt] = useState("");
  const systemPrompt = activeId ? sessionPrompt : draft.instructions ?? "";
  const emptyDraftDefaults = useMemo<ConversationDraftDefaults>(() => ({
    agentName: null,
    toolOverrides: { added: [], removed: [] },
    libraryDocumentIds: [],
    ...(chatPilotCompatibilityEnabled ? { toolsEnabled: false } : {}),
  }), [chatPilotCompatibilityEnabled]);
  const [draftState, setDraftState] = useState({ owner, defaults: emptyDraftDefaults });
  const draftDefaults = draftState.owner === owner ? draftState.defaults : emptyDraftDefaults;
  const setDraftDefaults = useCallback((defaults: ConversationDraftDefaults) => {
    setDraftState({ owner, defaults });
  }, [owner]);
  const [composerPrefill, setComposerPrefill] = useState<{
    id: number;
    text: string;
  } | null>(null);
  const [settingsPending, setSettingsPending] = useState(false);
  const settingsPendingRef = useRef(false);
  const onSettingsPendingChange = useCallback((pending: boolean) => {
    settingsPendingRef.current = pending;
    setSettingsPending(pending);
  }, []);
  const [voiceProviderConfig, setVoiceProviderConfig] =
    useState<VoiceLiveProviderCatalogResponse | null>(null);

  const [streaming, setStreaming] = useState(false);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [streamMaterialized, setStreamMaterialized] = useState(false);
  const [streamingStartedAt, setStreamingStartedAt] = useState<string | null>(
    null,
  );
  // Live agent activity for the in-flight turn (tool steps streamed as they run).
  const [liveSteps, setLiveSteps] = useState<ActivityStep[]>([]);
  const [liveMedia, setLiveMedia] = useState<MessageAttachment[]>([]);
  // The in-flight turn's span registry, delivered on the first stream frame
  // (audit P1-14). It exists before the model speaks, so citations can be marked
  // as they arrive instead of rendering as raw tokens until the turn settles.
  const [streamingSources, setStreamingSources] = useState<
    RetrievedSource[] | null
  >(null);
  // Tool calls the server held pending this user's approval, with their
  // one-time grants. Kept in component state only: the grant is delivered once
  // on the stream and never persisted, so a reload deliberately drops it and
  // the user is asked again rather than silently holding a live capability.
  const [toolApprovals, setToolApprovals] = useState<
    (PendingToolApprovalPrompt & { restrictions: ChatRequestRestrictions })[]
  >([]);
  const [continuingMessageId, setContinuingMessageId] = useState<string | null>(null);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const approvalGenerationRef = useRef(0);
  const visibleToolApprovals = useMemo(() => {
    if (streaming && continuingMessageId === null) return [];
    const live = new Map(toolApprovals.map((item) => [item.id, item]));
    const recovered = messages.flatMap((message) =>
      (message.continuationStatus === "waiting" || (
        !message.continuationStatus && message.id === messages.at(-1)?.id
      ))
        ? (message.pendingApprovals ?? []).filter((item) => !item.consumed).map((item) =>
          live.get(item.id) ?? { ...item, grant: "", restrictions: {} })
        : [],
    );
    const known = new Set(recovered.map((item) => item.id));
    return [...recovered, ...toolApprovals.filter((item) => !known.has(item.id))];
  }, [messages, toolApprovals, streaming, continuingMessageId]);
  const [error, setError] = useState<string | null>(null);
  // Server-authoritative image-editing availability (flags, store and a
  // routable editing model). It only hides UI; the edit endpoint re-checks.
  const [imageOptions, setImageOptions] = useState<ImageOptionsResponse | null>(null);
  const [catalogOwner, setCatalogOwner] = useState(owner);
  if (catalogOwner !== owner) {
    setCatalogOwner(owner);
    setComposerPrefill(null);
    setClocks(new Map());
    setModels([]);
    setImageOptions(null);
    setVoiceProviderConfig(null);
  }
  const directImage = directModels(imageOptions).length > 0;
  const startImagePrompt = useCallback(() => {
    if (directImage) {
      updateDraft({ task: "Image" });
    } else {
      updateDraft({ task: "Text" });
      setComposerPrefill((current) => ({ id: (current?.id ?? 0) + 1, text: "/generate_image " }));
    }
  }, [directImage, updateDraft]);
  const [imageEditTarget, setImageEditTarget] = useState<{
    sessionId: string;
    source: ImageEditSource;
    label: string;
  } | null>(null);
  // Citation deep-link: the audio/video doc a clicked chat citation
  // resolved to, plus the moment to seek. Opens the same MediaPlayer modal the
  // LibraryPanel uses. Null when no citation is open.
  const [citationTarget, setCitationTarget] = useState<{
    doc: LibraryDocument;
    seekToMs?: number;
  } | null>(null);
  // Cache of the user's full library, lazily fetched the first time a citation is
  // clicked so resolution doesn't pay a round-trip on every chip.
  const libraryIndexRef = useRef<LibraryDocument[] | null>(null);
  const citationRequestGenerationRef = useRef(0);

  const abortRef = useRef<(() => void) | null>(null);
  // Synchronous in-flight flag so guards work before React state settles.
  const streamingRef = useRef(false);
  // The CONCRETE session id a real, already-resolved send() is actively
  // streaming into -- set only once send() has an actual id in hand (never
  // merely because streamingRef.current is true), cleared in finalize().
  // streamingRef.current alone can't gate ensureSession()'s supersession
  // check below: it's set synchronously at the very top of send(), before
  // send() even knows its own eventual session id, so it's also true while
  // send()'s OWN ensureSession() call is still deciding whether to activate
  // its first-ever session -- a false "someone is already consuming the
  // active session" signal about to be produced by that very call. Keying
  // on the concrete id instead means the flag can only ever match an
  // ALREADY-established sessionIdRef.current that a DIFFERENT, prior
  // send() actually finished activating and started consuming.
  const streamingSessionIdRef = useRef<string | null>(null);
  // Holds an in-flight lazy session-creation promise so a rapid send + upload
  // (or two uploads) share a single session instead of racing to create two.
  // Keyed by an "intent" fingerprint (see ensureSession) of the exact
  // selection generation plus the model/systemPrompt/agent/tools/docs the
  // in-flight request was built from, so a caller whose own current settings
  // have since diverged (e.g. after Stop waiting + New chat resets them)
  // never silently reuses a stale creation made under different settings --
  // it fires its own instead. The generation component additionally ensures
  // a creation started in one generation is never reused by a later one even
  // if New chat happens to reset settings back to identical defaults: New
  // chat never clears this ref, so without the generation component two
  // otherwise-unrelated generations that share the same default settings
  // could otherwise collide on the same cache entry.
  //
  // startedAt + controller back the SESSION_CREATION_TIMEOUT_MS bound in
  // ensureSession: startedAt lets every caller (not just the one that
  // installed the entry) compute the same absolute deadline, and controller
  // lets a hung request actually be cancelled -- either once that bound
  // trips, or immediately via abandonPendingSessionCreation() (wired to
  // voice's "Stop waiting") -- instead of merely being ignored while it
  // keeps running forever in the background. mismatchClaimed lets at most
  // ONE *eligible* caller sharing this entry (same generation + settings,
  // hence the same key) ever attempt a cross-key mismatch supersession
  // against activeIntentKeyRef (see ensureSession) -- two such callers
  // normally settle back-to-back in the same microtask flush, but are not
  // guaranteed to, and without this a second one could re-observe "the
  // active key differs from mine" (because a third, genuinely different
  // intent superseded in the gap) and incorrectly flip activation back to
  // this entry's own, already-adjudicated key. The claim itself is gated on
  // the claiming caller's own eligibility (ensureSession's
  // eligibleToActivate), not taken unconditionally by whichever caller's
  // continuation happens to resume first: an already-ineligible caller
  // (e.g. Voice Live already discarded via "Stop waiting") running first
  // must never be able to burn this one-shot claim ahead of a second,
  // genuinely eligible caller sharing the same entry under identical
  // settings, which would otherwise silently deny that second caller its
  // own correct mismatch check and strand it on the stale, already-active
  // session.
  //
  // sequence is assigned exactly ONCE, when this entry is first created (not
  // per caller that later joins it), from a single monotonically-increasing
  // counter (sessionIntentSequenceRef) shared by every entry ever created.
  // It gives every DISTINCT creation intent a real, unambiguous chronological
  // order -- "which of two differently-keyed intents was actually issued
  // later" -- that activeActivationSequenceRef (see ensureSession) compares
  // against, INDEPENDENT of which one's underlying network call happens to
  // settle first, or of how many microtask hops each caller's own promise
  // chain takes to unwind afterward. Resolution order/microtask timing alone
  // is not a reliable proxy for "later intent": a caller whose own creation
  // resolves first can still race a DIFFERENT, already-resolved caller's own
  // not-yet-executed downstream code (e.g. send() hasn't yet reached its
  // `streamingSessionIdRef.current = sessionId` line, one `await` hop after
  // ensureSession() itself returns) -- currentSessionInUse alone cannot
  // close that exact window since it depends on the caller updating its own
  // ref, which hasn't happened yet at the moment a differently-keyed
  // competitor's activation check runs.
  //
  // waiters tracks every ensureSession() call CURRENTLY awaiting this exact
  // entry's outcome, keyed by a fresh Symbol() each caller mints for itself
  // right before joining (see ensureSession) and removes in its own
  // `finally`, regardless of whether the entry was just created or an
  // existing one was joined. This lets abandonPendingSessionCreation()
  // (voice's "Stop waiting") remove precisely ITS OWN waiter -- via
  // voiceWaiterRef, a captured {entry, token} pair, never by recomputing a
  // key against current settings that may have drifted since this specific
  // entry was created -- and then abort the underlying request only once the
  // resulting set is empty (nobody else is left relying on it). A caller's
  // OWN outer timeout firing (e.g. voice's PERSIST_TIMEOUT_MS) never itself
  // removes its token: only this entry's Promise.race actually settling
  // does, so the set stays accurate regardless of who's still listening.
  const creatingRef = useRef<SessionCreationEntry | null>(null);
  const [sessionCreationPending, setSessionCreationPending] = useState(false);
  // Monotonic counter handing out `sequence` (see creatingRef) to every
  // newly created entry, in the exact order each DISTINCT creation intent
  // was issued. Never reset -- including across navigation -- since a
  // stale, no-longer-relevant value from a prior generation can only ever
  // be exceeded by a fresh call into this same counter, never coincidentally
  // tie or invalidate a legitimate new comparison.
  const sessionIntentSequenceRef = useRef(0);
  // Captures which specific entry+waiter-token voice's OWN most recent
  // ensureSession(isStillWanted) call joined, so abandonPendingSessionCreation
  // ("Stop waiting") can remove precisely THAT waiter -- see the waiters
  // comment on creatingRef -- instead of recomputing an intent key from
  // whatever settings happen to be current at the moment the button is
  // clicked. Settings can drift between when voice's call started and when
  // Stop waiting is pressed (e.g. the user edits the system prompt while
  // voice is still recording, without navigating) without invalidating this
  // reference: it identifies voice's actual in-flight wait by object
  // identity, not by re-deriving a key that may no longer match -- closing
  // both a false-negative (voice's real entry silently not found, so Stop
  // waiting no-ops) and a false-positive (a coincidentally-same-current-key
  // but otherwise unrelated caller, e.g. a typed send fired after settings
  // changed, gets wrongly evicted/aborted instead). Only ever set when
  // isStillWanted is supplied (today, only voice's own calls do), and
  // cleared in that same call's own `finally` once its wait settles one way
  // or another, so a stale reference is never left pointing at a call
  // that's already done. A NEWER voice call overwrites it, since "Stop
  // waiting" only ever means "stop MY current wait" -- there's only one
  // such control visible at a time.
  const voiceWaiterRef = useRef<{
    entry: SessionCreationEntry;
    token: symbol;
  } | null>(null);
  // Synchronous mirror of activeId so ensureSession sees a just-created session
  // immediately (before the setActiveId state flush), preventing a double create
  // when an upload is quickly followed by a send.
  const sessionIdRef = useRef<string | null>(null);
  // The intentKey (see ensureSession) that sessionIdRef.current was last
  // activated under. Null whenever sessionIdRef.current is null. Lets
  // ensureSession detect a genuine settings mismatch -- a later caller
  // racing to create its OWN session, under different model/prompt/agent/
  // tools/docs, that resolves after an earlier (differently-configured)
  // candidate already activated -- and let the later, mismatched caller
  // supersede rather than silently inherit config it never asked for. This
  // key mismatch alone is NOT sufficient to gate supersession, though: it
  // only tells you the candidate is configured differently, not whether the
  // currently-active session has already been genuinely used. That's what
  // currentSessionInUse and consumedSessionIdRef/activeSessionConsumed (see
  // their declarations, consulted together in ensureSession's
  // settingsMismatch) are for -- together they ensure this never
  // second-guesses an already-established, in-use-or-consumed conversation
  // -- only the narrow window where two brand-new, still-unconsumed
  // candidate sessions are racing.
  const activeIntentKeyRef = useRef<string | null>(null);
  // The sequence number (see the creatingRef comment) of whichever entry
  // most recently activated -- set synchronously in the SAME activation
  // block that sets activeIntentKeyRef, for both the first-ever activation
  // and a settingsMismatch supersession. A later settingsMismatch attempt
  // may only supersede when its OWN entry's sequence is strictly greater
  // than this value (see ensureSession): closes a race where an OLDER,
  // lower-sequence intent's activation-decision code runs AFTER a NEWER,
  // higher-sequence intent has already activated, purely because of
  // microtask interleaving rather than genuine recency. Reset to 0 alongside
  // activeIntentKeyRef on navigation for the same reason: a new selection
  // generation has nothing legitimate left to compare against.
  const activeActivationSequenceRef = useRef(0);
  // Records the id of whichever session most recently had REAL content
  // committed to it: a send()'s stream actually starting, a completed
  // upload, a voice-turn persist, or a full selectSession() navigation to
  // an existing conversation. Unlike streamingSessionIdRef/uploadTargetsRef
  // (which only signal "in use" for as long as that activity is literally
  // still in flight, and stop the instant it ends) this is never cleared
  // back once set for a given id -- it simply stops matching
  // sessionIdRef.current the moment a genuinely DIFFERENT session becomes
  // active, and createSession() never reissues an id, so no explicit reset
  // is ever needed. This closes the window where currentSessionInUse's
  // real-time signal has already vanished -- the instant a stream/upload/
  // persist finishes, or before one has even started for a silently-viewed
  // pre-existing conversation -- while the session's real, user-visible
  // content stays fully displayed: settingsMismatch (see ensureSession)
  // must never be allowed to swap sessionIdRef.current/activeId away from
  // such a session merely because nothing HAPPENS to be actively streaming
  // at that exact instant, since the mismatch-supersession path only ever
  // patches the id pointer -- it never reloads messages/documents the way
  // selectSession's full transition does -- and would otherwise leave a
  // stale, already-displayed transcript visible under a new, unrelated
  // session header.
  const consumedSessionIdRef = useRef<string | null>(null);
  // Monotonic token minted at the very start of every send() call, right
  // where it claims streamingRef.current. finalize()'s first line clears
  // streamingRef.current -- unlocking the app for a brand-new send() or a
  // navigation -- well BEFORE its own await listMessages()/listSessions()
  // calls resolve. A newer send() (same session or, via selectSession/
  // newChat, a different one) can therefore start, stream, and even finish
  // while an OLDER finalize() from a prior send() is still awaiting those
  // calls in the background. Comparing this token after each such await
  // lets a stale finalize() detect that a newer send() has since claimed
  // the slot and skip every state mutation instead of unconditionally
  // reconciling/clearing over it -- see the guard in send()'s finalize.
  const sendGenerationRef = useRef(0);
  const selectionGenerationRef = useRef(0);
  const turnGenerationRef = useRef(0);
  const reconciliationTimersRef = useRef(new Set<number>());
  const pendingAssistantIdsRef = useRef(new Map<string, Set<string>>());
  const modelMutationGenerationsRef = useRef(new Map<string, number>());
  const modelMutationChainsRef = useRef(new Map<string, Promise<void>>());
  const signOutGenerationRef = useRef(0);
  const persistedModelsRef = useRef(new Map<string, string | null>());
  const systemPromptMutationGenerationRef = useRef(0);
  // Full-list fetches and local list mutations share this generation so an
  // older response can never roll the sidebar back.
  const sessionListGenerationRef = useRef(0);
  const libraryPollGenerationRef = useRef(0);
  const capabilityGenerationRef = useRef(0);
  const voiceNavigationLockedRef = useRef(false);
  const voiceActiveRef = useRef(false);
  const voiceStopRef = useRef<() => void>(() => {});
  const discardDeletedVoiceRef = useRef<(sessionId: string) => void>(() => {});
  const mountedRef = useRef(true);
  const sidebarReturnFocusRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    sessionIdRef.current = activeId;
  }, [activeId]);

  const storedToolConsent = sessions.find((session) => session.id === activeId)?.toolConsent;
  const currentConsentView = toolConsentInspection?.sessionId === activeId
    ? toolConsentInspection.view : unverifiedSessionConsent();
  const activeToolConsent = currentConsentView.consent !== undefined ? currentConsentView.consent : storedToolConsent;

  const invalidateConsentVerification = useCallback(() => {
    // Reject any inspection already in flight, including a response that arrives
    // before the refresh effect has started after a consent mutation.
    consentInspectionRequestRef.current = null;
    setToolConsentInspection(null);
  }, []);
  const refreshConsentVerification = useCallback(() => {
    invalidateConsentVerification();
    setInspectorVersion((value) => value + 1);
  }, [invalidateConsentVerification]);

  const onToolConsentUpdated = useCallback((updated: Session) => {
    if (!mountedRef.current || updated.id !== sessionIdRef.current) return;
    invalidateConsentVerification();
    sessionListGenerationRef.current += 1;
    setSessions((current) => current.map((session) => session.id === updated.id
      ? { ...session, toolConsent: updated.toolConsent ?? null }
      : session));
    setInspectorVersion((value) => value + 1);
  }, [invalidateConsentVerification]);

  const onToolConsentSnapshot = useCallback((sessionId: string, inspection: ToolConsentInspection) => {
    if (!mountedRef.current || sessionId !== sessionIdRef.current) return;
    if (inspection.phase === "loading") {
      consentInspectionRequestRef.current = inspection.requestId;
      setToolConsentInspection({ sessionId, view: unverifiedSessionConsent() });
      return;
    }
    if (inspection.requestId !== consentInspectionRequestRef.current) return;
    if (inspection.phase === "error") {
      setToolConsentInspection({ sessionId, view: unverifiedSessionConsent("unavailable") });
      return;
    }
    const view = inspectedSessionConsent(inspection.value);
    setToolConsentInspection({ sessionId, view });
    if (view.consent !== undefined) {
      sessionListGenerationRef.current += 1;
      setSessions((current) => current.map((session) => session.id === sessionId
        ? { ...session, toolConsent: view.consent ?? null }
        : session));
    }
  }, []);

  const clearReconciliationTimers = useCallback(() => {
    for (const timer of reconciliationTimersRef.current) {
      window.clearTimeout(timer);
    }
    reconciliationTimersRef.current.clear();
  }, []);

  const markAssistantResolved = useCallback(
    (sessionId: string, assistantId: string) => {
      const pending = pendingAssistantIdsRef.current.get(sessionId);
      pending?.delete(assistantId);
      if (pending?.size === 0) pendingAssistantIdsRef.current.delete(sessionId);
    },
    [],
  );

  const trackPendingAssistant = useCallback(
    (sessionId: string, assistantId: string) => {
      const tracked = pendingAssistantIdsRef.current;
      let pending = tracked.get(sessionId);
      if (!pending) {
        if (tracked.size >= 20) {
          const oldestSession = tracked.keys().next().value;
          if (oldestSession) tracked.delete(oldestSession);
        }
        pending = new Set<string>();
        tracked.set(sessionId, pending);
      }
      pending.add(assistantId);
      if (pending.size > 8) {
        const oldestAssistant = pending.values().next().value;
        if (oldestAssistant) pending.delete(oldestAssistant);
      }
    },
    [],
  );

  const scheduleReconciliation = useCallback(
    (
      sessionId: string,
      assistantId: string | null,
      selectionGeneration: number,
      turnGeneration: number,
      applyFresh?: (fresh: Message[]) => boolean,
    ) => {
      const ownsReconciliation = () =>
        mountedRef.current &&
        sessionIdRef.current === sessionId &&
        selectionGenerationRef.current === selectionGeneration &&
        turnGenerationRef.current === turnGeneration;
      const runAttempt = (attempt: number) => {
        if (
          attempt >= RECONCILIATION_DELAYS_MS.length ||
          !ownsReconciliation()
        ) {
          return;
        }
        const timer = window.setTimeout(async () => {
          reconciliationTimersRef.current.delete(timer);
          if (!ownsReconciliation()) return;
          try {
            const fresh = await api.listMessages(sessionId);
            if (!ownsReconciliation()) return;
            const resolved = applyFresh
              ? applyFresh(fresh)
              : Boolean(assistantId && terminalMessage(fresh, assistantId));
            if (!applyFresh) {
              setMessages((previous) => reconcileMessages(previous, fresh));
            }
            if (resolved) {
              if (assistantId) {
                markAssistantResolved(sessionId, assistantId);
              }
              return;
            }
            if (!ownsReconciliation()) {
              return;
            }
            if (assistantId && terminalMessage(fresh, assistantId)) {
              markAssistantResolved(sessionId, assistantId);
              return;
            }
          } catch {
            // A later bounded attempt may recover from a transient history failure.
          }
          runAttempt(attempt + 1);
        }, RECONCILIATION_DELAYS_MS[attempt]);
        reconciliationTimersRef.current.add(timer);
      };
      runAttempt(0);
    },
    [markAssistantResolved],
  );

  useEffect(() => {
    mountedRef.current = true;
    const pendingAssistantIds = pendingAssistantIdsRef.current;
    return () => {
      mountedRef.current = false;
      turnGenerationRef.current += 1;
      abortRef.current?.();
      clearReconciliationTimers();
      pendingAssistantIds.clear();
    };
  }, [clearReconciliationTimers]);

  const loadAttachmentCapabilities = useCallback(async () => {
    if (chatPilotCompatibilityEnabled) return;
    const generation = ++capabilityGenerationRef.current;
    setAttachmentCapabilities(null);
    setAttachmentCapabilitiesError(null);
    try {
      const capabilities = await api.getAttachmentCapabilities();
      if (generation !== capabilityGenerationRef.current) return;
      setAttachmentCapabilities(capabilities);
    } catch (reason) {
      if (generation !== capabilityGenerationRef.current) return;
      setAttachmentCapabilitiesError((reason as Error).message);
    }
  }, [chatPilotCompatibilityEnabled]);

  // --- initial load ---
  useEffect(() => {
    (async () => {
      // The model catalog and the conversation list are loaded independently:
      // the catalog must populate for chat to be usable, while history is
      // best-effort. Loading them separately means a backing-store outage on one
      // can't blank the other. (Previously a single Promise.all meant a sessions
      // 500 rejected the whole load and left the model picker empty.)
      const initialSessionListGeneration = ++sessionListGenerationRef.current;
      await Promise.allSettled([
        api.listModels().then(
          (catalog) => {
            if (!owner.isCurrent() || deletionOwnerRef.current !== owner) return;
            setModels(catalog.models);
            setSelectedModel(pickDefaultModel(catalog.models));
          },
          (e) => setError((e as Error).message),
        ),
        api.listSessions().then(
          (sess) => {
            if (sessionListGenerationRef.current !== initialSessionListGeneration) return;
            persistedModelsRef.current = new Map(
              sess.map((session) => [session.id, session.model]),
            );
            setSessions(filterRemovedSessions(sess));
          },
          (e) =>
            setError(
              (prev) =>
                prev ??
                `Couldn't load your conversations: ${(e as Error).message}`,
            ),
        ),
      ]);
      if (!chatPilotCompatibilityEnabled) void loadAttachmentCapabilities();
    })();
  }, [chatPilotCompatibilityEnabled, filterRemovedSessions, loadAttachmentCapabilities, owner]);

  useEffect(() => {
    if (chatPilotCompatibilityEnabled || !voiceLiveConfig.enabled) return;
    let cancelled = false;
    void api
      .getVoiceLiveConfig()
      .then((config) => {
        if (!cancelled) setVoiceProviderConfig(config);
      })
      .catch(() => {
        if (!cancelled) setVoiceProviderConfig(null);
      });
    return () => {
      cancelled = true;
    };
  }, [chatPilotCompatibilityEnabled, voiceLiveConfig.enabled, owner]);

  const refreshSessions = useCallback(async (
    isStillCurrent: () => boolean = () => true,
  ) => {
    const myGeneration = ++sessionListGenerationRef.current;
    try {
      const all = await api.listSessions();
      if (
        sessionListGenerationRef.current !== myGeneration ||
        !isStillCurrent()
      ) return;
      setSessions(filterRemovedSessions(all));
    } catch {
      /* non-fatal */
    }
  }, [filterRemovedSessions]);

  const selectSession = useCallback(
    async (id: string) => {
      if (removedSessionIdsRef.current.has(id)) {
        setError("This conversation was removed. Choose another conversation.");
        return;
      }
      if (streamingRef.current) return;
      if (voiceNavigationLockedRef.current) {
        setError(
          voiceActiveRef.current
            ? LIVE_SESSION_LOCK_REASON
            : "Finish saving the voice transcript before switching conversations. Use \u201cRetry saving\u201d or \u201cStop waiting\u201d in the voice status bar to continue.",
        );
        return;
      }
      if (activeUploadCountRef.current > 0) {
        setError("Wait for active attachments to finish before changing conversations.");
        return;
      }
      if (id !== sessionIdRef.current && voiceActiveRef.current) {
        voiceStopRef.current();
      }
      clearReconciliationTimers();
      const generation = ++selectionGenerationRef.current;
      const modelHydrationGeneration =
        modelMutationGenerationsRef.current.get(id) ?? 0;
      sessionIdRef.current = id;
      // A brand-new selection generation can never legitimately be compared
      // against an intentKey computed under the previous one (its captured
      // generation number is now stale), so there is nothing left for a
      // future ensureSession race to correctly supersede against -- clear it
      // rather than let a coincidental key match from an unrelated future
      // creation silently skip activation.
      activeIntentKeyRef.current = null;
      activeActivationSequenceRef.current = 0;
      // Unconfirmed until this owner's own load succeeds: a pending, denied or
      // stale selection must never be relabeled as the current account's.
      const selectingOwner = deletionOwnerRef.current;
      setActiveId(id);
      setActiveOwnerKey(null);
      setSessionLoading(true);
      setClocks(new Map());
      setError(null);
      // Session-bound state must switch atomically. Keeping A's transcript,
      // attachments or approval grants under B's header lets the user interact
      // with visibly stale data while B loads.
      setMessages([]);
      setDocuments([]);
      setLibraryDocs([]);
      setToolApprovals([]);
      approvalGenerationRef.current += 1;
      setApprovalBusy(false);
      setContinuingMessageId(null);
      const mySessionListGeneration = ++sessionListGenerationRef.current;
      try {
        const [msgs, all, docs] = await Promise.all([
          api.listMessages(id),
          api.listSessions(),
          chatPilotCompatibilityEnabled
            ? Promise.resolve([] as DocumentSummary[])
            : api.listDocuments(id).catch(() => [] as DocumentSummary[]),
        ]);
        if (generation !== selectionGenerationRef.current) return;
        if (
          deletionOwnerRef.current === selectingOwner &&
          selectingOwner.isCurrent()
        ) {
          setActiveOwnerKey(selectingOwner.key);
        }
        setMessages((previous) =>
          reconcileMessages(
            previous.filter((message) => message.sessionId === id),
            msgs,
          ),
        );
        const pending = pendingAssistantIdsRef.current.get(id);
        for (const assistantId of pending ?? []) {
          if (terminalMessage(msgs, assistantId)) {
            markAssistantResolved(id, assistantId);
          } else {
            scheduleReconciliation(
              id,
              assistantId,
              generation,
              turnGenerationRef.current,
            );
          }
        }
        setDocuments(docs);
        // Library chips are a transient per-view confirmation; the docs persist
        // in the library and stay available to the agent regardless.
        setLibraryDocs([]);
        // Independently gated from the navigation-generation check above: a
        // differently-sourced session-list fetch (refreshSessions(), another
        // selectSession(), or finalize()'s slash-command reconciliation) may
        // have been issued AFTER this one and could still resolve first or
        // last -- see sessionListGenerationRef. Applying this response
        // anyway once it's no longer the latest-issued fetch would roll the
        // sidebar back over a create/delete/rename that already landed from
        // that newer fetch.
        if (sessionListGenerationRef.current === mySessionListGeneration) {
          setSessions(filterRemovedSessions(all));
        }
        // A completed, generation-gated navigation to a real, existing
        // conversation is immediately "committed" -- see consumedSessionIdRef
        // -- even before the user sends anything new in it, since msgs/docs
        // are already genuinely loaded and displayed.
        consumedSessionIdRef.current = id;
        const s = all.find((x) => x.id === id);
        if (s) {
          if (
            (modelMutationGenerationsRef.current.get(id) ?? 0) ===
            modelHydrationGeneration
          ) {
            persistedModelsRef.current.set(id, s.model);
            setSelectedModel(s.model ?? pickDefaultModel(models));
          }
          setSystemPrompt(s.systemPrompt ?? "");
          if (libraryEnabled && !chatPilotCompatibilityEnabled) {
            const [owned, shared] = await Promise.all([
              api.listLibraryDocuments(),
              api.listSharedWithMe(),
            ]);
            if (
              generation !== selectionGenerationRef.current ||
              sessionIdRef.current !== id
            ) return;
            const byId = new Map(
              [...owned, ...shared].map((document) => [document.id, document]),
            );
            const library = [...byId.values()];
            if (s.libraryDocumentIds === null) {
              setLibraryDocs(library);
            } else {
              const selected = new Set(s.libraryDocumentIds);
              setLibraryDocs(library.filter((document) => selected.has(document.id)));
            }
          } else {
            setLibraryDocs([]);
          }
        }
      } catch (e) {
        if (generation === selectionGenerationRef.current) {
          setError((e as Error).message);
        }
      } finally {
        if (generation === selectionGenerationRef.current) {
          setSessionLoading(false);
        }
      }
    },
    [
      clearReconciliationTimers,
      filterRemovedSessions,
      chatPilotCompatibilityEnabled,
      libraryEnabled,
      models,
      markAssistantResolved,
      scheduleReconciliation,
    ],
  );

  const resetConversationView = useCallback(() => {
    setClocks(new Map());
    clearReconciliationTimers();
    selectionGenerationRef.current += 1;
    sessionIdRef.current = null;
    // See the matching comment in selectSession: a new generation invalidates
    // any intentKey computed under the old one.
    activeIntentKeyRef.current = null;
    activeActivationSequenceRef.current = 0;
    setActiveId(null);
    setActiveOwnerKey(null);
    setMessages([]);
    setDocuments([]);
    setLibraryDocs([]);
    setToolApprovals([]);
    approvalGenerationRef.current += 1;
    setApprovalBusy(false);
    setContinuingMessageId(null);
    setSessionLoading(false);
    setSelectedModel(pickDefaultModel(models));
    setSystemPrompt("");
    setDraftDefaults({
      agentName: null,
      toolOverrides: { added: [], removed: [] },
      libraryDocumentIds: [],
    });
    setStreamingText("");
    setStreamMaterialized(false);
    setStreamingStartedAt(null);
    setError(null);
  }, [clearReconciliationTimers, models, setDraftDefaults]);

  const newChat = useCallback(() => {
    if (streamingRef.current) return;
    if (voiceNavigationLockedRef.current) {
      setError(
        "Finish saving the voice transcript before starting a new conversation. Use \u201cRetry saving\u201d or \u201cStop waiting\u201d in the voice status bar to continue.",
      );
      return;
    }
    if (activeUploadCountRef.current > 0) {
      setError("Wait for active attachments to finish before starting a new conversation.");
      return;
    }
    if (voiceActiveRef.current) voiceStopRef.current();
    if (!activeId) updateDraft({ instructions: "", textModel: undefined });
    resetConversationView();
  }, [activeId, resetConversationView, updateDraft]);

  const applyAcceptedDeletion = useCallback((
    id: string, notice?: { phase: DeletionNoticePhase; status?: DeletionStatus },
  ) => {
    if (!mountedRef.current || !owner.isCurrent() || deletionOwnerRef.current !== owner) return;
    removedSessionIdsRef.current.add(id);
    discardDraft(id);
    sessionListGenerationRef.current += 1;
    pendingAssistantIdsRef.current.delete(id);
    persistedModelsRef.current.delete(id);
    setSessions((current) => current.filter((item) => item.id !== id));
    if (sessionIdRef.current === id) {
      // This is an accepted server mutation, not a navigation request. Invalidate
      // its callbacks before aborting; navigation locks cannot retain deleted data.
      turnGenerationRef.current += 1;
      resetConversationView();
      abortRef.current?.();
      abortRef.current = null;
      streamingRef.current = false;
      streamingSessionIdRef.current = null;
      setStreaming(false);
      setLiveSteps([]);
      setLiveMedia([]);
      setStreamingSources(null);
      discardDeletedVoiceRef.current(id);
    }
    if (notice) setDeletionNotice({ owner, sessionId: id, ...notice });
    updateDeletionFeedback(owner, id, () => null);
  }, [owner, resetConversationView, updateDeletionFeedback, discardDraft]);

  // A late response for an earlier owner object must not replace the current
  // one's catalog, even after A→B→A makes the external key match again.
  const isLiveOwner = useCallback(
    (candidate: CurrentOwner) => deletionOwnerRef.current === candidate && candidate.isCurrent(),
    [],
  );

  const refreshAgents = useCallback(async () => {
    if (owner.key === null || !isLiveOwner(owner)) return;
    const list = await api.listAgents();
    if (isLiveOwner(owner)) setAgentCatalog({ owner, list });
  }, [owner, isLiveOwner]);

  // Agents are an optional enhancement (the @-menu); never block chat on them.
  // The catalog belongs to the signed-in owner and is reloaded on every change.
  useEffect(() => {
    if (chatPilotCompatibilityEnabled || owner.key === null) return;
    void api.listAgents().then(
      (list) => { if (isLiveOwner(owner)) setAgentCatalog({ owner, list }); },
      () => { /* non-fatal: no @-mention menu */ },
    );
  }, [chatPilotCompatibilityEnabled, owner, isLiveOwner]);

  const openWorkflowRun = useCallback(
    (sessionId: string) => {
      navigate("chat");
      void selectSession(sessionId);
    },
    [navigate, selectSession],
  );

  const requestSessionDeletion = useCallback(
    async (id: string, refreshList: boolean): Promise<DeletionStatus | undefined> => {
      if (deletionRequestsRef.current.has(id)) {
        throw new Error("Deletion for this conversation is already pending.");
      }
      if (!owner.isCurrent() || deletionOwnerRef.current !== owner) return undefined;
      const request = Symbol();
      const signOutGeneration = signOutGenerationRef.current;
      deletionRequestsRef.current.set(id, request);
      deletionNoticeRequestRef.current = request;
      setDeleting((current) => ({
        owner, ids: new Set([...(current?.owner === owner ? current.ids : []), id]),
      }));
      const isCurrent = () => mountedRef.current && owner.isCurrent()
        && deletionOwnerRef.current === owner
        && signOutGenerationRef.current === signOutGeneration
        && deletionRequestsRef.current.get(id) === request;
      try {
        const status = await api.deleteSession(id);
        if (!isCurrent()) return;
        if ((!refreshList && !status) || (status && status.sessionId !== id)) {
          throw new Error("The server did not confirm deletion status for this conversation.");
        }
        // The owner's own Delete goes on to clean the conversation up (see
        // continueCleanup); a discard from the status panel doesn't.
        const continues = refreshList && status !== undefined && status.state !== "cleanup_verified";
        applyAcceptedDeletion(
          id,
          deletionNoticeRequestRef.current === request
            ? { status, phase: continues ? "cleaning" : acceptedNoticePhase(status) }
            : undefined,
        );
        if (!refreshList) return status;
        const refreshGeneration = sessionListGenerationRef.current;
        try {
          const all = await api.listSessions();
          if (isCurrent() && sessionListGenerationRef.current === refreshGeneration) {
            setSessions(filterRemovedSessions(all));
          }
        } catch (refreshError) {
          if (isCurrent() && sessionListGenerationRef.current === refreshGeneration) {
            setError(
              `Conversation removed from chats, but the conversation list couldn't refresh: ${api.apiErrorDetail(refreshError)}`,
            );
          }
        }
        return status;
      } catch (e) {
        if (isCurrent()) throw e;
        return undefined;
      } finally {
        if (deletionRequestsRef.current.get(id) === request) {
          deletionRequestsRef.current.delete(id);
          if (mountedRef.current && owner.isCurrent()) {
            setDeleting((current) => current?.owner === owner
              ? { owner, ids: new Set([...current.ids].filter((value) => value !== id)) }
              : current);
          }
        }
      }
    },
    [applyAcceptedDeletion, filterRemovedSessions, owner],
  );

  // Bounded cleanup of one conversation its owner just deleted: a few passes of
  // the existing owner-scoped reconcile, stopping when it's verified, needs
  // something to change first, makes no progress, or can't be confirmed. It
  // never runs on its own: only the owner's Delete or Finish cleanup starts it.
  const continueCleanup = useCallback(async (id: string, from?: DeletionStatus) => {
    if (cleanupRunsRef.current.has(id) || !owner.isCurrent() || deletionOwnerRef.current !== owner) {
      return;
    }
    const run = Symbol();
    const generation = signOutGenerationRef.current;
    cleanupRunsRef.current.set(id, run);
    const isCurrent = () => mountedRef.current && owner.isCurrent()
      && deletionOwnerRef.current === owner
      && signOutGenerationRef.current === generation
      && cleanupRunsRef.current.get(id) === run;
    updateDeletionNotice(owner, id, "cleaning", from);
    let last = from;
    let failure: string | undefined;
    let stale = false;
    try {
      for (let pass = 0; pass < CLEANUP_PASSES; pass += 1) {
        const status: unknown = await api.reconcileSessionDeletion(id);
        if (!isCurrent()) {
          stale = true;
          break;
        }
        if (!isDeletionStatusFor(status, id)) {
          failure = CLEANUP_UNCONFIRMED;
          break;
        }
        const progressed = !last || status.attempts > last.attempts;
        last = status;
        if (!progressed || !shouldContinueCleanup(status)) break;
      }
    } catch {
      // A lost or refused pass is reported, never retried automatically.
      stale = !isCurrent();
      failure = CLEANUP_UNCONFIRMED;
    }
    const current = !stale && isCurrent();
    if (cleanupRunsRef.current.get(id) === run) cleanupRunsRef.current.delete(id);
    if (!current) return;
    if (last?.state === "cleanup_verified") {
      updateDeletionNotice(owner, id, "deleted", last);
    } else {
      updateDeletionNotice(owner, id, "incomplete", last, cleanupProblem(last, failure));
    }
  }, [owner, updateDeletionNotice]);

  const deleteSession = useCallback(async (id: string) => {
    if (deletionRequestsRef.current.has(id) || !owner.isCurrent()) return;
    if (streamingRef.current) {
      setError("Wait for the current response to finish before deleting a conversation.");
      return;
    }
    if (voiceNavigationLockedRef.current) {
      setError(
        "Finish saving the voice transcript before deleting this conversation. Use \u201cRetry saving\u201d or \u201cStop waiting\u201d in the voice status bar to continue.",
      );
      return;
    }
    if (activeUploadCountRef.current > 0) {
      setError("Wait for active attachments to finish before deleting this conversation.");
      return;
    }
    // The sidebar row has already asked; a Try again resumes that same intent.
    const generation = signOutGenerationRef.current;
    updateDeletionFeedback(owner, id, () => null);
    let accepted: DeletionStatus | undefined;
    try {
      accepted = await requestSessionDeletion(id, true);
    } catch (reason) {
      if (owner.isCurrent() && deletionOwnerRef.current === owner
        && signOutGenerationRef.current === generation) {
        // Built here, not inside the updater: a closure over the catch binding
        // makes the React Compiler skip this whole component (and its lint).
        const feedback = deletionFeedbackFor(reason);
        updateDeletionFeedback(owner, id, () => feedback);
      }
      return;
    }
    if (accepted && accepted.state !== "cleanup_verified") await continueCleanup(id, accepted);
  }, [continueCleanup, owner, requestSessionDeletion, updateDeletionFeedback]);
  const dismissDeletionFeedback = useCallback((id: string) => {
    // A refusal that still blocks the row keeps its words as the row's
    // accessible explanation; anything else is simply cleared.
    updateDeletionFeedback(owner, id, (current) =>
      current?.blocksRemoval ? { ...current, dismissed: true } : null);
  }, [owner, updateDeletionFeedback]);

  const renameSession = useCallback(async (id: string, title: string) => {
    const updated = await api.updateSession(id, { title });
    sessionListGenerationRef.current += 1;
    setSessions((current) =>
      current.map((session) => (session.id === updated.id ? { ...updated, toolConsent: session.toolConsent } : session)),
    );
  }, []);

  const changeModel = useCallback(
    async (modelId: string) => {
      const capturedSession = sessionIdRef.current;
      const previousModel = selectedModel;
      const generation = capturedSession
        ? (modelMutationGenerationsRef.current.get(capturedSession) ?? 0) + 1
        : 0;
      if (capturedSession) {
        modelMutationGenerationsRef.current.set(capturedSession, generation);
      }
      sessionListGenerationRef.current += 1;
      setSelectedModel(modelId);
      if (capturedSession) {
        if (!persistedModelsRef.current.has(capturedSession)) {
          persistedModelsRef.current.set(
            capturedSession,
            sessions.find((session) => session.id === capturedSession)?.model ??
              previousModel,
          );
        }
        const previousOperation =
          modelMutationChainsRef.current.get(capturedSession) ??
          Promise.resolve();
        const operation = previousOperation.then(() =>
          api.updateSession(capturedSession, { model: modelId }),
        );
        const settled = operation.then(
          () => undefined,
          () => undefined,
        );
        modelMutationChainsRef.current.set(capturedSession, settled);
        void settled.then(() => {
          if (modelMutationChainsRef.current.get(capturedSession) === settled) {
            modelMutationChainsRef.current.delete(capturedSession);
          }
        });
        try {
          const updated = await operation;
          persistedModelsRef.current.set(
            capturedSession,
            updated.model ?? modelId,
          );
          if (
            sessionIdRef.current === capturedSession &&
            (modelMutationGenerationsRef.current.get(capturedSession) ?? 0) ===
              generation
          ) {
            modelMutationGenerationsRef.current.set(
              capturedSession,
              generation + 1,
            );
            sessionListGenerationRef.current += 1;
            setSessions((current) =>
              current.map((session) =>
                session.id === updated.id ? { ...updated, toolConsent: session.toolConsent } : session,
              ),
            );
            setSelectedModel(updated.model ?? modelId);
            setInspectorVersion((value) => value + 1);
          }
        } catch (reason) {
          if (
            sessionIdRef.current === capturedSession &&
            (modelMutationGenerationsRef.current.get(capturedSession) ?? 0) ===
              generation
          ) {
            modelMutationGenerationsRef.current.set(
              capturedSession,
              generation + 1,
            );
            setSelectedModel(
              persistedModelsRef.current.has(capturedSession)
                ? persistedModelsRef.current.get(capturedSession) ?? null
                : previousModel,
            );
            setError(`Couldn't save the model change: ${(reason as Error).message}`);
          }
        }
      }
    },
    [selectedModel, sessions],
  );

  // Shared by ensureSession and abandonPendingSessionCreation so both always
  // compute the identical key from the identical formula. Memoized (rather
  // than a plain function) so its own identity only changes when one of the
  // settings it captures actually does -- both callers below list it as a
  // dependency, and without memoizing it here that would force a fresh
  // ensureSession/abandonPendingSessionCreation every single render.
  const computeSessionIntentKey = useCallback(
    (capturedGeneration: number) =>
      `${capturedGeneration}:${JSON.stringify({
        model: selectedModel,
        systemPrompt: systemPrompt || null,
        agentName: draftDefaults.agentName,
        toolOverrides: draftDefaults.toolOverrides,
        toolsEnabled: draftDefaults.toolsEnabled,
        libraryDocumentIds: draftDefaults.libraryDocumentIds,
      })}`,
    [selectedModel, systemPrompt, draftDefaults],
  );

  // Lazily create (or reuse) the active session. Shared by send + document
  // upload so they never race to create two sessions; concurrent callers await
  // the same in-flight creation promise.
  //
  // isStillWanted is an optional caller-supplied predicate re-checked right
  // before the created session is made active, alongside the selection
  // generation captured at call time. Both a real navigation (selectSession/
  // newChat, which bump selectionGenerationRef) *and* a caller-side
  // abandonment that isn't a navigation at all (e.g. Voice Live discarding a
  // transcript while staying on the same blank "new chat" view, which never
  // touches selectionGenerationRef) must be able to stop this call from
  // force-navigating the UI to a session nobody wants anymore once the
  // createSession() network call finally resolves. The session itself is
  // still real and already persisted on the backend either way, so it always
  // joins the sidebar list -- only becoming the *active/navigated-to* session
  // is gated.
  //
  // Only the network call + sidebar append is shared via creatingRef: the
  // activation gate below runs independently for EVERY caller, each with its
  // own capturedGeneration/isStillWanted. A single shared gate (evaluated
  // once, using only the first caller's answer) would let a later, still-
  // valid caller's "yes" be silently discarded just because it happened to
  // share the same in-flight creation as an earlier caller's "no".
  //
  // Sharing is further gated by an "intent" fingerprint of the selection
  // generation plus the exact payload this call would send to
  // api.createSession. Without the settings component, a caller whose
  // settings changed *after* an earlier creation started (e.g. Voice Live
  // begins creating a session, the user hits Stop waiting + New chat which
  // resets model/systemPrompt/agent/tools/docs, then sends a fresh message)
  // would silently reuse that stale in-flight promise -- binding the new,
  // differently-configured send to a session actually created with the OLD
  // settings, since both callers would otherwise await the identical network
  // request. Without the generation component, New chat (which never clears
  // creatingRef) could let a later generation reuse a still-in-flight
  // creation from an earlier, already-abandoned generation whenever New
  // chat happened to reset settings back to identical defaults, since the
  // settings-only fingerprint would then coincidentally match. A caller only
  // reuses the cached entry when its own current generation AND settings
  // would produce an identical request; otherwise it fires its own and
  // installs its own entry, without clobbering a different still-in-flight
  // generation that may belong to another still-valid caller.
  //
  // Because differently-keyed intents install *separate* creatingRef
  // entries, two genuinely different callers (e.g. Voice Live creating
  // under one set of settings while a text send/upload creates under
  // another, both concurrently) can each have their own in-flight
  // createSession() call outstanding at once. Activation below lets
  // whichever intent was actually ISSUED last -- by sequence (see the
  // creatingRef/activeActivationSequenceRef comments), NOT by which one's
  // network call happens to resolve first or interleave its own downstream
  // microtasks first -- supersede an already-active DIFFERENT (mismatched)
  // one, rather than favoring whoever merely resolved or ran its activation
  // check first, since silently converging on either measure instead of
  // true issue order would mean a later, differently-configured caller
  // (e.g. a plain text send after Stop waiting + New chat changed the
  // settings, OR a genuinely newer send racing an older voice intent that
  // happens to settle or interleave after it) sends into -- or gets
  // silently redirected away from -- a session actually built from stale
  // config. A same-key resolution never displaces anything, so this only
  // ever arbitrates between brand-new, still-racing candidates on a blank
  // starting point -- never against an already-established, in-use
  // conversation (activation is impossible once sessionIdRef.current is set
  // unless the intent key genuinely differs AND the challenger's sequence
  // is genuinely later) -- AND never against a session that already has a
  // real, in-flight consumer (see currentSessionInUse below): once a real
  // send()/upload is actively using a session, no later-issued mismatched
  // intent may rip the UI over to a different one out from under it, since
  // send()/upload capture their own session id once and would keep
  // silently updating the visible transcript for the no-longer-"active"
  // session while the header/sidebar showed another. The return value below
  // guarantees every OTHER caller -- one whose own intent didn't end up
  // activating -- still ends up with the session that is actually current
  // by the time its own call resolves, never its own now-orphaned creation.
  //
  // A pending creation's wait is bounded to SESSION_CREATION_TIMEOUT_MS from
  // when it STARTED (not from when each caller joined), for every caller
  // sharing the entry -- not just whichever one installed it -- so a hung
  // network call can never wedge Retry, a plain text send, or navigation
  // forever. Once that bound trips (or abandonPendingSessionCreation() is
  // called explicitly -- see InlineVoiceLive's "Stop waiting" wiring), the
  // entry is evicted identity-safely and its request is aborted so the next
  // caller gets a genuinely fresh attempt instead of racing the same doomed
  // promise again.
  const ensureSession = useCallback(
    async (
      isStillWanted?: () => boolean,
      isConsumer = !isStillWanted,
    ): Promise<string> => {
      // ANY session id this call hands back to a caller that never supplies
      // isStillWanted (send()/runUpload(), the only two direct callers) is,
      // by construction, about to be immediately consumed for real content
      // the instant this call returns -- see consumedSessionIdRef. Marking
      // it here, atomically, covers EVERY return path below (the early
      // existing-session return immediately below, the standard activation
      // branch, and the shared-entry/settings-mismatch fallback) -- not
      // just activation. Each of send()/runUpload() also marks
      // consumedSessionIdRef themselves right after their own `await
      // ensureSession()` resumes, but that resumption is always at least
      // one further microtask hop after this function's own `return`
      // actually executes (an `await` never resumes synchronously with the
      // promise it awaits settling). A differently-keyed, higher-sequence
      // competitor's own concurrently-resolving ensureSession() call can
      // land exactly in that hop and legitimately supersede a session this
      // caller has already committed to using, if this function itself left
      // it unmarked. This was already closed for the activation branch in
      // round 18; the early-return and fallback paths reopened the same
      // class of gap since they returned bare values with no marking of
      // their own. Voice's own initial call (isStillWanted supplied) is
      // deliberately excluded everywhere here, for the same reason
      // documented at the activation branch below.
      const markConsumedIfOwning = (resolvedId: string): string => {
        if (!owner.isCurrent() || deletionOwnerRef.current !== owner) {
          throw new Error("Conversation creation no longer belongs to the current user.");
        }
        if (removedSessionIdsRef.current.has(resolvedId)) {
          throw new Error("This conversation was removed. Start a new conversation.");
        }
        if (isConsumer) {
          consumedSessionIdRef.current = resolvedId;
        }
        return resolvedId;
      };
      if (sessionIdRef.current) {
        return markConsumedIfOwning(sessionIdRef.current);
      }
      const capturedGeneration = selectionGenerationRef.current;
      const intentKey = computeSessionIntentKey(capturedGeneration);
      let entry = creatingRef.current;
      if (!entry || entry.intentKey !== intentKey) {
        // The identity-safe cleanup below is registered via `.finally()`
        // (a separately-invoked callback, run once the request settles)
        // rather than a `try/finally` inside the async IIFE itself: the
        // latter's `finally` block is part of the SAME function that is
        // immediately invoked to produce `creation`, which trips
        // TypeScript's definite-assignment analysis ("used before being
        // assigned") even though it only actually runs well after this
        // statement has returned. `.finally()`'s callback is merely
        // registered here, not invoked synchronously, so it can safely
        // close over `creation` once assigned.
        const controller = new AbortController();
        const creationSignOutGeneration = signOutGenerationRef.current;
        const creation: Promise<string> = (async () => {
          const created = await api.createSession(
            {
              model: selectedModel,
              systemPrompt: systemPrompt || null,
              agentName: draftDefaults.agentName,
              toolOverrides: draftDefaults.toolOverrides,
              toolsEnabled: chatPilotCompatibilityEnabled
                ? false
                : draftDefaults.toolsEnabled,
              libraryDocumentIds: draftDefaults.libraryDocumentIds,
            },
            controller.signal,
          );
          if (!owner.isCurrent() || deletionOwnerRef.current !== owner) {
            throw new Error("Conversation creation no longer belongs to the current user.");
          }
          if (removedSessionIdsRef.current.has(created.id)) {
            throw new Error("This conversation was removed while creation was pending.");
          }
          if (signOutGenerationRef.current === creationSignOutGeneration) {
            persistedModelsRef.current.set(created.id, created.model);
            sessionListGenerationRef.current += 1;
            setSessions((prev) => [created, ...prev]);
          }
          return created.id;
        })().finally(() => {
          // Identity-safe: only clear the slot if it still points at THIS
          // creation. A differently-scoped caller may already have
          // installed its own newer entry while this one was in flight.
          if (creatingRef.current?.promise === creation) {
            creatingRef.current = null;
            setSessionCreationPending(false);
          }
        });
        entry = {
          intentKey,
          promise: creation,
          startedAt: Date.now(),
          sequence: ++sessionIntentSequenceRef.current,
          controller,
          mismatchClaimed: false,
          consumerClaimed: false,
          waiters: new Set(),
        };
        creatingRef.current = entry;
        setSessionCreationPending(true);
      }
      // A send/upload waiter commits to this entry synchronously, before its
      // promise can settle. Whichever same-key waiter activates the entry can
      // therefore protect the resulting session even if a voice waiter resumes
      // first and a different entry resumes before this consumer's continuation.
      if (isConsumer) {
        entry.consumerClaimed = true;
      }
      // Mints a fresh identity for this call among the entry's current
      // waiters for the whole span it's awaiting the race below, regardless
      // of whether it just created the entry or joined an existing one --
      // see the waiters comment on creatingRef. Also captured into
      // voiceWaiterRef when this is voice's own call (isStillWanted
      // supplied), so abandonPendingSessionCreation can later remove
      // precisely this waiter by identity rather than by re-derived key.
      const waiterToken = Symbol("ensureSessionWaiter");
      entry.waiters.add(waiterToken);
      if (isStillWanted && !isConsumer) {
        voiceWaiterRef.current = { entry, token: waiterToken };
      }
      let id: string;
      try {
        id = await Promise.race([
          entry.promise,
          sessionCreationDeadline(
            entry.startedAt + SESSION_CREATION_TIMEOUT_MS,
          ),
        ]);
      } catch (waitError) {
        // Bounded out. Evict identity-safely (a differently-keyed, newer
        // entry may already have replaced this one) and abort the
        // underlying request so it stops consuming a connection and any
        // OTHER caller still awaiting this same entry.promise also gives up
        // now instead of hanging until its own (later-computed, but
        // identical) deadline -- rather than leave the next caller to race
        // the same doomed promise again. The abort's eventual rejection
        // inside the creation IIFE above is swallowed by the existing
        // `.finally()`, so this never produces an unhandled rejection.
        if (creatingRef.current === entry) {
          creatingRef.current = null;
          setSessionCreationPending(false);
        }
        entry.controller.abort();
        throw waitError;
      } finally {
        entry.waiters.delete(waiterToken);
        // Only clear voiceWaiterRef if it still points at THIS call's own
        // waiter -- a NEWER voice call may already have overwritten it with
        // its own, and this call's cleanup must never clear that one out
        // from under it.
        if (voiceWaiterRef.current?.token === waiterToken) {
          voiceWaiterRef.current = null;
        }
      }
      if (removedSessionIdsRef.current.has(id)) {
        throw new Error("This conversation was removed while creation was pending.");
      }
      const stillCurrentSelection =
        selectionGenerationRef.current === capturedGeneration;
      const stillWanted = isStillWanted ? isStillWanted() : true;
      // Whether THIS caller could ever legitimately act on any outcome
      // below -- computed once, up front, so it gates both the shared
      // one-shot mismatch claim (immediately below) and the final
      // activation decision from the exact same eligibility snapshot. No
      // await separates this from the claim, so the check-and-set stays
      // naturally atomic (single-threaded JS, no yield point in between).
      const eligibleToActivate = stillCurrentSelection && stillWanted;
      const noSessionActiveYet = !sessionIdRef.current;
      // A session that already has a real, in-flight consumer (an active
      // stream or upload) must never be superseded out from under it:
      // send()/runUpload() capture their own session id ONCE and never
      // re-read activeId/sessionIdRef afterward, so reactivating a
      // DIFFERENT session mid-stream wouldn't confuse THEIR own closures
      // (they'd keep correctly targeting their original session), but it
      // would desynchronize the visible transcript -- still being updated
      // for the original session -- from whatever the header/sidebar now
      // report as active, with nothing ever reloading messages for the new
      // one. This only ever gates the mismatch-supersession branch below,
      // never noSessionActiveYet: a caller activating the very first
      // session for a blank chat may itself have already set
      // streamingRef.current before its own ensureSession() call resolves,
      // and that first-ever activation must still succeed.
      //
      // Deliberately keyed on the CONCRETE session id (streamingSessionIdRef
      // / each upload target's own sessionId), not the caller-agnostic
      // streamingRef.current/activeUploadCountRef.current booleans: those
      // flip on before the setting caller itself has a session id (send()
      // marks streamingRef.current synchronously before calling
      // ensureSession() for its OWN first session), so a same-call read
      // would misreport "the active session is in use" for a session that
      // doesn't even exist yet. Comparing concrete ids means this can only
      // ever match a DIFFERENT, already-resolved call's real target --
      // never this invocation's own not-yet-known id.
      const currentSessionInUse =
        sessionIdRef.current !== null &&
        (streamingSessionIdRef.current === sessionIdRef.current ||
          Array.from(uploadTargetsRef.current.values()).some(
            (target) => target.sessionId === sessionIdRef.current,
          ));
      // currentSessionInUse only ever reflects activity literally still IN
      // FLIGHT at this exact instant -- it goes false again the moment a
      // stream/upload finishes, even though the session's real content stays
      // fully displayed. consumedSessionIdRef (see its declaration) is the
      // STICKY counterpart: once ANY real content has ever been committed to
      // sessionIdRef.current -- a finished or still-running send, a
      // finished or still-running upload, a voice-turn persist, or a full
      // selectSession() navigation -- it must stay protected from
      // settingsMismatch for as long as it remains the active session,
      // regardless of whether something happens to be actively streaming at
      // the exact moment a differently-keyed competitor's mismatch check
      // runs. Without this, a late-resolving, differently-keyed creation
      // could supersede a session the instant its stream/upload/persist
      // completes (or before one has even started for a silently-viewed
      // pre-existing conversation), silently patching activeId/
      // sessionIdRef.current to a new session while the old one's real,
      // already-displayed transcript stays on screen -- the mismatch path
      // never reloads messages/documents the way selectSession's full
      // transition does.
      const activeSessionConsumed =
        sessionIdRef.current !== null &&
        sessionIdRef.current === consumedSessionIdRef.current;
      // At most one *eligible* caller sharing this entry ever gets to
      // attempt a cross-key mismatch supersession -- see the
      // mismatchClaimed comment on creatingRef. Gated on eligibleToActivate,
      // not claimed unconditionally: entry.mismatchClaimed lives on the
      // entry shared by every caller under this key, and each caller's own
      // continuation resumes in whatever microtask order the shared
      // creation happens to settle in -- NOT in eligibility order. An
      // already-ineligible caller (stillCurrentSelection or stillWanted
      // false -- e.g. Voice Live already discarded via "Stop waiting")
      // running first must never be able to burn the entry's one-shot
      // claim ahead of a second, genuinely eligible caller sharing the same
      // entry (e.g. a plain send/upload under identical settings): doing so
      // would silently deny that second caller its own correct
      // settingsMismatch check and strand it on the stale, already-active
      // session. Only a caller that could actually act on the result if it
      // wins ever consumes the claim; an ineligible caller running first
      // leaves it available for whichever eligible caller checks next.
      const canClaimMismatch = eligibleToActivate && !entry.mismatchClaimed;
      if (canClaimMismatch) {
        entry.mismatchClaimed = true;
      }
      // entry.sequence > activeActivationSequenceRef.current is what
      // actually decides "is this challenger genuinely later than whoever
      // is currently active" -- see the sequence comment on creatingRef and
      // the activeActivationSequenceRef comment. Without it, two
      // differently-keyed intents whose underlying network calls settle
      // within the same microtask-flush batch could have their ACTIVATION
      // code interleave: an OLDER (lower-sequence) intent's mismatch check
      // can run and complete BEFORE a NEWER (higher-sequence) intent's own
      // caller has finished recording itself as the real, in-flight
      // consumer (e.g. one `await` hop still separates a resolved
      // ensureSession() call from send() actually setting
      // streamingSessionIdRef.current), so currentSessionInUse alone can
      // still read false at that exact instant. Comparing sequence numbers
      // instead settles "who's really later" from an immutable fact
      // recorded synchronously when each entry was first created, entirely
      // independent of how the two calls' promise chains happen to
      // interleave afterward.
      const settingsMismatch =
        canClaimMismatch &&
        !noSessionActiveYet &&
        !currentSessionInUse &&
        !activeSessionConsumed &&
        activeIntentKeyRef.current !== intentKey &&
        entry.sequence > activeActivationSequenceRef.current;
      if (eligibleToActivate && (noSessionActiveYet || settingsMismatch)) {
        sessionIdRef.current = id;
        activeIntentKeyRef.current = intentKey;
        activeActivationSequenceRef.current = entry.sequence;
        if (entry.consumerClaimed) {
          consumedSessionIdRef.current = id;
        }
        activateDraft(id);
        setSystemPrompt(systemPrompt);
        setActiveId(id);
        setActiveOwnerKey(
          owner.isCurrent() && deletionOwnerRef.current === owner ? owner.key : null,
        );
        // See markConsumedIfOwning above: marked in this SAME synchronous
        // block, atomically with activation. Voice's own initial call
        // (which DOES supply isStillWanted) deliberately does NOT get
        // marked here: it only obtains a session id to start the realtime
        // connection, its real content lands later via a separate
        // persistVoiceConversation() call that marks consumption itself,
        // and it must stay supersedable by a genuinely later,
        // differently-keyed send/upload in the meantime -- see the
        // "streams a real send()... superseding a concurrent voice-shaped
        // session" test, which this must not break.
        return markConsumedIfOwning(id);
      }
      // A *different*, concurrently-running intent -- its own creatingRef
      // entry, since it had different settings and/or a different selection
      // generation -- may have already become the active session while this
      // caller's own creation was in flight (regardless of resolution
      // order: whichever intent was actually ISSUED last, by sequence, if
      // its settings genuinely differ from what's currently active, wins
      // activation above; a same-key resolution never displaces anything).
      // Unconditionally returning THIS creation's own id here would hand
      // the caller a real, backend-persisted, but never-activated/never-
      // shown session -- a send/upload/voice-turn append would then
      // silently write into a conversation nobody can see. Falling back to
      // whatever id IS current instead means every caller converges on the
      // one conversation actually on screen: send/upload (which never
      // supply isStillWanted, and can't have their generation change mid-
      // flight since navigation is blocked while they're pending) always
      // get either their own session or this safe fallback. Voice, the
      // only caller whose own stillWanted can be false, independently
      // re-checks that identical condition before acting on any result
      // (persist/finish in InlineVoiceLive.tsx), so it safely ignores
      // whatever id comes back once it's no longer wanted. If nothing has
      // activated at all yet (this call's own activation was declined and
      // no other intent has settled either), fall back to this creation's
      // own id exactly as before. A send/upload caller reaching this branch
      // (this entry either shares the SAME key as whatever already
      // activated -- e.g. it joined a voice-first shared creation that
      // already won activation under identical settings -- or lost a
      // cross-key race to something else) is, exactly like the activation
      // branch above, about to immediately consume whichever id comes back
      // for real content: mark it via markConsumedIfOwning too, or the
      // exact same microtask-gap supersession race closed above reopens
      // here instead, via this fallback path.
      return markConsumedIfOwning(sessionIdRef.current ?? id);
    },
    [
      chatPilotCompatibilityEnabled,
      computeSessionIntentKey,
      activateDraft,
      draftDefaults,
      owner,
      selectedModel,
      systemPrompt,
    ],
  );

  // Lets voice's "Stop waiting" release its OWN pending session creation
  // immediately instead of waiting out SESSION_CREATION_TIMEOUT_MS.
  // Identity-safe: targets exactly the {entry, token} pair captured in
  // voiceWaiterRef when voice's own ensureSession(isStillWanted) call
  // joined or created that entry (see the voiceWaiterRef and waiters
  // comments on creatingRef) -- never a freshly recomputed intentKey. A key
  // recomputed from CURRENT settings at the moment this button is clicked
  // can silently drift from what voice's own call actually used if the user
  // edited settings (e.g. the system prompt) after voice started creating
  // but without navigating away: recomputing would then either (a) fail to
  // match voice's own still-live entry at all (a false negative -- "Stop
  // waiting" silently no-ops, leaving voice's real creation running
  // uncancelled), or (b) coincidentally match a DIFFERENT, entirely
  // unrelated entry that happens to share the now-current key -- e.g. a
  // typed send fired after the settings changed -- and wrongly abort THAT
  // caller's healthy creation instead (a false positive). Capturing the
  // exact reference voice actually joined avoids both failure modes
  // entirely.
  //
  // A no-op if voiceWaiterRef is empty: nothing pending to abandon, either
  // because voice never started a creation, or because its own
  // ensureSession() call already settled (success, failure, or a prior
  // abandon) and cleared this ref in its own `finally`.
  //
  // Removing voice's own token from entry.waiters (rather than clearing the
  // whole entry outright) is what makes this safe even when the entry is
  // shared: a concurrent, unrelated send()/upload()/other voice attempt may
  // also be relying on the exact same in-flight request (ensureSession
  // dedupes ANY callers whose settings/generation produce the same key, not
  // just voice's own). The underlying request -- and the shared cache slot,
  // so no FUTURE caller joins a soon-to-be-aborted entry -- is only
  // actually torn down once removing this token leaves the set empty,
  // meaning nobody else is left waiting on it; otherwise it's left running
  // exactly as before, and those other callers still resolve normally (or
  // evict/retry on their own if the bound eventually trips).
  const abandonPendingSessionCreation = useCallback(() => {
    const waiter = voiceWaiterRef.current;
    if (!waiter) return;
    voiceWaiterRef.current = null;
    const { entry, token } = waiter;
    entry.waiters.delete(token);
    if (entry.waiters.size === 0) {
      entry.controller.abort();
      if (creatingRef.current === entry) {
        creatingRef.current = null;
        setSessionCreationPending(false);
      }
    }
  }, []);

  const runUpload = useCallback(
    async (uploadId: string) => {
      const target = uploadTargetsRef.current.get(uploadId);
      if (!target) return;
      setError(null);
      setUploading(true);
      setUploads((current) =>
        current.map((item) =>
          item.id === uploadId ? { ...item, status: "uploading", error: undefined } : item,
        ),
      );
      try {
        const capabilities = attachmentCapabilities;
        if (!capabilities) {
          throw new Error("Attachment capabilities are unavailable.");
        }
        const sid = target.sessionId ?? await ensureSession();
        target.sessionId = sid;
        // A queued upload targeting this session is real, user-visible
        // activity -- see consumedSessionIdRef -- so it must stick even
        // after the upload finishes and uploadTargetsRef's real-time entry
        // for it is gone.
        consumedSessionIdRef.current = sid;
        setUploads((current) =>
          current.map((item) =>
            item.id === uploadId ? { ...item, sessionId: sid } : item,
          ),
        );
        const isCurrent = () =>
          isCurrentSessionGeneration(
            sid,
            target.selectionGeneration,
            sessionIdRef.current,
            selectionGenerationRef.current,
          );
        if (!isCurrent()) {
          uploadTargetsRef.current.delete(uploadId);
          setUploads((current) => current.filter((item) => item.id !== uploadId));
          return;
        }
        const result = await performBoundUpload({
          capabilities,
          sessionId: sid,
          file: target.file,
          isCurrent,
          uploadLibrary: api.uploadLibraryDocument,
          associateLibrary: api.associateLibraryDocument,
          uploadSession: api.uploadDocument,
          onAssociating: () =>
            setUploads((current) =>
              current.map((item) =>
                item.id === uploadId ? { ...item, status: "associating" } : item,
              ),
            ),
        });
        if (!result || !isCurrent() || removedSessionIdsRef.current.has(sid)) {
          uploadTargetsRef.current.delete(uploadId);
          setUploads((current) => current.filter((item) => item.id !== uploadId));
          return;
        }
        if (result.path === "library") {
          setLibraryDocs((prev) => [
            ...prev.filter((item) => item.id !== result.document.id),
            result.document,
          ]);
          sessionListGenerationRef.current += 1;
          setSessions((current) =>
            current.map((item) =>
              item.id === result.session.id ? result.session : item,
            ),
          );
        } else {
          setDocuments((prev) => [
            ...prev.filter((item) => item.id !== result.document.id),
            result.document,
          ]);
        }
        uploadTargetsRef.current.delete(uploadId);
        setUploads((current) => current.filter((item) => item.id !== uploadId));
        setInspectorVersion((value) => value + 1);
      } catch (e) {
        const message = (e as Error).message;
        const targetSession = uploadTargetsRef.current.get(uploadId)?.sessionId;
        if (targetSession === sessionIdRef.current) {
          setError(message);
          setUploads((current) =>
            current.map((item) =>
              item.id === uploadId
                ? { ...item, status: "failed", error: message }
                : item,
            ),
          );
        }
      }
    },
    [attachmentCapabilities, ensureSession],
  );

  const queueUpload = useCallback(
    (uploadId: string): Promise<void> => {
      activeUploadCountRef.current += 1;
      setUploading(true);
      const next = uploadChainRef.current.then(async () => {
        try {
          await runUpload(uploadId);
        } finally {
          activeUploadCountRef.current = Math.max(
            0,
            activeUploadCountRef.current - 1,
          );
          setUploading(activeUploadCountRef.current > 0);
        }
      });
      uploadChainRef.current = next.catch(() => {});
      return next;
    },
    [runUpload],
  );

  const uploadDocument = useCallback(
    async (file: File) => {
      const id =
        typeof crypto.randomUUID === "function"
          ? crypto.randomUUID()
          : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      uploadTargetsRef.current.set(id, {
        file,
        sessionId: sessionIdRef.current,
        selectionGeneration: selectionGenerationRef.current,
      });
      setUploads((current) => [
        ...current,
        {
          id,
          filename: file.name,
          status: "queued",
          sessionId: sessionIdRef.current,
        },
      ]);
      await queueUpload(id);
    },
    [queueUpload],
  );

  const retryUpload = useCallback(
    (uploadId: string) => {
      const target = uploadTargetsRef.current.get(uploadId);
      if (!target || target.sessionId !== sessionIdRef.current) return;
      target.selectionGeneration = selectionGenerationRef.current;
      void queueUpload(uploadId);
    },
    [queueUpload],
  );

  const dismissUpload = useCallback((uploadId: string) => {
    uploadTargetsRef.current.delete(uploadId);
    setUploads((current) => current.filter((item) => item.id !== uploadId));
  }, []);

  // Recent text-chat turns handed to Voice Live so a live session opens with the
  // conversation's context (the hook caps how much it actually replays). System
  // turns are excluded; empties are dropped.
  const voiceHistory = useMemo<VoiceTurnInput[]>(
    () =>
      replayableMessages(messages)
        .filter((m) => m.role !== "system" && m.content.trim())
        .map((m) => ({ role: m.role as "user" | "assistant", text: m.content })),
    [messages],
  );

  // Persist a finished Voice Live exchange back into the shared session so voice
  // turns land in the text transcript and the user can keep typing in the same
  // conversation. Lazily creates the session if the live chat was the first turn.
  //
  // isStillValid is re-checked by the caller (InlineVoiceLive) right after the
  // backend append resolves -- it reports false once this exact voice attempt
  // has been discarded or superseded by a newer cycle. The append itself is
  // never aborted (a save already in flight keeps running server-side), but
  // every client-side commit derived from its result -- messages, inspector
  // version, the post-append refetch/reconcile -- is gated on both that
  // predicate and the same session-generation check used elsewhere (selectSession/
  // ensureSession), so a stale attempt can never splice old voice turns into a
  // conversation the user has since discarded, restarted, or navigated away from
  // and back to.
  const persistVoiceConversation = useCallback(
    async (
      sessionId: string,
      conversationId: string,
      turns: VoiceTurnInput[],
      isStillValid: () => boolean,
    ) => {
      if (turns.length === 0) return;
      const capturedGeneration = selectionGenerationRef.current;
      if (
        sessionIdRef.current !== sessionId ||
        !isStillValid()
      ) return;
      // The append itself is never aborted -- see the comment on this
      // function's declaration -- so once turns.length > 0 is confirmed,
      // real backend content for sessionId WILL be committed regardless of
      // any later discard. Mark it consumed synchronously, before the
      // await, so no differently-keyed competitor's mismatch check can ever
      // observe a window where this session looks unconsumed merely
      // because the append hasn't resolved yet.
      consumedSessionIdRef.current = sessionId;
      const isCurrent = () =>
        isCurrentSessionGeneration(
          sessionId,
          capturedGeneration,
          sessionIdRef.current,
          selectionGenerationRef.current,
        ) && isStillValid();
      const created = await api.appendVoiceTurns(
        sessionId,
        conversationId,
        turns,
      );
      if (isCurrent()) {
        setMessages((previous) => {
          const createdIds = new Set(created.map((message) => message.id));
          return [
            ...previous.filter((message) => !createdIds.has(message.id)),
            ...created,
          ];
        });
        setInspectorVersion((value) => value + 1);
      }
      void Promise.allSettled([
        api.listMessages(sessionId).then((fresh) => {
          if (isCurrent()) {
            setMessages((previous) => reconcileMessages(previous, fresh));
          }
        }),
        refreshSessions(),
      ]);
    },
    [refreshSessions],
  );

  const realtimeModelList = useMemo(
    () => realtimeModels(models, voiceProviderConfig?.openaiRealtimeProtocol ?? "preview"),
    [models, voiceProviderConfig?.openaiRealtimeProtocol],
  );
  const authorizedVoiceProviders = useMemo(
    () => resolveAuthorizedVoiceProviders(voiceProviderConfig),
    [voiceProviderConfig],
  );
  const voiceProviders = authorizedVoiceProviders.providers;
  const avatarRequired = voiceProviderConfig?.avatarRequired === true;
  const voiceLiveEnabled = Boolean(
    voiceLiveConfig.enabled &&
      (!voiceLiveConfig.avatarRequired || avatarRequired) &&
      (!avatarRequired || photoAvatarsEnabled) &&
      authorizedVoiceProviders.defaultProviderId &&
      voiceProviders.some(
        (provider) =>
          provider.selectionMode === "managed_model_catalog" ||
          realtimeModelList.length > 0,
      ),
  );
  const voiceToolsAvailable = voiceLiveEnabled && voiceLiveConfig.toolsAvailable &&
    voiceProviderConfig?.toolsAvailable !== false;
  const voicePrefsResolved = useMemo(
    () => {
      if (!authorizedVoiceProviders.defaultProviderId) {
        return {
          ...normalizeVoicePreferences(voicePrefs),
          tools: false,
        };
      }
      return sanitizeVoicePreferencesForProviders(
        voicePrefs,
        voiceProviders,
        new Set(realtimeModelList.map((model) => model.id)),
        realtimeModelList[0]?.id ?? null,
        voiceToolsAvailable,
        authorizedVoiceProviders.defaultProviderId,
        hasSavedVoicePrefs || Boolean(draft.voice),
      );
    },
    [
      authorizedVoiceProviders.defaultProviderId,
      hasSavedVoicePrefs,
      draft.voice,
      realtimeModelList,
      voiceToolsAvailable,
      voicePrefs,
      voiceProviders,
    ],
  );
  const currentVoiceAgent = useMemo(() => {
    const enabled = new Set(
      agents.filter((agent) => agent.enabled).map((agent) => agent.name),
    );
    for (let i = messages.length - 1; i >= 0; i--) {
      const agent = messages[i].agent;
      if (
        messages[i].role === "assistant" &&
        agent &&
        enabled.has(agent)
      ) {
        return agent;
      }
    }
    return null;
  }, [agents, messages]);

  const enabledAgentNames = useMemo(
    () => new Set(agents.filter((a) => a.enabled).map((a) => a.name)),
    [agents],
  );
  // The explicit pick (agent/model) wins when it is still valid; otherwise the
  // active chat's current agent / the catalog default. Switching the active
  // chat agent never overwrites a stored explicit pick — this is re-derived
  // from the unchanged stored value on every render, so a stale pick resumes
  // automatically once it becomes valid again (e.g. the agent is re-enabled).
  const effectiveVoiceAgent = resolveEffectiveAgent(
    voicePrefsResolved.explicitAgent,
    enabledAgentNames,
    currentVoiceAgent,
  );
  const effectiveVoiceModel =
    voicePrefsResolved.provider === "speech_voice_live"
      ? voicePrefsResolved.speechModel
      : voicePrefsResolved.model;
  const effectiveVoiceRegion =
    voicePrefsResolved.provider === "azure_openai"
      ? providerModelRegion(realtimeModelList, effectiveVoiceModel)
      : null;
  const activeVoiceProvider =
    voiceProviders.find((provider) => provider.id === voicePrefsResolved.provider) ??
    voiceProviders[0];
  const activeVoiceVoice =
    voicePrefsResolved.provider === "speech_voice_live"
      ? voicePrefsResolved.speech.voice
      : voicePrefsResolved.voice;
  // Owned photo avatars for Speech Voice Live: offered only while the photo
  // avatar /config is enabled and available and the avatar is usable. The relay
  // re-checks everything on every connection; this is visibility only.
  const speechVoiceOffered =
    voiceLiveEnabled && voiceProviders.some((provider) => provider.id === "speech_voice_live");
  const liveAvatarChoices = useLiveAvatarChoices(
    owner.key,
    photoAvatarsEnabled && speechVoiceOffered,
    liveAvatarRefresh,
  );
  const avatarVideoSupported = useSyncExternalStore(
    subscribeAvatarVideoSupport,
    supportsAvatarVideo,
    () => false,
  );
  const requestedLiveAvatarId =
    voicePrefs.provider === "speech_voice_live" ? voicePrefs.speechAvatarId : null;
  const selectedLiveAvatar =
    voicePrefsResolved.provider === "speech_voice_live"
      ? liveAvatarChoices.avatars.find(
          (candidate) => candidate.id === requestedLiveAvatarId,
        ) ?? null
      : null;
  const selectedLiveAvatarId = selectedLiveAvatar?.id ?? null;
  const selectedLiveAvatarLabel =
    selectedLiveAvatar?.disclosure?.label?.trim() || liveAvatarChoices.disclosureLabel;
  const liveAvatarSelection = useMemo(
    () =>
      selectedLiveAvatarId
        ? { id: selectedLiveAvatarId, label: selectedLiveAvatarLabel }
        : null,
    [selectedLiveAvatarId, selectedLiveAvatarLabel],
  );

  const authorizedVoiceLiveConfig = useMemo(
    () => ({ ...voiceLiveConfig, enabled: voiceLiveEnabled, toolsAvailable: voiceToolsAvailable, avatarRequired }),
    [voiceLiveConfig, voiceLiveEnabled, voiceToolsAvailable, avatarRequired],
  );
  const inlineVoice = useInlineVoiceLive({
    config: authorizedVoiceLiveConfig,
    providerId: voicePrefsResolved.provider,
    model: effectiveVoiceModel,
    region: effectiveVoiceRegion,
    voice: activeVoiceVoice,
    agent: effectiveVoiceAgent,
    agents,
    history: voiceHistory,
    settings: voicePrefsResolved.settings,
    speechSettings: voicePrefsResolved.speech,
    tools: voiceToolsAvailable && voicePrefsResolved.tools,
    avatar: liveAvatarSelection,
    activeSessionId: activeId,
    ensureSession,
    abandonPendingSessionCreation,
    persistConversation: persistVoiceConversation,
  });
  // Session/chat navigation is blocked only while there is voice data that
  // would actually be lost — an open mic with no exchanges yet never blocks a
  // switch (see useInlineVoiceLive.hasUnsavedTurns).
  const voiceExitLocked = inlineVoice.exitLocked;
  const voiceSelectionLocked = inlineVoice.active || inlineVoice.saving || voiceExitLocked;
  const avatarVoiceUseDisabledReason = !speechVoiceOffered
    ? "Live avatars need Azure Speech Voice Live, which isn't available in this deployment."
    : !inlineVoice.supported
      ? "Live voice isn't supported in this browser."
      : !avatarVideoSupported
        ? avatarRequired ? "This browser can't play avatar video."
          : "This browser can't play avatar video. Choose Voice only to continue without an avatar."
        : inlineVoice.active
          ? "End the current voice session before choosing an avatar."
          : inlineVoice.saving || voiceExitLocked || inlineVoice.persistenceError
            ? "Finish saving the voice transcript before choosing an avatar. Use Retry saving or Stop waiting below."
            : null;
  const avatarStartBlockedReason = requestedLiveAvatarId === null
    ? avatarRequired ? "Choose a ready avatar before starting live voice." : null
    : !photoAvatarsEnabled
      ? "Photo avatars are unavailable for this account."
      : avatarVoiceUseDisabledReason
        ?? (liveAvatarChoices.loading
          ? "Checking your avatar before starting..."
          : liveAvatarChoices.error
            ?? (!selectedLiveAvatar
              ? avatarRequired ? "This avatar is no longer ready or available. Choose another avatar."
                : "This avatar is no longer ready or available. Choose another avatar or Voice only."
              : null));
  // A newer deployed web build blocks new live sessions (any provider, with or
  // without an avatar) until the page is reloaded; a running session continues.
  const staleBuild = useStaleWebBuild();
  const voiceStartBlockedReason = staleBuild ? STALE_BUILD_VOICE_REASON : avatarStartBlockedReason;
  const startVoice = inlineVoice.start;
  const startInlineVoice = useCallback(() => {
    if (voiceStartBlockedReason) {
      setError(voiceStartBlockedReason);
      return;
    }
    startVoice();
  }, [voiceStartBlockedReason, startVoice]);
  const usePhotoAvatarInVoice = useCallback((avatar: PhotoAvatar) => {
    if (!owner.isCurrent()) return;
    if (avatarVoiceUseDisabledReason || !photoAvatarsEnabled || !avatar.usable || avatar.status !== "ready") {
      setError(avatarVoiceUseDisabledReason ?? "This avatar isn't available for live use.");
      return;
    }
    updateVoicePrefs({
      ...voicePrefsResolved, provider: "speech_voice_live", speechAvatarId: avatar.id,
    });
    setLiveAvatarFocusRequest((count) => count + 1);
    closePhotoAvatarGallery();
  }, [
    avatarVoiceUseDisabledReason, closePhotoAvatarGallery, owner,
    photoAvatarsEnabled, updateVoicePrefs, voicePrefsResolved,
  ]);
  // Sidebar navigation is hard-disabled (not just soft-gated like the upload
  // lock) while streaming or while voice data is unsaved, so a plain
  // `disabled` attribute leaves users with no idea why the button won't
  // respond or how to get out. Surface the reason — and, for the voice case,
  // the recovery path (Retry saving/Stop waiting in the voice status bar) — via a
  // visible, aria-describedby-linked hint on those controls (Sidebar renders
  // its own shared hint; the header's standalone EditableSessionTitle gets
  // its own copy below via headerLockReasonId, since it lives outside the
  // Sidebar's DOM subtree and can't reference an id from there).
  const ownerBlocked = activeId !== null && (activeOwnerKey === null || activeOwnerKey !== owner.key);
  const video = useVideoCatalog(owner, chatPilotCompatibilityEnabled);
  const creatingVideo = draft.task === "Video" && video.catalog !== null && !voiceSelectionLocked;
  // A followed `#/video` link opens the composer's Video task, under the same
  // conditions as choosing Video yourself; without video it stays plain chat.
  // The catalog is per account, so waiting for it also keeps the request until
  // the signed-in account's draft exists.
  const handledVideoTaskRequest = useRef(0);
  useEffect(() => {
    if (videoTaskRequest === handledVideoTaskRequest.current || !video.catalog) return;
    handledVideoTaskRequest.current = videoTaskRequest;
    if (!ownerBlocked && !voiceSelectionLocked) updateDraft({ task: "Video" });
  }, [videoTaskRequest, video.catalog, ownerBlocked, voiceSelectionLocked, updateDraft]);
  const reviewBlocked = ownerBlocked ? "Reopen this conversation to confirm ownership."
    : visibleToolApprovals.length
      ? "Resolve the pending tool approval before starting another task."
      : null;
  const { pending, run } = useComposerRun({
    owner,
    blocked: chatPilotCompatibilityEnabled || Boolean(reviewBlocked || draft.uncertain) ||
      voiceSelectionLocked || uploading || sessionLoading || approvalBusy || sessionCreationPending,
    ensureSession,
    begin: () => {
      if (!isLiveOwner(owner) || streamingRef.current || settingsPendingRef.current ||
        activeUploadCountRef.current || sessionIdRef.current !== activeId) return null;
      const generation = ++turnGenerationRef.current;
      const selection = selectionGenerationRef.current;
      const signOut = signOutGenerationRef.current;
      clearReconciliationTimers();
      streamingRef.current = true;
      return {
        current: () => mountedRef.current && isLiveOwner(owner) && selectionGenerationRef.current === selection &&
          signOutGenerationRef.current === signOut && turnGenerationRef.current === generation,
        release: () => {
          if (turnGenerationRef.current === generation) streamingRef.current = false;
        },
      };
    },
    accept: (id, created, start) => {
      if (sessionIdRef.current !== id || removedSessionIdsRef.current.has(id)) return;
      if (start !== undefined) recordResultClocks(created, start);
      setMessages((previous) => reconcileMessages(previous, created));
      setInspectorVersion((value) => value + 1);
      void refreshSessions(() => isLiveOwner(owner));
    },
    update: updateDraft,
    report: setError,
  });
  const chatBusy = streaming || pending !== null;
  const sidebarDisabledReason = chatBusy
    ? "Wait for the current reply to finish generating."
    : voiceExitLocked
      ? inlineVoice.active
        ? LIVE_SESSION_LOCK_REASON
        : "Finish saving the voice transcript before switching conversations. Use \u201cRetry saving\u201d or \u201cStop waiting\u201d in the voice status bar below."
      : undefined;
  const headerLockReasonId = useId();
  const deletedVoiceSessionId = inlineVoice.boundSessionId;
  const stopDeletedVoice = inlineVoice.stop;
  const discardDeletedVoice = inlineVoice.discardPersistence;
  useLayoutEffect(() => {
    voiceNavigationLockedRef.current = voiceExitLocked;
    voiceActiveRef.current = inlineVoice.active;
    voiceStopRef.current = inlineVoice.stop;
    discardDeletedVoiceRef.current = (id) => {
      if (deletedVoiceSessionId !== id) return;
      stopDeletedVoice();
      discardDeletedVoice();
    };
  }, [deletedVoiceSessionId, discardDeletedVoice, inlineVoice.active, inlineVoice.stop, stopDeletedVoice, voiceExitLocked]);
  useEffect(() => {
    if (!voiceExitLocked) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [voiceExitLocked]);
  // The new-version banner never reloads by itself. Its Reload waits while a
  // reload would end a live call, drop an unsaved transcript, cut off a reply or
  // abandon an upload, and confirms before clearing an unsent message.
  const reloadBlockedReason = inlineVoice.active
    ? "Reload after your voice session ends."
    : inlineVoice.saving || voiceExitLocked || inlineVoice.persistenceError
      ? "Reload after the voice transcript is saved."
      : chatBusy
        ? "Reload when the reply finishes."
        : uploading
          ? "Reload when your uploads finish."
          : null;
  const composerDraftRef = useRef(false);
  // The account under which the unsent message was started; kept until the
  // composer is emptied so Try it in chat never prefixes another account's text.
  const [composerDraftOwnerKey, setComposerDraftOwnerKey] = useState<string | null>(null);
  const onComposerDraftChange = useCallback((hasDraft: boolean) => {
    composerDraftRef.current = hasDraft;
    setComposerDraftOwnerKey((current) => (hasDraft ? current ?? deletionOwnerRef.current.key : null));
  }, []);
  const tryAgentOwnerConflict =
    composerDraftOwnerKey !== null && composerDraftOwnerKey !== owner.key
      ? "Your unsent chat message was started under a different account. Switch back to that account or clear the message before trying this agent."
      : activeId !== null && activeOwnerKey === null
        ? "The open conversation hasn't been confirmed for this account. Open one of your conversations or start a new chat before trying this agent."
        : activeId !== null && activeOwnerKey !== owner.key
        ? "The open conversation belongs to a different account. Start a new chat before trying this agent."
        : null;
  const reloadForNewVersion = useCallback(() => {
    if (
      (composerDraftRef.current || hasDrafts) &&
      !window.confirm("Reload now? The message you haven't sent will be cleared.")
    ) {
      return;
    }
    reloadPage();
  }, [hasDrafts]);
  const discardVoicePersistence = inlineVoice.discardPersistence;
  const prepareSignOut = useCallback((): boolean => {
    const consequences: string[] = [];
    if (streamingRef.current) consequences.push("stop the current response");
    if (voiceNavigationLockedRef.current) {
      consequences.push("discard the unsaved voice transcript");
    }
    if (
      consequences.length > 0 &&
      !window.confirm(
        `Sign out now? This will ${consequences.join(" and ")}.`,
      )
    ) {
      return false;
    }
    signOutGenerationRef.current += 1;
    deletionRequestsRef.current.clear();
    cleanupRunsRef.current.clear();
    setDeletionView(null);
    setDeletionNotice(null);
    setDeleting(null);
    setDeletionFeedback(null);
    const pendingCreation = creatingRef.current;
    creatingRef.current = null;
    setSessionCreationPending(false);
    pendingCreation?.controller.abort();
    abortRef.current?.();
    abortRef.current = null;
    streamingRef.current = false;
    streamingSessionIdRef.current = null;
    setStreaming(false);
    setSessionLoading(false);
    clearReconciliationTimers();
    abandonPendingSessionCreation();
    if (voiceActiveRef.current) voiceStopRef.current();
    if (voiceNavigationLockedRef.current) discardVoicePersistence();
    return true;
  }, [
    abandonPendingSessionCreation,
    clearReconciliationTimers,
    discardVoicePersistence,
  ]);

  // Props for the compact inline Voice settings disclosure (agent, realtime
  // model, voice, governed tools, advanced session settings). Built once here
  // so both the labels (which need the live catalog/agent list) and the
  // persisted picks stay in one place; Composer only adds the transient
  // `locked` flag (derived from the live connection's own status).
  const voiceSettingsProps = useMemo(
    () =>
      activeVoiceProvider
        ? {
            agents,
            providers: voiceProviders.map((provider) => ({
              id: provider.id,
              displayLabel: provider.displayLabel,
              description: provider.description,
            })),
            provider: voicePrefsResolved.provider,
            onProviderChange: (nextProvider: VoicePreferences["provider"]) =>
              updateVoicePrefs({ ...voicePrefsResolved, provider: nextProvider }),
            activeProvider: activeVoiceProvider,
            openaiRealtimeProtocol: voiceProviderConfig?.openaiRealtimeProtocol,
            defaultAgentLabel: currentVoiceAgent
              ? `Current chat agent (${
                  agents.find((a) => a.name === currentVoiceAgent)?.displayName ??
                  currentVoiceAgent
                })`
              : "Current chat agent (generic assistant)",
            explicitAgent: voicePrefsResolved.explicitAgent,
            onAgentChange: (nextAgent: string | null) =>
              updateVoicePrefs({ ...voicePrefsResolved, explicitAgent: nextAgent }),
            models: realtimeModelList.map((m) => ({
              id: m.id,
              displayName: m.displayName,
            })),
            defaultModelLabel: realtimeModelList[0]
              ? `Default (${realtimeModelList[0].displayName})`
              : "Default",
            explicitModel: voicePrefsResolved.model,
            onModelChange: (nextModel: string | null) =>
              updateVoicePrefs({ ...voicePrefsResolved, model: nextModel }),
            speechModel: voicePrefsResolved.speechModel,
            onSpeechModelChange: (nextModel: string) =>
              updateVoicePrefs({ ...voicePrefsResolved, speechModel: nextModel }),
            voice: activeVoiceVoice,
            onVoiceChange: (nextVoice: string) =>
              voicePrefsResolved.provider === "speech_voice_live"
                ? updateVoicePrefs({
                    ...voicePrefsResolved,
                    speech: { ...voicePrefsResolved.speech, voice: nextVoice },
                  })
                : updateVoicePrefs({
                    ...voicePrefsResolved,
                    voice: nextVoice as VoicePreferences["voice"],
                  }),
            toolsAvailable: voiceToolsAvailable,
            tools: voicePrefsResolved.tools,
            onToolsChange: (nextTools: boolean) =>
              updateVoicePrefs({ ...voicePrefsResolved, tools: nextTools }),
            settings: voicePrefsResolved.settings,
            onSettingsChange: (nextSettings: VoicePreferences["settings"]) =>
              updateVoicePrefs({ ...voicePrefsResolved, settings: nextSettings }),
            speechSettings: voicePrefsResolved.speech,
            onSpeechSettingsChange: (nextSpeech: VoicePreferences["speech"]) =>
              updateVoicePrefs({ ...voicePrefsResolved, speech: nextSpeech }),
            avatarChoices: liveAvatarChoices.avatars.map((candidate) => ({
              id: candidate.id,
              displayName: candidate.displayName,
            })),
            avatarId: requestedLiveAvatarId,
            avatarRequired,
            onAvatarChange: (nextAvatar: string | null) =>
              updateVoicePrefs({ ...voicePrefsResolved, speechAvatarId: nextAvatar }),
            avatarVideoSupported,
            onOpenPhotoAvatars: photoAvatarsEnabled ? openAvatarsPage : undefined,
            onReset: () =>
              updateVoicePrefs(
                voicePrefsResolved.provider === "speech_voice_live"
                  ? {
                      ...voicePrefsResolved,
                      speechModel: DEFAULT_SPEECH_MODEL_ID,
                      settings: {
                        ...voicePrefsResolved.settings,
                        playbackProfile: DEFAULT_VOICE_PREFERENCES.settings.playbackProfile,
                      },
                      speech: DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
                    }
                  : {
                      ...voicePrefsResolved,
                      voice: DEFAULT_VOICE_PREFERENCES.voice,
                      model: null,
                      settings: DEFAULT_VOICE_PREFERENCES.settings,
                    },
              ),
          }
        : undefined,
    [
      agents,
      currentVoiceAgent,
      realtimeModelList,
      activeVoiceProvider,
      activeVoiceVoice,
      updateVoicePrefs,
      voicePrefsResolved,
      voiceProviders,
      voiceToolsAvailable,
      voiceProviderConfig?.openaiRealtimeProtocol,
      liveAvatarChoices.avatars,
      requestedLiveAvatarId,
      avatarRequired,
      avatarVideoSupported,
      photoAvatarsEnabled,
      openAvatarsPage,
    ],
  );

  const removeDocument = useCallback(
    async (documentId: string) => {
      if (!activeId) return;
      const capturedSession = activeId;
      const generation = selectionGenerationRef.current;
      const prev = documents;
      // Optimistic removal; restore on failure.
      setDocuments((cur) => cur.filter((d) => d.id !== documentId));
      try {
        await api.deleteDocument(capturedSession, documentId);
      } catch (e) {
        if (
          sessionIdRef.current !== capturedSession ||
          selectionGenerationRef.current !== generation
        ) return;
        setDocuments(prev);
        setError((e as Error).message);
      }
    },
    [activeId, documents],
  );

  // Removing a library chip only detaches it from this conversation. The user's
  // durable library artifact remains intact.
  const removeLibraryDocument = useCallback(
    async (documentId: string) => {
      if (!activeId) return;
      const capturedSession = activeId;
      const generation = selectionGenerationRef.current;
      const prev = libraryDocs;
      setLibraryDocs((cur) => cur.filter((d) => d.id !== documentId));
      try {
        const updated = await api.disassociateLibraryDocument(
          capturedSession,
          documentId,
        );
        if (
          sessionIdRef.current !== capturedSession ||
          selectionGenerationRef.current !== generation
        ) return;
        sessionListGenerationRef.current += 1;
        setSessions((current) =>
          current.map((item) => (item.id === updated.id ? { ...updated, toolConsent: item.toolConsent } : item)),
        );
      } catch (e) {
        if (
          sessionIdRef.current !== capturedSession ||
          selectionGenerationRef.current !== generation
        ) return;
        setLibraryDocs(prev);
        setError((e as Error).message);
      }
    },
    [activeId, libraryDocs],
  );

  useEffect(() => {
    if (chatPilotCompatibilityEnabled) return;
    let cancelled = false;
    api.getImageOptions().then(
      (options) => {
        if (!cancelled) setImageOptions(options);
      },
      () => {
        if (!cancelled) setImageOptions(null);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [chatPilotCompatibilityEnabled, owner]);

  // Append a persisted edit exchange the same way voice turns are merged: the
  // server already stored both messages, so merge them into the view and then
  // reconcile against a fresh read. A response for a conversation the user has
  // since left is dropped from view (it is still in that conversation).
  const handleImageEdited = useCallback(
    (sessionId: string, created: Message[], start: number) => {
      const current = () => isLiveOwner(owner) && sessionIdRef.current === sessionId;
      if (!current()) return;
      recordResultClocks(created, start);
      setMessages((previous) => {
        const createdIds = new Set(created.map((message) => message.id));
        return [
          ...previous.filter((message) => !createdIds.has(message.id)),
          ...created,
        ];
      });
      setInspectorVersion((value) => value + 1);
      void Promise.allSettled([
        api.listMessages(sessionId).then((fresh) => {
          if (current()) {
            setMessages((previous) => reconcileMessages(previous, fresh));
          }
        }),
        refreshSessions(current),
      ]);
    },
    [isLiveOwner, owner, recordResultClocks, refreshSessions],
  );

  const imageEditingAvailable =
    imageOptions?.editingEnabled === true && activeId !== null && !chatBusy;
  const activeLibraryScope = ownerBlocked || sessionLoading ? undefined
    : activeId ? sessions.find((candidate) => candidate.id === activeId)?.libraryDocumentIds
    : draftDefaults.libraryDocumentIds;
  const scopeLabel = activeLibraryScope === undefined ? "Unknown"
    : activeLibraryScope === null ? "All accessible"
    : activeLibraryScope.length ? `${activeLibraryScope.length} selected` : "No library documents";

  // Resolve a clicked chat citation to a ready audio/video library document and
  // open the player at the cited moment.
  //
  // An attested citation carries the span's own `documentId`, so resolution is by
  // identity. Filename matching is the fallback for legacy tokens only (rows
  // written before P1-14), and it is genuinely ambiguous: two ready documents can
  // share a name and the first match wins, which is exactly the defect the span
  // id removes. Best-effort: a miss surfaces a soft error, never throws into the
  // message list.
  const handleCitation = useCallback(
    async (target: CitationTarget) => {
      if (!libraryEnabled || target.ms === null) return;
      const capturedSession = sessionIdRef.current;
      const selectionGeneration = selectionGenerationRef.current;
      const requestGeneration = ++citationRequestGenerationRef.current;
      // Navigation (including A → B → A) and a later citation intent invalidate
      // both success and failure. A cached hit must supersede pending reads too.
      const isCurrent = () => mountedRef.current &&
        requestGeneration === citationRequestGenerationRef.current &&
        isCurrentSessionGeneration(
          capturedSession,
          selectionGeneration,
          sessionIdRef.current,
          selectionGenerationRef.current,
        );
      const ms = target.ms;
      const playable = (d: LibraryDocument) =>
        d.status === "ready" && (d.modality === "audio" || d.modality === "video");
      const resolve = (docs: LibraryDocument[]) =>
        target.documentId
          ? docs.find((d) => d.id === target.documentId && playable(d))
          : docs.find(
              (d) =>
                playable(d) &&
                d.filename.toLowerCase() ===
                  (target.filename ?? "").toLowerCase(),
            );
      let doc = libraryIndexRef.current ? resolve(libraryIndexRef.current) : undefined;
      if (!doc && target.documentId) {
        try {
          const accessible = await api.getLibraryDocument(target.documentId);
          if (!isCurrent()) return;
          doc = playable(accessible) ? accessible : undefined;
          if (doc) {
            libraryIndexRef.current = [
              ...(libraryIndexRef.current ?? []).filter((item) => item.id !== doc?.id),
              doc,
            ];
          }
        } catch {
          if (isCurrent()) setError("Couldn't open the cited media.");
          return;
        }
      } else if (!doc) {
        try {
          const all = await api.listLibraryDocuments();
          if (!isCurrent()) return;
          libraryIndexRef.current = all;
          doc = resolve(all);
        } catch {
          if (isCurrent()) setError("Couldn't open the cited media.");
          return;
        }
      }
      if (!isCurrent()) return;
      if (doc) {
        setCitationTarget({ doc, seekToMs: ms });
      } else {
        setError(
          target.filename
            ? `Couldn't find a playable document named "${target.filename}".`
            : "Couldn't open the cited media.",
        );
      }
    },
    [libraryEnabled],
  );
  // LibraryPanel polling; stops once nothing is in flight.
  useEffect(() => {
    if (!libraryEnabled) return;
    const inFlight = libraryDocs.some(
      (d) =>
        d.status === "pending" ||
        d.status === "stored" ||
        d.status === "analyzing",
    );
    if (!inFlight) return;
    const tracked = new Set(libraryDocs.map((d) => d.id));
    let polling = false;
    let cancelled = false;
    const t = setInterval(async () => {
      if (polling) return;
      polling = true;
      const generation = ++libraryPollGenerationRef.current;
      try {
        const all = await api.listLibraryDocuments();
        if (cancelled || generation !== libraryPollGenerationRef.current) return;
        const byId = new Map(all.map((d) => [d.id, d]));
        const changed = libraryDocs.some((document) => {
          const next = byId.get(document.id);
          return (
            next &&
            keepMonotonicLibraryDocument(document, next).status !== document.status
          );
        });
        setLibraryDocs((prev) =>
          prev.map((document) => {
            const incoming = byId.get(document.id);
            return tracked.has(document.id) && incoming
              ? keepMonotonicLibraryDocument(document, incoming)
              : document;
          }),
        );
        if (changed) setInspectorVersion((value) => value + 1);
      } catch {
        /* best effort: keep the last-known status */
      } finally {
        polling = false;
      }
    }, 3000);
    return () => {
      cancelled = true;
      libraryPollGenerationRef.current += 1;
      clearInterval(t);
    };
  }, [libraryEnabled, libraryDocs]);

  const send = useCallback(
    async (
      content: string,
      restrictions: ChatRequestRestrictions = {},
      approvals?: ToolApprovalDecision[],
      continuation?: PendingToolApprovalPrompt,
    ) => {
      if (streamingRef.current || settingsPendingRef.current) return;
      const clock = runClock(performance.now());
      if (!selectedModel) {
        setError("Select a model first.");
        return;
      }
      // New requests snapshot the draft. Continuations send only identifiers;
      // the server restores the original turn's reductions.
      const requestRestrictions = { ...restrictions };
      const pilotInput = chatPilotCompatibilityEnabled
        ? classifyPilotInput(content)
        : null;
      if (pilotInput?.unsupported) {
        setError("Agent mentions and slash commands are unavailable in text-only pilot mode.");
        return;
      }
      if (chatPilotCompatibilityEnabled && (approvals?.length || continuation)) {
        setError("Tool approvals and continuations are unavailable in text-only pilot mode.");
        return;
      }
      if (chatPilotCompatibilityEnabled) {
        requestRestrictions.allowTools = false;
        requestRestrictions.allowAutomaticMemory = false;
      }
      setError(null);
      approvalGenerationRef.current += 1;
      setApprovalBusy(false);
      if (continuation) {
        setToolApprovals((previous) => previous.filter((prompt) => prompt.id !== continuation.id));
      } else if (approvals?.length) {
        const redeemed = new Set(approvals.map((approval) => approval.requestId));
        // Approving one prompt must not deny every sibling. The server can issue
        // up to four independent prompts; only the selected grant is spent.
        setToolApprovals((previous) =>
          previous.filter((prompt) => !redeemed.has(prompt.id)),
        );
      } else {
        // A fresh, unrelated user turn supersedes every old prompt; absence of a
        // grant is the explicit denial path.
        setToolApprovals([]);
      }
      // Claim the in-flight slot synchronously so a rapid second submit can't
      // create a duplicate session or start an overlapping stream.
      streamingRef.current = true;
      // Captured once, synchronously, the instant this call claims the slot
      // -- see the stillCurrent guard inside finalize() below for why both
      // are needed.
      const mySendGeneration = ++sendGenerationRef.current;
      const mySelectionGeneration = selectionGenerationRef.current;
      const mySignOutGeneration = signOutGenerationRef.current;
      setStreaming(true);
      const continuedMessage = continuation
        ? messages.find((message) => message.id === continuation.messageId)
        : undefined;
      setContinuingMessageId(continuation?.messageId ?? null);
      setStreamingText(continuedMessage?.content ?? "");
      setStreamMaterialized(false);
      setLiveSteps(continuedMessage?.steps ?? []);
      let bufferedMedia = continuedMessage?.attachments ?? [];
      setLiveMedia(bufferedMedia);
      setStreamingSources(null);
      clearReconciliationTimers();
      const turnGeneration = ++turnGenerationRef.current;
      const selectionGeneration = selectionGenerationRef.current;
      let sessionId = activeId;

      // Lazily create a session on the first message (shared with uploads).
      if (!sessionId) {
        try {
          sessionId = await ensureSession(
            () => signOutGenerationRef.current === mySignOutGeneration,
            true,
          );
        } catch (e) {
          if (signOutGenerationRef.current !== mySignOutGeneration) {
            streamingRef.current = false;
            setStreaming(false);
            return;
          }
          setError((e as Error).message);
          streamingRef.current = false;
          setStreaming(false);
          return;
        }
      }
      if (signOutGenerationRef.current !== mySignOutGeneration) {
        streamingRef.current = false;
        setStreaming(false);
        return;
      }

      if (removedSessionIdsRef.current.has(sessionId)) {
        streamingRef.current = false;
        setStreaming(false);
        setError("This conversation was removed. Start a new conversation.");
        return;
      }

      // sessionId is now a real, resolved id this call is about to actively
      // consume -- record it so a later-resolving, differently-keyed
      // ensureSession() call can detect a genuine in-flight consumer (see
      // currentSessionInUse) instead of only seeing the caller-agnostic
      // streamingRef.current, which was already true before this call had
      // any session id at all.
      streamingSessionIdRef.current = sessionId;
      // The optimistic user message below is about to become real,
      // user-visible content for this session -- mark it consumed (see
      // consumedSessionIdRef) so it stays protected from settingsMismatch
      // even after this stream finishes and streamingSessionIdRef's
      // real-time signal for it goes away again.
      consumedSessionIdRef.current = sessionId;

      const userCreatedAt = new Date();
      const optimisticUser: Message = {
        id: `tmp-${Date.now()}`,
        sessionId,
        userId: "me",
        role: "user",
        content,
        status: "complete",
        model: selectedModel,
        agent: null,
        createdAt: userCreatedAt.toISOString(),
      };
      const assistantCreatedAt = new Date(
        userCreatedAt.getTime() + 1,
      ).toISOString();
      const temporaryAssistantId = continuation?.messageId ?? `tmp-assistant-${optimisticUser.id.slice(4)}`;
      setStreamingStartedAt(assistantCreatedAt);
      setClocks((previous) => new Map(previous).set(continuation?.messageId ?? "streaming", clock));
      setMessages((prev) => continuation
        ? prev.map((message) => message.id === continuation.messageId ? { ...message, status: "streaming" } : message)
        : [...prev, optimisticUser]);

      const isCommand = pilotInput
        ? pilotInput.slashCommand
        : content.trimStart().startsWith("/");
      let metadata: {
        userMessageId: string | null;
        assistantMessageId: string;
        sources?: RetrievedSource[] | null;
      } | null = null;
      let bufferedText = continuedMessage?.content ?? "";
      let bufferedSteps: ActivityStep[] = continuedMessage?.steps ?? [];
      let finalized = false;
      const ownsTurn = () =>
        mountedRef.current &&
        sendGenerationRef.current === mySendGeneration &&
        selectionGenerationRef.current === mySelectionGeneration &&
        turnGenerationRef.current === turnGeneration &&
        selectionGenerationRef.current === selectionGeneration &&
        sessionIdRef.current === sessionId;
      const applyFresh = (fresh: Message[]): boolean => {
        if (!ownsTurn()) return false;
        const acceptedMetadata = metadata;
        if (!acceptedMetadata) return false;
        const durableUserId = acceptedMetadata.userMessageId;
        const durableAssistantId = acceptedMetadata.assistantMessageId;
        setMessages((previous) => {
          let adopted = previous;
          if (durableUserId) {
            adopted = replaceTemporaryMessageId(
              adopted,
              optimisticUser.id,
              durableUserId,
            );
          }
          if (durableAssistantId) {
            adopted = replaceTemporaryMessageId(
              adopted,
              temporaryAssistantId,
              durableAssistantId,
            );
          }
          return reconcileMessages(
            adopted,
            fresh,
            new Set([optimisticUser.id]),
          );
        });
        if (
          durableAssistantId &&
          terminalMessage(fresh, durableAssistantId)
        ) {
          markAssistantResolved(sessionId, durableAssistantId);
          return true;
        }
        return false;
      };

      const finalize = async (
        outcome: "complete" | "cancelled" | "error",
        info: {
          accepted: boolean;
          persistenceFailed: boolean;
          definitePreAcceptance?: boolean;
        },
      ) => {
        if (finalized) return;
        finalized = true;
        if (!ownsTurn()) return;

        const finalizedSteps = bufferedSteps.filter(
          (step) => step.kind !== "tool_start",
        );
        const hasFallback =
          metadata !== null ||
          bufferedText.length > 0 ||
          finalizedSteps.length > 0;
        if (hasFallback) {
          const resultId = metadata?.assistantMessageId ?? temporaryAssistantId;
          setClocks((previous) => new Map(previous).set(resultId, clock));
          const fallback: Message = {
            id:
              metadata?.assistantMessageId ??
              temporaryAssistantId,
            sessionId,
            userId: "me",
            role: "assistant",
            content: bufferedText,
            status: outcome,
            model: selectedModel,
            agent: null,
            createdAt: assistantCreatedAt,
            steps: finalizedSteps.length > 0 ? finalizedSteps : null,
            attachments: bufferedMedia,
            // The span registry rides the first stream frame, so the just-
            // finished turn resolves its citations without waiting for the
            // durable row to be refetched.
            sources: metadata?.sources ?? null,
          };
          setMessages((previous) => {
            const durableUserId = metadata?.userMessageId;
            const withDurableUserId = durableUserId
              ? replaceTemporaryMessageId(
                  previous,
                  optimisticUser.id,
                  durableUserId,
                )
              : previous;
            const existingAssistant = withDurableUserId.find(
              (message) => message.id === fallback.id,
            );
            if (
              existingAssistant &&
              existingAssistant.status !== "streaming"
            ) {
              return withDurableUserId;
            }
            return reconcileMessages(withDurableUserId, [fallback]);
          });
        } else if (info.definitePreAcceptance === true) {
          setMessages((previous) =>
            previous.filter((message) => message.id !== optimisticUser.id),
          );
        }
        setStreamMaterialized(true);

        let reconciliationAmbiguous = false;
        if (metadata || continuation?.messageId) {
          try {
            const fresh = await api.listMessages(sessionId);
            if (!ownsTurn()) return;
            if (metadata) {
              reconciliationAmbiguous = !applyFresh(fresh);
            } else {
              setMessages(fresh);
            }
            setInspectorVersion((value) => value + 1);
          } catch {
            if (!ownsTurn()) return;
            reconciliationAmbiguous = !info.persistenceFailed;
          }
        }

        setStreamingText("");
        setStreamingStartedAt(null);
        setLiveSteps([]);
        setLiveMedia([]);
        setStreamingSources(null);
        setStreaming(false);
        setStreamMaterialized(false);
        streamingRef.current = false;
        if (streamingSessionIdRef.current === sessionId) {
          streamingSessionIdRef.current = null;
        }
        abortRef.current = null;
        if (reconciliationAmbiguous && !info.persistenceFailed) {
          scheduleReconciliation(
            sessionId,
            metadata?.assistantMessageId ?? null,
            selectionGeneration,
            turnGeneration,
            applyFresh,
          );
        }
        // A slash command can change the session's model or system prompt on the
        // server; re-sync the controls so the change holds for the next turn.
        if (isCommand) {
          // Captured before the listSessions() await below, alongside
          // stillCurrent's inputs: model/systemPrompt can each be mutated
          // independently (changeModel(), or ConversationInspector's
          // onSessionUpdated after its own patch()) while this call is in
          // flight. Gating on these -- in addition to stillCurrent() --
          // lets a direct edit to either field made during the await win
          // over this command's now-stale server value for that field
          // specifically, without discarding the other field's legitimate
          // reconciliation just because one of the two was touched.
          const myModelGeneration =
            modelMutationGenerationsRef.current.get(sessionId) ?? 0;
          const mySystemPromptGeneration = systemPromptMutationGenerationRef.current;
          const mySessionListGeneration = ++sessionListGenerationRef.current;
          try {
            const all = await api.listSessions();
            // Independently gated from stillCurrent(): a differently-
            // sourced session-list fetch (refreshSessions(), selectSession(),
            // or the initial load) may have been issued after this one --
            // see sessionListGenerationRef. Applying this response once it's
            // no longer the latest-issued fetch would roll the sidebar back
            // over a create/delete/rename that already landed from that
            // newer fetch.
            if (
              ownsTurn() &&
              sessionListGenerationRef.current === mySessionListGeneration
            ) {
              setSessions(filterRemovedSessions(all));
            }
            const s = all.find((x) => x.id === sessionId);
            if (s && ownsTurn()) {
              if (
                s.model &&
                (modelMutationGenerationsRef.current.get(sessionId) ?? 0) ===
                  myModelGeneration
              ) {
                modelMutationGenerationsRef.current.set(
                  sessionId,
                  myModelGeneration + 1,
                );
                persistedModelsRef.current.set(sessionId, s.model);
                setSelectedModel(s.model);
              }
              if (systemPromptMutationGenerationRef.current === mySystemPromptGeneration) {
                setSystemPrompt(s.systemPrompt ?? "");
              }
            }
          } catch {
            /* non-fatal */
          }
        } else {
          void refreshSessions(ownsTurn);
        }
      };

      const transportOptions: [options?: { rejectRedirects: true }] =
        chatPilotCompatibilityEnabled ? [{ rejectRedirects: true }] : [];
      abortRef.current = api.streamChat(
        {
          sessionId,
          content,
          model: selectedModel,
          params: chatPilotCompatibilityEnabled ? { max_tokens: 256 } : params,
          approvals,
          ...requestRestrictions,
          ...(continuation?.messageId ? { continuation: {
            messageId: continuation.messageId, requestId: continuation.id, grant: continuation.grant,
          } } : {}),
        },
        {
          onMetadata: (value) => {
            metadata = value;
            if (continuation && value.content !== undefined) {
              bufferedText = value.content;
              if (ownsTurn()) setStreamingText(bufferedText);
            }
            trackPendingAssistant(sessionId, value.assistantMessageId);
            if (ownsTurn()) setStreamingSources(value.sources ?? null);
            if (!ownsTurn() || !value.userMessageId) return;
            const durableUserId = value.userMessageId;
            setMessages((previous) =>
              replaceTemporaryMessageId(
                previous,
                optimisticUser.id,
                durableUserId,
              ),
            );
          },
          onDelta: (text) => {
            bufferedText += text;
            if (ownsTurn()) setStreamingText(bufferedText);
          },
          onStep: (step) => {
            bufferedSteps = [...bufferedSteps, step];
            if (ownsTurn()) setLiveSteps(bufferedSteps);
          },
          onMediaAttachment: (attachment) => {
            if (!ownsTurn() || bufferedMedia.some((item) => item.id === attachment.id)) return;
            bufferedMedia = [...bufferedMedia, attachment];
            setLiveMedia(bufferedMedia);
          },
          onApprovals: (prompts) => {
            if (ownsTurn()) {
              setToolApprovals(prompts.map((prompt) => ({
                ...prompt,
                restrictions: requestRestrictions,
              })));
            }
          },
          onDone: () =>
            void finalize("complete", {
              accepted: true,
              persistenceFailed: false,
              definitePreAcceptance: false,
            }),
          onError: (msg, info) => {
            if (ownsTurn()) {
              setError(
                metadata === null && info.definitePreAcceptance !== true
                  ? `${msg} ${UNKNOWN_STREAM_OUTCOME}`
                  : msg,
              );
            }
            void finalize("error", info);
          },
          // Stop button: reconcile with the server's cancelled message.
          onAbort: (info) => {
            if (ownsTurn() && metadata === null) {
              setError(UNKNOWN_STREAM_OUTCOME);
            }
            void finalize(
              "cancelled",
              info ?? {
                accepted: metadata !== null,
                persistenceFailed: false,
                definitePreAcceptance: false,
              },
            );
          },
        },
        ...transportOptions,
      );
    },
    [
      activeId,
      clearReconciliationTimers,
      ensureSession,
      filterRemovedSessions,
      markAssistantResolved,
      params,
      refreshSessions,
      scheduleReconciliation,
      selectedModel,
      messages,
      trackPendingAssistant,
      chatPilotCompatibilityEnabled,
    ],
  );

  const stop = useCallback(() => {
    // Triggers the stream's AbortError -> onAbort -> finalize (which clears
    // the in-flight flag and reloads persisted messages).
    abortRef.current?.();
  }, []);

  const displayMessages: DisplayMessage[] = useMemo(() => {
    const base: DisplayMessage[] = messages
      .filter((m) => m.role !== "system" && !(streaming && !streamMaterialized && m.id === continuingMessageId))
      .map((m) => ({
        id: m.id,
        clock: clocks.get(m.id),
        fromCommand: m.fromCommand,
        comparison: m.comparison,
        model: m.model,
        status: m.status,
        role: m.role,
        content: m.content,
        createdAt: m.createdAt,
        agent: m.agent,
        attachments: m.attachments,
        source: m.source,
        steps: m.steps,
        continuationStatus: m.continuationStatus,
        safety: m.safety,
        sources: m.sources,
        citations: m.citations,
        executionReceipt: m.executionReceipt,
        workflowStepReceipts: m.workflowStepReceipts,
      }));
    if (streaming && !streamMaterialized) {
      base.push({
        id: continuingMessageId ?? "streaming",
        clock: clocks.get(continuingMessageId ?? "streaming"),
        model: selectedModel,
        role: "assistant",
        content: streamingText,
        createdAt: streamingStartedAt ?? undefined,
        pending: true,
        steps: liveSteps,
        attachments: liveMedia,
        sources: streamingSources,
      });
    }
    return mergeDisplayMessages(
      base,
      voiceMessagesForSession(
        inlineVoice.messages,
        inlineVoice.boundSessionId,
        activeId,
      ),
    );
  }, [
    messages,
    clocks,
    selectedModel,
    streaming,
    streamMaterialized,
    streamingText,
    streamingStartedAt,
    liveSteps,
    liveMedia,
    streamingSources,
    continuingMessageId,
    inlineVoice.messages,
    inlineVoice.boundSessionId,
    activeId,
  ]);

  // --- Shell: pages, drawers and the conversation stage -------------------
  const inspectorOpenerRef = useRef<HTMLElement | null>(null);
  const contextOpenerRef = useRef<HTMLButtonElement | null>(null);
  const pageHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const [inspectorFocusRequest, setInspectorFocusRequest] = useState(0);
  const [focusSection, setFocusSection] = useState<"model" | "documents" | "usage">("model");
  // Set when the user brings the inspector back during a live avatar session
  // (see the stage below); every session starts without it.
  const [inspectorKeptForLive, setInspectorKeptForLive] = useState(false);
  const openModelSettings = useCallback(() => {
    setFocusSection("model");
    setInspectorKeptForLive(true);
    openInspector();
    setInspectorFocusRequest((count) => count + 1);
  }, [openInspector]);
  const openSidebarDrawer = useCallback(() => toggleLeftPanel(), [toggleLeftPanel]);
  const selectFromSidebar = useCallback(
    (id: string) => {
      navigate("chat");
      void selectSession(id);
    },
    [navigate, selectSession],
  );
  const newChatFromSidebar = useCallback(() => {
    navigate("chat");
    newChat();
  }, [navigate, newChat]);
  const modelLabel =
    models.find((model) => model.id === selectedModel)?.displayName ?? selectedModel ?? null;

  // A destination page takes focus on its heading when it opens, so keyboard
  // and screen-reader users land on what changed.
  const announcedViewRef = useRef<WorkspaceView>(view);
  useEffect(() => {
    if (announcedViewRef.current === view) return;
    announcedViewRef.current = view;
    if (view === "chat") return;
    // The heading is mounted now. Deferring can steal focus from the first field typed in.
    pageHeadingRef.current?.focus();
  }, [view]);

  // The avatar stage: the chosen avatar's portrait before a session (the
  // lobby), the live video during one. Voice-only sessions keep the compact
  // call bar instead, so the transcript keeps the space.
  const liveAvatarOnStage = Boolean(
    inlineVoice.active &&
      inlineVoice.avatar &&
      !inlineVoice.avatar.unsupported &&
      inlineVoice.avatar.element,
  );
  const lobbyVisible =
    !chatPilotCompatibilityEnabled &&
    requestedLiveAvatarId !== null &&
    !inlineVoice.active;
  const [lobbyCompact, setLobbyCompactState] = useState(false);
  useEffect(() => {
    try {
      // Client-only read after hydration, like the other layout preferences.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setLobbyCompactState(localStorage.getItem("ai4ia.lobbyCompact") === "1");
    } catch {
      // Storage unavailable: keep the stage.
    }
  }, []);
  const setLobbyCompact = useCallback((next: boolean) => {
    setLobbyCompactState(next);
    try {
      localStorage.setItem("ai4ia.lobbyCompact", next ? "1" : "0");
    } catch {
      // The current page still honours the choice.
    }
  }, []);
  useEffect(() => {
    // Choosing an avatar ("Use in Voice Live") puts it back on the stage.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (liveAvatarFocusRequest > 0) setLobbyCompact(false);
  }, [liveAvatarFocusRequest, setLobbyCompact]);
  const lobbyOnStage = lobbyVisible && !lobbyCompact;
  const stageKind: "avatar" | null = liveAvatarOnStage || lobbyOnStage ? "avatar" : null;

  // A live avatar needs the room: on wide screens the docked inspector steps
  // aside while a session is on stage (the saved preference is untouched) and
  // comes back when it ends, or as soon as the user reopens it. Derived during
  // render, so the first frame of a session already has the space.
  const [liveStageWasOn, setLiveStageWasOn] = useState(liveAvatarOnStage);
  if (liveStageWasOn !== liveAvatarOnStage) {
    setLiveStageWasOn(liveAvatarOnStage);
    setInspectorKeptForLive(false);
  }
  const inspectorYielded = liveAvatarOnStage && !compact && !inspectorKeptForLive;
  const inspectorShown = inspectorOpen && !inspectorYielded;
  const toggleInspector = useCallback(() => {
    if (inspectorYielded) {
      setInspectorKeptForLive(true);
      if (!inspectorOpen) openInspector();
    } else {
      toggleRightPanel();
    }
  }, [inspectorOpen, inspectorYielded, openInspector, toggleRightPanel]);
  const revealInspector = useCallback(() => {
    setInspectorKeptForLive(true);
    openInspector();
  }, [openInspector]);
  const [stageFocused, setStageFocused] = useState(false);
  const [stageFit, setStageFit] = useState<StageFit>("fit");
  useEffect(() => {
    // Focus view belongs to one live session; the next one starts beside the transcript.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (!liveAvatarOnStage) setStageFocused(false);
  }, [liveAvatarOnStage]);

  // While live, typed lines go to the live session unless the user switches
  // back to text chat; every new session starts on the live target.
  const [liveTarget, setLiveTarget] = useState<"live" | "chat">("live");
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (inlineVoice.active) setLiveTarget("live");
  }, [inlineVoice.active]);
  const sendToLiveSession = inlineVoice.sendText;
  const composerLive = useMemo(
    () =>
      inlineVoice.active
        ? {
            target: liveTarget,
            onTargetChange: setLiveTarget,
            avatarName: liveAvatarOnStage ? selectedLiveAvatar?.displayName ?? null : null,
            onSend: sendToLiveSession,
          }
        : undefined,
    [inlineVoice.active, liveTarget, liveAvatarOnStage, selectedLiveAvatar, sendToLiveSession],
  );
  const liveCaption = useMemo(() => {
    for (let index = inlineVoice.messages.length - 1; index >= 0; index -= 1) {
      const message = inlineVoice.messages[index];
      const text = message.role === "assistant" ? message.content.trim() : "";
      if (text) return text.length > 240 ? `…${text.slice(-240)}` : text;
    }
    return null;
  }, [inlineVoice.messages]);
  const showCallBar =
    inlineVoice.enabled &&
    (inlineVoice.phase !== "idle" ||
      inlineVoice.saving ||
      Boolean(inlineVoice.error) ||
      Boolean(inlineVoice.persistenceError) ||
      !inlineVoice.supported);

  // Shortcuts into the capabilities a new conversation can use.
  const imageGenerationOffered =
    imageOptions?.enabled !== false && (imageOptions?.models.length ?? 0) > 0;
  const emptyActions = useMemo<EmptyAction[]>(() => {
    const actions: EmptyAction[] = [];
    if (attachmentCapabilities) {
      actions.push({
        label: "Attach a document",
        icon: "attach",
        onClick: () => document.querySelector<HTMLButtonElement>(".composer-attach-button")?.click(),
      });
    }
    if (voiceLiveEnabled && inlineVoice.supported && !avatarRequired && requestedLiveAvatarId === null) {
      actions.push({ label: "Talk live", icon: "mic", onClick: startInlineVoice });
    }
    if (photoAvatarsEnabled && requestedLiveAvatarId === null) {
      actions.push({ label: "Talk with an avatar", icon: "avatar", onClick: openAvatarsPage });
    }
    if (imageGenerationOffered) {
      actions.push({ label: "Create an image", icon: "image", onClick: startImagePrompt });
    }
    if (video.catalog && !ownerBlocked && !voiceSelectionLocked) {
      actions.push({ label: "Create video", icon: "video", onClick: () => updateDraft({ task: "Video" }) });
    }
    return actions;
  }, [
    attachmentCapabilities,
    imageGenerationOffered,
    video.catalog,
    ownerBlocked,
    voiceSelectionLocked,
    updateDraft,
    inlineVoice.supported,
    openAvatarsPage,
    photoAvatarsEnabled,
    requestedLiveAvatarId,
    avatarRequired,
    startImagePrompt,
    startInlineVoice,
    voiceLiveEnabled,
  ]);

  const pageDescription =
    view === "library"
      ? "Upload documents once, then ground any conversation in them with citations back to the source."
      : view === "avatars"
        ? "Create AI-generated presenters, then talk with them live in a conversation."
        : view === "studio"
          ? "Build agents, chain them into workflows and connect custom tools."
          : view === "decisions"
            ? "Test text or JSON with named yes/no, choice and score questions."
            : view === "settings"
              ? "Personal preferences and data housekeeping."
              : undefined;

  return (
    <div className="app-shell">
      {sidebarDrawerOpen ? (
        <button
          type="button"
          className="drawer-backdrop"
          aria-label="Close conversation sidebar"
          onClick={toggleLeftPanel}
        />
      ) : null}
      <div
        className="sidebar-slot"
        inert={inspectorDrawerOpen || deletionPanelOpen ? true : undefined}
        aria-hidden={inspectorDrawerOpen || deletionPanelOpen ? true : undefined}
      >
        {sidebarMode !== "hidden" ? (
          <Sidebar
            chatOnly={chatPilotCompatibilityEnabled}
            mode={sidebarMode}
            sessions={sessions}
            activeId={activeId}
            onSelect={selectFromSidebar}
            onNewChat={newChatFromSidebar}
            onDelete={deleteSession}
            onRename={renameSession}
            deletingIds={deleting?.owner === owner ? deleting.ids : undefined}
            deletionFeedback={deletionFeedback?.owner === owner ? deletionFeedback.byId : undefined}
            onDismissDeletionFeedback={dismissDeletionFeedback}
            view={view}
            onNavigate={chatPilotCompatibilityEnabled ? () => {} : navigate}
            libraryAvailable={libraryEnabled}
            photoAvatarsAvailable={photoAvatarsEnabled}
            decisionsAvailable={decisionsAvailability.status === "available"}
            activityAvailable={activityEnabled}
            decisionsAvailabilityError={decisionsAvailability.status === "error"}
            onRetryDecisions={decisionsAvailability.retry}
            onBeforeSignOut={prepareSignOut}
            onCollapse={toggleLeftPanel}
            onExpand={toggleLeftPanel}
            expandLabel={compact ? "Open conversation sidebar" : "Expand sidebar"}
            openerRef={sidebarReturnFocusRef}
            disabled={chatBusy || voiceExitLocked}
            disabledReason={sidebarDisabledReason}
          />
        ) : null}
      </div>

      <main
        id="main"
        className="app-main"
        inert={
          sidebarDrawerOpen || inspectorDrawerOpen || deletionPanelOpen
            ? true
            : undefined
        }
        aria-hidden={
          sidebarDrawerOpen || inspectorDrawerOpen || deletionPanelOpen
            ? true
            : undefined
        }
        style={{ minWidth: 0 }}
      >
        {staleBuild ? (
          <StaleBuildBanner blockedReason={reloadBlockedReason} onReload={reloadForNewVersion} />
        ) : null}
        {chatPilotCompatibilityEnabled ? (
          <div className="inspector-empty" role="status">
            Isolated chat-pilot compatibility is enabled. This view supports plain-text chat only;
            every reply has a fixed 256 output-token budget. Reasoning tokens count against that
            budget and may leave a short or empty visible reply. Token controls are unavailable.
            Other routes are blocked. The configured API target, identity boundary, and session
            persistence are not verified here.
          </div>
        ) : null}
        <div className="app-view" hidden={view !== "chat"}>
          <ChatHeader
            title={
              activeId
                ? sessions.find((session) => session.id === activeId)?.title ?? "Untitled"
                : creatingVideo ? "Create video" : null
            }
            onRename={activeId && !chatPilotCompatibilityEnabled ? (title) => renameSession(activeId, title) : undefined}
            locked={chatBusy || voiceExitLocked}
            lockReason={sidebarDisabledReason}
            lockReasonId={headerLockReasonId}
            modelLabel={creatingVideo ? null : modelLabel}
            onOpenModel={openModelSettings}
            streaming={streaming}
            toolsOff={(activeId ? sessions.find((session) => session.id === activeId)?.toolsEnabled : draftDefaults.toolsEnabled) === false}
            onOpenSidebar={phone ? openSidebarDrawer : undefined}
            sidebarButtonRef={sidebarReturnFocusRef}
            inspectorOpen={inspectorShown}
            onOpenInspector={() => {
              setInspectorFocusRequest(0);
              setFocusSection("model");
              toggleInspector();
            }}
            inspectorButtonRef={inspectorOpenerRef}
            showSettings={!chatPilotCompatibilityEnabled}
          />
          {chatPilotCompatibilityEnabled ? (
            activeId ? (
              <div className="pilot-model-readonly" role="status">
                Model: {modelLabel ?? "Unknown"}
              </div>
            ) : (
              <label className="pilot-model-picker">
                Model for new conversation
                <select
                  aria-label="Model for new conversation"
                  value={selectedModel ?? ""}
                  disabled={
                    streaming ||
                    sessionLoading ||
                    sessionCreationPending ||
                    conversationalModels(models).length === 0
                  }
                  onChange={(event) => setSelectedModel(event.target.value || null)}
                >
                  {conversationalModels(models).map((model) => (
                    <option key={model.id} value={model.id}>
                      {model.displayName}
                    </option>
                  ))}
                </select>
              </label>
            )
          ) : null}

        {deletionNotice?.owner === owner && (
          <ConversationDeletionNotice
            phase={deletionNotice.phase}
            status={deletionNotice.status}
            problem={deletionNotice.problem}
            onFinish={() => void continueCleanup(deletionNotice.sessionId, deletionNotice.status)}
            onOpen={() => setDeletionView({ owner, sessionId: deletionNotice.sessionId })}
            onDismiss={() => setDeletionNotice(null)}
          />
        )}


        {error && (
          <div
            role="alert"
            style={{
              padding: "10px max(16px, 6%)",
              background: "var(--danger)",
              color: "var(--danger-fg)",
              display: "flex",
              justifyContent: "space-between",
              gap: 12,
            }}
          >
            <span>{error}</span>
            <button
              onClick={() => setError(null)}
              aria-label="Dismiss error"
              style={{ border: "none", background: "transparent", color: "var(--danger-fg)" }}
            >
              ✕
            </button>
          </div>
        )}


          <div className="chat-canvas-frame">
            <div
              className="chat-canvas"
              data-stage={stageKind ?? undefined}
              data-focus={stageFocused && stageKind ? "true" : undefined}
            >
              {stageKind ? (
                <div className="chat-stage-region">
                  {liveAvatarOnStage && view === "chat" ? (
                    <LiveAvatarStage
                      avatar={inlineVoice.avatar}
                      active={inlineVoice.active}
                      onEnd={inlineVoice.stop}
                      fit={stageFit}
                      onFitChange={setStageFit}
                      focused={stageFocused}
                      onToggleFocus={() => setStageFocused((current) => !current)}
                      captions={liveCaption}
                    />
                  ) : lobbyOnStage ? (
                    <PhotoAvatarVoiceCard
                      key={owner.key}
                      avatarRequired={avatarRequired}
                      avatar={selectedLiveAvatar}
                      voice={voicePrefsResolved.speech.voice}
                      disabledReason={voiceStartBlockedReason}
                      locked={voiceSelectionLocked}
                      focusRequest={liveAvatarFocusRequest}
                      onStart={startInlineVoice}
                      onChoose={openAvatarsPage}
                      onClear={() => updateVoicePrefs({ ...voicePrefsResolved, speechAvatarId: null })}
                      onToggleSize={() => setLobbyCompact(true)}
                    />
                  ) : null}
                </div>
              ) : null}
              <div className="chat-thread">
            {activeId && activeToolConsent ? (
              chatPilotCompatibilityEnabled ? (
                <aside aria-label="Stored session tool auto-approval">
                  <p>Stored tool consent is unchanged. Verification and changes are unavailable in text-only pilot mode; tools are not used for pilot turns.</p>
                  <ToolConsentDetails consent={activeToolConsent} />
                </aside>
              ) : (
                <SessionToolConsentBanner
                  key={activeId}
                  sessionId={activeId}
                  consent={activeToolConsent}
                  available={currentConsentView.available}
                  active={currentConsentView.active}
                  status={currentConsentView.status}
                  onUpdated={onToolConsentUpdated}
                  onVerificationInvalidated={invalidateConsentVerification}
                  onRefresh={refreshConsentVerification}
                />
              )
            ) : null}
            <MessageList
              messages={displayMessages}
              renderVideoDraft={(proposal) => <VideoDraftCard draft={proposal} catalog={video.catalog}
                disabled={draft.task === "Video" || chatBusy || voiceSelectionLocked || settingsPending ||
                  Boolean(reviewBlocked || draft.uncertain)}
                open={() => {
                  if (owner.isCurrent()) updateDraft({ task: "Video", videoModel: proposal.model, videoPrefill: proposal.prompt });
                }} />}
              onChoose={chatBusy || reviewBlocked || voiceSelectionLocked || draft.uncertain || settingsPending
                ? undefined : (comparisonId, candidate) => void run({ task: "Select", comparisonId, candidate })}
              onUsage={() => {
                setMemoryTarget(null);
                setFocusSection("usage");
                openInspector();
                setInspectorFocusRequest((count) => count + 1);
              }}
              textOnly={chatPilotCompatibilityEnabled}
              conversationId={activeId}
              onError={setError}
              onCitation={!chatPilotCompatibilityEnabled && libraryEnabled ? handleCitation : undefined}
              onInspectMemory={chatPilotCompatibilityEnabled ? undefined : (memoryId) => {
                setMemoryTarget((current) => ({
                  sessionId: activeId, memoryId, request: (current?.request ?? 0) + 1,
                }));
                revealInspector();
              }}
              emptyActions={emptyActions}
              onEditImage={
                imageEditingAvailable && activeId
                  ? (attachment) =>
                      setImageEditTarget({
                        sessionId: activeId,
                        source: { kind: "generated", id: attachment.id },
                        label: attachment.prompt?.trim() || "Generated image",
                      })
                  : undefined
              }
            />
                {inlineVoice.active && inlineVoice.avatar?.unsupported ? (
                  <LiveAvatarStage
                    avatar={inlineVoice.avatar}
                    active={inlineVoice.active}
                    onEnd={inlineVoice.stop}
                  />
                ) : null}
                {lobbyVisible && lobbyCompact ? (
                  <PhotoAvatarVoiceCard
                    key={owner.key}
                    avatarRequired={avatarRequired}
                    compact
                    avatar={selectedLiveAvatar}
                    voice={voicePrefsResolved.speech.voice}
                    disabledReason={voiceStartBlockedReason}
                    locked={voiceSelectionLocked}
                    focusRequest={liveAvatarFocusRequest}
                    onStart={startInlineVoice}
                    onChoose={openAvatarsPage}
                    onClear={() => updateVoicePrefs({ ...voicePrefsResolved, speechAvatarId: null })}
                    onToggleSize={() => setLobbyCompact(false)}
                  />
                ) : null}
                {showCallBar ? (
                  <InlineVoiceLiveStatus voice={inlineVoice} onRetry={startInlineVoice} />
                ) : null}
            {chatPilotCompatibilityEnabled ? (
              visibleToolApprovals.length > 0 ? (
                <aside aria-label="Stored pending tool approvals">
                  <p>Pending tool approval history is unchanged. Review, approval and denial are unavailable in text-only pilot mode.</p>
                  <ul>{visibleToolApprovals.map((prompt) => <li key={prompt.id}>{prompt.label}</li>)}</ul>
                </aside>
              ) : null
            ) : (
            <ToolApprovalPanel
              prompts={visibleToolApprovals}
              busy={chatBusy || approvalBusy}
              onApprove={(prompt) => {
                const pending = visibleToolApprovals.find((item) => item.id === prompt.id);
                if (!pending || !activeId || !pending.messageId) {
                  setError("This tool approval is no longer available. Send a new message.");
                  return;
                }
                if (!pending.grant) {
                  const sessionId = activeId;
                  const generation = ++approvalGenerationRef.current;
                  const selection = selectionGenerationRef.current;
                  const turn = turnGenerationRef.current;
                  const current = () => mountedRef.current && sessionIdRef.current === sessionId
                    && approvalGenerationRef.current === generation
                    && selectionGenerationRef.current === selection && turnGenerationRef.current === turn;
                  setApprovalBusy(true);
                  void api.reviewToolApproval(sessionId, pending).then((reviewed) => {
                    if (current()) {
                      setToolApprovals([{ ...reviewed, restrictions: {} }]);
                    }
                  }).catch((reason: unknown) => {
                    if (current()) setError(api.apiErrorDetail(reason));
                  }).finally(() => {
                    if (approvalGenerationRef.current === generation) setApprovalBusy(false);
                  });
                  return;
                }
                void send("", {}, undefined, pending);
              }}
              onDeny={(prompt) => {
                if (!activeId || !prompt.messageId) {
                  setToolApprovals((previous) => previous.filter((item) => item.id !== prompt.id));
                  return;
                }
                const sessionId = activeId;
                const generation = ++approvalGenerationRef.current;
                const selection = selectionGenerationRef.current;
                const turn = turnGenerationRef.current;
                const current = () => mountedRef.current && sessionIdRef.current === sessionId
                  && approvalGenerationRef.current === generation
                  && selectionGenerationRef.current === selection && turnGenerationRef.current === turn;
                setApprovalBusy(true);
                void api.denyToolApproval(sessionId, prompt).then(({ message }) => {
                  if (current()) {
                    setMessages((previous) => previous.map((item) => item.id === message.id ? message : item));
                    setToolApprovals((previous) => previous.filter((item) => item.id !== prompt.id));
                  }
                }).catch((reason: unknown) => {
                  if (current()) setError(api.apiErrorDetail(reason));
                }).finally(() => {
                  if (approvalGenerationRef.current === generation) setApprovalBusy(false);
                });
              }}
            />
            )}
            <UnifiedComposer
              key={`composer:${owner.key}`}
              pilot={chatPilotCompatibilityEnabled}
              contextAction={libraryEnabled && (
                <button type="button" className="btn btn-ghost" ref={contextOpenerRef}
                  disabled={ownerBlocked || sessionLoading || chatBusy || settingsPending || uploading || sessionCreationPending}
                  title="Choose documents from the library"
                  onClick={() => {
                    setMemoryTarget(null);
                    setFocusSection("documents");
                    openInspector();
                    setInspectorFocusRequest((count) => count + 1);
                  }}>Context: {scopeLabel}</button>
              )}
              draft={draft}
              update={updateDraft}
              sessionId={activeId}
              models={models}
              selectedModel={selectedModel}
              images={imageOptions}
              video={video}
              voices={voiceLiveEnabled && inlineVoice.supported ? voiceChoices(voiceProviders, realtimeModelList) : []}
              voice={voicePrefsResolved}
              start={startInlineVoice}
              startBlocked={voiceStartBlockedReason}
              messages={messages}
              agent={activeId ? sessions.find((s) => s.id === activeId)?.agentName ?? null : draftDefaults.agentName}
              systemPrompt={systemPrompt}
              busy={ownerBlocked || streaming || settingsPending || sessionLoading || uploading || approvalBusy || sessionCreationPending}
              live={voiceSelectionLocked}
              reviewBlocked={reviewBlocked}
              pending={pending}
              run={run}
            >
            <Composer
              draft={composerLive?.target === "live" ? draft.liveText : draft.text}
              onTextChange={(value) => updateDraft(composerLive?.target === "live" ? { liveText: value } : { text: value })}
              textOnly={chatPilotCompatibilityEnabled}
              disabled={chatBusy || settingsPending || sessionLoading || !selectedModel || ownerBlocked}
              streaming={streaming}
              agents={agents}
              documents={documents}
              libraryDocuments={libraryDocs}
              uploading={uploading}
              capabilities={attachmentCapabilities}
              capabilitiesError={attachmentCapabilitiesError}
              uploads={uploads.filter(
                (upload) => upload.sessionId === activeId,
              )}
              onSend={send}
              onStop={stop}
              onUpload={uploadDocument}
              onRetryUpload={retryUpload}
              onDismissUpload={dismissUpload}
              onRetryCapabilities={() => void loadAttachmentCapabilities()}
              onRemoveDocument={removeDocument}
              onRemoveLibraryDocument={removeLibraryDocument}
              onError={setError}
              prefill={composerPrefill}
              onDraftChange={onComposerDraftChange}
              live={composerLive}
              voiceLive={
                voiceLiveEnabled && !chatPilotCompatibilityEnabled
                  ? {
                      active: inlineVoice.active,
                      supported: inlineVoice.supported,
                      connecting: inlineVoice.phase === "connecting",
                      ending: inlineVoice.phase === "ending",
                      saving: inlineVoice.saving,
                      saveBlocked: Boolean(inlineVoice.persistenceError),
                      retrying: Boolean(inlineVoice.error),
                      startBlockedReason: voiceStartBlockedReason,
                      start: startInlineVoice,
                      stop: inlineVoice.stop,
                    }
                  : undefined
              }
            />
            </UnifiedComposer>
              </div>
            </div>
          </div>
        </div>

        {view !== "chat" && !chatPilotCompatibilityEnabled ? (
          <WorkspacePage
            id={`page-heading-${view}`}
            title={VIEW_TITLES[view]}
            description={pageDescription}
            onOpenSidebar={phone ? openSidebarDrawer : undefined}
            sidebarButtonRef={sidebarReturnFocusRef}
            headingRef={pageHeadingRef}
          >
            {view === "studio" ? (
              <StudioPanel
                variant="page"
                models={models}
                agents={agents}
                runModel={selectedModel}
                customToolsEnabled={customToolsEnabled}
                onAgentsChanged={refreshAgents}
                onTryAgent={(name) => {
                  if (!isLiveOwner(owner) || owner.key === null || tryAgentOwnerConflict) return;
                  if (chatBusy || inlineVoice.active || voiceExitLocked || inlineVoice.saving) return;
                  navigate("chat");
                  updateDraft({ task: "Text" });
                  setComposerPrefill((current) => ({ id: (current?.id ?? 0) + 1, text: `@${name} ` }));
                }}
                tryAgentDisabledReason={
                  inlineVoice.active || voiceExitLocked || inlineVoice.saving
                    ? "Finish your live session and save its transcript before trying an agent in text chat."
                    : chatBusy ? "Wait for the current reply to finish before trying an agent."
                      : tryAgentOwnerConflict
                }
                onRun={openWorkflowRun}
                onClose={() => navigate("chat")}
              />
            ) : view === "decisions" ? (
              owner.key !== null ? <DecisionPlayground key={owner.key} /> : (
                <p className="inspector-empty">Sign in to check Decision availability.</p>
              )
            ) : view === "activity" ? (
              activityEnabled && owner.key !== null ? <ActivityPage key={owner.key} /> : (
                <p className="inspector-empty">Activity is not enabled in this deployment.</p>
              )
            ) : view === "library" ? (
              libraryEnabled ? (
                <LibraryPanel
                  variant="page"
                  onClose={() => navigate("chat")}
                  onEditImage={
                    imageEditingAvailable && activeId
                      ? (doc) => {
                          navigate("chat");
                          setImageEditTarget({
                            sessionId: activeId,
                            source: { kind: "library", id: doc.id },
                            label: doc.filename,
                          });
                        }
                      : undefined
                  }
                  editImageScope={activeLibraryScope === undefined ? [] : activeLibraryScope}
                />
              ) : (
                <p className="inspector-empty">The document library isn&apos;t enabled in this deployment.</p>
              )
            ) : view === "video" ? (
              mediaId && owner.key !== null ? (
                <LinkedVideo key={`${owner.key}:${mediaId}`} handle={mediaId} />
              ) : (
                <p className="inspector-empty" role="alert">This video is unavailable.</p>
              )
            ) : view === "avatars" ? (
              photoAvatarsEnabled && owner.key !== null ? (
                // Keyed by owner so an account switch never shows another owner's avatars.
                <PhotoAvatarsPanel
                  key={`${owner.key}:${mediaId ?? ""}`}
                  linkedId={mediaId}
                  variant="page"
                  onClose={closePhotoAvatarGallery}
                  onUse={usePhotoAvatarInVoice}
                  useDisabledReason={avatarVoiceUseDisabledReason}
                />
              ) : (
                <p className="inspector-empty">Photo avatars aren&apos;t available for this account.</p>
              )
            ) : (
              <SettingsPage onOpenDeletionStatus={() => setDeletionView({ owner, sessionId: null })} />
            )}
          </WorkspacePage>
        ) : null}
      </main>

      {inspectorDrawerOpen && view === "chat" ? (
        <button
          type="button"
          className="drawer-backdrop inspector-backdrop"
          aria-label="Close conversation inspector"
          onClick={toggleRightPanel}
        />
      ) : null}
      <div
        className="inspector-slot"
        inert={sidebarDrawerOpen || deletionPanelOpen ? true : undefined}
        aria-hidden={sidebarDrawerOpen || deletionPanelOpen ? true : undefined}
      >
        {view === "chat" && !chatPilotCompatibilityEnabled ? (
          <ConversationInspector
            key={JSON.stringify([owner.key, activeId])}
            sessionId={activeId}
            sessionToolConsent={activeToolConsent}
            consentVerification={currentConsentView}
            onToolConsentUpdated={onToolConsentUpdated}
            onToolConsentSnapshot={onToolConsentSnapshot}
            refreshKey={inspectorVersion}
            memoryTarget={memoryTarget?.sessionId === activeId ? memoryTarget : undefined}
            models={models}
            agents={agents}
            selectedModel={selectedModel}
            onModelChange={(id) => {
              updateDraft({ textModel: activeId ? undefined : id });
              changeModel(id);
            }}
            params={params}
            onParamsChange={(next) => updateDraft({ params: next })}
            systemPrompt={systemPrompt}
            onSystemPromptChange={(value) => {
              systemPromptMutationGenerationRef.current += 1;
              if (activeId) setSystemPrompt(value);
              else updateDraft({ instructions: value });
            }}
            onSystemPromptDraftChange={() => {
              systemPromptMutationGenerationRef.current += 1;
            }}
            draftDefaults={draftDefaults}
            onDraftDefaultsChange={setDraftDefaults}
            onSettingsPendingChange={onSettingsPendingChange}
            chatBusy={chatBusy || uploading}
            onSessionUpdated={(updated) => {
              if (updated.id !== sessionIdRef.current) return;
              invalidateConsentVerification();
              // Generic settings responses cannot write consent. In particular,
              // an older PATCH must not restore a grant revoked while it ran.
              sessionListGenerationRef.current += 1;
              setSessions((current) =>
                current.map((session) => (session.id === updated.id ? { ...updated, toolConsent: session.toolConsent } : session)),
              );
              if (updated.model && updated.model !== selectedModel) {
                modelMutationGenerationsRef.current.set(
                  updated.id,
                  (modelMutationGenerationsRef.current.get(updated.id) ?? 0) + 1,
                );
              }
              persistedModelsRef.current.set(updated.id, updated.model);
              if ((updated.systemPrompt ?? "") !== systemPrompt) {
                systemPromptMutationGenerationRef.current += 1;
              }
              setSystemPrompt(updated.systemPrompt ?? "");
              if (updated.model) setSelectedModel(updated.model);
            }}
            onStartImagePrompt={startImagePrompt}
            onOpenLibrary={libraryEnabled ? openLibraryPage : undefined}
            libraryEnabled={libraryEnabled}
            attachmentCapabilities={attachmentCapabilities}
            voiceSettings={voiceSettingsProps}
            voiceLocked={voiceSelectionLocked}
            collapsed={!inspectorShown}
            onToggle={toggleInspector}
            openerRef={focusSection === "documents" ? contextOpenerRef : inspectorOpenerRef}
            focusRequest={inspectorFocusRequest}
            focusSection={focusSection}
          />
        ) : null}
      </div>

      {liveAvatarOnStage && view !== "chat" ? (
        <div className="live-mini">
          <LiveAvatarStage
            variant="mini"
            avatar={inlineVoice.avatar}
            active={inlineVoice.active}
            onEnd={inlineVoice.stop}
            onReturn={() => navigate("chat")}
          />
        </div>
      ) : null}

      <ConversationDeletionPanel
        open={deletionPanelOpen}
        sessionId={deletionPanelOpen ? deletionView.sessionId : null}
        onShowAll={() => setDeletionView({ owner, sessionId: null })}
        onClose={() => setDeletionView(null)}
        onDiscardSession={(id) => requestSessionDeletion(id, false)}
      />
      {imageEditTarget && imageOptions?.editingEnabled ? (
        <ImageEditDialog
          sessionId={imageEditTarget.sessionId}
          source={imageEditTarget.source}
          label={imageEditTarget.label}
          options={imageOptions}
          onClose={() => setImageEditTarget(null)}
          onEdited={handleImageEdited}
        />
      ) : null}
      {citationTarget && libraryEnabled && (
        <MediaPlayer
          doc={citationTarget.doc}
          seekToMs={citationTarget.seekToMs}
          onClose={() => setCitationTarget(null)}
        />
      )}
    </div>
  );
}
