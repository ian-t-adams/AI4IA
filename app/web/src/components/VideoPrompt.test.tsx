// @vitest-environment jsdom
import { webcrypto } from "node:crypto";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "@/lib/auth";
import { deferred } from "@/lib/publishingTestFixtures";
import { validVideoPrompt, videoCapability, type VideoCapability, type VideoJob } from "@/lib/videoJobs";
import { MemoryPreferenceProvider, useCurrentOwner } from "./MemoryPreferenceProvider";
import { LinkedVideo, useVideoCatalog, VideoPrompt } from "./VideoPrompt";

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
  vi.unstubAllGlobals();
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
  for (const input of ["🌊".repeat(500), "a 2.5 meters tall robot", "the metadata: panel",
    "a 3.1415 scale", "édata: text", "a.b", "a." + "b".repeat(64)]) {
    expect(validVideoPrompt(input, 1000), input).toBe(true);
  }
  for (const input of ["🌊".repeat(500) + "x", " ", "a\nb", "a\u200bb", "\ud800", "a\\b", "file:readme",
    "example.com", "é.中文", "a." + "b".repeat(63), "192.168.0.1", "١.٢.٣.٤", "http:", "HTTPS:", "mailto:",
    "cid:attachment", "<<<abc", "abc>>>", "@x", "%2Fpath", "%3a", "//", "WWW."]) {
    expect(validVideoPrompt(input, 1000), input).toBe(false);
  }
  expect(validVideoPrompt("1234", 3)).toBe(false);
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

