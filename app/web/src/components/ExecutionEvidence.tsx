"use client";

// Shared, presentational execution evidence for chat and workflow reports.
// No transcript state, speech playback, or artifact fetching belongs here.
import type { ReactNode } from "react";
import type {
  ActivityStep,
  ExecutionReceipt,
  ModelCallEvidence,
  ReceiptCostSummary,
  ReceiptPayload,
  ReceiptPromptMessage,
} from "@/lib/types";
import { formatBytes } from "@/lib/library";
import { formatUsd } from "@/lib/admin";
import { finalResponseModel, responseModelLabel } from "@/lib/responseModel";
import { ToolApprovalProvenance } from "./ToolApprovalProvenance";

// One receipt payload as monospaced, pre-wrapped diagnostic text.
//
// The body is server-redacted and server-bounded; this renders it verbatim and
// says plainly when it is only part of what was sent. `sha256`/`bytes` describe
// the FULL payload, so a shed or truncated body still proves how big the
// original was — which is the whole point when the payload came from a tool.
function PayloadView({ payload, label }: { payload: ReceiptPayload; label: string }) {
  return (
    <div className="activity-row" style={{ display: "block" }}>
      <span className="activity-label">
        {`${label} · ${formatBytes(payload.bytes)}`}
        {payload.truncated ? " · truncated" : ""}
      </span>
      {payload.text ? (
        <pre
          style={{
            margin: "4px 0 0",
            padding: "6px 8px",
            borderRadius: 6,
            border: "1px solid var(--border)",
            background: "var(--bg-elevated)",
            color: "var(--fg-muted)",
            fontSize: "0.9em",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
            overflowX: "auto",
          }}
        >
          {payload.text}
        </pre>
      ) : (
        <span className="activity-detail">
          Body not retained — recorded by digest and size only.
        </span>
      )}
      <code className="receipt-digest">{`sha256 ${payload.sha256}`}</code>
    </div>
  );
}

function PromptMessageView({
  message,
  label,
}: {
  message: ReceiptPromptMessage;
  label: string;
}) {
  return (
    <div>
      <PayloadView payload={message.content} label={label} />
      {message.toolCallId ? (
        <div className="activity-row">
          <span className="activity-label">Tool call id</span>
          <span className="activity-detail">{message.toolCallId}</span>
        </div>
      ) : null}
      {message.toolCalls ? (
        <PayloadView payload={message.toolCalls} label="Assistant tool calls" />
      ) : null}
    </div>
  );
}

// The turn's execution receipt: what was supplied to the model, what it was
// allowed to do, and what it did.
//
// Progressively disclosed on purpose — a collapsed summary, then four
// independently collapsible sections — because this is review material, not
// something to put in front of every reader of every turn. Each section is a
// native <details>/<summary>, so keyboard and screen-reader users get expand
// and collapse semantics for free rather than through re-implemented ARIA.
//
// It reports server-owned facts only. There is deliberately no "reasoning" or
// "thinking" section: the platform does not hand this app a model's internal
// deliberation, so a panel claiming to show one would be asserting something
// the system cannot support.
function ReceiptFrame({ embedded, summary, children }: { embedded: boolean; summary: ReactNode; children: ReactNode }) {
  return embedded ? <div className="activity-receipt-nested">{children}</div> : (
    <details className="activity activity-trace">
      <summary>{summary}</summary>
      {children}
    </details>
  );
}

function receiptUsd(micro: number): string {
  return micro > 0 && micro < 100 ? "<$0.0001" : formatUsd(micro);
}

function costLabel(cost: ReceiptCostSummary | null | undefined): string {
  if (!cost) return "Cost not recorded";
  if (cost.coverage === "unknown" || cost.estCostMicroUsd == null) {
    return "Unknown (no priced model calls)";
  }
  const amount = receiptUsd(cost.estCostMicroUsd);
  return cost.coverage === "partial"
    ? `Known subtotal ${amount}; total unknown`
    : `Estimated ${amount}`;
}

const PARAMETER_SOURCES = {
  request: "request overrides, adapted by the application",
  application_default: "application defaults",
  workflow_default: "workflow defaults (no session parameter inheritance)",
  delegation_default: "delegation defaults (no parent overrides)",
};

