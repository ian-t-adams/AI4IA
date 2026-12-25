// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/auth";
import { deferred } from "@/lib/publishingTestFixtures";
import { validVideoPrompt, type VideoCapability, type VideoJob } from "@/lib/videoJobs";
import { MemoryPreferenceProvider, useCurrentOwner } from "./MemoryPreferenceProvider";
import { useVideoCatalog, VideoPrompt } from "./VideoPrompt";

vi.mock("@/lib/auth", () => ({ apiFetch: vi.fn() }));
const fetchVideo = vi.mocked(apiFetch);
const start = Date.parse("2026-12-26T00:00:00Z");
const iso = (seconds: number) => new Date(start + seconds * 1000).toISOString();
const estimate = { known: true, usd: 0.123456, validFrom: iso(0), validUntil: iso(9) };
const profile = {
  id: "fixture", family: "family", fullName: "Fixture model", dataBoundary: "Global Standard",
  settings: { durationSeconds: 5, resolution: "480P", aspectRatio: null, audio: null, promptExpansion: "disabled" },
  status: "available", submissionAllowed: true, estimate,
} as const;
const catalog: VideoCapability = {
  mode: "paid", submitAvailable: true, callerMaySubmit: true, readAvailable: true,
  providerNotice: "Fal processes this outside Microsoft under its own terms.",
  consentVersion: "notice", maxPromptLength: 1000, profiles: [profile],
};
const job: VideoJob = {
  handle: "a".repeat(32), model: "fixture", fullName: "Fixture result", status: "queued",
  expiresAt: iso(900), deadlineAt: iso(600), nextPollSeconds: 2, clipAvailable: false, estimate,
};
const path = `/api/video-jobs/${job.handle}`;
const generate = () => screen.getByRole("button", { name: "Generate video" });
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const prompt = (capability: VideoCapability) =>
  <VideoPrompt catalog={capability} busy={false} choose={vi.fn()} refresh={vi.fn()} />;

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(start);
  fetchVideo.mockReset().mockImplementation(async () => Response.json({ jobs: [] }));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("requires every independent admission gate, and expires the requested estimate in an open panel", async () => {
  const { rerender } = render(prompt(catalog), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  expect(screen.getByText(/Requested estimate: \$0.123456/)).toBeVisible();
  await tick(9000);
  expect(screen.getByText(/Requested estimate: Unknown/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  expect(generate()).toBeEnabled();
  for (const change of [
    { callerMaySubmit: false }, { submitAvailable: false }, { readAvailable: false },
    { mode: "read_only" as const }, { mode: "off" as const },
    { profiles: [{ ...profile, submissionAllowed: false }] },
    { profiles: [{ ...profile, status: "held" as const }] },
    { profiles: [{ ...profile, dataBoundary: null }] },
  ]) {
    rerender(prompt({ ...catalog, ...change }));
    expect(screen.getByLabelText("Video prompt")).toBeDisabled();
    expect(generate()).toBeDisabled();
    rerender(prompt(catalog));
    expect(screen.getByLabelText("Video prompt")).toBeEnabled();
  }
  await tick(0);
  expect(fetchVideo.mock.calls.every(([, init]) => !init?.method)).toBe(true);
});

it("rejects links, control characters, references and prompts exceeding 1000 UTF-16 units", () => {
  expect(validVideoPrompt("🌊".repeat(500), 1000)).toBe(true);
  for (const input of ["🌊".repeat(500) + "x", " ", "a\nb", "a\u200bb", "a\\b", "file:readme",
    "example.invalid", "127.0.0.1", "cid:attachment", "<<<abc", "abc>>>", "a@b", "%2fpath", "//host"]) {
    expect(validVideoPrompt(input, 1000)).toBe(false);
  }
});

it("submits just once, respects the five-second floor and longer waits, and never loads held media", async () => {
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] }))
    .mockResolvedValueOnce(Response.json(job, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ ...job, status: "in_progress" }, { headers: { "Retry-After": "8" } }))
    .mockResolvedValueOnce(Response.json({ ...job, status: "content_held", clipAvailable: true }));
  render(prompt(catalog), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(screen.getByText("Queued")).toBeVisible();
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  await tick(4999);
  expect(fetchVideo).toHaveBeenCalledTimes(2);
  await tick(1);
  expect(screen.getByText("Generating")).toBeVisible();
  await tick(7999);
  expect(fetchVideo).toHaveBeenCalledTimes(3);
  await tick(1);
  expect(screen.getByText(/Clip unavailable pending verification/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /Load private/ })).toBeNull();
  await tick(610_000);
  expect(fetchVideo.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    ["/api/video-jobs", "GET"], ["/api/video-jobs", "POST"], [path, "GET"], [path, "GET"],
  ]);
});

