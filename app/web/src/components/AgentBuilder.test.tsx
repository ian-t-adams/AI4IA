// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { AgentSummary, ModelEntry, UserAgent } from "@/lib/types";
import type { UserMcpServer } from "@/lib/customTools";
import { publicationHead, publicationModels } from "@/lib/publishingTestFixtures";
import { AgentBuilder } from "./AgentBuilder";

const mocks = vi.hoisted(() => ({
  getToolCatalog: vi.fn(),
  listMyAgents: vi.fn(),
  listMcpServers: vi.fn(),
  listOfficialMcpServers: vi.fn(),
  deleteAgent: vi.fn(),
  createAgent: vi.fn(),
  updateAgent: vi.fn(),
  getPublicationCapabilities: vi.fn(),
  getOwnerPublication: vi.fn(),
  submitPublication: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ApiError: actual.ApiError,
    apiErrorDetail: actual.apiErrorDetail,
    getToolCatalog: mocks.getToolCatalog,
    listMyAgents: mocks.listMyAgents,
    listMcpServers: mocks.listMcpServers,
    listOfficialMcpServers: mocks.listOfficialMcpServers,
    deleteAgent: mocks.deleteAgent,
    createAgent: mocks.createAgent,
    updateAgent: mocks.updateAgent,
  };
});

vi.mock("@/lib/publishing", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/publishing")>(),
  getPublicationCapabilities: mocks.getPublicationCapabilities,
  getOwnerPublication: mocks.getOwnerPublication,
  submitPublication: mocks.submitPublication,
}));

const AGENTS: AgentSummary[] = [
  { name: "helper", displayName: "Helper", description: "Helps with quick tasks.", enabled: true },
  {
    name: "research",
    displayName: "Research Assistant",
    description: "Searches and cites sources.",
    enabled: true,
  },
];

const MINE: UserAgent[] = [
  {
    id: "helper",
    userId: "u1",
    name: "helper",
    displayName: "Helper",
    description: "Helps with quick tasks.",
    revision: 7,
    incarnation: "a".repeat(32),
    systemPrompt: "Be helpful.",
    defaultModel: null,
    tools: [],
    links: [],
    enabled: true,
    createdAt: "2024-01-01T00:00:00Z",
    updatedAt: "2024-01-01T00:00:00Z",
  },
];

const MCP_SERVER: UserMcpServer = {
  id: "s1",
  userId: "u1",
  name: "weather",
  displayName: "Weather",
  description: "Forecasts",
  endpoint: "https://weather.example.com/mcp",
  host: "weather.example.com",
  transport: "streamable_http",
  authMode: "none",
  trusted: true,
  enabled: true,
  secretRef: null,
  discoveredTools: [
    { name: "forecast", description: "Get a weather forecast", inputSchema: {} },
  ],
  toolApprovals: {},
  createdAt: "2024-01-01T00:00:00Z",
  updatedAt: "2024-01-01T00:00:00Z",
  lastConnectedAt: "2024-01-01T00:00:00Z",
  lastError: null,
  consecutiveFailures: 0,
  quarantinedUntil: null,
  lastHealthCheck: "2024-01-01T00:00:00Z",
  lastHealthError: null,
};

