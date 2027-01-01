import { describe, expect, it } from "vitest";
import {
  ADMIN_OPERATIONS,
  adminDashboardAccess,
  hasAdminOperation,
  barScale,
  rankModelBuckets,
  canShowAdmin,
  dimensionShare,
  entitlementLabel,
  errorLabel,
  formatCompact,
  formatPercent,
  formatUsd,
  groupUserAgents,
  linePoints,
  microUsdToUsd,
  shortUserId,
  statusLabel,
  sumRequests,
  userLabel,
  webSearchCategoryLabel,
  webSearchHint,
  type EntitlementView,
  type UserAgentBucket,
  type WebSearchHealthReport,
} from "./admin";

describe("canShowAdmin", () => {
  it("requires an exact server admin operation, not only an admin identity", () => {
    expect(canShowAdmin({ subject: "a", isAdmin: true, adminOperations: ["admin.usage.read"] })).toBe(true);
    expect(canShowAdmin({ subject: "a", isAdmin: true })).toBe(false);
    expect(canShowAdmin({ subject: "a", isAdmin: true, adminOperations: [] })).toBe(false);
  });
  it("is false for a non-admin, null, or undefined", () => {
    expect(canShowAdmin({ subject: "a", isAdmin: false, adminOperations: [...ADMIN_OPERATIONS] })).toBe(false);
    expect(canShowAdmin(null)).toBe(false);
    expect(canShowAdmin(undefined)).toBe(false);
  });
  it("never infers admin operations from role names or publication-review permission", () => {
    const who = { subject: "reviewer", isAdmin: true, adminOperations: ["publication.review", "admin", "Admin.Usage.Read"], roles: ["admin"] };
    expect(canShowAdmin(who)).toBe(false);
    expect(Object.values(adminDashboardAccess(who)).every((allowed) => allowed === false)).toBe(true);
  });
  it.each(ADMIN_OPERATIONS)("admits exactly %s without granting sibling operations", (operation) => {
    const who = { subject: "mapped", isAdmin: true, adminOperations: [operation] };
    expect(canShowAdmin(who)).toBe(true);
    for (const candidate of ADMIN_OPERATIONS) {
      expect(hasAdminOperation(who, candidate)).toBe(candidate === operation);
    }
  });
});

describe("adminDashboardAccess", () => {
  const access = (adminOperations: string[]) => adminDashboardAccess({ subject: "a", isAdmin: true, adminOperations });

  it("keeps legacy full access only when the server explicitly reports every operation", () => {
    expect(Object.values(access([...ADMIN_OPERATIONS])).every((allowed) => allowed === true)).toBe(true);
    expect(Object.values(access([])).every((allowed) => allowed === false)).toBe(true);
  });

  it("requires entitlement read for enriched usage, and a separate directory read for identified views", () => {
    expect(access(["admin.usage.read"])).toMatchObject({ usage: true, overview: false, identify: false });
    expect(access(["admin.usage.read", "admin.entitlements.read"])).toMatchObject({ usage: true, overview: true, identify: false });
    expect(access(["admin.usage.read", "admin.entitlements.read", "admin.directory.read"])).toMatchObject({ overview: true, identify: true });
    expect(access(["admin.usage.read", "admin.directory.read"])).toMatchObject({ overview: false, identify: false });
    expect(access(["admin.entitlements.read"])).toMatchObject({ usage: false, overview: false });
  });

  it("does not treat entitlement write as read, or read as write", () => {
    expect(access(["admin.usage.read", "admin.entitlements.write"])).toMatchObject({ overview: false, entitlementsWrite: true });
    expect(access(["admin.usage.read", "admin.entitlements.read"])).toMatchObject({ overview: true, entitlementsWrite: false });
  });

  it("requires both MCP inspection and refresh operations before offering a cache refresh", () => {
    expect(access(["admin.mcp.inspect"])).toMatchObject({ officialMcp: true, refreshOfficialMcp: false });
    expect(access(["admin.mcp.refresh"])).toMatchObject({ officialMcp: false, refreshOfficialMcp: false });
    expect(access(["admin.mcp.inspect", "admin.mcp.refresh"])).toMatchObject({ officialMcp: true, refreshOfficialMcp: true });
  });
});

