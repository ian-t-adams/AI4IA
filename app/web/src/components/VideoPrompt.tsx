"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  canGenerate, linkedVideoJob, readVideoJob, requestedDuration, settingLabel, submitVideo, validVideoPrompt,
  qualificationAction, qualificationProfile, videoCapability, videoClipBytes, videoEstimate,
  videoJobs, VideoRejected, videoSettings, videoStatus, type Estimate, type VideoCapability,
  type VideoControls as Controls, type VideoDuration, type VideoJob, type VideoOption, type VideoOverrides,
  type VideoDraft, type VideoQualification,
} from "@/lib/videoJobs";
import { useCurrentOwner, type CurrentOwner } from "./MemoryPreferenceProvider";

export function useVideoCatalog(owner: CurrentOwner, isolated: boolean) {
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((n) => n + 1), []);
  const [result, setResult] = useState<{ owner: CurrentOwner; catalog: VideoCapability | null; failed: boolean }>();
  useEffect(() => {
    if (isolated || !owner.isCurrent()) return;
    const request = new AbortController();
    const publish = (catalog: VideoCapability | null, failed: boolean) => {
      if (request.signal.aborted || !owner.isCurrent()) return;
      setResult((last) => {
        if (failed && last?.owner === owner && last.catalog) {
          return { owner, catalog: { ...last.catalog, submitAvailable: false, callerMaySubmit: false,
            qualificationPilot: undefined, qualificationModel: null, qualificationExpiresAt: null }, failed };
        }
        return { owner, catalog, failed };
      });
    };
    videoCapability(request.signal).then((catalog) => publish(catalog, false), () => publish(null, true));
    return () => request.abort();
  }, [owner, isolated, revision]);
  const current = !isolated && result?.owner === owner ? result : null;
  return { catalog: current?.catalog ?? null, failed: current?.failed ?? false, refresh };
}

function RequestedEstimate({ estimate, rate, duration }: {
  estimate: Estimate; rate?: Estimate; duration?: VideoDuration | null;
}) {
  const [now, setNow] = useState(Date.now);
  const price = rate ?? estimate;
  useEffect(() => {
    if (!price.validUntil || !price.known) return;
    const remaining = Date.parse(price.validUntil) - now;
    if (remaining > 0) {
      const timer = setTimeout(() => setNow(Date.now()), Math.min(remaining, 2_147_483_647));
      return () => clearTimeout(timer);
    }
  }, [price, now]);
  const total = rate ? {
    ...rate, usd: duration == null || duration === "auto" || rate.usd === null ? null : duration * rate.usd,
  } : estimate;
  const perSecond = rate && videoEstimate(rate, now);
  return <span>Requested estimate: {videoEstimate(total, now)}
    {duration === "auto" && " · Auto selects the duration"}
    {perSecond && perSecond !== "Unknown" && ` · ${perSecond}/s`} · Actual cost unknown</span>;
}

const settingFields = [
  ["resolution", "Resolution"], ["fps", "Frame rate"], ["aspectRatio", "Aspect ratio"], ["audio", "Audio"],
] as const;

const optionalFields = [
  ["aspectRatio", "Aspect ratio"], ["audio", "Audio"],
  ["promptExpansion", "Prompt expansion"], ["cameraMotion", "Camera motion"],
] as const;
type Draft = Partial<Record<keyof Controls, string>>;

function draftControls(prefill: VideoDraft | undefined, controls: Controls | undefined): Draft {
  const result: Draft = {};
  if (!prefill || !controls) return result;
  for (const key of Object.keys(controls) as (keyof Controls)[]) {
    const value = key === "negativePrompt" ? prefill.negativePrompt : prefill.settings[key];
    if (value != null) result[key] = String(value);
  }
  return result;
}

