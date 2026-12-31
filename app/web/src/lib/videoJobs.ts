import { apiFetch } from "./auth";
import { privateVideoBytes } from "./privateVideo";

export interface Estimate {
  known: boolean;
  usd: number | null;
  validFrom: string | null;
  validUntil: string | null;
}

export type VideoDuration = number | "auto";
type NumberBounds = { min: number; max: number };
export type DurationChoices = (NumberBounds & { step: number }) | { values: VideoDuration[] };

export interface VideoControls {
  aspectRatio?: string[];
  audio?: boolean[];
  promptExpansion?: string[];
  cameraMotion?: string[];
  seed?: NumberBounds;
  cfgScale?: NumberBounds;
  negativePrompt?: { maxLength: number };
}

export interface VideoOverrides {
  durationSeconds?: VideoDuration;
  aspectRatio?: string;
  audio?: boolean;
  promptExpansion?: string;
  cameraMotion?: string;
  seed?: number;
  cfgScale?: number;
  negativePrompt?: string;
}

export interface VideoSettings {
  durationSeconds: VideoDuration;
  resolution: string | null;
  fps?: number | null;
  aspectRatio: string | null;
  audio: boolean | null;
  promptExpansion: string | null;
  seed?: number | null;
  cameraMotion?: string | null;
  cfgScale?: number | null;
  negativePromptProvided?: boolean;
}

export interface VideoDraft {
  model: string;
  fullName: string;
  prompt: string;
  optionId: string;
  settings: VideoSettings;
  negativePrompt?: string | null;
  estimatedUsd: number | null;
  validFrom: string | null;
  validUntil: string | null;
}

export interface VideoOption {
  id: string;
  settings: VideoSettings;
  estimate: Estimate;
  durations?: DurationChoices;
  rate?: Estimate;
  submissionAllowed?: boolean;
}

export interface VideoProfile {
  id: string;
  family: string;
  fullName: string;
  dataBoundary: string | null;
  status: "available" | "held" | "not_issued";
  submissionAllowed: boolean;
  settings: VideoSettings;
  options?: VideoOption[];
  controls?: VideoControls;
  estimate: Estimate;
}

export interface VideoCapability {
  mode: "off" | "read_only" | "paid";
  reason?: string;
  qualificationModel?: string | null;
  qualificationExpiresAt?: string | null;
  qualificationPilot?: VideoQualification;
  submitAvailable: boolean;
  callerMaySubmit: boolean;
  readAvailable: boolean;
  providerNotice: string;
  consentVersion: string;
  maxPromptLength: number;
  profiles: VideoProfile[];
}

export interface VideoQualification {
  phase: "start" | "submit" | "review" | "complete";
  release: string;
  model: string;
  step: number;
  total: number;
  prompt: string;
  expiresAt: string;
  job?: VideoJob;
}

export interface VideoJob {
  handle: string;
  qualification?: boolean;
  requestIds?: { submit: string | null; status: string | null; content: string | null };
  failure?: string | null;
  model: string;
  settings?: VideoSettings | null;
  fullName: string;
  status: "queued" | "in_progress" | "succeeded" | "content_held" | "failed" | "expired" |
    "unknown" | "stopped" | "timed_out";
  deadlineAt: string;
  expiresAt: string;
  nextPollSeconds: number;
  clipAvailable: boolean;
  estimate: Estimate;
}

export function canGenerate(catalog: VideoCapability, profile: VideoProfile) {
  return catalog.qualificationPilot == null && catalog.qualificationModel == null && catalog.qualificationExpiresAt == null &&
    catalog.mode === "paid" && catalog.readAvailable === true &&
    catalog.callerMaySubmit === true && catalog.submitAvailable === true &&
    profile.status === "available" && profile.submissionAllowed === true && Boolean(profile.dataBoundary?.trim());
}

export function videoStatus(catalog: VideoCapability, profile: VideoProfile) {
  if (canGenerate(catalog, profile)) return "Available";
  if (catalog.mode === "read_only") return "Read only";
  return profile.status === "not_issued" ? "Pending" : "On hold";
}

export function settingLabel(s: VideoSettings) {
  return [s.durationSeconds === "auto" ? "Auto duration" : `${s.durationSeconds}s`,
    s.resolution, s.fps && `${s.fps} fps`, s.aspectRatio, s.audio != null && (s.audio ? "Audio on" : "Audio off"),
    s.promptExpansion && `Prompt expansion ${s.promptExpansion === "disabled" ? "off" : s.promptExpansion}`,
    s.seed != null && `Seed ${s.seed}`, s.cameraMotion?.replaceAll("_", " "),
    s.cfgScale != null && `CFG ${s.cfgScale}`, s.negativePromptProvided && "Negative prompt used"]
    .filter(Boolean).join(" · ");
}

