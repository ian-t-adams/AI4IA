"use client";

import { createContext, useContext, useEffect, useState } from "react";
import {
  activityError, durationLabel, getActivity, knownValue, ledgerCostLabel, listActivity,
  type ActivityAction, type ActivityPage as Page, type TraceSpan,
} from "@/lib/activity";
import { DialogFrame } from "./DialogFrame";
import styles from "./ActivityPage.module.css";

export const ActivityEnabledContext = createContext(false);

function Fields({ entries }: { entries: [string, string][] }) {
  return <dl className={styles.fields}>{entries.map(([label, value]) => (
    <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
  ))}</dl>;
}

function SpanView({ span, start, duration }: { span: TraceSpan; start: number | null; duration: number | null }) {
  const [copyError, setCopyError] = useState<string | null>(null);
  const spanStart = span.startedAt == null ? null : Date.parse(span.startedAt);
  const offset = start != null && Number.isFinite(start) && spanStart != null && Number.isFinite(spanStart) ? spanStart - start : null;
  const timed = duration != null && offset != null && span.durationMs != null;
  const scale = duration != null && duration > 0 ? duration : 1;
  async function copy(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopyError("Copied.");
    } catch {
      setCopyError("Copy failed. Select and copy the ID manually.");
    }
  }
  return <li className={styles.span}>
    <h3>{knownValue(span.name)} <small>({knownValue(span.kind)})</small></h3>
    <div className={styles.track} aria-label={`Offset ${durationLabel(offset)}; duration ${durationLabel(span.durationMs)}`}>
      {timed ? <span style={{
        marginLeft: `${Math.min(100, Math.max(0, offset / scale * 100))}%`,
        width: `${Math.max(0.5, Math.min(100, (span.durationMs ?? 0) / scale * 100))}%`,
      }} /> : <small>Timing unknown</small>}
    </div>
    <Fields entries={[
      ["Span ID", knownValue(span.spanId)], ["Parent span", knownValue(span.parentSpanId)],
      ["Started", knownValue(span.startedAt)], ["Offset", durationLabel(offset)],
      ["Duration", durationLabel(span.durationMs)], ["Status", knownValue(span.status)],
      ["Operation", knownValue(span.operation)], ["Model", knownValue(span.model)],
      ["HTTP status", knownValue(span.httpStatus)], ["Gateway error", knownValue(span.gwError)],
      ["Gateway attempts", knownValue(span.gateway?.xGwAttempts)],
      ["Input tokens", knownValue(span.usage?.inputTokens)], ["Output tokens", knownValue(span.usage?.outputTokens)],
      ["Cached tokens", knownValue(span.usage?.cachedTokens)], ["Reasoning tokens", knownValue(span.usage?.reasoningTokens)],
      ["Cache write tokens", knownValue(span.usage?.cacheWriteTokens)],
      ["Service tier", knownValue(span.serviceTier)], ["Response ID", knownValue(span.responseId)],
      ["Bytes in", knownValue(span.bytesIn)], ["Bytes out", knownValue(span.bytesOut)],
      ["Error layer", knownValue(span.errorLayer)],
    ]} />
    {span.toolKinds ? <p>Tool kinds: {span.toolKinds.join(", ") || "Unknown"}</p> : null}
    {span.cost ? <Fields entries={[
      [`Span cost (${span.cost.source ?? "Unknown source"}; not billing)`,
        ledgerCostLabel(span.cost.status === "priced" ? span.cost.microUsd : null)],
      ["Cost status", knownValue(span.cost.status)], ["Cost reason", knownValue(span.cost.reason)],
      ["Pricing ID", knownValue(span.cost.pricingId)],
    ]} /> : null}
    {span.promptCache ? <Fields entries={[
      ["Prompt cache set", span.promptCache.set == null ? "Unknown" : String(span.promptCache.set)],
      ["Prompt cache mode", knownValue(span.promptCache.mode)], ["Prompt cache TTL", knownValue(span.promptCache.ttl)],
    ]} /> : null}
    {span.timing ? <Fields entries={[
      ["APIM time", durationLabel(span.timing.apimMs)], ["Upstream time", durationLabel(span.timing.upstreamMs)],
      ["S7P total", durationLabel(span.timing.s7pTotalMs)], ["S7P queue", durationLabel(span.timing.s7pQueueMs)],
      ["S7P process", durationLabel(span.timing.s7pProcessMs)],
      ["Upstream incomplete", span.timing.upstreamIncomplete == null ? "Unknown" : String(span.timing.upstreamIncomplete)],
    ]} /> : null}
    <h4>Gateway correlation</h4>
    <dl className={styles.fields}>{Object.entries(span.gateway ?? {
      xGwRequestId: null, apimRequestId: null, xGwOperationId: null,
    }).map(([label, value]) => (
      <div key={label}><dt>{label}</dt><dd>
        <code>{knownValue(value)}</code>{" "}
        {typeof value === "string" && /Id$/.test(label) ? (
          <button type="button" className="btn" aria-label={`Copy ${label}`} onClick={() => void copy(value)}>Copy</button>
        ) : null}
      </dd></div>
    ))}</dl>
    {copyError ? <p role="status">{copyError}</p> : null}
    <h4>Observable decisions</h4>
    {span.decisions?.length ? <ul>{span.decisions.map((decision, index) => (
      <li key={index}>{knownValue(decision.type)}: {knownValue(decision.outcome)}</li>
    ))}</ul> : <p>Unknown</p>}
  </li>;
}

