// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Message } from "@/lib/types";
import { ApiError } from "@/lib/api";
import { apiFetch } from "@/lib/auth";
import { reconcileMessages } from "@/lib/sessionMutation";
import { ChatApp } from "./ChatApp";
import { MemoryPreferenceProvider } from "./MemoryPreferenceProvider";
import { CHAT_MODEL_CATALOG, emptyLibrarySummary, makeChatSession, makeInspectorSnapshot, resetChatAppMocks } from "./chatTestFixtures";

const mocks = await vi.hoisted(async () => {
  const { createChatAppMocks } = await import("./chatTestFixtures");
  return {
    ...createChatAppMocks(), getImageOptions: vi.fn(), getCompareOptions: vi.fn(),
    generateSessionImage: vi.fn(), compareModels: vi.fn(), selectComparison: vi.fn(),
    fetchImageArtifact: vi.fn(), voice: vi.fn(), start: vi.fn(),
    libraryEnabled: false, associateLibraryDocument: vi.fn(),
  };
});
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), ...mocks }));
vi.mock("@/lib/auth", async (original) => ({ ...await original<typeof import("@/lib/auth")>(), apiFetch: vi.fn() }));
vi.mock("@/lib/inspector", () => mocks);
vi.mock("./VoiceLiveProvider", () => ({
  useVoiceLiveConfig: () => ({ enabled: false, toolsAvailable: false }),
}));
vi.mock("./LibraryProvider", () => ({ useLibraryConfig: () => ({ enabled: mocks.libraryEnabled }) }));
vi.mock("./CustomToolsProvider", () => ({ useCustomToolsConfig: () => ({ enabled: false }) }));
vi.mock("./AdminLink", () => ({ AdminLink: () => null }));
vi.mock("./UserMenu", () => ({ UserMenu: () => null }));
vi.mock("./InlineVoiceLive", () => ({
  InlineVoiceLiveStatus: () => null,
  mergeDisplayMessages: (messages: Message[]) => messages,
  voiceMessagesForSession: () => [],
  useInlineVoiceLive: (props: object) => {
    mocks.voice(props);
    return { active: false, supported: false, phase: "idle", saving: false, persistenceError: null,
      error: null, start: mocks.start, stop: vi.fn(), exitLocked: false, messages: [], boundSessionId: null };
  },
}));

const models = ["Larch", "Spruce", "Router", "Disabled"].map((displayName, index) => ({
  ...CHAT_MODEL_CATALOG.models[0], displayName, id: displayName.toLowerCase(), runtimeEnabled: index !== 3,
  category: index === 2 ? "router" : "chat",
  maxOutputTokens: index === 1 ? 800 : 4096,
  options: ["one", "two"].map((region) => ({
    deploymentName: `${displayName}-${region}`, modelVersion: `v${index}`, region, dataZone: "us", residency: "global",
  })),
}));
const images = { enabled: true, directGeneration: true, models: [{ id: "paint", displayName: "Paint",
  provider: "Example", sizes: ["square", "wide"], qualities: ["standard"], residencies: ["global"], prices: [] }] };
const options = { enabled: true, maxCandidates: 2, models: models.map(({ id, displayName }) => ({
  id, displayName, minOutputTokens: id === "larch" ? 16 : 1,
  priceVersion: "v1", priceInputPer1M: 1, priceOutputPer1M: null,
})) };
const button = (name: string) => screen.getByRole("button", { name });
const text = () => screen.getByRole("combobox", { name: "Message" });
const history = () => mocks.voice.mock.lastCall?.[0].history;
function row(id: string, role: Message["role"], content: string, sessionId = "A"): Message {
  return { id, role, content, userId: "u1", sessionId, agent: null, model: null, status: "complete",
    createdAt: `2026-01-01T10:00:0${id}Z` };
}
function comparison(id: string, selected = false): Message[] {
  return [
    { ...row("1", "user", "Test prompt"), comparison: { id, candidate: null, selected: null }, fromCommand: !selected },
    { ...row("3", "assistant", "Successful result"), comparison: { id, candidate: "A", selected }, fromCommand: !selected },
    { ...row("2", "assistant", "Failed result"), comparison: { id, candidate: "B", selected: false }, status: "error" },
  ];
}
function generated(intentId: string) {
  return [
    { ...row("1", "user", "A tree", "C"), intentId },
    { ...row("2", "assistant", "Saved picture", "C"), intentId, attachments: [
      { id: "picture", kind: "image", mimeType: "image/png", model: "paint", prompt: "A tree", size: "wide" },
    ] },
  ];
}
beforeEach(() => {
  vi.resetAllMocks();
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
  resetChatAppMocks(mocks);
  mocks.libraryEnabled = false;
  mocks.listModels.mockResolvedValue({ ...CHAT_MODEL_CATALOG, models });
  mocks.getImageOptions.mockResolvedValue(images);
  mocks.getCompareOptions.mockResolvedValue(options);
  vi.mocked(apiFetch).mockResolvedValue(new Response(null, { status: 404 }));
  mocks.fetchImageArtifact.mockReturnValue(new Promise(() => {}));
  window.history.replaceState(null, "", "/");
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("opens document selection from Text by keyboard without creating or associating a session", async () => {
  mocks.libraryEnabled = true;
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 1099px)", addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }));
  mocks.getLibrarySummary.mockResolvedValue({
    ...emptyLibrarySummary(), total: 1,
    recent: [{ id: "guide", filename: "Garden.pdf", modality: "document", status: "ready", size: 50 }],
  });
  const user = userEvent.setup();
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  const opener = await screen.findByRole("button", { name: "Context: No library documents" });
  opener.focus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(button("Documents")).toHaveFocus());
  expect(button("Add Garden.pdf")).toBeVisible();
  await user.click(button("Add Garden.pdf"));
  await user.keyboard("{Escape}");
  expect(button("Context: 1 selected")).toHaveFocus();
  expect(mocks.associateLibraryDocument).not.toHaveBeenCalled();
  expect(mocks.createSession).not.toHaveBeenCalled();
  expect(mocks.updateSession).not.toHaveBeenCalled();
  expect(mocks.streamChat).not.toHaveBeenCalled();
  await user.click(button("Compare"));
  expect(screen.queryByRole("button", { name: /^Context:/ })).toBeNull();
  await user.click(button("Back to Text"));
  await user.click(button("Image"));
  expect(screen.queryByRole("button", { name: /^Context:/ })).toBeNull();
  await user.click(button("Text"));
  expect(button("Context: 1 selected")).toBeVisible();
});

