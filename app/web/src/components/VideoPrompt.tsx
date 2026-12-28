"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  canGenerate, linkedVideoJob, readVideoJob, requestedDuration, settingLabel, submitVideo, validVideoPrompt,
  videoCapability, videoClip, videoEstimate,
  videoJobs, VideoRejected, videoSettings, videoStatus, type Estimate, type VideoCapability,
  type VideoControls as Controls, type VideoDuration, type VideoJob, type VideoOption, type VideoOverrides,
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
            qualificationModel: null, qualificationExpiresAt: null }, failed };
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

function PrivateClip({ job }: { job: VideoJob }) {
  const owner = useCurrentOwner();
  const request = useRef<{ controller: AbortController; url?: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [url, setUrl] = useState<string>();
  const [failed, setFailed] = useState(false);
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
      const clip = await videoClip(job, AbortSignal.any([controller.signal, AbortSignal.timeout(120_000)]));
      if (!controller.signal.aborted && owner.isCurrent() && Date.now() < Date.parse(job.expiresAt)) {
        request.current.url = URL.createObjectURL(clip);
        setUrl(request.current.url);
      }
    } catch {
      if (!controller.signal.aborted && owner.isCurrent()) setFailed(true);
    }
  }
  if (failed) return <span role="alert">Clip unavailable. Nothing was retried.</span>;
  if (!url) return <button className="btn" type="button" disabled={loading} onClick={load}>
    {loading ? "Loading clip…" : "Load private clip"}
  </button>;
  return <>
    <video controls playsInline src={url} aria-label={`Generated video: ${job.fullName}`}
      onError={() => { URL.revokeObjectURL(url); setFailed(true); }} />
    <a download="generated-video.mp4" href={url}>Download MP4</a>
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
    <span role="status">{job.failure === "video_content_unverified"
      ? "Clip verification failed. Nothing was retried." : statusLabels[job.status] ?? statusLabels.unknown}</span>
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

export function VideoPrompt({ catalog, selected, choose, busy, refresh }: {
  catalog: VideoCapability;
  selected?: string;
  choose: (id: string) => void;
  busy: boolean;
  refresh: () => void;
}) {
  const owner = useCurrentOwner();
  const profile = catalog.profiles.find((p) => p.id === selected) ?? catalog.profiles[0];
  const [prompt, setPrompt] = useState("");
  const [consent, setConsent] = useState(false);
  const [optionId, setOptionId] = useState("default");
  const [seconds, setSeconds] = useState(String(profile.settings.durationSeconds));
  const [draft, setDraft] = useState<Draft>({});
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
        setJobs((current) => [...current, ...recent.filter((j) => !current.some((c) => c.handle === j.handle))]);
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
        <div id="video-notice">{catalog.providerNotice} <a href="https://fal.ai/legal"
          target="_blank" rel="noopener noreferrer">Fal terms</a> apply. Microsoft customer agreements, the DPA and
          Microsoft certifications do not cover this processing. No chat history, files or tools are included.
          {" "}Generation may incur charges, even if the clip is unavailable.</div>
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