function ModelCallPanel({ call }: { call: ModelCallEvidence }) {
  const parameters = call.parameters;
  const controls: [string, string | number | boolean | null | undefined][] = [
    ["Temperature", parameters?.temperature],
    ["Top p", parameters?.topP],
    ["Output-token limit", parameters?.maxOutputTokens != null
      ? `${parameters.maxOutputTokens} (${parameters.outputTokenField})` : null],
    ["Effort setting", parameters?.reasoningEffort],
    ["Tool choice", parameters?.toolChoice],
    ["Parallel tool calls", parameters?.parallelToolCalls],
  ];
  const missing = controls.filter(([, value]) => value == null).map(([label]) => label);
  const cost = call.cost;
  const rows: [string, string][] = [
    ["Requested model", call.modelId ?? "Not recorded"],
    ["Response model", responseModelLabel(call.responseModel)],
    ["Model selection source", call.modelSource],
    ["Parameter source", PARAMETER_SOURCES[call.parameterSource]],
    ["Request overrides supplied", call.requestOverrides.join(", ") || "None"],
    ...controls.filter(([, value]) => value != null).map(([label, value]): [string, string] => [label, String(value)]),
    ...(missing.length ? [[
      parameters && call.coverage === "recorded" ? "Controls not sent" : "Controls not recorded",
      `${missing.join(", ")}; ${parameters && call.coverage === "recorded"
        ? "provider defaults unknown" : "absence does not establish provider defaults"}`,
    ] as [string, string]] : []),
    ["HTTP attempts", String(call.httpAttempts)],
    ["Provider completion", call.providerCompleted ? "Observed" : "Not observed"],
    ["Token usage", call.usageKnown
      ? `${call.promptTokens ?? "Unknown"} input / ${call.completionTokens ?? "Unknown"} output / ${
          call.totalTokens == null ? "total not recorded" : `${call.totalTokens} total tokens`
        }` : "Not recorded"],
    ["Call cost", cost.coverage === "known" && cost.estCostMicroUsd != null
      ? `Estimated ${receiptUsd(cost.estCostMicroUsd)}` : "Unknown"],
    ...(cost.reason === "usage_totals_mismatch" ? [[
      "Cost coverage detail",
      "Reported total differs from input + output; cost is unknown. The usage category and billed amount are unknown.",
    ] as [string, string]] : []),
    ["Price version at execution", cost.priceVersion ?? "Not recorded"],
    ["Pricing basis", cost.priceInputPer1M != null && cost.priceOutputPer1M != null
      ? `${cost.priceInputPer1M} / ${cost.priceOutputPer1M} USD per million input / output tokens`
      : "Input / output token rates unknown"],
  ];
  return (
    <details>
      <summary className="activity-label">
        {`Model call ${call.iteration} · ${call.api} · ${call.coverage}`}
      </summary>
      <div className="activity-rows">
        {rows.map(([label, value]) => (
          <div key={label} className="activity-row receipt-row">
            <span className="activity-label">{label}</span>
            <span className={label === "Response model" ? "response-model-detail" : "activity-detail"}>{value}</span>
          </div>
        ))}
      </div>
      {call.nativeUsage ? (
        <details>
          <summary className="activity-label">Native usage fields</summary>
          <div className="activity-rows">
            <p className="safety-note">
              {call.nativeUsage.api === "chat" ? "Chat Completions" : "Responses"} usage as reported by the
              provider. Only allowlisted numeric fields are retained; missing fields are not zero.
              Categories may overlap. These fields do not reconcile cost or establish Azure billed charges.
            </p>
            {Object.entries(call.nativeUsage.values).map(([field, value]) => (
              <div key={field} className="activity-row receipt-row">
                <span className="activity-label">{field}</span>
                <span className="activity-detail">{value}</span>
              </div>
            ))}
            {call.nativeUsage.invalidFields.map((field) => (
              <div key={field} className="activity-row receipt-row">
                <span className="activity-label">{field}</span>
                <span className="activity-detail">Invalid value (not retained)</span>
              </div>
            ))}
            {call.nativeUsage.status === "unreported" ? (
              <p className="safety-note">No allowlisted numeric fields reported.</p>
            ) : call.nativeUsage.status === "invalid" && !call.nativeUsage.invalidFields.length ? (
              <p className="safety-note">Invalid native usage object (not retained).</p>
            ) : null}
          </div>
        </details>
      ) : null}
    </details>
  );
}