it("uses the session selection rather than counting transient chips or treating missing evidence as all", async () => {
  mocks.libraryEnabled = true;
  const user = userEvent.setup();
  const sessions = [null, [], ["a", "b"], undefined].map((libraryDocumentIds, index) =>
    ({ ...makeChatSession(String(index)), libraryDocumentIds }));
  mocks.listSessions.mockResolvedValue(sessions);
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  const labels = ["All accessible", "No library documents", "2 selected", "Unknown"];
  for (const [i, label] of labels.entries()) {
    await user.click(await screen.findByRole("button", { name: `Session ${i}` }));
    await waitFor(() => expect(button(`Context: ${label}`)).toBeEnabled());
  }
  expect(mocks.associateLibraryDocument).not.toHaveBeenCalled();
});

it("keeps an unavailable saved image choice until explicit selection and shows the public schedule", async () => {
  const user = userEvent.setup();
  const retirementNotice = "Azure lists retirement on 20 Jan 2027 for version 1. No replacement listed.";
  mocks.getImageOptions.mockResolvedValue({ ...images, models: [{ ...images.models[0], retirementNotice }] });
  mocks.listSessions.mockResolvedValue([{
    ...makeChatSession("A"), imagePreferences: { models: ["old-paint"], size: "square", quality: "standard" },
  }]);
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.click(button("Image"));
  await user.type(screen.getByLabelText("Image prompt"), "A tree");
  expect(screen.getByLabelText("Image model")).toHaveDisplayValue("old-paint (unavailable)");
  expect(button("Generate")).toBeDisabled();
  await user.click(button("Find a model"));
  const finder = within(screen.getByRole("dialog", { name: "Find a model" }));
  const choice = finder.getByRole("button", { name: /Paint/ });
  expect(choice).toHaveTextContent(retirementNotice);
  expect(finder.getByRole("link", { name: /retirement schedule/i })).toHaveAttribute(
    "href", "https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirement-schedule#foundry-models-sold-by-azure",
  );
  await user.click(choice);
  expect(screen.getByText(retirementNotice)).toBeVisible();
  expect(screen.getByRole("link", { name: /retirement schedule/i })).toBeVisible();
  expect(screen.getByLabelText("Image prompt")).toHaveValue("A tree");
  expect(button("Generate")).toBeEnabled();
  expect(mocks.generateSessionImage).not.toHaveBeenCalled();
  expect(mocks.updateSession).not.toHaveBeenCalled();
});

it.each([["ink"], ["paint", "ink"]])("starts saved image setup without substituting a model (%s)", async (...selected) => {
  const user = userEvent.setup();
  const imagePreferences = { models: selected, size: "wide", quality: "standard" };
  mocks.getImageOptions.mockResolvedValue({
    ...images, models: [...images.models, { ...images.models[0], id: "ink", displayName: "Ink" }],
  });
  mocks.listSessions.mockResolvedValue([{ ...makeChatSession("A"), imagePreferences }]);
  mocks.getInspector.mockResolvedValue({ ...makeInspectorSnapshot("A"), imagePreferences });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.click(button("Image"));
  await user.selectOptions(screen.getByLabelText("Image model"), "paint");
  await user.type(screen.getByLabelText("Image prompt"), "A lake");
  await user.click(button("Text"));
  await user.type(text(), "A tree");
  const opener = screen.queryByRole("button", { name: "Open conversation inspector" });
  if (opener) await user.click(opener);
  const tools = button("Agent & tools");
  if (tools.getAttribute("aria-expanded") !== "true") await user.click(tools);
  if (selected.length === 1) {
    await user.click(await screen.findByRole("button", { name: "Start image in chat" }));
    expect(screen.getByLabelText("Image model")).toHaveValue("ink");
    expect(screen.getByLabelText("Size")).toHaveValue("wide");
    expect(screen.getByLabelText("Image prompt")).toHaveValue("A lake");
  } else {
    await user.click(await screen.findByRole("button", { name: "Start comparison in chat" }));
    expect(text()).toHaveValue("/generate_image A tree");
  }
  expect(mocks.streamChat).not.toHaveBeenCalled();
  expect(mocks.generateSessionImage).not.toHaveBeenCalled();
});