export function requestedDuration(text: string, choices: DurationChoices): VideoDuration | null {
  if ("values" in choices) return choices.values.find((value) => String(value) === text) ?? null;
  const seconds = Number(text);
  return text.trim() && Number.isFinite(seconds) && seconds >= choices.min && seconds <= choices.max &&
    choices.step === 0.01 && Number(seconds.toFixed(2)) === seconds ? seconds : null;
}

function validControls(controls: VideoControls, settings: VideoSettings) {
  if (!controls || typeof controls !== "object" || Array.isArray(controls)) return false;
  for (const key of ["aspectRatio", "audio", "promptExpansion", "cameraMotion"] as const) {
    const choices: (string | boolean)[] | undefined = controls[key];
    if (!choices) continue;
    const current = settings[key];
    if (!Array.isArray(choices) || !choices.length || new Set(choices).size !== choices.length ||
      choices.some((value) => key === "audio" ? typeof value !== "boolean" : typeof value !== "string" || !value) ||
      (key !== "cameraMotion" && (current == null || !choices.includes(current)))) return false;
  }
  const { seed, cfgScale, negativePrompt } = controls;
  return (seed === undefined || (seed.min === 0 && seed.max === 2147483647)) &&
    (cfgScale === undefined || (cfgScale.min === 0 && cfgScale.max === 1 && settings.cfgScale != null &&
      Number.isFinite(settings.cfgScale) && settings.cfgScale >= cfgScale.min && settings.cfgScale <= cfgScale.max)) &&
    (negativePrompt === undefined || (Number.isInteger(negativePrompt.maxLength) &&
      negativePrompt.maxLength > 0 && negativePrompt.maxLength <= 1000));
}

function validOption(option: VideoOption): boolean {
  const fixed = option.settings?.durationSeconds;
  if (typeof option.id !== "string" || !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(option.id) || !option.estimate ||
    (option.submissionAllowed !== undefined && typeof option.submissionAllowed !== "boolean") ||
    (option.settings?.fps != null && (!Number.isInteger(option.settings.fps) || option.settings.fps <= 0))) return false;
  const choices = option.durations;
  if (choices === undefined) return Number.isInteger(fixed);
  if (!choices || typeof choices !== "object" || !option.rate) return false;
  if ("values" in choices) {
    return Array.isArray(choices.values) && choices.values.includes(fixed) &&
      new Set(choices.values).size === choices.values.length &&
      choices.values.every((n) => n === "auto" || (Number.isInteger(n) && n > 0));
  }
  return Number.isFinite(choices.min) && Number.isFinite(choices.max) && choices.min > 0 &&
    typeof fixed === "number" && requestedDuration(String(fixed), choices) !== null;
}

export function videoSettings(profile: VideoProfile) {
  return `${settingLabel(profile.settings)} · ${profile.dataBoundary ?? "Scope not confirmed"}`;
}

export function videoEstimate(estimate: Estimate, now: number) {
  if (!estimate.known || estimate.usd == null || !Number.isFinite(estimate.usd) || estimate.usd < 0 ||
    !estimate.validFrom || !estimate.validUntil ||
    !(Date.parse(estimate.validFrom) <= now && now < Date.parse(estimate.validUntil))) return "Unknown";
  return new Intl.NumberFormat("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 6,
  }).format(estimate.usd);
}

export function validVideoPrompt(text: string, limit: number) {
  // Mirror fixed-v1's Unicode word boundaries (JS \b and \d are ASCII).
  return text.length <= Math.min(limit, 1000) && /\P{White_Space}/u.test(text) &&
    !/[\p{Cc}\p{Cf}\p{Cs}@\\]|<<<|>>>|\/\/|www\.|%2f|%3a/iu.test(text) &&
    !/(?<![\p{L}\p{N}_])(?:https?|ftp|f[iİı]le|data|blob|c[iİı]d|ma[iİı]lto):/iu.test(text) &&
    !/[\p{L}\p{N}]\.[\p{L}\p{Nl}\p{No}]{2,63}(?![\p{L}\p{N}_])/u.test(text) &&
    !/(?<![\p{L}\p{N}_])\p{Nd}{1,3}(?:\.\p{Nd}{1,3}){3}(?![\p{L}\p{N}_])/u.test(text);
}

