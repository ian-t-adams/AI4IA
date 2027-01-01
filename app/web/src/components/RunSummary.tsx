import { useEffect, useRef, useState } from "react";
import { finalResponseModel, responseModelLabel } from "@/lib/responseModel";
import type { DisplayMessage } from "./MessageList";
import { ActivityTraceLink } from "./ActivityPage";

export function runClock(start: number) {
  let first: number | undefined;
  let end: number | undefined;
  return (visible: boolean, complete: boolean) => {
    const elapsed = performance.now() - start;
    if (visible) first ??= elapsed;
    if (complete) end ??= elapsed;
    return { first, end };
  };
}
export type RunClock = ReturnType<typeof runClock>;

function duration(ms: number | null | undefined) {
  return ms == null ? "Unknown" : `${Math.round(ms).toLocaleString()} ms`;
}

export function estimate(message: DisplayMessage) {
  const cost = message.executionReceipt?.usage?.cost;
  if (cost?.coverage === "known" && cost.estCostMicroUsd != null) return cost.estCostMicroUsd / 1_000_000;
  const images = message.attachments?.filter((item) => item.kind === "image");
  if (images?.length === 1 && images[0].costKnown && !message.executionReceipt?.runtime.modelCallCount) {
    return images[0].estimatedCostUsd ?? null;
  }
  return null;
}

export function RunSummary({ message }: { message: DisplayMessage }) {
  const root = useRef<HTMLDivElement>(null);
  const clock = message.clock;
  const [measured, setMeasured] = useState<ReturnType<RunClock>>();
  const complete = !message.pending && message.status !== "streaming";
  const content = Boolean(message.content.trim());
  const image = message.attachments?.find((item) => item.kind === "image");
  // Keep the same clock when an SSE placeholder acquires its durable message id.
  // Record on a visible frame, never on receipt of a network chunk.
  useEffect(() => {
    if (!clock || (!content && !complete)) return;
    const node = root.current;
    const article = node?.closest("article");
    let frame = 0;
    const measure = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (document.hidden || !node?.getClientRects().length) return;
        const loaded = article?.querySelector<HTMLImageElement>(".generated-image-open img")?.naturalWidth;
        if (image && !content && !loaded) return;
        setMeasured(clock(content || Boolean(loaded), complete && (!image || Boolean(loaded))));
      });
    };
    measure();
    if (image) article?.addEventListener("load", measure, true);
    document.addEventListener("visibilitychange", measure);
    return () => {
      cancelAnimationFrame(frame);
      article?.removeEventListener("load", measure, true);
      document.removeEventListener("visibilitychange", measure);
    };
  }, [clock, complete, content, image]);
  const receipt = message.executionReceipt;
  const runtime = receipt?.runtime;
  const response = receipt && finalResponseModel(receipt);
  const usage = receipt?.usage;
  const cost = estimate(message);
  const status = complete ? message.status ?? receipt?.status ?? "Unknown" : "Running";
  const reported = receipt?.status === "complete" && status === "complete";
  const requested = runtime?.modelId || image?.model || (message.pending ? message.model : null);
  const gateway = receipt?.traceSummary?.spans.flatMap((span) => span.gateway ?? []) ?? [];
  const regions = gateway.flatMap((g) => g.xGwRegion ? [g.xGwRegion] : []);
  const attempts = gateway.flatMap((g) => g.xGwAttempts ?? []);
  const scope = runtime?.residency || image?.residency;
  return <div className="run-summary" ref={root}>
    <div><span className="run-status">{status}</span>{(receipt?.partial || receipt?.truncated || receipt?.traceSummary?.spansTruncated) && " · Partial evidence"}
      {" · "}Requested: {requested ?? "Unknown"} ({runtime?.requestedModelVersion ?? "version unknown"})</div>
    <div>{reported ? <span>Answered by: {responseModelLabel(response)}</span> : "Served: Unknown"}
      {response?.status === "reported" && !response.version && " (version unknown)"}
      {" · "}Processing scope: {scope ?? "Unknown"} · Gateway region: {regions.join(", ") || "Unknown"}</div>
    <div>{clock ? `Browser · First visible: ${duration(measured?.first)} · End-to-end: ${duration(measured?.end)}`
      : `Server · First content: ${duration(receipt?.timing?.firstContentMs)} · Total: ${duration(receipt?.timing?.totalMs)}`}</div>
    <div>Usage: {usage?.known && usage.complete && usage.promptTokens != null && usage.completionTokens != null
      ? `${usage.promptTokens} in, ${usage.completionTokens} out` : "Unknown"}
      {" · "}Estimate: {cost == null ? "Unknown" : `$${cost}`} · Gateway attempts per span: {attempts.join(", ") || "Unknown"}</div>
  </div>;
}

export function RunSteps({ message, onUsage }: { message: DisplayMessage; onUsage?: () => void }) {
  const receipt = message.executionReceipt;
  const timing = receipt?.timing;
  const calls = receipt?.runtime.modelCalls;
  return <>
    {receipt ? <p>Server: gateway {duration(timing?.gatewayMs)} · save {duration(timing?.persistenceMs)}.
      Intervals may overlap. App HTTP attempts per call: {calls?.length
        ? calls.map((call) => call.httpAttempts ?? "Unknown").join(", ") : "Unknown"}.</p>
      : <p>Steps not recorded. This does not mean nothing ran.</p>}
    <p>Deployment: {receipt?.runtime.deployment ?? "Unknown"}. Endpoint region is not proof of processing location.
      Usage and cost may cover only the final response.</p>
    <div className="task-actions">
      <ActivityTraceLink messageId={message.id} />
      {onUsage && <button type="button" className="btn" onClick={onUsage}>Conversation usage</button>}
    </div>
  </>;
}
