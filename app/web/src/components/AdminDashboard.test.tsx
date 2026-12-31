// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AdminDashboard } from "./AdminDashboard";

// Keep the real pure helpers (errorLabel, groupUserAgents, statusLabel, …) and
// override only the network fetchers so we exercise the panels' real rendering.
// Note there is ONE usage fetcher: every rollup panel is served by the single
// consolidated /api/admin/usage/overview request (audit P1-15), not by seven
// concurrent per-panel scans of the same ledger window.
vi.mock("@/lib/admin", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/admin")>();
  return {
    ...actual,
    fetchWhoAmI: vi.fn(),
    fetchMyEntitlement: vi.fn(),
    fetchOverview: vi.fn(),
    fetchUsageSummary: vi.fn(),
    fetchOfficialMcpHealth: vi.fn(),
    fetchResources: vi.fn(),
    fetchWebSearchHealth: vi.fn(),
    fetchOperations: vi.fn(),
    fetchSecurityMetrics: vi.fn(),
  };
});

import {
  ADMIN_OPERATIONS,
  type AdminUsageOverviewReport,
  type OfficialMcpHealthReport,
  fetchMyEntitlement,
  fetchOverview,
  fetchUsageSummary,
  fetchOfficialMcpHealth,
  fetchResources,
  fetchWebSearchHealth,
  fetchOperations,
  fetchSecurityMetrics,
  fetchWhoAmI,
} from "@/lib/admin";

const adminReaders = [fetchOverview, fetchUsageSummary, fetchResources, fetchWebSearchHealth, fetchOperations, fetchSecurityMetrics, fetchOfficialMcpHealth];
const officialMcp: OfficialMcpHealthReport = {
  enabled: false, gatewayConfigured: false, generatedAt: "2024-06-30T00:00:00Z", servers: [],
};

const localStorageData = new Map<string, string>();
const localStorageMock = {
  getItem: vi.fn((key: string) => localStorageData.get(key) ?? null),
  setItem: vi.fn((key: string, value: string) => {
    localStorageData.set(key, value);
  }),
  removeItem: vi.fn((key: string) => {
    localStorageData.delete(key);
  }),
  clear: vi.fn(() => {
    localStorageData.clear();
  }),
};

const summary = {
  sinceDays: 30,
  fromTime: "2024-06-01T00:00:00Z",
  toTime: "2024-06-30T00:00:00Z",
  truncated: false,
  scannedRecords: 6,
  activeUsers: 2,
  totalRequests: 6,
  billableRequests: 4,
  unknownUsageRequests: 0,
  cancelledRequests: 1,
  erroredRequests: 2,
  errorRate: 0.33,
  totalPromptTokens: 30,
  totalCompletionTokens: 15,
  totalTokens: 45,
  totalCostMicroUsd: 1000,
  costUnknownRequests: 0,
  currency: "USD",
  distinctModels: 2,
  distinctAgents: 2,
};

// The one response that now backs every usage panel.
const overview: AdminUsageOverviewReport = {
  sinceDays: 30,
  fromTime: "2024-06-01T00:00:00Z",
  toTime: "2024-06-30T00:00:00Z",
  truncated: false,
  scannedRecords: 6,
  summary,
  byModel: [],
  byDay: [],
  totalUsers: 0,
  userLimit: 20,
  userOffset: 0,
  byUser: [],
  agents: [
    { agent: "research", requests: 3, erroredRequests: 2, cancelledRequests: 1, totalTokens: 10, costMicroUsd: 0, users: 2 },
    { agent: "coder", requests: 1, erroredRequests: 0, cancelledRequests: 0, totalTokens: 5, costMicroUsd: 0, users: 1 },
  ],
  userAgents: [
    { userId: "alice-0000-1111-2222-3333", agent: "research", requests: 2, totalTokens: 30, erroredRequests: 1 },
    { userId: "alice-0000-1111-2222-3333", agent: "coder", requests: 1, totalTokens: 5, erroredRequests: 0 },
  ],
  byRegion: [
    { key: "eastus", requests: 4, erroredRequests: 2, totalTokens: 30, costMicroUsd: 0, costKnown: true },
    { key: "westus", requests: 2, erroredRequests: 0, totalTokens: 15, costMicroUsd: 0, costKnown: true },
  ],
  byDataZone: [{ key: "us", requests: 6, erroredRequests: 2, totalTokens: 45, costMicroUsd: 0, costKnown: true }],
  byProvider: [{ key: "azure_openai", requests: 6, erroredRequests: 2, totalTokens: 45, costMicroUsd: 0, costKnown: true }],
  byDeployment: [{ key: "dep-a", requests: 6, erroredRequests: 2, totalTokens: 45, costMicroUsd: 0, costKnown: true }],
  byStatus: [
    { key: "complete", requests: 3, erroredRequests: 0, totalTokens: 45, costMicroUsd: 0, costKnown: true },
    { key: "error", requests: 2, erroredRequests: 2, totalTokens: 0, costMicroUsd: 0, costKnown: true },
    { key: "cancelled", requests: 1, erroredRequests: 0, totalTokens: 0, costMicroUsd: 0, costKnown: true },
  ],
  partialSections: [],
};