it.each(["timeout", "stop", "error", "wrong handle"] as const)("ends waiting on %s with no repeat", async (reason) => {
  const late = deferred<Response>();
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [job] })).mockReturnValueOnce(late.promise)
    .mockResolvedValueOnce(Response.json({ ...job, status: "stopped" }));
  render(prompt({ ...catalog, mode: "read_only" }), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  await tick(5000);
  expect(fetchVideo).toHaveBeenCalledTimes(2);
  if (reason === "stop") {
    fireEvent.click(screen.getByRole("button", { name: "Stop waiting" }));
    await tick(1);
    expect(fetchVideo).toHaveBeenLastCalledWith(`${path}/stop-waiting`, expect.objectContaining({ method: "POST" }));
    expect(screen.getByText(/Stopped waiting/)).toBeVisible();
  }
  if (reason === "timeout") {
    await tick(595_000);
    expect(screen.getByText(/Wait timed out/)).toBeVisible();
  }
  late.resolve(reason === "error" ? new Response("private detail", { status: 503 })
    : Response.json({ ...job, status: "succeeded", clipAvailable: true,
      handle: reason === "wrong handle" ? "b".repeat(32) : job.handle }));
  await tick(30_000);
  if (reason === "error" || reason === "wrong handle") expect(screen.getByText(/Outcome unknown/)).toBeVisible();
  expect(screen.queryByText(/private detail|Load private clip/)).toBeNull();
  expect(fetchVideo).toHaveBeenCalledTimes(reason === "stop" ? 3 : 2);
});

it.each([true, false])("only loads private bytes on demand, retiring the object URL at expiry (valid=%s)", async (valid) => {
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [{ ...job, status: "succeeded", clipAvailable: true }] }))
    .mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3]), {
      headers: { "Content-Type": valid ? "video/mp4" : "text/html", "Cache-Control": "no-store" },
    }));
  const { container } = render(prompt({ ...catalog, mode: "read_only" }), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  expect(fetchVideo).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Load private clip" }));
  await tick(0);
  expect(fetchVideo).toHaveBeenLastCalledWith(`${path}/content`,
    expect.objectContaining({ cache: "no-store", redirect: "error" }));
  if (valid) {
    expect(container.querySelector("video")).toHaveAttribute("src", "blob:synthetic");
    expect(screen.getByRole("link", { name: "Download MP4" })).toHaveAttribute("href", "blob:synthetic");
    expect(revoke).not.toHaveBeenCalled();
  } else {
    expect(create).not.toHaveBeenCalled();
    expect(screen.getByText(/Clip unavailable/)).toBeVisible();
  }
  await tick(900_000);
  if (valid) expect(revoke).toHaveBeenCalledWith("blob:synthetic");
  expect(container.querySelector("video")).toBeNull();
  expect(fetchVideo).toHaveBeenCalledTimes(2);
});

it("discards late owner results through an A to B to A switch even when fetch ignores abort", async () => {
  let account = "A";
  let notify = () => {};
  const source = { getSnapshot: () => account, subscribe: (fn: () => void) => { notify = fn; return () => {}; } };
  const late = deferred<Response>();
  fetchVideo.mockReturnValueOnce(late.promise)
    .mockResolvedValueOnce(Response.json({ ...catalog, mode: "off" }))
    .mockResolvedValueOnce(new Response(null, { status: 404 }));
  function Options() {
    const video = useVideoCatalog(useCurrentOwner(), false);
    return <div>{video.catalog?.mode ?? "none"}</div>;
  }
  render(<MemoryPreferenceProvider owner={source}><Options /></MemoryPreferenceProvider>);
  act(() => { account = "B"; notify(); });
  await tick(0);
  expect(screen.getByText("off")).toBeVisible();
  act(() => { account = "A"; notify(); });
  await tick(0);
  expect(fetchVideo.mock.calls[0][1]?.signal?.aborted).toBe(true);
  late.resolve(Response.json(catalog));
  await tick(0);
  expect(screen.getByText("none")).toBeVisible();
});

it("does not publish a submitted job or read its status after ownership changes", async () => {
  let account = "A";
  const source = { getSnapshot: () => account, subscribe: () => () => {} };
  const late = deferred<Response>();
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] })).mockReturnValueOnce(late.promise);
  render(<MemoryPreferenceProvider owner={source}>{prompt(catalog)}</MemoryPreferenceProvider>);
  await tick(0);
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  expect(fetchVideo.mock.calls[1][1]?.method).toBe("POST");
  account = "B";
  late.resolve(Response.json(job, { status: 202 }));
  await tick(0);
  await tick(10_000);
  expect(screen.queryByText("Queued")).toBeNull();
  expect(fetchVideo).toHaveBeenCalledTimes(2);
});