export function VideoDraftCard({ draft, catalog, open, disabled }: {
  draft: VideoDraft; catalog: VideoCapability | null; open: () => void; disabled: boolean;
}) {
  const profile = catalog?.profiles.find((item) => item.id === draft.model);
  const available = catalog && profile && canGenerate(catalog, profile) &&
    profile.options?.some((item) => item.id === draft.optionId && item.submissionAllowed !== false);
  return <section className="video-prompt" aria-label="Video draft">
    <div className="video-details">
      <strong>Video draft · {draft.fullName}</strong>
      <span>{draft.prompt}</span>
      {draft.negativePrompt && <span>Negative prompt: {draft.negativePrompt}</span>}
      <span>{settingLabel(draft.settings)}</span>
      <RequestedEstimate estimate={{
        known: draft.estimatedUsd != null, usd: draft.estimatedUsd,
        validFrom: draft.validFrom, validUntil: draft.validUntil,
      }} />
      <span>Nothing submitted. Review the prompt, settings and Fal processing notice before generating.</span>
    </div>
    {available ? <button type="button" className="btn" disabled={disabled} onClick={open}>
      Review in Video
    </button> : <span>Video generation is unavailable.</span>}
  </section>;
}

function VideoControls({ options, selected, seconds, disabled, change, controls, draft, edit, seedInvalid, cfgInvalid }: {
  options: VideoOption[]; selected: VideoOption; seconds: string; disabled: boolean;
  change: (option: VideoOption, seconds: string) => void;
  controls?: Controls; draft: Draft; edit: (name: keyof Controls, value: string) => void;
  seedInvalid: boolean; cfgInvalid: boolean;
}) {
  const durations = selected.durations;
  if (!durations) return null;
  const invalid = requestedDuration(seconds, durations) === null;
  return <>
    {settingFields.map(([key, label]) => {
      // Only vary one field at a time within the server's reviewed combinations.
      const matches = options.filter((row) => settingFields.every(([other]) =>
        other === key || row.settings[other] === selected.settings[other]));
      if (matches.length < 2) return null;
      return <label key={key}>{label}
        <select className="field-control" value={String(selected.settings[key])} disabled={disabled}
          onChange={(event) => {
            const next = matches.find((row) => String(row.settings[key]) === event.target.value);
            if (!next?.durations) return;
            change(next, requestedDuration(seconds, next.durations) === null ? "" : seconds);
          }}>
          {matches.map((row) => {
            const value = row.settings[key];
            return <option key={row.id} value={String(value)}>
              {value == null ? "Default" : typeof value === "boolean" ? (value ? "On" : "Off")
                : key === "fps" ? `${value} fps` : value}
            </option>;
          })}
        </select>
      </label>;
    })}
    <label>Duration (seconds)
      {"values" in durations ? (
        <select className="field-control" value={seconds} disabled={disabled} aria-invalid={invalid}
          onChange={(event) => change(selected, event.target.value)}>
          {invalid && <option disabled value="">Choose duration</option>}
          {durations.values.map((value) =>
            <option key={value} value={value}>{value === "auto" ? "Auto" : value}</option>)}
        </select>
      ) : (
        <input className="field-control" type="number" inputMode="decimal" step={durations.step}
          min={durations.min} max={durations.max} value={seconds} disabled={disabled} aria-invalid={invalid}
          onChange={(event) => change(selected, event.target.value)} />
      )}
    </label>
    {optionalFields.map(([key, label]) => {
      const values = controls?.[key];
      if (!values) return null;
      return <label key={key}>{label}
        <select className="field-control" value={draft[key] ?? String(selected.settings[key] ?? "")}
          disabled={disabled} onChange={(event) => edit(key, event.target.value)}>
          {key === "cameraMotion" && <option value="">Automatic</option>}
          {values.map((value) => <option key={String(value)} value={String(value)}>
            {typeof value === "boolean" ? (value ? "On" : "Off")
              : value[0].toUpperCase() + value.slice(1).replaceAll("_", " ")}
          </option>)}
        </select>
      </label>;
    })}
    {controls?.seed && <label>Seed
      <input className="field-control" type="text" inputMode="numeric" placeholder="Random"
        value={draft.seed ?? ""} disabled={disabled} aria-invalid={seedInvalid}
        onChange={(event) => edit("seed", event.target.value)} />
    </label>}
    {controls?.cfgScale && <label>Prompt adherence (CFG)
      <input className="field-control" type="number" inputMode="decimal" step="any"
        min={controls.cfgScale.min} max={controls.cfgScale.max} value={draft.cfgScale ?? selected.settings.cfgScale ?? ""}
        disabled={disabled} aria-invalid={cfgInvalid} onChange={(event) => edit("cfgScale", event.target.value)} />
    </label>}
    {invalid && <span role="alert">{"values" in durations
      ? "Choose a duration supported by this resolution and frame rate."
      : `Enter ${durations.min} to ${durations.max} seconds with at most two decimal places.`}</span>}
    {controls?.seed && seedInvalid && <span role="alert">
      Enter a whole number from {controls.seed.min} to {controls.seed.max}, or leave it blank for a random seed.
    </span>}
    {controls?.cfgScale && cfgInvalid && <span role="alert">
      Enter a value from {controls.cfgScale.min} to {controls.cfgScale.max}.
    </span>}
  </>;
}

