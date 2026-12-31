// @vitest-environment jsdom
import { act, cleanup, fireEvent, render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PhotoAvatar, PhotoAvatarConfig } from "@/lib/photoAvatars";
import { voiceProviderCatalog } from "@/lib/data/voice_provider_catalog";
import { VOICE_PREFERENCES_STORAGE_NAME } from "@/lib/voicePreferences";
import type { Message, ToolCatalogItem } from "@/lib/types";
import { ChatApp } from "./ChatApp";
import { MemoryPreferenceProvider } from "./MemoryPreferenceProvider";
import { CHAT_MODEL_CATALOG, resetChatAppMocks } from "./chatTestFixtures";

function render(ui: ReactElement) {
  const result = rtlRender(ui, { wrapper: MemoryPreferenceProvider });
  const utilities = screen.queryByRole("button", { name: "Settings & more" });
  if (utilities) fireEvent.click(utilities);
  return result;
}

const mocks = vi.hoisted(() => ({
  listModels: vi.fn(),
  listSessions: vi.fn(),
  listAgents: vi.fn(),
  getAttachmentCapabilities: vi.fn(),
  listMessages: vi.fn(),
  listDocuments: vi.fn(),
  listLibraryDocuments: vi.fn(),
  listSharedWithMe: vi.fn(),
  createSession: vi.fn(),
  streamChat: vi.fn(),
  toolCatalog: [] as ToolCatalogItem[],
  getToolCatalog: vi.fn(),
  updateSession: vi.fn(),
  getInspector: vi.fn(),
  listMemories: vi.fn(),
  getLibrarySummary: vi.fn(),
  createMemory: vi.fn(),
  updateMemory: vi.fn(),
  deleteMemory: vi.fn(),
  appendVoiceTurns: vi.fn(),
  // ChatApp reads image options on mount to gate image editing; editing stays off here.
  getCompareOptions: vi.fn(async () => ({ enabled: false })),
  getImageOptions: vi.fn(async () => ({
    maxSelectedModels: 3, currency: "USD", priceVersion: null, models: [],
  })),
  apiFetch: vi.fn(),
  getVoiceLiveConfig: vi.fn(),
  voiceEnabled: false,
  avatarRequired: false,
  libraryEnabled: false,
  voiceSupported: false,
  voiceActive: false,
  voiceSaving: false,
  avatarVideoSupported: true,
  voiceAvatar: null as null | {
    element: HTMLVideoElement | null;
    label: string;
    unsupported: boolean;
    failure: null;
    started: boolean;
    speaking: boolean;
    idleEndsAt: null;
    sessionEndsAt: null;
    playbackBlocked: boolean;
    resume: () => void;
  },
  useInlineVoiceLive: vi.fn(),
  startVoice: vi.fn(),
  stopVoice: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...mocks, ApiError: actual.ApiError, apiErrorDetail: actual.apiErrorDetail };
});
// Photo avatars talk to the API through apiFetch; everything else stays real.
vi.mock("@/lib/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth")>()),
  apiFetch: mocks.apiFetch,
}));
vi.mock("@/lib/inspector", () => ({
  getInspector: mocks.getInspector,
  listMemories: mocks.listMemories,
  getLibrarySummary: mocks.getLibrarySummary,
  createMemory: mocks.createMemory,
  updateMemory: mocks.updateMemory,
  deleteMemory: mocks.deleteMemory,
}));
vi.mock("./VoiceLiveProvider", () => ({
  useVoiceLiveConfig: () => ({ enabled: mocks.voiceEnabled, toolsAvailable: true, avatarRequired: mocks.avatarRequired }),
}));
vi.mock("@/lib/avatarVideo", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/avatarVideo")>()),
  supportsAvatarVideo: () => mocks.avatarVideoSupported,
}));
vi.mock("./LibraryProvider", () => ({
  useLibraryConfig: () => ({ enabled: mocks.libraryEnabled }),
}));
vi.mock("./CustomToolsProvider", () => ({
  useCustomToolsConfig: () => ({ enabled: false }),
}));
vi.mock("./AdminLink", () => ({ AdminLink: () => null }));
vi.mock("./UserMenu", () => ({ UserMenu: () => null }));
vi.mock("./MessageList", () => ({
  MessageList: ({ messages }: { messages: Message[] }) => (
    <div aria-label="Conversation">
      {messages.map((message) => <p key={message.id}>{message.content}</p>)}
    </div>
  ),
}));
vi.mock("./InlineVoiceLive", () => ({
  InlineVoiceLiveStatus: () => null,
  mergeDisplayMessages: (messages: unknown[]) => messages,
  voiceMessagesForSession: () => [],
  useInlineVoiceLive: (options: unknown) => {
    mocks.useInlineVoiceLive(options);
    return {
      active: mocks.voiceActive,
      supported: mocks.voiceSupported,
      phase: mocks.voiceActive ? "listening" : "idle",
      saving: mocks.voiceSaving,
      persistenceError: null,
      error: null,
      start: mocks.startVoice,
      stop: mocks.stopVoice,
      exitLocked: false,
      messages: [],
      boundSessionId: null,
      avatar: mocks.voiceAvatar,
      sendText: () => true,
    };
  },
}));

