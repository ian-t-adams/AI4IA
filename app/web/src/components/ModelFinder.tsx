import { useState } from "react";
import { createPortal } from "react-dom";
import { modelLabel, textModels } from "@/lib/composer";
import type { ImageModelOption, ModelEntry } from "@/lib/types";
import type { VoiceProvider, VoiceProviderId } from "@/lib/voiceLive";
import { videoSettings, videoStatus, type VideoCapability } from "@/lib/videoJobs";
import { DialogFrame } from "./DialogFrame";
import { ImageRetirementLink } from "./ImageRetirementLink";

export type ModelChoice = {
  id: string;
  label: string;
  description: string;
  retirementNotice?: string | null;
} & ({ task: "Text" | "Image" | "Video" } | { task: "Voice"; provider: VoiceProviderId });

export function voiceChoices(providers: VoiceProvider[], realtime: ModelEntry[]): ModelChoice[] {
  return providers.flatMap((provider) => {
    const entries = provider.id === "speech_voice_live"
      ? provider.managedModels.map((entry) => ({ id: entry.id, label: entry.displayName }))
      : realtime.filter((model) => model.runtimeEnabled !== false && model.options.length)
        .map((model) => ({ id: model.id, label: modelLabel(model) }));
    return entries.map(({ id, label }) => ({
      id, label, task: "Voice" as const, provider: provider.id,
      description: `${provider.displayLabel} · live conversation`,
    }));
  });
}

export function ModelFinder({ models, images, video, voices, choose, close }: {
  models: ModelEntry[];
  images: ImageModelOption[];
  video: VideoCapability | null;
  voices: ModelChoice[];
  choose: (choice: ModelChoice) => void;
  close: () => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("All");
  const choices: ModelChoice[] = [
    ...textModels(models).map((model) => ({
      task: "Text" as const, id: model.id, label: modelLabel(model),
      description: `${model.category} · ${model.format} · ${model.category === "router" ? "routes a chat request" : "answers in text"}`,
    })),
    ...images.map((image) => ({
      task: "Image" as const, id: image.id,
      label: modelLabel(models.find((m) => m.id === image.id) ?? { displayName: image.displayName, options: [], category: "image" }),
      description: `${image.provider} · generates one image`,
      retirementNotice: image.retirementNotice,
    })),
    ...(video ? video.profiles.map((profile) => ({
      task: "Video" as const, id: profile.id, label: profile.fullName,
      description: `${videoStatus(video, profile)} · ${videoSettings(profile)}`,
    })) : []),
    ...voices,
  ];
  const matches = choices.filter((item) =>
    (filter === "All" || item.task === filter) && query.trim().toLowerCase().split(/\s+/).every(
      (term) => `${item.id} ${item.label} ${item.task} ${item.description} ${item.retirementNotice ?? ""}`.toLowerCase().includes(term),
    ));
  return createPortal(<DialogFrame ariaLabel="Find a model" onClose={close} overlayPadding={12}>
    <section className="model-finder" onClick={(event) => event.stopPropagation()}>
      <h2>Find a model</h2>
      <div className="finder-search">
        <input className="field-control" type="search" aria-label="Search models"
          placeholder="Name, ID, type or version" value={query} onChange={(event) => setQuery(event.target.value)} />
        <select aria-label="Filter by task" className="field-control" value={filter}
          onChange={(event) => setFilter(event.target.value)}>
          {["All", ...new Set(choices.map((item) => item.task))].map((task) =>
            <option key={task} value={task}>{task === "All" ? "All tasks" : task}</option>)}
        </select>
      </div>
      <span role="status">{matches.length ? `${matches.length} model choices` : "No models match."}</span>
      <div className="finder-list">
        {matches.map((item) => <button type="button"
          key={`${item.task}:${item.task === "Voice" ? item.provider : ""}:${item.id}`}
          onClick={() => choose(item)}>
          <strong>{item.label}</strong> <span>{item.id}</span>
          <span>{item.task} · {item.description}{item.retirementNotice && <> · {item.retirementNotice}</>}</span>
        </button>)}
      </div>
      {matches.some((item) => item.retirementNotice) && <ImageRetirementLink />}
      <button type="button" className="btn" onClick={close}>Close</button>
    </section>
  </DialogFrame>, document.body);
}