const statusLabels = {
  queued: "Queued", in_progress: "Generating", succeeded: "Generated",
  content_held: "Generated · Clip unavailable pending verification", failed: "Generation failed",
  expired: "Expired", unknown: "Outcome unknown. You may still be charged. Nothing was resubmitted.",
  stopped: "Stopped waiting. Generation and billing may continue.",
  timed_out: "Wait timed out. Generation and billing may continue.",
};

function jobStatusLabel(job: VideoJob) {
  if (job.failure === "video_content_unverified") {
    return "Clip verification failed. You may still be charged. Nothing was retried.";
  }
  if (job.qualification && job.status === "content_held") {
    return "Clip unavailable. You may still be charged. This check has stopped.";
  }
  return statusLabels[job.status] ?? statusLabels.unknown;
}

function PrivateClip({ job, confirm, disabled }: {
  job: VideoJob; confirm?: (sha256: string) => void; disabled?: boolean;
}) {
  const owner = useCurrentOwner();
  const request = useRef<{ controller: AbortController; url?: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [url, setUrl] = useState<string>();
  const [failed, setFailed] = useState(false);
  const [digest, setDigest] = useState("");
  const [played, setPlayed] = useState(false);
  useLayoutEffect(() => () => {
    request.current?.controller.abort();
    if (request.current?.url) URL.revokeObjectURL(request.current.url);
  }, [owner]);
  async function load() {
    if (request.current || !owner.isCurrent()) return;
    const controller = new AbortController();
    request.current = { controller };
    setLoading(true);
    try {
      const bytes = await videoClipBytes(job, AbortSignal.any([controller.signal, AbortSignal.timeout(120_000)]));
      const hash = confirm ? new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)) : null;
      if (!controller.signal.aborted && owner.isCurrent() && Date.now() < Date.parse(job.expiresAt)) {
        if (hash) setDigest(Array.from(hash, (b) => b.toString(16).padStart(2, "0")).join(""));
        request.current.url = URL.createObjectURL(new Blob([bytes], { type: "video/mp4" }));
        setUrl(request.current.url);
      }
    } catch {
      if (!controller.signal.aborted && owner.isCurrent()) setFailed(true);
    }
  }
  if (failed) return <span role="alert">Clip unavailable. Nothing was retried.</span>;
  if (!url) return <button className="btn" type="button" disabled={disabled || loading} onClick={load}>
    {loading ? "Loading clip…" : "Load private clip"}
  </button>;
  return <>
    <video controls playsInline src={url} aria-label={`Generated video: ${job.fullName}`}
      onEnded={() => setPlayed(true)}
      onError={() => { URL.revokeObjectURL(url); setFailed(true); }} />
    <a download="generated-video.mp4" href={url}>Download MP4</a>
    {confirm && <>
      <span>Play the clip to the end, then confirm that it worked. This won&apos;t generate another video.</span>
      <button className="btn btn-primary" type="button" disabled={!played || !digest || disabled}
        onClick={() => confirm(digest)}>Confirm playback</button>
    </>}
  </>;
}