beforeEach(() => {
  Object.defineProperty(window, "localStorage", {
    value: localStorageMock,
    configurable: true,
  });
  window.localStorage.clear();
  vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "alice", isAdmin: true, adminOperations: [...ADMIN_OPERATIONS] });
  // Unreadable by default, so the line stays out of unrelated tests.
  vi.mocked(fetchMyEntitlement).mockRejectedValue(new Error("503: unavailable"));
  vi.mocked(fetchOverview).mockResolvedValue(overview);
  vi.mocked(fetchUsageSummary).mockResolvedValue(summary);
  vi.mocked(fetchOfficialMcpHealth).mockResolvedValue(officialMcp);
  vi.mocked(fetchResources).mockResolvedValue({ generatedAt: "", windowMinutes: 5, panels: [] });
  vi.mocked(fetchWebSearchHealth).mockResolvedValue({
    enabled: true,
    authMode: "managed_identity",
    startedAt: "2024-06-01T00:00:00Z",
    generatedAt: "2024-06-30T00:00:00Z",
    totalCalls: 5,
    successes: 0,
    failures: 5,
    lastSuccessAt: null,
    lastFailureAt: "2024-06-30T00:00:00Z",
    byCategory: [{ category: "auth", count: 5 }],
    recent: [{ category: "auth", detail: "401 not entitled", at: "2024-06-30T00:00:00Z" }],
  });
  vi.mocked(fetchOperations).mockResolvedValue({
    generatedAt: "2024-06-30T00:00:00Z",
    windowMinutes: 60,
    diagnosticsUrl: "https://portal.azure.com/#resource/test/logs",
    panels: [
      {
        key: "requests",
        displayName: "Requests and route latency",
        status: "ok",
        source: "Application Insights requests",
        generatedAt: "2024-06-30T00:00:00Z",
        sourceTimestamp: "2024-06-30T00:00:00Z",
        lagSeconds: 5,
        rows: [{ route: "POST /api/chat", requests: 4, p95Ms: 120 }],
      },
    ],
  });
  vi.mocked(fetchSecurityMetrics).mockResolvedValue({
    generatedAt: "2024-06-30T00:00:00Z",
    windowMinutes: 60,
    panels: [
      {
        key: "security",
        displayName: "Security and governance blocks",
        status: "partial",
        source: "Application Insights requests/traces",
        generatedAt: "2024-06-30T00:00:00Z",
        reason: "No matching telemetry in this window.",
        rows: [],
      },
    ],
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.localStorage.clear();
});

// Resolve the <section> panel that owns a given heading, so assertions can be
// scoped to one panel (the `· N errors` danger suffix and dimension bars repeat
// across panels, so unscoped text queries are ambiguous by design).
async function panelByHeading(name: string): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { name });
  const section = heading.closest("section");
  if (!section) throw new Error(`heading "${name}" is not inside a <section>`);
  return section as HTMLElement;
}