it("finds runnable models, switches tasks without side effects and retains exact drafts through activation", async () => {
  const user = userEvent.setup();
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Find a model" }));
  const search = screen.getByRole("searchbox");
  expect(screen.queryByRole("button", { name: /Disabled/ })).toBeNull();
  expect(screen.getByRole("button", { name: /Routing/ })).toHaveTextContent("routes a chat request");
  await user.type(search, "spruce v1 chat");
  await user.click(screen.getByRole("button", { name: /Spruce/ }));
  fireEvent.change(text(), { target: { value: "  exact draft\nnext line " } });
  await user.click(button("Find a model"));
  await user.selectOptions(screen.getByLabelText("Filter by task"), "Image");
  await user.click(screen.getByRole("button", { name: /Paint/ }));
  await user.selectOptions(screen.getByLabelText("Size"), "wide");
  await user.type(screen.getByLabelText("Image prompt"), "A tree");
  await user.click(button("Text"));
  expect(text()).toHaveValue("  exact draft\nnext line ");
  await user.click(button("Image"));
  expect(screen.getByLabelText("Size")).toHaveValue("wide");
  for (const call of [mocks.createSession, mocks.updateSession, mocks.streamChat, mocks.generateSessionImage,
    mocks.compareModels, mocks.listDocuments, mocks.start]) expect(call).not.toHaveBeenCalled();
  let finish!: () => void;
  mocks.generateSessionImage.mockImplementation(({ intentId }) => new Promise((resolve) => {
    finish = () => resolve({ messages: generated(intentId) });
  }));
  await user.dblClick(button("Generate"));
  expect(mocks.createSession).toHaveBeenCalledTimes(1);
  expect(mocks.generateSessionImage).toHaveBeenCalledExactlyOnceWith({
    sessionId: "C", model: "paint", prompt: "A tree", size: "wide", quality: "standard", intentId: expect.any(String),
  });
  await act(async () => finish());
  expect(await screen.findByText("Saved picture")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Edit image/ })).toBeNull();
  await user.click(button("Text"));
  expect(screen.getByText(/Generated images are not sent/)).toBeVisible();
  expect(text()).toHaveValue("  exact draft\nnext line ");
  await user.click(button("Send"));
  expect(mocks.streamChat.mock.calls[0][0]).toMatchObject({ sessionId: "C", model: "spruce" });
});

it.each([true, false])("reconciles a lost response once using the exact image intent (match=%s)", async (match) => {
  const user = userEvent.setup();
  mocks.generateSessionImage.mockImplementation(async ({ intentId }) => {
    mocks.listMessages.mockResolvedValue(generated(match ? intentId : "unrelated"));
    throw new TypeError("Response lost");
  });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Image" }));
  await user.type(screen.getByLabelText("Image prompt"), "A tree");
  await user.click(button("Generate"));
  await screen.findByText("Saved picture");
  expect(mocks.listMessages).toHaveBeenCalledExactlyOnceWith("C");
  expect(button("Generate")).toBeDisabled();
  if (match) {
    await user.click(button("Acknowledge result"));
    expect(screen.getByLabelText("Image prompt")).toHaveValue("");
  } else {
    expect(screen.getByText(/Outcome unknown/)).toHaveTextContent(/may still be charged/);
    await user.click(button("Acknowledge unknown outcome"));
    expect(screen.getByLabelText("Image prompt")).toHaveValue("");
    await user.type(screen.getByLabelText("Image prompt"), "A different image");
    expect(button("Generate")).toBeEnabled();
  }
  expect(mocks.generateSessionImage).toHaveBeenCalledTimes(1);
});

