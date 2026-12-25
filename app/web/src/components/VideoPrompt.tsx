"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  canGenerate, qualificationDeadline, qualificationPrompt, readVideoJob, submitVideo, validVideoPrompt,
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

function JobStatus({ initial }: { initial: VideoJob }) {
  const owner = useCurrentOwner();
  const [job, setJob] = useState(initial);
  const [stopping, setStopping] = useState(false);
  const [expired, setExpired] = useState(false);
  const [deadline] = useState(() => Math.min(Date.parse(initial.deadlineAt), Date.now() + 600_000));
  const waiting = !expired && (job.status === "queued" || job.status === "in_progress");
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
  if (expired) return null;
  return <div className="video-job">
    <strong>{job.fullName}</strong>
    <span role="status">{job.failure === "video_content_unverified"
      ? "Clip verification failed. Nothing was retried." : statusLabels[job.status] ?? statusLabels.unknown}</span>
    <RequestedEstimate estimate={job.estimate} />
    {waiting && <div className="task-actions">
      <button type="button" className="btn" disabled={stopping} onClick={() => setStopping(true)}>Stop waiting</button>
      <span>This will not cancel generation or charges.</span>
    </div>}
    {job.status === "succeeded" && (job.clipAvailable === true
      ? <PrivateClip job={job} /> : <span>Clip unavailable pending verification</span>)}
  </div>;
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
  const [previous, setPrevious] = useState({ profile, catalog });
  if (previous.profile !== profile || previous.catalog !== catalog) {
    setPrevious({ profile, catalog });
    setConsent(false);
  }
  const [jobs, setJobs] = useState<VideoJob[]>([]);
  const [historyFailed, setHistoryFailed] = useState(false);
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [submittedCatalog, setSubmittedCatalog] = useState<VideoCapability>();
  const [attempted, setAttempted] = useState<string[]>([]);
  const deadline = qualificationDeadline(catalog, profile);
  const watchExpiry = useCallback((notify: () => void) => {
    if (!deadline) return () => {};
    const timer = setTimeout(notify, Math.max(0, deadline - Date.now()));
    return () => clearTimeout(timer);
  }, [deadline]);
  const expired = useSyncExternalStore(watchExpiry, () => deadline > 0 && deadline <= Date.now(), () => true);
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
  const qualification = deadline > 0;
  const allowed = qualification ? !expired && !attempted.includes(profile.id)
    : canGenerate(catalog, profile) && submittedCatalog !== catalog;
  const text = qualification ? qualificationPrompt : prompt;
  const valid = validVideoPrompt(text, catalog.maxPromptLength);
  const ready = allowed && !busy && !sending && valid && consent;
  async function generate() {
    if (!ready || submission.current || !owner.isCurrent()) return;
    const remaining = deadline - Date.now();
    if (qualification && remaining <= 0) {
      setConsent(false);
      return;
    }
    const request = new AbortController();
    submission.current = request;
    const current = () => !request.signal.aborted && owner.isCurrent();
    setSending(true);
    setSubmittedCatalog(catalog);
    if (qualification) setAttempted((models) => [...models, profile.id]);
    setConsent(false);
    setMessage("");
    setPrompt("");
    try {
      const signal = AbortSignal.any([request.signal, AbortSignal.timeout(qualification ? Math.min(90_000, remaining) : 90_000)]);
      const job = await submitVideo(profile.id, text, catalog.consentVersion, signal, qualification);
      if (current()) setJobs((items) => [job, ...items.filter((item) => item.handle !== job.handle)]);
    } catch (error) {
      if (current()) setMessage(error instanceof VideoRejected ? error.message
        : qualification ? "Outcome unknown. You may still be charged. Do not retry. Check recent jobs."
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
      <div className="video-details" aria-live="polite">
        <span>{videoSettings(profile)}</span>
        <RequestedEstimate key={profile.id} estimate={profile.estimate} />
      </div>
    </div>
    {qualification && allowed && <span role="status">One paid qualification with a fixed prompt.
      {" "}Submit before <time dateTime={catalog.qualificationExpiresAt ?? undefined}>
        {new Date(deadline).toLocaleTimeString()}</time> (local time).</span>}
    {!allowed && !sending && <span role="status">{expired ? "The qualification window has closed."
      : qualification ? "Qualification closed. Check recent jobs."
      : submittedCatalog === catalog ? "Updating video availability…"
      : catalog.mode === "read_only" ? "Read only. You can check existing jobs."
      : catalog.mode === "paid" && !catalog.callerMaySubmit ? "Generation is limited to pilot participants."
      : "Generation is not enabled for this model."}</span>}
    <div className="composer-card">
      <textarea className="composer-textarea" rows={2} aria-label="Video prompt" aria-describedby="video-notice"
        placeholder="Describe a scene using non-sensitive text only" disabled={!allowed || sending || busy}
        value={text} readOnly={qualification} maxLength={Math.min(1000, catalog.maxPromptLength)}
        onChange={(event) => { setPrompt(event.target.value); setConsent(false); }} />
      <div className="video-controls">
        <div id="video-notice">{catalog.providerNotice} <a href="https://fal.ai/legal"
          target="_blank" rel="noopener noreferrer">Fal terms</a> apply. Microsoft customer agreements, the DPA and
          Microsoft certifications do not cover this processing. No chat history, files or tools are included.
          {" "}Generation may incur charges, even if the clip is unavailable.</div>
        {text && !valid && <span role="alert">Use one line of plain text without links, @ mentions or references.</span>}
        <div className="task-actions">
          <label><input type="checkbox" checked={allowed && consent} disabled={!allowed || !valid || busy || sending}
            onChange={(event) => setConsent(event.target.checked)} />
            I confirm this text is non-sensitive and agree to Fal processing it for this generation.</label>
          <button type="button" className="btn btn-primary" disabled={!ready} onClick={generate}>
            {sending ? "Submitting…" : qualification ? "Run one qualification" : "Generate video"}
          </button>
        </div>
      </div>
    </div>
    {message && <span role="alert">{message}</span>}
    {historyFailed && <span role="alert">Recent video jobs could not be loaded.</span>}
    {catalog.readAvailable && jobs.map((job) => <JobStatus key={job.handle} initial={job} />)}
  </section>;
}