function JobStatus({ initial, linked = false }: { initial: VideoJob; linked?: boolean }) {
  const owner = useCurrentOwner();
  const [job, setJob] = useState(initial);
  const [stopping, setStopping] = useState(false);
  const [expired, setExpired] = useState(false);
  const [deadline] = useState(() => Math.min(Date.parse(initial.deadlineAt), Date.now() + 600_000));
  const waiting = !linked && !expired && (job.status === "queued" || job.status === "in_progress");
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(initial.expiresAt) - Date.now()));
    return () => clearTimeout(timer);
  }, [initial.expiresAt]);
  useEffect(() => {
    if (!waiting || !owner.isCurrent()) return;
    const request = new AbortController();
    const current = () => !request.signal.aborted && owner.isCurrent();
    const timeout = () => {
      if (!current()) return;
      request.abort();
      setJob({ ...job, status: "timed_out" });
    };
    const limit = setTimeout(timeout, Math.max(0, deadline - Date.now()));
    const poll = setTimeout(() => {
      if (!current()) return;
      if (Date.now() >= deadline) return timeout();
      readVideoJob(job, stopping, request.signal).then((next) => {
        if (current()) setJob(stopping && ["queued", "in_progress"].includes(next.status)
          ? { ...next, status: "unknown" } : next);
      }, () => {
        if (current()) setJob({ ...job, status: "unknown" });
      });
    }, stopping ? 0 : Math.min(600_000, Math.max(5, job.nextPollSeconds) * 1000));
    return () => {
      request.abort();
      clearTimeout(limit);
      clearTimeout(poll);
    };
  }, [waiting, owner, deadline, job, stopping]);
  if (expired) return linked ? <p role="alert">This video has expired.</p> : null;
  return <div className="video-job">
    <strong>{job.fullName}</strong>
    {job.settings && <span>{settingLabel(job.settings)}</span>}
    <span role="status">{jobStatusLabel(job)}</span>
    <RequestedEstimate estimate={job.estimate} />
    {waiting && <div className="task-actions">
      <button type="button" className="btn" disabled={stopping} onClick={() => setStopping(true)}>Stop waiting</button>
      <span>This will not cancel generation or charges.</span>
    </div>}
    {job.status === "succeeded" && (job.clipAvailable === true
      ? <PrivateClip job={job} /> : <span>Clip unavailable pending verification</span>)}
    {!linked && <a href={`#/video/${job.handle}`}>Open private job</a>}
  </div>;
}

export function LinkedVideo({ handle }: { handle: string }) {
  const owner = useCurrentOwner();
  const [job, setJob] = useState<VideoJob | null>();
  useEffect(() => {
    if (!owner.isCurrent()) return;
    const request = new AbortController();
    const settle = (result: VideoJob | null) => {
      if (!request.signal.aborted && owner.isCurrent()) setJob(result);
    };
    linkedVideoJob(handle, request.signal).then(settle, () => settle(null));
    return () => request.abort();
  }, [handle, owner]);
  if (job === undefined) return <p role="status">Loading private video…</p>;
  if (!job) return <p role="alert">This video is unavailable or has expired.</p>;
  return <JobStatus initial={job} linked />;
}

function FalNotice({ notice }: { notice: string }) {
  return <div id="video-notice">{notice} <a href="https://fal.ai/legal"
    target="_blank" rel="noopener noreferrer">Fal terms</a> apply. Microsoft customer agreements, the DPA and
    Microsoft certifications do not cover this processing. No chat history, files or tools are included.
    {" "}Generation may incur charges, even if the clip is unavailable.</div>;
}

interface PromptProps {
  catalog: VideoCapability;
  prefill?: VideoDraft;
  onSubmit?: () => void;
  selected?: string;
  choose: (id: string) => void;
  busy: boolean;
  refresh: () => void;
}

