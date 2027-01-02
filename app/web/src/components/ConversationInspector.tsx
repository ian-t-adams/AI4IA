"use client";

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";

import * as api from "@/lib/api";
import {
  createMemory,
  deleteMemory,
  getInspector,
  getLibrarySummary,
  listMemories,
  updateMemory,
  type InspectorSnapshot,
  type LibrarySummary,
  type MemoryItem,
  type MemoryList,
  type MemoryInspectorTarget,
} from "@/lib/inspector";
import type {
  AgentSummary,
  AttachmentCapabilities,
  ChatParams,
  ConversationDraftDefaults,
  ImageGenerationPreferences,
  ModelEntry,
  Session,
  ToolCatalogItem,
  ToolConsentSummary,
  ToolOverrides,
} from "@/lib/types";
import { isCurrentSessionGeneration } from "@/lib/sessionMutation";
import { inspectedSessionConsent, unverifiedSessionConsent, type SessionConsentView, type ToolConsentInspection } from "@/lib/toolConsent";
import { SessionToolConsentControls } from "./ToolConsentControls";
import { useSessionToolConsentMutation } from "./useSessionToolConsent";
import { HelpTooltip } from "./HelpTooltip";
import { ImageGenerationControls } from "./ImageGenerationControls";
import { SectionDisclosure, SectionTitle, type Section } from "./InspectorAccordion";
import { ModelPicker } from "./ModelPicker";
import { ParamControls } from "./ParamControls";
import { MemoryPreferenceControl } from "./MemoryPreferenceControl";
import { VoiceSettingsPanel, type VoiceSettingsPanelProps } from "./VoiceSettingsPanel";
import { useMediaQuery } from "./useMediaQuery";
import { useModalFocus, useModalKeyDown } from "./useModalFocus";

type Group = "setup" | "context" | "usage";
type LoadPhase = "idle" | "loading" | "ready" | "error";

/**
 * The inspector is two levels, not seven peers.
 *
 * Seven flat tabs never fit the 360px rail: at `flex-basis: 86px` with a 4px
 * gap only three fit per 344px row, so they wrapped 3/3/1 and the lone
 * seventh button stretched to full width — three ragged rows for what is
 * really three questions. Grouping answers those questions instead:
 *
 * - **Setup** — how this conversation runs. Model + sampling, the system
 *   prompt, the agent and its tools, and the Voice Live connection (which is
 *   just "the model for spoken turns"). Instructions is deliberately adjacent
 *   to Agent & tools: the prompt goes read-only precisely *because* a curated
 *   agent owns the conversation, and the picker that caused that is now one
 *   scroll away rather than one tab away.
 * - **Context** — what it can draw on. Session attachments, library
 *   documents, and durable memories are all injected context; they differ
 *   only in lifetime.
 * - **Usage** — what it has spent.
 *
 * A group's sections render as a WAI-ARIA accordion, exclusive within the
 * group (opening one closes its sibling), so the amount of DOM and scroll on
 * screen at any moment matches the old one-tab-at-a-time panel. A group
 * holding a single section skips the accordion entirely and renders that
 * section's content directly under its own heading.
 *
 * Keep `Section` and `Group` in sync with the tables below: the ids are
 * load-bearing for the `inspector-tab-*`, `inspector-panel-*`,
 * `inspector-section-*`, and `inspector-region-*` DOM ids.
 */
interface GroupDefinition {
  readonly id: Group;
  readonly label: string;
}

const GROUPS: readonly GroupDefinition[] = [
  { id: "setup", label: "Setup" },
  { id: "context", label: "Context" },
  { id: "usage", label: "Usage" },
];

/** Sibling ids per group, in render order, for accordion arrow-key roving. */
const SETUP_SECTION_IDS: readonly Section[] = [
  "model",
  "instructions",
  "tools",
  "voice",
];
const CONTEXT_SECTION_IDS: readonly Section[] = ["documents", "memory"];

/** Section opened the first time each group is shown. */
const DEFAULT_OPEN_SECTIONS: Record<Group, Section | null> = {
  setup: "model",
  context: "documents",
  usage: "usage",
};

function money(microUsd: number): string {
  return `$${(microUsd / 1_000_000).toFixed(4)}`;
}

function costLabel(
  knownMicroUsd: number,
  unknownRequests: number,
  totalRequests: number,
): string {
  if (totalRequests > 0 && unknownRequests >= totalRequests && knownMicroUsd === 0) {
    return "Unknown";
  }
  if (unknownRequests > 0) return `Known subtotal ${money(knownMicroUsd)}`;
  return money(knownMicroUsd);
}

function tokenLabel(
  knownTokens: number,
  unknownRequests: number,
  totalRequests: number,
): string {
  if (totalRequests > 0 && unknownRequests >= totalRequests && knownTokens === 0) {
    return "Unknown";
  }
  if (unknownRequests > 0) {
    const knownRequests = Math.max(0, totalRequests - unknownRequests);
    return `Known subtotal ${knownTokens.toLocaleString()} (${knownRequests}/${totalRequests} requests reported)`;
  }
  return knownTokens.toLocaleString();
}

