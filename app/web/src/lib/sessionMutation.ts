import type { Message } from "./types";

export const RECONCILIATION_DELAYS_MS = [250, 750, 1500] as const;
export const UNKNOWN_STREAM_OUTCOME =
  "Outcome unknown; refresh or leave and reselect the conversation to reconcile.";

export function isCurrentSessionGeneration(
  capturedSession: string | null,
  capturedGeneration: number,
  currentSession: string | null,
  currentGeneration: number,
): boolean {
  return (
    capturedSession === currentSession &&
    capturedGeneration === currentGeneration
  );
}

function subMillisecondMicros(timestamp: string): number {
  const digits = /\.\d{3}(\d{1,3})/.exec(timestamp)?.[1];
  return digits ? Number(digits.padEnd(3, "0")) : 0;
}

export function reconcileMessages(
  previous: Message[],
  fresh: Message[],
  removeIds: ReadonlySet<string> = new Set(),
): Message[] {
  const positions = new Map(fresh.map((message, index) => [message.id, index]));
  const byId = new Map<string, Message>();
  let cursor = 0;
  function appendFresh(end: number) {
    while (cursor < end) {
      const message = fresh[cursor++];
      byId.set(message.id, message);
    }
  }
  // A refresh may be just one turn. Use shared IDs as anchors so a full
  // response sets the order, but a partial one doesn't jump ahead of its prefix.
  for (const message of previous) {
    const index = positions.get(message.id);
    if (index === undefined) {
      if (!removeIds.has(message.id)) byId.set(message.id, message);
      continue;
    }
    appendFresh(index + 1);
    if (message.status !== "streaming" && fresh[index].status === "streaming") {
      byId.set(message.id, message);
    }
  }
  appendFresh(fresh.length);
  // Date.parse drops API microseconds. For exact ties, keep the server's
  // order: random IDs can otherwise change the comparison checkpoint.
  return [...byId.values()].sort(
    (left, right) =>
      Date.parse(left.createdAt) - Date.parse(right.createdAt) ||
      subMillisecondMicros(left.createdAt) - subMillisecondMicros(right.createdAt),
  );
}

export function replaceTemporaryMessageId(
  messages: Message[],
  temporaryId: string,
  durableId: string,
): Message[] {
  const temporary = messages.find((message) => message.id === temporaryId);
  if (!temporary) return messages;
  const durable = messages.find((message) => message.id === durableId);
  const replacement =
    durable?.role === "assistant" &&
    durable.status === "streaming" &&
    temporary.status !== "streaming"
      ? { ...temporary, id: durableId }
      : (durable ?? { ...temporary, id: durableId });
  return [
    ...messages.filter(
      (message) => message.id !== temporaryId && message.id !== durableId,
    ),
    replacement,
  ];
}

export function terminalMessage(messages: Message[], id: string): boolean {
  const message = messages.find((candidate) => candidate.id === id);
  return Boolean(message && message.status !== "streaming");
}
