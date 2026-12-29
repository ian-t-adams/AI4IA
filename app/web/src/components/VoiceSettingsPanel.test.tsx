// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { VoiceSettingsPanel, type VoiceSettingsPanelProps } from "./VoiceSettingsPanel";
import {
  DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
  DEFAULT_VOICE_SETTINGS,
  type VoiceProvider,
} from "@/lib/voiceLive";
import { voiceProviderCatalog } from "@/lib/data/voice_provider_catalog";

afterEach(() => {
  cleanup();
});

const MODELS = [
  { id: "gpt-realtime", displayName: "GPT Realtime" },
  { id: "gpt-realtime-mini", displayName: "GPT Realtime Mini" },
  { id: "gpt-realtime-2", displayName: "GPT Realtime 2" },
];

const PROVIDERS = voiceProviderCatalog.providers.map(
  (provider: (typeof voiceProviderCatalog.providers)[number]) => ({
  id: provider.id,
  displayLabel: provider.displayLabel,
  description: provider.description,
  }),
);

function setup(overrides: Partial<VoiceSettingsPanelProps> = {}) {
  const onProviderChange = vi.fn();
  const onModelChange = vi.fn();
  const onVoiceChange = vi.fn();
  const onSpeechModelChange = vi.fn();
  const onSettingsChange = vi.fn();
  const onSpeechSettingsChange = vi.fn();
  const onReset = vi.fn();
  const props: VoiceSettingsPanelProps = {
    providers: PROVIDERS,
    provider: "azure_openai",
    onProviderChange,
    activeProvider: voiceProviderCatalog.providers[0],
    models: MODELS,
    defaultModelLabel: "Default (GPT Realtime)",
    explicitModel: null,
    onModelChange,
    speechModel: "gpt-realtime",
    onSpeechModelChange,
    voice: "alloy",
    onVoiceChange,
    settings: DEFAULT_VOICE_SETTINGS,
    onSettingsChange,
    speechSettings: DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
    onSpeechSettingsChange,
    onReset,
    locked: false,
    ...overrides,
  };
  const user = userEvent.setup();
  const view = render(<VoiceSettingsPanel {...props} />);
  return {
    rerender: (changes: Partial<VoiceSettingsPanelProps>) =>
      view.rerender(<VoiceSettingsPanel {...props} {...changes} />),
    user,
    onProviderChange,
    onModelChange,
    onVoiceChange,
    onSpeechModelChange,
    onSettingsChange,
    onSpeechSettingsChange,
    onReset,
  };
}