it("retains tied rows during partial updates and compares the full API timestamp across offsets", () => {
  const question = { ...row("2", "user", "Question"), createdAt: "2026-01-01T10:00:00.1231Z" };
  const answer = { ...row("1", "assistant", "Answer"), createdAt: "2026-01-01T04:00:00.123100-06:00" };
  const pair = [question, answer];
  expect(reconcileMessages([question], [answer])).toEqual(pair);
  expect(reconcileMessages(pair, [{ ...answer, status: "streaming" }])).toEqual(pair);
  expect(reconcileMessages(pair, [question])).toEqual(pair);
  expect(reconcileMessages([answer, question], pair)).toEqual(pair);
  const last = { ...answer, id: "3", createdAt: "2026-01-01T10:00:00.12310Z" };
  expect(reconcileMessages([question, last], [answer, last])).toEqual([...pair, last]);
  expect(reconcileMessages([...pair, last], [answer, answer], new Set(["3"]))).toEqual(pair);
  const earlier = { ...question, createdAt: "2026-01-01T15:30:00.123099+05:30" };
  expect(reconcileMessages([answer], [earlier])).toEqual([earlier, answer]);
  const first = { ...question, createdAt: "2026-01-01T10:00:00.123Z" };
  expect(reconcileMessages([], [answer, first])).toEqual([first, answer]);
});

it.each(["10:00:00.123100Z", "10:00:00.123990Z", "04:00:00.1231-06:00"])(
  "keeps API order for voice and submits the reviewed comparison once (reply at %s)", async (replyTime) => {
    const user = userEvent.setup();
    mocks.listMessages.mockResolvedValue([
      { ...row("5", "user", "Earlier question"), createdAt: "2026-01-01T10:00:00.123100Z" },
      { ...row("4", "assistant", "Earlier answer"), createdAt: `2026-01-01T${replyTime}` },
    ]);
    mocks.compareModels.mockImplementation(async ({ intentId }) => ({ comparisonId: intentId, messages: comparison(intentId) }));
    render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
    await user.click(await screen.findByRole("button", { name: "Session A" }));
    await user.type(text(), "Test prompt");
    await user.click(button("Compare"));
    expect(history()).toEqual([
      { role: "user", text: "Earlier question" },
      { role: "assistant", text: "Earlier answer" },
    ]);
    expect(screen.getByText(/Checkpoint: 4/)).toBeVisible();
    await user.dblClick(button("Run 2"));
    expect(mocks.compareModels).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ checkpointMessageId: "4" }));
    expect(mocks.streamChat).not.toHaveBeenCalled();
  },
);

it("blocks both submissions while either reviewed limit is invalid and sends only the corrected pair", async () => {
  const user = userEvent.setup();
  mocks.compareModels.mockImplementation(async ({ intentId }) => ({ comparisonId: intentId, messages: comparison(intentId) }));
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.type(text(), "Test prompt");
  await user.click(button("Compare"));
  for (const summary of screen.getAllByText(/^Settings ·/)) await user.click(summary);
  const [a, b] = screen.getAllByRole("spinbutton");
  expect(a).toHaveAttribute("min", "16");
  for (const value of ["", "15", "16.5", "4097"]) {
    fireEvent.change(a, { target: { value } });
    expect(a).toBeInvalid();
    expect(screen.getByText(/Candidate A: set Max tokens/)).toBeVisible();
    expect(button("Run 2")).toBeDisabled();
  }
  fireEvent.change(a, { target: { value: "256" } });
  fireEvent.change(b, { target: { value: "801" } });
  expect(screen.getByText(/Candidate B: set Max tokens/)).toBeVisible();
  await user.click(button("Run 2"));
  expect(mocks.compareModels).not.toHaveBeenCalled();
  fireEvent.change(b, { target: { value: "8" } });
  await user.click(button("Run 2"));
  expect(mocks.compareModels).toHaveBeenCalledTimes(1);
  expect(mocks.compareModels.mock.calls[0][0]).toMatchObject({
    candidates: [{ params: { max_tokens: 256 } }, { params: { max_tokens: 8 } }],
  });
});

it("does not offer comparisons on an older server without reviewed limits", async () => {
  mocks.getCompareOptions.mockResolvedValue({ ...options, models: options.models.map(({ id }) => ({ id })) });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await screen.findByText(/Compare needs two available/);
  expect(button("Compare")).toBeDisabled();
  expect(mocks.compareModels).not.toHaveBeenCalled();
});