it("keeps operator-only offers out of the composer even if mixed with an ordinary grant", async () => {
  const { rerender } = render(prompt(catalog), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  expect(screen.getByLabelText("Video prompt")).toBeEnabled();
  for (const fields of [{ qualificationModel: profile.id }, { qualificationExpiresAt: iso(60) },
    { qualificationModel: profile.id, qualificationExpiresAt: iso(60), submitAvailable: false,
      reason: "policy_held", profiles: [{ ...profile, status: "held" as const, submissionAllowed: false }] }]) {
    rerender(prompt({ ...catalog, ...fields }));
    expect(screen.getByLabelText("Video prompt")).toBeDisabled();
    expect(screen.getByLabelText("Video prompt")).toHaveValue("");
    expect(generate()).toBeDisabled();
  }
  expect(fetchVideo.mock.calls.every(([, init]) => !init?.method)).toBe(true);
});

const approved = {
  release: "b".repeat(64), model: profile.id, step: 1, total: 5, expiresAt: iso(600),
  prompt: "A red paper boat floats across a calm pond in daylight.",
};
const approvedCatalog: VideoCapability = {
  ...catalog, profiles: [{ ...profile, submissionAllowed: false, status: "held" }],
  reason: "policy_held", submitAvailable: false,
};
const reviewIds = {
  submit: "00000000-0000-4000-8000-000000000001", status: "00000000-0000-4000-8000-000000000002",
  content: "00000000-0000-4000-8000-000000000003",
};
const reviewJob = { ...job, qualification: true, requestIds: reviewIds };

it("opens only the approved window, then sends the shown default exactly once with fresh consent", async () => {
  fetchVideo.mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(Response.json(reviewJob, { status: 202 }));
  const { rerender } = render(prompt({
    ...approvedCatalog, qualificationPilot: { ...approved, phase: "start" },
  }), { wrapper: MemoryPreferenceProvider });
  expect(screen.getByText(approved.prompt)).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByLabelText("Video model")).toBeNull();
  expect(screen.getByText(/\$0\.123456/)).toBeVisible();
  expect(fetchVideo).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Start video checks" }));
  await tick(0);
  expect(fetchVideo.mock.calls[0][0]).toBe("/api/video-jobs/qualification/start");
  expect(JSON.parse(String(fetchVideo.mock.calls[0][1]?.body))).toEqual({ release: approved.release, open: true });
  rerender(prompt({
    ...approvedCatalog, qualificationModel: approved.model, qualificationExpiresAt: approved.expiresAt,
    qualificationPilot: { ...approved, phase: "submit" },
  }));
  const send = screen.getByRole("button", { name: "Generate test video" });
  expect(send).toBeDisabled();
  expect(screen.getByText(/Fal processes this/)).toBeVisible();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(send);
  fireEvent.click(send);
  await tick(7000);
  expect(fetchVideo).toHaveBeenCalledTimes(2);
  expect(fetchVideo.mock.calls[1][0]).toBe("/api/video-jobs/qualify");
  expect(JSON.parse(String(fetchVideo.mock.calls[1][1]?.body))).toEqual({
    model: approved.model, release: approved.release, prompt: approved.prompt,
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
});

it("checks status only on demand and requires a played, digest-bound private clip before acceptance", async () => {
  vi.stubGlobal("crypto", webcrypto);
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  fetchVideo.mockResolvedValueOnce(Response.json({ ...reviewJob, status: "succeeded", clipAvailable: true }))
    .mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3]), { headers: {
      "Content-Type": "video/mp4", "Cache-Control": "private, no-store", "X-AI4IA-Video-Bytes": "3",
    } })).mockResolvedValueOnce(new Response(null, { status: 204 }));
  const { unmount } = render(prompt({
    ...approvedCatalog, qualificationPilot: { ...approved, phase: "review", job: reviewJob },
  }), { wrapper: MemoryPreferenceProvider });
  const check = screen.getByRole("button", { name: "Check status" });
  expect(check).toBeDisabled();
  await tick(5000);
  expect(fetchVideo).not.toHaveBeenCalled();
  fireEvent.click(check);
  await tick(0);
  expect(fetchVideo.mock.calls[0][0]).toBe(path);
  expect(fetchVideo).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Load private clip" }));
  await vi.waitFor(async () => {
    await tick(0);
    expect(screen.getByLabelText(/Generated video/)).toBeVisible();
  });
  const approve = screen.getByRole("button", { name: "Confirm playback" });
  expect(approve).toBeDisabled();
  fireEvent.ended(screen.getByLabelText(/Generated video/));
  expect(approve).toBeEnabled();
  expect(fetchVideo).toHaveBeenCalledTimes(2);
  fireEvent.click(approve);
  fireEvent.click(approve);
  await tick(0);
  expect(fetchVideo).toHaveBeenCalledTimes(3);
  expect(fetchVideo.mock.calls[2][0]).toBe(`${path}/accept-playback`);
  expect(JSON.parse(String(fetchVideo.mock.calls[2][1]?.body))).toEqual({
    release: approved.release, played: true, requestIds: reviewIds,
    sha256: "039058c6f2c0cb492c533b0a4d14ef77cc0f78abccced5287d84a1a2011cfb81",
  });
  unmount();
  expect(revoke).toHaveBeenCalledWith("blob:synthetic");
});

it("refuses expired or ambiguous offers and never resubmits after a lost acknowledgement", async () => {
  const offer: VideoCapability = {
    ...approvedCatalog, qualificationModel: approved.model, qualificationExpiresAt: approved.expiresAt,
    qualificationPilot: { ...approved, phase: "submit" },
  };
  const { rerender } = render(prompt({ ...offer, submitAvailable: true }), { wrapper: MemoryPreferenceProvider });
  expect(screen.queryByRole("button", { name: "Generate test video" })).toBeNull();
  rerender(prompt(offer));
  fireEvent.click(screen.getByRole("checkbox"));
  fetchVideo.mockRejectedValueOnce(new Error("private error"));
  fireEvent.click(screen.getByRole("button", { name: "Generate test video" }));
  await tick(1000);
  expect(screen.getByRole("alert")).toHaveTextContent(/not confirmed/i);
  expect(screen.queryByText(/private error/)).toBeNull();
  expect(fetchVideo).toHaveBeenCalledOnce();
  await tick(599_000);
  expect(screen.queryByRole("button", { name: "Generate test video" })).toBeNull();
  expect(fetchVideo).toHaveBeenCalledOnce();
});

