import { apiFetch } from "./auth";
import { privateVideoBytes } from "./privateVideo";

interface Estimate {
  known: boolean;
  usd: number | null;
  validFrom: string | null;
  validUntil: string | null;
}

export interface VideoSettings {
  durationSeconds: number;
  resolution: string | null;
  aspectRatio: string | null;
  audio: boolean | null;
  promptExpansion: string | null;
}

interface VideoOption {
  id: string;
  settings: VideoSettings;
  estimate: Estimate;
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
  estimate: Estimate;
}

export interface VideoCapability {
  mode: "off" | "read_only" | "paid";
  reason?: string;
  qualificationModel?: string | null;
  qualificationExpiresAt?: string | null;
  submitAvailable: boolean;
  callerMaySubmit: boolean;
  readAvailable: boolean;
  providerNotice: string;
  consentVersion: string;
  maxPromptLength: number;
  profiles: VideoProfile[];
}

export interface VideoJob {
  handle: string;
  qualification?: boolean;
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
  return catalog.qualificationModel == null && catalog.qualificationExpiresAt == null &&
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
  return [`${s.durationSeconds}s`, s.resolution, s.aspectRatio, s.audio != null && (s.audio ? "Audio on" : "Audio off"),
    s.promptExpansion && `Prompt expansion ${s.promptExpansion === "disabled" ? "off" : s.promptExpansion}`]
    .filter(Boolean).join(" · ");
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
  return text.trim().length > 0 && text.length <= Math.min(limit, 1000) &&
    !/[\p{Cc}\p{Cf}\p{Cs}@\\]|<<<|>>>|\/\/|www\.|(?:https?|ftp|file|data|blob|cid|mailto):|%2f|%3a/iu.test(text) &&
    !/[\p{L}\p{N}]\.(?:\p{L}{2,63}|\d{1,3})(?![\p{L}\p{N}_])/u.test(text);
}

const root = "/api/video-jobs";
const options = { cache: "no-store", redirect: "error" } as const;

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
      (p.options !== undefined && (!Array.isArray(p.options) ||
        !p.options.some((option) => option.id === "default") ||
        new Set(p.options.map((option) => option.id)).size !== p.options.length ||
        p.options.some((option) => typeof option.id !== "string" || !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(option.id) ||
          !Number.isInteger(option.settings?.durationSeconds) || !option.estimate))) ||
      (p.dataBoundary !== null && typeof p.dataBoundary !== "string"))) {
    throw new Error("Invalid video options");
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
    (["queued", "in_progress"].includes(job.status) && !Number.isFinite(job.nextPollSeconds))) {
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

export async function submitVideo(model: string, prompt: string, version: string, signal: AbortSignal,
  optionId = "default") {
  const response = await apiFetch(root, {
    ...options, signal, method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model, prompt, ...(optionId === "default" ? {} : { optionId }),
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

export async function videoClip(job: VideoJob, signal: AbortSignal) {
  if (job.status !== "succeeded" || job.clipAvailable !== true) throw new Error("Video held");
  const response = await apiFetch(`${root}/${job.handle}/content`, { ...options, signal });
  return new Blob([await privateVideoBytes(response, "proxy")], { type: "video/mp4" });
}
