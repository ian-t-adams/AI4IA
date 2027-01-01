import { useEffect, useRef, useState } from "react";
import { comparableModels, outputLimit, reviewedCandidate, type CandidateChoice } from "@/lib/composer";
import type { ChatParams, CompareOptions, ComparisonRequest, ModelEntry } from "@/lib/types";
import { ParamControls } from "./ParamControls";

type Choices = ReturnType<typeof comparableModels>;

function limitError(letter: "A" | "B", { model, price, params }: CandidateChoice) {
  const { min, max, valid } = outputLimit(model, params, price.minOutputTokens);
  return valid ? null : `Candidate ${letter}: set Max tokens to a whole number from ${min} to ${max.toLocaleString()}.`;
}

function Candidate({
  letter, choices, choice, other, change,
}: {
  letter: "A" | "B";
  choices: Choices;
  choice: CandidateChoice;
  other: string;
  change: (next: CandidateChoice) => void;
}) {
  const { model, price, deployment, params } = choice;
  const effective = reviewedCandidate(choice).params;
  const endpoint = model.options[deployment];
  const { priceInputPer1M: input, priceOutputPer1M: output, priceVersion } = price;
  return <fieldset className="candidate">
    <legend>Candidate {letter}</legend>
    <label>Model {letter}
      <select className="field-control" value={model.id} onChange={(event) => {
        const next = choices.find((item) => item.model.id === event.target.value);
        if (next) change({ ...next, deployment: 0, params: {} });
      }}>
        {choices.map(({ model: entry }) =>
          <option key={entry.id} value={entry.id} disabled={entry.id === other}>{entry.displayName} ({entry.id})</option>)}
      </select>
    </label>
    <label>Version, endpoint and processing scope
      <select className="field-control" value={deployment}
        onChange={(event) => change({ ...choice, deployment: Number(event.target.value) })}>
        {model.options.map((option, index) =>
          <option key={option.deploymentName} value={index}>
            {option.modelVersion || "Version unknown"} · {option.region || "Unknown"} · {option.deploymentName}
          </option>)}
      </select>
    </label>
    <span>Zone {endpoint.dataZone ?? "Unknown"}
      {" "}· scope {endpoint.residency || "Unknown"}</span>
    <span>Estimate: Unknown. {input == null && output == null ? "Token rates unknown." :
      <>{input == null ? "Unknown" : `$${input}`} in / {output == null ? "Unknown" : `$${output}`} out
        per 1M tokens ({priceVersion ?? "version unknown"})</>}</span>
    <details>
      <summary>Settings · {effective.max_tokens} max tokens · effort {effective.reasoning_effort ?? model.defaultReasoningEffort ?? "default"}
        {" "}· {effective.temperature == null ? "default sampling" : `temperature ${effective.temperature}, top P ${effective.top_p}`}</summary>
      <ParamControls reviewedMin={price.minOutputTokens} model={model} params={params}
        onChange={(next) => change({ ...choice, params: next })} />
    </details>
  </fieldset>;
}

export interface ReviewSnapshot {
  content: string;
  checkpointMessageId: string | null;
  historyCount: number;
  reviewedSystemPrompt: string | null;
  agent: string | null;
  selectedModel: string | null;
  params: ChatParams;
  models: ModelEntry[];
  options: CompareOptions | null;
}

export function ComparisonReview({ snapshot, busy, run, close }: {
  snapshot: ReviewSnapshot;
  busy: boolean;
  run: (request: ComparisonRequest) => void;
  close: () => void;
}) {
  const [frozen] = useState(snapshot);
  const { content, checkpointMessageId, reviewedSystemPrompt, historyCount, agent } = frozen;
  const choices = comparableModels(frozen.models, frozen.options);
  const [a, setA] = useState<CandidateChoice>(() => ({
    ...choices.find((item) => item.model.id === frozen.selectedModel) ?? choices[0],
    params: frozen.params, deployment: 0,
  }));
  const [b, setB] = useState<CandidateChoice>(() => ({
    ...(choices.find((item) => item.model.id !== a.model.id) ?? choices[1]),
    params: {}, deployment: 0,
  }));
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const changed = JSON.stringify(snapshot) !== JSON.stringify(frozen);
  const available = comparableModels(snapshot.models, snapshot.options);
  const pairAvailable = a.model.id !== b.model.id && [a, b].every((item) =>
    available.some((entry) => entry.model.id === item.model.id));
  const reason = changed || !pairAvailable ? "The conversation or settings changed. Close and review again."
    : agent ? "Compare is unavailable with a standing agent. Choose a chat without one."
    : !content ? "Enter a prompt in Text before comparing."
    : /^[\/@]/.test(content) ? "Compare accepts plain text only, not commands or agent mentions."
    : limitError("A", a) ?? limitError("B", b);
  return <section aria-label="Compare models" className="compare-review"
    onKeyDown={(event) => { if (event.key === "Escape" && !busy) close(); }}>
    <h3 tabIndex={-1} ref={heading}>Review comparison</h3>
    <blockquote>{content || "No prompt yet"}</blockquote>
    <p>Checkpoint: {checkpointMessageId ?? "Start of conversation"} · {historyCount} prior text messages.
      {" "}Instructions: {agent ? `Agent: ${agent}` : reviewedSystemPrompt ? "Conversation" : "Server default"}.</p>
    {reviewedSystemPrompt && !agent ? <details><summary>Conversation instructions</summary>
      <blockquote>{reviewedSystemPrompt}</blockquote></details> : null}
    <p>Documents, library, memory, tools: not included. No attachments, agents, devices or automatic summaries.</p>
    <fieldset disabled={busy} className="comparison-grid">
      <Candidate letter="A" choice={a} choices={choices} other={b.model.id} change={setA} />
      <Candidate letter="B" choice={b} choices={choices} other={a.model.id} change={setB} />
    </fieldset>
    <p>Run 2 submits this text to both choices. The gateway may try multiple backends.
      Usage and estimates may cover only the final response.</p>
    {reason && <p role="status">{reason}</p>}
    <div className="task-actions">
      <button type="button" className="btn" onClick={close} disabled={busy}>Back to Text</button>
      <button type="button" className="btn btn-primary" disabled={Boolean(reason) || busy}
        onClick={() => run({ content, checkpointMessageId, reviewedSystemPrompt,
          candidates: [reviewedCandidate(a), reviewedCandidate(b)] })}>Run 2</button>
    </div>
  </section>;
}