describe("AdminDashboard new analytics panels", () => {
  it.each([
    [{ userId: "alice-id", source: "admin", isUnlimited: true, disabled: false }, "Your usage limits: Unlimited (admin)"],
    [{ userId: "alice-id", source: "override", isUnlimited: false, disabled: false, requestsPerMinute: 10 },
      "Your usage limits: 10/min"],
  ])("shows the signed-in admin's own limits (%o)", async (limits, text) => {
    vi.mocked(fetchMyEntitlement).mockResolvedValue(limits);
    render(<AdminDashboard />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(fetchMyEntitlement).toHaveBeenCalledExactlyOnceWith(expect.any(AbortSignal));
  });

  it("shows what the signed-in admin's cost cap counts", async () => {
    const coverage = "Cost caps count only turns with a known price.";
    vi.mocked(fetchMyEntitlement).mockResolvedValue({ userId: "alice-id", source: "override",
      isUnlimited: false, disabled: false, costPerDayMicroUsd: 1_000_000, capCoverage: [coverage] });
    render(<AdminDashboard />);
    expect(await screen.findByText(coverage)).toBeVisible();
    expect(screen.getByText(/^Your usage limits: \$1\.00\/day \(priced turns\)/)).toBeInTheDocument();
  });

  it("hides the own-limits line when it can't be read, and never reads it for a refused caller", async () => {
    render(<AdminDashboard />);
    await screen.findByText("Active users");
    await waitFor(() => expect(fetchMyEntitlement).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/Your usage limits/)).toBeNull();
    cleanup();
    vi.mocked(fetchMyEntitlement).mockClear();
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "reviewer", isAdmin: true, adminOperations: [] });
    render(<AdminDashboard />);
    await screen.findByRole("heading", { name: "Admins only" });
    expect(fetchMyEntitlement).not.toHaveBeenCalled();
  });

  it.each([
    { operation: "admin.metrics.resources.read", heading: "Platform resources", reader: fetchResources },
    { operation: "admin.metrics.operations.read", heading: "Operations and latency", reader: fetchOperations },
    { operation: "admin.metrics.security.read", heading: "Security and governance blocks", reader: fetchSecurityMetrics },
    { operation: "admin.metrics.websearch.read", heading: "Web search health", reader: fetchWebSearchHealth },
    { operation: "admin.mcp.inspect", heading: "Official MCP discovery", reader: fetchOfficialMcpHealth },
  ])("requests and shows only the explicitly granted $operation family", async ({ operation, heading, reader }) => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "mapped-reader", isAdmin: true, adminOperations: [operation] });
    render(<AdminDashboard />);
    await panelByHeading(heading);
    await waitFor(() => expect(reader).toHaveBeenCalledTimes(1));
    for (const candidate of adminReaders) expect(candidate).toHaveBeenCalledTimes(candidate === reader ? 1 : 0);
    expect(screen.queryByText("Active users")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Top users" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Show real identities")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Window")).not.toBeInTheDocument();
  });

  it.each([
    { adminOperations: [] },
    { adminOperations: ["publication.review"] },
    { adminOperations: ["admin"] },
    { adminOperations: ["Admin.Usage.Read"] },
  ])(
    "does not let an admin badge or publication-review role grant dashboard endpoints ($adminOperations)", async ({ adminOperations }) => {
      vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "reviewer", isAdmin: true, adminOperations });
      render(<AdminDashboard />);
      await screen.findByRole("heading", { name: "Admins only" });
      for (const reader of adminReaders) expect(reader).not.toHaveBeenCalled();
    },
  );

  it.each(["admin.directory.read", "admin.entitlements.read", "admin.entitlements.write", "admin.mcp.refresh"])(
    "does not infer missing read prerequisites from %s", async (operation) => {
      vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "mapped", isAdmin: true, adminOperations: [operation] });
      render(<AdminDashboard />);
      expect(await screen.findByText("No dashboard read panels are available for your admin operations.")).toBeInTheDocument();
      for (const reader of adminReaders) expect(reader).not.toHaveBeenCalled();
    },
  );

  it.each([false, true])("uses exactly one usage scan with entitlement-read access=%s", async (entitlements) => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "usage-reader", isAdmin: true,
      adminOperations: ["admin.usage.read", ...(entitlements ? ["admin.entitlements.read"] : [])] });
    render(<AdminDashboard />);
    await screen.findByText("Active users");
    expect(fetchOverview).toHaveBeenCalledTimes(entitlements ? 1 : 0);
    expect(fetchUsageSummary).toHaveBeenCalledTimes(entitlements ? 0 : 1);
    expect(screen.queryByRole("heading", { name: "Top users" }) !== null).toBe(entitlements);
    expect(screen.queryByRole("heading", { name: "Top models by tokens and cost" }) !== null).toBe(entitlements);
    if (!entitlements) expect(screen.getByText(/Showing unenriched usage totals/)).toBeInTheDocument();
    for (const reader of [fetchResources, fetchOperations, fetchSecurityMetrics, fetchWebSearchHealth, fetchOfficialMcpHealth]) {
      expect(reader).not.toHaveBeenCalled();
    }
  });

  it.each([false, true])("honors a saved identity preference only with directory-read access=%s", async (directory) => {
    window.localStorage.setItem("ai4ia.admin.showRealIdentities", "true");
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "usage-reader", isAdmin: true,
      adminOperations: ["admin.usage.read", "admin.entitlements.read", ...(directory ? ["admin.directory.read"] : [])] });
    vi.mocked(fetchOverview).mockResolvedValue({ ...overview, byUser: [{
      userId: "opaque-user", requests: 1, erroredRequests: 0, promptTokens: 1, completionTokens: 1, totalTokens: 2,
      costMicroUsd: 0, costKnown: true, displayName: "Visible identity", email: "identity@example.com",
    }] });
    render(<AdminDashboard />);
    const users = await panelByHeading("Top users");
    expect(fetchOverview).toHaveBeenCalledWith(30, 20, 0, directory, expect.any(AbortSignal));
    expect(within(users).queryByText("Visible identity") !== null).toBe(directory);
    expect(within(users).queryByText("identity@example.com") !== null).toBe(directory);
    expect(screen.queryByRole("checkbox", { name: "Show real identities" }) !== null).toBe(directory);
    expect(window.localStorage.getItem("ai4ia.admin.showRealIdentities")).toBe("true");
  });

  it.each([false, true])("keeps entitlement management separate from entitlement-read access (%s)", async (write) => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "entitlement-reader", isAdmin: true,
      adminOperations: ["admin.usage.read", "admin.entitlements.read", ...(write ? ["admin.entitlements.write"] : [])] });
    vi.mocked(fetchOverview).mockResolvedValue({ ...overview, byUser: [{
      userId: "opaque-user", requests: 1, erroredRequests: 0, promptTokens: 1, completionTokens: 1, totalTokens: 2,
      costMicroUsd: 0, costKnown: true, entitlementKnown: true,
      entitlement: { userId: "opaque-user", source: "override", disabled: true, isUnlimited: false },
    }] });
    render(<AdminDashboard />);
    const users = await panelByHeading("Top users");
    expect(within(users).getByText("Disabled")).toHaveAttribute("title", write
      ? "Managed via PUT/DELETE /api/admin/entitlements/{userId}"
      : "Read-only entitlement. Changes require entitlement-write access.");
  });

  it("adds what a user's token or cost cap counts to the top-users limit tooltip", async () => {
    const coverage = "Token caps count only turns whose token usage was reported.";
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "entitlement-reader", isAdmin: true,
      adminOperations: ["admin.usage.read", "admin.entitlements.read"] });
    vi.mocked(fetchOverview).mockResolvedValue({ ...overview, byUser: [{
      userId: "opaque-user", requests: 1, erroredRequests: 0, promptTokens: 1, completionTokens: 1, totalTokens: 2,
      costMicroUsd: 0, costKnown: true, entitlementKnown: true,
      entitlement: { userId: "opaque-user", source: "override", disabled: false, isUnlimited: false,
        tokensPerDay: 5000, capCoverage: [coverage] },
    }] });
    render(<AdminDashboard />);
    const users = await panelByHeading("Top users");
    expect(within(users).getByText("5K tok/day")).toHaveAttribute("title",
      `Read-only entitlement. Changes require entitlement-write access.\n${coverage}`);
  });

  it.each([false, true])("requires a separate MCP refresh grant (%s) and never refreshes automatically", async (refresh) => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "mcp-reader", isAdmin: true,
      adminOperations: ["admin.mcp.inspect", ...(refresh ? ["admin.mcp.refresh"] : [])] });
    const user = userEvent.setup();
    render(<AdminDashboard />);
    await screen.findByText("Official MCP is disabled.");
    expect(fetchOfficialMcpHealth).toHaveBeenCalledExactlyOnceWith(false, expect.any(AbortSignal));
    expect(screen.queryByRole("button", { name: "Refresh MCP discovery cache" }) !== null).toBe(refresh);
    await user.click(screen.getByRole("button", { name: refresh ? "Refresh MCP discovery cache" : "Inspect official MCP" }));
    await waitFor(() => expect(fetchOfficialMcpHealth).toHaveBeenCalledTimes(2));
    expect(fetchOfficialMcpHealth).toHaveBeenLastCalledWith(refresh, expect.any(AbortSignal));
  });

  it("does not escalate an MCP inspection failure into a cache refresh", async () => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "mcp-operator", isAdmin: true,
      adminOperations: ["admin.mcp.inspect", "admin.mcp.refresh"] });
    vi.mocked(fetchOfficialMcpHealth).mockRejectedValueOnce(new Error("Discovery unavailable"));
    const user = userEvent.setup();
    render(<AdminDashboard />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Discovery unavailable");
    expect(fetchOfficialMcpHealth).toHaveBeenCalledExactlyOnceWith(false, expect.any(AbortSignal));
    await user.click(screen.getByRole("button", { name: "Retry MCP inspection" }));
    await screen.findByText("Official MCP is disabled.");
    expect(vi.mocked(fetchOfficialMcpHealth).mock.calls.map(([refresh]) => refresh)).toEqual([false, false]);
    await user.click(screen.getByRole("button", { name: "Refresh MCP discovery cache" }));
    await waitFor(() => expect(fetchOfficialMcpHealth).toHaveBeenLastCalledWith(true, expect.any(AbortSignal)));
  });

  it("disables duplicate cache refresh and discards its response after unmount", async () => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "mcp-operator", isAdmin: true,
      adminOperations: ["admin.mcp.inspect", "admin.mcp.refresh"] });
    let resolve!: (report: OfficialMcpHealthReport) => void;
    const pending = new Promise<OfficialMcpHealthReport>((done) => { resolve = done; });
    vi.mocked(fetchOfficialMcpHealth).mockImplementation((refresh) => refresh ? pending : Promise.resolve(officialMcp));
    const user = userEvent.setup();
    const view = render(<AdminDashboard />);
    await screen.findByText("Official MCP is disabled.");
    await user.dblClick(screen.getByRole("button", { name: "Refresh MCP discovery cache" }));
    expect(fetchOfficialMcpHealth).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Refresh MCP discovery cache" })).toBeDisabled();
    const signal = vi.mocked(fetchOfficialMcpHealth).mock.calls[1][1];
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => { resolve(officialMcp); await pending; });
    expect(fetchOfficialMcpHealth).toHaveBeenCalledTimes(2);
  });

  it("shows a retryable access error when whoami cannot be reached", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchWhoAmI)
      .mockRejectedValueOnce(new Error("internal gateway details"))
      .mockResolvedValueOnce({ subject: "alice", isAdmin: true, adminOperations: [...ADMIN_OPERATIONS] });

    render(<AdminDashboard />);

    expect(
      await screen.findByRole("heading", { name: "Unable to verify admin access" }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/internal gateway details/i)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Admins only" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByRole("heading", { name: "Usage dashboard" }),
    ).toBeInTheDocument();
    expect(fetchWhoAmI).toHaveBeenCalledTimes(2);
  });

  it("shows Admins only after a successful non-admin response", async () => {
    vi.mocked(fetchWhoAmI).mockResolvedValue({ subject: "alice", isAdmin: false });

    render(<AdminDashboard />);

    expect(
      await screen.findByRole("heading", { name: "Admins only" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Unable to verify admin access" }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
  it("renders real operations freshness and explicit no-data states", async () => {
    render(<AdminDashboard />);
    const operations = await panelByHeading("Operations and latency");
    expect(
      await within(operations).findByText("Requests and route latency"),
    ).toBeInTheDocument();
    expect(within(operations).getByText("120")).toBeInTheDocument();
    const security = await panelByHeading("Security and governance blocks");
    expect(
      within(security).getByText(/No matching telemetry/),
    ).toBeInTheDocument();
    expect(
      within(security).getByText(/not a zero value/),
    ).toBeInTheDocument();
  });

  it("renders a partial resource panel's successful metrics and marks the failed one unavailable, not blanking the whole panel", async () => {
    // Production gap: a resource panel where one metric's own Azure Monitor
    // query failed (status "partial") used to be indistinguishable from
    // "unavailable" in the UI -- the whole panel, including metrics that DID
    // resolve, was hidden behind a bare "Unavailable — {detail}" message.
    vi.mocked(fetchResources).mockResolvedValue({
      generatedAt: "2024-06-30T00:00:00Z",
      windowMinutes: 60,
      panels: [
        {
          key: "cosmos",
          displayName: "Cosmos DB",
          status: "partial",
          detail: "Unavailable: Total requests.",
          metrics: [
            { name: "TotalRequestUnits", label: "Request units", aggregation: "total", value: 123 },
            {
              name: "TotalRequests",
              label: "Total requests",
              aggregation: "count",
              value: null,
              error: "metric query failed (BadRequest)",
              errorCode: "BadRequest",
              errorMessage: "Aggregation is unsupported.",
            },
          ],
        },
      ],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Platform resources");

    // The panel is not blanked behind "Unavailable" -- the metric that did
    // resolve still renders its real value.
    const requestUnitsRow = (await within(panel).findByText("Request units")).closest("li");
    expect(requestUnitsRow).not.toBeNull();
    expect(requestUnitsRow).toHaveTextContent("123");

    // The failed metric is marked unavailable inline (never a bare "—"
    // indistinguishable from legitimate no-data yet), and its safe reason is
    // only in the tooltip, never rendered as visible body text.
    const unavailableLabel = within(panel).getByText("Unavailable (BadRequest)");
    expect(unavailableLabel).toHaveStyle({ color: "var(--danger)" });
    expect(unavailableLabel).toHaveAttribute(
      "title",
      "BadRequest: Aggregation is unsupported.",
    );

    // The panel-level partial note surfaces the safe, human-readable detail.
    expect(within(panel).getByText(/^Partial/)).toBeInTheDocument();
    expect(within(panel).getByText(/Unavailable: Total requests\./)).toBeInTheDocument();
  });

  it("still hides the metrics list for a wholly unavailable resource panel", async () => {
    vi.mocked(fetchResources).mockResolvedValue({
      generatedAt: "2024-06-30T00:00:00Z",
      windowMinutes: 60,
      panels: [
        {
          key: "search",
          displayName: "Azure AI Search",
          status: "unavailable",
          detail: "Resource id not configured.",
          metrics: [],
        },
      ],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Platform resources");
    expect(
      within(panel).getByText(/Unavailable — Resource id not configured\./),
    ).toBeInTheDocument();
    expect(within(panel).queryByText("Partial")).toBeNull();
  });

  it("surfaces rejected data sources instead of rendering silent empties", async () => {
    vi.mocked(fetchOperations).mockRejectedValueOnce(new Error("workspace denied"));
    render(<AdminDashboard />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Some admin data sources failed to load.",
    );
    expect(screen.getByText(/operations: workspace denied/)).toBeInTheDocument();
  });

  it("renders the agent error count in the danger colour", async () => {
    render(<AdminDashboard />);
    const agents = await panelByHeading("Agents in use");
    // research has 2 errors → danger-styled suffix; coder has 0 → no suffix.
    const errors = await within(agents).findByText(/2 errors/);
    expect(errors).toHaveStyle({ color: "var(--danger)" });
    // The zero-error agent must not get a (red) error suffix.
    expect(within(agents).queryByText(/0 errors/)).toBeNull();
  });

  it("renders the user×agent cross-tab grouped by user", async () => {
    render(<AdminDashboard />);
    const panel = await panelByHeading("Who uses which agents");
    // Both agents for alice render as rows…
    expect(await within(panel).findByText("research")).toBeInTheDocument();
    expect(within(panel).getByText("coder")).toBeInTheDocument();
    // …but the opaque id is printed once (grouped), elided via shortUserId.
    expect(within(panel).getAllByText("alice-00…3333")).toHaveLength(1);
  });

  it("defaults to de-identified mode and fetches hash-only rows", async () => {
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      scannedRecords: 1,
      totalUsers: 1,
      byUser: [
        {
          userId: "alice-0000-1111-2222-3333",
          requests: 1,
          erroredRequests: 0,
          promptTokens: 1,
          completionTokens: 1,
          totalTokens: 2,
          costMicroUsd: 0,
          costKnown: true,
          displayName: "Ada Lovelace",
          email: "ada@example.com",
        },
      ],
    });

    render(<AdminDashboard />);

    const panel = await panelByHeading("Top users");
    expect(await within(panel).findByText("alice-00…3333")).toBeInTheDocument();
    expect(within(panel).queryByText("Ada Lovelace")).toBeNull();
    expect(within(panel).queryByText("ada@example.com")).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Show real identities" })).not.toBeChecked();
    await waitFor(() =>
      expect(fetchOverview).toHaveBeenLastCalledWith(
        30,
        20,
        0,
        false,
        expect.any(AbortSignal),
      ),
    );
  });

  it("loads every usage panel with a single request, not a seven-way fan-out", async () => {
    // Audit P1-15: seven concurrent reports each scanned up to 50,000 full
    // ledger rows for the same window. One request now backs all of them.
    render(<AdminDashboard />);
    await panelByHeading("Top users");
    expect(fetchOverview).toHaveBeenCalledTimes(1);
  });

  it("names every affected usage panel when the one usage request fails", async () => {
    // Consolidating seven requests into one must not degrade into a single
    // opaque failure the operator cannot map back to the page.
    vi.mocked(fetchOverview).mockRejectedValueOnce(new Error("ledger unavailable"));
    render(<AdminDashboard />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Some admin data sources failed to load.");
    for (const panel of [
      "usage summary",
      "model usage",
      "daily usage",
      "users",
      "agents",
      "user agents",
      "distributions",
    ]) {
      expect(screen.getByText(`${panel}: ledger unavailable`)).toBeInTheDocument();
    }
    // Independent sources are unaffected and still render their real data.
    expect(await screen.findByText("Requests and route latency")).toBeInTheDocument();
  });

  it("reports a server-side partial rollup without blanking the sections that resolved", async () => {
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      agents: [],
      partialSections: ["agents"],
    });
    render(<AdminDashboard />);
    expect(await screen.findByText("agents: unavailable")).toBeInTheDocument();
    // The distributions rollup still resolved, so its panel is real data.
    const region = await panelByHeading("Requests by region");
    expect(within(region).getByText("eastus")).toBeInTheDocument();
  });

  it("refetches and persists when real identities are enabled", async () => {
    render(<AdminDashboard />);
    await panelByHeading("Top users");

    fireEvent.click(screen.getByRole("checkbox", { name: "Show real identities" }));

    await waitFor(() =>
      expect(fetchOverview).toHaveBeenLastCalledWith(
        30,
        20,
        0,
        true,
        expect.any(AbortSignal),
      ),
    );
    await waitFor(() =>
      expect(window.localStorage.getItem("ai4ia.admin.showRealIdentities")).toBe("true"),
    );
  });

  it("does not let a slow older window overwrite the latest request", async () => {
    let resolveOld!: (value: AdminUsageOverviewReport) => void;
    const oldRequest = new Promise<AdminUsageOverviewReport>((resolve) => {
      resolveOld = resolve;
    });

    vi.mocked(fetchOverview).mockImplementation((days) =>
      days === 30
        ? oldRequest
        : Promise.resolve({
            ...overview,
            sinceDays: days,
            summary: { ...summary, sinceDays: days, activeUsers: 7 },
          }),
    );
    render(<AdminDashboard />);
    await waitFor(() => expect(fetchOverview).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "7" } });
    const activeUsers = await screen.findByText("Active users");
    await waitFor(() =>
      expect(within(activeUsers.parentElement as HTMLElement).getByText("7")).toBeInTheDocument(),
    );
    await act(async () => {
      resolveOld({ ...overview, summary: { ...summary, activeUsers: 30 } });
      await oldRequest;
    });
    expect(
      within(activeUsers.parentElement as HTMLElement).queryByText("30"),
    ).toBeNull();
  });

  it("renders wholly unknown and mixed usage without fake zero totals", async () => {
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      summary: {
        ...summary,
        totalRequests: 4,
        totalTokens: 0,
        totalPromptTokens: 0,
        totalCompletionTokens: 0,
        unknownUsageRequests: 4,
        totalCostMicroUsd: 0,
        costUnknownRequests: 4,
      },
    });
    vi.mocked(fetchOperations).mockResolvedValue({
      generatedAt: "2026-07-17T00:00:00Z",
      windowMinutes: 60,
      diagnosticsUrl: null,
      panels: [
        {
          key: "usage",
          displayName: "Model usage coverage",
          status: "partial",
          source: "AI4IA usage events",
          generatedAt: "2026-07-17T00:00:00Z",
          sourceTimestamp: null,
          lagSeconds: null,
          reason: "usage unknown",
          rows: [
            {
              provider: "azure_openai",
              model: "gpt-5.2",
              requests: 2,
              tokens: 0,
              knownCostUsd: 0,
              unknownUsage: 2,
              unknownCost: 2,
            },
          ],
        },
      ],
    });
    render(<AdminDashboard />);
    const tokens = (await screen.findAllByText("Tokens")).find(
      (element) => element.tagName === "DIV",
    ) as HTMLElement;
    await waitFor(() =>
      expect(
        within(tokens.parentElement as HTMLElement).getByText("Unknown"),
      ).toBeInTheDocument(),
    );
    const cost = await screen.findByText("Cost");
    expect(within(cost.parentElement as HTMLElement).getByText("Unknown")).toBeInTheDocument();
    const operations = await screen.findByText("Model usage coverage");
    expect(
      within(operations.closest("article") as HTMLElement).getAllByText("Unknown"),
    ).toHaveLength(2);

    cleanup();
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      summary: {
        ...summary,
        totalRequests: 4,
        totalTokens: 120,
        unknownUsageRequests: 1,
        totalCostMicroUsd: 250,
        costUnknownRequests: 1,
      },
    });
    render(<AdminDashboard />);
    expect(await screen.findByText("Known subtotal 120")).toBeInTheDocument();
    const mixedCost = screen.getByText("Known subtotal $0.0003");
    expect(within(mixedCost.parentElement as HTMLElement).getByText("Cost")).toBeInTheDocument();
    expect(screen.getByText("3/4 requests reported")).toBeInTheDocument();
  });

  it("clears prior-window values while the latest window is loading", async () => {
    render(<AdminDashboard />);
    const activeUsers = await screen.findByText("Active users");
    await waitFor(() =>
      expect(
        within(activeUsers.parentElement as HTMLElement).getByText("2"),
      ).toBeInTheDocument(),
    );
    let resolveLatest!: (value: AdminUsageOverviewReport) => void;
    vi.mocked(fetchOverview).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveLatest = resolve;
        }),
    );
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "7" } });
    expect(
      await screen.findByRole("status", {
        name: "Loading dashboard data for the last 7 days",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Active users")).toBeNull();
    resolveLatest({
      ...overview,
      sinceDays: 7,
      summary: { ...summary, sinceDays: 7, activeUsers: 7 },
    });
    await waitFor(() =>
      expect(
        screen.queryByRole("status", {
          name: "Loading dashboard data for the last 7 days",
        }),
      ).toBeNull(),
    );
    expect(screen.getByText("7")).toBeInTheDocument();
  });

  it("shows the directory display name + email in Top users when identified, keeping the hash", async () => {
    window.localStorage.setItem("ai4ia.admin.showRealIdentities", "true");
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      scannedRecords: 2,
      totalUsers: 2,
      byUser: [
        {
          userId: "alice-0000-1111-2222-3333",
          requests: 2,
          erroredRequests: 0,
          promptTokens: 10,
          completionTokens: 5,
          totalTokens: 15,
          costMicroUsd: 0,
          costKnown: true,
          displayName: "Ada Lovelace",
          email: "ada@example.com",
        },
        {
          userId: "bob-0000-1111-2222-4444",
          requests: 1,
          erroredRequests: 0,
          promptTokens: 1,
          completionTokens: 1,
          totalTokens: 2,
          costMicroUsd: 0,
          costKnown: true,
          displayName: null,
          email: null,
        },
      ],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Top users");
    // Known user: name is primary, email is shown, and the short hash is retained.
    expect(await within(panel).findByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(panel).getByText("ada@example.com")).toBeInTheDocument();
    expect(within(panel).getByText("alice-00…3333")).toBeInTheDocument();
    // Unknown user degrades to just the short hash (no name/email line).
    expect(within(panel).getByText("bob-0000…4444")).toBeInTheDocument();
  });

  it("discloses a user's full id (and email) via focus/click, not hover-only title", async () => {
    window.localStorage.setItem("ai4ia.admin.showRealIdentities", "true");
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      scannedRecords: 1,
      totalUsers: 1,
      byUser: [
        {
          userId: "alice-0000-1111-2222-3333",
          requests: 2,
          erroredRequests: 0,
          promptTokens: 10,
          completionTokens: 5,
          totalTokens: 15,
          costMicroUsd: 0,
          costKnown: true,
          displayName: "Ada Lovelace",
          email: "ada@example.com",
        },
      ],
    });
    const user = userEvent.setup();
    render(<AdminDashboard />);
    const panel = await panelByHeading("Top users");
    await within(panel).findByText("Ada Lovelace");
    // A real <button> (not a hover-only title/tabIndex div) is reachable by
    // keyboard and shows up in the accessibility tree unconditionally.
    const helpButton = within(panel).getByRole("button", {
      name: "Help: full id for alice-00…3333",
    });
    await user.click(helpButton);
    expect(screen.getByRole("tooltip")).toHaveTextContent(
      "Full id: alice-0000-1111-2222-3333, email: ada@example.com",
    );
  });

  it("falls back to the short hash in Top users when no name is known", async () => {
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      scannedRecords: 1,
      totalUsers: 1,
      byUser: [
        {
          userId: "carol-0000-1111-2222-5555",
          requests: 1,
          erroredRequests: 0,
          promptTokens: 1,
          completionTokens: 1,
          totalTokens: 2,
          costMicroUsd: 0,
          costKnown: true,
        },
      ],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Top users");
    expect(await within(panel).findByText("carol-00…5555")).toBeInTheDocument();
  });

  it("shows the display name in the user×agent panel when identified", async () => {
    window.localStorage.setItem("ai4ia.admin.showRealIdentities", "true");
    vi.mocked(fetchOverview).mockResolvedValue({
      ...overview,
      scannedRecords: 3,
      userAgents: [
        {
          userId: "alice-0000-1111-2222-3333",
          agent: "research",
          requests: 2,
          totalTokens: 30,
          erroredRequests: 1,
          displayName: "Ada Lovelace",
          email: "ada@example.com",
        },
        {
          userId: "alice-0000-1111-2222-3333",
          agent: "coder",
          requests: 1,
          totalTokens: 5,
          erroredRequests: 0,
          displayName: "Ada Lovelace",
          email: "ada@example.com",
        },
      ],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Who uses which agents");
    // The name renders once for the grouped user, with the hash retained beneath.
    expect(await within(panel).findByText("Ada Lovelace")).toBeInTheDocument();
    expect(within(panel).getByText("ada@example.com")).toBeInTheDocument();
    expect(within(panel).getAllByText("alice-00…3333")).toHaveLength(1);
  });

  it("renders the distribution panels with humanized labels, keys and shares", async () => {
    render(<AdminDashboard />);
    const status = await panelByHeading("Request status mix");
    // Raw status enum values are humanized for display.
    expect(await within(status).findByText("Completed")).toBeInTheDocument();
    expect(within(status).getByText("Errored")).toBeInTheDocument();
    expect(within(status).getByText("Cancelled")).toBeInTheDocument();
    // complete = 3 of 6 requests → 50% share is surfaced next to the bar.
    expect(within(status).getByText(/50%/)).toBeInTheDocument();

    // The region rollup renders its dimension keys verbatim.
    const region = await panelByHeading("Requests by region");
    expect(within(region).getByText("eastus")).toBeInTheDocument();
    expect(within(region).getByText("westus")).toBeInTheDocument();
  });

  it("surfaces the web-search auth failure diagnosis in the health panel", async () => {
    render(<AdminDashboard />);
    const panel = await panelByHeading("Web search health");
    // The managed-identity + auth-failure smoking gun is spelled out for the operator.
    expect(await within(panel).findByText(/not entitled to Web IQ/)).toBeInTheDocument();
    // Config posture (auth mode) + the categorized recent failure detail are shown.
    expect(within(panel).getByText("Managed identity")).toBeInTheDocument();
    expect(within(panel).getByText(/401 not entitled/)).toBeInTheDocument();
  });

  it("shows a rejected credential's operator action and the calls held back", async () => {
    vi.mocked(fetchWebSearchHealth).mockResolvedValue({
      enabled: true,
      authMode: "api_key",
      readiness: "credential_rejected",
      credentialRejectedAt: "2024-06-30T00:00:00Z",
      recheckAfter: "2024-06-30T00:05:00Z",
      operatorAction: "Web IQ rejected the API key in the webiq-api-key Container App secret.",
      startedAt: "2024-06-01T00:00:00Z",
      generatedAt: "2024-06-30T00:01:00Z",
      totalCalls: 1,
      successes: 0,
      failures: 1,
      blockedAttempts: 6,
      lastSuccessAt: null,
      lastFailureAt: "2024-06-30T00:00:00Z",
      byCategory: [{ category: "auth", count: 1 }],
      recent: [{ category: "auth", detail: "AuthenticationError", at: "2024-06-30T00:00:00Z" }],
    });
    render(<AdminDashboard />);
    const panel = await panelByHeading("Web search health");
    expect(await within(panel).findByText(/rejected the API key in the webiq-api-key/)).toBeInTheDocument();
    expect(within(panel).getByText("Credential rejected")).toBeInTheDocument();
    expect(within(panel).getByText(/Next recheck:/)).toBeInTheDocument();
    expect(within(panel).getByText("Held, not sent:").parentElement).toHaveTextContent("6");
  });
});
