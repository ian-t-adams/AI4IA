// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { ActivityAction, TraceSpan } from "@/lib/activity";
import { getActivity, listActivity } from "@/lib/activity";
import { ActivityEnabledContext, ActivityList, ActivityPage, ActivityTraceLink, TraceDetails, TraceDrawer } from "./ActivityPage";

vi.mock("@/lib/activity", async (original) => ({
  ...await original<typeof import("@/lib/activity")>(),
  getActivity: vi.fn(),
  listActivity: vi.fn(),
}));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const action: ActivityAction = {
  id: "message:m1", createdAt: "2026-12-11T12:00:00Z", surface: "chat",
  model: "historical-model", operation: null, status: "success", durationMs: null,
  traceSummary: null,
  ledger: {
    source: "usage ledger", records: 0, truncated: false, inputTokens: null,
    outputTokens: null, totalTokens: null, usageComplete: null, costMicroUsd: null, currency: "USD",
  },
};
const page = { items: [action], nextCursor: null, retainedSince: action.createdAt, through: action.createdAt };

it("lists actions with ledger labels, unknowns, and an accessible trace action", async () => {
  const select = vi.fn();
  render(<ActivityList page={page} onSelect={select} />);
  const row = screen.getAllByRole("row")[1];
  expect(within(row).getAllByText("Unknown")).toHaveLength(3);
  expect(row).not.toHaveTextContent("$0");
  expect(row).not.toHaveTextContent("0 ms");
  await userEvent.click(screen.getByRole("button", { name: /View trace for chat/ }));
  expect(select).toHaveBeenCalledWith("message:m1");
  expect(screen.getByRole("columnheader", { name: "Cost (ledger)" })).toBeInTheDocument();
});

it("uses retained ledger evidence when spans are absent, preserving known zero", () => {
  const { rerender } = render(<TraceDetails action={action} />);
  expect(screen.getByText(/No span summary retained/)).toBeInTheDocument();
  expect(screen.getAllByText("Unknown").length).toBeGreaterThan(5);
  expect(screen.queryByText("$0.000000")).toBeNull();
  rerender(<TraceDetails action={{ ...action, ledger: { ...action.ledger, costMicroUsd: 0, totalTokens: 0 } }} />);
  expect(screen.getByText("$0.000000")).toBeInTheDocument();
  expect(screen.getByText("0")).toBeInTheDocument();
});

it("shows a timed waterfall, copyable gateway IDs, decisions, timing splits and separately sourced costs", async () => {
  const clipboard = userEvent.setup();
  const span: TraceSpan = {
    spanId: "b".repeat(16), parentSpanId: null, name: "model.call", kind: "model",
    operation: "chat", model: "historical-model", startedAt: "2026-12-11T12:00:00.010Z",
    durationMs: 20, status: "error", httpStatus: 502, gwError: "upstream_error",
    gateway: {
      xGwRequestId: "gw-123", apimRequestId: null, xGwPartition: null, xGwModel: null,
      xGwOperation: null, xGwBackend: null, xGwRegion: null, xGwAttempts: null, xGwOperationId: null,
    }, usage: { inputTokens: null, outputTokens: 2, cachedTokens: null, reasoningTokens: null },
    decisions: [{ type: "fallback", outcome: "not_attempted" }],
    cost: { microUsd: null, status: "unpriced", source: "gateway", reason: "no_rate", pricingId: null },
    timing: { apimMs: 30, upstreamMs: null, s7pTotalMs: 20, s7pQueueMs: 5, s7pProcessMs: 15, upstreamIncomplete: true },
    errorLayer: "upstream",
  };
  render(<TraceDetails action={{ ...action, durationMs: 100, traceSummary: {
    schema: "gwtrace.summary/v1", traceId: "a".repeat(32), rootSpanName: "chat",
    startedAt: action.createdAt, durationMs: 100, outcome: "error", spans: [span], spansTruncated: true,
  } }} />);
  expect(screen.getByLabelText("Offset 10 ms; duration 20 ms")).toBeInTheDocument();
  expect(screen.getByText("Span cost (gateway; not billing)")).toBeInTheDocument();
  expect(screen.getByText("no_rate")).toBeInTheDocument();
  expect(screen.getByText("fallback: not_attempted")).toBeInTheDocument();
  expect(screen.getByText("5 ms")).toBeInTheDocument();
  expect(screen.getByText("upstream")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Spans truncated");
  await clipboard.click(screen.getByRole("button", { name: "Copy xGwRequestId" }));
  expect(await navigator.clipboard.readText()).toBe("gw-123");
});

it("opens a focus-trapped drawer, fetches scoped detail, and closes on Escape", async () => {
  vi.mocked(getActivity).mockResolvedValue(action);
  const close = vi.fn();
  render(<TraceDrawer actionId={action.id} onClose={close} />);
  expect(await screen.findByText("historical-model")).toBeInTheDocument();
  const dialog = screen.getByRole("dialog", { name: "Activity trace" });
  expect(getActivity).toHaveBeenCalledWith(action.id, expect.any(AbortSignal));
  await userEvent.click(within(dialog).getByRole("button", { name: "Close trace" }));
  expect(close).toHaveBeenCalledOnce();
  await userEvent.keyboard("{Escape}");
  expect(close).toHaveBeenCalledTimes(2);
});

it("shows explicit read failures and retries without inventing empty evidence", async () => {
  vi.mocked(getActivity).mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValueOnce(action);
  render(<TraceDrawer actionId={action.id} onClose={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Unavailable");
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("historical-model")).toBeInTheDocument();
});

it("loads further pages and opens their detail drawer", async () => {
  vi.mocked(listActivity).mockResolvedValueOnce({ ...page, nextCursor: "cursor1" })
    .mockResolvedValueOnce({ ...page, items: [{ ...action, id: "message:m2", surface: "voice" }] });
  vi.mocked(getActivity).mockResolvedValue(action);
  render(<ActivityPage />);
  await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
  expect(listActivity).toHaveBeenLastCalledWith("cursor1");
  await userEvent.click(await screen.findByRole("button", { name: /View trace for voice/ }));
  expect(await screen.findByRole("dialog", { name: "Activity trace" })).toBeInTheDocument();
  expect(getActivity).toHaveBeenCalledWith("message:m2", expect.any(AbortSignal));
});

it("ships receipt trace links dark and enables them only with runtime configuration", async () => {
  const { rerender } = render(<ActivityTraceLink messageId="m1" />);
  expect(screen.queryByRole("button")).toBeNull();
  expect(getActivity).not.toHaveBeenCalled();
  vi.mocked(getActivity).mockResolvedValue(action);
  rerender(<ActivityEnabledContext value><ActivityTraceLink messageId="m1" /></ActivityEnabledContext>);
  await userEvent.click(screen.getByRole("button", { name: "View activity trace" }));
  expect(await screen.findByRole("dialog")).toBeInTheDocument();
  expect(getActivity).toHaveBeenCalledWith("message:m1", expect.any(AbortSignal));
});