export function ExecutionReceiptPanel({ receipt, embedded = false, steps }: {
  receipt: ExecutionReceipt; embedded?: boolean; steps?: ReactNode;
}) {
  const runtime = receipt.runtime ?? {};
  const offered = receipt.toolsOffered ?? [];
  const calls = receipt.toolCalls ?? [];
  const blocks = receipt.contextBlocks ?? [];
  const delegations = receipt.delegations ?? [];
  const notes = receipt.notes ?? [];
  const retrievalWarning = notes.includes("library_retrieval_unavailable")
    ? "Library retrieval is unavailable for this turn. This is not evidence of no matching content. Accessible document summaries and direct source reads may still work."
    : notes.includes("library_retrieval_partial")
      ? "Library retrieval is partial for this turn: some accessible documents could not be searched. This is not evidence of no matching content in those documents."
      : null;
  const invoked = new Set(calls.filter((call) => call.outcome === "result" || call.outcome === "delegate").map((call) => call.tool));
  const waiting = new Set(calls.filter((call) => call.outcome === "waiting").map((call) => call.tool));
  const recorded = new Set(calls.map((call) => call.tool));
  const modelCalls = runtime.modelCalls ?? [];
  const cost = receipt.usage?.cost;

  const runtimeRows: [string, string | null | undefined][] = [
    ["Requested model", runtime.modelId],
    ["Response model", runtime.modelId || modelCalls.length
      ? responseModelLabel(finalResponseModel(receipt)) : null],
    ["Deployment", runtime.deployment],
    ["Region", runtime.region],
    ["SKU", runtime.sku],
    ["Data zone", runtime.dataZone],
    ["Processing residency", runtime.residency],
    ["API surface", runtime.api],
    ["Agent", runtime.agent ? `@${runtime.agent}` : null],
    ["Model parameters", runtime.modelCalls == null
      ? notes.includes("workflow_step_receipts")
        ? "See workflow step receipts (no parent parameter defaults)"
        : "Model parameters not recorded"
      : modelCalls.length
        ? null
        : "No gateway parameter snapshot recorded"],
    ["Estimated model cost", costLabel(cost)],
    ["Cost coverage", cost ? `${cost.pricedCalls} of ${cost.totalCalls} model calls priced` : null],
    ["Price versions", cost
      ? `${cost.priceVersions.join(", ") || "Not recorded"}${cost.priceVersionsTruncated ? " (bounded)" : ""}`
      : null],
    ["Instruction source", runtime.instructionSource],
    ["Workflow configuration", runtime.workflowConfigSha256 ? `sha256 ${runtime.workflowConfigSha256}` : null],
    [
      "Instruction hash",
      runtime.instructionSha256
        ? `sha256 ${runtime.instructionSha256}`
        : null,
    ],
    [
      "Agent configuration",
      runtime.agentConfigSha256
        ? `sha256 ${runtime.agentConfigSha256}`
        : null,
    ],
    [
      "Usage",
      receipt.usage
        ? receipt.usage.known
          ? `${receipt.usage.totalTokens ?? "Unknown"} tokens across ${receipt.usage.calls} model call${
              receipt.usage.calls === 1 ? "" : "s"
            }${receipt.usage.complete ? "" : " · partial reporting"}`
          : `unavailable across ${receipt.usage.calls} model call${
              receipt.usage.calls === 1 ? "" : "s"
            }`
        : null,
    ],
    [
      "Safety coverage",
      receipt.safety
        ? `${receipt.safety.status}${
            receipt.safety.provider ? ` · ${receipt.safety.provider}` : ""
          }${
            receipt.safety.coverage.length
              ? ` · ${receipt.safety.coverage.join(" + ")}`
              : ""
          } · ${receipt.safety.signalCount} assessment${
            receipt.safety.signalCount === 1 ? "" : "s"
          }${receipt.safety.truncated ? " · truncated" : ""}`
        : null,
    ],
    ["Correlation id", receipt.correlationId],
  ];
  const avatar = receipt.avatar ?? null;
  const avatarRows: [string, string | null | undefined][] = avatar
    ? [
        ["Avatar", `Record ${avatar.recordRef}${avatar.baseModel ? ` · ${avatar.baseModel}` : ""}`],
        ["Avatar time", avatar.confirmed
          ? `${avatar.billableSeconds} second${avatar.billableSeconds === 1 ? "" : "s"}, from confirmation to close`
          : "Never confirmed by the avatar service, so not metered"],
        ["Estimated avatar cost", !avatar.cost
          ? null
          : avatar.cost.known && avatar.cost.estCostMicroUsd != null
            ? `$${(avatar.cost.estCostMicroUsd / 1_000_000).toFixed(2)} ${avatar.cost.currency} at price version ${avatar.cost.priceVersion ?? "unknown"}`
            : "Unknown (no price recorded)"],
        ["Video frames", String(avatar.videoFrames)],
        ["Ended by", avatar.endReason ? avatar.endReason.replace(/_/g, " ") : null],
      ]
    : [];

  return (
    <>
      {retrievalWarning ? <p role="status" className="safety-note">{retrievalWarning}</p> : null}
      <ReceiptFrame embedded={embedded} summary={<>
        {steps && <strong>Steps · </strong>}
        {`Execution receipt · ${receipt.promptMessageCount} prompt message${
          receipt.promptMessageCount === 1 ? "" : "s"
        }, ${receipt.toolsOfferedCount} tool${receipt.toolsOfferedCount === 1 ? "" : "s"} offered, ${
          receipt.toolCallCount
        } recorded call${receipt.toolCallCount === 1 ? "" : "s"}`}
        {receipt.partial ? " · partial" : ""}
      </>}>
      <div className="activity-rows">
        {steps}
        <p className="safety-note">
          What this turn supplied, offered, requested and completed. Secrets are removed
          and large payloads are shortened by the server before they are stored;
          anything shortened says so and keeps its original size and digest.
          This does not show model-internal reasoning — the platform does not
          report any.
        </p>

        {avatar ? (
          <details>
            <summary className="activity-label">Live avatar</summary>
            <div className="activity-rows">
              {avatarRows
                .filter(([, value]) => Boolean(value))
                .map(([label, value]) => (
                  <div key={label} className="activity-row receipt-row">
                    <span className="activity-label">{label}</span>
                    <span className="activity-detail">{value}</span>
                  </div>
                ))}
              <p className="safety-note">
                A synthetic, AI-generated likeness. Avatar video and audio are never stored, and the
                estimate is billed per second at the recorded rate. It is not a bill.
              </p>
            </div>
          </details>
        ) : null}

        <details>
          <summary className="activity-label">Runtime</summary>
          <div className="activity-rows">
            {runtimeRows
              .filter(([, value]) => Boolean(value))
              .map(([label, value]) => (
                <div key={label} className="activity-row receipt-row">
                  <span className="activity-label">{label}</span>
                  <span className={label === "Response model" ? "response-model-detail" : "activity-detail"}>{value}</span>
                </div>
              ))}
            {cost ? (
              <p className="safety-note">
                Estimates use the recorded input/output token rates, not today&apos;s prices.
                They cover model tokens only, not tool, media or other service charges, and are not a bill.
              </p>
            ) : null}
            <div className="activity-row">
              <span className="activity-label">Outcome</span>
              <span className="activity-detail">
                {`${receipt.status} · ${receipt.iterations} model iteration${
                  receipt.iterations === 1 ? "" : "s"
                }`}
              </span>
            </div>
            {(receipt.approvalsRequested > 0 || receipt.approvalsGranted > 0) && (
              <div className="activity-row">
                <span className="activity-label">Per-call approvals</span>
                <span className="activity-detail">
                  {`${receipt.approvalsRequested} requested · ${receipt.approvalsGranted} granted`}
                </span>
              </div>
            )}
            <div className="activity-row">
              <span className="activity-label">Auto-approved calls</span>
              <span className="activity-detail">
                {typeof receipt.autoApprovedToolCalls === "number"
                  ? `${receipt.autoApprovedToolCalls} reported by the server`
                  : "Not recorded — unknown"}
              </span>
            </div>
            {calls.some((call) => call.approval == null) ? (
              <p className="safety-note">
                Some tool-call approval provenance was not recorded. Historical approval
                for those calls is unknown, even if a server counter is zero.
              </p>
            ) : null}
            {receipt.toolConsent ? (
              <div className="activity-row">
                <span className="activity-label">Consent at execution</span>
                <span className="activity-detail">
                  {receipt.toolConsent.scope} · <code>{receipt.toolConsent.id}</code>
                  {` · ${receipt.toolConsent.toolCount} tool contracts · expires `}
                  <time dateTime={receipt.toolConsent.expiresAt}>{new Date(receipt.toolConsent.expiresAt).toLocaleString()}</time>
                </span>
              </div>
            ) : null}
            {notes.length > 0 && (
              <div className="activity-row">
                <span className="activity-label">Notes</span>
                <span className="activity-detail">{notes.join(", ")}</span>
              </div>
            )}
          </div>
        </details>

        {modelCalls.length > 0 ? (
          <details>
            <summary className="activity-label">Model calls and parameters</summary>
            <div className="activity-rows">
              <p className="safety-note">
                {`${modelCalls.length} of ${runtime.modelCallCount ?? modelCalls.length} model calls retained. `}
                Controls shown were sent after application adaptation. Provider-internal values are unknown,
                as are omitted defaults. Request overrides may have been changed or removed.
                Response models are provider-reported metadata, not hidden reasoning.
                Each call can use a different model; missing or conflicting reports are not inferred.
              </p>
              {modelCalls.map((call) => <ModelCallPanel key={call.iteration} call={call} />)}
            </div>
          </details>
        ) : null}

        {delegations.length > 0 ? (
          <details>
            <summary className="activity-label">
              {`Delegated runs · ${delegations.length}`}
            </summary>
            <div className="activity-rows">
              {delegations.map((nested, index) => (
                <details key={`${nested.runtime?.agent ?? "agent"}-${index}`}>
                  <summary className="activity-label">
                    {`@${nested.runtime?.agent ?? "unknown"} · ${nested.iterations} model iteration${
                      nested.iterations === 1 ? "" : "s"
                    } · ${nested.toolCallCount} tool call${
                      nested.toolCallCount === 1 ? "" : "s"
                    }`}
                  </summary>
                  <ExecutionReceiptPanel receipt={nested} embedded />
                </details>
              ))}
            </div>
          </details>
        ) : null}

        <details>
          <summary className="activity-label">
            {`Prompt and context · ${formatBytes(receipt.promptBytes)}`}
          </summary>
          <div className="activity-rows">
            {receipt.droppedHistoryMessages > 0 && (
              <p className="safety-note">
                {`${receipt.droppedHistoryMessages} earlier message${
                  receipt.droppedHistoryMessages === 1 ? " was" : "s were"
                } dropped to fit the context budget.`}
              </p>
            )}
            {blocks.map((block, i) => (
              <div key={`${block.kind}-${i}`}>
                <div className="activity-row">
                  <span className="activity-label">
                    {`Context: ${block.kind}`}
                  </span>
                  <span className="activity-detail">
                    {block.admitted
                      ? "admitted to the prompt"
                      : "built but displaced — never reached the model"}
                  </span>
                </div>
                {block.content ? (
                  <PayloadView payload={block.content} label={`${block.kind} block`} />
                ) : null}
                {(block.sources ?? []).map((source) => (
                  <div
                    key={`${block.kind}-${source.id}-${source.version ?? ""}`}
                    className="activity-row"
                  >
                    <span className="activity-label">
                      {source.label ?? source.id}
                    </span>
                    <span className="activity-detail">
                      {[
                        source.kind,
                        source.version ? `version ${source.version}` : null,
                        source.documentId
                          ? `document ${source.documentId}`
                          : null,
                        typeof source.score === "number"
                          ? `score ${source.score.toFixed(3)}`
                          : null,
                        source.contentSha256
                          ? `sha256 ${source.contentSha256.slice(0, 16)}…`
                          : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </div>
                ))}
                {(block.sourceCount ?? 0) > (block.sources ?? []).length ? (
                  <p className="safety-note">
                    {`${(block.sourceCount ?? 0) - (block.sources ?? []).length} further source reference(s) are not listed.`}
                  </p>
                ) : null}
              </div>
            ))}
            {(receipt.prompt ?? []).map((message, i) => (
              <PromptMessageView
                key={i}
                message={message}
                label={`${i + 1}. ${message.role}`}
              />
            ))}
            {receipt.promptMessageCount > (receipt.prompt ?? []).length && (
              <p className="safety-note">
                {`${receipt.promptMessageCount - (receipt.prompt ?? []).length} further prompt message(s) are not shown; the byte total above covers all of them.`}
              </p>
            )}
            {(receipt.modelRequests ?? []).map((request) => (
              <details key={request.iteration}>
                <summary className="activity-label">
                  {`Model request ${request.iteration} · ${request.promptMessageCount} messages · ${formatBytes(request.promptBytes)}`}
                </summary>
                <div className="activity-rows">
                  {request.prompt.map((message, index) => (
                    <PromptMessageView
                      key={index}
                      message={message}
                      label={`${index + 1}. ${message.role}`}
                    />
                  ))}
                </div>
              </details>
            ))}
          </div>
        </details>

        <details>
          <summary className="activity-label">
            {`Tools offered · ${receipt.toolsOfferedCount}`}
          </summary>
          <div className="activity-rows">
            <p className="safety-note">
              Every tool this turn advertised to the model. The calls below
              record requests and their outcomes; a waiting or blocked request
              is not an executed call.
            </p>
            {offered.some((offer) => offer.description && offer.descriptionTruncated == null) ? (
              <p className="safety-note">
                Older descriptions may have been shortened without a recorded marker.
                These are saved snapshots, not current tool documentation.
              </p>
            ) : null}
            {offered.length === 0 ? (
              <div className="activity-row">
                <span className="activity-label">{receipt.toolsOfferedCount === 0 ? "No tools were offered" : "Offered-tool details were not retained"}</span>
              </div>
            ) : (
              offered.map((offer, index) => (
                <div key={`${offer.name}-${index}`} className="activity-entry">
                  {/* One text node, so the whole label reads as written. */}
                  <span className="activity-label">
                    {`${offer.name} · ${invoked.has(offer.name) ? "invoked" : waiting.has(offer.name) ? "waiting for approval" : recorded.has(offer.name) ? "attempt recorded" : receipt.toolCallCount > calls.length ? "not shown among retained calls" : "not invoked"}`}
                  </span>
                  {offer.description ? (
                    <span className="activity-detail">{offer.description}</span>
                  ) : offer.descriptionBytes ? (
                    <span className="activity-detail">Description not retained.</span>
                  ) : null}
                  {offer.descriptionTruncated ? (
                    <p className="safety-note">
                      Description shortened{offer.descriptionBytes != null ? ` · original ${formatBytes(offer.descriptionBytes)}` : ""}.
                    </p>
                  ) : null}
                  {offer.descriptionTruncated && offer.descriptionSha256 ? (
                    <code className="receipt-digest">{`sha256 ${offer.descriptionSha256}`}</code>
                  ) : null}
                </div>
              ))
            )}
            {receipt.toolsOfferedCount > offered.length && (
              <p className="safety-note">
                {`${receipt.toolsOfferedCount - offered.length} further offered tool(s) are not listed.`}
              </p>
            )}
          </div>
        </details>

        <details>
          <summary className="activity-label">
            {`Tool calls · ${receipt.toolCallCount}`}
          </summary>
          <div className="activity-rows">
            {calls.length === 0 ? (
              <div className="activity-row">
                <span className="activity-label">
                  {receipt.toolCallCount === 0 ? "No tools were invoked" : "Tool-call details were not retained"}
                </span>
              </div>
            ) : (
              calls.map((call, i) => (
                <div key={i}>
                  <div className="activity-row">
                    <span className="activity-label">
                      {`${call.tool} · ${call.outcome === "waiting" ? "waiting for approval" : call.outcome}`}
                    </span>
                    {call.detail ? (
                      <span className="activity-detail">{call.detail}</span>
                    ) : null}
                  </div>
                  {call.outcome !== "waiting" && <ToolApprovalProvenance approval={call.approval} consentId={call.consentId} />}
                  {call.arguments ? (
                    <PayloadView payload={call.arguments} label="arguments" />
                  ) : null}
                  {call.result ? (
                    <PayloadView payload={call.result} label="result" />
                  ) : null}
                </div>
              ))
            )}
            {receipt.toolCallCount > calls.length && (
              <p className="safety-note">
                {`${receipt.toolCallCount - calls.length} further tool call(s) are not listed.`}
              </p>
            )}
          </div>
        </details>
      </div>
      </ReceiptFrame>
    </>
  );
}

// Workflow step receipts are independent bounded records, not delegations or
// synthetic tool calls. Their list order is recorded execution order; a missing
// receipt must never shift an inferred workflow step index onto another agent.
export function WorkflowStepReceiptPanels({ receipts }: { receipts: ExecutionReceipt[] }) {
  return (
    <details className="activity activity-trace">
      <summary>Step execution receipts · {receipts.length}</summary>
      <div className="activity-rows">
        {receipts.map((receipt, index) => (
          <details key={`${receipt.correlationId ?? "step"}-${index}`}>
            <summary>
              Recorded execution {index + 1}{receipt.runtime.agent ? ` · @${receipt.runtime.agent}` : ""}
              {receipt.partial ? " · partial" : ""}
            </summary>
            <ExecutionReceiptPanel receipt={receipt} embedded />
          </details>
        ))}
      </div>
    </details>
  );
}

// A small glyph for a finalized step's outcome (running steps show a spinner).
function stepGlyph(kind: string): string {
  if (kind === "tool_result" || kind === "delegate" || kind === "workflow_step") return "✓";
  if (kind === "tool_denied") return "⊘";
  if (kind === "tool_error" || kind === "workflow_error") return "!";
  return "•";
}

// Renders the agent's activity: a live, animated view while the turn runs (the
// current tool spins, finished ones tick off), and a collapsed "Activity" trace
// once complete. Replaces the bare blinking cursor for tool-using turns.
export function ActivityPanel({ steps, live, continuationStatus }: {
  steps: ActivityStep[]; live: boolean; continuationStatus?: string | null;
}) {
  const activity: ActivityStep[] = [];
  const positions = new Map<string, number>();
  for (const step of steps) {
    const id = step.operationId;
    const position = id ? positions.get(id) : undefined;
    if (position === undefined) {
      if (id) positions.set(id, activity.length);
      activity.push(step);
    } else {
      activity[position] = step;
    }
  }
  const lastRunning =
    live && activity.some((step) => step.kind === "tool_start");
  const rows = activity.map((s, i) => {
    const running = live && s.kind === "tool_start";
    const stopped = s.kind === "tool_waiting" && (
      continuationStatus === "cancelled" ? "Turn cancelled"
        : continuationStatus === "expired" ? "Approval expired"
          : continuationStatus === "unknown" ? "Outcome unknown"
            : !live && (continuationStatus === "running" || continuationStatus === "dispatched")
              ? "Completion not confirmed" : null
    );
    return (
      <div key={s.operationId ?? `historical-${i}`} className={`activity-row${running ? " running" : ""}`}>
        {running ? (
          <span className="activity-spinner" aria-hidden="true" />
        ) : (
          <span className="activity-glyph" aria-hidden="true">
            {stepGlyph(stopped ? continuationStatus === "unknown" ? "tool_error" : "tool_denied" : s.kind)}
          </span>
        )}
        <span className="activity-label">{stopped || s.label}</span>
        {s.detail && s.kind !== "tool_waiting" && <span className="activity-detail">{s.detail}</span>}
      </div>
    );
  });

  if (live) {
    return (
      <div className="activity activity-live" aria-live="polite" aria-label="Agent activity">
        {rows}
        {!lastRunning && (
          <div className="activity-row running">
            <span className="activity-spinner" aria-hidden="true" />
            <span className="activity-label">
              {steps.length ? "Composing the answer…" : "Thinking…"}
            </span>
          </div>
        )}
      </div>
    );
  }

  if (steps.length === 0) return null;
  return (
    <details className="activity activity-trace">
      <summary>
        Activity · {activity.length} step{activity.length === 1 ? "" : "s"}
      </summary>
      <div className="activity-rows">{rows}</div>
    </details>
  );
}