it("reviews the selected endpoint, isolates results until selection and updates voice and checkpoint together", async () => {
  const user = userEvent.setup();
  mocks.listMessages.mockResolvedValue([row("0", "assistant", "Earlier answer")]);
  mocks.compareModels.mockImplementation(async ({ intentId }) => ({ comparisonId: intentId, messages: comparison(intentId) }));
  mocks.selectComparison.mockImplementation(async (_, id) => ({ messages: comparison(id, true) }));
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.type(text(), "Test prompt");
  await user.click(button("Compare"));
  expect(screen.getByText(/Checkpoint: 0/)).toBeVisible();
  expect(screen.getByText(/Review comparison/)).toHaveFocus();
  expect(screen.getByText(/Documents, library, memory, tools: not included/)).toBeVisible();
  expect(screen.getAllByText(/\$1 in \/ Unknown out/)).toHaveLength(2);
  await user.selectOptions(screen.getAllByLabelText("Version, endpoint and processing scope")[0], "1");
  expect(mocks.compareModels).not.toHaveBeenCalled();
  expect(mocks.updateSession).not.toHaveBeenCalled();
  await user.click(button("Run 2"));
  const request = mocks.compareModels.mock.calls[0][0];
  expect(request).toMatchObject({ sessionId: "A", content: "Test prompt", checkpointMessageId: "0",
    reviewedSystemPrompt: null, candidates: [
      { model: "larch", region: "two", dataZone: "us", params: { max_tokens: 1024 },
        reviewed: { deploymentName: "Larch-two", modelVersion: "v0", residency: "global", priceVersion: "v1",
          priceInputPer1M: 1, priceOutputPer1M: null } },
      { model: "spruce", params: { max_tokens: 800 } },
    ] });
  const results = within(await screen.findByRole("region", { name: "Model comparison" }));
  expect(results.getAllByRole("heading").map((h) => h.textContent)).toEqual(["A", "B"]);
  expect(results.getByText("Failed result")).toBeVisible();
  expect(results.queryByText("Continue with B")).toBeNull();
  expect(history()).toEqual([{ role: "assistant", text: "Earlier answer" }]);
  await user.click(button("Compare"));
  expect(screen.getByText(/Checkpoint: 0/)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(button("Compare")).toHaveFocus();
  await user.click(button("Continue with A"));
  expect(mocks.selectComparison).toHaveBeenCalledExactlyOnceWith("A", request.intentId, "A");
  expect(history()).toEqual([{ role: "assistant", text: "Earlier answer" },
    { role: "user", text: "Test prompt" }, { role: "assistant", text: "Successful result" }]);
  await user.click(button("Compare"));
  expect(screen.getByText(/Checkpoint: 3/)).toBeVisible();
  expect(mocks.compareModels).toHaveBeenCalledTimes(1);
  expect(mocks.streamChat).not.toHaveBeenCalled();
});

const videoProfiles = [
  "MiniMax H3 Max", "MiniMax H3 Max Turbo", "LTX 2.5 Fast", "LTX 2.5 Pro", "Kling v3 Pro (US Data Zone)",
].map((fullName, index) => ({
  id: `fixture-${index}`, fullName, family: `family-${index}`, status: "not_issued", submissionAllowed: false,
  dataBoundary: index === 4 ? "US Data Zone" : "Global Standard",
  settings: { durationSeconds: 6, aspectRatio: "16:9", resolution: "720p", audio: false },
  estimate: index === 3
    ? { known: true, usd: 0.4321, validFrom: "2026-01-01T00:00:00Z", validUntil: "2099-01-01T00:00:00Z" }
    : { known: false, usd: null, validFrom: null, validUntil: null },
}));
const videoCapability = {
  mode: "off", submitAvailable: false, callerMaySubmit: false, readAvailable: false, reason: "off",
  consentVersion: "test-1", providerNotice: "Fal processes this prompt outside Microsoft under its own terms.",
  maxPromptLength: 1000, minPollSeconds: 5, maxWaitSeconds: 600, profiles: videoProfiles,
};

it("opens a private video hash as a read-only owner view, not a new conversation or generation", async () => {
  const handle = "a1".repeat(16);
  const link = `/api/video-jobs/${handle}?poll=false`;
  window.history.replaceState(null, "", `/#/video/${handle}`);
  vi.mocked(apiFetch).mockImplementation(async (url) => url === link ? Response.json({
    handle, model: "fixture-0", fullName: "Private result", status: "succeeded", clipAvailable: true,
    expiresAt: new Date(Date.now() + 900_000).toISOString(),
    deadlineAt: new Date(Date.now() + 600_000).toISOString(), estimate: videoProfiles[0].estimate,
  }) : new Response(null, { status: 404 }));
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  expect(await screen.findByRole("heading", { name: "Private video" })).toBeVisible();
  expect(await screen.findByText("Private result")).toBeVisible();
  expect(button("Load private clip")).toBeEnabled();
  expect(vi.mocked(apiFetch).mock.calls.filter(([url]) => String(url).includes(handle))
    .map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([[link, "GET"]]);
  expect(mocks.createSession).not.toHaveBeenCalled();
});

it("lets people inspect all five pending video models in Create and Find without submitting or using chat", async () => {
  const user = userEvent.setup();
  vi.mocked(apiFetch).mockImplementation(async (path) =>
    path === "/api/video-jobs/capability" ? Response.json(videoCapability) : new Response(null, { status: 404 }));
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: /^Create video/ }));
  expect(screen.getByLabelText("Video model")).toBeVisible();
  expect(screen.getByText(/Requested estimate: Unknown/)).toBeVisible();
  for (const profile of videoProfiles) {
    expect(screen.getByRole("option", { name: `${profile.fullName} · Pending` })).toHaveValue(profile.id);
  }
  await user.click(button("Find a model"));
  await user.selectOptions(screen.getByLabelText("Filter by task"), "Video");
  const finder = within(screen.getByRole("dialog", { name: "Find a model" }));
  expect(finder.getAllByRole("button", { name: /Pending/ })).toHaveLength(5);
  await user.click(finder.getByRole("button", { name: /LTX 2.5 Pro/ }));
  expect(screen.getByLabelText("Video model")).toHaveValue("fixture-3");
  expect(screen.getByText(/Requested estimate: \$0.4321/)).toBeVisible();
  expect(button("Generate video")).toBeDisabled();
  expect(vi.mocked(apiFetch).mock.calls.filter(([path]) => String(path).startsWith("/api/video-jobs"))
    .map(([path]) => path)).toEqual(["/api/video-jobs/capability"]);
  expect(mocks.streamChat).not.toHaveBeenCalled();
  expect(mocks.createSession).not.toHaveBeenCalled();
});