it("waits for another manual status check during verification and stops on an unverified clip", async () => {
  const current = { ...approved, expiresAt: iso(60) };
  fetchVideo.mockResolvedValueOnce(Response.json({ ...reviewJob, status: "in_progress", nextPollSeconds: 7 }))
    .mockResolvedValueOnce(Response.json({ ...reviewJob, status: "content_held", failure: "video_content_unverified" }));
  render(prompt({
    ...approvedCatalog, profiles: [{ ...approvedCatalog.profiles[0], estimate: { ...estimate, validUntil: iso(60) } }],
    qualificationPilot: { ...current, phase: "review", job: reviewJob },
  }), { wrapper: MemoryPreferenceProvider });
  const check = screen.getByRole("button", { name: "Check status" });
  await tick(5000);
  fireEvent.click(check);
  await tick(0);
  expect(screen.getByText(/Generating/)).toBeVisible();
  await tick(6999);
  expect(check).toBeDisabled();
  await tick(1);
  expect(fetchVideo).toHaveBeenCalledOnce();
  fireEvent.click(check);
  await tick(10_000);
  expect(screen.getByText(/Clip verification failed.*may still be charged.*Nothing was retried/)).toBeVisible();
  expect(screen.getByText(/Actual cost unknown/)).toBeVisible();
  expect(screen.queryByRole("button")).toBeNull();
  expect(fetchVideo.mock.calls.map(([url]) => url)).toEqual([path, path]);
});

