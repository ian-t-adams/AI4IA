// @vitest-environment jsdom
import { act, cleanup, fireEvent, render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChatApp } from "./ChatApp";
import { MemoryPreferenceProvider } from "./MemoryPreferenceProvider";
import { ThemeProvider } from "./ThemeProvider";

// The app layout renders ChatApp inside ThemeProvider; Settings needs it.
function Providers({ children }: { children: ReactNode }) {
  return <ThemeProvider><MemoryPreferenceProvider>{children}</MemoryPreferenceProvider></ThemeProvider>;
}

function render(ui: ReactElement) {
  const result = rtlRender(ui, { wrapper: Providers });
  const utilities = screen.queryByRole("button", { name: "Settings & more" });
  if (utilities) fireEvent.click(utilities);
  return result;
}

// Deleting asks on the sidebar row first; confirm it there.
async function confirmDeletion(user: ReturnType<typeof userEvent.setup>, title: string) {
  await user.click(await screen.findByRole("button", { name: `Delete ${title}` }));
  const question = screen.getByRole("group", { name: `Delete “${title}”?` });
  await user.click(within(question).getByRole("button", { name: "Delete" }));
}

// Deletion status lives in Settings › Data & privacy; the sidebar opens Settings.
async function openDeletionStatus(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Settings" }));
  await user.click(await screen.findByRole("button", { name: "Deletion status" }));
}
import type { CitationTarget } from "./Markdown";
import type { LibraryDocument } from "@/lib/library";
import type { DeletionStatus, Session, ToolCatalogItem, ToolConsentStatus } from "@/lib/types";
import { ApiError } from "@/lib/api";
import { PENDING_DELETION, VERIFIED_DELETION } from "@/lib/deletionTestFixtures";
import { CLEANUP_PASSES } from "@/lib/conversationDeletion";
import {
  makeChatSession,
  makeInspectorSnapshot,
  resetChatAppMocks,
} from "./chatTestFixtures";

const mocks = vi.hoisted(() => ({
  listModels: vi.fn(),
  listSessions: vi.fn(),
  listAgents: vi.fn(),
  getAttachmentCapabilities: vi.fn(),
  listMessages: vi.fn(),
  listDocuments: vi.fn(),
  listLibraryDocuments: vi.fn(),
  getLibraryDocument: vi.fn(),
  listSharedWithMe: vi.fn(),
  createSession: vi.fn(),
  streamChat: vi.fn(),
  uploadLibraryDocument: vi.fn(),
  uploadDocument: vi.fn(),
  associateLibraryDocument: vi.fn(),
  deleteSession: vi.fn(),
  listSessionDeletions: vi.fn(),
  listSessionInitializations: vi.fn(),
  getSessionDeletion: vi.fn(),
  reconcileSessionDeletion: vi.fn(),
  toolCatalog: [] as ToolCatalogItem[],
  getToolCatalog: vi.fn(),
  updateSession: vi.fn(),
  setSessionToolConsent: vi.fn(),
  getImageOptions: vi.fn(),
  getCompareOptions: vi.fn(async () => ({ enabled: false })),
  fetchImageArtifact: vi.fn(),
  fetchLibraryImageSource: vi.fn(),
  editImage: vi.fn(),
  getInspector: vi.fn(),
  listMemories: vi.fn(),
  getMemoryPreference: vi.fn(),
  updateMemoryPreference: vi.fn(),
  getLibrarySummary: vi.fn(),
  createMemory: vi.fn(),
  updateMemory: vi.fn(),
  deleteMemory: vi.fn(),
  useInlineVoiceLive: vi.fn(),
  appendVoiceTurns: vi.fn(),
  logout: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...mocks, ApiError: actual.ApiError, apiErrorDetail: actual.apiErrorDetail };
});

function mockToolCatalog(tools: ToolCatalogItem[]): void {
  mocks.toolCatalog = tools;
}
vi.mock("@/lib/inspector", () => ({
  getInspector: mocks.getInspector,
  listMemories: mocks.listMemories,
  getMemoryPreference: mocks.getMemoryPreference,
  updateMemoryPreference: mocks.updateMemoryPreference,
  getLibrarySummary: mocks.getLibrarySummary,
  createMemory: mocks.createMemory,
  updateMemory: mocks.updateMemory,
  deleteMemory: mocks.deleteMemory,
}));
vi.mock("./VoiceLiveProvider", () => ({
  useVoiceLiveConfig: () => ({ enabled: false, toolsAvailable: false }),
}));
vi.mock("./LibraryProvider", () => ({
  useLibraryConfig: () => ({ enabled: true }),
}));
vi.mock("./CustomToolsProvider", () => ({
  useCustomToolsConfig: () => ({ enabled: false }),
}));
vi.mock("./AdminLink", () => ({ AdminLink: () => null }));
vi.mock("./UserMenu", () => ({
  UserMenu: ({
    onBeforeSignOut,
  }: {
    onBeforeSignOut?: () => boolean | void;
  }) => (
    <button
      type="button"
      onClick={() => {
        if (onBeforeSignOut?.() !== false) mocks.logout();
      }}
    >
      Sign out
    </button>
  ),
}));
vi.mock("./Composer", () => ({
  Composer: ({
    onSend,
    onUpload,
    uploads,
    uploading,
    onRetryUpload,
    onDismissUpload,
  }: {
    onSend: (text: string) => void;
    onUpload: (file: File) => Promise<void>;
    uploads: { id: string; filename: string; status: string }[];
    uploading: boolean;
    onRetryUpload: (id: string) => void;
    onDismissUpload: (id: string) => void;
  }) => (
    <>
      <button
        type="button"
        onClick={() => onSend("hello from draft")}
      >
        Send draft message
      </button>
      <button type="button" onClick={() => onSend("/settings")}>
        Send slash command
      </button>
      <button
        type="button"
        onClick={() =>
          void onUpload(new File(["a"], "a.pdf", { type: "application/pdf" }))
        }
      >
        Queue one upload
      </button>
      <button
        type="button"
        onClick={() => {
          void onUpload(new File(["a"], "a.pdf", { type: "application/pdf" }));
          void onUpload(new File(["b"], "b.pdf", { type: "application/pdf" }));
        }}
      >
        Queue two uploads
      </button>
      <div aria-label="Upload status" aria-busy={uploading}>
        {uploads.map((upload) => `${upload.filename}:${upload.status}`).join(",")}
      </div>
      {uploads
        .filter((upload) => upload.status === "failed")
        .map((upload) => (
          <span key={upload.id}>
            <button type="button" onClick={() => onRetryUpload(upload.id)}>
              Retry {upload.filename}
            </button>
            <button type="button" onClick={() => onDismissUpload(upload.id)}>
              Dismiss {upload.filename}
            </button>
          </span>
        ))}
    </>
  ),
}));
vi.mock("./MessageList", () => ({
  MessageList: ({
    messages,
    conversationId,
    onCitation,
    onInspectMemory,
    onEditImage,
  }: {
    messages: { id: string; content: string }[];
    conversationId?: string | null;
    onCitation?: (target: CitationTarget) => void;
    onInspectMemory?: (memoryId: string | null) => void;
    onEditImage?: (attachment: { id: string; kind: string; prompt: string | null }) => void;
  }) => (
    <div aria-label="Conversation" data-conversation-id={conversationId ?? "draft"}>
      {messages.map((message) => (
        <div key={message.id}>{message.content}</div>
      ))}
      {onInspectMemory ? (
        <button type="button" onClick={() => onInspectMemory("owned")}>Open memory reference</button>
      ) : null}
      {onEditImage ? (
        <button
          type="button"
          onClick={() => onEditImage({ id: "e".repeat(32), kind: "image", prompt: "A lighthouse" })}
        >
          Edit conversation image
        </button>
      ) : null}
      {onCitation && [
        { label: "Open shared citation", documentId: "shared-media", filename: "shared.mp4", ms: 42_000 },
        { label: "Open newer citation", documentId: "newer-media", filename: "newer.mp4", ms: 84_000 },
        { label: "Open legacy citation", documentId: null, filename: "legacy.mp4", ms: 21_000 },
      ].map(({ label, ...target }) => (
        <button
          key={label}
          type="button"
          onClick={() => onCitation(target)}
        >
          {label}
        </button>
      ))}
    </div>
  ),
}));
vi.mock("./MediaPlayer", () => ({
  MediaPlayer: ({
    doc,
    seekToMs,
    onClose,
  }: {
    doc: { id: string };
    seekToMs?: number;
    onClose: () => void;
  }) => (
    <div>
      {`Playing ${doc.id} at ${seekToMs}`}
      <button type="button" onClick={onClose}>Close citation player</button>
    </div>
  ),
}));
vi.mock("./InlineVoiceLive", () => ({
  InlineVoiceLiveStatus: () => null,
  mergeDisplayMessages: (messages: unknown[]) => messages,
  voiceMessagesForSession: () => [],
  useInlineVoiceLive: mocks.useInlineVoiceLive,
}));
vi.mock("./StudioPanel", () => ({
  // Minimal stand-in exposing only the "run a workflow" callback, which is
  // the one call site of selectSession() outside the sidebar.
  StudioPanel: ({ onRun }: { onRun: (sessionId: string) => void }) => (
    <button type="button" onClick={() => onRun("A")}>
      Run workflow for Session A
    </button>
  ),
}));

const session = (id: string): Session => makeChatSession(id);

function deferredDeletion<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const libraryDocument = (id: string, filename: string) => ({
  id,
  userId: "u1",
  filename,
  contentType: "application/pdf",
  size: 1,
  status: "ready",
  modality: "document",
  chunkCount: 1,
  citationReady: true,
  error: null,
  createdAt: "",
  updatedAt: "",
});