it("renders private media independently of prose during SSE, after completion and on reload", async () => {
  const user = userEvent.setup();
  const attachments = [
    { id: "picture", kind: "image", mimeType: "image/png", prompt: "A tree" },
    { id: "draft", kind: "video_draft", mimeType: "application/json", videoDraft: {
      model: "fixture-3", fullName: videoProfiles[3].fullName, prompt: "A flying kite",
      settings: videoProfiles[3].settings, estimatedUsd: null, validFrom: null, validUntil: null,
    } },
  ];
  const saved = [row("1", "user", "Create"), { ...row("2", "assistant", "Finished."), attachments }];
  mocks.listMessages.mockResolvedValueOnce([]).mockResolvedValue(saved);
  const { streamChat } = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  mocks.streamChat.mockImplementation(streamChat);
  let wire!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(controller) { wire = controller; } });
  vi.mocked(apiFetch).mockImplementation(async (path) => path === "/api/chat"
    ? new Response(stream) : new Response(null, { status: 404 }));
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn(() => "blob:private");
    static revokeObjectURL = vi.fn();
  });
  mocks.fetchImageArtifact.mockResolvedValue(new Blob(["synthetic"], { type: "image/png" }));
  const app = render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.type(text(), "Create");
  await user.click(button("Send"));
  const frame = (obj: object) => wire.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(obj)}\n\n`));
  await act(async () => {
    frame({ metadata: { userMessageId: "1", assistantMessageId: "2" } });
    for (const mediaAttachment of attachments) frame({ mediaAttachment });
  });
  async function checkMedia() {
    expect(await screen.findByRole("img", { name: "A tree" })).toHaveAttribute("src", "blob:private");
    expect(await screen.findByRole("region", { name: "Video draft" })).toHaveTextContent("A flying kite");
    expect(mocks.fetchImageArtifact).toHaveBeenCalledWith("picture");
  }
  await checkMedia();
  expect(screen.queryByText("Finished.")).toBeNull();
  await act(async () => {
    frame({ choices: [{ delta: { content: "Finished." } }] });
    wire.enqueue(new TextEncoder().encode("data: [DONE]\n\n"));
    wire.close();
  });
  await screen.findByText("Finished.");
  await checkMedia();
  app.unmount();
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await screen.findByText("Finished.");
  await checkMedia();
});

it.each(["member", "pilot"])("reviews a saved %s video draft and sends only after fresh consent", async (mode) => {
  const user = userEvent.setup();
  const posts: unknown[] = [];
  const p = { ...videoProfiles[3], settings: { ...videoProfiles[3].settings, fps: 25 } };
  const settings = { ...p.settings, promptExpansion: null, resolution: "1080p" };
  const proposal = {
    model: p.id, fullName: p.fullName, prompt: "A kite", settings: p.settings,
    estimatedUsd: p.estimate.usd, validFrom: p.estimate.validFrom, validUntil: p.estimate.validUntil,
  };
  const choices = mode === "member" ? {
    controls: {}, options: [{ id: "default", settings: p.settings, estimate: p.estimate }],
  } : {
    controls: { audio: [false, true] },
    options: [{ id: "default", settings: p.settings }, { id: "hd", settings }].map((option) => ({
      ...option, estimate: p.estimate, rate: p.estimate, durations: { values: [6, 8] },
    })),
  };
  mocks.listMessages.mockResolvedValue([{ ...row("1", "assistant", "Please review"), attachments: [
    { id: "draft", kind: "video_draft", videoDraft: proposal },
  ] }]);
  vi.mocked(apiFetch).mockImplementation(async (path, init) => {
    if (path === "/api/video-jobs/capability") return Response.json({
      ...videoCapability, mode: "paid", submitAvailable: true, callerMaySubmit: true, readAvailable: true,
      profiles: [videoProfiles[0], { ...p, status: "available", submissionAllowed: true, ...choices }],
    });
    if (init?.method === "POST") {
      posts.push([path, JSON.parse(String(init.body))]);
      throw new Error("Synthetic lost response");
    }
    return Response.json({ jobs: [] });
  });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  const card = await screen.findByRole("region", { name: "Video draft" });
  expect(card).toHaveTextContent("A kite");
  expect(card).toHaveTextContent("6s · 720p · 25 fps · 16:9 · Audio off");
  expect(card).toHaveTextContent("$0.4321");
  const review = within(card).getByRole("button", { name: "Review in Video" });
  expect(Array.from(card.querySelectorAll("button, input, select, textarea"))).toEqual([review]);
  await user.click(review);
  expect(screen.getByLabelText("Video model")).toHaveValue(p.id);
  expect(screen.getByLabelText("Video prompt")).toHaveValue("A kite");
  const consent = screen.getByRole("checkbox", { name: /non-sensitive/i });
  expect(consent).not.toBeChecked();
  expect(button("Generate video")).toBeDisabled();
  if (mode === "member") {
    const composer = screen.getByRole("region", { name: "Create video" });
    expect(composer).toHaveTextContent("6s · 720p · 25 fps · 16:9 · Audio off");
    expect(Array.from(composer.querySelectorAll("input, select, textarea"))).toEqual([
      screen.getByLabelText("Video model"), screen.getByLabelText("Video prompt"), consent,
    ]);
    expect(posts).toEqual([]);
    await user.click(consent);
    await user.click(button("Generate video"));
    await screen.findByText(/outcome unknown/i);
    expect(posts).toEqual([["/api/video-jobs", {
      model: p.id, prompt: "A kite",
      consent: { version: "test-1", nonSensitiveText: true, externalProcessing: true },
    }]]);
    return;
  }
  expect(screen.getByLabelText("Duration (seconds)")).toHaveValue("6");
  expect(screen.getByLabelText("Resolution")).toHaveValue("720p");
  expect(screen.getByLabelText("Audio")).toHaveValue("false");
  await user.click(consent);
  await user.type(screen.getByLabelText("Video prompt"), " flying");
  expect(consent).not.toBeChecked();
  await user.selectOptions(screen.getByLabelText("Resolution"), "1080p");
  await user.selectOptions(screen.getByLabelText("Duration (seconds)"), "8");
  await user.selectOptions(screen.getByLabelText("Audio"), "true");
  expect(posts).toEqual([]);
  await user.click(consent);
  await user.dblClick(button("Generate video"));
  await screen.findByText(/outcome unknown/i);
  expect(posts).toEqual([["/api/video-jobs", {
    model: p.id, prompt: "A kite flying", optionId: "hd", durationSeconds: 8, audio: true,
    consent: { version: "test-1", nonSensitiveText: true, externalProcessing: true },
  }]]);
});

it("requires fresh text-only video consent, sends once, and never replays an uncertain submission", async () => {
  const user = userEvent.setup();
  const posts: unknown[] = [];
  vi.mocked(apiFetch).mockImplementation(async (path, init) => {
    if (path === "/api/video-jobs/capability") return Response.json({
      ...videoCapability, mode: "paid", submitAvailable: true, callerMaySubmit: true, readAvailable: true,
      reason: "available", profiles: videoProfiles.map((p) => ({
        ...p, status: "available", submissionAllowed: true, dataBoundary: "Global Standard",
        estimate: { known: true, usd: 0.1234, validFrom: "2026-01-01T00:00:00Z", validUntil: "2099-01-01T00:00:00Z" },
      })),
    });
    if (init?.method === "POST") {
      posts.push(JSON.parse(String(init.body)));
      throw new Error("Synthetic lost response");
    }
    return Response.json({ jobs: [] });
  });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await screen.findByRole("button", { name: "Video" });
  await user.type(text(), "Private chat draft");
  await user.click(button("Video"));
  await user.selectOptions(screen.getByLabelText("Video model"), "fixture-1");
  const prompt = screen.getByLabelText("Video prompt");
  expect(prompt).toHaveValue("");
  expect(screen.getByText(/outside Microsoft under its own terms/)).toBeVisible();
  expect(screen.getByText(/Requested estimate: \$0.1234/)).toBeVisible();
  await user.type(prompt, "https://example.invalid");
  expect(button("Generate video")).toBeDisabled();
  await user.clear(prompt);
  await user.type(prompt, "A kite");
  const consent = () => screen.getByRole("checkbox", { name: /non-sensitive/i });
  expect(button("Generate video")).toBeDisabled();
  await user.click(consent());
  await user.type(prompt, " flying");
  expect(consent()).not.toBeChecked();
  await user.click(consent());
  await user.selectOptions(screen.getByLabelText("Video model"), "fixture-3");
  expect(consent()).not.toBeChecked();
  await user.click(consent());
  await user.dblClick(button("Generate video"));
  await screen.findByText(/outcome unknown/i);
  expect(posts).toEqual([{ model: "fixture-3", prompt: "A kite flying",
    consent: { version: "test-1", nonSensitiveText: true, externalProcessing: true } }]);
  expect(button("Generate video")).toBeDisabled();
  await user.click(button("Text"));
  expect(text()).toHaveValue("Private chat draft");
  expect(mocks.streamChat).not.toHaveBeenCalled();
  expect(mocks.generateSessionImage).not.toHaveBeenCalled();
});

it.each([true, false])("keeps the old server and pilot paths usable (pilot=%s)", async (pilot) => {
  mocks.libraryEnabled = pilot;
  mocks.getImageOptions.mockResolvedValue({ ...images, directGeneration: undefined });
  mocks.getCompareOptions.mockRejectedValue(new ApiError(404, "Not Found"));
  render(<ChatApp chatPilotCompatibilityEnabled={pilot} />, { wrapper: MemoryPreferenceProvider });
  await screen.findByRole("button", { name: "Session A" });
  await waitFor(() => expect(text()).toBeEnabled());
  expect(screen.queryByRole("button", { name: "Image" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Video" })).toBeNull();
  expect(screen.queryByRole("button", { name: /^Context:/ })).toBeNull();
  if (pilot) {
    expect(vi.mocked(apiFetch).mock.calls.some(([path]) => String(path).startsWith("/api/video-jobs"))).toBe(false);
    expect(mocks.getCompareOptions).not.toHaveBeenCalled();
    expect(screen.queryByText("Compare")).toBeNull();
  } else {
    expect(button("Compare")).toBeDisabled();
    expect(screen.getByText(/Compare is unavailable/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Reload compare options" })).toBeNull();
    fireEvent.click(button("Create an image"));
    expect(text()).toHaveValue("/generate_image ");
  }
});

it.each([
  new ApiError(502, "API upstream unavailable"),
  new TypeError("Failed to fetch"),
])("reports a failed compare options load as retryable rather than unavailable (%s)", async (failure) => {
  const user = userEvent.setup();
  mocks.getCompareOptions.mockRejectedValue(failure);
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  expect(await screen.findByText("Compare options could not be loaded.")).toBeVisible();
  expect(screen.queryByText(/Compare is unavailable/)).toBeNull();
  expect(button("Compare")).toBeDisabled();
  const calls = mocks.getCompareOptions.mock.calls.length;
  mocks.getCompareOptions.mockResolvedValue(options);
  await user.click(button("Reload compare options"));
  await waitFor(() => expect(button("Compare")).toBeEnabled());
  expect(mocks.getCompareOptions).toHaveBeenCalledTimes(calls + 1);
  expect(screen.queryByText("Compare options could not be loaded.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Reload compare options" })).toBeNull();
});

it("requires fresh review after drift, and does not offer a pair when eligibility disappears", async () => {
  const user = userEvent.setup();
  mocks.compareModels.mockRejectedValue(new ApiError(409, "Changed", "conversation_changed"));
  mocks.getCompareOptions.mockResolvedValueOnce(options).mockResolvedValue({ ...options, models: options.models.slice(0, 1) });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.type(text(), "keep this draft");
  await user.click(button("Compare"));
  await user.click(button("Run 2"));
  expect(await screen.findByText(/reviewed settings changed/)).toBeVisible();
  expect(button("Compare")).toBeDisabled();
  expect(text()).toHaveValue("keep this draft");
  expect(mocks.compareModels).toHaveBeenCalledTimes(1);
});

it("keeps the prompt and both answers out of voice and checkpoint when the selection failed", async () => {
  const user = userEvent.setup();
  const group = comparison("example", true);
  group[1].status = "error";
  mocks.listMessages.mockResolvedValue([row("0", "user", "Earlier"), ...group]);
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.click(button("Compare"));
  expect(screen.getByText(/Checkpoint: 0/)).toBeVisible();
  expect(history()).toEqual([{ role: "user", text: "Earlier" }]);
  expect(screen.queryByText(/Only the prompt and A/)).toBeNull();
});

it("acknowledges a recovered compare without sending the submitted prompt again or losing an image draft", async () => {
  const user = userEvent.setup();
  mocks.compareModels.mockImplementation(async ({ intentId }) => {
    mocks.listMessages.mockResolvedValue(comparison(intentId));
    throw new ApiError(502, "Connection lost");
  });
  render(<ChatApp />, { wrapper: MemoryPreferenceProvider });
  await user.click(await screen.findByRole("button", { name: "Session A" }));
  await user.click(button("Image"));
  await user.type(screen.getByLabelText("Image prompt"), "Keep this");
  await user.click(button("Text"));
  await user.type(text(), "Test prompt");
  await user.click(button("Compare"));
  await user.click(button("Run 2"));
  await user.click(await screen.findByRole("button", { name: "Acknowledge result" }));
  expect(text()).toHaveValue("");
  expect(button("Compare")).toBeEnabled();
  await user.click(button("Image"));
  expect(screen.getByLabelText("Image prompt")).toHaveValue("Keep this");
  expect(mocks.compareModels).toHaveBeenCalledTimes(1);
  expect(mocks.streamChat).not.toHaveBeenCalled();
  expect(mocks.generateSessionImage).not.toHaveBeenCalled();
});