export function ConversationInspector({
  sessionId,
  refreshKey,
  models,
  agents,
  selectedModel,
  onModelChange,
  params,
  onParamsChange,
  systemPrompt,
  onSystemPromptChange,
  onSystemPromptDraftChange,
  draftDefaults,
  onDraftDefaultsChange,
  onSessionUpdated,
  onSettingsPendingChange,
  chatBusy = false,
  sessionToolConsent,
  consentVerification,
  onToolConsentUpdated,
  onToolConsentSnapshot,
  onStartImagePrompt,
  onOpenLibrary,
  memoryTarget,
  libraryEnabled,
  attachmentCapabilities,
  voiceSettings,
  voiceLocked,
  collapsed,
  onToggle,
  openerRef,
  focusRequest = 0,
  focusSection = "model",
}: {
  sessionId: string | null;
  refreshKey: number;
  models: ModelEntry[];
  agents: AgentSummary[];
  selectedModel: string | null;
  onModelChange: (model: string) => void;
  params: ChatParams;
  onParamsChange: (params: ChatParams) => void;
  systemPrompt: string;
  onSystemPromptChange: (value: string) => void;
  onSystemPromptDraftChange: () => void;
  draftDefaults: ConversationDraftDefaults;
  onDraftDefaultsChange: (value: ConversationDraftDefaults) => void;
  onSessionUpdated: (session: Session) => void;
  onSettingsPendingChange?: (pending: boolean) => void;
  chatBusy?: boolean;
  sessionToolConsent?: ToolConsentSummary | null;
  consentVerification?: SessionConsentView;
  onToolConsentUpdated?: (session: Session) => void;
  onToolConsentSnapshot?: (sessionId: string, inspection: ToolConsentInspection) => void;
  onStartImagePrompt?: (preferences: ImageGenerationPreferences) => void;
  onOpenLibrary?: () => void;
  memoryTarget?: MemoryInspectorTarget;
  // Required, not defaulted: `/api/library/summary` 404s when the feature is
  // off, so an inspector that guesses renders a permanent error with a retry
  // button that can never succeed. A default would let a new call site inherit
  // that silently — the caller genuinely knows and must say.
  libraryEnabled: boolean;
  attachmentCapabilities: AttachmentCapabilities | null;
  voiceSettings?: Omit<VoiceSettingsPanelProps, "locked">;
  voiceLocked: boolean;
  collapsed: boolean;
  onToggle: () => void;
  /** The control that opens the inspector; focus returns to it on close. */
  openerRef?: RefObject<HTMLElement | null>;
  /** Incremented to reveal and focus the requested inspector controls. */
  focusRequest?: number;
  focusSection?: "model" | "documents" | "usage";
}) {
  const [group, setGroup] = useState<Group>("setup");
  const [openSections, setOpenSections] =
    useState<Record<Group, Section | null>>(DEFAULT_OPEN_SECTIONS);
  // The one section currently expanded in the active group, or null if the
  // user collapsed it. Every panel guard below reads this, so the render
  // shape stays "one section's content at a time" exactly as it was when
  // these were seven sibling tabs.
  const section = openSections[group];
  const [snapshot, setSnapshot] = useState<InspectorSnapshot | null>(null);
  const [tools, setTools] = useState<ToolCatalogItem[]>([]);
  const [draftInheritedTools, setDraftInheritedTools] = useState<string[]>([]);
  const [readOnlyTools, setReadOnlyTools] = useState<string[]>([]);
  const [draftRequiresTools, setDraftRequiresTools] = useState(false);
  const [memory, setMemory] = useState<MemoryList | null>(null);
  const [library, setLibrary] = useState<LibrarySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [phases, setPhases] = useState<Record<string, LoadPhase>>({
    snapshot: "idle",
    tools: "idle",
    memory: "idle",
    library: "idle",
  });
  const [sectionErrors, setSectionErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  const [memoryPending, setMemoryPending] = useState<string | null>(null);
  const [memoryError, setMemoryError] = useState<string | null>(null);
  const [memoryRetryId, setMemoryRetryId] = useState<string | null>(null);
  const [memoryConfirmId, setMemoryConfirmId] = useState<string | null>(null);
  const [memoryCreateText, setMemoryCreateText] = useState("");
  const [memoryEditId, setMemoryEditId] = useState<string | null>(null);
  const [memoryEditText, setMemoryEditText] = useState("");
  const [toolQuery, setToolQuery] = useState("");
  const [promptDraft, setPromptDraft] = useState(systemPrompt);
  const sectionGenerationRef = useRef({
    snapshot: 0,
    tools: 0,
    memory: 0,
    library: 0,
  });
  const mutationGenerationRef = useRef(0);
  const mountedRef = useRef(true);
  const activeSessionRef = useRef(sessionId);
  activeSessionRef.current = sessionId;
  const savedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const memoryConfirmRef = useRef<HTMLButtonElement>(null);
  const memoryTriggerRefs = useRef(new Map<string, HTMLButtonElement>());
  const previousMemoryConfirmRef = useRef<string | null>(null);
  const drawerReturnFocusRef = useRef<HTMLElement | null>(null);
  // Matches the shell's compact breakpoint (useWorkspacePanels COMPACT_QUERY).
  const drawer = useMediaQuery("(max-width: 1099px)") && !collapsed;
  const drawerFocusRef = useModalFocus<HTMLElement>(drawer, openerRef ?? drawerReturnFocusRef);
  const onDrawerKeyDown = useModalKeyDown<HTMLElement>(onToggle, drawer);

  useEffect(() => setPromptDraft(systemPrompt), [systemPrompt]);
  useEffect(() => {
    mountedRef.current = true;
    const sectionGenerations = sectionGenerationRef.current;
    return () => {
      mountedRef.current = false;
      mutationGenerationRef.current += 1;
      sectionGenerations.snapshot += 1;
    };
  }, []);
  useEffect(
    () => () => {
      if (savedTimerRef.current) clearTimeout(savedTimerRef.current);
    },
    [],
  );
  useEffect(() => {
    const previousId = previousMemoryConfirmRef.current;
    if (memoryConfirmId) {
      memoryConfirmRef.current?.focus();
    } else if (previousId) {
      const trigger = memoryTriggerRefs.current.get(previousId);
      if (trigger && !trigger.disabled) {
        trigger.focus();
      } else {
        document.getElementById("inspector-section-memory")?.focus();
      }
    }
    previousMemoryConfirmRef.current = memoryConfirmId;
  }, [memoryConfirmId]);
  const showSaved = useCallback((message: string) => {
    if (savedTimerRef.current) clearTimeout(savedTimerRef.current);
    setSaved(message);
    savedTimerRef.current = setTimeout(() => setSaved(null), 2000);
  }, []);

  const markResourceReady = useCallback((resource: "snapshot" | "tools" | "memory" | "library") => {
    // A partial retry must retire only its own error, not a failed sibling's.
    setSectionErrors((current) => {
      if (!(resource in current)) return current;
      const next = { ...current };
      delete next[resource];
      return next;
    });
    setPhases((current) => ({ ...current, [resource]: "ready" }));
  }, []);

  const loadSnapshot = useCallback(async () => {
    if (!mountedRef.current) return;
    const capturedSession = sessionId;
    const requestId = Symbol("consent-inspection");
    const generation = ++sectionGenerationRef.current.snapshot;
    setSnapshot((current) => current?.sessionId === capturedSession ? current : null);
    setSectionErrors((current) => {
      const next = { ...current };
      delete next.snapshot;
      return next;
    });
    if (!capturedSession) {
      setPhases((current) => ({ ...current, snapshot: "idle" }));
      return;
    }
    setPhases((current) => ({ ...current, snapshot: "loading" }));
    onToolConsentSnapshot?.(capturedSession, { phase: "loading", requestId });
    try {
      const value = await getInspector(capturedSession);
      if (
        !mountedRef.current || generation !== sectionGenerationRef.current.snapshot ||
        activeSessionRef.current !== capturedSession
      ) return;
      if (value.sessionId !== capturedSession) throw new Error("Inspector response did not match this conversation.");
      setSnapshot(value);
      onToolConsentSnapshot?.(capturedSession, { phase: "ready", requestId, value });
      if (value.instructions.editable) setPromptDraft(value.instructions.value ?? "");
      markResourceReady("snapshot");
    } catch (reason) {
      if (
        !mountedRef.current || generation !== sectionGenerationRef.current.snapshot ||
        activeSessionRef.current !== capturedSession
      ) return;
      setSectionErrors((current) => ({
        ...current,
        snapshot: (reason as Error).message || "Conversation settings unavailable",
      }));
      setPhases((current) => ({ ...current, snapshot: "error" }));
      onToolConsentSnapshot?.(capturedSession, { phase: "error", requestId });
    }
  }, [sessionId, onToolConsentSnapshot, markResourceReady]);

  const loadTools = useCallback(async () => {
    const capturedSession = sessionId;
    const generation = ++sectionGenerationRef.current.tools;
    setTools([]);
    setPhases((current) => ({ ...current, tools: "loading" }));
    try {
      const value = await api.getToolCatalog(
        capturedSession,
        capturedSession ? null : draftDefaults.agentName,
      );
      if (
        generation !== sectionGenerationRef.current.tools ||
        activeSessionRef.current !== capturedSession
      ) return;
      setTools(value.tools);
      setDraftInheritedTools(value.inheritedTools);
      setReadOnlyTools(value.readOnlyTools ?? []);
      setDraftRequiresTools(value.requiresTools ?? false);
      markResourceReady("tools");
    } catch (reason) {
      if (
        generation !== sectionGenerationRef.current.tools ||
        activeSessionRef.current !== capturedSession
      ) return;
      setSectionErrors((current) => ({ ...current, tools: (reason as Error).message }));
      setPhases((current) => ({ ...current, tools: "error" }));
    }
  }, [draftDefaults.agentName, sessionId, markResourceReady]);

  const loadMemory = useCallback(async () => {
    const generation = ++sectionGenerationRef.current.memory;
    setMemory(null);
    setPhases((current) => ({ ...current, memory: "loading" }));
    try {
      const value = await listMemories();
      if (generation !== sectionGenerationRef.current.memory) return;
      setMemory(value);
      markResourceReady("memory");
    } catch (reason) {
      if (generation !== sectionGenerationRef.current.memory) return;
      setSectionErrors((current) => ({ ...current, memory: (reason as Error).message }));
      setPhases((current) => ({ ...current, memory: "error" }));
    }
  }, [markResourceReady]);

  // Commit the tab before the drawer's first animation frame tries to focus it.
  useLayoutEffect(() => {
    if (focusRequest <= 0) return;
    const target = focusSection === "usage" ? "inspector-tab-usage" : `inspector-section-${focusSection}`;
    if (focusSection === "usage") setGroup("usage");
    else {
      const group = focusSection === "documents" ? "context" : "setup";
      setGroup(group);
      setOpenSections((current) => ({ ...current, [group]: focusSection }));
    }
    const frame = requestAnimationFrame(() => document.getElementById(target)?.focus());
    return () => cancelAnimationFrame(frame);
  }, [focusRequest, focusSection]);

  useEffect(() => {
    if (!memoryTarget) return;
    setGroup("context");
    setOpenSections((current) => ({ ...current, context: "memory" }));
    void loadMemory();
  }, [memoryTarget, loadMemory]);

  useEffect(() => {
    if (!memoryTarget || section !== "memory" || phases.memory !== "ready") return;
    const item = memory?.items.find((entry) => entry.id === memoryTarget.memoryId);
    const target = item
      ? document.getElementById(`inspector-memory-${encodeURIComponent(item.id)}`)
      : document.getElementById("inspector-section-memory");
    target?.focus();
  }, [memoryTarget, memory, section, phases.memory]);

  const loadLibrary = useCallback(async () => {
    // Left at "idle", not "error": the endpoint is gated, so calling it when
    // the feature is off produces a 404 the user can do nothing about. "Not
    // enabled" and "failed to load" are different facts and the panel says so.
    if (!libraryEnabled) {
      setLibrary(null);
      setPhases((current) => ({ ...current, library: "idle" }));
      return;
    }
    const generation = ++sectionGenerationRef.current.library;
    setLibrary(null);
    setPhases((current) => ({ ...current, library: "loading" }));
    try {
      const value = await getLibrarySummary();
      if (generation !== sectionGenerationRef.current.library) return;
      setLibrary(value);
      markResourceReady("library");
    } catch (reason) {
      if (generation !== sectionGenerationRef.current.library) return;
      setSectionErrors((current) => ({ ...current, library: (reason as Error).message }));
      setPhases((current) => ({ ...current, library: "error" }));
    }
  }, [libraryEnabled, markResourceReady]);

  const load = useCallback(async () => {
    await Promise.allSettled([
      loadSnapshot(),
      loadTools(),
      loadMemory(),
      loadLibrary(),
    ]);
  }, [loadLibrary, loadMemory, loadSnapshot, loadTools]);

  useEffect(() => {
    void refreshKey;
    setError(null);
    void load();
  }, [load, refreshKey]);

  useEffect(() => {
    mutationGenerationRef.current += 1;
    setSaving(false);
    onSettingsPendingChange?.(false);
    return () => onSettingsPendingChange?.(false);
  }, [sessionId, onSettingsPendingChange]);

  const runSessionMutation = useCallback(
    async (operation: () => Promise<Session>, successMessage: string) => {
      if (
        !sessionId ||
        snapshot?.sessionId !== sessionId ||
        phases.snapshot !== "ready" ||
        saving
      ) {
        setError("Wait for the current conversation settings to finish loading.");
        return;
      }
      const capturedSession = sessionId;
      const generation = ++mutationGenerationRef.current;
      // Releasing the pending state is a mutation too: an old A → B → A
      // completion must not unlock controls owned by a newer request.
      const isCurrent = () => mountedRef.current && isCurrentSessionGeneration(
        capturedSession,
        generation,
        activeSessionRef.current,
        mutationGenerationRef.current,
      );
      setSaving(true);
      onSettingsPendingChange?.(true);
      setSaved(null);
      try {
        const updated = await operation();
        if (!isCurrent()) return;
        onSessionUpdated(updated);
        await loadSnapshot();
        if (!isCurrent()) return;
        showSaved(successMessage);
      } catch (reason) {
        if (isCurrent()) setError(api.apiErrorDetail(reason));
      } finally {
        if (isCurrent()) {
          setSaving(false);
          onSettingsPendingChange?.(false);
        }
      }
    },
    [
      loadSnapshot,
      onSessionUpdated,
      onSettingsPendingChange,
      phases.snapshot,
      saving,
      sessionId,
      showSaved,
      snapshot?.sessionId,
    ],
  );

  const patch = useCallback(
    async (value: Parameters<typeof api.updateSession>[1]) => {
      if (!sessionId) {
        setError("This conversation has not been created yet.");
        return;
      }
      await runSessionMutation(
        () => api.updateSession(sessionId, value),
        "Saved",
      );
    },
    [runSessionMutation, sessionId],
  );
  const canMutate =
    Boolean(sessionId) &&
    snapshot?.sessionId === sessionId &&
    phases.snapshot === "ready" &&
    !saving;
  const consentMutation = useSessionToolConsentMutation(sessionId, (updated) => {
    // A successful mutation supplies a summary, not live activation proof.
    (onToolConsentUpdated ?? onSessionUpdated)(updated);
  }, {
    onStart: () => {
      sectionGenerationRef.current.snapshot += 1;
      setPhases((current) => ({ ...current, snapshot: "loading" }));
      if (sessionId) onToolConsentSnapshot?.(sessionId, { phase: "loading", requestId: Symbol("consent-mutation") });
    },
    // Reconcile even an ambiguous transport failure, with the hook's existing
    // session-generation guard preventing callbacks into a switched session.
    onSettled: () => { void loadSnapshot(); },
  });
  const localConsentView = snapshot?.sessionId === sessionId && phases.snapshot === "ready"
    ? inspectedSessionConsent(snapshot)
    : unverifiedSessionConsent(phases.snapshot === "error" ? "unavailable" : null);
  const consentView = consentVerification ?? localConsentView;
  const consentSummary = consentView.consent !== undefined ? consentView.consent
    : sessionToolConsent !== undefined ? sessionToolConsent
      : snapshot?.sessionId === sessionId ? snapshot.toolConsent : undefined;

  const updateDraft = useCallback(
    (value: Partial<ConversationDraftDefaults>) => {
      onDraftDefaultsChange({ ...draftDefaults, ...value });
      setSaved(null);
    },
    [draftDefaults, onDraftDefaultsChange],
  );
  // Exclusive within the active group: opening a section closes its sibling,
  // and re-activating the open one collapses it. Per-group memory means
  // coming back to a tab restores whichever section you were last using
  // there. Spelled out field by field rather than `{ ...current, [group]: v }`
  // so the result keeps its `Record<Group, …>` type instead of collapsing to
  // a string index signature under a union-typed computed key.
  const toggleSection = useCallback(
    (next: Section) => {
      setOpenSections((current) => {
        const value = current[group] === next ? null : next;
        return {
          setup: group === "setup" ? value : current.setup,
          context: group === "context" ? value : current.context,
          usage: group === "usage" ? value : current.usage,
        };
      });
    },
    [group],
  );
  const loading = Object.values(phases).some((phase) => phase === "loading");
  const createMemoryItem = useCallback(async () => {
    const text = memoryCreateText.trim();
    if (!text) return;
    setMemoryPending("create");
    setMemoryError(null);
    setMemoryRetryId(null);
    try {
      await createMemory(text);
      setMemoryCreateText("");
      setMemory(await listMemories());
      showSaved("Memory created");
    } catch (reason) {
      setMemoryError((reason as Error).message);
    } finally {
      setMemoryPending(null);
    }
  }, [memoryCreateText, showSaved]);
  const updateMemoryItem = useCallback(async (item: MemoryItem) => {
    const text = memoryEditText.trim();
    if (!text || !item.etag) return;
    setMemoryPending(item.id);
    setMemoryError(null);
    setMemoryRetryId(null);
    try {
      await updateMemory(item.id, text, item.etag);
      setMemoryEditId(null);
      setMemoryEditText("");
      setMemory(await listMemories());
      showSaved("Memory updated");
    } catch (reason) {
      setMemoryError((reason as Error).message);
    } finally {
      setMemoryPending(null);
    }
  }, [memoryEditText, showSaved]);
  const deleteMemoryItem = useCallback(async (item: MemoryItem) => {
    setMemoryPending(item.id);
    setMemoryConfirmId(null);
    setMemoryError(null);
    setMemoryRetryId(null);
    try {
      await deleteMemory(item.id, item.etag);
      if (memoryEditId === item.id) {
        setMemoryEditId(null);
        setMemoryEditText("");
      }
      setMemory(await listMemories());
      showSaved("Memory deleted");
    } catch (reason) {
      setMemoryError((reason as Error).message);
      setMemoryRetryId(item.id);
    } finally {
      setMemoryPending(null);
    }
  }, [memoryEditId, showSaved]);

  const selectedIds = useMemo(
    () => new Set(snapshot?.libraryDocuments.map((document) => document.id) ?? []),
    [snapshot],
  );
  const toolEntries = useMemo(() => {
    const query = toolQuery.trim().toLowerCase();
    return tools
      .filter(
        (tool) =>
          !query ||
          tool.label.toLowerCase().includes(query) ||
          tool.name.toLowerCase().includes(query) ||
          tool.description.toLowerCase().includes(query),
      )
      .sort((left, right) => left.label.localeCompare(right.label));
  }, [toolQuery, tools]);
  const selectedModelEntry =
    models.find((model) => model.id === selectedModel) ?? null;
  const modelToolsUnavailable = selectedModelEntry?.supportsTools === false;
  const toolsEnabled = sessionId
    ? snapshot?.tools.enabled !== false
    : draftDefaults.toolsEnabled !== false;
  const toolsReady = phases.tools === "ready" && (!sessionId || canMutate) && !chatBusy;
  const selectableTools = toolEntries.filter((tool) =>
    tool.available && tool.selectable && !readOnlyTools.includes(tool.name),
  );
  const requiresTools = sessionId ? snapshot?.tools.requiresTools : draftRequiresTools;
  function changeToolSelection(names: string[], checked: boolean) {
    const inheritedTools = sessionId ? snapshot?.tools.inherited ?? [] : draftInheritedTools;
    const overrides: ToolOverrides = sessionId
      ? snapshot?.tools.overrides ?? { added: snapshot?.tools.added ?? [], removed: snapshot?.tools.removed ?? [] }
      : draftDefaults.toolOverrides;
    const added = new Set(overrides.added);
    const removed = new Set(overrides.removed);
    for (const name of names) {
      if (checked) {
        removed.delete(name);
        if (!inheritedTools.includes(name)) added.add(name);
      } else {
        added.delete(name);
        if (inheritedTools.includes(name)) removed.add(name);
      }
    }
    if (added.size > 8 || removed.size > 16) {
      setError("A conversation supports 8 added and 16 removed tools. Narrow the search or change fewer selections.");
      return;
    }
    const toolOverrides = { added: [...added], removed: [...removed] };
    setError(null);
    if (sessionId) void patch({ toolOverrides });
    else updateDraft({ toolOverrides });
  }
  // What the currently-selected agent does, regardless of whether it came from
  // a live session snapshot or a not-yet-started conversation's draft default.
  const agentDescription = useMemo(() => {
    if (sessionId) return snapshot?.agent.description || null;
    if (!draftDefaults.agentName) return null;
    return agents.find((agent) => agent.name === draftDefaults.agentName)?.description || null;
  }, [agents, draftDefaults.agentName, sessionId, snapshot]);

  if (collapsed) return null;

  return (
    <aside
      ref={drawerFocusRef}
      onKeyDown={onDrawerKeyDown}
      className="conversation-inspector"
      aria-label="Conversation inspector"
      aria-busy={loading}
      role={drawer ? "dialog" : "complementary"}
      aria-modal={drawer ? true : undefined}
    >
      <header className="inspector-header">
        <div>
          <strong>{sessionId ? "Conversation" : "New conversation defaults"}</strong>
          <span aria-live="polite">
            {loading ? "Updating…" : sessionId ? "Inspector" : "Draft"}
          </span>
        </div>
        <button type="button" onClick={onToggle} aria-label="Collapse conversation inspector">
          ›
        </button>
      </header>

      <div className="inspector-nav" role="tablist" aria-label="Inspector sections">
        {GROUPS.map(({ id, label }, index) => (
          <button
            key={id}
            type="button"
            id={`inspector-tab-${id}`}
            role="tab"
            aria-selected={group === id}
            tabIndex={group === id ? 0 : -1}
            aria-controls={`inspector-panel-${id}`}
            onClick={() => setGroup(id)}
            onKeyDown={(event) => {
              let next = index;
              if (event.key === "ArrowRight" || event.key === "ArrowDown") {
                next = (index + 1) % GROUPS.length;
              } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
                next = (index - 1 + GROUPS.length) % GROUPS.length;
              } else if (event.key === "Home") {
                next = 0;
              } else if (event.key === "End") {
                next = GROUPS.length - 1;
              } else {
                return;
              }
              event.preventDefault();
              const nextId = GROUPS[next].id;
              setGroup(nextId);
              document.getElementById(`inspector-tab-${nextId}`)?.focus();
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {error ? <div className="inspector-error" role="alert">{error}</div> : null}
      <div
        className="inspector-save-state"
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        {saving
          ? "Saving…"
          : sessionId
            ? saved ?? ""
            : "Draft — applied when the conversation starts"}
      </div>

      <div
        id={`inspector-panel-${group}`}
        role="tabpanel"
        aria-labelledby={`inspector-tab-${group}`}
        className="inspector-body"
      >
        {group === "setup" ? (
          <div className="inspector-accordion">
            <SectionDisclosure
              id="model"
              label="Model"
              help="Selects the catalog model for this chat. Temperature changes variety, top-p limits the probability mass sampled, and max tokens caps output. Availability and ceilings come from the server catalog."
              expanded={section === "model"}
              siblings={SETUP_SECTION_IDS}
              onToggle={() => toggleSection("model")}
            >
              <section>
                {sessionId && phases.snapshot === "loading" ? (
                  <div className="inspector-empty">Loading model settings…</div>
                ) : sessionId && phases.snapshot === "error" ? (
                  <div className="inspector-error" role="alert">
                    {sectionErrors.snapshot}
                    <button type="button" onClick={() => void loadSnapshot()}>Retry</button>
                  </div>
                ) : (
                  <>
                    <ModelPicker
                      models={models}
                      value={selectedModel}
                      onChange={onModelChange}
                      disabled={Boolean(sessionId) && !canMutate}
                    />
                    <ParamControls
                      params={params}
                      onChange={onParamsChange}
                      model={models.find((model) => model.id === selectedModel) ?? null}
                      disabled={Boolean(sessionId) && !canMutate}
                    />
                  </>
                )}
                <p className="inspector-note">
                  Context window: {snapshot?.model.contextWindow?.toLocaleString() ?? "Unknown"} tokens
                </p>
              </section>
            </SectionDisclosure>

            <SectionDisclosure
              id="instructions"
              label="Instructions"
              help="The selected agent persona is authoritative. Without an agent, this saved system prompt is used for typed chat and injected into the next Voice Live connection."
              expanded={section === "instructions"}
              siblings={SETUP_SECTION_IDS}
              onToggle={() => toggleSection("instructions")}
            >
              <section>
                {!sessionId ? (
                  <>
                    <label htmlFor="conversation-system-prompt">System prompt</label>
                    <textarea
                      id="conversation-system-prompt"
                      rows={8}
                      value={promptDraft}
                      placeholder="Optional conversation instructions"
                      onChange={(event) => {
                        setPromptDraft(event.target.value);
                        onSystemPromptChange(event.target.value);
                      }}
                    />
                    <p className="inspector-note">
                      This draft is included when the first message, attachment, or Voice
                      Live connection creates the conversation.
                    </p>
                    <button
                      type="button"
                      onClick={() => {
                        setPromptDraft("");
                        onSystemPromptChange("");
                      }}
                    >
                      Reset
                    </button>
                  </>
                ) : phases.snapshot === "loading" ? (
                  <div className="inspector-empty">Loading effective instructions…</div>
                ) : phases.snapshot === "error" ? (
                  <div className="inspector-error" role="alert">
                    {sectionErrors.snapshot}
                    <button type="button" onClick={() => void loadSnapshot()}>Retry</button>
                  </div>
                ) : snapshot?.instructions.editable === false ? (
                  <>
                    <p className="inspector-note">
                      <strong>{snapshot.agent.displayName}</strong>
                      {snapshot.agent.description ? ` — ${snapshot.agent.description}` : null}
                    </p>
                    <label htmlFor="conversation-agent-instructions">
                      Agent instructions (read-only)
                    </label>
                    <textarea
                      id="conversation-agent-instructions"
                      rows={8}
                      readOnly
                      value={snapshot.instructions.value ?? ""}
                    />
                    <p className="inspector-note">
                      {snapshot.instructions.agentSource === "curated"
                        ? "This is a built-in agent managed by your administrator, so its instructions can't be changed here. To customize it, create your own agent in Agents & workflows — you can paste these instructions in as a starting point."
                        : "You own this agent. Edit its instructions in Agents & workflows."}
                    </p>
                  </>
                ) : snapshot ? (
                  <>
                    <label htmlFor="conversation-system-prompt">System prompt</label>
                    <textarea
                      id="conversation-system-prompt"
                      rows={8}
                      value={promptDraft}
                      placeholder="Optional conversation instructions"
                      onChange={(event) => {
                        setPromptDraft(event.target.value);
                        onSystemPromptDraftChange();
                      }}
                    />
                    <div className="inspector-actions">
                      <button
                        type="button"
                        disabled={!canMutate}
                        onClick={() => void patch({ systemPrompt: promptDraft })}
                      >
                        {saving ? "Saving…" : "Save"}
                      </button>
                      <button
                        type="button"
                        disabled={!canMutate}
                        onClick={() => {
                          setPromptDraft("");
                          void patch({ systemPrompt: "" });
                        }}
                      >
                        Reset
                      </button>
                    </div>
                  </>
                ) : null}
              </section>
            </SectionDisclosure>

            <SectionDisclosure
              id="tools"
              label="Agent & tools"
              help="Choose an agent or use the generic assistant, then choose its tools. Enabled app tools work without a pre-built agent. Permissions and any required confirmation still apply when a tool runs."
              expanded={section === "tools"}
              siblings={SETUP_SECTION_IDS}
              onToggle={() => toggleSection("tools")}
            >
              <section>
                <label>
                  Agent
                  <select
                    value={sessionId ? snapshot?.agent.name ?? "" : draftDefaults.agentName ?? ""}
                    disabled={chatBusy || (sessionId ? !canMutate : false)}
                    onChange={(event) => {
                      const agentName = event.target.value || null;
                      if (sessionId) {
                        void patch({ agentName });
                      } else {
                        updateDraft({ agentName });
                      }
                    }}
                  >
                    <option value="">Generic assistant</option>
                    {agents.filter((agent) => agent.enabled).map((agent) => (
                      <option key={agent.name} value={agent.name} title={agent.description || undefined}>
                        {agent.displayName}
                      </option>
                    ))}
                  </select>
                </label>
                {agentDescription ? <p className="inspector-note">{agentDescription}</p> : null}
                <label className="conversation-tools-toggle">
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label="Conversation tools"
                    aria-describedby="conversation-tools-help"
                    checked={toolsEnabled}
                    disabled={chatBusy || (sessionId ? !canMutate : false)}
                    onChange={(event) => {
                      const enabled = event.target.checked;
                      if (sessionId) void patch({ toolsEnabled: enabled });
                      else updateDraft({ toolsEnabled: enabled });
                    }}
                  />
                  Tools {toolsEnabled ? "on" : "off"}
                </label>
                <p id="conversation-tools-help" className="inspector-note">
                  For text chat in this conversation. Off pauses all tools and keeps your selections.
                  Automatic memory is separate in Context &gt; Memory. Voice Live is unchanged.
                </p>
                {!toolsEnabled && requiresTools ? (
                  <p className="inspector-note" role="status">
                    This agent requires tools. Turn tools on or choose the generic assistant before sending.
                  </p>
                ) : null}
                {tools.some((tool) => tool.source === "WebIQ" && tool.available) ? (
                  <p className="inspector-note">
                    Web search and browsing are included by default when tools are on.
                  </p>
                ) : null}
                <SessionToolConsentControls
                  sessionId={sessionId}
                  consent={consentSummary}
                  available={consentView.available}
                  active={consentView.active}
                  status={consentView.status}
                  canEnable={canMutate && toolsEnabled}
                  pending={consentMutation.pending}
                  error={consentMutation.error}
                  onChange={consentMutation.change}
                  onRefresh={() => void loadSnapshot()}
                />
                {sessionId ? (
                  <ImageGenerationControls
                    key={sessionId}
                    preferences={snapshot?.imagePreferences ?? null}
                    disabled={!canMutate || chatBusy || voiceLocked}
                    onSave={(imagePreferences) => void patch({ imagePreferences })}
                    onReset={() =>
                      void patch({
                        imagePreferences: {
                          models: [],
                          size: null,
                          quality: null,
                        },
                      })
                    }
                    onStart={() => {
                      if (snapshot?.imagePreferences) onStartImagePrompt?.(snapshot.imagePreferences);
                    }}
                  />
                ) : (
                  <p className="inspector-note">
                    Start the conversation to configure image generation for it.
                  </p>
                )}
                <label>
                  Search tools
                  <input
                    type="search"
                    value={toolQuery}
                    onChange={(event) => setToolQuery(event.target.value)}
                    placeholder="Name or capability"
                  />
                </label>
                {phases.tools === "loading" ? (
                  <div className="inspector-empty">Loading tools…</div>
                ) : null}
                {phases.tools === "error" ? (
                  <div className="inspector-error" role="alert">
                    {sectionErrors.tools}
                    <button type="button" onClick={() => void loadTools()}>Retry</button>
                  </div>
                ) : null}
                {phases.tools === "ready" && toolEntries.length > 0 ? (
                  <div className="tool-list-header">
                    <span>Tools</span>
                    <HelpTooltip label="How to read the tool list" size="sm">
                      Each row shows, in order: whether it&apos;s <strong>inherited</strong>{" "}
                      from the agent or app defaults, <strong>added</strong>/<strong>removed</strong> by
                      this conversation&apos;s overrides, and whether it&apos;s{" "}
                      <strong>effective</strong> right now. Then its{" "}
                      <strong>source</strong> and <strong>ownership</strong>; its{" "}
                      <strong>risk</strong> tier (safe, external, or destructive); whether
                      it <strong>needs approval</strong> — a per-call grant or valid,
                      explicitly enabled session consent satisfies that gate;
                      authorization is still checked for each call; its <strong>scopes</strong> (specific permissions it can
                      exercise); and
                      whether it&apos;s <strong>typed</strong> (schema-validated inputs) or{" "}
                      <strong>voice</strong>-capable (works during a Voice Live call).
                    </HelpTooltip>
                  </div>
                ) : null}
                {phases.tools === "ready" ? (
                  <>
                    <div className="inspector-actions">
                      <button type="button"
                        disabled={!toolsReady || !toolsEnabled || modelToolsUnavailable || !selectableTools.length}
                        onClick={() => changeToolSelection(selectableTools.map((tool) => tool.name), true)}>
                        Select all
                      </button>
                      <button type="button"
                        disabled={!toolsReady || !toolsEnabled || modelToolsUnavailable || !selectableTools.length}
                        onClick={() => changeToolSelection(selectableTools.map((tool) => tool.name), false)}>
                        Clear all
                      </button>
                    </div>
                    <p className="inspector-note">
                      Applies to selectable tools in this search, not permissions or approvals.
                      Clearing selections is not the all-tools-off switch.
                    </p>
                  </>
                ) : null}
                <div className="tool-list">
                  {toolEntries.map((tool, index) => {
                    const inherited = sessionId
                      ? snapshot?.tools.inherited.includes(tool.name) ?? false
                      : draftInheritedTools.includes(tool.name);
                    const selected = sessionId
                      ? (
                          snapshot?.tools.selected ??
                          (snapshot
                            ? [
                                ...snapshot.tools.inherited.filter(
                                  (name) => !snapshot.tools.removed.includes(name),
                                ),
                                ...snapshot.tools.added.filter(
                                  (name) => !snapshot.tools.removed.includes(name),
                                ),
                              ]
                            : [])
                        ).includes(tool.name)
                      : (
                          inherited ||
                          draftDefaults.toolOverrides.added.includes(tool.name)
                        ) &&
                        !draftDefaults.toolOverrides.removed.includes(tool.name);
                    const effective = toolsEnabled && selected && tool.available && !modelToolsUnavailable;
                    const added = sessionId
                      ? snapshot?.tools.added.includes(tool.name) ?? false
                      : draftDefaults.toolOverrides.added.includes(tool.name);
                    const removed = sessionId
                      ? snapshot?.tools.removed.includes(tool.name) ?? false
                      : draftDefaults.toolOverrides.removed.includes(tool.name);
                    const readOnly = readOnlyTools.includes(tool.name);
                    const lockedOut = tool.available && (!tool.selectable || readOnly);
                    const modelLockedOut = modelToolsUnavailable;
                    // Index-based, not name-based: aria-describedby (like all
                    // IDREFS attributes) is a whitespace-separated token list, so
                    // an id built from a raw tool name containing a space (e.g. a
                    // discovered tool literally named "foo bar") would silently
                    // split into two bogus tokens and break the association.
                    // A per-render index is always whitespace-free and unique.
                    const toolInputId = `tool-input-${index}`;
                    const toolStatusId = `tool-status-${index}`;
                    const toolLockedId = `tool-locked-${index}`;
                    const toolModelLockedId = `tool-model-locked-${index}`;
                    const describedBy = [
                      toolStatusId,
                      lockedOut ? toolLockedId : null,
                      modelLockedOut ? toolModelLockedId : null,
                    ]
                      .filter(Boolean)
                      .join(" ");
                    return (
                      // A <label> can only own one interactive control; nesting the
                      // HelpTooltip's own button inside it (as before) folded "Help:
                      // …" into the checkbox's computed name alongside the rest of
                      // the row's text. Use an explicit id/htmlFor pair scoped to
                      // just the visible label text, keep the tooltip as a sibling,
                      // and carry the rich status/lockout detail via
                      // aria-describedby instead of the accessible name.
                      <div key={tool.name} className="tool-row">
                        <input
                          type="checkbox"
                          id={toolInputId}
                          aria-describedby={describedBy}
                          checked={selected}
                          disabled={
                            !toolsReady || !toolsEnabled ||
                            modelLockedOut ||
                            !tool.available ||
                            !tool.selectable || readOnly
                          }
                          onChange={(event) => {
                            changeToolSelection([tool.name], event.target.checked);
                          }}
                        />
                        <span>
                          <label htmlFor={toolInputId}>
                            <strong>{tool.label}</strong>
                          </label>
                          {tool.description ? (
                            <HelpTooltip label={`${tool.label} description`} size="sm">
                              {tool.description}
                            </HelpTooltip>
                          ) : null}
                          <small id={toolStatusId}>
                            {inherited ? "inherited · " : ""}
                            {added ? "added · " : ""}
                            {removed ? "removed · " : ""}
                            {effective ? "effective · " : selected && !toolsEnabled ? "paused · " : "inactive · "}
                            {tool.source || "source unknown"} · {tool.ownership || "ownership unknown"} ·{" "}
                            {tool.risk ?? "risk unknown"}
                            {tool.requiresApproval === true
                              ? " · approval required"
                              : tool.requiresApproval === false
                                ? " · approval not required"
                                : " · approval unknown"}
                            {tool.scopes === null
                              ? " · scopes unknown"
                              : tool.scopes.length
                                ? ` · scopes: ${tool.scopes.join(", ")}`
                                : " · scopes: none"}
                            {` · typed ${tool.typed === null ? "unknown" : tool.typed ? "yes" : "no"} · voice ${tool.voice === null ? "unknown" : tool.voice ? "yes" : "no"}`}
                            {!tool.available && tool.detail ? ` · ${tool.detail}` : ""}
                          </small>
                          {lockedOut ? (
                            <small id={toolLockedId}>
                              {readOnly ? "Selected by the published source; change it at its source."
                                : tool.detail || "This tool is not available for conversation selection."}
                            </small>
                          ) : null}
                          {modelLockedOut ? (
                            <small id={toolModelLockedId}>
                              Can&apos;t enable for {selectedModelEntry?.displayName ?? "this model"} —
                              the selected model does not support tool calling.
                            </small>
                          ) : null}
                          {selected && (!tool.available || !tool.selectable) && !readOnly ? (
                            <button
                              type="button"
                              disabled={!toolsReady || !toolsEnabled || modelToolsUnavailable}
                              aria-label={`Remove unavailable ${inherited ? "inherited" : "added"} tool ${tool.name}`}
                              onClick={() => changeToolSelection([tool.name], false)}
                            >
                              Remove unavailable selection
                            </button>
                          ) : null}
                        </span>
                      </div>
                    );
                  })}
                  {phases.tools === "ready" && toolEntries.length === 0 ? (
                    <div className="inspector-empty">No tools match this search.</div>
                  ) : null}
                </div>
              </section>
            </SectionDisclosure>

            <SectionDisclosure
              id="voice"
              label="Voice"
              help="Provider, model, voice, locale, turn detection, noise, echo, and interruption settings apply to the next connection. Conversation instructions, agent, and tools are injected by the server."
              expanded={section === "voice"}
              siblings={SETUP_SECTION_IDS}
              onToggle={() => toggleSection("voice")}
            >
              <section>
                {voiceSettings ? (
                  <VoiceSettingsPanel {...voiceSettings} locked={voiceLocked} />
                ) : (
                  <div className="inspector-empty">Voice Live is not enabled.</div>
                )}
                <p className="inspector-note">Changes apply to the next Voice Live connection.</p>
              </section>
            </SectionDisclosure>
          </div>
        ) : null}

        {group === "context" ? (
          <div className="inspector-accordion">
            <SectionDisclosure
              id="documents"
              label="Documents"
              help="Session attachments are injected as bounded untrusted context. Selected ready library documents scope retrieval and citations. Upload limits and processing state remain server-authoritative."
              expanded={section === "documents"}
              siblings={CONTEXT_SECTION_IDS}
              onToggle={() => toggleSection("documents")}
            >
              <section>
                {phases.snapshot === "loading" || phases.library === "loading" ? (
                  <div className="inspector-empty">Loading document context…</div>
                ) : null}
                {phases.snapshot === "error" || phases.library === "error" ? (
                  <div className="inspector-error" role="alert">
                    {/* Both messages, not `??`: when both sections fail the
                        library's reason was silently discarded, so a user saw
                        one cause and a retry button for a different one. */}
                    {[sectionErrors.snapshot, sectionErrors.library]
                      .filter(Boolean)
                      .join(" · ")}
                    {phases.snapshot === "error" ? (
                      <button type="button" onClick={() => void loadSnapshot()}>Retry conversation context</button>
                    ) : null}
                    {phases.library === "error" ? (
                      <button type="button" onClick={() => void loadLibrary()}>Retry library insight</button>
                    ) : null}
                  </div>
                ) : null}
                {!libraryEnabled ? (
                  <p className="inspector-note">
                    The document library is not enabled in this environment, so
                    there is no library insight to show. Conversation context
                    below is unaffected.
                  </p>
                ) : null}
                {snapshot ? (
                  <p className="inspector-note">
                    Selection: {snapshot.librarySelectionMode === "legacy_all"
                      ? "All accessible documents (default)"
                      : `${snapshot.libraryDocuments.length} explicitly selected`}
                    {" · "}
                    {snapshot.attachments.length} session attachments
                    {" · "}snapshot generated {new Date(snapshot.generatedAt).toLocaleTimeString()}
                  </p>
                ) : !sessionId ? (
                  <p className="inspector-note">
                    Selection: {draftDefaults.libraryDocumentIds.length} documents for the
                    new conversation.
                  </p>
                ) : null}
                <p className="inspector-note">
                  {attachmentCapabilities
                    ? `Attach via ${attachmentCapabilities.ingestPath}; ${attachmentCapabilities.modalities.join(", ")}; ${attachmentCapabilities.maxBytes.toLocaleString()} bytes each; ${attachmentCapabilities.maxPerSessionDocuments} per conversation${
                        attachmentCapabilities.maxPerUserDocuments
                          ? `; ${attachmentCapabilities.maxPerUserDocuments} per library`
                          : ""
                      }.`
                    : "Attachment capabilities unavailable."}
                  {library
                    ? ` Library insight generated ${new Date(library.generatedAt).toLocaleTimeString()}.`
                    : ""}
                </p>
                <ul className="inspector-list">
                  {snapshot?.attachments.map((document) => (
                    <li key={document.id}>
                      <span>
                        {document.filename}
                        <small>
                          {document.contentType || "document"} · {document.size.toLocaleString()} bytes
                          {document.truncated ? " · truncated" : ""} · session context · citation metadata unavailable
                        </small>
                      </span>
                    </li>
                  ))}
                </ul>
                <ul className="inspector-list">
                  {snapshot?.libraryDocuments.map((document) => (
                    <li key={document.id}>
                      <span>
                        {document.filename}
                        <small>
                          {document.modality} · {document.size.toLocaleString()} bytes · {document.status}
                          {document.status === "ready"
                            ? ` · indexed ${document.chunkCount} chunks · citations ${document.citationReady ? "ready" : "partial"}`
                            : " · context pending"}
                          {document.error ? ` · ${document.error}` : ""}
                        </small>
                      </span>
                      <button
                        type="button"
                        aria-label={`Remove ${document.filename} from context`}
                        disabled={!canMutate}
                        onClick={() => {
                          if (!sessionId) return;
                          void runSessionMutation(
                            () => api.disassociateLibraryDocument(sessionId, document.id),
                            "Document removed",
                          );
                        }}
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ul>
                <h3>Recent library</h3>
                {library ? (
                  <p className="inspector-note">
                    {library.total} total ·{" "}
                    {Object.entries(library.byStatus)
                      .map(([name, count]) => `${count} ${name}`)
                      .join(", ") || "no status data"}
                    {" · "}
                    {Object.entries(library.byModality)
                      .map(([name, count]) => `${count} ${name}`)
                      .join(", ") || "no modality data"}
                  </p>
                ) : null}
                <ul className="inspector-list">
                  {library?.recent.map((document) => {
                    const selected = sessionId
                      ? selectedIds.has(document.id)
                      : draftDefaults.libraryDocumentIds.includes(document.id);
                    return (
                      <li key={document.id}>
                        <span>
                          {document.filename}
                          <small>
                            {document.modality} · {document.size.toLocaleString()} bytes · {document.status}
                            {document.error ? ` · ${document.error}` : ""}
                          </small>
                        </span>
                        <button
                          type="button"
                          aria-label={`${selected ? (sessionId ? "Added" : "Remove") : "Add"} ${document.filename}`}
                          disabled={sessionId ? !canMutate || selected : false}
                          onClick={() => {
                            if (sessionId) {
                              void runSessionMutation(
                                () => api.associateLibraryDocument(sessionId, document.id),
                                document.status === "ready"
                                  ? "Document added"
                                  : "Document selected; context will activate when ready",
                              );
                            } else {
                              updateDraft({
                                libraryDocumentIds: selected
                                  ? draftDefaults.libraryDocumentIds.filter(
                                      (id) => id !== document.id,
                                    )
                                  : [...draftDefaults.libraryDocumentIds, document.id],
                              });
                            }
                          }}
                        >
                          {selected ? (sessionId ? "Added" : "Remove") : "Add"}
                        </button>
                      </li>
                    );
                  })}
                  {phases.library === "ready" && library?.recent.length === 0 ? (
                    <li className="inspector-empty">No library documents yet.</li>
                  ) : null}
                </ul>
                {onOpenLibrary ? <button type="button" onClick={onOpenLibrary}>Open library</button> : null}
              </section>
            </SectionDisclosure>

            <SectionDisclosure
              id="memory"
              label="Memory"
              help="These durable memories are scoped to your authenticated identity. Create and edit make user-locked memories that automatic consolidation cannot change. Updates and deletes use version checks so a stale browser cannot overwrite newer data."
              expanded={section === "memory"}
              siblings={CONTEXT_SECTION_IDS}
              onToggle={() => toggleSection("memory")}
            >
              <section>
                {memory?.status !== "disabled" ? (
                  <MemoryPreferenceControl onChanged={() => void loadTools()} />
                ) : null}
                {memoryTarget?.memoryId && phases.memory === "ready" &&
                  !memory?.items.some((item) => item.id === memoryTarget.memoryId) ? (
                    <p role="status" className="inspector-note">
                      This reference is not in your current memory list. It may have been deleted
                      or be outside the recent items shown. The recorded receipt is unchanged.
                    </p>
                  ) : null}
                {phases.memory === "loading" ? (
                  <div className="inspector-empty">Loading memories…</div>
                ) : null}
                {phases.memory === "error" ? (
                  <div className="inspector-error" role="alert">
                    {sectionErrors.memory}
                    <button type="button" onClick={() => void loadMemory()}>Retry</button>
                  </div>
                ) : null}
                {memoryError ? (
                  <div className="inspector-error" role="alert">
                    {memoryError}
                    {memoryRetryId ? (
                      <button
                        type="button"
                        onClick={() => {
                          const item = memory?.items.find(
                            (memoryItem) => memoryItem.id === memoryRetryId,
                          );
                          if (item) void deleteMemoryItem(item);
                        }}
                      >
                        Retry
                      </button>
                    ) : null}
                  </div>
                ) : null}
                {phases.memory === "ready" && memory?.status !== "ok" ? (
                  <div className="inspector-empty">{memory?.detail ?? "Memory is unavailable."}</div>
                ) : null}
                {memory?.status === "ok" && memory.supportsCreate ? (
                  <form
                    className="memory-editor"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void createMemoryItem();
                    }}
                  >
                    <label htmlFor="new-memory">Add a memory</label>
                    <textarea
                      id="new-memory"
                      rows={3}
                      maxLength={2000}
                      value={memoryCreateText}
                      placeholder="A durable preference or fact to remember"
                      disabled={memoryPending !== null}
                      onChange={(event) => setMemoryCreateText(event.target.value)}
                    />
                    <div className="inspector-actions">
                      <button
                        type="submit"
                        disabled={!memoryCreateText.trim() || memoryPending !== null}
                      >
                        {memoryPending === "create" ? "Saving…" : "Save memory"}
                      </button>
                    </div>
                  </form>
                ) : null}
                {memory?.status === "ok" ? (
                  <ul className="inspector-list memory-list">
                    {memory.items.map((item) => {
                      const editing = memoryEditId === item.id;
                      return (
                        <li key={item.id} id={`inspector-memory-${encodeURIComponent(item.id)}`} tabIndex={-1}>
                          {editing ? (
                            <form
                              className="memory-editor"
                              onSubmit={(event) => {
                                event.preventDefault();
                                void updateMemoryItem(item);
                              }}
                            >
                              <label htmlFor={`memory-edit-${item.id}`}>
                                Edit memory
                              </label>
                              <textarea
                                id={`memory-edit-${item.id}`}
                                rows={3}
                                maxLength={2000}
                                value={memoryEditText}
                                disabled={memoryPending !== null}
                                onChange={(event) => setMemoryEditText(event.target.value)}
                              />
                              <div className="inspector-actions">
                                <button
                                  type="submit"
                                  disabled={
                                    !item.etag ||
                                    !memoryEditText.trim() ||
                                    memoryPending !== null
                                  }
                                >
                                  {memoryPending === item.id ? "Saving…" : "Save"}
                                </button>
                                <button
                                  type="button"
                                  disabled={memoryPending !== null}
                                  onClick={() => {
                                    setMemoryEditId(null);
                                    setMemoryEditText("");
                                  }}
                                >
                                  Cancel
                                </button>
                              </div>
                            </form>
                          ) : (
                            <>
                              <span>
                                {item.text}
                                <small>
                                  {item.source}
                                  {item.createdAt
                                    ? ` · ${new Date(item.createdAt).toLocaleDateString()}`
                                    : ""}
                                  {item.origin === "user" ? " · user managed" : ""}
                                </small>
                              </span>
                              <span className="inspector-actions">
                                {memory.supportsEdit && item.etag ? (
                                  <button
                                    type="button"
                                    aria-label={`Edit memory: ${item.text.slice(0, 80)}`}
                                    disabled={memoryPending !== null}
                                    onClick={() => {
                                      setMemoryEditId(item.id);
                                      setMemoryEditText(item.text);
                                      setMemoryConfirmId(null);
                                    }}
                                  >
                                    Edit
                                  </button>
                                ) : null}
                                {memory.supportsDelete ? (
                                  memoryConfirmId === item.id ? (
                                    <span className="memory-confirmation">
                                      <span>Delete this memory?</span>
                                      <button
                                        ref={memoryConfirmRef}
                                        type="button"
                                        aria-label={`Confirm deletion of memory: ${item.text.slice(0, 80)}`}
                                        disabled={memoryPending !== null}
                                        onClick={() => void deleteMemoryItem(item)}
                                      >
                                        {memoryPending === item.id ? "Deleting…" : "Confirm"}
                                      </button>
                                      <button
                                        type="button"
                                        aria-label={`Cancel deletion of memory: ${item.text.slice(0, 80)}`}
                                        disabled={memoryPending !== null}
                                        onClick={() => setMemoryConfirmId(null)}
                                      >
                                        Cancel
                                      </button>
                                    </span>
                                  ) : (
                                    <button
                                      ref={(element) => {
                                        if (element) {
                                          memoryTriggerRefs.current.set(item.id, element);
                                        } else {
                                          memoryTriggerRefs.current.delete(item.id);
                                        }
                                      }}
                                      type="button"
                                      aria-label={`Delete memory: ${item.text.slice(0, 80)}`}
                                      disabled={memoryPending !== null}
                                      onClick={() => {
                                        setMemoryConfirmId(item.id);
                                        setMemoryEditId(null);
                                        setMemoryEditText("");
                                      }}
                                    >
                                      Delete
                                    </button>
                                  )
                                ) : null}
                              </span>
                            </>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                ) : null}
                {memory?.status === "ok" && memory.items.length === 0 ? (
                  <div className="inspector-empty">No saved memories.</div>
                ) : null}
              </section>
            </SectionDisclosure>
          </div>
        ) : null}

        {group === "usage" ? (
          <section>
            <SectionTitle
              title="Usage"
              help="Turn and rolling 30-day totals come from the caller-owned usage ledger. Token or cost values are shown as unknown when the provider did not report usage or no price was available."
            />
            {phases.snapshot === "loading" ? (
              <div className="inspector-empty">Loading usage…</div>
            ) : null}
            {phases.snapshot === "error" ? (
              <div className="inspector-error" role="alert">
                {sectionErrors.snapshot}
                <button type="button" onClick={() => void loadSnapshot()}>Retry</button>
              </div>
            ) : null}
            <dl className="usage-grid">
              <div><dt>Conversation requests</dt><dd>{snapshot?.sessionUsage.totalRequests.toLocaleString() ?? "Unavailable"}</dd></div>
              <div>
                <dt>Conversation tokens</dt>
                <dd>
                  {snapshot
                    ? tokenLabel(
                        snapshot.sessionUsage.totalTokens,
                        snapshot.sessionUsage.unknownUsageRequests,
                        snapshot.sessionUsage.totalRequests,
                      )
                    : "Unavailable"}
                </dd>
              </div>
              <div>
                <dt>Conversation cost</dt>
                <dd>
                  {snapshot
                    ? costLabel(
                        snapshot.sessionUsage.totalCostMicroUsd,
                        snapshot.sessionUsage.costUnknownRequests,
                        snapshot.sessionUsage.totalRequests,
                      )
                    : "Unavailable"}
                </dd>
              </div>
              <div>
                <dt>Last 30 days tokens</dt>
                <dd>
                  {snapshot
                    ? tokenLabel(
                        snapshot.monthlyUsage.totalTokens,
                        snapshot.monthlyUsage.unknownUsageRequests,
                        snapshot.monthlyUsage.totalRequests,
                      )
                    : "Unavailable"}
                </dd>
              </div>
              <div>
                <dt>Last 30 days cost</dt>
                <dd>
                  {snapshot
                    ? costLabel(
                        snapshot.monthlyUsage.totalCostMicroUsd,
                        snapshot.monthlyUsage.costUnknownRequests,
                        snapshot.monthlyUsage.totalRequests,
                      )
                    : "Unavailable"}
                </dd>
              </div>
              <div>
                <dt>Latest-turn prompt pressure</dt>
                <dd>
                  {snapshot?.sessionUsage.latest?.usageKnown &&
                  snapshot.sessionUsage.latest.promptTokens != null &&
                  snapshot.model.contextWindow &&
                  snapshot.sessionUsage.latest.model === snapshot.model.id
                    ? `${Math.min(
                        100,
                        (snapshot.sessionUsage.latest.promptTokens /
                          snapshot.model.contextWindow) *
                          100,
                      ).toFixed(1)}%`
                    : snapshot?.sessionUsage.latest &&
                        snapshot.sessionUsage.latest.model !== snapshot.model.id
                      ? `Unavailable (latest turn used ${snapshot.sessionUsage.latest.model})`
                      : "Unavailable"}
                </dd>
              </div>
            </dl>
            {(snapshot?.sessionUsage.unknownUsageRequests ?? 0) > 0 ||
            (snapshot?.sessionUsage.costUnknownRequests ?? 0) > 0 ? (
              <p className="inspector-note">Some usage or cost is unknown; totals include known values only.</p>
            ) : null}
            {snapshot?.sessionUsage.truncated ? (
              <p className="inspector-note">
                Partial coverage: newest {snapshot.sessionUsage.coveredRequests} requests,
                {snapshot.sessionUsage.coverageStart
                  ? ` from ${new Date(snapshot.sessionUsage.coverageStart).toLocaleString()}`
                  : ""}.
              </p>
            ) : null}
            {snapshot?.sessionUsage.latest ? (
              <p className="inspector-note">
                Latest turn: {snapshot.sessionUsage.latest.model} ·{" "}
                {new Date(snapshot.sessionUsage.latest.createdAt).toLocaleString()} ·{" "}
                {!snapshot.sessionUsage.latest.usageKnown
                  ? snapshot.sessionUsage.latest.billingUnit &&
                    snapshot.sessionUsage.latest.billableUnits
                    ? `${snapshot.sessionUsage.latest.billableUnits} ${snapshot.sessionUsage.latest.billingUnit}${snapshot.sessionUsage.latest.billableUnits === 1 ? "" : "s"}`
                    : "usage unknown"
                  : snapshot.sessionUsage.latest.usageComplete
                    ? "complete usage"
                    : "partial usage"}
              </p>
            ) : phases.snapshot === "ready" ? (
              <div className="inspector-empty">No metered turns in this conversation.</div>
            ) : null}
          </section>
        ) : null}
      </div>
    </aside>
  );
}
