"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  canGenerate, linkedVideoJob, readVideoJob, settingLabel, submitVideo, validVideoPrompt,
  videoCapability, videoClip, videoEstimate,
  videoJobs, VideoRejected, videoSettings, videoStatus, type VideoCapability, type VideoJob,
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

function RequestedEstimate({ estimate }: Pick<VideoJob, "estimate">) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!estimate.validUntil || !estimate.known) return;
    const remaining = Date.parse(estimate.validUntil) - now;
    if (remaining > 0) {
      const timer = setTimeout(() => setNow(Date.now()), Math.min(remaining, 2_147_483_647));
      return () => clearTimeout(timer);
    }
  }, [estimate, now]);
  return <span>Requested estimate: {videoEstimate(estimate, now)} · Actual cost unknown</span>;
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
  const [previous, setPrevious] = useState({ profile, catalog });
  if (previous.profile !== profile || previous.catalog !== catalog) {
    setPrevious({ profile, catalog });
    setOptionId("default");
    setConsent(false);
  }
  const option = profile.options?.find((item) => item.id === optionId);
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
  const allowed = canGenerate(catalog, profile) && submittedCatalog !== catalog &&
    (profile.options === undefined || option !== undefined);
  const valid = validVideoPrompt(prompt, catalog.maxPromptLength);
  const ready = allowed && !busy && !sending && valid && consent;
  async function generate() {
    if (!ready || submission.current || !owner.isCurrent()) return;
    const request = new AbortController();
    submission.current = request;
    const current = () => !request.signal.aborted && owner.isCurrent();
    setSending(true);
    setSubmittedCatalog(catalog);
    setConsent(false);
    setMessage("");
    setPrompt("");
    try {
      const signal = AbortSignal.any([request.signal, AbortSignal.timeout(90_000)]);
      const job = await submitVideo(profile.id, prompt, catalog.consentVersion, signal, optionId);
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
      {profile.options && profile.options.length > 1 && <label>Video settings
        <select className="field-control" value={optionId} disabled={busy || sending}
          onChange={(event) => { setOptionId(event.target.value); setConsent(false); }}>
          {profile.options.map((item) => <option key={item.id} value={item.id}>
            {settingLabel(item.settings)}
          </option>)}
        </select>
      </label>}
      <div className="video-details" aria-live="polite">
        <span>{profile.options && profile.options.length > 1 ? profile.dataBoundary : videoSettings(profile)}</span>
        <RequestedEstimate key={`${profile.id}:${optionId}`} estimate={option?.estimate ?? profile.estimate} />
      </div>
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
      <div className="video-controls">
        <div id="video-notice">{catalog.providerNotice} <a href="https://fal.ai/legal"
          target="_blank" rel="noopener noreferrer">Fal terms</a> apply. Microsoft customer agreements, the DPA and
          Microsoft certifications do not cover this processing. No chat history, files or tools are included.
          {" "}Generation may incur charges, even if the clip is unavailable.</div>
        {prompt && !valid && <span role="alert">Use one line of plain text without links, @ mentions or references.</span>}
        <div className="task-actions">
          <label><input type="checkbox" checked={allowed && consent} disabled={!allowed || !valid || busy || sending}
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