describe("formatCompact", () => {
  it("passes through small numbers", () => {
    expect(formatCompact(0)).toBe("0");
    expect(formatCompact(950)).toBe("950");
    expect(formatCompact(999)).toBe("999");
  });
  it("scales to K / M / B and trims trailing .0", () => {
    expect(formatCompact(1000)).toBe("1K");
    expect(formatCompact(1234)).toBe("1.2K");
    expect(formatCompact(3_400_000)).toBe("3.4M");
    expect(formatCompact(2_000_000_000)).toBe("2B");
  });
  it("drops the decimal for large magnitudes (>=100 of a unit)", () => {
    expect(formatCompact(150_000)).toBe("150K");
  });
  it("guards null / undefined / NaN", () => {
    expect(formatCompact(null)).toBe("0");
    expect(formatCompact(undefined)).toBe("0");
    expect(formatCompact(NaN)).toBe("0");
  });
});

describe("microUsdToUsd / formatUsd", () => {
  it("converts micro-USD to USD", () => {
    expect(microUsdToUsd(1_000_000)).toBe(1);
    expect(microUsdToUsd(3500)).toBe(0.0035);
    expect(microUsdToUsd(null)).toBe(0);
  });
  it("uses 4 decimals for sub-dollar and 2 otherwise", () => {
    expect(formatUsd(3500)).toBe("$0.0035");
    expect(formatUsd(1_230_000)).toBe("$1.23");
    expect(formatUsd(0)).toBe("$0.00");
  });
  it("adds thousands separators for large totals", () => {
    expect(formatUsd(1_234_560_000)).toBe("$1,234.56");
  });
});

describe("formatPercent", () => {
  it("renders a [0,1] rate as a percent", () => {
    expect(formatPercent(0.5)).toBe("50%");
    expect(formatPercent(0.123)).toBe("12.3%");
    expect(formatPercent(0)).toBe("0%");
  });
  it("guards null / NaN", () => {
    expect(formatPercent(null)).toBe("0%");
    expect(formatPercent(NaN)).toBe("0%");
  });
});

describe("barScale", () => {
  it("scales within [0, maxPx]", () => {
    expect(barScale(5, 10, 100)).toBe(50);
    expect(barScale(10, 10, 100)).toBe(100);
  });
  it("returns 0 for non-positive value or max", () => {
    expect(barScale(0, 10, 100)).toBe(0);
    expect(barScale(5, 0, 100)).toBe(0);
    expect(barScale(-3, 10, 100)).toBe(0);
  });
  it("clamps overflow to maxPx", () => {
    expect(barScale(20, 10, 100)).toBe(100);
  });
});

describe("linePoints", () => {
  it("returns empty for no data", () => {
    expect(linePoints([], 100, 50)).toBe("");
  });
  it("places a single max point at the top-left", () => {
    expect(linePoints([5], 100, 50)).toBe("0,0");
  });
  it("normalizes to the series max with inverted y", () => {
    // max=10 -> first point y=height (bottom), last y=0 (top).
    expect(linePoints([0, 10], 100, 50)).toBe("0,50 100,0");
  });
  it("spaces x evenly across the width", () => {
    expect(linePoints([10, 10, 10], 100, 50)).toBe("0,0 50,0 100,0");
  });
});

