"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, getCompareOptions } from "@/lib/api";
import { comparableModels, directModels, modelLabel, replayableMessages } from "@/lib/composer";
import type { CompareOptions, ComparisonRequest, GenerationRequest, ImageModelOption, ImageOptionsResponse, Message, ModelEntry } from "@/lib/types";
import type { VoicePreferences } from "@/lib/voicePreferences";
import { ComparisonReview } from "./ComparisonReview";
import { ImageRetirementLink } from "./ImageRetirementLink";
import { ModelFinder, type ModelChoice } from "./ModelFinder";
import type { ComposerDraft } from "./useComposerDraft";
import { VideoPrompt, type useVideoCatalog } from "./VideoPrompt";

export type ComposerAction =
  | { task: "Image"; request: GenerationRequest }
  | { task: "Compare"; request: ComparisonRequest }
  | { task: "Select"; comparisonId: string; candidate: "A" | "B" };

function ImagePrompt({ models, savedModels, image, update, busy, run }: {
  models: ImageModelOption[];
  savedModels: string[];
  image: GenerationRequest;
  update: (image: GenerationRequest) => void;
  busy: boolean;
  run: (action: ComposerAction) => void;
}) {
  const selected = image.model ? [image.model] : savedModels;
  const missing = selected.filter((id) => !models.some((entry) => entry.id === id));
  const model = selected.length === 0 ? models[0]
    : selected.length === 1 ? models.find((entry) => entry.id === selected[0]) : undefined;
  const size = image.size ?? model?.sizes[0];
  const quality = image.quality ?? model?.qualities[0];
  const price = model?.prices.find((item) => item.size === size && item.quality === quality);
  const prompt = image.prompt.trim();
  const valid = model && size && quality && model.sizes.includes(size) && model.qualities.includes(quality);
  return <fieldset className="image-prompt" disabled={busy}>
    <div className="task-fields">
      <label>Image model
        <select className="field-control" value={model?.id ?? ""}
          onChange={(event) => update({ model: event.target.value, prompt: image.prompt })}>
          {!model && <option value="" disabled>{missing.length
            ? `${missing.join(", ")} (unavailable)` : "Choose one model"}</option>}
          {models.map((entry) => <option key={entry.id} value={entry.id}>{entry.displayName} ({entry.id})</option>)}
        </select>
      </label>
      <label>Size
        <select className="field-control" value={size} onChange={(event) => update({ ...image, size: event.target.value })}>
          {model?.sizes.map((s) => <option key={s}>{s}</option>)}
        </select>
      </label>
      <label>Quality
        <select className="field-control" value={quality} onChange={(event) => update({ ...image, quality: event.target.value })}>
          {model?.qualities.map((q) => <option key={q}>{q}</option>)}
        </select>
      </label>
    </div>
    {!model && <span role="status">Choose an available model to generate one image.</span>}
    {model?.retirementNotice && <div role="status">
      <span>{model.retirementNotice}</span>{" "}<ImageRetirementLink />
    </div>}
    <div className="composer-card">
      <textarea className="composer-textarea" rows={2} aria-label="Image prompt" placeholder="Describe the image"
        value={image.prompt} maxLength={4000} onChange={(event) => update({ ...image, prompt: event.target.value })} />
      <div className="composer-toolbar">
        <span aria-live="polite">Prompt only · Scope: {model?.residencies.join(", ") || "Unknown"} · Estimate: {
          price?.costKnown && price.estimatedCostUsd != null
            ? `$${price.estimatedCostUsd} per image` : "Unknown"}</span>
        <button className="btn btn-primary" type="button" disabled={!prompt || !valid}
          onClick={() => { if (model && valid) run({ task: "Image", request: { model: model.id, prompt, size, quality } }); }}>
          Generate
        </button>
      </div>
    </div>
  </fieldset>;
}