function Qualification({ catalog, pilot, busy, refresh }: PromptProps & { pilot: VideoQualification }) {
  const owner = useCurrentOwner();
  const profile = qualificationProfile(catalog, pilot);
  const [job, setJob] = useState(pilot.job);
  const [consent, setConsent] = useState(false);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const [canCheck, setCanCheck] = useState(false);
  const [now, setNow] = useState(Date.now);
  const request = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => request.current?.abort(), [owner]);
  const until = Math.min(Date.parse(pilot.expiresAt), job ? Date.parse(job.expiresAt) : Infinity,
    profile?.estimate.validUntil ? Date.parse(profile.estimate.validUntil) : Infinity);
  const waiting = job?.status === "queued" || job?.status === "in_progress";
  useEffect(() => {
    const timer = setTimeout(() => setNow(Date.now()), Math.max(0, until - Date.now()));
    return () => clearTimeout(timer);
  }, [until]);
  useEffect(() => {
    if (!waiting || !job) return;
    const timer = setTimeout(() => setCanCheck(true), Math.max(5, job.nextPollSeconds) * 1000);
    return () => clearTimeout(timer);
  }, [job, waiting]);
  const locked = pending || busy || failed;
  async function act(action: "check" | "advance", sha256?: string) {
    if (locked || request.current || !owner.isCurrent() || Date.now() >= until) return;
    if (pilot.phase === "submit" && !consent) return;
    const controller = new AbortController();
    request.current = controller;
    const current = () => !controller.signal.aborted && owner.isCurrent();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(120_000)]);
    setPending(true);
    setConsent(false);
    try {
      if (action === "check" && job && canCheck) {
        const next = await readVideoJob(job, false, signal);
        if (current()) {
          setCanCheck(false);
          setJob(next);
          setPending(false);
          request.current = null;
        }
      } else {
        await qualificationAction(catalog, signal, job && sha256 ? { job, sha256 } : undefined);
        if (current()) refresh();
      }
    } catch {
      if (current()) {
        setFailed(true);
        setPending(false);
      }
    }
  }
  if (!profile || !(now < until) || videoEstimate(profile.estimate, now) === "Unknown") {
    return <p role="status">This video check is no longer available.</p>;
  }
  if (pilot.phase === "complete") return <p role="status">Playback confirmed for all five models.</p>;
  return <section className="video-prompt" aria-label="Video checks">
    <div className="video-details">
      <strong>{profile.fullName} · Check {pilot.step} of {pilot.total}</strong>
      <span>{videoSettings(profile)}</span>
      <span>{pilot.prompt}</span>
      <RequestedEstimate estimate={profile.estimate} />
      <span>Checks close at <time dateTime={pilot.expiresAt}>{new Date(pilot.expiresAt).toLocaleTimeString()}</time>.</span>
    </div>
    {pilot.phase === "start" && <div className="task-actions">
      <button className="btn btn-primary" type="button" disabled={locked} onClick={() => act("advance")}>
        Start video checks
      </button>
      <span>One test per model. Starting opens the first check without generating a video.</span>
    </div>}
    {pilot.phase === "submit" && <div className="video-controls">
      <FalNotice notice={catalog.providerNotice} />
      <div className="task-actions">
        <label><input type="checkbox" checked={consent} disabled={locked}
          onChange={(event) => setConsent(event.target.checked)} />
          I confirm this text is non-sensitive and agree to Fal processing it for this generation.</label>
        <button className="btn btn-primary" type="button" disabled={!consent || locked}
          onClick={() => act("advance")}>Generate test video</button>
      </div>
    </div>}
    {job && <div className="video-job">
      <span role="status">{jobStatusLabel(job)}</span>
      {waiting && <>
        <span>Checking status retrieves the finished clip once for private playback.</span>
        <button className="btn" type="button" disabled={locked || !canCheck} onClick={() => act("check")}>
          Check status
        </button>
      </>}
      {job.status === "succeeded" && job.clipAvailable && <PrivateClip job={job} disabled={locked}
        confirm={(hash) => void act("advance", hash)} />}
      {job.requestIds && <details>
        <summary>Gateway request IDs</summary>
        <div>Submit: {job.requestIds.submit ?? "Unknown"}</div>
        <div>Status: {job.requestIds.status ?? "Unknown"}</div>
        <div>Content: {job.requestIds.content ?? "Unknown"}</div>
      </details>}
    </div>}
    {pending && <span role="status">Updating video check…</span>}
    {failed && <span role="alert">Action not confirmed. Nothing was retried. Check the recorded status before continuing.</span>}
    {failed && <button className="btn" type="button" onClick={refresh}>Refresh recorded status</button>}
  </section>;
}

export function VideoPrompt(props: PromptProps) {
  const pilot = props.catalog.qualificationPilot;
  return pilot
    ? <Qualification key={`${pilot.release}:${pilot.model}:${pilot.phase}:${pilot.job?.handle ?? ""}:${pilot.job?.status ?? ""}`}
        {...props} pilot={pilot} />
    : <Generation {...props} />;
}