beforeEach(() => {
  mocks.getToolCatalog.mockResolvedValue({ tools: [] });
  mocks.listMyAgents.mockResolvedValue(MINE);
  mocks.listMcpServers.mockResolvedValue([]);
  mocks.listOfficialMcpServers.mockResolvedValue([]);
  mocks.getPublicationCapabilities.mockResolvedValue({ enabled: false, actions: [], operatorReviewAvailable: false });
  mocks.getOwnerPublication.mockResolvedValue(null);
  mocks.submitPublication.mockResolvedValue({ ...publicationHead, userId: "u1" });
  mocks.createAgent.mockResolvedValue(MINE[0]);
  mocks.updateAgent.mockResolvedValue(MINE[0]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("AgentBuilder", () => {
  it("distinguishes an unavailable saved list from an empty one and retries", async () => {
    mocks.listMyAgents.mockRejectedValueOnce(new Error("List temporarily unavailable.")).mockResolvedValueOnce([]);
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    expect(await screen.findByText(/Your agents could not be loaded/)).toBeInTheDocument();
    expect(screen.queryByText(/Your saved agents will appear here/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByText(/Your agents could not be loaded/)).toBeNull());
    expect(screen.getByLabelText("Agent name")).toBeVisible();
    expect(screen.queryByRole("button", { name: "New agent" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it.each([true, false])("offers only eligible media tools to an agent (available=%s)", async (available) => {
    mocks.getToolCatalog.mockResolvedValue({ tools: ["generate_image", "draft_video"].map((name) =>
      ({ name, available, selectable: true })) });
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    await user.click(screen.getByText("Tools", { selector: "summary" }));
    for (const name of ["Image generation", "Video generation"]) {
      if (available) await user.click(await screen.findByRole("checkbox", { name }));
      else expect(screen.queryByRole("checkbox", { name })).toBeNull();
    }
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(mocks.updateAgent).toHaveBeenCalledWith("helper", expect.objectContaining({
      tools: available ? ["generate_image", "draft_video"] : [],
    }));
  });

  it("starts with just task and name, using session defaults and no extra tools", async () => {
    mocks.listMyAgents.mockResolvedValue([]);
    mocks.createAgent.mockImplementation(async (body) => ({ ...MINE[0], ...body }));
    const user = userEvent.setup();
    render(<AgentBuilder agents={[]} models={[]} onChanged={async () => {}} />);
    await waitFor(() => expect(screen.queryByText("Loading your agents...")).toBeNull());
    expect(screen.queryByText("Your agents")).toBeNull();
    const task = screen.getByLabelText("What should this agent do?");
    const name = screen.getByLabelText("Agent name");
    expect(task).toBeVisible();
    expect(name).toBeVisible();
    expect(screen.getByLabelText("Preferred model")).not.toBeVisible();
    expect(screen.getByLabelText("Description")).not.toBeVisible();
    await user.type(task, "Help turn notes into next steps.");
    await user.type(name, "Notes helper");
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    await waitFor(() => expect(mocks.createAgent).toHaveBeenCalledWith({
      name: "notes-helper", displayName: "Notes helper", description: "",
      systemPrompt: "Help turn notes into next steps.", defaultModel: null,
      tools: [], links: [], enabled: true,
    }));
  });

  it("can start over on the first draft without discarding it until confirmed", async () => {
    mocks.listMyAgents.mockResolvedValue([]);
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    const user = userEvent.setup();
    render(<AgentBuilder agents={[]} models={[]} onChanged={async () => {}} />);
    const task = screen.getByLabelText("What should this agent do?");
    await user.type(task, "Help with notes.");
    await user.click(screen.getByRole("button", { name: "Start over" }));
    expect(task).toHaveValue("Help with notes.");
    await user.click(screen.getByRole("button", { name: "Start over" }));
    expect(task).toHaveValue("");
    expect(task).toHaveFocus();
    expect(mocks.createAgent).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  it("offers only the saved enabled version to try, with unsaved edits blocked until saved", async () => {
    const user = userEvent.setup();
    const onTry = vi.fn();
    mocks.updateAgent.mockImplementation(async (name, body) => ({ ...MINE[0], ...body, name, revision: 8 }));
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} onTry={onTry} />);
    expect(screen.queryByRole("button", { name: "Try it in chat" })).toBeNull();
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    const tryIt = screen.getByRole("button", { name: "Try it in chat" });
    expect(tryIt).toBeEnabled();
    await user.click(tryIt);
    expect(onTry).toHaveBeenCalledExactlyOnceWith("helper");
    await user.type(screen.getByLabelText("What should this agent do?"), " More detail.");
    expect(tryIt).toBeDisabled();
    expect(screen.getByText("Save your changes before trying this version.")).toBeVisible();
    await user.click(tryIt);
    expect(onTry).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(tryIt).toBeEnabled());
    await user.click(tryIt);
    expect(onTry).toHaveBeenCalledTimes(2);
    expect(mocks.updateAgent).toHaveBeenCalledWith("helper", expect.objectContaining({ expectedRevision: 7 }));
  });

  it.each([
    { enabled: false, reason: null, explanation: "Enable and save this agent before trying it." },
    { enabled: true, reason: "Finish your live session first.", explanation: "Finish your live session first." },
  ])("explains why trying the saved agent is unavailable: $explanation", async ({ enabled, reason, explanation }) => {
    mocks.listMyAgents.mockResolvedValue([{ ...MINE[0], enabled }]);
    const onTry = vi.fn();
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} onTry={onTry} tryDisabledReason={reason} />);
    await user.click(await screen.findByRole("button", { name: /^Helper/ }));
    expect(screen.getByRole("button", { name: "Try it in chat" })).toBeDisabled();
    expect(screen.getByText(explanation)).toBeVisible();
    expect(onTry).not.toHaveBeenCalled();
  });

  it("keeps a failed save editable and blocks trying the stale version until recovery", async () => {
    mocks.updateAgent.mockRejectedValueOnce(new Error("Save unavailable. Try again.")).mockImplementationOnce(async (name, body) => ({ ...MINE[0], ...body, name }));
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} onTry={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    const task = screen.getByLabelText("What should this agent do?");
    await user.type(task, " More detail.");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Save unavailable. Try again.");
    expect(task).toHaveValue("Be helpful. More detail.");
    expect(screen.getByRole("button", { name: "Try it in chat" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Try it in chat" })).toBeEnabled());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["mine", "catalog"])("shows a %s refresh failure after creation without creating again on recovery", async (source) => {
    const user = userEvent.setup();
    const onChanged = vi.fn().mockResolvedValue(undefined);
    mocks.createAgent.mockImplementation(async (body) => ({ ...MINE[0], ...body, revision: 1 }));
    mocks.updateAgent.mockImplementation(async (name, body) => ({ ...MINE[0], ...body, name, revision: 2 }));
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={onChanged} onTry={vi.fn()} />);
    await screen.findByRole("button", { name: "Helper" });
    if (source === "mine") mocks.listMyAgents.mockRejectedValueOnce(new Error("Agent list unavailable."));
    else onChanged.mockRejectedValueOnce(new Error("Agent list unavailable."));
    await user.type(screen.getByLabelText("What should this agent do?"), "Summarize notes.");
    await user.type(screen.getByLabelText("Agent name"), "Notes helper");
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Agent list unavailable.");
    expect(screen.getByRole("button", { name: "Try it in chat" })).toBeDisabled();
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("Summarize notes.");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Try it in chat" })).toBeEnabled());
    expect(mocks.createAgent).toHaveBeenCalledTimes(1);
    expect(mocks.updateAgent).toHaveBeenCalledWith("notes-helper", expect.objectContaining({ expectedRevision: 1 }));
  });

  it("creates from name and instructions, then renames without changing its ID or tools", async () => {
    const user = userEvent.setup();
    mocks.createAgent.mockImplementation(async (body) => ({ ...MINE[0], ...body, id: body.name, revision: 1 }));
    mocks.updateAgent.mockImplementation(async (name, body) => ({ ...MINE[0], ...body, name, revision: 2 }));
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    expect(screen.getByLabelText("Name (@mention)")).not.toBeVisible();
    expect(screen.getByRole("checkbox", { name: "Calculator" })).not.toBeVisible();
    await user.type(screen.getByLabelText("Agent name"), "Helper");
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Instructions are required");
    expect(mocks.createAgent).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText("What should this agent do?"), "Summarize the user's notes.");
    await user.click(screen.getByText("Tools", { selector: "summary" }));
    await user.click(screen.getByRole("checkbox", { name: "Calculator" }));
    await user.click(screen.getByRole("button", { name: "Create agent" }));
    await screen.findByText(/Saved\. Use @helper-2/);
    expect(mocks.createAgent).toHaveBeenCalledWith(expect.objectContaining({
      name: "helper-2", displayName: "Helper", tools: ["calculator"], defaultModel: null,
    }));
    await user.clear(screen.getByLabelText("Agent name"));
    await user.type(screen.getByLabelText("Agent name"), "Note assistant");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocks.updateAgent).toHaveBeenCalledWith("helper-2", expect.objectContaining({
      displayName: "Note assistant", tools: ["calculator"], expectedRevision: 1,
    })));
  });

  it("lets owners remove retired tools while preserving valid selections until save", async () => {
    const legacyAgent = { ...MINE[0], tools: ["generate_video", "calculator"] };
    mocks.listMyAgents.mockResolvedValue([legacyAgent]);
    mocks.updateAgent.mockImplementation(async (name, body) => ({
      ...legacyAgent,
      ...body,
      name,
      revision: 8,
    }));
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);

    await user.click(await screen.findByRole("button", { name: "Helper" }));
    await user.click(screen.getByText("Tools", { selector: "summary" }));
    expect(screen.queryByRole("checkbox", { name: "Generate video" })).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Calculator" })).toBeChecked();
    expect(screen.getByText("generate_video", { selector: "code" })).toBeVisible();
    expect(screen.getByRole("checkbox", { name: "Save memory" })).not.toBeChecked();
    expect(mocks.updateAgent).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Remove unavailable tool generate_video" }));
    expect(mocks.updateAgent).not.toHaveBeenCalled();
    expect(legacyAgent.tools).toEqual(["generate_video", "calculator"]);
    expect(screen.getByRole("checkbox", { name: "Calculator" })).toBeChecked();
    expect(screen.queryByText("generate_video", { selector: "code" })).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: "Save memory" }));
    expect(screen.getByRole("checkbox", { name: "Calculator" })).toBeChecked();

    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() =>
      expect(mocks.updateAgent).toHaveBeenCalledWith(
        "helper",
        expect.objectContaining({ tools: ["calculator", "remember_memory"] }),
      ),
    );
  });

  it("retains new and existing drafts when switching is cancelled", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await user.type(screen.getByLabelText("What should this agent do?"), "Draft instructions");
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("Draft instructions");
    confirm.mockReturnValueOnce(true);
    await user.click(screen.getByRole("button", { name: "Helper" }));
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("Be helpful.");
    await user.type(screen.getByLabelText("What should this agent do?"), " Edited");
    await user.click(screen.getByRole("button", { name: "New agent" }));
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("Be helpful. Edited");
    expect(mocks.updateAgent).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  it("saves with the last server revision even when the follow-up list is older", async () => {
    mocks.updateAgent.mockResolvedValueOnce({ ...MINE[0], revision: 8 }).mockResolvedValueOnce({ ...MINE[0], revision: 9 });
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("button", { name: "Save changes" });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocks.updateAgent).toHaveBeenCalledTimes(2));
    expect(mocks.updateAgent.mock.calls.map(([, body]) => body.expectedRevision)).toEqual([7, 8]);
    expect(mocks.updateAgent.mock.calls[0][1]).not.toHaveProperty("userId");
    expect(mocks.updateAgent.mock.calls[0][1]).not.toHaveProperty("incarnation");
  });

  it("does not invent revision zero for a legacy private agent", async () => {
    mocks.listMyAgents.mockResolvedValue([{ ...MINE[0], revision: undefined }]);
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocks.updateAgent).toHaveBeenCalled());
    expect(mocks.updateAgent.mock.calls[0][1].expectedRevision).toBeUndefined();
  });

  it("publishes only after edits are saved and consent is renewed for the returned revision", async () => {
    mocks.getPublicationCapabilities.mockResolvedValue({ enabled: true, actions: ["submit"], operatorReviewAvailable: false });
    mocks.updateAgent.mockResolvedValue({ ...MINE[0], systemPrompt: "Be helpful. More detail.", revision: 8 });
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={publicationModels} onChanged={async () => {}} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    const fillPublication = async () => {
      await user.click(await screen.findByText("Submit a saved version for review"));
      await user.type(await screen.findByLabelText("Recipient emails"), "reader@example.com");
      await user.selectOptions(screen.getByLabelText("Publication models"), "fixture-text");
      await user.click(screen.getByLabelText("I consent to independent review of this submitted source"));
    };
    await fillPublication();
    expect(screen.getByRole("button", { name: "Submit for independent review" })).toBeEnabled();
    await user.type(screen.getByLabelText("What should this agent do?"), " More detail.");
    expect(screen.getByRole("button", { name: "Submit for independent review" })).toBeDisabled();
    expect(screen.getByText(/Unsaved edits\. Save changes first/)).toBeInTheDocument();
    expect(mocks.submitPublication).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByRole("button", { name: "Save changes" });
    expect(mocks.updateAgent.mock.calls[0][1].expectedRevision).toBe(7);
    await user.click(await screen.findByText("Submit a saved version for review"));
    expect(await screen.findByLabelText("I consent to independent review of this submitted source")).not.toBeChecked();
    await user.type(screen.getByLabelText("Recipient emails"), "reader@example.com");
    await user.selectOptions(screen.getByLabelText("Publication models"), "fixture-text");
    await user.click(screen.getByLabelText("I consent to independent review of this submitted source"));
    await user.click(screen.getByRole("button", { name: "Submit for independent review" }));
    await waitFor(() => expect(mocks.submitPublication).toHaveBeenCalledWith(
      "agent", "helper", expect.objectContaining({ expectedRevision: 8 }),
      { ownerId: MINE[0].userId, sourceIncarnation: MINE[0].incarnation, previousHead: null }, expect.any(AbortSignal),
    ));
  });

  it("requires irreversible confirmation before deleting an agent", async () => {
    const confirmSpy = vi
      .spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    mocks.deleteAgent.mockResolvedValue(undefined);
    const onChanged = vi.fn();
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={onChanged} />);
    const remove = await screen.findByRole("button", { name: "Delete helper" });

    await user.click(remove);
    expect(mocks.deleteAgent).not.toHaveBeenCalled();
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringMatching(/permanently delete agent "Helper".*can't be undone/i),
    );

    mocks.listMyAgents.mockResolvedValueOnce([]);
    await user.click(remove);
    await waitFor(() => expect(mocks.deleteAgent).toHaveBeenCalledWith("helper"));
    expect(onChanged).toHaveBeenCalled();
  });

  it.each(["mine", "catalog"])("clears the deleted editor even if the %s refresh fails", async (source) => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    const onChanged = vi.fn().mockResolvedValue(undefined);
    mocks.deleteAgent.mockResolvedValue(undefined);
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={onChanged} onTry={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    expect(screen.getByRole("button", { name: "Try it in chat" })).toBeEnabled();
    if (source === "mine") mocks.listMyAgents.mockRejectedValueOnce(new Error("List unavailable."));
    else onChanged.mockRejectedValueOnce(new Error("List unavailable."));
    await user.click(screen.getByRole("button", { name: "Delete helper" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Agent deleted, but refreshing .* failed: List unavailable/);
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("");
    expect(screen.getByLabelText("Agent name")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try it in chat" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Helper" })).toBeNull();
    expect(mocks.deleteAgent).toHaveBeenCalledExactlyOnceWith("helper");
    confirm.mockRestore();
  });

  it("keeps the saved editor when deletion itself fails", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    mocks.deleteAgent.mockRejectedValueOnce(new Error("Delete unavailable."));
    const user = userEvent.setup();
    const onChanged = vi.fn();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={onChanged} onTry={vi.fn()} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    await user.click(screen.getByRole("button", { name: "Delete helper" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Delete unavailable.");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    expect(screen.getByLabelText("What should this agent do?")).toHaveValue("Be helpful.");
    expect(onChanged).not.toHaveBeenCalled();
    confirm.mockRestore();
  });

  it("explains what a built-in tool does, when to use it, and its risk level", async () => {
    const user = userEvent.setup();
    render(<AgentBuilder agents={[]} models={[]} onChanged={async () => {}} />);

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const toolsGroup = await screen.findByRole("group", { name: /Tools \(max/i });
    const checkbox = within(toolsGroup).getByRole("checkbox", { name: "Calculator" });
    expect(checkbox).not.toBeChecked();
    // The row must not be a <label> wrapping the checkbox, help button, and
    // text together — nesting a HelpTooltip inside a <label> lets its own
    // "Help: …" text (or other row content) leak into the checkbox's
    // accessible name. htmlFor/id must scope the label to just the visible
    // text, with the tooltip kept as a sibling.
    expect(checkbox.closest("label")).toBeNull();
    expect(checkbox).toHaveAccessibleName("Calculator");
    const calculatorRow = checkbox.parentElement as HTMLElement;

    await user.click(within(calculatorRow).getByRole("button", { name: "Help: Calculator" }));
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent(/arithmetic/i);
    expect(tooltip).toHaveTextContent(/Safe:/);
    // Opening help must never attach the tool it explains.
    expect(checkbox).not.toBeChecked();
  });

  it("distinguishes the user's own agents from pre-created ones and surfaces descriptions on demand", async () => {
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await waitFor(() => expect(mocks.listMyAgents).toHaveBeenCalled());

    await user.click(screen.getByText("Delegation", { selector: "summary" }));
    const delegateGroup = await screen.findByRole("group", { name: /Delegate to/i });
    const helperCheckbox = within(delegateGroup).getByRole("checkbox", { name: "Helper" });
    // Regression test: the nested help button's aria-label must not leak
    // into this checkbox's accessible name either.
    expect(helperCheckbox.closest("label")).toBeNull();
    const helperRow = helperCheckbox.parentElement as HTMLElement;
    expect(within(helperRow).getByText("· yours")).toBeInTheDocument();

    const researchCheckbox = within(delegateGroup).getByRole("checkbox", {
      name: "Research Assistant",
    });
    const researchRow = researchCheckbox.parentElement as HTMLElement;
    expect(within(researchRow).getByText("· pre-created")).toBeInTheDocument();

    await user.click(
      within(researchRow).getByRole("button", { name: "Help: Research Assistant" }),
    );
    expect(screen.getByRole("tooltip")).toHaveTextContent("Searches and cites sources.");
  });

  it("gives an MCP tool row a clean accessible name and surfaces its approval posture as a sibling, not a nested label", async () => {
    const user = userEvent.setup();
    mocks.listMcpServers.mockResolvedValue([MCP_SERVER]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkbox = within(mcpGroup).getByRole("checkbox", { name: "forecast" });
    expect(checkbox.closest("label")).toBeNull();
    expect(checkbox).toHaveAccessibleName("forecast");
    const row = checkbox.parentElement as HTMLElement;
    // Discovery trust makes the tool attachable; invocation approval remains separate.
    expect(within(row).getByText("· attachable")).toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: "Help: forecast" }));
    expect(screen.getByRole("tooltip")).toHaveTextContent("Get a weather forecast");
    expect(checkbox).not.toBeChecked();
  });

  it("labels an always-withhold override as unavailable without implying invocation approval", async () => {
    const user = userEvent.setup();
    mocks.listMcpServers.mockResolvedValue([
      { ...MCP_SERVER, trusted: true, toolApprovals: { forecast: "always" } },
    ]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkbox = within(mcpGroup).getByRole("checkbox", { name: "forecast" });
    const row = checkbox.parentElement as HTMLElement;
    expect(within(row).getByText("· withheld")).toBeInTheDocument();
    expect(within(row).queryByText(/approval \(forced\)/i)).not.toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: "Help: forecast approval" }));
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent(/standing posture/i);
    expect(tooltip).toHaveTextContent(/even on a trusted server/i);
    expect(tooltip).toHaveTextContent(/invocation approval is a separate gate/i);
  });

  it("labels an untrusted discovery posture as withheld from the model", async () => {
    const user = userEvent.setup();
    mocks.listMcpServers.mockResolvedValue([{ ...MCP_SERVER, trusted: false }]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkbox = within(mcpGroup).getByRole("checkbox", { name: "forecast" });
    const row = checkbox.parentElement as HTMLElement;
    expect(within(row).getByText("· withheld")).toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: "Help: forecast approval" }));
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toHaveTextContent(/standing discovery posture/i);
    expect(tooltip).toHaveTextContent(/unless the server is trusted/i);
    expect(tooltip).toHaveTextContent(/invocation approval is a separate gate/i);
  });

  it("shows a trusted, never-overridden tool as unavailable (not auto) when its server is disabled", async () => {
    // Regression test: the status word/tooltip used to be derived only from
    // the tool's own approval override, so a disabled server's trusted,
    // never-overridden tool incorrectly showed "· auto" — actively
    // misleading, since it can't actually be called.
    const user = userEvent.setup();
    mocks.listMcpServers.mockResolvedValue([
      { ...MCP_SERVER, trusted: true, enabled: false, toolApprovals: { forecast: "never" } },
    ]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkbox = within(mcpGroup).getByRole("checkbox", { name: "forecast" });
    const row = checkbox.parentElement as HTMLElement;
    expect(within(row).getByText("· unavailable")).toBeInTheDocument();
    expect(within(row).queryByText("· attachable")).not.toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: "Help: forecast approval" }));
    expect(screen.getByRole("tooltip")).toHaveTextContent(/turned off/i);
  });

  it("shows a trusted tool as unavailable (not auto) when its server is quarantined", async () => {
    const user = userEvent.setup();
    mocks.listMcpServers.mockResolvedValue([
      {
        ...MCP_SERVER,
        trusted: true,
        consecutiveFailures: 5,
        quarantinedUntil: new Date(Date.now() + 60_000).toISOString(),
      },
    ]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkbox = within(mcpGroup).getByRole("checkbox", { name: "forecast" });
    const row = checkbox.parentElement as HTMLElement;
    expect(within(row).getByText("· unavailable")).toBeInTheDocument();

    await user.click(within(row).getByRole("button", { name: "Help: forecast approval" }));
    expect(screen.getByRole("tooltip")).toHaveTextContent(/quarantined/i);
  });

  it("keeps MCP checkbox ids unique and whitespace-safe even when discovered tool names collide and contain spaces", async () => {
    const user = userEvent.setup();
    // Regression test: ids used to be built from the tool's namespaced name
    // (`ag-mcp-${namespacedName}`), so two tools sharing a name — or a name
    // containing whitespace — could collide or produce a broken id/label
    // association. Ids must now be index-based, independent of the name.
    mocks.listMcpServers.mockResolvedValue([
      {
        ...MCP_SERVER,
        discoveredTools: [
          { name: "foo bar", description: "First", inputSchema: {} },
          { name: "foo bar", description: "Second, same name", inputSchema: {} },
        ],
      },
    ]);
    render(
      <AgentBuilder agents={[]} models={[]} customToolsEnabled onChanged={async () => {}} />,
    );

    await user.click(screen.getByText("Tools", { selector: "summary" }));
    const mcpGroup = await screen.findByRole("group", { name: /MCP tools/i });
    const checkboxes = within(mcpGroup).getAllByRole("checkbox", { name: "foo bar" });
    expect(checkboxes).toHaveLength(2);
    const ids = checkboxes.map((c) => c.id);
    expect(new Set(ids).size).toBe(2);
    for (const id of ids) {
      expect(id).not.toMatch(/\s/);
    }
    for (const checkbox of checkboxes) {
      expect(checkbox).toHaveAccessibleName("foo bar");
    }
  });

  it("groups the preferred-model picker by category and explains the selected one", async () => {
    const user = userEvent.setup();
    const models: ModelEntry[] = [
      {
        id: "gpt-fast",
        displayName: "GPT Fast",
        category: "chat-fast",
        format: "OpenAI",
        conversational: true,
        contextWindow: 128_000,
        maxOutputTokens: null,
        supportsSampling: true,
        reasoningEffortOptions: [],
        options: [],
      },
      {
        id: "deep-thinker",
        displayName: "Deep Thinker",
        category: "reasoning",
        format: "OpenAI",
        conversational: true,
        contextWindow: 200_000,
        maxOutputTokens: null,
        supportsSampling: true,
        reasoningEffortOptions: [],
        options: [],
      },
      {
        id: "dalle",
        displayName: "DALL-E",
        category: "image",
        format: "OpenAI",
        conversational: false,
        contextWindow: null,
        maxOutputTokens: null,
        supportsSampling: true,
        reasoningEffortOptions: [],
        options: [],
      },
    ];
    render(<AgentBuilder agents={[]} models={models} onChanged={async () => {}} />);

    await user.click(screen.getByText("Agent settings", { selector: "summary" }));
    const select = screen.getByRole("combobox", { name: "Preferred model" });
    // Grouped by category; capability (non-conversational) models excluded.
    expect(select.querySelector('optgroup[label="chat-fast"]')).not.toBeNull();
    expect(select.querySelector('optgroup[label="reasoning"]')).not.toBeNull();
    expect(screen.queryByRole("option", { name: /DALL-E/ })).toBeNull();

    // No category note until a real model is picked.
    expect(screen.queryByText(/Reasoning\./)).toBeNull();
    expect(select).not.toHaveAttribute("aria-describedby");

    await user.selectOptions(select, "deep-thinker");
    expect(screen.getByText(/Reasoning\./)).toBeInTheDocument();
    expect(screen.getByText(/multi-step logic/)).toBeInTheDocument();

    // The note must be programmatically associated with the select (not just
    // visually adjacent), and the id it points to must resolve to a real,
    // rendered element rather than a dangling IDREF.
    const describedBy = select.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    const note = document.getElementById(describedBy as string);
    expect(note).not.toBeNull();
    expect(note).toHaveTextContent(/Reasoning\./);
  });

  it("describes the preferred-model default as a fallback, not an override", async () => {
    const user = userEvent.setup();
    render(<AgentBuilder agents={[]} models={[]} onChanged={async () => {}} />);
    await user.click(screen.getByText("Agent settings", { selector: "summary" }));
    await user.click(screen.getByRole("button", { name: "Help: Preferred model" }));
    const tooltip = screen.getByRole("tooltip");
    // Backend precedence is body.model (chat header) > session.model >
    // agent.defaultModel -- so this setting must read as a fallback, never
    // as something that overrides an explicit header/session choice.
    expect(tooltip).toHaveTextContent(/fallback/i);
    expect(tooltip).toHaveTextContent(/take priority over this/i);
    expect(tooltip).not.toHaveTextContent(/overrides the model/i);
  });

  it("keeps unavailable saved model choices explicit instead of showing the session default", async () => {
    mocks.listMyAgents.mockResolvedValue([{ ...MINE[0], defaultModel: "retired-fixture" }]);
    const user = userEvent.setup();
    render(<AgentBuilder agents={AGENTS} models={[]} onChanged={async () => {}} />);
    await user.click(await screen.findByRole("button", { name: "Helper" }));
    expect(screen.getByText(/Preferred model: retired-fixture \(unavailable\)/)).toBeVisible();
    await user.click(screen.getByText("Agent settings", { selector: "summary" }));
    expect(screen.getByRole("combobox", { name: "Preferred model" })).toHaveValue("retired-fixture");
    expect(screen.getByRole("option", { name: "retired-fixture (unavailable)" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocks.updateAgent).toHaveBeenCalledWith(
      "helper", expect.objectContaining({ defaultModel: "retired-fixture", expectedRevision: 7 }),
    ));
  });
});