describe("entitlementLabel", () => {
  it("distinguishes an unavailable store from the unlimited default", () => {
    expect(entitlementLabel(null, false)).toBe("Unavailable");
    expect(entitlementLabel(undefined, false)).toBe("Unavailable");
  });
  it("treats no override as Unlimited", () => {
    expect(entitlementLabel(null)).toBe("Unlimited");
    expect(entitlementLabel(undefined)).toBe("Unlimited");
  });
  it("flags disabled and unlimited", () => {
    const disabled = { isUnlimited: false, disabled: true } as EntitlementView;
    expect(entitlementLabel(disabled)).toBe("Disabled");
    const unlimited = { isUnlimited: true, disabled: false } as EntitlementView;
    expect(entitlementLabel(unlimited)).toBe("Unlimited");
  });
  it("names an unrestricted admin, and only an unlimited admin view", () => {
    const admin = { source: "admin", isUnlimited: true, disabled: false } as EntitlementView;
    expect(entitlementLabel(admin)).toBe("Unlimited (admin)");
    // Controls: the same unlimited view from another source, and an admin
    // source that a group restriction narrowed, keep their ordinary labels.
    expect(entitlementLabel({ ...admin, source: "policy" })).toBe("Unlimited");
    expect(entitlementLabel({ ...admin, isUnlimited: false, tokensPerDay: 5000 })).toBe("5K tok/day");
  });
  it("summarizes the configured limits compactly", () => {
    const ent = {
      isUnlimited: false,
      disabled: false,
      tokensPerDay: 5000,
      requestsPerMinute: 10,
    } as EntitlementView;
    expect(entitlementLabel(ent)).toBe("10/min, 5K tok/day");
  });
  it("surfaces the sandbox-execution cap, which no token/cost figure implies", () => {
    // A Code Interpreter execution burns a provider-billed sandbox container,
    // not tokens, so an admin scanning this column would otherwise see
    // "Limited" with no clue what was limited.
    const ent = {
      isUnlimited: false,
      disabled: false,
      computeExecutionsPerDay: 25,
    } as EntitlementView;
    expect(entitlementLabel(ent)).toBe("25 runs/day");
  });
  it("keeps the sandbox cap alongside the token/cost caps", () => {
    const ent = {
      isUnlimited: false,
      disabled: false,
      tokensPerDay: 5000,
      computeExecutionsPerDay: 3,
    } as EntitlementView;
    expect(entitlementLabel(ent)).toBe("5K tok/day, 3 runs/day");
  });
  it("says a cost cap counts priced turns only, since gateway chat has no app price", () => {
    const ent = {
      isUnlimited: false,
      disabled: false,
      requestsPerMinute: 10,
      costPerDayMicroUsd: 1_000_000,
      costPerMonthMicroUsd: 20_000_000,
    } as EntitlementView;
    expect(entitlementLabel(ent)).toBe("10/min, $1.00/day (priced turns), $20.00/mo (priced turns)");
  });
});

describe("shortUserId", () => {
  it("passes short ids through", () => {
    expect(shortUserId("abc123")).toBe("abc123");
  });
  it("elides the middle of long ids", () => {
    expect(shortUserId("bff17e95-af43-5ac4-bc00-c9bf624047c7")).toBe("bff17e95…47c7");
  });
});

describe("userLabel", () => {
  it("prefers a trimmed display name when present", () => {
    expect(userLabel("Ada Lovelace", "bff17e95-af43-5ac4-bc00-c9bf624047c7")).toBe(
      "Ada Lovelace",
    );
    expect(userLabel("  Grace Hopper  ", "x")).toBe("Grace Hopper");
  });
  it("falls back to the short hash when the name is absent or blank", () => {
    expect(userLabel(null, "bff17e95-af43-5ac4-bc00-c9bf624047c7")).toBe("bff17e95…47c7");
    expect(userLabel(undefined, "bff17e95-af43-5ac4-bc00-c9bf624047c7")).toBe("bff17e95…47c7");
    expect(userLabel("   ", "bff17e95-af43-5ac4-bc00-c9bf624047c7")).toBe("bff17e95…47c7");
  });
});

describe("errorLabel", () => {
  it("is empty for zero / null / negative so callers skip danger styling", () => {
    expect(errorLabel(0)).toBe("");
    expect(errorLabel(null)).toBe("");
    expect(errorLabel(undefined)).toBe("");
    expect(errorLabel(-3)).toBe("");
    expect(errorLabel(NaN)).toBe("");
  });
  it("renders singular vs plural and compacts large counts", () => {
    expect(errorLabel(1)).toBe("1 error");
    expect(errorLabel(4)).toBe("4 errors");
    expect(errorLabel(2500)).toBe("2.5K errors");
  });
});

describe("statusLabel", () => {
  it("humanizes the raw record status enum", () => {
    expect(statusLabel("complete")).toBe("Completed");
    expect(statusLabel("cancelled")).toBe("Cancelled");
    expect(statusLabel("error")).toBe("Errored");
  });
  it("passes unknown keys through unchanged", () => {
    expect(statusLabel("weird")).toBe("weird");
  });
});

describe("sumRequests / dimensionShare", () => {
  it("sums request counts", () => {
    expect(sumRequests([{ requests: 2 }, { requests: 3 }, { requests: 0 }])).toBe(5);
    expect(sumRequests([])).toBe(0);
  });
  it("computes share as a [0,1] rate and guards div-by-zero", () => {
    expect(dimensionShare(2, 8)).toBe(0.25);
    expect(dimensionShare(5, 0)).toBe(0);
    expect(dimensionShare(0, 8)).toBe(0);
    expect(formatPercent(dimensionShare(2, 8))).toBe("25%");
  });
});

