import { useCallback, useState } from "react";
import type { ChatParams, GenerationRequest } from "@/lib/types";
import type { VoicePreferences } from "@/lib/voicePreferences";
import type { VideoDraft } from "@/lib/videoJobs";

export interface ComposerDraft {
  task: "Text" | "Image" | "Video" | "Voice";
  videoModel?: string;
  videoPrefill?: VideoDraft;
  text: string;
  liveText: string;
  textModel?: string;
  instructions?: string;
  params: ChatParams;
  image: GenerationRequest;
  voice?: VoicePreferences;
  uncertain?: { task: "Image" | "Compare"; intentId: string; submitted: string };
}

const emptyDraft: ComposerDraft = {
  task: "Text", text: "", liveText: "",
  params: { temperature: 0.7, top_p: 1, max_tokens: 1024 },
  image: { prompt: "", model: "" },
};

export function useComposerDraft(owner: string | null, sessionId: string | null) {
  const [drafts, setDrafts] = useState(new Map<string, ComposerDraft>());
  const key = JSON.stringify([owner, sessionId]);
  const draft = drafts.get(key) ?? emptyDraft;

  const update = useCallback((patch: Partial<ComposerDraft>, target = sessionId) => {
    const id = JSON.stringify([owner, target]);
    setDrafts((current) => new Map(current).set(id, {
      ...current.get(id) ?? emptyDraft,
      ...(patch.task || patch.videoModel ? { videoPrefill: undefined } : {}),
      ...patch,
    }));
  }, [owner, sessionId]);

  // Move, don't copy: a later New chat must not inherit the submitted draft.
  const activate = useCallback((id: string) => {
    setDrafts((current) => {
      const previous = current.get(key);
      if (!previous) return current;
      const next = new Map(current);
      next.delete(key);
      return next.set(JSON.stringify([owner, id]), previous);
    });
  }, [owner, key]);

  const discard = useCallback((id: string) => {
    setDrafts((current) => {
      const next = new Map(current);
      next.delete(JSON.stringify([owner, id]));
      return next;
    });
  }, [owner]);
  const hasDrafts = [...drafts.values()].some((d) => d.text.trim() || d.liveText.trim() || d.image.prompt.trim());
  return { draft, update, activate, discard, hasDrafts };
}
