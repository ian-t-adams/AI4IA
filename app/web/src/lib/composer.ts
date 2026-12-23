import type { ChatParams, CompareCandidate, CompareOptions, ImageOptionsResponse, Message, ModelEntry } from "./types";

type ReplayRow = Pick<Message, "id" | "role" | "content" | "comparison" | "fromCommand"> &
  Partial<Pick<Message, "status">>;

export function replayableMessages<T extends ReplayRow>(messages: T[]) {
  const prompts = new Map<string, T>();
  const choices = new Map<string, T | null>();
  for (const row of messages) {
    const group = row.comparison;
    if (!group) continue;
    if (row.role === "user" && group.candidate === null && !row.fromCommand) prompts.set(group.id, row);
    if (!group.selected) continue;
    const valid = !choices.has(group.id) && row.role === "assistant" && group.candidate &&
      !row.fromCommand && row.status === "complete" && row.content.trim();
    choices.set(group.id, valid ? row : null);
  }
  return messages.filter((row) => {
    const { comparison, fromCommand, role, status, content } = row;
    if (fromCommand || role === "system") return false;
    if (comparison) {
      const prompt = prompts.get(comparison.id);
      const choice = choices.get(comparison.id);
      return prompt && choice && (row === prompt || row === choice);
    }
    return role === "user" || (status !== "error" && status !== "cancelled" && Boolean(content.trim()));
  });
}

export function directModels(images: ImageOptionsResponse | null) {
  return images?.directGeneration === true && images.enabled !== false
    ? images.models.filter((model) => model.id && model.sizes.length && model.qualities.length)
    : [];
}

export function textModels(models: ModelEntry[]) {
  return models.filter((model) => model.conversational && model.runtimeEnabled !== false && model.options.length);
}

export function modelLabel(model: Pick<ModelEntry, "displayName" | "category" | "options">) {
  const versions = [...new Set(model.options.map((o) => o.modelVersion).filter(Boolean))];
  return [model.displayName, ...versions, model.category === "router" ? "Routing" : ""].filter(Boolean).join(" · ");
}

export function comparableModels(models: ModelEntry[], options: CompareOptions | null) {
  if (options?.enabled !== true || options.maxCandidates !== 2) return [];
  return textModels(models).flatMap((model) => {
    const price = options.models.find((item) => item.id === model.id);
    // Earlier comparison servers didn't advertise or honor reviewed limits.
    return price && Number.isSafeInteger(price.minOutputTokens) && price.minOutputTokens > 0 &&
      model.category !== "router" ? [{ model, price }] : [];
  });
}

export type CandidateChoice = ReturnType<typeof comparableModels>[number] & {
  deployment: number;
  params: ChatParams;
};

export function outputLimit(model: ModelEntry | null | undefined, params: ChatParams, reviewedMin?: number) {
  const max = model?.maxOutputTokens ?? 32000;
  const min = reviewedMin ?? 1;
  const requested = params.max_tokens ?? Math.min(1024, max);
  const value = reviewedMin === undefined ? Math.min(requested, max) : requested;
  return { min, max, value, valid: Number.isSafeInteger(value) && value >= min && value <= max };
}

export function reviewedCandidate({ model, price, deployment, params }: CandidateChoice): CompareCandidate {
  const { region, dataZone, deploymentName, residency, modelVersion } = model.options[deployment];
  const effort = model.reasoningEffortOptions.includes(params.reasoning_effort ?? "")
    ? params.reasoning_effort : undefined;
  const sampling = model.supportsSampling && (!model.samplingRequiresNoReasoning || effort === "none");
  return {
    model: model.id,
    ...(region ? { region } : {}),
    ...(dataZone ? { dataZone } : {}),
    params: {
      max_tokens: outputLimit(model, params, price.minOutputTokens).value,
      ...(effort ? { reasoning_effort: effort } : {}),
      ...(sampling ? { temperature: params.temperature ?? 0.7, top_p: params.top_p ?? 1 } : {}),
    },
    reviewed: {
      deploymentName, residency, modelVersion: modelVersion ?? null,
      priceVersion: price.priceVersion ?? null,
      priceInputPer1M: price.priceInputPer1M ?? null,
      priceOutputPer1M: price.priceOutputPer1M ?? null,
    },
  };
}