const root = "/api/video-jobs";
const options = { cache: "no-store", redirect: "error" } as const;

export function qualificationProfile(catalog: VideoCapability, pilot: VideoQualification) {
  const profile = catalog.profiles.find((item) => item.id === pilot.model);
  if (catalog.mode !== "paid" || !catalog.readAvailable || !catalog.callerMaySubmit || catalog.submitAvailable !== false ||
    !profile?.dataBoundary || profile.status !== "held" || profile.submissionAllowed !== false ||
    catalog.profiles.some((p) => p.submissionAllowed || p.status === "available") ||
    !["start", "submit", "review", "complete"].includes(pilot.phase) ||
    typeof pilot.release !== "string" || !/^[a-f0-9]{64}$/.test(pilot.release) ||
    pilot.total !== 5 || !Number.isInteger(pilot.step) || pilot.step < 1 || pilot.step > pilot.total ||
    typeof pilot.prompt !== "string" || !validVideoPrompt(pilot.prompt, catalog.maxPromptLength) ||
    !Number.isFinite(Date.parse(pilot.expiresAt)) ||
    (pilot.phase === "submit" ? catalog.qualificationModel !== pilot.model || catalog.qualificationExpiresAt !== pilot.expiresAt
      : catalog.qualificationModel != null || catalog.qualificationExpiresAt != null) ||
    (pilot.phase === "review" ? pilot.job?.qualification !== true || pilot.job.model !== pilot.model : !!pilot.job)) {
    return null;
  }
  return profile;
}

export async function videoCapability(signal: AbortSignal): Promise<VideoCapability | null> {
  const response = await apiFetch(`${root}/capability`, { ...options, signal });
  if (response.status === 404) return null;
  if (response.status !== 200) throw new Error("Video options unavailable");
  const result: VideoCapability = await response.json();
  if (!Array.isArray(result.profiles) || !result.profiles.length || typeof result.consentVersion !== "string" ||
    !result.consentVersion.trim() || typeof result.providerNotice !== "string" || !result.providerNotice.trim() ||
    !Number.isInteger(result.maxPromptLength) || result.maxPromptLength < 1 ||
    new Set(result.profiles.map((p) => p.id)).size !== result.profiles.length ||
    result.profiles.some((p) => typeof p.id !== "string" || !p.id || typeof p.fullName !== "string" ||
      !p.fullName || !Number.isInteger(p.settings?.durationSeconds) || !p.estimate ||
      (p.controls !== undefined && (!p.options?.length || !validControls(p.controls, p.settings))) ||
      (p.options !== undefined && (!Array.isArray(p.options) ||
        !p.options.some((option) => option.id === "default") ||
        new Set(p.options.map((option) => option.id)).size !== p.options.length ||
        p.options.some((option) => !validOption(option)))) ||
      (p.dataBoundary !== null && typeof p.dataBoundary !== "string"))) {
    throw new Error("Invalid video options");
  }
  if (result.qualificationPilot !== undefined) {
    const pilot = result.qualificationPilot;
    if (!pilot || !qualificationProfile(result, pilot)) throw new Error("Invalid video check");
    if (pilot.job) pilot.job = checkedJob(pilot.job, response);
  }
  return result;
}

function checkedJob(job: VideoJob, response: Response, handle?: string): VideoJob {
  if (typeof job.handle !== "string" || !/^[a-f0-9]{32}$/.test(job.handle) || (handle && job.handle !== handle) ||
    typeof job.model !== "string" || typeof job.fullName !== "string" || !job.estimate ||
    !["queued", "in_progress", "succeeded", "content_held", "failed", "expired", "unknown", "stopped",
      "timed_out"].includes(job.status) ||
    !Number.isFinite(Date.parse(job.expiresAt)) ||
    !Number.isFinite(Date.parse(job.deadlineAt)) ||
    (["queued", "in_progress"].includes(job.status) && !Number.isFinite(job.nextPollSeconds)) ||
    (job.qualification === true && (!job.requestIds ||
      Object.keys(job.requestIds).length !== 3 ||
      [job.requestIds.submit, job.requestIds.status, job.requestIds.content].some(
        (id) => id !== null && (typeof id !== "string" || !/^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i.test(id)),
      )))) {
    throw new Error("Invalid video job");
  }
  const retry = Number(response.headers.get("Retry-After"));
  return Number.isFinite(retry) && retry > job.nextPollSeconds ? { ...job, nextPollSeconds: retry } : job;
}