describe("groupUserAgents", () => {
  function row(over: Partial<UserAgentBucket> & Pick<UserAgentBucket, "userId" | "agent">): UserAgentBucket {
    return { requests: 0, totalTokens: 0, erroredRequests: 0, ...over };
  }

  it("collapses cross-tab rows into per-user groups with totals", () => {
    const groups = groupUserAgents([
      row({ userId: "alice", agent: "research", totalTokens: 30, requests: 2, erroredRequests: 1 }),
      row({ userId: "alice", agent: "coder", totalTokens: 5, requests: 1 }),
      row({ userId: "bob", agent: "research", totalTokens: 100, requests: 1 }),
    ]);
    // Heaviest user first (bob 100 > alice 35).
    expect(groups.map((g) => g.userId)).toEqual(["bob", "alice"]);
    const alice = groups.find((g) => g.userId === "alice")!;
    expect(alice.totalTokens).toBe(35);
    expect(alice.totalRequests).toBe(3);
    expect(alice.erroredRequests).toBe(1);
    // Each user's rows are sorted by tokens desc.
    expect(alice.rows.map((r) => r.agent)).toEqual(["research", "coder"]);
  });

  it("returns an empty list for no rows", () => {
    expect(groupUserAgents([])).toEqual([]);
  });

  it("carries the display name/email up to the group from its rows", () => {
    const groups = groupUserAgents([
      row({ userId: "alice", agent: "research", displayName: "Ada", email: "ada@x.test" }),
      row({ userId: "alice", agent: "coder" }),
      row({ userId: "bob", agent: "research" }),
    ]);
    const alice = groups.find((g) => g.userId === "alice")!;
    expect(alice.displayName).toBe("Ada");
    expect(alice.email).toBe("ada@x.test");
    // Unknown user degrades to null -> the UI shows the short hash.
    const bob = groups.find((g) => g.userId === "bob")!;
    expect(bob.displayName ?? null).toBeNull();
    expect(bob.email ?? null).toBeNull();
  });
});

describe("webSearchCategoryLabel", () => {
  it("humanizes known categories and passes through unknown tokens", () => {
    expect(webSearchCategoryLabel("auth")).toBe("Auth");
    expect(webSearchCategoryLabel("rate_limit")).toBe("Rate limit");
    expect(webSearchCategoryLabel("credential")).toBe("Credential");
    expect(webSearchCategoryLabel("server_error")).toBe("Server error");
    expect(webSearchCategoryLabel("not_found")).toBe("Not found");
    expect(webSearchCategoryLabel("something_new")).toBe("something_new");
  });
});

