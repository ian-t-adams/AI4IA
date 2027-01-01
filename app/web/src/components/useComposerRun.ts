import { useLayoutEffect, useRef, useState } from "react";
import * as api from "@/lib/api";
import type { Message } from "@/lib/types";
import type { ComposerAction } from "./UnifiedComposer";
import type { ComposerDraft } from "./useComposerDraft";
import type { CurrentOwner } from "./MemoryPreferenceProvider";

function matchesTurn(messages: Message[], sessionId: string, action: ComposerAction, intentId: string) {
  if (messages.some((m) => m.sessionId !== sessionId)) return false;
  const [prompt, a, b] = messages;
  if (prompt?.role !== "user" || a?.role !== "assistant") return false;
  if (action.task === "Image") {
    return messages.length === 2 && prompt.intentId === intentId && a.intentId === intentId &&
      a.status === "complete" && a.attachments?.some((item) => item.kind === "image");
  }
  const group = action.task === "Select" ? action.comparisonId : intentId;
  return messages.length === 3 && messages.every((m) => m.comparison?.id === group) &&
    prompt.comparison?.candidate === null && a.comparison?.candidate === "A" &&
    b.role === "assistant" && b.comparison?.candidate === "B" &&
    [a, b].every((m) => m.comparison?.selected === (action.task === "Select" && m.comparison?.candidate === action.candidate));
}

export function useComposerRun({
  owner, blocked, ensureSession, begin, accept, update, report,
}: {
  owner: CurrentOwner;
  blocked: boolean;
  ensureSession: (wanted: () => boolean, consumer: boolean) => Promise<string>;
  begin: () => { current: () => boolean; release: () => void } | null;
  accept: (sessionId: string, messages: Message[], start?: number) => void;
  update: (patch: Partial<ComposerDraft>, sessionId: string) => void;
  report: (message: string | null) => void;
}) {
  const [operation, setOperation] = useState<{ owner: CurrentOwner; task: ComposerAction["task"] }>();
  const pending = operation?.owner === owner ? operation.task : null;
  const active = useRef<ReturnType<typeof begin>>(null);
  useLayoutEffect(() => () => {
    active.current?.release();
    active.current = null;
  }, [owner]);
  async function run(action: ComposerAction) {
    if (blocked || pending) return;
    const turn = begin();
    if (!turn) return;
    const { current } = turn;
    active.current = turn;
    setOperation({ owner, task: action.task });
    report(null);
    const start = performance.now();
    let id: string | undefined;
    let intentId = "";
    try {
      intentId = crypto.randomUUID();
      id = await ensureSession(current, true);
      if (!current()) return;
      const result = action.task === "Image"
        ? await api.generateSessionImage({ sessionId: id, intentId, ...action.request })
        : action.task === "Compare"
          ? await api.compareModels({ sessionId: id, intentId, ...action.request })
          : await api.selectComparison(id, action.comparisonId, action.candidate);
      if (!current()) return;
      if (!matchesTurn(result.messages, id, action, intentId)) {
        throw new Error("The response did not match this conversation.");
      }
      accept(id, result.messages, action.task === "Select" ? undefined : start);
      if (action.task === "Image") update({ image: { ...action.request, prompt: "" } }, id);
      if (action.task === "Compare") update({ text: "" }, id);
    } catch (error) {
      if (!current()) return;
      if (!id) {
        report(error instanceof Error ? error.message : "Could not open this conversation.");
        return;
      }
      const conflict = error instanceof api.ApiError && error.status === 409;
      const rejected = error instanceof api.ApiError && error.status < 500 &&
        !["intent_in_progress", "intent_outcome_unknown"].includes(error.code ?? "");
      if (rejected && !conflict) {
        report(error.detail);
        return;
      }
      // A lost response is not evidence of rejection. Read once; never replay the POST.
      const notice = "Outcome unknown. Check the transcript before starting another run. Nothing was resubmitted.";
      if (!rejected && action.task !== "Select") {
        update({ uncertain: {
          task: action.task, intentId,
          submitted: action.task === "Image" ? action.request.prompt : action.request.content,
        } }, id);
      } else report(conflict ? "The conversation or reviewed settings changed. Reopen the conversation and review again." : notice);
      try {
        const messages = await api.listMessages(id);
        if (current()) accept(id, messages);
      } catch {
        if (current()) report("Could not refresh the conversation. Reopen it to check the outcome.");
      }
    } finally {
      if (active.current === turn) {
        turn.release();
        active.current = null;
        setOperation(undefined);
      }
    }
  }
  return { pending, run };
}