beforeEach(() => {
  resetChatAppMocks(mocks);
  mocks.getMemoryPreference.mockResolvedValue({ automaticMemoryEnabled: true, etag: '"pref-0"' });
  mocks.getImageOptions.mockResolvedValue({ maxSelectedModels: 3, currency: "USD", priceVersion: "test", models: [] });
  mocks.getLibraryDocument.mockRejectedValue(new Error("not configured"));
  mocks.associateLibraryDocument.mockImplementation(
    async (sessionId: string, documentId: string) => ({
      ...session(sessionId),
      libraryDocumentIds: [documentId],
    }),
  );
  mocks.deleteSession.mockReset().mockResolvedValue(undefined);
  mocks.listSessionDeletions.mockReset().mockResolvedValue({
    items: [PENDING_DELETION], hasMore: false, nextCursor: null,
  });
  mocks.listSessionInitializations.mockReset().mockResolvedValue({
    items: [], hasMore: false, nextCursor: null, observation: "not_completion_evidence",
  });
  mocks.getSessionDeletion.mockReset().mockImplementation(async (sessionId: string) => ({ ...PENDING_DELETION, sessionId }));
  mocks.reconcileSessionDeletion.mockReset().mockImplementation(async (sessionId: string) => ({ ...PENDING_DELETION, sessionId }));
  mocks.useInlineVoiceLive.mockReturnValue({
    messages: [],
    enabled: false,
    supported: false,
    active: false,
    saving: false,
    phase: "idle",
    statusLabel: "",
    agentLabel: "",
    error: null,
    persistenceError: null,
    hasUnsavedTurns: false,
    exitLocked: false,
    boundSessionId: null,
    start: vi.fn(),
    stop: vi.fn(),
    retryPersistence: vi.fn(),
    discardPersistence: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.documentElement.style.removeProperty("--font-scale");
});

describe("ChatApp landmarks", () => {
  it("keeps a pending per-user enable through the actual conversation-keyed inspector remount", async () => {
    let canonical = { automaticMemoryEnabled: false, etag: '"pref-1"' };
    let commit!: (value: typeof canonical) => void;
    mocks.getMemoryPreference.mockImplementation(async () => canonical);
    mocks.updateMemoryPreference.mockReturnValue(new Promise((resolve) => { commit = resolve; }));
    mocks.listMemories.mockResolvedValue({
      status: "ok", supportsCreate: false, supportsEdit: false, supportsDelete: false,
      detail: null, items: [],
    });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.click(screen.getByRole("button", { name: "Open memory reference" }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Automatic memory" })).toBeEnabled());
    await user.click(screen.getByRole("switch", { name: "Automatic memory" }));
    await user.click(screen.getByRole("button", { name: "Session B" }));
    await user.click(screen.getByRole("button", { name: "Open memory reference" }));
    expect(await screen.findByRole("switch", { name: "Automatic memory" })).toBeDisabled();
    expect(screen.queryByText("Automatic memory is off.")).not.toBeInTheDocument();
    canonical = { automaticMemoryEnabled: true, etag: '"pref-2"' };
    await act(async () => commit(canonical));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Automatic memory" })).toBeEnabled());
    expect(screen.getByRole("switch", { name: "Automatic memory" })).toBeChecked();
  });

  it("opens the memory inspector from the selected answer's reference", async () => {
    mocks.listMemories.mockResolvedValue({
      status: "ok", supportsCreate: false, supportsEdit: false, supportsDelete: false, detail: null,
      items: [{
        id: "owned", text: "Owner record reached from answer", source: "fact", sessionId: null,
        documentId: null, createdAt: null, updatedAt: null, version: 1, etag: '"v1"',
        origin: "implicit", locked: false,
      }],
    });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.click(screen.getByRole("button", { name: "Open memory reference" }));
    expect(await screen.findByText("Owner record reached from answer")).toBeVisible();
    expect(screen.getByRole("button", { name: "Memory" })).toHaveAttribute("aria-expanded", "true");
  });

  it("owns exactly one main landmark and the skip-link target", () => {
    render(<ChatApp />);

    const mainLandmarks = screen.getAllByRole("main");
    expect(mainLandmarks).toHaveLength(1);
    expect(mainLandmarks[0]).toHaveAttribute("id", "main");
    expect(screen.getByLabelText("Conversation")).not.toHaveAttribute("id", "main");
  });

  it("passes session identity to the mounted conversation viewport", async () => {
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Conversation")).toHaveAttribute(
        "data-conversation-id",
        "A",
      ),
    );

    await user.click(screen.getByRole("button", { name: "Session B" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Conversation")).toHaveAttribute(
        "data-conversation-id",
        "B",
      ),
    );
  });
});

describe("ChatApp image editing", () => {
  const makeMessage = (id: string, role: "user" | "assistant", content: string) => ({
    id, sessionId: "A", userId: "u1", role, content, status: "complete" as const,
    model: null, agent: null, createdAt: "2026-09-23T00:00:00Z", attachments: [],
  });
  const EDIT_OPTIONS = {
    enabled: true, maxSelectedModels: 3, currency: "USD", priceVersion: "test",
    editingEnabled: true, defaultEditModel: "gpt-image-2.5-sunburst",
    models: [{
      id: "gpt-image-2.5-sunburst", displayName: "gpt-image-2.5-sunburst", provider: "openai",
      // The real API shape: generation's list is narrowed, editing's is not.
      sizes: ["1024x1024"], qualities: ["auto"], dataZones: [], residencies: ["global"],
      prices: [], editing: true,
      editSizes: ["auto", "1024x1024", "1024x1536", "1536x1024"],
      editQualities: ["auto", "low", "medium", "high"],
    }],
  };

  beforeEach(() => {
    mocks.fetchImageArtifact.mockResolvedValue(new Blob(["png"], { type: "image/png" }));
    vi.stubGlobal("URL", Object.assign(URL, {
      createObjectURL: vi.fn(() => "blob:source"),
      revokeObjectURL: vi.fn(),
    }));
  });

  it.each([false, true])(
    "offers the edit affordance only when the server reports editing (%s)",
    async (editingEnabled) => {
      mocks.getImageOptions.mockResolvedValue({ ...EDIT_OPTIONS, editingEnabled });
      const user = userEvent.setup();
      render(<ChatApp />);
      await user.click(await screen.findByRole("button", { name: "Session A" }));
      await waitFor(() =>
        expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "A"),
      );
      await waitFor(() => expect(mocks.getImageOptions).toHaveBeenCalled());
      if (editingEnabled) {
        expect(
          await screen.findByRole("button", { name: "Edit conversation image" }),
        ).toBeInTheDocument();
      } else {
        expect(screen.queryByRole("button", { name: "Edit conversation image" })).toBeNull();
      }
    },
  );

  it("edits through the dialog and shows the persisted result in the conversation", async () => {
    mocks.getImageOptions.mockResolvedValue(EDIT_OPTIONS);
    const created = [
      makeMessage("edit-user", "user", "Edit image: add a moon"),
      makeMessage("edit-assistant", "assistant", "Edited the image with gpt-image-2.5-sunburst."),
    ];
    mocks.editImage.mockResolvedValue({ messages: created });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.click(await screen.findByRole("button", { name: "Edit conversation image" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit image" });
    await waitFor(() =>
      expect(within(dialog).getByRole("button", { name: "Close image editor" })).toHaveFocus(),
    );
    mocks.listMessages.mockResolvedValue(created);
    await user.type(within(dialog).getByRole("textbox", { name: "Describe the change" }), "add a moon");
    await user.click(within(dialog).getByRole("button", { name: "Edit image" }));
    await waitFor(() => expect(mocks.editImage).toHaveBeenCalledTimes(1));
    expect(mocks.editImage).toHaveBeenCalledWith(expect.objectContaining({
      sessionId: "A",
      source: { kind: "generated", id: "e".repeat(32) },
      prompt: "add a moon",
      model: "gpt-image-2.5-sunburst",
      size: "auto",
    }));
    expect(
      await screen.findByText("Edited the image with gpt-image-2.5-sunburst."),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit image" })).toBeNull());
  });
});

describe("ChatApp session state reliability", () => {
  it("signs out normally without warning when no local work is in flight", async () => {
    const confirmSpy = vi.spyOn(window, "confirm");
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(await screen.findByRole("button", { name: "Sign out" }));

    expect(confirmSpy).not.toHaveBeenCalled();
    expect(mocks.logout).toHaveBeenCalledTimes(1);
  });

  it("keeps sign-out available while streaming and aborts before logout", async () => {
    const abort = vi.fn();
    mocks.streamChat.mockReturnValue(abort);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    const signOut = screen.getByRole("button", { name: "Sign out" });
    expect(signOut).toBeEnabled();
    await user.click(signOut);

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringMatching(/sign out now.*stop the current response/i),
    );
    expect(abort).toHaveBeenCalledTimes(1);
    expect(mocks.logout).toHaveBeenCalledTimes(1);
  });

  it("prevents a pending text-session creation from streaming after sign-out", async () => {
    let resolveCreate!: (value: Session) => void;
    mocks.listSessions.mockResolvedValue([]);
    mocks.createSession.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(confirmSpy).toHaveBeenCalled();
    expect(mocks.logout).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveCreate(session("LATE"));
      await Promise.resolve();
    });

    expect(mocks.streamChat).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Session LATE" })).not.toBeInTheDocument();
  });

  it("normally starts streaming when pending text-session creation resolves", async () => {
    let resolveCreate!: (value: Session) => void;
    mocks.listSessions.mockResolvedValue([]);
    mocks.createSession.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));

    await act(async () => {
      resolveCreate(session("LIVE"));
      await Promise.resolve();
    });

    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
  });

  it("keeps sign-out available while voice persistence is locked and discards before logout", async () => {
    const discardPersistence = vi.fn();
    mocks.useInlineVoiceLive.mockReturnValue({
      messages: [],
      enabled: true,
      supported: true,
      active: false,
      saving: true,
      phase: "idle",
      statusLabel: "Saving voice transcript…",
      agentLabel: "",
      error: null,
      persistenceError: null,
      hasUnsavedTurns: true,
      exitLocked: true,
      boundSessionId: "A",
      start: vi.fn(),
      stop: vi.fn(),
      retryPersistence: vi.fn(),
      discardPersistence,
    });
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(<ChatApp />);

    const signOut = await screen.findByRole("button", { name: "Sign out" });
    expect(signOut).toBeEnabled();
    await user.click(signOut);

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringMatching(/sign out now.*unsaved voice transcript/i),
    );
    expect(discardPersistence).toHaveBeenCalledTimes(1);
    expect(mocks.logout).toHaveBeenCalledTimes(1);
  });

  it("asks on the conversation's row before deleting, never with a native dialog", async () => {
    const confirmSpy = vi.spyOn(window, "confirm");
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(await screen.findByRole("button", { name: "Delete Session A" }));

    const question = screen.getByRole("group", { name: "Delete “Session A”?" });
    expect(question).toHaveAccessibleDescription(/messages and attachments are deleted.*backups follow their own retention/);
    await user.click(within(question).getByRole("button", { name: "Cancel" }));
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Session A" })).toBeInTheDocument();

    // Control: confirming on the row sends exactly one request.
    await confirmDeletion(user, "Session A");
    await waitFor(() => expect(mocks.deleteSession).toHaveBeenCalledExactlyOnceWith("A"));
    expect(confirmSpy).not.toHaveBeenCalled();
  });

  it("removes a deleted active row locally and reports a separate refresh failure", async () => {
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await screen.findByText("Session A", {
      selector: ".chat-header .editable-session-title-text",
    });
    mocks.listSessions.mockRejectedValueOnce(new Error("refresh unavailable"));

    await confirmDeletion(user, "Session A");

    await waitFor(() => expect(mocks.deleteSession).toHaveBeenCalledWith("A"));
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /conversation removed from chats.*couldn't refresh.*refresh unavailable/i,
    );
  });

  it("makes retained deletion status reachable after reload without affecting an active conversation", async () => {
    const user = userEvent.setup();
    const view = render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session B" }));
    await waitFor(() => expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "B"));
    expect(mocks.listSessionDeletions).not.toHaveBeenCalled();
    await openDeletionStatus(user);
    await screen.findByRole("heading", { name: "Conversation removed/session", hidden: true });
    expect(document.querySelector("main")).toHaveAttribute("inert");
    expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Close deletion status" }));
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "B");
    expect(screen.getByRole("button", { name: "Delete Session B" })).toBeEnabled();
    view.unmount();
    render(<ChatApp />);
    expect(mocks.listSessionDeletions).toHaveBeenCalledTimes(1);
    await openDeletionStatus(user);
    await screen.findByRole("heading", { name: "Conversation removed/session", hidden: true });
    expect(mocks.listSessionDeletions).toHaveBeenCalledTimes(2);
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
  });

  it.each(["pending", "retryable"] as const)("finishes cleaning up right after an accepted %s deletion and says when it's done", async (state) => {
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, state, sessionId: "A" });
    mocks.reconcileSessionDeletion.mockResolvedValue({ ...VERIFIED_DELETION, sessionId: "A" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await confirmDeletion(user, "Session A");
    const notice = await screen.findByText("Conversation deleted.");
    expect(notice).toHaveAttribute("role", "status");
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledExactlyOnceWith("A");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Finish cleanup" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Session B" })).toBeInTheDocument();
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "draft");
    expect(mocks.listSessionDeletions).not.toHaveBeenCalled();
  });

  it.each([
    ["the server already verified it", { ...VERIFIED_DELETION, sessionId: "A" }],
    ["it predates resumable deletion (204)", undefined],
  ] as const)("says a deletion is done without any cleanup request when %s", async (_label, accepted) => {
    mocks.deleteSession.mockResolvedValue(accepted);
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    expect(await screen.findByText("Conversation deleted.")).toHaveAttribute("role", "status");
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
  });

  it("stops after a bounded number of passes and lets the owner finish the rest", async () => {
    let attempts = 1;
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    mocks.reconcileSessionDeletion.mockImplementation(async (sessionId: string) => {
      attempts += 1;
      return { ...PENDING_DELETION, sessionId, attempts };
    });
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    expect(await screen.findByText(/Cleanup needs attention/)).toBeInTheDocument();
    expect(screen.getByText("There's more to clean up.")).toBeInTheDocument();
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledTimes(CLEANUP_PASSES);
    expect(mocks.reconcileSessionDeletion.mock.calls.every(([id]) => id === "A")).toBe(true);
    mocks.reconcileSessionDeletion.mockResolvedValueOnce({ ...VERIFIED_DELETION, sessionId: "A", attempts: 99 });
    await user.click(screen.getByRole("button", { name: "Finish cleanup" }));
    expect(await screen.findByText("Conversation deleted.")).toBeInTheDocument();
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledTimes(CLEANUP_PASSES + 1);
  });

  it.each([
    ["no progress", (sessionId: string) => Promise.resolve({ ...PENDING_DELETION, sessionId }), "There's more to clean up."],
    ["a retryable pass", (sessionId: string) => Promise.resolve({
      ...PENDING_DELETION, sessionId, state: "retryable", retryReason: "storage_unavailable", attempts: 2,
    }), "Storage was unavailable."],
    ["an unconfirmed pass", () => Promise.reject(new TypeError("Failed to fetch")), "We couldn't confirm how far it got."],
    ["a malformed reply", () => Promise.resolve({ state: "cleanup_verified" }), "We couldn't confirm how far it got."],
  ] as const)("stops after %s without retrying on its own", async (_label, reply, problem) => {
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    mocks.reconcileSessionDeletion.mockImplementation(reply);
    mocks.getSessionDeletion.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    expect(await screen.findByText(problem)).toBeInTheDocument();
    expect(screen.getByText(/Cleanup needs attention/)).toHaveAttribute("role", "status");
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledExactlyOnceWith("A");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    // Reading its status never runs cleanup.
    const details = screen.queryByText("Troubleshooting");
    if (details) await user.click(details);
    await user.click(screen.getByRole("button", { name: "View deletion status" }));
    await screen.findByRole("heading", { name: "Conversation A", hidden: true });
    expect(mocks.getSessionDeletion).toHaveBeenCalledExactlyOnceWith("A");
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledTimes(1);
  });

  it("stops cleaning up a deletion once its owner signs out", async () => {
    const pass = deferredDeletion<DeletionStatus>();
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    mocks.reconcileSessionDeletion.mockReturnValueOnce(pass.promise);
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    await waitFor(() => expect(mocks.reconcileSessionDeletion).toHaveBeenCalledTimes(1));
    expect(screen.getByText("Deleting the conversation…")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(mocks.logout).toHaveBeenCalledTimes(1);
    await act(async () => pass.resolve({ ...PENDING_DELETION, sessionId: "A", attempts: 2 }));
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Conversation deleted|didn't finish/)).toBeNull();
  });

  it("never lets an older conversation's cleanup replace a newer deletion's notice", async () => {
    const pass = deferredDeletion<DeletionStatus>();
    mocks.deleteSession.mockImplementation(async (id: string) => id === "A"
      ? { ...PENDING_DELETION, sessionId: "A" } : { ...VERIFIED_DELETION, sessionId: id });
    mocks.reconcileSessionDeletion.mockReturnValueOnce(pass.promise);
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    await screen.findByText("Deleting the conversation…");
    await confirmDeletion(user, "Session B");
    expect(await screen.findByText("Conversation deleted.")).toBeInTheDocument();
    await act(async () => pass.resolve({ ...PENDING_DELETION, sessionId: "A" }));
    expect(screen.getByText("Conversation deleted.")).toBeInTheDocument();
    expect(screen.queryByText(/didn't finish/)).toBeNull();
    expect(mocks.reconcileSessionDeletion).toHaveBeenCalledExactlyOnceWith("A");
  });

  it("lets the owner try again when an older server refuses an older conversation", async () => {
    const detail = "This conversation requires an approved deletion migration; no cleanup was started.";
    mocks.deleteSession
      .mockRejectedValueOnce(new ApiError(409, detail, "migration_required"))
      .mockResolvedValueOnce(undefined);
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await confirmDeletion(user, "Session A");
    const outcome = await screen.findByRole("alert");
    expect(outcome).toHaveTextContent("This older conversation couldn't be deleted yet. Nothing was removed.");
    expect(outcome).not.toHaveTextContent(/migration|resumable|administrator/i);
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "A");
    expect(screen.getByRole("button", { name: "Delete Session A" })).not.toHaveAttribute("aria-disabled");
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Conversation deleted.")).toBeInTheDocument();
    expect(mocks.deleteSession.mock.calls).toEqual([["A"], ["A"]]);
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
  });

  it("holds a conversation the server can't find, with the reason as its description", async () => {
    mocks.deleteSession.mockRejectedValue(new ApiError(404, "Session not found"));
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    const reads = mocks.listSessions.mock.calls.length;
    await confirmDeletion(user, "Session A");
    const outcome = await screen.findByRole("alert");
    expect(outcome).toHaveTextContent(/couldn't be found/);
    const trash = screen.getByRole("button", { name: "Delete Session A" });
    expect(outcome.closest(".conversation-item")).toContainElement(trash);
    expect(trash).toHaveAttribute("aria-disabled", "true");
    expect(trash).toHaveAccessibleDescription(outcome.textContent!);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    // The row can't ask again, so the refusal can't loop.
    await user.click(trash);
    expect(screen.queryByRole("group", { name: /Delete “Session A”/ })).toBeNull();
    expect(mocks.deleteSession).toHaveBeenCalledExactlyOnceWith("A");
    expect(mocks.listSessions).toHaveBeenCalledTimes(reads);
    await user.click(screen.getByRole("button", { name: "Dismiss the message about Session A" }));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(trash).toHaveAccessibleDescription(/couldn't be found/);
    expect(trash).toHaveAttribute("aria-disabled", "true");
  });

  it("keeps an uncoded refusal as the server's words without holding the row", async () => {
    const detail = "Conversation changed concurrently.";
    mocks.deleteSession.mockRejectedValue(new ApiError(409, detail));
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    expect(await screen.findByRole("alert")).toHaveTextContent(`${detail} Nothing was removed.`);
    expect(screen.getByRole("button", { name: "Delete Session A" })).not.toHaveAttribute("aria-disabled");
    expect(screen.getByRole("button", { name: "Session A" })).toBeInTheDocument();
    expect(mocks.deleteSession).toHaveBeenCalledExactlyOnceWith("A");
  });

  it("offers Try again after an unconfirmed outcome and resumes the same request once", async () => {
    mocks.deleteSession
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce({ ...PENDING_DELETION, sessionId: "A" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't confirm whether/);
    expect(screen.getByRole("button", { name: "Session A" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("button", { name: "Finish cleanup" });
    expect(mocks.deleteSession.mock.calls).toEqual([["A"], ["A"]]);
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("blocks a duplicate deletion while preserving a different conversation selected during the request", async () => {
    const pending = deferredDeletion<DeletionStatus>();
    mocks.deleteSession.mockReturnValue(pending.promise);
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    const deleting = screen.getByRole("button", { name: "Delete Session A" });
    await confirmDeletion(user, "Session A");
    expect(deleting).toBeDisabled();
    await user.click(deleting);
    expect(screen.queryByRole("group", { name: /Delete “Session A”/ })).toBeNull();
    expect(mocks.deleteSession).toHaveBeenCalledExactlyOnceWith("A");
    await user.click(screen.getByRole("button", { name: "Session B" }));
    await waitFor(() => expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "B"));
    await act(async () => pending.resolve({ ...PENDING_DELETION, sessionId: "A" }));
    await screen.findByRole("button", { name: "Finish cleanup" });
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "B");
    expect(screen.getByRole("button", { name: "Delete Session B" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Delete Session A" })).not.toBeInTheDocument();
  });

  it.each([[false, false], [true, false], [false, true], [true, true]])("applies a deletion refresh only when current (newer navigation=%s, failure=%s)", async (newer, fails) => {
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    const old = deferredDeletion<Session[]>();
    const inspection = deferredDeletion<ReturnType<typeof makeInspectorSnapshot>>();
    // The inspector's consent snapshot also advances the list generation.
    // Let navigation's newer list land first so this exercises both fetches.
    mocks.getInspector.mockImplementation((id: string) => id === "B"
      ? inspection.promise : Promise.resolve(makeInspectorSnapshot(id)));
    mocks.listSessions.mockReturnValueOnce(old.promise).mockResolvedValue([{ ...session("B"), title: "Newer Session B" }]);
    await confirmDeletion(user, "Session A");
    await screen.findByText("Deleting the conversation…");
    if (newer) {
      await user.click(screen.getByRole("button", { name: "Session B" }));
      await screen.findByText("Newer Session B", { selector: ".chat-header .editable-session-title-text" });
      await act(async () => inspection.resolve(makeInspectorSnapshot("B", { title: "Newer Session B" })));
    }
    expect(mocks.listSessions).toHaveBeenCalledTimes(newer ? 4 : 3);
    await act(async () => {
      if (fails) old.reject(new Error("Deletion refresh failed"));
      else old.resolve([session("A"), { ...session("B"), title: "Deletion refresh B" }]);
    });
    const title = newer ? "Newer Session B" : fails ? "Session B" : "Deletion refresh B";
    expect(screen.getByRole("button", { name: `Delete ${title}` })).toBeEnabled();
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", newer ? "B" : "draft");
    expect(screen.queryByRole("button", { name: "Delete Session A" })).not.toBeInTheDocument();
    if (fails && !newer) expect(screen.getByRole("alert")).toHaveTextContent("Deletion refresh failed");
    else expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await screen.findByText(/Cleanup needs attention/)).toHaveAttribute("role", "status");
  });

  it("does not publish a pending deletion or start its list refresh after sign-out", async () => {
    const pending = deferredDeletion<DeletionStatus>();
    mocks.deleteSession.mockReturnValue(pending.promise);
    const user = userEvent.setup();
    render(<ChatApp />);
    await confirmDeletion(user, "Session A");
    const reads = mocks.listSessions.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(mocks.logout).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve({ ...PENDING_DELETION, sessionId: "A" }));
    expect(mocks.listSessions).toHaveBeenCalledTimes(reads);
    expect(screen.queryByRole("button", { name: "View deletion status" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Session A" })).toBeInTheDocument();
  });

  it("allows read-only deletion status while streaming without unlocking chat navigation", async () => {
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    await openDeletionStatus(user);
    await screen.findByRole("heading", { name: "Conversation removed/session", hidden: true });
    expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Close deletion status" }));
    const newChat = screen.getByRole("button", { name: "New chat" });
    expect(newChat).toHaveAttribute("aria-disabled", "true");
    await user.click(newChat);
    expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "C");
    await user.click(screen.getByRole("button", { name: "Delete Session A" }));
    expect(mocks.deleteSession).not.toHaveBeenCalled();
  });

  it.each(["A", "B"])("invalidates accepted published-reservation discard without disturbing active %s", async (active) => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    mocks.listSessionInitializations.mockResolvedValue({
      items: [{ sessionId: "A", createdAt: "2026-09-09T12:00:00Z", state: "initializing" }],
      hasMore: false, nextCursor: null, observation: "not_completion_evidence",
    });
    mocks.listMessages.mockImplementation(async (id: string) => [{
      id: `message-${id}`, sessionId: id, userId: "u1", role: "assistant",
      content: `Retained transcript ${id}`, status: "complete",
      createdAt: "2026-09-09T12:00:00Z",
    }]);
    mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: `Session ${active}` }));
    await screen.findByText(`Retained transcript ${active}`);
    await openDeletionStatus(user);
    await user.click(screen.getByText("Incomplete conversation creation"));
    await user.click(await screen.findByRole("button", { name: "Discard incomplete creation A" }));
    await screen.findByRole("heading", { name: "Conversation A", hidden: true });
    await user.click(screen.getByRole("button", { name: "Close deletion status" }));
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Conversation")).toHaveAttribute(
      "data-conversation-id", active === "A" ? "draft" : "B",
    );
    if (active === "A") expect(screen.queryByText("Retained transcript A")).not.toBeInTheDocument();
    else expect(screen.getByText("Retained transcript B")).toBeInTheDocument();
    // A later successful full-list read still contains the removed ID.
    await user.click(screen.getByRole("button", { name: "Session B" }));
    await screen.findByText("Retained transcript B");
    expect(screen.queryByRole("button", { name: "Session A" })).not.toBeInTheDocument();
  });

  it.each([false, true])("rejects delayed publication only after accepted incomplete-creation discard (%s)", async (accepted) => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const creation = deferredDeletion<Session>();
    mocks.createSession.mockReturnValueOnce(creation.promise);
    mocks.listSessionInitializations.mockResolvedValue({
      items: [{ sessionId: "C", createdAt: "2026-09-09T12:00:00Z", state: "initializing" }],
      hasMore: false, nextCursor: null, observation: "not_completion_evidence",
    });
    if (accepted) mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "C" });
    else mocks.deleteSession.mockRejectedValue(new ApiError(409, "Discard was not accepted"));
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));
    await openDeletionStatus(user);
    await user.click(screen.getByText("Incomplete conversation creation"));
    await user.click(await screen.findByRole("button", { name: "Discard incomplete creation C" }));
    if (accepted) await screen.findByRole("heading", { name: "Conversation C", hidden: true });
    else await screen.findByText(/Discard was not accepted/);
    await user.click(screen.getByRole("button", { name: "Close deletion status" }));
    await act(async () => creation.resolve(session("C")));
    if (accepted) {
      expect(mocks.streamChat).not.toHaveBeenCalled();
      expect(screen.queryByRole("button", { name: "Session C" })).not.toBeInTheDocument();
      expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "draft");
    } else {
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
      expect(screen.getByRole("button", { name: "Session C" })).toBeInTheDocument();
      expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "C");
    }
    expect(screen.getByRole("button", { name: "Session B" })).toBeInTheDocument();
  });

  it.each([false, true])("prevents an in-flight selected transcript from returning only after accepted discard (%s)", async (accepted) => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const messages = deferredDeletion<Awaited<ReturnType<typeof mocks.listMessages>>>();
    mocks.listMessages.mockReturnValueOnce(messages.promise);
    mocks.listSessionInitializations.mockResolvedValue({
      items: [{ sessionId: "A", createdAt: "2026-09-09T12:00:00Z", state: "initializing" }],
      hasMore: false, nextCursor: null, observation: "not_completion_evidence",
    });
    if (accepted) mocks.deleteSession.mockResolvedValue({ ...PENDING_DELETION, sessionId: "A" });
    else mocks.deleteSession.mockRejectedValue(new ApiError(409, "Discard not accepted"));
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await waitFor(() => expect(mocks.listMessages).toHaveBeenCalledWith("A"));
    await openDeletionStatus(user);
    await user.click(screen.getByText("Incomplete conversation creation"));
    await user.click(await screen.findByRole("button", { name: "Discard incomplete creation A" }));
    if (accepted) await screen.findByRole("heading", { name: "Conversation A", hidden: true });
    else await screen.findByText(/Discard not accepted/);
    await user.click(screen.getByRole("button", { name: "Close deletion status" }));
    await act(async () => messages.resolve([{
      id: "late-message", sessionId: "A", userId: "u1", role: "assistant",
      content: "Late private transcript", status: "complete", createdAt: "2026-09-09T12:00:00Z",
    }]));
    if (accepted) {
      expect(screen.queryByText("Late private transcript")).not.toBeInTheDocument();
      // A discard from the panel says where cleanup stands; it doesn't run it.
      expect(screen.getByText(/Cleanup needs attention/)).toHaveAttribute("role", "status");
      expect(mocks.reconcileSessionDeletion).not.toHaveBeenCalled();
      expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "draft");
    } else {
      expect(await screen.findByText("Late private transcript")).toBeInTheDocument();
      expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", "A");
    }
    expect(screen.getByRole("button", { name: "Session B" })).toBeInTheDocument();
  });

  it("restores the previous model and surfaces a failed persistence PATCH", async () => {
    mocks.listModels.mockResolvedValue({
      models: [
        {
          id: "gpt-5.2",
          displayName: "GPT-5.2",
          category: "chat",
          format: "openai",
          conversational: true,
          contextWindow: 128000,
          maxOutputTokens: 32000,
          options: [],
        },
        {
          id: "gpt-alt",
          displayName: "GPT Alt",
          category: "chat",
          format: "openai",
          conversational: true,
          contextWindow: 64000,
          maxOutputTokens: 16000,
          options: [],
        },
      ],
    });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    const model = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(model).toBeEnabled());
    mocks.updateSession.mockRejectedValueOnce(new Error("patch unavailable"));

    await user.selectOptions(model, "gpt-alt");

    await waitFor(() =>
      expect(mocks.updateSession).toHaveBeenCalledWith("A", {
        model: "gpt-alt",
      }),
    );
    await waitFor(() => expect(model).toHaveValue("gpt-5.2"));
    expect(screen.getByRole("alert")).toHaveTextContent(
      /couldn't save the model change.*patch unavailable/i,
    );
  });

  it("rolls rapid failed model changes back to the last persisted model", async () => {
    const model = (id: string, displayName: string) => ({
      id,
      displayName,
      category: "chat",
      format: "openai",
      conversational: true,
      contextWindow: 128000,
      maxOutputTokens: 32000,
      options: [],
    });

    mocks.listModels.mockResolvedValue({
      models: [
        model("gpt-5.2", "GPT-5.2"),
        model("gpt-b", "GPT B"),
        model("gpt-c", "GPT C"),
      ],
    });
    let rejectB!: (reason: Error) => void;
    let rejectC!: (reason: Error) => void;
    mocks.updateSession
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectB = reject;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((_, reject) => {
            rejectC = reject;
          }),
      );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    const picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toBeEnabled());

    await user.selectOptions(picker, "gpt-b");
    await waitFor(() => expect(mocks.updateSession).toHaveBeenCalledTimes(1));
    await user.selectOptions(picker, "gpt-c");
    expect(mocks.updateSession).toHaveBeenCalledTimes(1);

    await act(async () => {
      rejectB(new Error("B failed"));
      await Promise.resolve();
    });
    await waitFor(() => expect(mocks.updateSession).toHaveBeenCalledTimes(2));
    await act(async () => {
      rejectC(new Error("C failed"));
      await Promise.resolve();
    });

    await waitFor(() => expect(picker).toHaveValue("gpt-5.2"));
    expect(screen.getByRole("alert")).toHaveTextContent(/C failed/);
  });

  it("does not let a hung model PATCH in one session block another session", async () => {
    const model = (id: string, displayName: string) => ({
      id,
      displayName,
      category: "chat",
      format: "openai",
      conversational: true,
      contextWindow: 128000,
      maxOutputTokens: 32000,
      options: [],
    });
    mocks.listModels.mockResolvedValue({
      models: [model("gpt-5.2", "GPT-5.2"), model("gpt-b", "GPT B")],
    });
    mocks.updateSession
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce({ ...session("B"), model: "gpt-b" });
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    let picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toBeEnabled());
    await user.selectOptions(picker, "gpt-b");
    await waitFor(() => expect(mocks.updateSession).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: "Session B" }));
    picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toBeEnabled());
    await user.selectOptions(picker, "gpt-b");

    await waitFor(() => expect(mocks.updateSession).toHaveBeenCalledTimes(2));
    expect(mocks.updateSession).toHaveBeenLastCalledWith("B", { model: "gpt-b" });
    await waitFor(() => expect(picker).toHaveValue("gpt-b"));
  });

  it("shows a persisted model when its PATCH completes after navigating away and back", async () => {
    const model = (id: string, displayName: string) => ({
      id,
      displayName,
      category: "chat",
      format: "openai",
      conversational: true,
      contextWindow: 128000,
      maxOutputTokens: 32000,
      options: [],
    });
    mocks.listModels.mockResolvedValue({
      models: [
        model("gpt-5.2", "GPT-5.2"),
        model("gpt-b", "GPT B"),
      ],
    });
    let resolvePatch!: (value: Session) => void;
    let resolveStaleHydration!: (value: Session[]) => void;
    mocks.updateSession.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolvePatch = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    let picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toBeEnabled());
    await user.selectOptions(picker, "gpt-b");
    await waitFor(() => expect(mocks.updateSession).toHaveBeenCalledTimes(1));

    await user.click(screen.getByRole("button", { name: "Session B" }));
    await screen.findByText("Session B", {
      selector: ".chat-header .editable-session-title-text",
    });
    mocks.listSessions.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStaleHydration = resolve;
        }),
    );
    await user.click(screen.getByRole("button", { name: "Session A" }));
    await screen.findByText("Session A", {
      selector: ".chat-header .editable-session-title-text",
    });

    await act(async () => {
      resolvePatch({ ...session("A"), model: "gpt-b" });
      await Promise.resolve();
    });
    await act(async () => {
      resolveStaleHydration([session("A"), session("B")]);
      await Promise.resolve();
    });

    picker = await screen.findByRole("combobox", { name: "Model" });
    await waitFor(() => expect(picker).toHaveValue("gpt-b"));
  });

});
describe("ChatApp citations", () => {
  function mediaDocument(id: string, filename: string): LibraryDocument {
    return {
      ...libraryDocument(id, filename),
      status: "ready",
      contentType: "video/mp4",
      modality: "video",
      analyzerId: null,
      summary: "",
      visibility: "shared",
    };
  }

  function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason: Error) => void;
    const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
    return { promise, resolve, reject };
  }

  async function selectLoadedSession(user: ReturnType<typeof userEvent.setup>, id: "A" | "B") {
    const libraryReads = mocks.listLibraryDocuments.mock.calls.length;
    await user.click(await screen.findByRole("button", { name: `Session ${id}` }));
    await waitFor(() => expect(screen.getByLabelText("Conversation"))
      .toHaveAttribute("data-conversation-id", id));
    // Navigation also lists the library. Consume that read before queueing a
    // deferred legacy-citation lookup, so the test exercises the intended call.
    await waitFor(() => expect(mocks.listLibraryDocuments).toHaveBeenCalledTimes(libraryReads + 1));
  }

  it("opens shared media directly by the attested document id", async () => {
    mocks.getLibraryDocument.mockResolvedValue({
      ...libraryDocument("shared-media", "shared.mp4"),
      contentType: "video/mp4",
      modality: "video",
      analyzerId: null,
      summary: "",
      visibility: "shared",
    });
    const user = userEvent.setup();

    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.click(
      await screen.findByRole("button", { name: "Open shared citation" }),
    );

    expect(mocks.getLibraryDocument).toHaveBeenCalledWith("shared-media");
    expect(await screen.findByText("Playing shared-media at 42000")).toBeInTheDocument();
  });

  describe.each(["attested", "legacy"] as const)("pending %s citation", (kind) => {
    it.each([
      { destination: "B", outcome: "success" },
      { destination: "B", outcome: "failure" },
      { destination: "A", outcome: "success" },
      { destination: "A", outcome: "failure" },
    ] as const)("ignores late $outcome after leaving A for B (ending in $destination)", async ({ destination, outcome }) => {
      const user = userEvent.setup();
      render(<ChatApp />);
      await selectLoadedSession(user, "A");
      const pending = deferred<LibraryDocument>();
      const document = kind === "attested"
        ? mediaDocument("shared-media", "shared.mp4")
        : mediaDocument("legacy-media", "legacy.mp4");
      const trigger = kind === "attested" ? "Open shared citation" : "Open legacy citation";
      const lookup = kind === "attested" ? mocks.getLibraryDocument : mocks.listLibraryDocuments;
      const previousReads = lookup.mock.calls.length;
      lookup.mockReturnValueOnce(kind === "attested" ? pending.promise : pending.promise.then((value) => [value]));
      await user.click(screen.getByRole("button", { name: trigger }));
      expect(lookup).toHaveBeenCalledTimes(previousReads + 1);

      await selectLoadedSession(user, "B");
      if (destination === "A") await selectLoadedSession(user, "A");
      await act(async () => {
        if (outcome === "success") pending.resolve(document);
        else pending.reject(new Error("old citation lookup failed"));
      });
      expect(screen.getByLabelText("Conversation")).toHaveAttribute("data-conversation-id", destination);
      expect(screen.queryByText(/^Playing /)).not.toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();

      // The same result remains actionable for a fresh request in this selection.
      lookup.mockImplementationOnce(async () => {
        if (outcome === "failure") throw new Error("current citation lookup failed");
        return kind === "attested" ? document : [document];
      });
      await user.click(screen.getByRole("button", { name: trigger }));
      if (outcome === "success") {
        expect(await screen.findByText(`Playing ${document.id} at ${kind === "attested" ? 42000 : 21000}`))
          .toBeInTheDocument();
      } else {
        expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't open the cited media.");
      }
    });
  });

  it.each([
    { kind: "attested", older: "success", newer: "success" },
    { kind: "attested", older: "failure", newer: "success" },
    { kind: "attested", older: "unplayable", newer: "success" },
    { kind: "attested", older: "success", newer: "failure" },
    { kind: "legacy", older: "success", newer: "success" },
    { kind: "legacy", older: "failure", newer: "success" },
  ] as const)("keeps the newer citation $newer after an older $kind $older resolves", async ({ kind, older, newer }) => {
    const user = userEvent.setup();
    render(<ChatApp />);
    await selectLoadedSession(user, "A");
    const first = deferred<LibraryDocument>();
    const latest = deferred<LibraryDocument>();
    const oldDocument = kind === "attested"
      ? mediaDocument("shared-media", "shared.mp4")
      : mediaDocument("legacy-media", "legacy.mp4");
    const lookup = kind === "attested" ? mocks.getLibraryDocument : mocks.listLibraryDocuments;
    lookup.mockReturnValueOnce(kind === "attested" ? first.promise : first.promise.then((value) => [value]));
    mocks.getLibraryDocument.mockReturnValueOnce(latest.promise);
    await user.click(screen.getByRole("button", {
      name: kind === "attested" ? "Open shared citation" : "Open legacy citation",
    }));
    await user.click(screen.getByRole("button", { name: "Open newer citation" }));
    expect(mocks.getLibraryDocument).toHaveBeenLastCalledWith("newer-media");
    await act(async () => {
      if (newer === "success") latest.resolve(mediaDocument("newer-media", "newer.mp4"));
      else latest.reject(new Error("newer citation lookup failed"));
    });
    if (newer === "success") {
      expect(screen.getByText("Playing newer-media at 84000")).toBeInTheDocument();
    } else {
      expect(screen.getByRole("alert")).toHaveTextContent("Couldn't open the cited media.");
    }

    await act(async () => {
      if (older === "failure") first.reject(new Error("older citation lookup failed"));
      else first.resolve(older === "unplayable" ? { ...oldDocument, modality: "document" } : oldDocument);
    });
    if (newer === "success") {
      expect(screen.getByText("Playing newer-media at 84000")).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } else {
      expect(screen.getByRole("alert")).toHaveTextContent("Couldn't open the cited media.");
      expect(screen.queryByText(/^Playing /)).not.toBeInTheDocument();
    }
  });

  it("lets a newer cached citation supersede an older pending lookup", async () => {
    const user = userEvent.setup();
    render(<ChatApp />);
    await selectLoadedSession(user, "A");
    mocks.getLibraryDocument.mockResolvedValueOnce(mediaDocument("newer-media", "newer.mp4"));
    await user.click(screen.getByRole("button", { name: "Open newer citation" }));
    expect(await screen.findByText("Playing newer-media at 84000")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Close citation player" }));

    const pending = deferred<LibraryDocument>();
    mocks.getLibraryDocument.mockReturnValueOnce(pending.promise);
    await user.click(screen.getByRole("button", { name: "Open shared citation" }));
    await user.click(screen.getByRole("button", { name: "Open newer citation" }));
    expect(screen.getByText("Playing newer-media at 84000")).toBeInTheDocument();
    expect(mocks.getLibraryDocument).toHaveBeenCalledTimes(2);

    await act(async () => pending.resolve(mediaDocument("shared-media", "shared.mp4")));
    expect(screen.getByText("Playing newer-media at 84000")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("ChatApp uploads", () => {
  it("creates the first session with complete draft defaults and never PATCHes null", async () => {
    mocks.listAgents.mockResolvedValue([
      {
        name: "researcher",
        displayName: "Researcher",
        description: "Researches",
        enabled: true,
      },
    ]);
    mockToolCatalog([
      {
        name: "calculator",
        label: "Calculator",
        description: "Calculate",
        source: "built-in",
        risk: "safe",
        requiresApproval: false,
        scopes: [],
        available: true,
        selectable: true,
        detail: null,
        ownership: "application",
        typed: true,
        voice: true,
      },
    ]);
    mocks.getLibrarySummary.mockResolvedValue({
      generatedAt: new Date().toISOString(),
      status: "ok",
      total: 1,
      byStatus: { ready: 1 },
      byModality: { document: 1 },
      recent: [libraryDocument("doc-1", "brief.pdf")],
      maxUploadBytes: 100,
      maxDocuments: 100,
      modalities: ["document"],
    });
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(
      screen.getByRole("textbox", { name: "System prompt" }),
      "Draft prompt",
    );
    await user.click(screen.getByRole("button", { name: "Agent & tools" }));
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Agent" }),
      "researcher",
    );
    await user.click(await screen.findByRole("checkbox", { name: /Calculator/ }));
    await user.click(screen.getByRole("tab", { name: "Context" }));
    await user.click(await screen.findByRole("button", { name: "Add brief.pdf" }));

    expect(mocks.updateSession).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() =>
      expect(mocks.createSession).toHaveBeenCalledWith(
        {
          model: "gpt-5.2",
          systemPrompt: "Draft prompt",
          agentName: "researcher",
          toolOverrides: { added: ["calculator"], removed: [] },
          libraryDocumentIds: ["doc-1"],
        },
        expect.any(AbortSignal),
      ),
    );
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
  });

  it("blocks navigation and runs multi-file uploads sequentially for the captured session", async () => {
    let resolveFirst!: (value: ReturnType<typeof libraryDocument>) => void;
    let resolveSecond!: (value: ReturnType<typeof libraryDocument>) => void;
    mocks.uploadLibraryDocument
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSecond = resolve;
          }),
      );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Queue two uploads" }));
    await waitFor(() => expect(mocks.uploadLibraryDocument).toHaveBeenCalledTimes(1));
    await confirmDeletion(user, "Session A");
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(
      await screen.findByText(/finish before deleting this conversation/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Session B" }));
    expect(
      await screen.findByText(/Wait for active attachments to finish/),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    resolveFirst(libraryDocument("d1", "a.pdf"));
    await waitFor(() =>
      expect(mocks.associateLibraryDocument).toHaveBeenCalledWith("A", "d1"),
    );
    await waitFor(() => expect(mocks.uploadLibraryDocument).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Upload status")).toHaveAttribute("aria-busy", "true");
    resolveSecond(libraryDocument("d2", "b.pdf"));
    await waitFor(() =>
      expect(mocks.associateLibraryDocument).toHaveBeenCalledWith("A", "d2"),
    );
    expect(mocks.uploadLibraryDocument.mock.calls[0][0].name).toBe("a.pdf");
    expect(mocks.uploadLibraryDocument.mock.calls[1][0].name).toBe("b.pdf");
    await waitFor(() =>
      expect(screen.getByLabelText("Upload status")).toHaveAttribute(
        "aria-busy",
        "false",
      ),
    );
  });

  it("releases queue accounting when a queued retry is dismissed before running", async () => {
    let resolveSecond!: (value: ReturnType<typeof libraryDocument>) => void;
    mocks.uploadLibraryDocument
      .mockRejectedValueOnce(new Error("temporary"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSecond = resolve;
          }),
      );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.click(screen.getByRole("button", { name: "Queue two uploads" }));
    await user.click(await screen.findByRole("button", { name: "Retry a.pdf" }));
    await user.click(screen.getByRole("button", { name: "Dismiss a.pdf" }));
    resolveSecond(libraryDocument("d2", "b.pdf"));
    await waitFor(() =>
      expect(screen.getByLabelText("Upload status")).toHaveAttribute(
        "aria-busy",
        "false",
      ),
    );
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();
  });

  it("uses actual narrow ChatApp drawers with mutual exclusion and inert background", async () => {
    Object.defineProperty(window, "innerWidth", { value: 320, configurable: true });
    Object.defineProperty(window, "innerHeight", { value: 240, configurable: true });
    document.documentElement.style.setProperty("--font-scale", "2");
    vi.stubGlobal(
      "matchMedia",
      vi.fn((query: string) => ({
        matches:
          query === "(max-width: 720px)" ||
          query === "(max-width: 1099px)" ||
          query === "(max-width: 1439px)",
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    const sidebarOpener = await screen.findByRole("button", {
      name: "Open conversation sidebar",
    });
    const inspectorOpener = screen.getByRole("button", {
      name: "Open conversation inspector",
    });

    await user.click(sidebarOpener);
    expect(screen.getByRole("dialog", { name: "Chat sessions" })).toBeInTheDocument();
    expect(screen.getByTestId("sidebar-scroll")).toHaveStyle({
      minHeight: "0",
      overflowY: "auto",
      overflowX: "hidden",
    });
    await user.click(screen.getByRole("button", { name: "Settings & more" }));
    const statusLink = screen.getByRole("link", {
      name: "Status (opens in new tab)",
    });
    statusLink.focus();
    expect(statusLink).toHaveFocus();
    expect(document.querySelector("main")).toHaveAttribute("inert");
    expect(screen.queryByRole("dialog", { name: "Conversation inspector" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Close conversation sidebar" }));
    expect(
      await screen.findByRole("button", { name: "Open conversation sidebar" }),
    ).toHaveFocus();

    await user.click(inspectorOpener);
    expect(
      screen.getByRole("dialog", { name: "Conversation inspector" }),
    ).toHaveAttribute("aria-modal", "true");
    expect(document.querySelector("main")).toHaveAttribute("inert");
    expect(screen.queryByRole("dialog", { name: "Chat sessions" })).toBeNull();
    const main = document.querySelector("main") as HTMLElement;
    expect(main).toHaveStyle({ minWidth: "0px" });
    expect(screen.getByRole("button", { name: "Collapse conversation inspector" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Close conversation inspector" }));
    expect(
      await screen.findByRole("button", { name: "Open conversation inspector" }),
    ).toHaveFocus();
  });

  it("hard-disables sidebar navigation with an explanatory, recoverable tooltip while a voice transcript is stuck saving, then re-enables once it resolves", async () => {
    const recoveryTooltip =
      "Finish saving the voice transcript before switching conversations. Use \u201cRetry saving\u201d or \u201cStop waiting\u201d in the voice status bar below.";
    const user = userEvent.setup();
    const { rerender } = render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Voice now has an unsaved transcript stuck saving for the active session.
    mocks.useInlineVoiceLive.mockReturnValue({
      messages: [],
      enabled: true,
      supported: true,
      active: false,
      saving: true,
      phase: "idle",
      statusLabel: "Saving voice transcript…",
      agentLabel: "",
      error: null,
      persistenceError: null,
      hasUnsavedTurns: true,
      exitLocked: true,
      boundSessionId: "A",
      start: vi.fn(),
      stop: vi.fn(),
      retryPersistence: vi.fn(),
      discardPersistence: vi.fn(),
    });
    rerender(<ChatApp />);

    const sessionBButton = screen.getByRole("button", { name: "Session B" });
    const newChatButton = screen.getByRole("button", { name: "New chat" });
    const deleteButton = screen.getByRole("button", { name: "Delete Session A" });
    const headerRename = document.querySelector(
      ".chat-header .editable-session-title-trigger",
    );
    for (const control of [sessionBButton, newChatButton, deleteButton, headerRename]) {
      expect(control).not.toBeDisabled();
      expect(control).toHaveAttribute("aria-disabled", "true");
      const describedById = control?.getAttribute("aria-describedby");
      expect(describedById).toBeTruthy();
      expect(document.getElementById(describedById!)).toHaveTextContent(recoveryTooltip);
    }

    // Clicking disabled controls is inert: no navigation, no deletion.
    await user.click(sessionBButton);
    await user.click(newChatButton);
    await user.click(deleteButton);
    expect(mocks.deleteSession).not.toHaveBeenCalled();
    expect(
      screen.getByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("New conversation", { selector: "strong" })).toBeNull();

    // Once the transcript is saved (or discarded), navigation recovers.
    mocks.useInlineVoiceLive.mockReturnValue({
      messages: [],
      enabled: true,
      supported: true,
      active: false,
      saving: false,
      phase: "idle",
      statusLabel: "",
      agentLabel: "",
      error: null,
      persistenceError: null,
      hasUnsavedTurns: false,
      exitLocked: false,
      boundSessionId: "A",
      start: vi.fn(),
      stop: vi.fn(),
      retryPersistence: vi.fn(),
      discardPersistence: vi.fn(),
    });
    rerender(<ChatApp />);
    expect(screen.getByRole("button", { name: "Session B" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Session B" })).not.toHaveAttribute("title");
    expect(screen.getByRole("button", { name: "Session B" })).not.toHaveAttribute(
      "aria-disabled",
    );
    expect(screen.getByRole("button", { name: "Session B" })).not.toHaveAttribute(
      "aria-describedby",
    );
    await user.click(screen.getByRole("button", { name: "Session B" }));
    expect(
      await screen.findByText("Session B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  it("still surfaces the navigation-lock recovery message for callers outside the sidebar, such as Studio's run-workflow action", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    // Open Studio while everything is still unlocked, so its "run workflow"
    // action (a non-sidebar caller of selectSession) is available.
    await user.click(screen.getByRole("button", { name: /Agents & workflows/ }));
    await screen.findByRole("button", { name: "Run workflow for Session A" });

    mocks.useInlineVoiceLive.mockReturnValue({
      messages: [],
      enabled: true,
      supported: true,
      active: false,
      saving: true,
      phase: "idle",
      statusLabel: "Saving voice transcript…",
      agentLabel: "",
      error: null,
      persistenceError: null,
      hasUnsavedTurns: true,
      exitLocked: true,
      boundSessionId: "A",
      start: vi.fn(),
      stop: vi.fn(),
      retryPersistence: vi.fn(),
      discardPersistence: vi.fn(),
    });
    // Commit the locked state (and its layout-effect-synced ref) before the
    // next interaction, mirroring how a real state transition would already
    // be committed by the time a user's next click occurs.
    rerender(<ChatApp />);
    const runWorkflow = screen.getByRole("button", {
      name: "Run workflow for Session A",
    });

    // Studio isn't gated by the sidebar's disabled prop, so this reaches
    // selectSession() directly and exercises its guard clause. Its banner
    // ends in "...to continue.", distinct from the Sidebar's/header's
    // "...below." hint text, so this also confirms selectSession's own
    // error banner (not one of the lock hints) is what actually rendered.
    await user.click(runWorkflow);
    expect(
      await screen.findByText(/in the voice status bar to continue\./),
    ).toBeInTheDocument();
  });

  // Regression (independent re-review, HIGH): ensureSession() mutates
  // sessionIdRef/activeId unconditionally as soon as its internal
  // api.createSession() call resolves. A caller-side check on the returned
  // promise (like InlineVoiceLive's old shared abandonedRef) is powerless to
  // stop that -- the mutation already happened. These two tests drive the
  // *real* ensureSession callback ChatApp passes into the (mocked)
  // useInlineVoiceLive hook -- not a test double -- to prove the fix's two
  // independent gates (selection generation, and the caller's own
  // isStillWanted predicate) each independently stop a stale creation from
  // clobbering navigation, while the session itself still always joins the
  // sidebar since it's real and already persisted either way.
  it("does not let a voice session creation that is still in flight when the user navigates away drag navigation back once it resolves", async () => {
    let resolveCreate!: (value: ReturnType<typeof session>) => void;
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const { ensureSession } = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };

    // Voice Live starts its very first turn and begins creating a session.
    // The predicate reports "still wanted" for as long as this call stays
    // outstanding -- this particular attempt is never itself discarded.
    let creationResult: Promise<string> | undefined;
    act(() => {
      creationResult = ensureSession(() => true);
    });

    // Before that creation resolves, the user navigates to an existing
    // session -- a real navigation, so it bumps selectionGenerationRef.
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // The stale creation now finally resolves. It must still join the
    // sidebar (it's a real, already-persisted session on the backend either
    // way) but must not drag navigation back to it out from under the user
    // who already moved on.
    await act(async () => {
      resolveCreate(session("C"));
      await creationResult;
    });

    expect(
      screen.getByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Session C" }),
    ).toBeInTheDocument();
  });

  it("does not let a discarded voice session creation switch navigation away from the still-blank view once it resolves", async () => {
    let resolveCreate!: (value: ReturnType<typeof session>) => void;
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const { ensureSession } = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };

    // This time the user discards the voice transcript before creation
    // resolves, without navigating anywhere else -- selectionGenerationRef
    // never changes, so only the caller's isStillWanted predicate can catch
    // this.
    let creationResult: Promise<string> | undefined;
    act(() => {
      creationResult = ensureSession(() => false);
    });

    await act(async () => {
      resolveCreate(session("C"));
      await creationResult;
    });

    // Still on the blank view: the discarded attempt must not have
    // force-navigated the user to the session it created behind the scenes.
    expect(
      screen.getByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();
    // The session is still real and persisted, so it must still show up in
    // the sidebar for the user to open manually if they want it.
    expect(
      await screen.findByRole("button", { name: "Session C" }),
    ).toBeInTheDocument();
  });

  // Regression (final acceptance review, Finding 1): creatingRef only ever
  // deduplicated the underlying network call -- the activation gate itself
  // used to run ONCE, inside that shared promise, evaluating only the FIRST
  // caller's isStillWanted. A later, still-valid caller (e.g. a text send
  // that starts moments after Voice Live kicks off a creation it then
  // abandons) shared that same in-flight promise and had its own "yes"
  // silently discarded. Each caller must now get its own independent
  // activation check after the shared network call resolves.
  it("lets a later still-wanted caller activate a session even though an earlier caller sharing its in-flight creation was discarded", async () => {
    let resolveCreate!: (value: ReturnType<typeof session>) => void;
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const { ensureSession } = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };

    // Two callers race for the exact same in-flight creation, back-to-back
    // with no await between them so both see creatingRef already set and
    // share it. The first (Voice Live) is already abandoned by the time it
    // asks; the second (e.g. a text send/upload moments later) still wants
    // whatever session that shared creation produces.
    let firstResult: Promise<string> | undefined;
    let secondResult: Promise<string> | undefined;
    act(() => {
      firstResult = ensureSession(() => false);
      secondResult = ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveCreate(session("C"));
      await Promise.all([firstResult, secondResult]);
    });

    // The second caller's "yes" must win: sharing an in-flight creation with
    // an already-discarded caller must never silently veto a later caller's
    // own, still-valid activation.
    expect(
      await screen.findByText("Session C", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
  });

  // Regression (acceptance review of 7dabeda, HIGH): entry.mismatchClaimed
  // used to be claimed unconditionally by whichever caller's continuation
  // happened to resume first once a SHARED in-flight creation settled --
  // even an already-ineligible one (stillCurrentSelection/stillWanted
  // false). Unlike the test above (which starts from a blank view, so
  // noSessionActiveYet alone grants activation regardless of
  // mismatchClaimed), this scenario needs a DIFFERENT, already-active
  // session in place first so only the settingsMismatch branch -- the one
  // mismatchClaimed actually gates -- can satisfy activation. A discarded
  // caller's continuation running first must never be able to burn the
  // entry's one-shot mismatch claim ahead of a second, genuinely eligible
  // caller sharing that identical entry.
  it("lets a still-wanted caller supersede an already-active, differently-configured session even though a discarded caller sharing its entry's mismatch check ran first", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("INITIAL"), session("LATER")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // An initial creation fires under the current (blank) settings. It must
    // stay unresolved for now: ensureSession() short-circuits to whatever
    // is already active (sessionIdRef.current) before it ever looks at
    // settings, so the entry the next two callers join below has to be
    // created while NOTHING is active yet -- exactly as it would be if this
    // and the shared entry were two genuinely concurrent intents.
    const initialCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let initialResult: Promise<string> | undefined;
    act(() => {
      initialResult = initialCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // Before it resolves, settings change (a genuinely different intent
    // key from the initial call's), and two callers share THAT entry --
    // back-to-back, no await between them, so both see the same still-empty
    // creatingRef slot for the new key and join the SAME in-flight
    // creation. The first is already discarded by the time it asks (e.g.
    // Voice Live's "Stop waiting"); the second still wants whatever session
    // that shared creation produces (e.g. a plain send/upload).
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Later prompt");
    const laterCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let discardedResult: Promise<string> | undefined;
    let stillWantedResult: Promise<string> | undefined;
    act(() => {
      discardedResult = laterCall.ensureSession(() => false);
      stillWantedResult = laterCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    // The initial creation resolves first -- nothing else is active yet, so
    // it goes through the noSessionActiveYet path, untouched by
    // mismatchClaimed, and activates.
    await act(async () => {
      resolvers[0]();
      await initialResult;
    });
    expect(
      await screen.findByText("Session INITIAL", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // The shared, differently-configured entry resolves next, with
    // "INITIAL" already active. Both waiters' continuations now compete for
    // the entry's one-shot mismatch claim -- the discarded one first, since
    // it raced the shared promise first.
    await act(async () => {
      resolvers[1]();
      await Promise.all([discardedResult, stillWantedResult]);
    });

    // The discarded caller's continuation running first must not have spent
    // the entry's one-shot mismatch claim: the still-wanted second caller
    // must still be able to supersede the already-active "INITIAL" session
    // with the newly created, correctly-configured "LATER" one.
    expect(await stillWantedResult).toBe("LATER");
    expect(
      await screen.findByText("Session LATER", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(mocks.createSession).toHaveBeenCalledTimes(2);
  });

  // Regression (final acceptance review, Finding 2): persistVoiceConversation
  // used to gate its client-side commits only on the session-generation
  // check -- it never re-checked the caller's (InlineVoiceLive's) own
  // attempt-validity signal, so a save already in flight when the user
  // discarded that exact voice attempt would still blindly apply its result
  // once appendVoiceTurns finally resolved. These two tests drive the *real*
  // persistVoiceConversation callback ChatApp passes into the (mocked)
  // useInlineVoiceLive hook -- not a test double -- to prove each of its two
  // independent gates (the caller's isStillValid predicate, and the
  // pre-existing session-generation check) can, on its own, keep a stale
  // voice save's content out of the transcript.
  it("keeps a discarded voice save's content out of the transcript even when the active session never changes", async () => {
    let resolveAppend!: (
      value: Awaited<ReturnType<typeof mocks.appendVoiceTurns>>,
    ) => void;
    mocks.appendVoiceTurns.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveAppend = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    const { persistConversation } = mocks.useInlineVoiceLive.mock.calls.at(
      -1,
    )![0] as {
      persistConversation: (
        sessionId: string,
        conversationId: string,
        turns: { role: "user" | "assistant"; text: string }[],
        isStillValid: () => boolean,
      ) => Promise<void>;
    };

    // A voice save for the currently active session is still in flight when
    // the exact attempt that started it gets discarded (Discard, or a newer
    // voice cycle beginning) -- nothing about the active session changes.
    let stillValid = true;
    let persistResult: Promise<void> | undefined;
    act(() => {
      persistResult = persistConversation(
        "A",
        "conversation-1",
        [{ role: "user", text: "Stale voice turn" }],
        () => stillValid,
      );
    });
    stillValid = false;

    await act(async () => {
      resolveAppend([
        {
          id: "m1",
          sessionId: "A",
          userId: "u1",
          role: "user",
          content: "Stale voice turn",
          status: "complete",
          model: null,
          agent: null,
          createdAt: "",
          source: "voice",
        },
      ]);
      await persistResult;
      // Flush the fire-and-forget reconcile/refresh chain
      // persistVoiceConversation kicks off after the append settles, so the
      // assertion below covers that later work too, not just the immediate
      // append result.
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.queryByText("Stale voice turn")).not.toBeInTheDocument();
  });

  it("keeps a voice save's content out of the transcript when the user navigates away and back before it resolves, even though the attempt itself was never invalidated", async () => {
    let resolveAppend!: (
      value: Awaited<ReturnType<typeof mocks.appendVoiceTurns>>,
    ) => void;
    mocks.appendVoiceTurns.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveAppend = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    const { persistConversation } = mocks.useInlineVoiceLive.mock.calls.at(
      -1,
    )![0] as {
      persistConversation: (
        sessionId: string,
        conversationId: string,
        turns: { role: "user" | "assistant"; text: string }[],
        isStillValid: () => boolean,
      ) => Promise<void>;
    };

    // The attempt itself is never invalidated -- isStillValid stays true for
    // the whole test -- but the user navigates A -> B -> A before the save
    // resolves. Only the session-generation half of the gate (not
    // isStillValid) can catch this: the session id matches again ("A"), but
    // its generation has moved on.
    let persistResult: Promise<void> | undefined;
    act(() => {
      persistResult = persistConversation(
        "A",
        "conversation-1",
        [{ role: "user", text: "Stale voice turn" }],
        () => true,
      );
    });

    await user.click(await screen.findByRole("button", { name: "Session B" }));
    expect(
      await screen.findByText("Session B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    await act(async () => {
      resolveAppend([
        {
          id: "m1",
          sessionId: "A",
          userId: "u1",
          role: "user",
          content: "Stale voice turn",
          status: "complete",
          model: null,
          agent: null,
          createdAt: "",
          source: "voice",
        },
      ]);
      await persistResult;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(screen.queryByText("Stale voice turn")).not.toBeInTheDocument();
  });

  // Regression (independent re-review, HIGH 2): creatingRef only ever
  // deduplicated the underlying network call by presence -- any caller that
  // reused an in-flight creatingRef promise got a session built from
  // whatever model/systemPrompt/agent/tools/docs the FIRST caller's settings
  // happened to be at the time, even if a LATER caller's own current
  // settings had since diverged (e.g. after Stop waiting + New chat resets
  // them, or the user just edits the draft again). This test drives the
  // *real* ensureSession callback ChatApp passes into the (mocked)
  // useInlineVoiceLive hook, changing the real system prompt via the real
  // (unmocked) ConversationInspector between two calls, to prove a caller
  // whose settings have diverged from an in-flight creation fires its own
  // request instead of silently inheriting the stale one.
  it("fires its own session creation instead of reusing an in-flight one when the caller's settings have since diverged", async () => {
    const resolvers: Array<() => void> = [];
    mocks.createSession.mockImplementation(
      (value: object) =>
        new Promise((resolve) => {
          resolvers.push(() => resolve({ ...session("C"), ...value }));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Switch the real inspector to its Instructions section and set a draft
    // system prompt -- while still in "new chat" (no session yet), this
    // writes straight through to ChatApp's systemPrompt state.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    const promptBox = screen.getByLabelText("System prompt");
    await user.type(promptBox, "Prompt A");

    const firstCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let firstResult: Promise<string> | undefined;
    act(() => {
      firstResult = firstCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
    expect(mocks.createSession).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ systemPrompt: "Prompt A" }),
      expect.any(AbortSignal),
    );

    // Before that creation resolves, the caller's settings diverge -- change
    // the draft system prompt to a different value while still in "new
    // chat", exactly as would happen after Stop waiting + New chat, or a
    // plain draft edit.
    await user.clear(promptBox);
    await user.type(promptBox, "Prompt B");

    const secondCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let secondResult: Promise<string> | undefined;
    act(() => {
      secondResult = secondCall.ensureSession(() => true);
    });

    // The second, differently-configured caller must fire its own request
    // rather than silently reusing the first's in-flight (and now stale)
    // creation.
    expect(mocks.createSession).toHaveBeenCalledTimes(2);
    expect(mocks.createSession).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ systemPrompt: "Prompt B" }),
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolvers.forEach((resolve) => resolve());
      await Promise.all([firstResult, secondResult]);
    });
  });

  // Regression (voice acceptance round 11, HIGH): creatingRef's intent
  // fingerprint used to key only on settings, never on selection
  // generation. New chat resets settings to a fixed, deterministic default
  // (same model/systemPrompt/agent/tools/docs every time) but never clears
  // creatingRef, so an abandoned voice creation started while already on
  // default settings produced the exact same fingerprint as a later
  // send/upload's creation after Stop waiting + New chat -- even though the
  // two belong to entirely different selection generations. This drives the
  // *real* ensureSession callback and the *real* New chat button to prove a
  // later caller in a new generation always fires (and activates) its own
  // request instead of silently inheriting an earlier, already-abandoned
  // generation's in-flight creation just because both generations'
  // settings happen to coincide.
  it("does not let an abandoned voice session creation from an earlier generation be reused after New chat resets back to the same default settings", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("OLD"), session("NEW")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live begins creating a session under the current (default)
    // settings, then is abandoned before that creation resolves.
    const firstCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let firstResult: Promise<string> | undefined;
    act(() => {
      firstResult = firstCall.ensureSession(() => false);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // "New chat" bumps the selection generation and resets settings back to
    // the exact same defaults they already were -- no visible settings
    // change, but a genuinely different generation.
    await user.click(screen.getByRole("button", { name: "New chat" }));

    // A fresh caller (e.g. a text send) in the new generation asks for a
    // session under those (coincidentally identical) default settings.
    const secondCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let secondResult: Promise<string> | undefined;
    act(() => {
      secondResult = secondCall.ensureSession(() => true);
    });

    // Even though the settings fingerprint alone would match the still-
    // in-flight, already-abandoned first generation's creation, the new
    // generation must fire its own independent request.
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolvers.forEach((resolve) => resolve());
      await Promise.all([firstResult, secondResult]);
    });

    // The still-current (second) generation's own, freshly created session
    // must be what actually gets activated -- not the abandoned first
    // generation's.
    expect(
      await screen.findByText("Session NEW", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 11, HIGH -- literal scenario):
  // proves the same New-chat-then-diverge flow using the real "New chat"
  // button (rather than editing the draft directly, as the round-10 test
  // above does) followed by genuinely different settings, end to end.
  it("fires its own session creation for a send after New chat resets settings differently than an earlier abandoned voice creation", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("OLD"), session("NEW")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Instructions" }));
    const promptBox = screen.getByLabelText("System prompt");
    await user.type(promptBox, "Voice prompt");

    const firstCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let firstResult: Promise<string> | undefined;
    act(() => {
      firstResult = firstCall.ensureSession(() => false);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
    expect(mocks.createSession).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ systemPrompt: "Voice prompt" }),
      expect.any(AbortSignal),
    );

    // Stop waiting + New chat: bumps generation and resets the system
    // prompt back to blank.
    await user.click(screen.getByRole("button", { name: "New chat" }));

    // The user then types a different prompt before sending. Instructions is
    // still the inspector's open section, so there is nothing to re-navigate.
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");

    const secondCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let secondResult: Promise<string> | undefined;
    act(() => {
      secondResult = secondCall.ensureSession(() => true);
    });

    expect(mocks.createSession).toHaveBeenCalledTimes(2);
    expect(mocks.createSession).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ systemPrompt: "Send prompt" }),
      expect.any(AbortSignal),
    );

    await act(async () => {
      resolvers.forEach((resolve) => resolve());
      await Promise.all([firstResult, secondResult]);
    });

    expect(
      await screen.findByText("Session NEW", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 12 test scaffolding, extended in
  // round 13): two callers with genuinely different settings (and so their
  // own creatingRef entries, per the round-10/11 fixes above) can each have
  // their own api.createSession() network call in flight at the same time.
  // These two tests drive two differently-configured concurrent
  // ensureSession() calls -- standing in for Voice Live (issued first) and
  // a typed send after editing settings (issued second, hence the
  // genuinely LATER intent by sequence) -- and resolve their underlying
  // creations in each possible order.
  //
  // Regression (voice acceptance round 13, MEDIUM; corrected in round 15,
  // HIGH, after discovering resolution order alone was an unreliable proxy
  // for "later intent" -- see the sequence comment on creatingRef): only
  // the genuinely LATER-ISSUED intent may ever supersede an already-active
  // mismatched one, regardless of which one's underlying network call
  // happens to resolve first. When the later-issued (send) intent resolves
  // after the earlier one (voice) already activated, it correctly
  // supersedes -- the conversation on screen reflects the most recent
  // settings. A Promise's own resolved value is fixed the instant it
  // settles, so the earlier-resolving caller's own already-returned id
  // never changes after the fact -- only which caller "already activated"
  // matters, and that is decided by *issuance* order, never resolution
  // order (see the sibling test below for the mirror image).
  it("lets the later-resolving, differently-configured (send-shaped) creation supersede the earlier-issued (voice-shaped) one that already activated", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live's ensureSession call, under the current (blank) settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // A concurrent, differently-configured intent (e.g. a typed send after
    // editing the draft system prompt) fires its OWN creation rather than
    // sharing voice's in-flight one -- proven by the round-10 fix above.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    const sendCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let sendResult: Promise<string> | undefined;
    act(() => {
      sendResult = sendCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    // The earlier-issued (voice) creation resolves first. Nothing else is
    // active yet, so it activates and its OWN ensureSession() call resolves
    // to "VOICE" -- a value that, once settled, can never change.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(
      await screen.findByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // The later-issued (send) intent's own creation resolves *after* voice
    // already activated, under genuinely different settings. Rather than
    // silently inheriting voice's already-active session, it supersedes:
    // its own ensureSession() call resolves to its own "SEND" id, and the
    // conversation actually on screen switches to match.
    await act(async () => {
      resolvers[1]();
      await sendResult;
    });
    expect(await voiceResult).toBe("VOICE");
    expect(await sendResult).toBe("SEND");
    expect(
      await screen.findByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 15, HIGH): the mirror image of the
  // sibling test above, and the exact defect this round fixes. Voice is
  // issued FIRST (lower sequence) but its underlying network call happens
  // to settle SECOND, after the genuinely later-issued (send) intent has
  // already activated. Resolution order alone must never let the older,
  // staler intent win -- see "older voice intent resolving after newer
  // send can replace active session while send continues hidden" and the
  // sequence comment on creatingRef/activeActivationSequenceRef.
  it("does not let the earlier-issued (voice-shaped) creation supersede the later-issued (send-shaped) one that already activated, even though voice resolves after it", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live's ensureSession call fires FIRST, under the current
    // (blank) settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // A concurrent, differently-configured intent (e.g. a typed send after
    // editing the draft system prompt) fires its OWN, genuinely LATER (by
    // sequence) creation.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    const sendCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let sendResult: Promise<string> | undefined;
    act(() => {
      sendResult = sendCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    // The later-issued (send) intent resolves FIRST this time. Nothing is
    // active yet, so it activates normally.
    await act(async () => {
      resolvers[1]();
      await sendResult;
    });
    expect(
      await screen.findByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Voice's own creation resolves SECOND, under its own (now stale)
    // settings. Even though it resolves AFTER send already activated --
    // the exact shape that used to let resolution order win -- voice is
    // the EARLIER-issued intent (lower sequence) and must not supersede.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(await sendResult).toBe("SEND");
    // Voice's own call falls back to the session that's actually current,
    // never its own now-orphaned "VOICE" creation.
    expect(await voiceResult).toBe("SEND");
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
  });

  // Regression (voice acceptance round 15, HIGH): proves the narrower,
  // previously-unclosed race one hop earlier than the "already-streaming"
  // test above closes too. Resolving both underlying creations back-to-back
  // (rather than waiting for streamChat before resolving voice, as that
  // test deliberately does) lets the two calls' own multi-hop promise
  // chains genuinely interleave hop-by-hop: send()'s own ensureSession()
  // call activates internally (sessionIdRef.current is set) one microtask
  // before send()'s CALLER code -- the `streamingSessionIdRef.current =
  // sessionId;` line, one further `await` hop later -- actually runs, so
  // currentSessionInUse alone still reads false at the exact instant
  // voice's own activation-decision code executes. Only the sequence-based
  // guard (activeActivationSequenceRef) closes this exact window.
  it("keeps active/send coherent when a genuinely later send() and an earlier-issued voice intent resolve in the same interleaved microtask batch", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice starts creating a session FIRST, under the current (blank)
    // settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // The user edits settings and sends a REAL message -- a genuinely
    // LATER intent (by sequence) that fires its own concurrent creation.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // Resolve BOTH underlying creations back-to-back -- no artificial
    // synchronization point in between -- so the two calls' own multi-hop
    // promise chains genuinely interleave.
    await act(async () => {
      resolvers[1]();
      resolvers[0]();
      await voiceResult;
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    });

    // send() must have streamed into its own, genuinely-later "SEND"
    // session -- never voice's stale "VOICE" one.
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );
    expect(mocks.streamChat).toHaveBeenCalledTimes(1);
    // Voice's own call must fall back to the session that's actually
    // current and being streamed into, never its own now-orphaned "VOICE"
    // creation.
    expect(await voiceResult).toBe("SEND");
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
  });

  // Regression (voice acceptance round 13, MEDIUM -- real send() integration):
  // proves the later-resolving, differently-configured intent supersedes
  // through the *real* send() path, not just ensureSession's own return
  // value in isolation. A real "Send" click, under different settings than
  // a concurrent voice creation that resolves and activates first, must
  // still stream into its OWN session once its own creation resolves --
  // never silently inherit voice's already-active but differently
  // configured one, since that would run the user's message with stale
  // model/prompt/tools/docs it never asked for.
  it("streams a real send() into its own session once its creation resolves, superseding a concurrent voice-shaped session that activated first under different settings", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live starts creating a session under the current (blank)
    // settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // The user edits the draft system prompt and sends a real message
    // before voice's creation resolves -- send()'s own ensureSession()
    // call, with different settings, fires its own concurrent creation.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // Voice's creation resolves first. Nothing else is active yet, so it
    // activates -- but this is only a transient intermediate state here,
    // not the final outcome, since send's own differently-configured
    // creation is still in flight.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(
      await screen.findByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // The send's own creation resolves after voice already activated,
    // under genuinely different settings -- it supersedes.
    await act(async () => {
      resolvers[1]();
    });

    // The real send() must have streamed into its own session ("SEND")
    // once its own ensureSession() call resolved and superseded, never
    // into voice's differently-configured "VOICE" session.
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );
    expect(
      await screen.findByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 13 background review, HIGH): once a
  // real send() has already activated its own session AND begun actively
  // streaming into it, a later-resolving, differently-keyed intent (e.g.
  // Voice Live, racing its own creation under different settings) must
  // never be allowed to supersede it. send()/runUpload() capture their own
  // session id ONCE and never re-read activeId/sessionIdRef afterward, so
  // a superseding activation wouldn't confuse send()'s own closure (it
  // would keep correctly streaming into and reconciling its original
  // session) -- but the visible header/sidebar would flip to a different,
  // unrelated session while the message pane kept showing/updating the
  // original one, and any OTHER caller reading activeId (a second send, a
  // voice turn) would then target the wrong conversation entirely.
  it("keeps a real, already-streaming send()'s session active against a later-resolving, differently-keyed voice intent", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live starts creating a session under the current (blank)
    // settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // The user then edits the draft system prompt and sends a real message
    // -- send()'s own ensureSession() call, under different settings,
    // fires its own concurrent creation rather than sharing voice's.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // send()'s OWN creation resolves FIRST this time: nothing is active
    // yet, so it activates AND immediately begins real, visible streaming
    // (the mock never calls onDone, so it stays actively "in flight" just
    // like a real in-progress response).
    await act(async () => {
      resolvers[1]();
    });
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );
    expect(
      await screen.findByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Voice's differently-keyed creation resolves SECOND, after send() has
    // already activated and started actively streaming into "SEND". Even
    // though voice's settings genuinely differ from what's active (a
    // mismatch that would otherwise win per the "latest-intent-wins"
    // design), it must NOT be allowed to supersede a session with a real,
    // in-flight consumer.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });

    // Voice's own call falls back to the session that's actually current
    // and in use, rather than being hijacked into its own orphaned
    // "VOICE" session that nothing is showing.
    expect(await voiceResult).toBe("SEND");
    // The header must still show "SEND" -- never flip to "VOICE" out from
    // under the actively-streaming conversation.
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
    // Only ONE stream was ever started, and only into "SEND".
    expect(mocks.streamChat).toHaveBeenCalledTimes(1);
  });

  // Regression (voice acceptance round 17, HIGH): currentSessionInUse only
  // ever protects a session for as long as something is LITERALLY still
  // streaming/uploading into it -- it goes false again the instant that
  // finishes, even though the session's real, already-committed content
  // stays fully displayed. A completed voice persist never touches
  // streamingSessionIdRef/uploadTargetsRef at all, so before this round's
  // fix a later-resolving, differently-keyed creation could still supersede
  // the session hours after voice's real content had already been saved and
  // shown, flipping the header/sidebar to a new, unrelated session while
  // the just-persisted transcript stayed on screen underneath it.
  // consumedSessionIdRef/activeSessionConsumed close that gap by staying
  // sticky once real content has ever been committed, independent of
  // whether anything is actively in flight at the moment a competitor
  // resolves.
  it("keeps a session active after voice has fully persisted real content to it, against a later-resolving, differently-keyed send() creation", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("A"), session("B")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    mocks.appendVoiceTurns.mockResolvedValueOnce([
      {
        id: "m1",
        sessionId: "A",
        userId: "u1",
        role: "user",
        content: "Hello from voice",
        status: "complete",
        model: null,
        agent: null,
        createdAt: "",
        source: "voice",
      },
    ]);
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice starts creating a session under the current (blank) settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
      persistConversation: (
        sessionId: string,
        conversationId: string,
        turns: { role: "user" | "assistant"; text: string }[],
        isStillValid: () => boolean,
      ) => Promise<void>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // The user edits the draft system prompt and sends a real message --
    // send()'s own ensureSession() call, under genuinely different
    // settings, fires its own concurrent creation rather than sharing
    // voice's.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // Voice's own creation resolves first -- nothing is active yet, so
    // this is a trivial noSessionActiveYet activation.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(await voiceResult).toBe("A");
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Voice's turn is now FULLY persisted -- real, saved backend content --
    // well before send's differently-keyed creation resolves. Nothing is
    // currently streaming or uploading at this instant, so only the new,
    // sticky protection can save this case.
    await act(async () => {
      await voiceCall.persistConversation(
        "A",
        "conversation-1",
        [{ role: "user", text: "Hello from voice" }],
        () => true,
      );
    });
    expect(await screen.findByText("Hello from voice")).toBeInTheDocument();

    // send()'s differently-keyed creation resolves NOW, long after voice's
    // persist has already fully landed.
    await act(async () => {
      resolvers[1]();
    });

    // send() must have proceeded into "A" -- the session that's genuinely
    // already established and holds voice's saved turn -- never into an
    // orphaned "B" that nothing shows.
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "A" }),
      expect.anything(),
    );
    expect(
      screen.getByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
    // Voice's real, previously-saved content must still be visible.
    expect(screen.getByText("Hello from voice")).toBeInTheDocument();
  });

  // Regression (voice acceptance round 17, HIGH): finalize() clears
  // streamingSessionIdRef.current -- the ONLY thing currentSessionInUse
  // depended on -- essentially at its very start, well BEFORE awaiting
  // api.listMessages() and committing the final reconciled transcript.
  // Before this round's fix, a differently-keyed creation resolving inside
  // that exact async gap would see currentSessionInUse already false (and
  // nothing else protecting the session), win the mismatch, and silently
  // flip activeId to the new, unrelated session while send()'s own
  // finalize() was still mid-flight -- landing its reconciled content under
  // a UI nominally showing something else. consumedSessionIdRef is set
  // synchronously alongside streamingSessionIdRef, before any await, so it
  // keeps protecting the session through this entire window.
  it("keeps a real send()'s session active against a later, differently-keyed creation resolving inside finalize()'s async gap", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("SEND"), session("VOICE")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    let resolveListMessages!: (
      value: Awaited<ReturnType<typeof mocks.listMessages>>,
    ) => void;
    mocks.listMessages.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveListMessages = resolve;
        }),
    );
    // finalize()'s trailing refreshSessions() re-fetches the session list
    // for its title lookup; include the newly-created sessions so the
    // header's title doesn't fall back to "Untitled" once that lands.
    mocks.listSessions.mockResolvedValue(created);
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // send() starts creating a session FIRST, under the current (blank)
    // settings -- this is entry #1, the lower activation sequence number.
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));

    // Only AFTER send()'s own creation is already in flight does the user
    // edit settings and voice starts its own, later, differently-keyed
    // creation -- entry #2, a HIGHER activation sequence number than
    // send's. This ordering matters: the pre-existing round-15 guard
    // (`entry.sequence > activeActivationSequenceRef.current`) alone
    // already blocks any LOWER-sequence (earlier-created) challenger from
    // ever superseding a HIGHER-sequence active session, regardless of
    // consumedSessionIdRef. To actually exercise this round's new sticky
    // protection in isolation, the challenger must be the one created
    // later (and thus hold the higher sequence) while still losing the
    // race to be the one that actually activates first.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Voice prompt");
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // send()'s own creation (entry #1, lower sequence) resolves first,
    // activates, and begins streaming.
    await act(async () => {
      resolvers[0]();
    });
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );

    // The assistant's response completes: onDone fires finalize(), which
    // synchronously clears streamingSessionIdRef.current before awaiting
    // listMessages (held open by resolveListMessages above).
    const handlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onMetadata: (value: {
        userMessageId: string | null;
        assistantMessageId: string;
      }) => void;
      onDelta: (text: string) => void;
      onDone: () => void;
    };
    act(() => {
      handlers.onMetadata({
        userMessageId: "user-1",
        assistantMessageId: "assistant-1",
      });
      handlers.onDelta("Final assistant reply");
      handlers.onDone();
    });

    // Voice's differently-keyed creation (entry #2, HIGHER sequence than
    // send's already-active entry) resolves NOW, inside finalize()'s async
    // gap -- after streamingSessionIdRef.current was cleared but before
    // listMessages resolves and the final content commits. Without this
    // round's fix, nothing else would stop it: currentSessionInUse is
    // already false and the sequence check passes (2 > 1).
    await act(async () => {
      resolvers[1]();
      await voiceResult;
    });

    // Voice's own call must fall back to "SEND" -- the session that's
    // genuinely already established and mid-finalize -- never its own
    // orphaned "VOICE" session.
    expect(await voiceResult).toBe("SEND");
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();

    // Let finalize()'s listMessages resolve and its reconciled content
    // land -- it must land under "SEND", the session actually still shown.
    await act(async () => {
      resolveListMessages([
        {
          id: "assistant-1",
          sessionId: "SEND",
          userId: "assistant",
          role: "assistant",
          content: "Final assistant reply",
          status: "complete",
          model: "gpt-5.2",
          agent: null,
          createdAt: "",
        },
      ]);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(await screen.findByText("Final assistant reply")).toBeInTheDocument();
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 18, HIGH): ensureSession()'s own
  // activation block used to set only sessionIdRef.current synchronously;
  // consumedSessionIdRef.current was marked externally by send()/
  // runUpload() AFTER their own `await ensureSession()` call returned -- an
  // additional microtask hop later than ensureSession()'s own internal
  // activation (an `await` always yields at least once, even for an
  // already-resolved promise). A differently-keyed, higher-sequence
  // competitor's own ensureSession() continuation could land in exactly
  // that gap: consumedSessionIdRef.current still read as unset, so it
  // would legitimately (per the existing sequence-based supersession rule)
  // win and switch sessionIdRef.current to its own session -- even though
  // the original caller had already captured its own id and was about to
  // stream into it. The UI would then show the new session while streaming
  // silently continued, unseen, into the old one.
  it("marks a send()'s session consumed atomically inside ensureSession(), before a later, differently-keyed voice creation resolving back-to-back can supersede it", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("SEND"), session("VOICE")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // send() starts creating a session FIRST, under the current (blank)
    // settings -- this is entry #1, the lower activation sequence number.
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));

    // Only AFTER send()'s own creation is already in flight does the user
    // edit settings and voice starts its own, later, differently-keyed
    // creation -- entry #2, a HIGHER activation sequence number than
    // send's.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Voice prompt");
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // Resolve BOTH underlying creations back-to-back -- no artificial
    // synchronization point in between -- so send()'s own ensureSession()
    // activation (entry #1) and voice's (entry #2) genuinely interleave hop
    // by hop, with no external code running between them. send's own
    // internal continuation (which, with this round's fix, now marks
    // consumedSessionIdRef.current in the SAME synchronous block as
    // activation) always completes one hop ahead of voice's corresponding
    // hop, since it was resolved first.
    await act(async () => {
      resolvers[0]();
      resolvers[1]();
      await voiceResult;
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    });

    // send() must have streamed into its own "SEND" session.
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );
    // Voice's own call must fall back to "SEND" -- never its own "VOICE".
    expect(await voiceResult).toBe("SEND");
    // Critically, the UI itself must still show "SEND" as active -- not
    // silently flip to "VOICE" while streaming continues, unseen, into
    // "SEND".
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
  });

  // Regression (voice acceptance round 18, HIGH): finalize()'s very first
  // lines clear streamingRef.current and call setStreaming(false)
  // synchronously -- unlocking navigation and new sends -- well before its
  // own `await api.listMessages()` resolves. Before this round's fix, once
  // the user had since navigated away, this now-stale finalize's eventual,
  // unconditional setMessages(reconcileMessages(...)) would still land the
  // OLD session's reconciled content on top of whatever the newly-selected
  // session's own, freshly-loaded messages the navigation had just shown --
  // a session mix.
  it("does not let a stale finalize()'s delayed listMessages() land on a different session the user has since navigated to", async () => {
    let resolveListMessagesA!: (
      value: Awaited<ReturnType<typeof mocks.listMessages>>,
    ) => void;
    mocks.listMessages.mockImplementation((sessionId: string) => {
      if (sessionId === "A") {
        return new Promise((resolve) => {
          resolveListMessagesA = resolve;
        });
      }
      return Promise.resolve([]);
    });
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(await screen.findByRole("button", { name: "Session A" }));
    expect(
      await screen.findByText("Session A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "A" }),
      expect.anything(),
    );

    // The assistant's response completes: onDone fires finalize(), which
    // synchronously clears streamingRef.current -- unlocking navigation --
    // before its own await api.listMessages("A") resolves (held open by
    // resolveListMessagesA above).
    const handlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onDone: () => void;
    };
    act(() => {
      handlers.onDone();
    });

    // While that stale finalize is still pending, the user navigates to
    // the other real, pre-existing "Session B" -- streamingRef.current is
    // already false, so nothing blocks it.
    await user.click(screen.getByRole("button", { name: "Session B" }));
    expect(
      await screen.findByText("Session B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Session A's stale finalize() finally resolves its own listMessages
    // call.
    await act(async () => {
      resolveListMessagesA([
        {
          id: "assistant-1",
          sessionId: "A",
          userId: "assistant",
          role: "assistant",
          content: "Final assistant reply for A",
          status: "complete",
          model: "gpt-5.2",
          agent: null,
          createdAt: "",
        },
      ]);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The UI must still show Session B, with none of session A's stale,
    // late-arriving content -- no session mix.
    expect(
      screen.getByText("Session B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Final assistant reply for A"),
    ).not.toBeInTheDocument();
  });

  // Regression (voice acceptance round 18, HIGH -- companion to the
  // navigation case above): the same stale, unlocked finalize() must also
  // never clobber a genuinely NEWER send()'s still-live streaming text when
  // no navigation happens at all -- just a second message sent into the
  // same session while the first's finalize is still awaiting
  // listMessages().
  it("does not let a stale finalize()'s delayed listMessages() clear a newer send()'s still-live streaming text", async () => {
    let resolveListMessages!: (
      value: Awaited<ReturnType<typeof mocks.listMessages>>,
    ) => void;
    mocks.listMessages.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveListMessages = resolve;
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);

    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await screen.findByText("Session A", {
      selector: ".chat-header .editable-session-title-text",
    });

    // The first send streams and completes.
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    const firstHandlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onDone: () => void;
    };
    act(() => {
      firstHandlers.onDone();
    });
    // finalize() has synchronously cleared streamingRef.current and is now
    // awaiting its own (deliberately deferred) listMessages("A") call.

    // A second, genuinely newer send starts and begins streaming real,
    // visible live text while the first send's finalize is still pending.
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(2));
    const secondHandlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onDelta: (t: string) => void;
    };
    act(() => {
      secondHandlers.onDelta("Newer live answer in progress");
    });
    expect(
      await screen.findByText("Newer live answer in progress"),
    ).toBeInTheDocument();

    // The first send's stale finalize() now finally resolves.
    await act(async () => {
      resolveListMessages([]);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The second, genuinely newer send's still-live streaming text must
    // survive untouched -- the stale finalize must not have cleared it.
    expect(
      screen.getByText("Newer live answer in progress"),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 13, HIGH): a hung createSession()
  // network call (dropped connection, backend stall) previously stayed
  // cached in creatingRef forever -- a later Retry (after voice's own
  // PERSIST_TIMEOUT_MS fired) or a plain text send would join the exact
  // same doomed promise and hang right along with it, with no way out short
  // of a page reload. The bounded SESSION_CREATION_TIMEOUT_MS race must
  // reject the first caller with a diagnosable error AND evict the entry so
  // a subsequent attempt fires a genuinely fresh createSession() call
  // instead of re-joining the same hung promise.
  it("evicts a permanently hung session creation once the bounded timeout trips, so a retry fires a fresh request instead of hanging forever", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.createSession.mockImplementationOnce(() => new Promise(() => {}));
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const call = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let firstResult: Promise<string> | undefined;
    act(() => {
      firstResult = call.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // Deliberately the synchronous advanceTimersByTime, not the *Async
    // variant: the async variant fires each due timer via a real
    // setImmediate so the microtask queue can drain in between, but that
    // extra hop is exactly what makes Node observe this rejection as
    // "unhandled" for one tick before our own await below attaches its
    // handler (a PromiseRejectionHandledWarning, confirmed to reproduce
    // even in a minimal Promise.race+hung-sibling repro with no relation
    // to this file's production code). The synchronous variant fires the
    // timer and lets our pre-existing `.catch` on the race/timeout chain
    // observe the rejection within the same synchronous flush.
    act(() => {
      vi.advanceTimersByTime(20_000);
    });
    await expect(firstResult).rejects.toThrow(
      "Creating the conversation is taking too long. Please try again.",
    );

    // A retry (e.g. voice's own Retry button, or a plain text send) must
    // fire a genuinely fresh createSession() call -- not silently re-join
    // the same hung promise -- and succeed normally this time.
    let secondResult: Promise<string> | undefined;
    act(() => {
      secondResult = call.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));
    expect(await secondResult).toBe("C");
    expect(
      await screen.findByText("Session C", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    vi.useRealTimers();
  });

  // Regression (voice acceptance round 13, HIGH): voice's "Stop waiting"
  // control calls abandonPendingSessionCreation() so a hung creation can be
  // released right away -- without this, the only way out of a hung
  // createSession() call was to wait out the full
  // SESSION_CREATION_TIMEOUT_MS bound even after the user had already asked
  // to stop waiting.
  it("lets abandonPendingSessionCreation evict a hung creation immediately, without waiting out the bounded timeout", async () => {
    // Fake timers here even though nothing is ever advanced: ensureSession
    // still schedules its own real SESSION_CREATION_TIMEOUT_MS deadline
    // internally, and this test never lets that entry settle one way or
    // the other before abandoning it. Under real timers that dangling
    // 20s timeout would still be armed (harmlessly, but noisily) well
    // after this test body returns; parking it on the fake clock instead
    // means it simply never fires, since nothing advances that clock.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.createSession.mockImplementationOnce(() => new Promise(() => {}));
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const call = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
      abandonPendingSessionCreation: () => void;
    };
    act(() => {
      void call.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
    const [, firstSignal] = mocks.createSession.mock.calls[0] as [
      unknown,
      AbortSignal,
    ];
    expect(firstSignal.aborted).toBe(false);

    act(() => {
      call.abandonPendingSessionCreation();
    });
    expect(firstSignal.aborted).toBe(true);

    // No timer advancement at all: the slot must already be free, and a
    // subsequent call must fire a genuinely fresh request rather than
    // rejoining the abandoned one.
    let secondResult: Promise<string> | undefined;
    act(() => {
      secondResult = call.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));
    expect(await secondResult).toBe("C");
    expect(
      await screen.findByText("Session C", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    vi.useRealTimers();
  });

  // Regression (voice acceptance round 13 background review, HIGH):
  // abandonPendingSessionCreation ("Stop waiting") must never abort a
  // creation that's still genuinely relied upon by ANOTHER concurrent
  // caller sharing the exact same in-flight request -- the intentional
  // dedup design lets identical settings + selection generation join one
  // network call. The "Stop waiting" control is visible/clickable as soon
  // as voice.saving is true, with no gating on any timeout and no
  // disabling of the Composer while voice is saving, so a user could
  // previously click it while an unrelated, healthy plain send() was
  // sharing that exact same pending creation -- aborting it out from
  // under that unrelated send, which would then fail with a raw abort
  // error instead of ever getting its session.
  it("does not abort a shared pending session creation still relied upon by another caller when only one side abandons it", async () => {
    let resolveCreate!: (value: ReturnType<typeof session>) => void;
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        }),
    );
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    const call = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
      abandonPendingSessionCreation: () => void;
    };

    // Voice starts creating a session under the current (blank) settings.
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = call.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
    const [, signal] = mocks.createSession.mock.calls[0] as [
      unknown,
      AbortSignal,
    ];
    expect(signal.aborted).toBe(false);

    // A second, unrelated caller under the IDENTICAL settings/selection
    // generation (e.g. a plain text send racing the same lazy-creation
    // path) joins the SAME in-flight request rather than firing its own --
    // the existing, intentional dedup design.
    let otherResult: Promise<string> | undefined;
    act(() => {
      otherResult = call.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // Voice abandons its OWN wait ("Stop waiting"). The other caller is
    // still relying on this exact same request, so the underlying network
    // call must be left running rather than aborted out from under it.
    act(() => {
      call.abandonPendingSessionCreation();
    });
    expect(signal.aborted).toBe(false);

    // The underlying request now resolves normally -- BOTH callers' own
    // ensureSession() invocations race the same entry.promise regardless
    // of abandon (which never rejects/settles either specific call, only
    // the shared cache slot and the network controller), so both must
    // still succeed and converge on the same activated session.
    await act(async () => {
      resolveCreate(session("C"));
      await Promise.all([voiceResult, otherResult]);
    });
    expect(await voiceResult).toBe("C");
    expect(await otherResult).toBe("C");
    expect(
      await screen.findByText("Session C", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 15, HIGH): abandonPendingSessionCreation
  // ("Stop waiting") used to recompute an intent key from CURRENT settings
  // at the moment it was clicked. If those settings changed after voice's
  // own call joined its entry -- without any navigation, so voice's call is
  // never told to give up -- the recomputed key could coincidentally match
  // a DIFFERENT, entirely unrelated caller's entry (e.g. a typed send fired
  // under the new settings) instead of voice's own now-stale-keyed one,
  // wrongly aborting that unrelated caller's healthy creation. Voice's own
  // waiter must be released by identity (voiceWaiterRef), never by
  // re-deriving a key from settings that may have drifted since voice's own
  // call actually joined.
  it("does not abort an unrelated, differently-keyed session creation when settings changed before Stop waiting was clicked", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice starts creating a session under the current (blank) settings.
    const call = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
      abandonPendingSessionCreation: () => void;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = call.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);
    const [, voiceSignal] = mocks.createSession.mock.calls[0] as [
      unknown,
      AbortSignal,
    ];
    expect(voiceSignal.aborted).toBe(false);

    // WITHOUT navigating away, the user edits the draft system prompt and
    // sends a real message -- a genuinely different intent key, so it
    // fires its own, separate creation rather than sharing voice's.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Send prompt");
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));
    const [, sendSignal] = mocks.createSession.mock.calls[1] as [
      unknown,
      AbortSignal,
    ];
    expect(sendSignal.aborted).toBe(false);

    // Voice clicks "Stop waiting" only now, after settings have already
    // changed. A key recomputed from the CURRENT (edited) settings would
    // match send's entry, not voice's own (blank-settings) one -- the
    // exact stale-key defect this round fixes.
    act(() => {
      call.abandonPendingSessionCreation();
    });

    // Voice's own, now-abandoned creation is aborted...
    expect(voiceSignal.aborted).toBe(true);
    // ...but send's entirely unrelated, still-healthy creation must be left
    // completely alone.
    expect(sendSignal.aborted).toBe(false);

    // Send's creation resolves normally and activates -- proving it was
    // never disturbed by voice's abandon.
    await act(async () => {
      resolvers[1]();
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    });
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SEND" }),
      expect.anything(),
    );
    expect(
      screen.getByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // Clean up voice's own abandoned (but never network-settled) promise:
    // it safely falls back to whatever session is actually current rather
    // than its own orphaned "VOICE" one, and resolving it here (rather than
    // leaving it pending) avoids a real SESSION_CREATION_TIMEOUT_MS timer
    // dangling past the end of this test.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(await voiceResult).toBe("SEND");
  });

  // Regression (voice acceptance round 13, MEDIUM): the intent key must
  // incorporate tool overrides and library document selections -- not just
  // the system prompt -- so a later-resolving intent that differs *only* by
  // those fields still correctly supersedes an already-active, differently
  // (but blank-)configured one.
  it("supersedes on a later-resolving intent that differs only by tool overrides and library documents, not the system prompt", async () => {
    mockToolCatalog([
      {
        name: "calculator",
        label: "Calculator",
        description: "Calculate",
        source: "built-in",
        risk: "safe",
        requiresApproval: false,
        scopes: [],
        available: true,
        selectable: true,
        detail: null,
        ownership: "application",
        typed: true,
        voice: true,
      },
    ]);
    mocks.getLibrarySummary.mockResolvedValue({
      generatedAt: new Date().toISOString(),
      status: "ok",
      total: 1,
      byStatus: { ready: 1 },
      byModality: { document: 1 },
      recent: [libraryDocument("doc-1", "brief.pdf")],
      maxUploadBytes: 100,
      maxDocuments: 100,
      modalities: ["document"],
    });
    const resolvers: Array<() => void> = [];
    const created = [session("VOICE"), session("SEND")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    expect(
      await screen.findByText("New conversation", { selector: "strong" }),
    ).toBeInTheDocument();

    // Voice Live's ensureSession call, under the current (blank) settings.
    const voiceCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult: Promise<string> | undefined;
    act(() => {
      voiceResult = voiceCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // A concurrent intent enables a tool override and attaches a library
    // document -- no system prompt change at all -- and fires its own
    // creation rather than sharing voice's in-flight one.
    await user.click(screen.getByRole("button", { name: "Agent & tools" }));
    await user.click(await screen.findByRole("checkbox", { name: /Calculator/ }));
    await user.click(screen.getByRole("tab", { name: "Context" }));
    await user.click(await screen.findByRole("button", { name: "Add brief.pdf" }));
    const sendCall = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let sendResult: Promise<string> | undefined;
    act(() => {
      sendResult = sendCall.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    // The earlier-issued (voice) creation resolves first and activates.
    await act(async () => {
      resolvers[0]();
      await voiceResult;
    });
    expect(
      await screen.findByText("Session VOICE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    // The later-issued (send) intent's own creation -- differing only by
    // tool overrides and library documents -- resolves after voice already
    // activated, and correctly supersedes it.
    await act(async () => {
      resolvers[1]();
      await sendResult;
    });
    expect(await voiceResult).toBe("VOICE");
    expect(await sendResult).toBe("SEND");
    expect(mocks.createSession).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({
        toolOverrides: { added: ["calculator"], removed: [] },
        libraryDocumentIds: ["doc-1"],
      }),
      expect.any(AbortSignal),
    );
    expect(
      await screen.findByText("Session SEND", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  it("atomically owns a voice-first shared creation through send, a late unrelated creation, and upload", async () => {
    const created = [session("SHARED"), session("LATE")];
    const resolvers: Array<() => void> = [];
    mocks.listSessions.mockResolvedValue([]);
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    mocks.uploadLibraryDocument.mockResolvedValue(
      libraryDocument("doc-shared", "a.pdf"),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await screen.findByText("New conversation", { selector: "strong" });

    const firstVoiceOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let firstVoice!: Promise<string>;
    act(() => {
      firstVoice = firstVoiceOptions.ensureSession(() => true);
    });
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Later voice");
    const lateVoiceOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let lateVoice!: Promise<string>;
    act(() => {
      lateVoice = lateVoiceOptions.ensureSession(() => true);
    });
    expect(mocks.createSession).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolvers[0]();
      await firstVoice;
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    });
    expect(await firstVoice).toBe("SHARED");
    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SHARED" }),
      expect.anything(),
    );

    await act(async () => {
      resolvers[1]();
      await lateVoice;
    });
    expect(await lateVoice).toBe("SHARED");
    expect(
      screen.getByText("Session SHARED", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();

    mocks.listSessions.mockResolvedValue(created);
    const handlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onMetadata: (value: {
        userMessageId: string | null;
        assistantMessageId: string;
      }) => void;
      onDelta: (text: string) => void;
      onDone: () => void;
    };
    act(() => {
      handlers.onMetadata({
        userMessageId: "shared-user",
        assistantMessageId: "shared-assistant",
      });
      handlers.onDelta("Shared reply");
      handlers.onDone();
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send draft message" })).toBeEnabled(),
    );

    await user.click(screen.getByRole("button", { name: "Queue one upload" }));
    await waitFor(() =>
      expect(mocks.associateLibraryDocument).toHaveBeenCalledWith(
        "SHARED",
        "doc-shared",
      ),
    );
    expect(mocks.createSession).toHaveBeenCalledTimes(2);
    expect(
      screen.getByText("Session SHARED", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  it("claims an early existing session for upload before a late creation's next microtask", async () => {
    const created = [session("ACTIVE"), session("LATE")];
    const resolvers: Array<() => void> = [];
    mocks.listSessions.mockResolvedValue([]);
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    mocks.uploadLibraryDocument.mockResolvedValue(
      libraryDocument("doc-active", "a.pdf"),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await screen.findByText("New conversation", { selector: "strong" });

    const activeVoiceOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let activeVoice!: Promise<string>;
    act(() => {
      activeVoice = activeVoiceOptions.ensureSession(() => true);
    });
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Late settings");
    const lateVoiceOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let lateVoice!: Promise<string>;
    act(() => {
      lateVoice = lateVoiceOptions.ensureSession(() => true);
    });

    await act(async () => {
      resolvers[0]();
      await activeVoice;
    });
    expect(await activeVoice).toBe("ACTIVE");

    await user.click(screen.getByRole("button", { name: "Queue one upload" }));
    await act(async () => {
      resolvers[1]();
      await lateVoice;
    });

    expect(await lateVoice).toBe("ACTIVE");
    await waitFor(() =>
      expect(mocks.associateLibraryDocument).toHaveBeenCalledWith(
        "ACTIVE",
        "doc-active",
      ),
    );
    expect(
      screen.getByText("Session ACTIVE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
  });

  // Regression (voice acceptance round 19, HIGH): round 18 only marked
  // consumedSessionIdRef.current from the activation branch. A caller that
  // instead falls through to the shared-entry/settings-mismatch FALLBACK --
  // e.g. a second waiter joining an already-activated, same-key entry --
  // returned its id bare, unmarked, from that path. send()/runUpload() still
  // mark it themselves right after their own `await ensureSession()` call
  // returns, but that is at least one more microtask hop after
  // ensureSession()'s own activating waiter completes its activation in the
  // SAME back-to-back flush -- exactly the gap a differently-keyed, later
  // creation resolving in that same flush can land in and illegitimately
  // supersede, per the same class of race round 18 closed for activation.
  it("marks a shared-entry fallback consumer's session consumed atomically inside ensureSession(), before a later, differently-keyed creation resolving back-to-back can supersede it", async () => {
    const resolvers: Array<() => void> = [];
    const created = [session("SHARED"), session("LATE")];
    mocks.createSession.mockImplementation(
      () =>
        new Promise((resolve) => {
          const value = created[resolvers.length];
          resolvers.push(() => resolve(value));
        }),
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await screen.findByText("New conversation", { selector: "strong" });

    // Voice's own call registers FIRST against entry #1 (blank settings).
    const voiceOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let voiceResult!: Promise<string>;
    act(() => {
      voiceResult = voiceOptions.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(1));

    // send() joins the SAME entry (identical settings/generation -- no new
    // creation) -- it registers SECOND against entry #1.
    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    expect(mocks.createSession).toHaveBeenCalledTimes(1);

    // Only now does settings change and a differently-keyed, LATER voice
    // call start its own, separate entry #2.
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    await user.type(screen.getByLabelText("System prompt"), "Later prompt");
    const lateOptions = mocks.useInlineVoiceLive.mock.calls.at(-1)![0] as {
      ensureSession: (isStillWanted?: () => boolean) => Promise<string>;
    };
    let lateResult!: Promise<string>;
    act(() => {
      lateResult = lateOptions.ensureSession(() => true);
    });
    await waitFor(() => expect(mocks.createSession).toHaveBeenCalledTimes(2));

    // Resolve BOTH underlying creations back-to-back -- no separating await
    // -- so entry #1's two waiters (voice, then send) and entry #2's own
    // waiter all settle within the same flush. Voice (registered first)
    // activates; send (registered second, same key) falls through to the
    // FALLBACK path -- this round's fix. Entry #2's later, differently-keyed
    // continuation must not supersede once it does.
    await act(async () => {
      resolvers[0]();
      resolvers[1]();
      await voiceResult;
      await lateResult;
      await waitFor(() => expect(mocks.streamChat).toHaveBeenCalledTimes(1));
    });

    expect(mocks.streamChat).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: "SHARED" }),
      expect.anything(),
    );
    expect(await voiceResult).toBe("SHARED");
    // The later, differently-keyed intent must fall back to the already-
    // active "SHARED" session -- never activate its own unseen "LATE" one.
    expect(await lateResult).toBe("SHARED");
    expect(
      screen.getByText("Session SHARED", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Session LATE", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).not.toBeInTheDocument();
  });

  it("fences delayed slash finalize after navigation, edits, rename, and a newer send", async () => {
    const model = (id: string, displayName: string) => ({
      id,
      displayName,
      category: "chat",
      format: "openai",
      conversational: true,
      contextWindow: 128000,
      maxOutputTokens: 32000,
      options: [],
    });
    mocks.listModels.mockResolvedValue({
      models: [model("gpt-5.2", "GPT-5.2"), model("gpt-new", "GPT New")],
    });
    const current = new Map([
      ["A", session("A")],
      ["B", session("B")],
    ]);
    mocks.listSessions.mockImplementation(async () => [...current.values()]);
    mocks.updateSession.mockImplementation(
      async (id: string, value: Record<string, unknown>) => {
        const updated = { ...current.get(id)!, ...value };
        current.set(id, updated);
        return updated;
      },
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await screen.findByText("Session A", {
      selector: ".chat-header .editable-session-title-text",
    });

    let resolveOldList!: (value: ReturnType<typeof session>[]) => void;
    const oldList = new Promise<ReturnType<typeof session>[]>((resolve) => {
      resolveOldList = resolve;
    });
    mocks.listMessages.mockResolvedValueOnce([
      {
        id: "slash-user",
        sessionId: "A",
        userId: "u1",
        role: "user",
        content: "/settings",
        status: "complete",
        model: "gpt-5.2",
        agent: null,
        createdAt: "",
      },
      {
        id: "slash-assistant",
        sessionId: "A",
        userId: "assistant",
        role: "assistant",
        content: "Old command reply",
        status: "complete",
        model: "gpt-5.2",
        agent: null,
        createdAt: "",
      },
    ]);
    mocks.listSessions.mockImplementationOnce(() => oldList);

    await user.click(screen.getByRole("button", { name: "Send slash command" }));
    const oldHandlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onMetadata: (value: {
        userMessageId: string | null;
        assistantMessageId: string;
      }) => void;
      onDelta: (text: string) => void;
      onDone: () => void;
    };
    act(() => {
      oldHandlers.onMetadata({
        userMessageId: "slash-user",
        assistantMessageId: "slash-assistant",
      });
      oldHandlers.onDelta("Old command reply");
      oldHandlers.onDone();
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send draft message" })).toBeEnabled(),
    );

    await user.click(screen.getByRole("button", { name: "Session B" }));
    await screen.findByText("Session B", {
      selector: ".chat-header .editable-session-title-text",
    });
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Model" }),
      "gpt-new",
    );
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    const prompt = await screen.findByRole("textbox", { name: "System prompt" });
    await user.clear(prompt);
    await user.type(prompt, "Fresh prompt");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(current.get("B")).toMatchObject({
        model: "gpt-new",
        systemPrompt: "Fresh prompt",
      }),
    );

    const header = document.querySelector(".chat-header");
    expect(header).not.toBeNull();
    await user.click(within(header as HTMLElement).getByRole("button", { name: "Rename" }));
    const titleInput = within(header as HTMLElement).getByRole("textbox", {
      name: "Conversation title",
    });
    await user.clear(titleInput);
    await user.type(titleInput, "Renamed B");
    await user.click(within(header as HTMLElement).getByRole("button", { name: "Save" }));
    await screen.findByText("Renamed B", {
      selector: ".chat-header .editable-session-title-text",
    });

    await user.click(screen.getByRole("button", { name: "Send draft message" }));
    const newHandlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onDelta: (text: string) => void;
    };
    act(() => newHandlers.onDelta("Newer B answer"));
    expect(await screen.findByText("Newer B answer")).toBeInTheDocument();

    await act(async () => {
      resolveOldList([
        { ...session("A"), title: "Stale A", model: "gpt-5.2" },
        {
          ...session("B"),
          title: "Stale B",
          model: "gpt-5.2",
          systemPrompt: "Stale prompt",
        },
      ]);
      await Promise.resolve();
    });

    expect(screen.getByText("Newer B answer")).toBeInTheDocument();
    expect(
      screen.getByText("Renamed B", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Stale B")).toBeNull();
    expect(screen.getByRole("textbox", { name: "System prompt" })).toHaveValue(
      "Fresh prompt",
    );
    await user.click(screen.getByRole("button", { name: "Model" }));
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("gpt-new");
  });

  // Same-session edits must also beat a slash command's late settings refresh.
  it("fences a same-session slash finalize against a model change, a system-prompt edit, and a rename made while it awaits, with no navigation involved", async () => {
    const model = (id: string, displayName: string) => ({
      id,
      displayName,
      category: "chat",
      format: "openai",
      conversational: true,
      contextWindow: 128000,
      maxOutputTokens: 32000,
      options: [],
    });
    mocks.listModels.mockResolvedValue({
      models: [model("gpt-5.2", "GPT-5.2"), model("gpt-new", "GPT New")],
    });
    const current = new Map([["A", session("A")]]);
    mocks.listSessions.mockImplementation(async () => [...current.values()]);
    mocks.updateSession.mockImplementation(
      async (id: string, value: Record<string, unknown>) => {
        const updated = { ...current.get(id)!, ...value };
        current.set(id, updated);
        return updated;
      },
    );
    const user = userEvent.setup();
    render(<ChatApp />);
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await screen.findByText("Session A", {
      selector: ".chat-header .editable-session-title-text",
    });

    let resolveStaleList!: (value: ReturnType<typeof session>[]) => void;
    const staleList = new Promise<ReturnType<typeof session>[]>((resolve) => {
      resolveStaleList = resolve;
    });
    mocks.listMessages.mockResolvedValueOnce([
      {
        id: "slash-user",
        sessionId: "A",
        userId: "u1",
        role: "user",
        content: "/settings",
        status: "complete",
        model: "gpt-5.2",
        agent: null,
        createdAt: "",
      },
      {
        id: "slash-assistant",
        sessionId: "A",
        userId: "assistant",
        role: "assistant",
        content: "Old command reply",
        status: "complete",
        model: "gpt-5.2",
        agent: null,
        createdAt: "",
      },
    ]);
    mocks.listSessions.mockImplementationOnce(() => staleList);

    await user.click(screen.getByRole("button", { name: "Send slash command" }));
    const oldHandlers = mocks.streamChat.mock.calls.at(-1)![1] as {
      onMetadata: (value: {
        userMessageId: string | null;
        assistantMessageId: string;
      }) => void;
      onDelta: (text: string) => void;
      onDone: () => void;
    };
    act(() => {
      oldHandlers.onMetadata({
        userMessageId: "slash-user",
        assistantMessageId: "slash-assistant",
      });
      oldHandlers.onDelta("Old command reply");
      oldHandlers.onDone();
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send draft message" })).toBeEnabled(),
    );

    await user.selectOptions(
      screen.getByRole("combobox", { name: "Model" }),
      "gpt-new",
    );
    await user.click(screen.getByRole("button", { name: "Instructions" }));
    const prompt = await screen.findByRole("textbox", { name: "System prompt" });
    await user.clear(prompt);
    await user.type(prompt, "Fresh prompt");

    const header = document.querySelector(".chat-header");
    expect(header).not.toBeNull();
    await user.click(within(header as HTMLElement).getByRole("button", { name: "Rename" }));
    const titleInput = within(header as HTMLElement).getByRole("textbox", {
      name: "Conversation title",
    });
    await user.clear(titleInput);
    await user.type(titleInput, "Renamed A");
    await user.click(within(header as HTMLElement).getByRole("button", { name: "Save" }));
    await screen.findByText("Renamed A", {
      selector: ".chat-header .editable-session-title-text",
    });

    await act(async () => {
      resolveStaleList([
        {
          ...session("A"),
          title: "Stale A",
          model: "gpt-5.2",
          systemPrompt: "Stale prompt",
        },
      ]);
      await Promise.resolve();
    });

    expect(
      screen.getByText("Renamed A", {
        selector: ".chat-header .editable-session-title-text",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Stale A")).toBeNull();
    expect(screen.getByRole("textbox", { name: "System prompt" })).toHaveValue(
      "Fresh prompt",
    );
    await user.click(screen.getByRole("button", { name: "Model" }));
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("gpt-new");
  });
});


function liveConsentSnapshot(
  id: string,
  consent: Session["toolConsent"],
  status: ToolConsentStatus,
): ReturnType<typeof makeInspectorSnapshot> {
  return { ...makeInspectorSnapshot(id), toolAutoApproveAvailable: true,
    toolConsent: consent ?? null, toolConsentActive: status === "active", toolConsentStatus: status };
}

it("keeps session auto-approval visible and revocable while a chat stream is active", async () => {
  const consent = {
    id: "chat-consent", scope: "session" as const, grantedAt: "2026-09-06T00:00:00Z",
    expiresAt: "2099-09-06T08:00:00Z", toolCount: 11,
  };
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), toolConsent: consent }, makeChatSession("B")]);
  let serverConsent: Session["toolConsent"] = consent;
  mocks.getInspector.mockImplementation(async (id: string) => liveConsentSnapshot(
    id, id === "A" ? serverConsent : null, id === "A" && serverConsent ? "active" : "off",
  ));
  mocks.setSessionToolConsent.mockImplementation(async () => {
    serverConsent = null;
    return { ...makeChatSession("A"), toolConsent: null };
  });
  render(<ChatApp />);
  await userEvent.click(await screen.findByRole("button", { name: "Session A" }));
  expect(await screen.findByText("Auto-approval on for this session")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Collapse conversation inspector" }));
  expect(screen.getByRole("button", { name: "Open conversation inspector" })).toBeInTheDocument();
  expect(screen.getAllByRole("complementary", { name: "Session tool auto-approval" })).toHaveLength(1);
  expect(screen.getByText("Auto-approval on for this session")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Send draft message" }));
  await waitFor(() => expect(mocks.streamChat).toHaveBeenCalled());
  expect(screen.getByRole("button", { name: "Revoke auto-approval" })).toBeEnabled();
  await userEvent.click(screen.getByRole("button", { name: "Revoke auto-approval" }));
  expect(mocks.setSessionToolConsent).toHaveBeenCalledWith("A", false);
  await waitFor(() => expect(screen.queryByRole("complementary", { name: "Session tool auto-approval" })).toBeNull());
  // Revocation is independent of the stream and never sends a new chat turn.
  expect(mocks.streamChat).toHaveBeenCalledTimes(1);
  // Restore the persisted layout preference for subsequent chat tests.
  await userEvent.click(screen.getByRole("button", { name: "Open conversation inspector" }));
});


it("does not restore revoked consent from a stale generic settings response", async () => {
  const consent = {
    id: "old-consent", scope: "session" as const, grantedAt: "2026-09-06T00:00:00Z",
    expiresAt: "2099-09-06T08:00:00Z", toolCount: 11,
  };
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), toolConsent: consent }]);
  let serverConsent: Session["toolConsent"] = consent;
  mocks.getInspector.mockImplementation(async (id: string) => liveConsentSnapshot(
    id, id === "A" ? serverConsent : null, id === "A" && serverConsent ? "active" : "off",
  ));
  mocks.setSessionToolConsent.mockImplementation(async () => {
    serverConsent = null;
    return { ...makeChatSession("A"), toolConsent: null };
  });
  let finish!: (session: Session) => void;
  mocks.updateSession.mockImplementation(() => new Promise<Session>((resolve) => { finish = resolve; }));
  render(<ChatApp />);
  await userEvent.click(await screen.findByRole("button", { name: "Session A" }));
  await screen.findByText("Auto-approval on for this session");
  await userEvent.click(screen.getByRole("button", { name: "Instructions" }));
  await userEvent.type(screen.getByRole("textbox", { name: "System prompt" }), "New instructions");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(mocks.updateSession).toHaveBeenCalled());
  await userEvent.click(screen.getByRole("button", { name: "Revoke auto-approval" }));
  await waitFor(() => expect(screen.queryByText("Auto-approval on for this session")).toBeNull());
  await act(async () => finish({ ...makeChatSession("A"), systemPrompt: "New instructions", toolConsent: consent }));
  expect(screen.queryByRole("complementary", { name: "Session tool auto-approval" })).toBeNull();
});


it("keeps changed consent inactive through renewal until the new grant is inspected", async () => {
  const oldGrant: NonNullable<Session["toolConsent"]> = {
    id: "old-grant", scope: "session", grantedAt: "2026-09-06T00:00:00Z",
    expiresAt: "2099-09-06T08:00:00Z", toolCount: 7,
  };
  const newGrant = { ...oldGrant, id: "renewed-grant", expiresAt: "2099-09-07T08:00:00Z", toolCount: 12 };
  let renewed = false;
  let verified = false;
  const pendingInspections: Array<(snapshot: ReturnType<typeof makeInspectorSnapshot>) => void> = [];
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), toolConsent: oldGrant }]);
  mocks.getInspector.mockImplementation((id: string) => {
    if (renewed && !verified) return new Promise((resolve) => { pendingInspections.push(resolve); });
    return Promise.resolve(liveConsentSnapshot(id, renewed ? newGrant : oldGrant, renewed ? "active" : "changed"));
  });
  mocks.setSessionToolConsent.mockImplementation(async () => {
    renewed = true;
    return { ...makeChatSession("A"), toolConsent: newGrant };
  });
  render(<ChatApp />);
  await userEvent.click(await screen.findByRole("button", { name: "Session A" }));
  const banner = await screen.findByRole("complementary", { name: "Session tool auto-approval" });
  await waitFor(() => expect(within(banner).getByText(/needs renewal/)).toBeVisible());
  expect(screen.queryByText("Auto-approval on for this session")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Agent & tools" }));
  expect(screen.getByRole("checkbox", { name: "Auto-approve enabled tools for this session" })).not.toBeChecked();
  await userEvent.click(screen.getByRole("button", { name: "Renew consent for current enabled tools" }));
  await waitFor(() => expect(pendingInspections.length).toBeGreaterThan(0));
  expect(mocks.setSessionToolConsent).toHaveBeenCalledWith("A", true);
  expect(screen.getByRole("checkbox", { name: "Auto-approve enabled tools for this session" })).not.toBeChecked();
  expect(screen.queryByText("Auto-approval on for this session")).toBeNull();
  verified = true;
  await act(async () => {
    for (const resolve of pendingInspections) resolve(liveConsentSnapshot("A", newGrant, "active"));
  });
  await screen.findByText("Auto-approval on for this session");
  expect(screen.getByRole("checkbox", { name: "Auto-approve enabled tools for this session" })).toBeChecked();
  expect(within(screen.getByRole("complementary", { name: "Session tool auto-approval" })).getByText(/12 enabled tool contracts/)).toBeVisible();
});

it("removes verified-active claims after an Inspector fetch failure, but keeps the grant revocable", async () => {
  const consent: NonNullable<Session["toolConsent"]> = {
    id: "checked-grant", scope: "session", grantedAt: "2026-09-06T00:00:00Z",
    expiresAt: "2099-09-06T08:00:00Z", toolCount: 11,
  };
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), toolConsent: consent }]);
  mocks.getInspector.mockResolvedValue(liveConsentSnapshot("A", consent, "active"));
  render(<ChatApp />);
  await userEvent.click(await screen.findByRole("button", { name: "Session A" }));
  await screen.findByText("Auto-approval on for this session");
  mocks.getInspector.mockRejectedValue(new Error("Inspector connection lost"));
  await userEvent.click(screen.getByRole("button", { name: "Instructions" }));
  await userEvent.type(screen.getByRole("textbox", { name: "System prompt" }), "Updated instructions");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  const banner = screen.getByRole("complementary", { name: "Session tool auto-approval" });
  await waitFor(() => expect(within(banner).getByText(/unverified/)).toBeVisible());
  expect(screen.queryByText("Auto-approval on for this session")).toBeNull();
  expect(within(banner).getByText(/11 enabled tool contracts/)).toBeVisible();
  expect(within(banner).getByRole("button", { name: "Revoke auto-approval" })).toBeEnabled();
  expect(within(banner).getByRole("button", { name: "Refresh consent status" })).toBeEnabled();
});

it("does not restore an old active Inspector result after a successful revocation", async () => {
  const consent: NonNullable<Session["toolConsent"]> = {
    id: "stale-inspection-grant", scope: "session", grantedAt: "2026-09-06T00:00:00Z",
    expiresAt: "2099-09-06T08:00:00Z", toolCount: 11,
  };
  let serverConsent: Session["toolConsent"] = consent;
  let reads = 0;
  let finishOld!: (snapshot: ReturnType<typeof makeInspectorSnapshot>) => void;
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), toolConsent: consent }]);
  mocks.getInspector.mockImplementation((id: string) => {
    if (++reads === 2) return new Promise((resolve) => { finishOld = resolve; });
    return Promise.resolve(liveConsentSnapshot(id, serverConsent, serverConsent ? "changed" : "off"));
  });
  mocks.setSessionToolConsent.mockImplementation(async () => {
    serverConsent = null;
    return { ...makeChatSession("A"), toolConsent: null };
  });
  render(<ChatApp />);
  await userEvent.click(await screen.findByRole("button", { name: "Session A" }));
  const banner = await screen.findByRole("complementary", { name: "Session tool auto-approval" });
  await waitFor(() => expect(within(banner).getByText(/needs renewal/)).toBeVisible());
  await userEvent.click(within(banner).getByRole("button", { name: "Refresh consent status" }));
  await waitFor(() => expect(reads).toBe(2));
  await userEvent.click(within(banner).getByRole("button", { name: "Revoke auto-approval" }));
  await waitFor(() => expect(screen.queryByRole("complementary", { name: "Session tool auto-approval" })).toBeNull());
  await act(async () => finishOld(liveConsentSnapshot("A", consent, "active")));
  expect(screen.queryByRole("complementary", { name: "Session tool auto-approval" })).toBeNull();
});