function Generation({ catalog, selected, choose, busy, refresh, prefill, onSubmit }: PromptProps) {
  const owner = useCurrentOwner();
  const profile = catalog.profiles.find((p) => p.id === selected) ?? catalog.profiles[0];
  const initial = prefill?.model === profile.id && profile.options?.some((o) => o.id === prefill.optionId)
    ? prefill : undefined;
  const [prompt, setPrompt] = useState(initial?.prompt ?? "");
  const [consent, setConsent] = useState(false);
  const [optionId, setOptionId] = useState(initial?.optionId ?? "default");
  const [seconds, setSeconds] = useState(String(initial?.settings.durationSeconds ?? profile.settings.durationSeconds));
  const [draft, setDraft] = useState<Draft>(() => draftControls(initial, profile.controls));
  const [previous, setPrevious] = useState({ profile, catalog });
  if (previous.profile !== profile || previous.catalog !== catalog) {
    setPrevious({ profile, catalog });
    if (previous.profile.id !== profile.id || !profile.options?.some((row) => row.id === optionId)) {
      setOptionId("default");
      setSeconds(String(profile.settings.durationSeconds));
    }
    if (previous.profile !== profile) setDraft({});
    setConsent(false);
  }
  const option = profile.options?.find((item) => item.id === optionId);
  const duration = option?.durations ? requestedDuration(seconds, option.durations) : undefined;
  const controls = profile.controls;
  const seed = draft.seed ? Number(draft.seed) : undefined;
  const seedInvalid = seed !== undefined && (!controls?.seed || !/^\d+$/.test(draft.seed ?? "") ||
    !Number.isInteger(seed) || seed < controls.seed.min || seed > controls.seed.max);
  const cfg = draft.cfgScale === undefined ? undefined : Number(draft.cfgScale);
  const cfgInvalid = cfg !== undefined && (!controls?.cfgScale || !draft.cfgScale || !Number.isFinite(cfg) ||
    cfg < controls.cfgScale.min || cfg > controls.cfgScale.max);
  const negativeInvalid = Boolean(draft.negativePrompt && (!controls?.negativePrompt ||
    !validVideoPrompt(draft.negativePrompt, controls.negativePrompt.maxLength)));
  const edit = (key: keyof Controls, value: string) => {
    setDraft((current) => ({ ...current, [key]: value }));
    setConsent(false);
  };
  const change = (next: VideoOption, seconds: string) => {
    setOptionId(next.id);
    setSeconds(seconds);
    setConsent(false);
  };
  const [jobs, setJobs] = useState<VideoJob[]>([]);
  const [historyFailed, setHistoryFailed] = useState(false);
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [submittedCatalog, setSubmittedCatalog] = useState<VideoCapability>();
  const submission = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => submission.current?.abort(), [owner]);
  useEffect(() => {
    if (!catalog.readAvailable || !owner.isCurrent()) return;
    const request = new AbortController();
    videoJobs(request.signal).then((recent) => {
      if (!request.signal.aborted && owner.isCurrent()) {
        setJobs((current) => [...current, ...recent.filter((j) =>
          !j.qualification && !current.some((c) => c.handle === j.handle))]);
      }
    }, () => {
      if (!request.signal.aborted && owner.isCurrent()) setHistoryFailed(true);
    });
    return () => request.abort();
  }, [catalog.readAvailable, owner]);
  const allowed = canGenerate(catalog, profile) && submittedCatalog !== catalog && option?.submissionAllowed !== false &&
    (profile.options === undefined || option !== undefined);
  const valid = validVideoPrompt(prompt, catalog.maxPromptLength);
  const canConfirm = allowed && !busy && !sending && valid && duration !== null &&
    !seedInvalid && !cfgInvalid && !negativeInvalid;
  const ready = canConfirm && consent;
  async function generate() {
    if (!ready || submission.current || !owner.isCurrent() || duration === null) return;
    const request = new AbortController();
    submission.current = request;
    const current = () => !request.signal.aborted && owner.isCurrent();
    setSending(true);
    setSubmittedCatalog(catalog);
    if (prefill) onSubmit?.();
    setConsent(false);
    setMessage("");
    setPrompt("");
    setDraft((current) => ({ ...current, negativePrompt: "" }));
    try {
      const signal = AbortSignal.any([request.signal, AbortSignal.timeout(90_000)]);
      const settings = option?.settings ?? profile.settings;
      const overrides: VideoOverrides = {
        durationSeconds: duration === settings.durationSeconds ? undefined : duration,
        aspectRatio: draft.aspectRatio === settings.aspectRatio ? undefined : draft.aspectRatio,
        audio: draft.audio == null || draft.audio === String(settings.audio) ? undefined : draft.audio === "true",
        promptExpansion: draft.promptExpansion === settings.promptExpansion ? undefined : draft.promptExpansion,
        cameraMotion: draft.cameraMotion || undefined,
        seed, cfgScale: cfg === settings.cfgScale ? undefined : cfg,
        negativePrompt: draft.negativePrompt || undefined,
      };
      const job = await submitVideo(profile.id, prompt, catalog.consentVersion, signal, optionId, overrides);
      if (current()) setJobs((items) => [job, ...items.filter((item) => item.handle !== job.handle)]);
    } catch (error) {
      if (current()) setMessage(error instanceof VideoRejected ? error.message
        : "Outcome unknown. You may still be charged. Check recent jobs before starting another. Nothing was resubmitted.");
    } finally {
      if (current()) {
        submission.current = null;
        setSending(false);
        refresh();
      }
    }
  }
  return <section className="video-prompt" aria-label="Create video">
    <div className="task-fields">
      <label>Video model
        <select className="field-control" value={profile.id} disabled={busy || sending}
          onChange={(event) => choose(event.target.value)}>
          {catalog.profiles.map((p) => <option key={p.id} value={p.id}>{p.fullName} · {videoStatus(catalog, p)}</option>)}
        </select>
      </label>
      {profile.options && option?.durations ? (
        <VideoControls options={profile.options} selected={option} seconds={seconds}
          disabled={busy || sending} change={change} controls={controls} draft={draft} edit={edit}
          seedInvalid={seedInvalid} cfgInvalid={cfgInvalid} />
      ) : profile.options && profile.options.length > 1 && <label>Video settings
        <select className="field-control" value={optionId} disabled={busy || sending}
          onChange={(event) => { setOptionId(event.target.value); setConsent(false); }}>
          {profile.options.map((item) => <option key={item.id} value={item.id}>
            {settingLabel(item.settings)}
          </option>)}
        </select>
      </label>}
    </div>
    <div className="video-details" aria-live="polite">
      <span>{option?.durations || (profile.options && profile.options.length > 1)
        ? profile.dataBoundary : videoSettings(profile)}</span>
      <RequestedEstimate key={`${profile.id}:${optionId}`} estimate={option?.estimate ?? profile.estimate}
        rate={option?.rate} duration={duration} />
    </div>
    {!allowed && !sending && <span role="status">{submittedCatalog === catalog ? "Updating video availability…"
      : catalog.mode === "read_only" ? "Read only. You can check existing jobs."
      : catalog.reason === "entitlement_limited" ? "Your usage limit currently prevents generation."
      : catalog.mode === "paid" && !catalog.callerMaySubmit ? "Video generation is not enabled for your account."
      : "Generation is not enabled for this model."}</span>}
    {!allowed && !sending && catalog.mode === "paid" && <div className="task-actions">
      <button type="button" className="btn" disabled={busy} onClick={refresh}>Check availability</button>
    </div>}
    <div className="composer-card">
      <textarea className="composer-textarea" rows={2} aria-label="Video prompt" aria-describedby="video-notice"
        placeholder="Describe a scene using non-sensitive text only" disabled={!allowed || sending || busy}
        value={prompt} maxLength={Math.min(1000, catalog.maxPromptLength)}
        onChange={(event) => { setPrompt(event.target.value); setConsent(false); }} />
      {controls?.negativePrompt && <label className="video-negative">Negative prompt
        <input className="field-control" type="text" placeholder="What to leave out (optional)"
          value={draft.negativePrompt ?? ""} maxLength={controls.negativePrompt.maxLength}
          aria-invalid={negativeInvalid} aria-describedby="video-notice" disabled={!allowed || sending || busy}
          onChange={(event) => edit("negativePrompt", event.target.value)} />
      </label>}
      <div className="video-controls">
        <FalNotice notice={catalog.providerNotice} />
        {((prompt && !valid) || negativeInvalid) &&
          <span role="alert">Use one line of plain text without links, @ mentions or references.</span>}
        <div className="task-actions">
          <label><input type="checkbox" checked={allowed && consent}
            disabled={!canConfirm}
            onChange={(event) => setConsent(event.target.checked)} />
            I confirm this text is non-sensitive and agree to Fal processing it for this generation.</label>
          <button type="button" className="btn btn-primary" disabled={!ready} onClick={generate}>
            {sending ? "Submitting…" : "Generate video"}
          </button>
        </div>
      </div>
    </div>
    {message && <span role="alert">{message}</span>}
    {historyFailed && <span role="alert">Recent video jobs could not be loaded.</span>}
    {catalog.readAvailable && jobs.map((job) => <JobStatus key={job.handle} initial={job} />)}
  </section>;
}