it("uses the selected model's priced options, resets consent, and submits only the option ID", async () => {
  const settings = { ...profile.settings, durationSeconds: 8 };
  const options = [{ id: "default", settings: profile.settings, estimate },
    { id: "long", settings, estimate: { ...estimate, usd: 0.7 } }];
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] }))
    .mockResolvedValueOnce(Response.json({ ...job, settings }, { status: 202 }));
  render(prompt({ ...catalog, profiles: [{ ...profile, options }] }), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  expect(generate()).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Video settings"), { target: { value: "long" } });
  expect(screen.getByText(/Requested estimate: \$0.70/)).toBeVisible();
  expect(generate()).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(JSON.parse(String(fetchVideo.mock.calls[1][1]?.body))).toEqual({
    model: profile.id, optionId: "long", prompt: "A kite",
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
});

it("accepts a member's fixed default profile and submits only the model, prompt and consent", async () => {
  const fixed = { ...profile, options: [{ id: "default", settings: profile.settings, estimate }], controls: {} };
  fetchVideo.mockResolvedValueOnce(Response.json({ ...catalog, profiles: [fixed] }))
    .mockResolvedValueOnce(Response.json({ jobs: [] }))
    .mockResolvedValueOnce(Response.json({ ...job, settings: profile.settings }, { status: 202 }));
  const capability = await videoCapability(new AbortController().signal);
  expect(capability?.profiles).toEqual([fixed]);
  render(prompt(capability!), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  for (const label of ["Video settings", "Duration (seconds)", "Resolution", "Aspect ratio", "Audio",
    "Prompt expansion", "Seed", "Negative prompt"]) {
    expect(screen.queryByLabelText(label)).toBeNull();
  }
  expect(screen.getByText("5s · 480P · Prompt expansion off · Global Standard")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(JSON.parse(String(fetchVideo.mock.calls[2][1]?.body))).toEqual({
    model: profile.id, prompt: "A kite",
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
});

it("prices decimal requested seconds without submitting or granting access to a pending model", async () => {
  const options = ["480P", "768P", "1080P"].map((resolution, index) => ({
    id: index === 0 ? "default" : `size-${index}`,
    settings: { ...profile.settings, resolution },
    durations: { min: 0.92, max: 15, step: 0.01 },
    rate: { ...estimate, usd: [0.05, 0.08, 0.16][index] },
    estimate: { ...estimate, usd: [0.25, 0.4, 0.8][index] },
  }));
  render(prompt({ ...catalog, mode: "off", readAvailable: false, submitAvailable: false,
    profiles: [{ ...profile, submissionAllowed: false, status: "not_issued", options }] }),
  { wrapper: MemoryPreferenceProvider });
  const seconds = screen.getByRole("spinbutton", { name: "Duration (seconds)" });
  expect(seconds).toHaveValue(5);
  fireEvent.change(seconds, { target: { value: "0.92" } });
  expect(screen.getByText(/Requested estimate: \$0\.046 /)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Resolution"), { target: { value: "1080P" } });
  expect(screen.getByText(/Requested estimate: \$0\.1472 /)).toBeVisible();
  fireEvent.change(seconds, { target: { value: "1.151" } });
  expect(seconds).toHaveAttribute("aria-invalid", "true");
  fireEvent.change(seconds, { target: { value: "1.15" } });
  expect(screen.getByText(/Requested estimate: \$0\.184 /)).toBeVisible();
  fireEvent.change(seconds, { target: { value: "15.01" } });
  expect(seconds).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByText(/Requested estimate: Unknown/)).toBeVisible();
  expect(screen.queryByLabelText("Audio")).toBeNull();
  expect(screen.queryByLabelText("Frame rate")).toBeNull();
  expect(generate()).toBeDisabled();
  expect(fetchVideo).not.toHaveBeenCalled();
});

it("uses only offered MiniMax settings, with random or explicit seed and fresh consent", async () => {
  const settings = { ...profile.settings, aspectRatio: "16:9", audio: true };
  const controls = {
    seed: { min: 0, max: 2147483647 }, aspectRatio: ["16:9", "3:4"], audio: [false, true],
    promptExpansion: ["disabled", "balanced", "quality"],
  };
  const options = [{ id: "default", settings, durations: { min: 0.92, max: 15, step: 0.01 },
    rate: { ...estimate, usd: 0.05 }, estimate }];
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] }))
    .mockResolvedValueOnce(Response.json({ ...job, settings: { ...settings, seed: 0 } }, { status: 202 }));
  render(prompt({ ...catalog, profiles: [{ ...profile, settings, controls, options }] }),
    { wrapper: MemoryPreferenceProvider });
  await tick(0);
  expect(screen.getByLabelText("Audio")).toHaveValue("true");
  expect(screen.queryByLabelText("Camera motion")).toBeNull();
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.change(screen.getByLabelText("Prompt expansion"), { target: { value: "quality" } });
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  fireEvent.change(screen.getByLabelText("Aspect ratio"), { target: { value: "3:4" } });
  fireEvent.change(screen.getByLabelText("Audio"), { target: { value: "false" } });
  const seed = screen.getByLabelText("Seed");
  fireEvent.change(seed, { target: { value: "2147483648" } });
  expect(screen.getByRole("checkbox")).toBeDisabled();
  fireEvent.change(seed, { target: { value: "0" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(JSON.parse(String(fetchVideo.mock.calls[1][1]?.body))).toEqual({
    model: profile.id, prompt: "A kite", seed: 0, aspectRatio: "3:4", audio: false, promptExpansion: "quality",
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
  expect(screen.getByText(/Seed 0/)).toBeVisible();
});

it("filters duration by resolution and FPS, never silently changes the request, and keeps Auto unknown", async () => {
  const options = ["720p", "2160p"].flatMap((resolution) => [24, 50].flatMap((fps) => [false, true].map((audio) => ({
    id: resolution === "720p" && fps === 24 && !audio ? "default" : `${resolution}-${fps}-${Number(audio)}`,
    settings: { durationSeconds: 6, resolution, fps, aspectRatio: "16:9", audio, promptExpansion: null },
    durations: { values: [...(resolution === "720p" && fps === 24 ? [6, 8, 10, 12, 14, 16, 18, 20] : [6, 8, 10]), "auto" as const] },
    rate: { ...estimate, usd: resolution === "720p" ? 0.09 : 0.3 }, estimate,
  }))));
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] })).mockResolvedValueOnce(Response.json(job, { status: 202 }));
  const controls = { cameraMotion: ["static", "dolly_in", "focus_shift"] };
  render(prompt({ ...catalog, profiles: [{ ...profile, settings: options[0].settings, options, controls }] }),
    { wrapper: MemoryPreferenceProvider });
  await tick(0);
  const seconds = screen.getByRole("combobox", { name: "Duration (seconds)" });
  fireEvent.change(seconds, { target: { value: "20" } });
  expect(screen.getByText(/Requested estimate: \$1\.80/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.click(screen.getByRole("checkbox"));
  expect(generate()).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Frame rate"), { target: { value: "50" } });
  expect(screen.queryByRole("option", { name: "20" })).toBeNull();
  expect(seconds).toHaveValue("");
  expect(screen.getByRole("checkbox")).not.toBeChecked();
  expect(generate()).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Resolution"), { target: { value: "2160p" } });
  fireEvent.change(screen.getByLabelText("Frame rate"), { target: { value: "24" } });
  expect(screen.queryByRole("option", { name: "20" })).toBeNull();
  fireEvent.change(seconds, { target: { value: "auto" } });
  expect(screen.getByText(/Requested estimate: Unknown/)).toHaveTextContent(/Auto/);
  fireEvent.change(screen.getByLabelText("Camera motion"), { target: { value: "dolly_in" } });
  fireEvent.change(screen.getByLabelText("Audio"), { target: { value: "true" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(JSON.parse(String(fetchVideo.mock.calls[1][1]?.body))).toEqual({
    model: profile.id, optionId: "2160p-24-1", durationSeconds: "auto", cameraMotion: "dolly_in", prompt: "A kite",
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
});

it("bounds Kling guidance and negative text without copying it to a different model or history", async () => {
  const settings = { ...profile.settings, durationSeconds: 3, audio: false, cfgScale: 0.5 };
  const controls = { cfgScale: { min: 0, max: 1 }, negativePrompt: { maxLength: 1000 } };
  const options = [{ id: "default", settings, durations: { values: [3, 4] }, rate: estimate, estimate }];
  const kling = { ...catalog, profiles: [{ ...profile, settings, controls, options }] };
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [] }))
    .mockResolvedValueOnce(Response.json({ ...job, settings: { ...settings, negativePromptProvided: true } },
      { status: 202 }));
  const { rerender } = render(prompt(kling), { wrapper: MemoryPreferenceProvider });
  await tick(0);
  fireEvent.change(screen.getByLabelText("Negative prompt"), { target: { value: "Discard this" } });
  rerender(prompt({ ...catalog, profiles: [{ ...profile, id: "other" }] }));
  expect(screen.queryByLabelText("Negative prompt")).toBeNull();
  rerender(prompt(kling));
  const negative = screen.getByLabelText("Negative prompt");
  expect(negative).toHaveValue("");
  fireEvent.change(screen.getByLabelText("Video prompt"), { target: { value: "A kite" } });
  fireEvent.change(negative, { target: { value: "https://example.invalid" } });
  expect(screen.getByRole("checkbox")).toBeDisabled();
  fireEvent.change(negative, { target: { value: "No lettering" } });
  const scale = screen.getByLabelText("Prompt adherence (CFG)");
  expect(scale).toHaveValue(0.5);
  fireEvent.change(scale, { target: { value: "1.01" } });
  expect(screen.getByRole("checkbox")).toBeDisabled();
  fireEvent.change(scale, { target: { value: "0" } });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(generate());
  await tick(0);
  expect(JSON.parse(String(fetchVideo.mock.calls[1][1]?.body))).toEqual({
    model: profile.id, prompt: "A kite", negativePrompt: "No lettering", cfgScale: 0,
    consent: { version: "notice", nonSensitiveText: true, externalProcessing: true },
  });
  expect(negative).toHaveValue("");
  expect(screen.queryByText("No lettering")).toBeNull();
});

it("preserves the requested duration across aspect and audio changes, and expires the audio rate", async () => {
  const options = ["16:9", "9:16", "1:1"].flatMap((aspectRatio, index) => [false, true].map((audio) => ({
    id: !index && !audio ? "default" : `${index}-${Number(audio)}`,
    settings: { durationSeconds: 3, resolution: null, aspectRatio, audio, promptExpansion: null },
    durations: { values: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15] },
    rate: { ...estimate, usd: audio ? 0.1848 : 0.1232 }, estimate,
  })));
  render(prompt({ ...catalog, profiles: [{ ...profile, settings: options[0].settings, options }] }),
    { wrapper: MemoryPreferenceProvider });
  await tick(0);
  fireEvent.change(screen.getByLabelText("Duration (seconds)"), { target: { value: "15" } });
  expect(screen.getByText(/Requested estimate: \$1\.848 /)).toBeVisible();
  fireEvent.change(screen.getByLabelText("Aspect ratio"), { target: { value: "9:16" } });
  fireEvent.change(screen.getByLabelText("Audio"), { target: { value: "true" } });
  expect(screen.getByLabelText("Duration (seconds)")).toHaveValue("15");
  expect(screen.getByText(/Requested estimate: \$2\.772 /)).toBeVisible();
  expect(screen.queryByLabelText("Resolution")).toBeNull();
  await tick(9000);
  expect(screen.getByText(/Requested estimate: Unknown/)).toBeVisible();
  expect(fetchVideo.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
});

it.each(["found", "foreign", "expired", "mismatched"])("opens only the linked owner's job: %s", async (kind) => {
  const result = { ...job, handle: kind === "mismatched" ? "b".repeat(32) : job.handle };
  fetchVideo.mockResolvedValueOnce(kind === "foreign" || kind === "expired"
    ? new Response("private error", { status: kind === "foreign" ? 404 : 410 }) : Response.json(result));
  render(<LinkedVideo handle={job.handle} />, { wrapper: MemoryPreferenceProvider });
  await tick(10_000);
  expect(fetchVideo.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]))
    .toEqual([[`${path}?poll=false`, "GET"]]);
  expect(Boolean(screen.queryByText(job.fullName))).toBe(kind === "found");
  expect(screen.queryByText(/private error/)).toBeNull();
  if (kind !== "found") expect(screen.getByRole("alert")).toHaveTextContent(/unavailable/i);
});

it.each(["valid", "chunked", "missing", "conflict", "html", "truncated", "overlong", "duplicate", "unverified"] as const)(
  "only loads complete private bytes once and retires the object URL at expiry (%s)", async (kind) => {
  const valid = kind === "valid" || kind === "chunked";
  const length = kind === "truncated" ? "4" : kind === "overlong" ? "2" : kind === "duplicate" ? "3, 3" : "3";
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:synthetic");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  fetchVideo.mockResolvedValueOnce(Response.json({ jobs: [{ ...job, status: "succeeded", clipAvailable: true }] }))
    .mockResolvedValueOnce(new Response(new Uint8Array([1, 2, 3]), {
      status: kind === "unverified" ? 502 : 200,
      headers: { "Content-Type": kind === "html" ? "text/html" : "video/mp4",
        "Cache-Control": "no-store",
        ...(kind === "missing" ? {} : { "X-AI4IA-Video-Bytes": length }),
        ...(kind === "chunked" ? { "Transfer-Encoding": "chunked" } : { "Content-Length": kind === "conflict" ? "9" : length }) },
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