const DISABLED: PhotoAvatarConfig = {
  enabled: false,
  available: false,
  reason: "disabled",
  canCreate: false,
  limits: null,
  attributes: null,
  attestation: null,
  disclosure: null,
  pricing: null,
  feedback: null,
};

const ENABLED: PhotoAvatarConfig = {
  enabled: true,
  available: false,
  reason: "capability_unavailable",
  canCreate: false,
  limits: {
    maxAvatars: 5,
    avatarCount: 0,
    maxCreationsPerDay: 5,
    creationsInLastDay: 0,
    nextCreationAt: null,
    promptMaxChars: 1000,
    displayNameMaxChars: 60,
  },
  attributes: { gender: [], age: [], ethnicity: [], style: [] },
  attestation: { version: "v1", statements: [] },
  disclosure: { label: "AI-generated", text: "Synthetic." },
  pricing: { currency: "USD", estimatedUsdPerAvatar: null, known: false, priceVersion: null },
  feedback: { reasons: ["other"], detailsMaxChars: 1000, microsoftReportUrl: "https://aka.ms/reportabuse" },
};

const READY: PhotoAvatar = {
  id: "a".repeat(32),
  displayName: "Office guide",
  prompt: "A fictional adult office guide.",
  attributes: { gender: null, age: null, ethnicity: null, style: null },
  status: "ready",
  failure: null,
  preview: null,
  disclosure: { aiGenerated: true, label: "AI-generated" },
  cost: { currency: "USD", estimatedUsd: 2, known: true, priceVersion: "v1", basis: "per_avatar" },
  usable: true,
  reported: false,
  createdAt: "2026-09-26T12:00:00Z",
  updatedAt: "2026-09-26T12:00:00Z",
  readyAt: "2026-09-26T12:00:00Z",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function serve(config: PhotoAvatarConfig | Error, avatars: PhotoAvatar[] = []) {
  mocks.apiFetch.mockImplementation(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === "/api/decisions/options") return json({ models: [] });
    if (path === "/api/photo-avatars/config") {
      if (config instanceof Error) throw config;
      return json(config);
    }
    if (path === "/api/photo-avatars") return json({ avatars });
    return json({ detail: "Not found.", code: "not_found" }, 404);
  });
}

function configReads() {
  return mocks.apiFetch.mock.calls.filter(([input]) => String(input) === "/api/photo-avatars/config");
}

beforeEach(() => {
  resetChatAppMocks(mocks);
  mocks.apiFetch.mockReset();
  mocks.voiceEnabled = false;
  mocks.avatarRequired = false;
  mocks.libraryEnabled = false;
  mocks.voiceSupported = false;
  mocks.voiceActive = false;
  mocks.voiceSaving = false;
  mocks.avatarVideoSupported = true;
  mocks.voiceAvatar = null;
  mocks.getVoiceLiveConfig.mockResolvedValue({
    defaultProviderId: "azure_openai",
    enabledProviderIds: ["azure_openai", "speech_voice_live"],
    providers: [...voiceProviderCatalog.providers],
  });
  window.localStorage.clear();
});