describe("webSearchHint", () => {
  function report(over: Partial<WebSearchHealthReport> = {}): WebSearchHealthReport {
    return {
      enabled: true,
      authMode: "api_key",
      startedAt: "2024-01-01T00:00:00Z",
      generatedAt: "2024-01-01T01:00:00Z",
      totalCalls: 0,
      successes: 0,
      failures: 0,
      lastSuccessAt: null,
      lastFailureAt: null,
      byCategory: [],
      recent: [],
      ...over,
    };
  }

  it("is info-only and unavailable when there is no report", () => {
    const h = webSearchHint(null);
    expect(h.tone).toBe("info");
    expect(h.text).toMatch(/unavailable/);
  });

  it("is info when the feature is disabled", () => {
    const h = webSearchHint(report({ enabled: false }));
    expect(h.tone).toBe("info");
    expect(h.text).toMatch(/disabled/);
  });

  it("warns when enabled but no credentials are configured", () => {
    const h = webSearchHint(report({ authMode: "unconfigured" }));
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/no credentials/);
  });

  it("names the managed-identity entitlement gap when auth calls fail", () => {
    const h = webSearchHint(
      report({
        authMode: "managed_identity",
        totalCalls: 3,
        failures: 3,
        byCategory: [{ category: "auth", count: 3 }],
      }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/not entitled to Web IQ/);
  });

  it("distinguishes a failed token acquisition (credential) from an entitlement gap", () => {
    const h = webSearchHint(
      report({
        authMode: "managed_identity",
        totalCalls: 2,
        failures: 2,
        byCategory: [{ category: "credential", count: 2 }],
      }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/could not be acquired/);
    expect(h.text).not.toMatch(/not entitled to Web IQ/);
  });

  it("calls out an upstream incident when server errors dominate", () => {
    const h = webSearchHint(
      report({
        authMode: "api_key",
        totalCalls: 5,
        successes: 2,
        failures: 3,
        byCategory: [{ category: "server_error", count: 3 }],
      }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/5xx|upstream incident/);
  });

  it("calls out timeouts when calls are timing out", () => {
    const h = webSearchHint(
      report({
        authMode: "api_key",
        totalCalls: 4,
        successes: 2,
        failures: 2,
        byCategory: [{ category: "timeout", count: 2 }],
      }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/timing out/);
  });

  it("blames the API key when auth calls fail under api_key mode", () => {
    const h = webSearchHint(
      report({
        authMode: "api_key",
        totalCalls: 2,
        failures: 2,
        byCategory: [{ category: "permission", count: 2 }],
      }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/API key/);
  });

  it("warns generically for non-auth failures", () => {
    const h = webSearchHint(
      report({ totalCalls: 4, failures: 1, byCategory: [{ category: "connection", count: 1 }] }),
    );
    expect(h.tone).toBe("warn");
    expect(h.text).toMatch(/some recent calls failed/);
  });

  it("is ok when enabled and configured with no failures", () => {
    expect(webSearchHint(report({ totalCalls: 0 })).tone).toBe("ok");
    expect(webSearchHint(report({ totalCalls: 5, successes: 5 })).tone).toBe("ok");
  });

  it("shows the server's operator action while the credential is rejected", () => {
    const action = "Web IQ rejected the API key in the webiq-api-key Container App secret.";
    const h = webSearchHint(
      report({
        readiness: "credential_rejected",
        operatorAction: action,
        totalCalls: 1,
        failures: 1,
        blockedAttempts: 4,
        byCategory: [{ category: "auth", count: 1 }],
      }),
    );
    expect(h).toEqual({ tone: "warn", text: action });
  });

  it("stops blaming the credential once Web IQ has accepted it", () => {
    const h = webSearchHint(
      report({
        readiness: "ready",
        totalCalls: 3,
        successes: 1,
        failures: 2,
        byCategory: [{ category: "auth", count: 2 }],
      }),
    );
    expect(h.text).not.toMatch(/API key|authorization/);
    expect(h.text).toMatch(/some recent calls failed/);
  });
});

describe("rankModelBuckets", () => {
  const bucket = (model: string, totalTokens: number, costMicroUsd: number) => ({
    model,
    totalTokens,
    costMicroUsd,
  });

  it("keeps page-billed models visible even though they report no tokens", () => {
    // Content Understanding page meters and Mistral OCR bill per page and report
    // zero tokens, so a strict token sort pushed them below every chat model and
    // a top-N slice dropped them entirely -- hiding the document pipeline's cost.
    const items = [
      bucket("gpt-5.2", 900_000, 1_000),
      bucket("gpt-5.4", 800_000, 900),
      bucket("gpt-5-mini", 700_000, 800),
      bucket("gpt-5-nano", 600_000, 700),
      bucket("gpt-5.6-sol", 500_000, 600),
      bucket("gpt-5.6-luna", 400_000, 500),
      bucket("model-router", 300_000, 400),
      bucket("gpt-5.3-codex", 200_000, 300),
      bucket("content-understanding-document-standard", 0, 5_000_000),
      bucket("mistral-ocr-4-0", 0, 2_000_000),
    ];

    const shown = rankModelBuckets(items, 8).map((m) => m.model);

    expect(shown).toContain("content-understanding-document-standard");
    expect(shown).toContain("mistral-ocr-4-0");
    expect(shown).toContain("gpt-5.2");
    expect(shown).toHaveLength(8);
  });

  it("still shows token leaders when nothing has a known cost", () => {
    const items = [
      bucket("a", 30, 0),
      bucket("b", 20, 0),
      bucket("c", 10, 0),
    ];
    expect(rankModelBuckets(items, 2).map((m) => m.model)).toEqual(["a", "b"]);
  });

  it("never returns more rows than the limit or duplicates a model", () => {
    const items = [
      bucket("a", 10, 5),
      bucket("b", 0, 9),
      bucket("c", 3, 3),
      bucket("d", 1, 0),
    ];
    const shown = rankModelBuckets(items, 3);
    expect(shown).toHaveLength(3);
    expect(new Set(shown.map((m) => m.model)).size).toBe(3);
  });

  it("returns nothing for a non-positive limit", () => {
    expect(rankModelBuckets([bucket("a", 1, 1)], 0)).toEqual([]);
  });
});