describe("VoiceSettingsPanel", () => {
  it("keeps both Speech checkboxes beside their labels inside the inspector", async () => {
    const style = document.createElement("style");
    style.textContent = readFileSync(resolve("src", "app", "globals.css"), "utf8");
    document.head.append(style);
    try {
      const { user, onSpeechSettingsChange, onSettingsChange } = setup({
        provider: "speech_voice_live",
        activeProvider: voiceProviderCatalog.providers[1],
      });
      const panel = document.querySelector(".voice-settings-panel")!;
      panel.parentElement!.classList.add("inspector-body");
      const interrupt = screen.getByRole("checkbox", { name: "Stop the reply when I start talking" });
      const trim = screen.getByRole("checkbox", { name: "Let Azure trim interrupted replies" });
      for (const control of [interrupt, trim]) {
        const label = control.closest("label")!;
        expect(getComputedStyle(label).flexDirection).toBe("row");
        expect(getComputedStyle(label).minHeight).toBe("44px");
      }
      expect(trim).toHaveAccessibleDescription(/Keeps only the part you heard/);
      expect(interrupt.compareDocumentPosition(screen.getByText("Audio controls")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(onSpeechSettingsChange).not.toHaveBeenCalled();
      expect(onSettingsChange).not.toHaveBeenCalled();
      await user.click(screen.getByText("Let Azure trim interrupted replies", { exact: true }));
      expect(onSpeechSettingsChange).toHaveBeenCalledExactlyOnceWith({
        ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
        autoTruncate: !DEFAULT_SPEECH_VOICE_LIVE_SETTINGS.autoTruncate,
      });
    } finally {
      style.remove();
    }
  });

  it("keeps full-width fields and discloses managed processing without changing settings", async () => {
    const { user, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
    });
    for (const name of ["Temperature", "Speaking rate"]) {
      expect(screen.getByRole("spinbutton", { name })).toHaveStyle({
        width: "100%", minWidth: "0", minHeight: "44px",
      });
    }
    const summary = screen.getByText("Input processing", { exact: true });
    expect(summary.closest("details")).not.toHaveAttribute("open");
    await user.click(summary);
    expect(summary.closest("details")).toHaveAttribute("open");
    expect(screen.getByText("Managed by Azure Speech")).toBeVisible();
    expect(onSpeechSettingsChange).not.toHaveBeenCalled();
  });

  it.each(["preview", "ga"] as const)("keeps RT2 selectable under the %s selector", async (protocol) => {
    const { user, rerender, onModelChange } = setup({ openaiRealtimeProtocol: protocol });
    const model = screen.getByRole("combobox", { name: "Realtime model" });
    await user.selectOptions(model, "gpt-realtime-2");
    expect(onModelChange).toHaveBeenCalledWith("gpt-realtime-2");
    rerender({ explicitModel: "gpt-realtime-2" });
    expect(model).toHaveValue("gpt-realtime-2");
    expect(model).not.toHaveAttribute("aria-invalid");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps an unavailable saved model visible and requires an explicit replacement", async () => {
    const { user, rerender, onModelChange } = setup({ explicitModel: "unavailable-realtime" });
    const model = screen.getByRole("combobox", { name: "Realtime model" });
    expect(model).toHaveValue("unavailable-realtime");
    expect(model).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("Choose an available model or Default");
    expect(onModelChange).not.toHaveBeenCalled();

    await user.selectOptions(model, "gpt-realtime-mini");
    expect(onModelChange).toHaveBeenCalledWith("gpt-realtime-mini");
    rerender({ explicitModel: "gpt-realtime-mini" });
    expect(model).toHaveValue("gpt-realtime-mini");
    expect(model).not.toHaveAttribute("aria-invalid");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("discloses GA temperature limits without changing saved preview or Speech settings", async () => {
    const { user, rerender, onSettingsChange } = setup({
      settings: { ...DEFAULT_VOICE_SETTINGS, temperature: 0.8 },
      openaiRealtimeProtocol: "ga",
    });
    const temperature = screen.getByRole("spinbutton", { name: "Temperature" });
    expect(temperature).toBeDisabled();
    expect(temperature).toHaveValue(null);
    expect(temperature).toHaveAccessibleDescription(
      "Temperature is not configurable with GA Realtime.",
    );
    await user.type(temperature, "0.7");
    expect(onSettingsChange).not.toHaveBeenCalled();

    rerender({ openaiRealtimeProtocol: "preview" });
    expect(temperature).toBeEnabled();
    expect(temperature).toHaveValue(0.8);
    expect(temperature).not.toHaveAttribute("aria-describedby");
    await user.clear(temperature);
    expect(onSettingsChange).toHaveBeenCalled();

    rerender({
      openaiRealtimeProtocol: "ga",
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
    });
    expect(temperature).toBeEnabled();
    expect(temperature).not.toHaveAttribute("aria-describedby");
  });

  it("disables Temperature for a Speech model without sampling and keeps the saved value", async () => {
    const speech = voiceProviderCatalog.providers[1];
    const { user, rerender, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: speech.capabilities.voices.default,
      speechModel: "gpt-5.6-terra",
      speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, temperature: 0.5 },
    });
    const temperature = screen.getByRole("spinbutton", { name: "Temperature" });
    expect(temperature).toBeDisabled();
    expect(temperature).toHaveValue(null);
    expect(temperature).toHaveAccessibleDescription(
      "Temperature is not configurable with GPT-5.6 Terra.",
    );
    await user.type(temperature, "0.7");
    expect(onSpeechSettingsChange).not.toHaveBeenCalled();

    // Control: a model with sampling shows the saved value and takes edits.
    rerender({ speechModel: "gpt-realtime" });
    expect(temperature).toBeEnabled();
    expect(temperature).toHaveValue(0.5);
    expect(temperature).not.toHaveAttribute("aria-describedby");
    await user.clear(temperature);
    expect(onSpeechSettingsChange).toHaveBeenCalledWith(
      expect.objectContaining({ temperature: null }),
    );
  });

  it.each(voiceProviderCatalog.providers[1].managedModels)(
    "offers Temperature for $id only if the model has sampling",
    (model) => {
      const speech = voiceProviderCatalog.providers[1];
      setup({
        provider: "speech_voice_live",
        activeProvider: speech,
        voice: speech.capabilities.voices.default,
        speechModel: model.id,
        speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, temperature: 0.5 },
      });
      const temperature = screen.getByRole("spinbutton", { name: "Temperature" });
      if (model.samplingSupported) {
        expect(temperature).toBeEnabled();
        expect(temperature).toHaveValue(0.5);
        expect(temperature).not.toHaveAttribute("aria-describedby");
      } else {
        expect(temperature).toBeDisabled();
        expect(temperature).toHaveAccessibleDescription(
          `Temperature is not configurable with ${model.displayName}.`,
        );
      }
    },
  );

  it("renders controls directly without a nested disclosure or dialog", () => {
    setup();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector("details")).toBeNull();
    expect(screen.queryByText("Voice settings")).toBeNull();
    expect(screen.getByRole("combobox", { name: "Provider" })).toBeInTheDocument();
  });

  it("offers the server-advertised providers and defaults to Azure OpenAI", () => {
    setup();
    const select = screen.getByRole("combobox", { name: "Provider" });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Azure OpenAI",
      "Azure Speech",
    ]);
    expect(select).toHaveAccessibleDescription(PROVIDERS[0].description);
    for (const option of within(select).getAllByRole("option")) {
      expect(option).not.toHaveAttribute("title");
    }
  });

  it("only lists realtime catalog models plus the default option", () => {
    setup();
    const select = screen.getByRole("combobox", { name: "Realtime model" });
    const options = within(select).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      "Default (GPT Realtime)",
      "GPT Realtime",
      "GPT Realtime Mini",
      "GPT Realtime 2",
    ]);
  });

  it("lists every REALTIME_VOICES entry in the voice select", () => {
    setup();
    const select = screen.getByRole("combobox", { name: "Voice" });
    const options = within(select).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(
      expect.arrayContaining(["alloy", "marin", "cedar", "shimmer"]),
    );
  });

  it("exposes advanced audio controls without an instructions field", () => {
    setup();
    expect(screen.queryByRole("textbox", { name: "Instructions" })).toBeNull();
    expect(screen.getByRole("spinbutton", { name: "Temperature" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Playback stability" })).toHaveValue(
      "balanced",
    );
    expect(screen.getByRole("combobox", { name: "Turn detection" })).toBeInTheDocument();
    expect(screen.getByRole("spinbutton", { name: "VAD threshold" })).toBeInTheDocument();
    expect(
      screen.getByRole("spinbutton", { name: "Reply after silence (ms)" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: "Transcription model" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Language hint" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reset defaults" })).toBeInTheDocument();
  });

  it("shows speech-specific controls when Azure Speech is selected", () => {
    setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
      speechSettings: DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
    });
    expect(screen.queryByRole("combobox", { name: "Locale" })).toBeNull();
    const model = screen.getByRole("combobox", { name: "Speech model" });
    expect(within(model).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "GPT Realtime",
      "GPT Realtime Mini",
      "GPT Realtime 1.5",
      "GPT Realtime 2.1",
      "GPT Realtime 2.1 Mini",
      "GPT-4.1",
      "GPT-4.1 Mini",
      "GPT-5 Mini",
      "GPT-5.1",
      "GPT-5.2",
      "GPT-5.4",
      "GPT-5.6 Terra",
      "GPT-5.6 Luna",
    ]);
    expect(model).toHaveValue("gpt-realtime");
    const transcription = screen.getByRole("combobox", { name: "Transcription" });
    expect(within(transcription).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Model default (GPT-4o Transcribe)",
      "MAI Transcribe 2 (preview)",
    ]);
    expect(transcription).toHaveValue("");
    expect(transcription).not.toHaveAttribute("aria-describedby");
    expect(screen.getByText(/Native audio · GPT-4o Transcribe · eastus2/)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Turn detection" })).toBeInTheDocument();
    expect(screen.getByText("Managed by Azure Speech")).toBeInTheDocument();
    expect(screen.getByText(/deep noise suppression and echo cancellation/)).toBeInTheDocument();
  });

  it("selects a Speech model and shows its catalog profile without changing OpenAI", async () => {
    const { user, onSpeechModelChange, onModelChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
      speechModel: "gpt-4.1",
    });

    expect(screen.getByText(/Azure Speech chain · Azure Speech · eastus2/)).toBeInTheDocument();
    expect(
      within(screen.getByRole("combobox", { name: "Transcription" })).getAllByRole("option")[0],
    ).toHaveTextContent("Model default (Azure Speech)");
    expect(screen.getByText(/GPT-4.1 response model paired/)).toBeInTheDocument();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Speech model" }),
      "gpt-5.1",
    );
    expect(onSpeechModelChange).toHaveBeenCalledWith("gpt-5.1");
    expect(onModelChange).not.toHaveBeenCalled();
  });

  it.each([
    ["gpt-realtime-1.5", "Native audio · GPT-4o Transcribe · eastus2", "GPT-4o Transcribe"],
    ["gpt-realtime-2.1", "Native audio · GPT-4o Transcribe · eastus2", "GPT-4o Transcribe"],
    ["gpt-realtime-2.1-mini", "Native audio · GPT-4o Transcribe · eastus2", "GPT-4o Transcribe"],
    ["gpt-5.2", "Azure Speech chain · Azure Speech · eastus2", "Azure Speech"],
    ["gpt-5.4", "Azure Speech chain · Azure Speech · eastus2", "Azure Speech"],
    ["gpt-5.6-terra", "Azure Speech chain · Azure Speech · eastus2", "Azure Speech"],
    ["gpt-5.6-luna", "Azure Speech chain · Azure Speech · eastus2", "Azure Speech"],
  ])(
    "offers the newer Speech model %s with its catalog profile and the MAI option",
    async (modelId, summary, defaultTranscription) => {
      const { user, onSpeechModelChange } = setup({
        provider: "speech_voice_live",
        activeProvider: voiceProviderCatalog.providers[1],
        voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
        speechModel: modelId,
      });
      const model = screen.getByRole("combobox", { name: "Speech model" });
      expect(model).toHaveValue(modelId);
      expect(screen.getByText(summary)).toBeInTheDocument();
      const transcription = screen.getByRole("combobox", { name: "Transcription" });
      expect(within(transcription).getAllByRole("option").map((o) => o.textContent)).toEqual([
        `Model default (${defaultTranscription})`,
        "MAI Transcribe 2 (preview)",
      ]);
      await user.selectOptions(model, "gpt-realtime");
      expect(onSpeechModelChange).toHaveBeenCalledWith("gpt-realtime");
    },
  );

  it("chooses MAI transcription as a labelled preview and returns to the model default", async () => {
    const { user, rerender, onSpeechSettingsChange, onSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
      speechModel: "gpt-4.1",
    });
    const transcription = screen.getByRole("combobox", { name: "Transcription" });
    await user.selectOptions(transcription, "mai-transcribe-2");
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      transcriptionModel: "mai-transcribe-2",
    });
    expect(onSettingsChange).not.toHaveBeenCalled();

    const chosen = { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, transcriptionModel: "mai-transcribe-2" };
    rerender({ speechSettings: chosen });
    expect(transcription).toHaveValue("mai-transcribe-2");
    expect(transcription).toHaveAccessibleDescription(
      /Preview, no SLA, and not yet confirmed in this region\. If Azure refuses it, Voice Live shows the error instead of switching models\./,
    );
    expect(
      screen.getByText(/Azure Speech chain · MAI Transcribe 2 \(preview\) · eastus2/),
    ).toBeInTheDocument();

    await user.selectOptions(transcription, "");
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...chosen,
      transcriptionModel: null,
    });
    rerender({ speechSettings: chosen, locked: true });
    expect(transcription).toBeDisabled();
  });

  it("shows the model default for a saved transcription the catalog no longer offers", () => {
    setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
      speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, transcriptionModel: "mai-transcribe" },
    });
    expect(screen.getByRole("combobox", { name: "Transcription" })).toHaveValue("");
    expect(screen.getByText(/Native audio · GPT-4o Transcribe · eastus2/)).toBeInTheDocument();
  });

  it("offers no transcription choice when the server's catalog has none", () => {
    const speech = voiceProviderCatalog.providers[1];
    setup({
      provider: "speech_voice_live",
      activeProvider: {
        ...speech,
        capabilities: { ...speech.capabilities, inputTranscription: undefined },
      } as unknown as typeof speech,
      voice: speech.capabilities.voices.default,
    });
    expect(screen.queryByRole("combobox", { name: "Transcription" })).toBeNull();
    expect(screen.getByText(/Native audio · GPT-4o Transcribe · eastus2/)).toBeInTheDocument();
  });

  it("labels MAI voices as preview and explains the pick", async () => {
    const speech = voiceProviderCatalog.providers[1];
    const { user, rerender, onVoiceChange } = setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: speech.capabilities.voices.default,
    });
    const select = screen.getByRole("combobox", { name: "Voice" });
    const labels = within(select).getAllByRole("option").map((o) => o.textContent);
    expect(labels).toHaveLength(59);
    expect(labels[0]).toBe("Ava (en-US, Dragon HD)");
    expect(labels).toContain("Harper (en-US, MAI Voice 2.1 Flash, preview)");
    expect(labels).toContain("Harper (en-US, MAI Voice 2.1, preview)");
    expect(labels.filter((label) => label?.endsWith(", preview)"))).toHaveLength(14);
    expect(select).not.toHaveAttribute("aria-describedby");

    await user.selectOptions(select, "en-US-Harper:MAI-Voice-2.1-Flash");
    expect(onVoiceChange).toHaveBeenCalledWith("en-US-Harper:MAI-Voice-2.1-Flash");
    rerender({ voice: "en-US-Harper:MAI-Voice-2.1-Flash" });
    expect(select).toHaveAccessibleDescription(
      "Preview voice, no SLA, and not yet tested with photo avatars.",
    );
    rerender({ voice: "en-US-AndrewNeural" });
    expect(select).not.toHaveAttribute("aria-describedby");
  });

  it("groups Speech voices by catalog family and keeps OpenAI voices flat", () => {
    const speech = voiceProviderCatalog.providers[1];
    const { rerender } = setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: speech.capabilities.voices.default,
    });
    const select = screen.getByRole("combobox", { name: "Voice" });
    const groups = within(select).getAllByRole("group");
    expect(groups.map((group) => group.getAttribute("label"))).toEqual([
      "Dragon HD",
      "Multilingual",
      "Neural",
      "MAI (preview)",
    ]);
    expect(groups.map((group) => within(group).getAllByRole("option").length)).toEqual([
      15, 28, 2, 14,
    ]);
    expect(
      within(groups[0])
        .getAllByRole<HTMLOptionElement>("option")
        .map((option) => option.value),
    ).toEqual(speech.capabilities.voices.hdOptions);
    expect(within(groups[1]).getByRole("option", { name: "Alloy Turbo (en-US, Multilingual)" }))
      .toHaveValue("en-US-AlloyTurboMultilingualNeural");
    expect(select).toHaveValue(speech.capabilities.voices.default);

    rerender({
      provider: "azure_openai",
      activeProvider: voiceProviderCatalog.providers[0],
      voice: "alloy",
    });
    const openai = screen.getByRole("combobox", { name: "Voice" });
    expect(within(openai).queryAllByRole("group")).toHaveLength(0);
    expect(within(openai).getAllByRole("option")).toHaveLength(10);
  });

  it("edits the speaking rate for any Speech voice and flags preview voices", async () => {
    const speech = voiceProviderCatalog.providers[1];
    const { user, rerender, onSpeechSettingsChange, onSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: "en-US-AvaMultilingualNeural",
    });
    const rate = screen.getByRole("spinbutton", { name: "Speaking rate" });
    expect(rate).toBeEnabled();
    expect(rate).toHaveValue(null);
    expect(rate).toHaveAttribute("min", "0.5");
    expect(rate).toHaveAttribute("max", "1.5");
    expect(rate).toHaveAccessibleDescription("From 0.5 (slower) to 1.5 (faster).");
    fireEvent.change(rate, { target: { value: "1.2" } });
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      speakingRate: 1.2,
    });
    expect(onSettingsChange).not.toHaveBeenCalled();

    rerender({
      voice: "en-US-Harper:MAI-Voice-2.1-Flash",
      speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, speakingRate: 1.2 },
    });
    expect(rate).toBeEnabled();
    expect(rate).toHaveValue(1.2);
    expect(rate).toHaveAccessibleDescription(
      "From 0.5 (slower) to 1.5 (faster). Microsoft doesn't document a rate for preview voices.",
    );
    await user.clear(rate);
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      speakingRate: null,
    });
  });

  it("offers voice variation only for a Dragon HD voice and keeps the saved value", async () => {
    const speech = voiceProviderCatalog.providers[1];
    const saved = { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, voiceTemperature: 0.4 };
    const { user, rerender, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: "en-US-AvaNeural",
      speechSettings: saved,
    });
    const variation = screen.getByRole("spinbutton", { name: "Voice variation (HD voices)" });
    expect(variation).toBeDisabled();
    expect(variation).toHaveValue(null);
    expect(variation).toHaveAccessibleDescription(
      "Only Dragon HD voices take a voice variation. Your saved value stays for them.",
    );
    await user.type(variation, "0.7");
    expect(onSpeechSettingsChange).not.toHaveBeenCalled();

    // Control: a Dragon HD voice shows the saved value and takes edits.
    rerender({ voice: "en-US-Andrew2:DragonHDLatestNeural" });
    expect(variation).toBeEnabled();
    expect(variation).toHaveValue(0.4);
    expect(variation).toHaveAttribute("min", "0");
    expect(variation).toHaveAttribute("max", "1");
    expect(variation).toHaveAccessibleDescription(
      "How much the voice varies its intonation, from 0 to 1. It doesn't change the reply.",
    );
    await user.clear(variation);
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({ ...saved, voiceTemperature: null });
    // The model Temperature is a separate control and setting.
    expect(screen.getByRole("spinbutton", { name: "Temperature" })).toHaveValue(null);
  });

  it.each(voiceProviderCatalog.providers[1].capabilities.voices.options)(
    "enables voice variation for %s only if the catalog lists it as Dragon HD",
    (voice) => {
      const speech = voiceProviderCatalog.providers[1];
      setup({ provider: "speech_voice_live", activeProvider: speech, voice });
      const variation = screen.getByRole("spinbutton", { name: "Voice variation (HD voices)" });
      const hd = (speech.capabilities.voices.hdOptions as readonly string[]).includes(voice);
      expect(variation.hasAttribute("disabled")).toBe(!hd);
      expect(screen.getByRole("spinbutton", { name: "Speaking rate" })).toBeEnabled();
    },
  );

  it("shows neither voice control for Azure OpenAI or a Speech catalog without them", () => {
    setup();
    expect(screen.queryByRole("spinbutton", { name: "Speaking rate" })).toBeNull();
    expect(screen.queryByRole("spinbutton", { name: "Voice variation (HD voices)" })).toBeNull();
    cleanup();

    const speech = voiceProviderCatalog.providers[1];
    const capabilities: Record<string, unknown> = { ...speech.capabilities };
    delete capabilities.speakingRate;
    delete capabilities.hdVoiceTemperature;
    setup({
      provider: "speech_voice_live",
      activeProvider: { ...speech, capabilities } as unknown as VoiceProvider,
      voice: speech.capabilities.voices.default,
    });
    expect(screen.queryByRole("spinbutton", { name: "Speaking rate" })).toBeNull();
    expect(screen.queryByRole("spinbutton", { name: "Voice variation (HD voices)" })).toBeNull();
    cleanup();

    // Control: the current catalog offers both.
    setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: speech.capabilities.voices.default,
    });
    expect(screen.getByRole("spinbutton", { name: "Speaking rate" })).toBeEnabled();
    expect(screen.getByRole("spinbutton", { name: "Voice variation (HD voices)" })).toBeEnabled();
  });

  it("disables both voice controls while locked", () => {
    const speech = voiceProviderCatalog.providers[1];
    setup({
      provider: "speech_voice_live",
      activeProvider: speech,
      voice: speech.capabilities.voices.default,
      locked: true,
    });
    expect(screen.getByRole("spinbutton", { name: "Speaking rate" })).toBeDisabled();
    expect(screen.getByRole("spinbutton", { name: "Voice variation (HD voices)" })).toBeDisabled();
  });

  it("names Speech turn detection and interruption in plain words, sending the same values", async () => {
    const { user, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
    });
    const turn = screen.getByRole("combobox", { name: "Turn detection" });
    expect(
      within(turn)
        .getAllByRole<HTMLOptionElement>("option")
        .map((option) => [option.textContent, option.value]),
    ).toEqual([
      ["Semantic (English)", "azure_semantic_vad"],
      ["Semantic (multilingual)", "azure_semantic_vad_multilingual"],
    ]);
    expect(turn).toHaveAccessibleDescription("How Azure tells that you have finished speaking.");
    await user.selectOptions(turn, "Semantic (multilingual)");
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      turnDetection: "azure_semantic_vad_multilingual",
    });

    const stopReply = screen.getByRole("checkbox", { name: "Stop the reply when I start talking" });
    expect(stopReply).toBeChecked();
    await user.click(stopReply);
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      interruptResponse: false,
    });

    const trim = screen.getByRole("checkbox", { name: "Let Azure trim interrupted replies" });
    expect(trim).not.toBeChecked();
    expect(trim).toHaveAccessibleDescription(
      "Keeps only the part you heard in the conversation. When off, the browser trims voice-only replies itself.",
    );
    await user.click(trim);
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      autoTruncate: true,
    });
    expect(screen.queryByText(/barge-in/)).toBeNull();
    expect(screen.getByText(/asked to cancel the avatar's voice/)).toBeInTheDocument();
  });

  it("edits Speech temperature without changing Azure OpenAI settings", async () => {
    const { user, onSettingsChange, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
      settings: DEFAULT_VOICE_SETTINGS,
      speechSettings: DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
    });

    await user.type(screen.getByRole("spinbutton", { name: "Temperature" }), "0.7");

    expect(onSpeechSettingsChange).toHaveBeenCalled();
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      temperature: 0.7,
    });
    expect(onSettingsChange).not.toHaveBeenCalled();
  });

  it("changes the shared browser playback profile without changing provider settings", async () => {
    const { user, onSettingsChange, onSpeechSettingsChange } = setup({
      provider: "speech_voice_live",
      activeProvider: voiceProviderCatalog.providers[1],
      voice: voiceProviderCatalog.providers[1].capabilities.voices.default,
    });

    const playback = screen.getByRole("combobox", { name: "Playback stability" });
    expect(playback).toHaveAccessibleDescription(
      "Higher stability adds a little delay to smooth network jitter.",
    );
    await user.selectOptions(playback, "smooth");

    expect(onSettingsChange).toHaveBeenCalledWith({
      ...DEFAULT_VOICE_SETTINGS,
      playbackProfile: "smooth",
    });
    expect(onSpeechSettingsChange).not.toHaveBeenCalled();
  });

  it("calls onReset when Reset defaults is clicked", async () => {
    const { user, onReset } = setup();
    await user.click(screen.getByRole("button", { name: "Reset defaults" }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it("disables every control while locked but keeps them visible", () => {
    setup({ locked: true });
    expect(screen.getByRole("combobox", { name: "Realtime model" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Voice" })).toBeDisabled();
    expect(screen.getByRole("spinbutton", { name: "Temperature" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reset defaults" })).toBeDisabled();
  });

  it("enables edits while idle, applying to the next connection only", async () => {
    const { user, onVoiceChange } = setup({ locked: false });
    const select = screen.getByRole("combobox", { name: "Voice" });
    expect(select).toBeEnabled();
    await user.selectOptions(select, "marin");
    expect(onVoiceChange).toHaveBeenCalledWith("marin");
  });
});


describe("VoiceSettingsPanel live avatar picker", () => {
  const CHOICES = [
    { id: "0123456789abcdef0123456789abcdef", displayName: "Host A" },
    { id: "fedcba9876543210fedcba9876543210", displayName: "Host B" },
  ];
  const speech = {
    provider: "speech_voice_live" as const,
    activeProvider: voiceProviderCatalog.providers[1],
  };

  it("offers owned avatars for Speech and reports the pick", async () => {
    const onAvatarChange = vi.fn();
    const { user } = setup({ ...speech, avatarChoices: CHOICES, avatarId: null, onAvatarChange });
    const picker = screen.getByRole("combobox", { name: "Avatar" });
    expect(within(picker).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "None (voice only)", "Host A", "Host B",
    ]);
    expect(picker).toHaveValue("");
    expect(picker).toHaveAccessibleDescription(/AI-generated avatar speaks the replies/);
    await user.selectOptions(picker, "Host B");
    expect(onAvatarChange).toHaveBeenLastCalledWith(CHOICES[1].id);
    await user.selectOptions(picker, "None (voice only)");
    expect(onAvatarChange).toHaveBeenLastCalledWith(null);
  });

  it("requires an owned choice instead of offering voice only for an avatar-only deployment", async () => {
    const onAvatarChange = vi.fn();
    const { user } = setup({ ...speech, avatarRequired: true, avatarChoices: CHOICES, onAvatarChange });
    const picker = screen.getByRole("combobox", { name: "Avatar" });
    expect(within(picker).queryByRole("option", { name: /voice only/i })).toBeNull();
    expect(within(picker).getByRole("option", { name: "Choose an avatar" })).toBeDisabled();
    await user.selectOptions(picker, "Host B");
    expect(onAvatarChange).toHaveBeenCalledWith(CHOICES[1].id);
  });

  it.each([
    ["no usable avatars", { ...speech, avatarChoices: [] }],
    ["no avatar choices at all", { ...speech, avatarChoices: undefined }],
    ["the Azure OpenAI provider", { avatarChoices: CHOICES }],
  ])("stays hidden with %s", (_label, overrides) => {
    setup(overrides);
    expect(screen.queryByRole("combobox", { name: "Avatar" })).toBeNull();
  });

  it("explains an unavailable saved avatar instead of displaying voice only", () => {
    const { rerender } = setup({
      ...speech, avatarChoices: CHOICES, avatarId: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      onAvatarChange: vi.fn(),
    });
    const picker = screen.getByRole("combobox", { name: "Avatar" });
    expect(picker).toHaveValue("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
    expect(picker).toHaveAttribute("aria-invalid", "true");
    expect(picker).toHaveAccessibleDescription(/unavailable/);
    rerender({ ...speech, avatarChoices: CHOICES, avatarId: CHOICES[0].id, avatarVideoSupported: false });
    expect(picker).toBeDisabled();
    expect(picker).toHaveValue("");
    expect(picker).toHaveAccessibleDescription(/can't play avatar video/);
  });

  it("offers the gallery before Azure Speech or an avatar has been selected", async () => {
    const onOpenPhotoAvatars = vi.fn();
    const { user } = setup({ onOpenPhotoAvatars });
    expect(screen.getByText(/Photo avatars use Azure Speech/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Choose avatar" }));
    expect(onOpenPhotoAvatars).toHaveBeenCalledTimes(1);
  });

  it("keeps the gallery reachable for Speech when no avatar is usable yet", async () => {
    const onOpenPhotoAvatars = vi.fn();
    const { user, rerender } = setup({
      ...speech, avatarChoices: [], onAvatarChange: vi.fn(), onOpenPhotoAvatars,
    });
    expect(screen.getByRole("combobox", { name: "Avatar" })).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "Choose avatar" }));
    expect(onOpenPhotoAvatars).toHaveBeenCalledTimes(1);
    rerender({ locked: true });
    expect(screen.getByRole("button", { name: "Choose avatar" })).toBeDisabled();
  });

  it("offers what the microphone does while the avatar talks, with the avatar settings", async () => {
    const { user, rerender, onSpeechSettingsChange } = setup({
      ...speech, avatarChoices: CHOICES, avatarId: CHOICES[0].id, onAvatarChange: vi.fn(),
    });
    const listening = screen.getByRole("combobox", { name: "While the avatar talks" });
    expect(within(listening).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Pause my microphone (speakers)",
      "Keep listening (headphones)",
      "Keep listening with precise echo cancellation (preview)",
    ]);
    expect(listening).toHaveValue("pause");
    expect(listening).toHaveAccessibleDescription(
      "Your microphone sends silence while the avatar speaks, so it can't hear itself. Use Interrupt to cut in.",
    );
    await user.selectOptions(listening, "Keep listening (headphones)");
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      avatarListening: "listen",
    });

    rerender({ speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, avatarListening: "listen" } });
    expect(listening).toHaveValue("listen");
    expect(listening).toHaveAccessibleDescription(
      "Talk over the avatar to interrupt it. Without headphones it may hear itself.",
    );
    rerender({ locked: true });
    expect(listening).toBeDisabled();
  });

  it("offers precise echo cancellation as a preview only where the server's catalog has it", async () => {
    const { user, rerender, onSpeechSettingsChange } = setup({
      ...speech, avatarChoices: CHOICES, avatarId: CHOICES[0].id, onAvatarChange: vi.fn(),
    });
    const listening = screen.getByRole("combobox", { name: "While the avatar talks" });
    await user.selectOptions(listening, "Keep listening with precise echo cancellation (preview)");
    expect(onSpeechSettingsChange).toHaveBeenLastCalledWith({
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      avatarListening: "reference",
    });
    rerender({ speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, avatarListening: "reference" } });
    expect(listening).toHaveValue("reference");
    expect(listening).toHaveAccessibleDescription(
      "Talk over the avatar on speakers. This page also sends Azure what it plays, so Azure can remove the avatar's voice from your microphone.",
    );

    // A server catalog without the client reference leaves the option out, and
    // the saved choice shows the default it would actually get.
    const speechProvider = voiceProviderCatalog.providers[1];
    const withoutReference = {
      ...speechProvider,
      capabilities: {
        ...speechProvider.capabilities,
        echoCancellation: {
          default: speechProvider.capabilities.echoCancellation.default,
          options: speechProvider.capabilities.echoCancellation.options,
        },
      },
    } as unknown as VoiceSettingsPanelProps["activeProvider"];
    rerender({
      activeProvider: withoutReference,
      speechSettings: { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, avatarListening: "reference" },
    });
    expect(within(listening).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Pause my microphone (speakers)",
      "Keep listening (headphones)",
    ]);
    expect(listening).toHaveValue("pause");
    expect(listening).toHaveAccessibleDescription(/sends silence while the avatar speaks/);
  });

  it.each([
    ["the Azure OpenAI provider", { avatarChoices: CHOICES, onOpenPhotoAvatars: vi.fn() }],
    ["no avatar to pick", { ...speech, avatarChoices: [] }],
    [
      "a browser that can't play avatar video",
      { ...speech, avatarChoices: CHOICES, avatarId: CHOICES[0].id, avatarVideoSupported: false },
    ],
  ])("leaves the listening choice out for %s", (_label, overrides) => {
    setup(overrides);
    expect(screen.queryByRole("combobox", { name: "While the avatar talks" })).toBeNull();
  });
});
