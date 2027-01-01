import { useRef, type ReactNode } from "react";
import type { DisplayMessage } from "./MessageList";
import { estimate } from "./RunSummary";
import { replayableMessages } from "@/lib/composer";

export type ChooseResult = (id: string, candidate: "A" | "B") => void;

export function groupedMessages(messages: DisplayMessage[]) {
  const groups = new Map<string, DisplayMessage[]>();
  const rows: (DisplayMessage | DisplayMessage[])[] = [];
  for (const message of messages) {
    if (!message.comparison) {
      rows.push(message);
      continue;
    }
    const id = message.comparison.id;
    let group = groups.get(id);
    if (!group) {
      group = [];
      groups.set(id, group);
      rows.push(group);
    }
    group.push(message);
  }
  return rows;
}

export function ComparisonResults({ group, render, choose }: {
  group: DisplayMessage[];
  render: (message: DisplayMessage) => ReactNode;
  choose?: ChooseResult;
}) {
  const headings = useRef(new Map<string, HTMLHeadingElement>());
  const prompt = group.find((m) => m.role === "user");
  const letters = ["A", "B"] as const;
  const results = letters.map((letter) => group.find((m) => m.comparison?.candidate === letter));
  const selected = replayableMessages(group).find((m) => m.role === "assistant")?.comparison?.candidate;
  const estimates = results.flatMap((m) => m ? estimate(m) ?? [] : []);
  const subtotal = estimates.reduce((sum, usd) => sum + Math.round(usd * 1_000_000), 0) / 1_000_000;
  const settled = prompt && results.every((m) => m && m.status !== "streaming" && m.comparison?.selected === false);
  return <section aria-label="Model comparison" className="comparison-results">
    {prompt && render(prompt)}
    <div className="task-actions">
      {letters.map((letter) => <button type="button" className="btn btn-ghost" key={letter}
        onClick={() => headings.current.get(letter)?.focus()}>Jump to {letter}</button>)}
    </div>
    <div className="comparison-grid">
      {letters.map((letter, index) => {
        const message = results[index];
        return <section aria-label={`Result ${letter}`} key={letter}>
          <h3 ref={(node) => { if (node) headings.current.set(letter, node); }} tabIndex={-1}>{letter}</h3>
          {message ? render(message) : <p role="status">Outcome unknown</p>}
          {settled && choose && message?.status === "complete" && message.content.trim() && message.comparison &&
            <button type="button" className="btn" onClick={() => {
              if (message.comparison) choose(message.comparison.id, letter);
            }}>Continue with {letter}</button>}
        </section>;
      })}
    </div>
    <p>Known subtotal: {estimates.length ? `$${subtotal}` : "Unknown"} · {2 - estimates.length} of 2 estimates unknown.</p>
    <p role="status">{selected ? `Only the prompt and ${selected} are in context. The other answer is excluded.`
      : "Neither answer nor this prompt is in the next turn’s context."}</p>
  </section>;
}