export function TraceDetails({ action }: { action: ActivityAction }) {
  const trace = action.traceSummary;
  const start = trace?.startedAt == null ? null : Date.parse(trace.startedAt);
  return <>
    <Fields entries={[
      ["Time", action.createdAt], ["Surface", action.surface],
      ["Model", knownValue(action.model)], ["Operation", knownValue(action.operation)],
      ["Status", knownValue(action.status)], ["Duration", durationLabel(action.durationMs)],
      ["Trace ID", knownValue(trace?.traceId)],
      ["Job", knownValue(trace?.job)], ["Run ID", knownValue(trace?.runId)],
      ["Input tokens (ledger)", knownValue(action.ledger.inputTokens)],
      ["Output tokens (ledger)", knownValue(action.ledger.outputTokens)],
      ["Total tokens (ledger)", knownValue(action.ledger.totalTokens)],
      ["Cost (usage ledger; billing value)", ledgerCostLabel(action.ledger.costMicroUsd)],
    ]} />
    <p>The usage ledger is the billing source of truth. Span costs are observational, not additional charges.</p>
    {action.ledger.truncated ? <p role="status">Ledger evidence truncated; totals are unknown.</p> : null}
    <h2>Span waterfall</h2>
    {trace?.spans.length ? <ol className={styles.spans}>{trace.spans.map((span, index) => (
      <SpanView key={span.spanId ?? index} span={span} start={start} duration={trace.durationMs} />
    ))}</ol> : <p>No span summary retained. Timings and decisions are unknown; available record and ledger values are shown above.</p>}
    {trace?.spansTruncated ? <p role="status">Spans truncated; this is not the complete trace.</p> : null}
  </>;
}

export function TraceDrawer({ actionId, onClose }: { actionId: string; onClose: () => void }) {
  const [result, setResult] = useState<{ id: string; action?: ActivityAction; error?: string } | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    getActivity(actionId, controller.signal).then(
      (action) => { if (!controller.signal.aborted) setResult({ id: actionId, action }); },
      (error: unknown) => { if (!controller.signal.aborted) setResult({ id: actionId, error: activityError(error) }); },
    );
    return () => controller.abort();
  }, [actionId, retry]);
  const current = result?.id === actionId ? result : null;
  return <DialogFrame ariaLabel="Activity trace" onClose={onClose}>
    <section className={styles.drawer} onClick={(event) => event.stopPropagation()}>
      <header className={styles.header}><h1>Activity trace</h1>
        <button type="button" className="btn" onClick={onClose}>Close trace</button>
      </header>
      {current?.error ? <div role="alert">{current.error}{" "}
        <button type="button" className="btn" onClick={() => setRetry((value) => value + 1)}>Retry</button>
      </div> : current?.action ? <TraceDetails action={current.action} /> : <p role="status">Loading trace...</p>}
    </section>
  </DialogFrame>;
}

export function ActivityTraceLink({ messageId }: { messageId: string }) {
  const enabled = useContext(ActivityEnabledContext);
  const [open, setOpen] = useState(false);
  if (!enabled) return null;
  return <>
    <button type="button" className="btn" onClick={() => setOpen(true)}>View activity trace</button>
    {open ? <TraceDrawer actionId={`message:${messageId}`} onClose={() => setOpen(false)} /> : null}
  </>;
}

export function ActivityList({ page, onSelect }: { page: Page; onSelect: (id: string) => void }) {
  return page.items.length ? <div className={styles.tableScroll}>
    <table className={styles.table}>
      <caption>Recent actions; tokens and cost are usage ledger values</caption>
      <thead><tr>{["Time", "Surface", "Model / operation", "Status", "Duration", "Tokens (ledger)", "Cost (ledger)", "Trace"].map(
        (heading) => <th scope="col" key={heading}>{heading}</th>,
      )}</tr></thead>
      <tbody>{page.items.map((action) => <tr key={action.id}>
        <td><time dateTime={action.createdAt}>{new Date(action.createdAt).toLocaleString()}</time></td>
        <td>{action.surface}</td><td>{knownValue(action.model ?? action.operation)}</td>
        <td>{knownValue(action.status)}</td><td>{durationLabel(action.durationMs)}</td>
        <td>{knownValue(action.ledger.totalTokens)}</td><td>{ledgerCostLabel(action.ledger.costMicroUsd)}</td>
        <td><button type="button" className="btn" onClick={() => onSelect(action.id)}
          aria-label={`View trace for ${action.surface} at ${action.createdAt}`}>View trace</button></td>
      </tr>)}</tbody>
    </table>
  </div> : <p>{page.nextCursor ? "No visible actions on this page. Load more to continue." : "No retained actions in this window."}</p>;
}

export function ActivityPage() {
  const [page, setPage] = useState<Page | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    listActivity(null, controller.signal).then(
      (next) => { if (!controller.signal.aborted) { setPage(next); setError(null); } },
      (reason: unknown) => { if (!controller.signal.aborted) setError(activityError(reason)); },
    );
    return () => controller.abort();
  }, [reload]);
  async function more() {
    if (!page?.nextCursor || loading) return;
    setLoading(true);
    try {
      const next = await listActivity(page.nextCursor);
      setPage({ ...next, items: [...page.items, ...next.items] });
      setError(null);
    } catch (reason) {
      setError(activityError(reason));
    } finally {
      setLoading(false);
    }
  }
  return <div>
    <p>Your own retained actions from the last 90 days. Unknown values do not mean zero.</p>
    {error ? <p role="alert">{error} <button type="button" className="btn" onClick={() => setReload((value) => value + 1)}>Refresh</button></p> : null}
    {page ? <>
      <ActivityList page={page} onSelect={setSelected} />
      {page.nextCursor ? <button type="button" className="btn" disabled={loading} onClick={() => void more()}>
        {loading ? "Loading..." : "Load more"}
      </button> : null}
    </> : !error ? <p role="status">Loading activity...</p> : null}
    {selected ? <TraceDrawer actionId={selected} onClose={() => setSelected(null)} /> : null}
  </div>;
}