function enableVoice() {
  mocks.voiceEnabled = true;
  mocks.voiceSupported = true;
  mocks.listModels.mockResolvedValue({
    ...CHAT_MODEL_CATALOG,
    models: [
      ...CHAT_MODEL_CATALOG.models,
      { ...CHAT_MODEL_CATALOG.models[0], id: "gpt-realtime", displayName: "GPT Realtime", category: "realtime" },
    ],
  });
  serve({ ...ENABLED, available: true, reason: "available" }, [READY]);
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("photo avatars in the workspace", () => {
  it.each([true, false])("intersects the web tools switch with the Speech API setting: %s", async (toolsAvailable) => {
    enableVoice();
    mocks.getVoiceLiveConfig.mockResolvedValue({
      defaultProviderId: "speech_voice_live", enabledProviderIds: ["speech_voice_live"],
      providers: [...voiceProviderCatalog.providers], toolsAvailable,
    });
    render(<ChatApp />);
    await waitFor(() => expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(
      expect.objectContaining({ config: expect.objectContaining({ enabled: true, toolsAvailable }) }),
    ));
  });

  it("opens an authenticated avatar link without browsing, creating, or starting voice", async () => {
    const path = `/api/photo-avatars/${READY.id}`;
    window.history.replaceState(null, "", `/#/avatars/${READY.id}`);
    mocks.apiFetch.mockImplementation(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/photo-avatars/config") return json({ ...ENABLED, available: true });
      if (String(input) === path) return json(READY);
      return json({ code: "not_found" }, 404);
    });
    try {
      render(<ChatApp />);
      expect(await screen.findByRole("heading", { name: READY.displayName })).toBeVisible();
      expect(mocks.apiFetch.mock.calls.map(([input]) => String(input))).not.toContain("/api/photo-avatars");
      expect(mocks.apiFetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
      expect(mocks.voiceAvatar).toBeNull();
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("previews a live voice model without persisting preferences or starting the microphone", async () => {
    enableVoice();
    render(<ChatApp />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Voice" }));
    await user.click(screen.getByRole("button", { name: "Find a model" }));
    await user.selectOptions(screen.getByLabelText("Filter by task"), "Voice");
    const dialog = within(screen.getByRole("dialog", { name: "Find a model" }));
    await user.click(dialog.getAllByRole("button", { name: /live conversation/ })[0]);
    expect(mocks.startVoice).not.toHaveBeenCalled();
    expect(mocks.createSession).not.toHaveBeenCalled();
    expect(window.localStorage.getItem(VOICE_PREFERENCES_STORAGE_NAME)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Start talking" }));
    expect(mocks.startVoice).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["the server reports it disabled", DISABLED],
    ["the config read fails", new TypeError("Failed to fetch")],
  ])("offers no entry when %s", async (_label, config) => {
    serve(config);
    render(<ChatApp />);
    await screen.findByRole("button", { name: "Session A" });
    await waitFor(() => expect(configReads()).toHaveLength(1));
    // Let the settled read commit before asserting the entry stayed absent.
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("button", { name: "Photo avatars" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Photo avatars" })).toBeNull();
    expect(mocks.apiFetch.mock.calls.map(([input]) => String(input)).sort()).toEqual([
      "/api/decisions/options",
      "/api/photo-avatars/config",
      "/api/video-jobs/capability",
    ]);
  });

  it("offers the entry and opens the gallery when the server reports it enabled", async () => {
    // Control for the test above: only `enabled` differs.
    const user = userEvent.setup();
    serve(ENABLED);
    render(<ChatApp />);
    const entry = await screen.findByRole("button", { name: "Photo avatars" });
    await user.click(entry);
    // The gallery is a page in the workspace, addressed by the URL hash.
    const page = await screen.findByRole("region", { name: "Photo avatars" });
    expect(entry).toHaveAttribute("aria-current", "page");
    expect(window.location.hash).toBe("#/avatars");
    expect(await within(page).findByText(/Limited Access approval/)).toBeInTheDocument();
    expect(await within(page).findByText(/No avatars yet/)).toBeInTheDocument();
    expect(mocks.apiFetch.mock.calls.map(([input]) => String(input))).toContain("/api/photo-avatars");
    await waitFor(() =>
      expect(within(page).getByRole("heading", { level: 1, name: "Photo avatars" })).toHaveFocus(),
    );
    // Choosing a conversation returns to it.
    await user.click(screen.getByRole("button", { name: "Session A" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Photo avatars" })).toBeNull());
    expect(window.location.hash).toBe("");
    expect(entry).not.toHaveAttribute("aria-current");
  });

  it("skips unsupported document, library, and avatar-config reads when selecting a pilot session", async () => {
    mocks.libraryEnabled = true;
    mocks.listMessages.mockResolvedValue([{
      id: "loaded-user",
      sessionId: "A",
      userId: "u1",
      role: "user",
      content: "Loaded conversation",
      status: "complete",
      model: "gpt-5.2",
      agent: null,
      createdAt: "2026-10-22T00:00:00Z",
    } satisfies Message]);
    serve(DISABLED);
    const user = userEvent.setup();
    render(<ChatApp chatPilotCompatibilityEnabled />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await screen.findByText("Loaded conversation");

    expect(mocks.listDocuments).not.toHaveBeenCalled();
    expect(mocks.listLibraryDocuments).not.toHaveBeenCalled();
    expect(mocks.listSharedWithMe).not.toHaveBeenCalled();
    expect(configReads()).toHaveLength(0);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("retains document, library, and avatar-config reads when pilot mode is off", async () => {
    mocks.libraryEnabled = true;
    mocks.listMessages.mockResolvedValue([{
      id: "loaded-user",
      sessionId: "A",
      userId: "u1",
      role: "user",
      content: "Loaded conversation",
      status: "complete",
      model: "gpt-5.2",
      agent: null,
      createdAt: "2026-10-22T00:00:00Z",
    } satisfies Message]);
    serve(DISABLED);
    const user = userEvent.setup();
    render(<ChatApp />);
    await screen.findByRole("button", { name: "Session A" });
    await waitFor(() => expect(configReads()).toHaveLength(1));
    await user.click(screen.getByRole("button", { name: "Session A" }));
    await screen.findByText("Loaded conversation");

    expect(mocks.listDocuments).toHaveBeenCalledWith("A");
    expect(mocks.listLibraryDocuments).toHaveBeenCalledOnce();
    expect(mocks.listSharedWithMe).toHaveBeenCalledOnce();
    expect(configReads()).toHaveLength(1);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("gallery-to-voice integration", () => {
  it("keeps the dedicated avatar relay inactive without matching API posture", async () => {
    enableVoice();
    mocks.avatarRequired = true;
    render(<ChatApp />);
    await screen.findByRole("button", { name: "Photo avatars" });
    await waitFor(() => expect(mocks.getVoiceLiveConfig).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Start live voice conversation" })).toBeNull();
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(
      expect.objectContaining({ config: expect.objectContaining({ enabled: false }) }),
    );
  });

  it("offers only an owned avatar start when Speech is restricted to avatars", async () => {
    enableVoice();
    mocks.avatarRequired = true;
    mocks.getVoiceLiveConfig.mockResolvedValue({
      defaultProviderId: "speech_voice_live", enabledProviderIds: ["speech_voice_live"],
      providers: [...voiceProviderCatalog.providers], avatarRequired: true, toolsAvailable: false,
    });
    serve({ ...ENABLED, useAvailable: true, creationEnabled: false, canDelete: false }, [READY]);
    const user = userEvent.setup();
    render(<ChatApp />);
    const microphone = await screen.findByRole("button", { name: "Start live voice conversation" });
    expect(microphone).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Talk live" })).toBeNull();
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    await user.click(await screen.findByRole("button", { name: "Use Office guide in Voice Live" }));
    const start = await screen.findByRole("button", { name: "Start talking" });
    await waitFor(() => expect(start).toBeEnabled());
    expect(mocks.startVoice).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Voice only" })).toBeNull();
    await user.click(start);
    expect(mocks.startVoice).toHaveBeenCalledOnce();
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
      config: expect.objectContaining({ avatarRequired: true }),
      avatar: { id: READY.id, label: "AI-generated" },
    }));
    await user.click(screen.getByRole("button", { name: "Clear avatar" }));
    expect(screen.getByRole("button", { name: "Start live voice conversation" })).toBeDisabled();
  });

  it("announces why the Voice task cannot start talking yet", async () => {
    enableVoice();
    mocks.avatarRequired = true;
    mocks.getVoiceLiveConfig.mockResolvedValue({
      defaultProviderId: "speech_voice_live", enabledProviderIds: ["speech_voice_live"],
      providers: [...voiceProviderCatalog.providers], avatarRequired: true, toolsAvailable: false,
    });
    serve({ ...ENABLED, useAvailable: true, creationEnabled: false, canDelete: false }, [READY]);
    const user = userEvent.setup();
    render(<ChatApp />);
    const tasks = await screen.findByRole("group", { name: "Composer tasks" });
    await user.click(await within(tasks).findByRole("button", { name: "Voice" }));
    const start = screen.getByRole("button", { name: "Start talking" });
    expect(start).toBeDisabled();
    expect(within(start.parentElement!).getByRole("status"))
      .toHaveTextContent("Choose a ready avatar before starting live voice.");
  });

  it("uses a newly ready avatar that was absent from the initial live-voice snapshot", async () => {
    enableVoice();
    serve({ ...ENABLED, available: true, reason: "available" }, []);
    const user = userEvent.setup();
    render(<ChatApp />);
    await waitFor(() => expect(mocks.apiFetch.mock.calls.filter(
      ([input]) => String(input) === "/api/photo-avatars",
    )).toHaveLength(1));
    const newlyReady = { ...READY, id: "b".repeat(32), displayName: "New guide" };
    serve({ ...ENABLED, available: true, reason: "available" }, [newlyReady]);
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    await user.click(await screen.findByRole("button", { name: "Use New guide in Voice Live" }));
    const start = await screen.findByRole("button", { name: "Start talking" });
    await waitFor(() => expect(start).toBeEnabled());
    expect(screen.getByRole("heading", { name: "Talk with New guide" })).toHaveFocus();
    await user.click(start);
    expect(mocks.startVoice).toHaveBeenCalledTimes(1);
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
      providerId: "speech_voice_live", avatar: { id: newlyReady.id, label: "AI-generated" },
    }));
  });

  it("selects the owned avatar and Azure Speech, then starts only on an explicit talking action", async () => {
    enableVoice();
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    await user.click(await screen.findByRole("button", { name: "Use Office guide in Voice Live" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Photo avatars" })).toBeNull());
    const card = await screen.findByRole("region", { name: "Avatar voice" });
    const start = within(card).getByRole("button", { name: "Start talking" });
    await waitFor(() => expect(start).toBeEnabled());
    expect(within(card).getByText("Talk with Office guide")).toBeInTheDocument();
    expect(within(card).getByText(/billed while the session is connected/)).toBeInTheDocument();
    expect(mocks.startVoice).not.toHaveBeenCalled();
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
      providerId: "speech_voice_live",
      avatar: { id: READY.id, label: "AI-generated" },
    }));
    const saved = JSON.parse(window.localStorage.getItem(VOICE_PREFERENCES_STORAGE_NAME)!);
    expect(saved.provider).toBe("speech_voice_live");
    expect(saved.speechAvatarId).toBe(READY.id);
    await user.click(start);
    expect(mocks.startVoice).toHaveBeenCalledTimes(1);
    await user.click(within(card).getByRole("button", { name: "Voice only" }));
    expect(screen.queryByRole("region", { name: "Avatar voice" })).toBeNull();
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
      providerId: "speech_voice_live", avatar: null,
    }));
  });

  it.each([
    ["Azure Speech is unavailable", () => {
      mocks.getVoiceLiveConfig.mockResolvedValue({
        defaultProviderId: "azure_openai",
        enabledProviderIds: ["azure_openai"],
        providers: [...voiceProviderCatalog.providers],
      });
    }, /Azure Speech Voice Live/],
    ["avatar video is unsupported", () => { mocks.avatarVideoSupported = false; }, /can't play avatar video/],
    ["a voice session is active", () => { mocks.voiceActive = true; }, /End the current voice session/],
    ["a transcript is saving", () => { mocks.voiceSaving = true; }, /Finish saving/],
  ])("explains why the gallery cannot use an avatar when %s", async (_label, configure, explanation) => {
    enableVoice();
    configure();
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    const use = await screen.findByRole("button", { name: "Use Office guide in Voice Live" });
    expect(use).toBeDisabled();
    expect(use).toHaveAccessibleDescription(explanation);
    await user.click(use);
    expect(mocks.startVoice).not.toHaveBeenCalled();
    expect(screen.getByRole("region", { name: "Photo avatars" })).toBeInTheDocument();
  });

  it("does not fall back to voice only while a newly selected avatar is being refreshed", async () => {
    enableVoice();
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    const use = await screen.findByRole("button", { name: "Use Office guide in Voice Live" });
    let finish!: (response: Response) => void;
    mocks.apiFetch.mockImplementation(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/photo-avatars/config") {
        return json({ ...ENABLED, available: true, reason: "available" });
      }
      if (String(input) === "/api/photo-avatars") {
        return new Promise<Response>((resolve) => { finish = resolve; });
      }
      return json({ detail: "Not found." }, 404);
    });
    await user.click(use);
    const start = screen.getByRole("button", { name: "Start talking" });
    expect(start).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start live voice conversation" })).toBeDisabled();
    await user.click(start);
    expect(mocks.startVoice).not.toHaveBeenCalled();
    await act(async () => { finish(json({ avatars: [READY] })); });
    await waitFor(() => expect(start).toBeEnabled());
    await user.click(start);
    expect(mocks.startVoice).toHaveBeenCalledTimes(1);
    expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
      avatar: { id: READY.id, label: "AI-generated" },
    }));
  });

  it("keeps an unavailable saved avatar explicit until the user chooses voice only", async () => {
    enableVoice();
    window.localStorage.setItem(VOICE_PREFERENCES_STORAGE_NAME, JSON.stringify({
      provider: "speech_voice_live", speechAvatarId: READY.id,
    }));
    serve({ ...ENABLED, available: true, reason: "available" }, []);
    const user = userEvent.setup();
    render(<ChatApp />);
    const start = await screen.findByRole("button", { name: "Start talking" });
    await waitFor(() => expect(screen.getByText(/no longer ready or available/)).toBeInTheDocument());
    expect(start).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start live voice conversation" })).toBeDisabled();
    await user.click(start);
    expect(mocks.startVoice).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Voice only" }));
    await user.click(screen.getByRole("button", { name: "Start live voice conversation" }));
    expect(mocks.startVoice).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["expanded", "0"],
    ["compact", "1"],
  ] as const)(
    "suppresses the hydrated saved %s avatar lobby in pilot mode",
    async (_layout, compactValue) => {
      enableVoice();
      const savedPreferences = JSON.stringify({
        provider: "speech_voice_live",
        speechAvatarId: READY.id,
      });
      window.localStorage.setItem(VOICE_PREFERENCES_STORAGE_NAME, savedPreferences);
      window.localStorage.setItem("ai4ia.lobbyCompact", compactValue);
      serve({ ...ENABLED, available: true, reason: "available" }, [READY]);
      render(<ChatApp chatPilotCompatibilityEnabled />);

      await waitFor(() =>
        expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
          providerId: "speech_voice_live",
          avatar: null,
        })),
      );
      expect(screen.queryByRole("region", { name: "Avatar voice" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Choose avatar" })).toBeNull();
      expect(screen.queryByRole("region", { name: "Photo avatars" })).toBeNull();
      expect(window.location.hash).toBe("");
      expect(window.localStorage.getItem(VOICE_PREFERENCES_STORAGE_NAME)).toBe(savedPreferences);
      expect(window.localStorage.getItem("ai4ia.lobbyCompact")).toBe(compactValue);
      expect(configReads()).toHaveLength(0);
    },
  );

  it.each([
    ["expanded", "0", "Minimize the avatar stage"],
    ["compact", "1", "Show the avatar stage"],
  ] as const)(
    "keeps the saved %s avatar lobby controls when pilot mode is off",
    async (_layout, compactValue, layoutControl) => {
      enableVoice();
      const savedPreferences = JSON.stringify({
        provider: "speech_voice_live",
        speechAvatarId: READY.id,
      });
      window.localStorage.setItem(VOICE_PREFERENCES_STORAGE_NAME, savedPreferences);
      window.localStorage.setItem("ai4ia.lobbyCompact", compactValue);
      serve({ ...ENABLED, available: true, reason: "available" }, [READY]);
      const user = userEvent.setup();
      render(<ChatApp />);

      await waitFor(() =>
        expect(mocks.useInlineVoiceLive).toHaveBeenLastCalledWith(expect.objectContaining({
          providerId: "speech_voice_live",
          avatar: { id: READY.id, label: "AI-generated" },
        })),
      );
      await screen.findByRole("button", { name: layoutControl });
      const chooseAvatar = await screen.findByRole("button", { name: "Choose avatar" });
      await user.click(chooseAvatar);
      await screen.findByRole("region", { name: "Photo avatars" });
      expect(window.location.hash).toBe("#/avatars");
      expect(window.localStorage.getItem(VOICE_PREFERENCES_STORAGE_NAME)).toBe(savedPreferences);
      expect(window.localStorage.getItem("ai4ia.lobbyCompact")).toBe(compactValue);
    },
  );

  it("remembers a minimized lobby and shows the stage again when an avatar is chosen", async () => {
    enableVoice();
    const user = userEvent.setup();
    const first = render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    await user.click(await screen.findByRole("button", { name: "Use Office guide in Voice Live" }));
    const stage = await screen.findByRole("region", { name: "Avatar voice" });
    await user.click(within(stage).getByRole("button", { name: "Minimize the avatar stage" }));
    const bar = await screen.findByRole("button", { name: "Show the avatar stage" });
    expect(window.localStorage.getItem("ai4ia.lobbyCompact")).toBe("1");
    expect(screen.getAllByRole("region", { name: "Avatar voice" })).toHaveLength(1);
    expect(bar).toBeInTheDocument();
    first.unmount();

    // A later visit starts minimized.
    render(<ChatApp />);
    expect(await screen.findByRole("button", { name: "Show the avatar stage" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Minimize the avatar stage" })).toBeNull();
    // Choosing an avatar puts it back on the stage.
    await user.click(await screen.findByRole("button", { name: "Photo avatars" }));
    await user.click(await screen.findByRole("button", { name: "Use Office guide in Voice Live" }));
    expect(await screen.findByRole("button", { name: "Minimize the avatar stage" })).toBeInTheDocument();
    expect(window.localStorage.getItem("ai4ia.lobbyCompact")).toBe("0");
  });

  it("steps the docked inspector aside while a live avatar is on stage, then brings it back", async () => {
    enableVoice();
    window.localStorage.setItem(VOICE_PREFERENCES_STORAGE_NAME, JSON.stringify({
      provider: "speech_voice_live", speechAvatarId: READY.id,
    }));
    const user = userEvent.setup();
    const view = render(<ChatApp />);
    // jsdom reports a wide screen, where the inspector starts docked open.
    expect(await screen.findByRole("complementary", { name: "Conversation inspector" })).toBeInTheDocument();

    mocks.voiceActive = true;
    mocks.voiceAvatar = {
      element: document.createElement("video"),
      label: "AI-generated",
      unsupported: false,
      failure: null,
      started: true,
      speaking: false,
      idleEndsAt: null,
      sessionEndsAt: null,
      playbackBlocked: false,
      resume: vi.fn(),
    };
    view.rerender(<ChatApp />);
    expect(await screen.findByRole("region", { name: "Live avatar" })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole("complementary", { name: "Conversation inspector" })).toBeNull(),
    );
    // The saved preference is untouched; the header can bring it back mid-session.
    expect(window.localStorage.getItem("ai4ia.rightCollapsed")).not.toBe("1");
    await user.click(screen.getByRole("button", { name: "Open conversation inspector" }));
    expect(screen.getByRole("complementary", { name: "Conversation inspector" })).toBeInTheDocument();

    // A control: once the session ends, the docked inspector is simply open.
    const liveAvatar = mocks.voiceAvatar;
    mocks.voiceActive = false;
    mocks.voiceAvatar = null;
    view.rerender(<ChatApp />);
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Live avatar" })).toBeNull(),
    );
    expect(screen.getByRole("complementary", { name: "Conversation inspector" })).toBeInTheDocument();

    // Reopening it was for that session only: the next one gets the room again.
    mocks.voiceActive = true;
    mocks.voiceAvatar = liveAvatar;
    view.rerender(<ChatApp />);
    expect(await screen.findByRole("region", { name: "Live avatar" })).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Conversation inspector" })).toBeNull();
  });
});