export function UnifiedComposer({
  children, contextAction, pilot, draft, update, sessionId, models, selectedModel, images, savedImageModels = [], video, voices, voice,
  start, startBlocked, messages, agent, systemPrompt, busy, pending, run, live, reviewBlocked,
}: {
  children: ReactNode;
  contextAction?: ReactNode;
  pilot: boolean;
  draft: ComposerDraft;
  update: (patch: Partial<ComposerDraft>) => void;
  sessionId: string | null;
  models: ModelEntry[];
  selectedModel: string | null;
  images: ImageOptionsResponse | null;
  savedImageModels?: string[];
  video: ReturnType<typeof useVideoCatalog>;
  voices: ModelChoice[];
  voice: VoicePreferences;
  start: () => void;
  startBlocked: string | null;
  messages: Message[];
  agent: string | null;
  systemPrompt: string;
  busy: boolean;
  pending: ComposerAction["task"] | null;
  run: (action: ComposerAction) => Promise<void>;
  live: boolean;
  reviewBlocked: string | null;
}) {
  const [finder, setFinder] = useState(false);
  const [review, setReview] = useState(false);
  const [options, setOptions] = useState<CompareOptions | null>();
  const [optionsFailed, setOptionsFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const compareButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (pilot) return;
    let current = true;
    getCompareOptions().then(
      (value) => { if (current) setOptions(value); },
      (reason: unknown) => {
        if (!current) return;
        setOptions(null);
        // A server without the compare endpoint answers 404, so Compare is
        // genuinely unavailable there; any other failure can be retried.
        setOptionsFailed(!(reason instanceof ApiError && reason.status === 404));
      },
    );
    return () => { current = false; };
  }, [pilot, refresh]);
  const reloadOptions = () => {
    setOptions(undefined);
    setOptionsFailed(false);
    setRefresh((v) => v + 1);
  };
  const [previousId, setPreviousId] = useState(sessionId);
  if (previousId !== sessionId) {
    setPreviousId(sessionId);
    setReview(false);
    setFinder(false);
  }
  if (pilot) return children;
  const imageModels = directModels(images);
  const task = live || (draft.task === "Image" && !imageModels.length) ||
    (draft.task === "Video" && !video.catalog) ||
    (draft.task === "Voice" && !voices.length) ? "Text" : draft.task;
  const selected = models.find((item) => item.id === selectedModel);
  const locked = busy || pending !== null || live;
  const compareReason = reviewBlocked ?? (task !== "Text" ? "Choose Text to compare."
    : options === undefined ? "Checking comparison availability…"
    : optionsFailed ? "Compare options could not be loaded."
    : !options?.enabled ? "Compare is unavailable on this server."
    : comparableModels(models, options).length < 2 ? "Compare needs two available fixed text models."
    : null);
  const history = review ? replayableMessages(messages) : [];
  const choose = (item: ModelChoice) => {
    setFinder(false);
    if (locked) return;
    if (item.task === "Text") update({ task: item.task, textModel: item.id });
    if (item.task === "Video") update({ task: item.task, videoModel: item.id });
    if (item.task === "Image") update({ task: item.task, image: item.id === draft.image.model
      ? draft.image : { model: item.id, prompt: draft.image.prompt } });
    if (item.task === "Voice") update({ task: item.task, voice: {
      ...voice, provider: item.provider,
      ...(item.provider === "speech_voice_live" ? { speechModel: item.id } : { model: item.id }),
    } });
  };
  const closeReview = () => {
    setReview(false);
    compareButton.current?.focus();
  };
  const showReview = review && task === "Text" && !live && !reviewBlocked;
  const hasImages = messages.some((message) => message.attachments?.some((item) => item.kind === "image"));
  const uncertain = draft.uncertain;
  const recovered = uncertain && (uncertain.task === "Image"
    ? messages.some((m) => m.intentId === uncertain.intentId && m.role === "assistant" &&
        m.status === "complete" && m.attachments?.some((item) => item.kind === "image"))
    : ["A", "B"].every((letter) => messages.some((m) => m.comparison?.id === uncertain.intentId &&
        m.comparison.candidate === letter && m.status !== "streaming")));
  return <div className="unified-composer" data-review={showReview} data-expanded={showReview || task !== "Text"}>
    <div className="composer-inner task-panel">
      <div className="task-actions" role="group" aria-label="Composer tasks">
        {(["Text", "Image", "Video", "Voice"] as const).map((name) =>
          (name === "Image" && !imageModels.length) || (name === "Video" && !video.catalog) ||
          (name === "Voice" && !voices.length) ? null :
            <button type="button" className="btn btn-ghost" aria-pressed={task === name} key={name}
              disabled={locked} onClick={() => { setReview(false); update({ task: name }); }}>{name}</button>)}
        {task === "Text" && !showReview && !live && contextAction}
        <button className="btn btn-ghost find-button" type="button" disabled={locked || showReview}
          onClick={() => setFinder(true)}>Find a model</button>
        <button className="btn" type="button" ref={compareButton} aria-expanded={showReview}
          aria-describedby={compareReason && task === "Text" && !live ? "compare-reason" : undefined}
          disabled={locked || Boolean(compareReason || draft.uncertain)}
          onClick={() => setReview(!review)}>Compare</button>
      </div>
      {compareReason && task === "Text" && !live && <span id="compare-reason">{compareReason}</span>}
      {optionsFailed && !reviewBlocked && task === "Text" && !live && <>{" "}<button type="button"
        className="btn btn-ghost" onClick={reloadOptions}>Reload compare options</button></>}
      {video.failed && <span role="status">Video options could not be loaded. <button type="button"
        className="btn btn-ghost" onClick={video.refresh}>Reload video options</button></span>}
      {finder && !locked && <ModelFinder models={models} images={imageModels} video={video.catalog} voices={voices}
        close={() => setFinder(false)} choose={choose} />}
      {pending ? <div role="status">{pending === "Compare" ? "A: waiting · B: waiting"
        : pending === "Image" ? "Generating one image…" : "Saving your choice…"}</div> : null}
      {uncertain && !pending && <div className="task-actions">
        <span role={recovered ? "status" : "alert"}>{recovered
          ? "Recovered the result from the conversation."
          : "Outcome unknown. You may still be charged. Check the transcript before starting a new run."}
          {" "}Nothing was resubmitted. Acknowledging clears the submitted prompt without retrying.</span>
        <button type="button" className="btn" disabled={locked} onClick={() => update({
          uncertain: undefined,
          ...(uncertain.task === "Image" && draft.image.prompt.trim() === uncertain.submitted
            ? { image: { ...draft.image, prompt: "" } } : {}),
          ...(uncertain.task === "Compare" && draft.text.trim() === uncertain.submitted ? { text: "" } : {}),
        })}>{recovered ? "Acknowledge result" : "Acknowledge unknown outcome"}</button>
      </div>}
      {showReview && <ComparisonReview snapshot={{
        content: draft.text.trim(), reviewedSystemPrompt: systemPrompt || null, agent,
        checkpointMessageId: history.at(-1)?.id ?? null, historyCount: history.length,
        models, selectedModel, options: options ?? null, params: draft.params,
      }} busy={locked || Boolean(reviewBlocked || draft.uncertain)} close={closeReview} run={async (request) => {
        await run({ task: "Compare", request });
        setReview(false);
        reloadOptions();
      }} />}
      {task === "Image" && <ImagePrompt models={imageModels} savedModels={savedImageModels} image={draft.image}
        busy={locked || Boolean(draft.uncertain || reviewBlocked)}
        update={(image) => update({ image })} run={run} />}
      {task === "Image" && reviewBlocked && <span role="status">{reviewBlocked}</span>}
      {task === "Video" && video.catalog && <VideoPrompt key={sessionId ?? ""}
        prefill={draft.videoPrefill} onSubmit={() => update({ videoPrefill: undefined })}
        catalog={video.catalog} selected={draft.videoModel} choose={(videoModel) => update({ videoModel })}
        refresh={video.refresh} busy={locked || Boolean(draft.uncertain || reviewBlocked)} />}
      {task === "Video" && reviewBlocked && <span role="status">{reviewBlocked}</span>}
      {task === "Voice" && <div className="task-actions">
        <span>Live voice · {voice.provider === "speech_voice_live" ? voice.speechModel : voice.model ?? "Provider default"}
          {" "}· Estimate: Unknown.{startBlocked && <>{" "}<span role="status">{startBlocked}</span></>}</span>
        <button className="btn btn-primary" type="button" disabled={locked || Boolean(startBlocked)} onClick={start}>
          Start talking
        </button>
      </div>}
      {task === "Text" && !showReview && !live && selected && <span className="task-detail">
        {modelLabel(selected)} · Scope: {[...new Set(selected.options.map((o) => o.residency))].join(", ") || "Unknown"}
        {" "}· Estimate: Unknown{hasImages && " · Generated images are not sent to text models."}
      </span>}
    </div>
    <div hidden={showReview || task !== "Text"}>{children}</div>
  </div>;
}