export async function videoJobs(signal: AbortSignal): Promise<VideoJob[]> {
  const response = await apiFetch(root, { ...options, signal });
  if (response.status !== 200) throw new Error("Video history unavailable");
  const { jobs }: { jobs: VideoJob[] } = await response.json();
  return jobs.map((job) => checkedJob(job, response));
}

export async function linkedVideoJob(handle: string, signal: AbortSignal) {
  if (!/^[a-f0-9]{32}$/.test(handle)) throw new Error("Invalid video handle");
  const response = await apiFetch(`${root}/${handle}?poll=false`, { ...options, signal });
  if (response.status !== 200) throw new Error("Private video unavailable");
  return checkedJob(await response.json(), response, handle);
}

export class VideoRejected extends Error {}

export async function qualificationAction(catalog: VideoCapability, signal: AbortSignal, played?: {
  job: VideoJob; sha256: string;
}) {
  const pilot = catalog.qualificationPilot;
  if (!pilot || !qualificationProfile(catalog, pilot) || Date.now() >= Date.parse(pilot.expiresAt)) {
    throw new Error("Video check unavailable");
  }
  const { release, model, prompt, phase } = pilot;
  let path: string;
  let body: object;
  if (phase === "start") {
    path = "qualification/start";
    body = { release, open: true };
  } else if (phase === "submit") {
    path = "qualify";
    body = { release, model, prompt, consent: {
      version: catalog.consentVersion, nonSensitiveText: true, externalProcessing: true,
    } };
  } else if (phase === "review" && played && played.job.handle === pilot.job?.handle &&
      played.job.qualification === true && played.job.model === model && played.job.status === "succeeded" &&
      played.job.clipAvailable && played.job.requestIds?.submit && played.job.requestIds.status &&
      played.job.requestIds.content && /^[a-f0-9]{64}$/.test(played.sha256)) {
    path = `${played.job.handle}/accept-playback`;
    body = { release, played: true, sha256: played.sha256, requestIds: played.job.requestIds };
  } else {
    throw new Error("Video playback unconfirmed");
  }
  const response = await apiFetch(`${root}/${path}`, {
    ...options, signal, method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (phase === "submit" && response.status === 202) {
    const job = checkedJob(await response.json(), response);
    if (job.model === model && job.qualification === true) return;
  } else if (phase !== "submit" && response.status === 204) return;
  throw new Error("Video check not confirmed");
}

export async function submitVideo(model: string, prompt: string, version: string, signal: AbortSignal,
  optionId = "default", overrides: VideoOverrides = {}) {
  const response = await apiFetch(root, {
    ...options, signal, method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model, prompt, ...overrides, ...(optionId === "default" ? {} : { optionId }),
      consent: { version, nonSensitiveText: true, externalProcessing: true } }),
  });
  if ([400, 403, 404, 409, 422, 429].includes(response.status)) {
    const error = await response.json();
    const reasons: Record<string, string> = {
      consent_required: "Review the updated terms and confirm consent.",
      invalid_prompt: "Use plain, non-sensitive text without links or references.",
      unavailable: "This video model is unavailable.",
      not_pilot: "Video generation is not enabled for your account.",
      profile_held: "Generation is on hold for this model.",
      allowance_exhausted: "The generation allowance for this model has been used.",
      policy_held: "This model is no longer authorized for this request.",
      invalid_settings: "The settings for this model have changed. Review the new options.",
    };
    const code = error?.detail?.code;
    if (Object.hasOwn(reasons, code)) throw new VideoRejected(reasons[code]);
  }
  if (response.status !== 202) throw new Error("Video submission not confirmed");
  const job = checkedJob(await response.json(), response);
  if (job.model !== model || job.qualification === true) throw new Error("Unexpected video job");
  return job;
}

export async function readVideoJob(job: VideoJob, stop: boolean, signal: AbortSignal) {
  const path = `${root}/${job.handle}${stop ? "/stop-waiting" : ""}`;
  const response = await apiFetch(path, { ...options, signal, method: stop ? "POST" : "GET" });
  if (response.status === 410) return { ...job, status: "expired" as const, clipAvailable: false };
  if (response.status !== 200) throw new Error("Video status unavailable");
  const next = checkedJob(await response.json(), response, job.handle);
  if (next.model !== job.model || next.qualification !== job.qualification) throw new Error("Unexpected video job");
  return next;
}

export async function videoClipBytes(job: VideoJob, signal: AbortSignal) {
  if (job.status !== "succeeded" || job.clipAvailable !== true) throw new Error("Video held");
  const response = await apiFetch(`${root}/${job.handle}/content`, { ...options, signal });
  return privateVideoBytes(response, "proxy");
}
