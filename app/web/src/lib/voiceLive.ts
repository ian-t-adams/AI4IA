"use client";

// Voice Live: a real-time speech-to-speech client. The browser captures
// mic audio as 24 kHz mono PCM16 (via an AudioWorklet), base64-encodes it, and
// streams it over a WebSocket to the API's governed relay (`/api/voice/live`),
// which proxies to the upstream Azure realtime model. Inbound `response.audio.delta`
// frames are 24 kHz PCM16 and are scheduled back-to-back through the same
// AudioContext; barge-in stops playback the moment the user starts speaking.
//
// This module is feature-flagged and only ever exercised when the runtime config
// is enabled (see VoiceLiveProvider). With the flag off it is never imported into
// an active code path, so the default app behavior is unchanged.
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import { getApiAccessToken, isEntraEnabled } from "./auth";
import {
  AvatarVideoPlayer,
  browserAvatarVideoEnvironment,
  DEFAULT_MAX_LAG_SECONDS,
  hardenAvatarVideoElement,
  supportsAvatarVideo,
  type AvatarVideoFailure,
} from "./avatarVideo";
import { reportClientEvent } from "./clientTelemetry";
import {
  DEFAULT_VOICE_PROVIDER_ID,
  voiceProviderCatalog,
  type VoiceProvider,
  type VoiceProviderId,
} from "./data/voice_provider_catalog";
import { isPhotoAvatarId } from "./photoAvatars";

// Azure realtime speaks 24 kHz mono PCM16 in both directions.
export const PCM_SAMPLE_RATE = 24000;
// Roughly two seconds of base64 PCM16. Never queue increasingly stale microphone audio.
export const MAX_MICROPHONE_BUFFERED_BYTES = 128 * 1024;
// How long typed lines wait for the server's own reply to the user's speech
// before they are sent anyway.
export const TYPED_RELEASE_MS = 4000;
export const PLAYBACK_PROFILES = ["fast", "balanced", "smooth"] as const;
export type PlaybackProfile = (typeof PLAYBACK_PROFILES)[number];
export const DEFAULT_PLAYBACK_PROFILE: PlaybackProfile = "balanced";
export const PLAYBACK_BUFFER_MS = {
  fast: 80,
  balanced: 120,
  smooth: 180,
} as const satisfies Record<PlaybackProfile, number>;

export function isPlaybackProfile(value: unknown): value is PlaybackProfile {
  return (
    typeof value === "string" &&
    (PLAYBACK_PROFILES as readonly string[]).includes(value)
  );
}

// WebSocket subprotocol markers the relay understands (see routers/realtime.py).
const BEARER_SUBPROTOCOL = "ai4ia-bearer";
const DEV_SUBPROTOCOL = "ai4ia-dev";

// WebSocket subprotocol values must be RFC 7230 tokens (the browser's WebSocket
// constructor throws "The subprotocol '...' is invalid" otherwise). A bearer JWT
// is already token-safe (base64url segments joined by "."), but the dev identity
// can be an email like "dev@ai4ia.local" whose "@" is NOT a valid token char. So
// we base64url-encode the dev id (prefixed "b64u.") whenever it isn't already a
// bare token; the relay's decode_dev_credential() reverses it so the live session
// resolves to the same user as the HTTP path. Plain ids (e.g. "alice") pass
// through unencoded, keeping the wire human-readable and back-compatible.
const SUBPROTOCOL_TOKEN_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const DEV_CREDENTIAL_B64URL_PREFIX = "b64u.";

function toBase64Url(value: string): string {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// Returns a dev identity that is always a valid WebSocket subprotocol token.
export function encodeDevCredential(devUser: string): string {
  return SUBPROTOCOL_TOKEN_RE.test(devUser)
    ? devUser
    : `${DEV_CREDENTIAL_B64URL_PREFIX}${toBase64Url(devUser)}`;
}

export type { VoiceProvider, VoiceProviderId };
export const DEFAULT_VOICE_PROVIDER = DEFAULT_VOICE_PROVIDER_ID;
export type SpeechVoiceProvider = Extract<VoiceProvider, { id: "speech_voice_live" }>;
export type SpeechManagedModel = SpeechVoiceProvider["managedModels"][number];
export type SpeechTranscriptionOption =
  SpeechVoiceProvider["capabilities"]["inputTranscription"]["options"][number];

const SPEECH_PROVIDER = voiceProviderCatalog.providers.find(
  (provider): provider is SpeechVoiceProvider => provider.id === "speech_voice_live",
);

export interface VoiceLiveProviderCatalogResponse {
  defaultProviderId: VoiceProviderId;
  enabledProviderIds: VoiceProviderId[];
  providers: VoiceProvider[];
  toolsAvailable?: boolean;
  avatarRequired?: boolean;
  // Informational server selection, never a browser-selectable routing knob.
  openaiRealtimeProtocol?: "preview" | "ga";
}

export interface AuthorizedVoiceProviders {
  defaultProviderId: VoiceProviderId | null;
  providers: VoiceProvider[];
}

export function resolveAuthorizedVoiceProviders(
  config: VoiceLiveProviderCatalogResponse | null,
): AuthorizedVoiceProviders {
  if (!config) return { defaultProviderId: null, providers: [] };
  const enabled = new Set(config.enabledProviderIds);
  const providers = config.providers.filter((provider) => enabled.has(provider.id));
  const defaultProviderId = providers.some(
    (provider) => provider.id === config.defaultProviderId,
  )
    ? config.defaultProviderId
    : null;
  return { defaultProviderId, providers };
}

export interface VoiceLiveConfig {
  enabled: boolean;
  avatarRequired?: boolean;
  // wss:// URL of the relay endpoint (API external ingress + /api/voice/live).
  wsUrl: string;
  // Dev-auth fallback identity (ignored under Entra).
  devUser: string;
  // Whether the server advertises governed tool calling for live sessions (the
  // API's realtime_tools_enabled, surfaced to the browser). Only when true does
  // the panel offer the opt-in "Allow tools in voice" toggle. Default false.
  toolsAvailable: boolean;
}

export type VoiceLiveStatus = "idle" | "connecting" | "live" | "closing";

// The voices the gpt-realtime / gpt-realtime-mini models support. An unsupported
// value errors upstream, so the picker is constrained to this set and any stored
// value is validated against it before use. ``marin`` and ``cedar`` are the newest
// gpt-realtime voices.
export const REALTIME_VOICES = [
  "alloy",
  "ash",
  "ballad",
  "coral",
  "echo",
  "sage",
  "shimmer",
  "verse",
  "marin",
  "cedar",
] as const;

export type RealtimeVoice = (typeof REALTIME_VOICES)[number];

export const DEFAULT_VOICE: RealtimeVoice = "alloy";

export function isRealtimeVoice(value: string): value is RealtimeVoice {
  return (REALTIME_VOICES as readonly string[]).includes(value);
}

export const DEFAULT_SPEECH_VOICE = "en-US-Ava:DragonHDLatestNeural";
export const DEFAULT_SPEECH_LOCALE = "en-US";
export const DEFAULT_SPEECH_MODEL_ID =
  SPEECH_PROVIDER?.defaultManagedModelId ?? "gpt-realtime";
export const DEFAULT_SPEECH_TURN_DETECTION = "azure_semantic_vad";
export const DEFAULT_SPEECH_NOISE_SUPPRESSION = "azure_deep_noise_suppression";
export const DEFAULT_SPEECH_ECHO_CANCELLATION = "server_echo_cancellation";

// What the microphone does while a photo avatar speaks. The avatar's voice plays
// from its video, later than Azure's server echo cancellation assumes, so on
// speakers the avatar can hear itself. "pause" sends silence of the same length
// while the avatar is audibly speaking; "listen" keeps the microphone open, for
// headphones; "reference" (preview, Live-Reference AEC) keeps it open on
// speakers and sends Azure what this page plays as a second channel, so the
// service removes the avatar's voice itself. Only "reference" asks the relay for
// anything, and the relay decides.
export const AVATAR_LISTENING_MODES = ["pause", "listen", "reference"] as const;
export type AvatarListeningMode = (typeof AVATAR_LISTENING_MODES)[number];
export const DEFAULT_AVATAR_LISTENING_MODE: AvatarListeningMode = "pause";

export function isAvatarListeningMode(value: unknown): value is AvatarListeningMode {
  return (
    typeof value === "string" &&
    (AVATAR_LISTENING_MODES as readonly string[]).includes(value)
  );
}

// The catalog's opt-in Live-Reference AEC contract (Speech Voice Live only).
export interface SpeechEchoReference {
  preview: boolean;
  apiVersion: string;
  features: string;
  channels: number;
}

/**
 * The client echo reference a Speech provider offers, or null. Voice settings
 * pass the server's advertised provider; a session reads the catalog bundled
 * with this build. The relay re-checks it on every connection either way.
 */
export function speechEchoReference(
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): SpeechEchoReference | null {
  if (!provider || provider.id !== "speech_voice_live") return null;
  const echo = provider.capabilities.echoCancellation as
    | { clientReference?: SpeechEchoReference | null }
    | undefined;
  const reference = echo?.clientReference;
  // The capture worklet interleaves exactly two channels.
  return reference && reference.channels === 2 ? reference : null;
}

/** The listening mode a session can use: "reference" only where it is offered. */
export function effectiveAvatarListening(
  mode: AvatarListeningMode,
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): AvatarListeningMode {
  return mode === "reference" && !speechEchoReference(provider)
    ? DEFAULT_AVATAR_LISTENING_MODE
    : mode;
}

// Echo can still reach the microphone this long after the avatar's last audible word.
export const AVATAR_ECHO_TAIL_SECONDS = 0.4;
// The relay holds a speaking avatar's idle countdown for at most five minutes
// (SPEAKING_HOLD_MAX_SECONDS); a microphone pause never outlasts it either.
export const AVATAR_SPEAKING_PAUSE_MAX_MS = 5 * 60 * 1000;
const AVATAR_PAUSE_RELEASE_SLACK_MS = 500;

/**
 * The longest the microphone pause may last after `switch_to_idle`: the
 * player's lag bound, its live edge and the echo tail, plus slack. The video
 * normally passes the end of the speech well before this; a stalled player
 * can't hold the microphone past it.
 */
export function avatarPauseTailBoundMs(liveEdgeSeconds: number): number {
  return (
    Math.round((DEFAULT_MAX_LAG_SECONDS + liveEdgeSeconds + AVATAR_ECHO_TAIL_SECONDS) * 1000) +
    AVATAR_PAUSE_RELEASE_SLACK_MS
  );
}

// Interrupt's response.cancel can reach Azure just after the reply finished,
// which it answers with this error. Within this window of our own cancel that
// error ends nothing; outside it, it is fatal like every other error.
export const CANCEL_NOT_ACTIVE_CODE = "response_cancel_not_active";
export const OWN_CANCEL_RACE_WINDOW_MS = 10_000;

export interface SpeechVoiceLiveSettings {
  temperature: number | null;
  voice: string;
  locale: string;
  turnDetection: "azure_semantic_vad" | "azure_semantic_vad_multilingual";
  interruptResponse: boolean;
  autoTruncate: boolean;
  // A catalog transcription option chosen instead of the managed model's own
  // default, or null for that default. The relay re-checks it every session.
  transcriptionModel: string | null;
  // What the microphone does while a photo avatar speaks (AvatarListeningMode).
  avatarListening: AvatarListeningMode;
  // The voice's speaking rate (catalog speakingRate), or null for its own pace.
  speakingRate: number | null;
  // A Dragon HD voice's own temperature (catalog hdVoiceTemperature), or null for
  // the voice default. Sent only with an HD voice; not the model's temperature.
  voiceTemperature: number | null;
}

export const DEFAULT_SPEECH_VOICE_LIVE_SETTINGS: SpeechVoiceLiveSettings = {
  temperature: null,
  voice: DEFAULT_SPEECH_VOICE,
  locale: DEFAULT_SPEECH_LOCALE,
  turnDetection: DEFAULT_SPEECH_TURN_DETECTION,
  interruptResponse: true,
  autoTruncate: false,
  transcriptionModel: null,
  avatarListening: DEFAULT_AVATAR_LISTENING_MODE,
  speakingRate: null,
  voiceTemperature: null,
};

export type LiveTurnRole = "user" | "assistant";

// One entry in the live-conversation timeline. A *user* turn holds a whole
// transcribed utterance (or stays ``pending`` while the model transcribes it); an
// *assistant* turn accumulates the spoken reply's transcript across one exchange
// and carries an optional governed-tool label. ``streaming`` marks the assistant
// turn that is still producing output.
export interface LiveTurn {
  id: string;
  role: LiveTurnRole;
  text: string;
  streaming: boolean;
  pending: boolean;
  createdAt?: string;
  // Friendly label of a governed tool the assistant invoked this turn, or "".
  tool: string;
}

export interface VoiceLiveController {
  status: VoiceLiveStatus;
  active: boolean;
  supported: boolean;
  userTranscript: string;
  assistantTranscript: string;
  // The most recent tool the assistant invoked in this session (governed,
  // server-executed), or "" when none. Surfaced as a small activity hint.
  toolActivity: string;
  // Turn-by-turn timeline of the live conversation (user vs assistant), with
  // live-updating partial transcripts. Reset at the start of each session.
  turns: LiveTurn[];
  // The user is currently speaking (between server-VAD speech start/stop).
  listening: boolean;
  // The assistant is currently producing audio (speaking) for its reply.
  speaking: boolean;
  // The live photo avatar for the current (or last) session, or null when the
  // session is voice only.
  avatar: LiveAvatarView | null;
  // A non-fatal problem in the current session the user should know about
  // (for example, a turn the transcription model couldn't transcribe), or null.
  notice: string | null;
  start: () => void;
  toggle: () => void;
  stop: () => void;
  // Sends a typed line into the live session, where the live voice answers it
  // out loud. Returns false when no live session can take it.
  sendText: (text: string) => boolean;
}

// The owned photo avatar the user picked for Speech Voice Live. Only the
// record id travels to the relay; the server resolves and injects the rest.
export interface LiveAvatarSelection {
  id: string;
  // The record's own disclosure label ("AI-generated"), shown for the whole session.
  label: string;
}

export interface LiveAvatarView {
  // The controller-owned <video>; the stage adopts it. Null for an audio-only
  // fallback decided before connecting.
  element: HTMLVideoElement | null;
  label: string;
  // The browser can't play the avatar stream, so this session is voice only.
  unsupported: boolean;
  failure: AvatarVideoFailure | null;
  // Video has started playing for this session.
  started: boolean;
  speaking: boolean;
  // Epoch ms when the relay will end an idle session, while it is warning.
  idleEndsAt: number | null;
  // Epoch ms when the relay's per-session cap ends the session.
  sessionEndsAt: number | null;
  // Playback was blocked or speech has no audible output. Only a user gesture retries it.
  playbackBlocked: boolean;
  resume: () => void;
  // "pause" listening: the microphone is sending silence because the avatar is
  // audibly speaking, so it can't hear itself.
  micPaused: boolean;
  // Stops the avatar's reply and reopens the microphone (the stage's Interrupt).
  interrupt: () => void;
}

// --- PCM <-> base64 helpers (pure; exported for unit tests) ---

export function floatTo16BitPCM(input: Float32Array): Int16Array {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const s = Math.max(-1, Math.min(1, input[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

export function int16ToFloat32(input: Int16Array): Float32Array<ArrayBuffer> {
  const out = new Float32Array(input.length);
  for (let i = 0; i < input.length; i++) {
    out[i] = input[i] / (input[i] < 0 ? 0x8000 : 0x7fff);
  }
  return out;
}

export function int16ToBase64(int16: Int16Array): string {
  const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
  let binary = "";
  // Frames are small (~100 ms); a simple per-byte loop avoids spread-arg limits.
  for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
  return btoa(binary);
}

export function base64ToInt16(b64: string): Int16Array {
  const binary = atob(b64);
  const len = binary.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i++) bytes[i] = binary.charCodeAt(i);
  const sampleCount = Math.floor(len / 2);
  const out = new Int16Array(sampleCount);
  const view = new DataView(bytes.buffer);
  for (let i = 0; i < sampleCount; i++) out[i] = view.getInt16(i * 2, true);
  return out;
}

// Same-origin static module so the production `script-src 'self'` CSP permits the
// AudioWorklet without adding executable `blob:` URLs.
export const CAPTURE_WORKLET_PATH = "/ai4ia-capture-worklet.js";
// The processors that module registers: mono microphone capture, and the
// Live-Reference AEC capture that interleaves the microphone with what the page plays.
export const CAPTURE_PROCESSOR = "ai4ia-capture";
export const STEREO_CAPTURE_PROCESSOR = "ai4ia-capture-stereo";

/** The microphone queue bound: the same roughly two seconds of audio in any layout. */
export function microphoneBufferLimitBytes(channels: number): number {
  return MAX_MICROPHONE_BUFFERED_BYTES * Math.max(1, Math.floor(channels));
}

export function supportsVoiceLive(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.WebSocket !== "undefined" &&
    typeof navigator !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia &&
    typeof window.AudioWorkletNode !== "undefined" &&
    (typeof window.AudioContext !== "undefined" ||
      typeof (window as unknown as { webkitAudioContext?: unknown })
        .webkitAudioContext !== "undefined")
  );
}

// W3C mediacapture-main EchoCancellationModeEnum. "all" asks the browser to
// cancel everything the system plays, media elements included; `true` leaves
// the scope to the browser (at least WebRTC audio). Engines without the enum
// read the string as `true`, and as a basic constraint it can't over-constrain.
export type EchoCancellationMode = "all" | "remote-only";
const AVATAR_ECHO_CANCELLATION: EchoCancellationMode = "all";

export function microphoneConstraints(
  providerId: VoiceProviderId,
  avatar = false,
  listening: AvatarListeningMode = DEFAULT_AVATAR_LISTENING_MODE,
): MediaTrackConstraints {
  if (providerId === "speech_voice_live") {
    // Speech Voice Live applies server-side deep noise suppression and echo
    // cancellation. Running browser DSP first produces the robotic/pumping
    // artifacts associated with two independent processors in series. A photo
    // avatar's voice plays from its video, later than the server's echo
    // reference assumes, so avatar sessions also ask the browser to cancel it,
    // except with the client echo reference: Azure then cancels against what
    // the page plays, and must hear the microphone as it is (Microsoft's
    // Live-Reference AEC sample turns browser processing off for this reason).
    return {
      channelCount: 1,
      echoCancellation: avatar && listening !== "reference" ? AVATAR_ECHO_CANCELLATION : false,
      noiseSuppression: false,
      autoGainControl: false,
    };
  }
  return {
    channelCount: 1,
    echoCancellation: true,
    noiseSuppression: true,
  };
}

function subscribeVoiceSupport(): () => void {
  return () => {};
}

function makeAudioContext(): AudioContext {
  const Ctor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext: typeof AudioContext })
      .webkitAudioContext;
  return new Ctor({ sampleRate: PCM_SAMPLE_RATE });
}

// The default input-audio transcription model (Azure realtime supports whisper-1).
const DEFAULT_TRANSCRIPTION_MODEL = "whisper-1";

// The voice-activity-detection modes Azure realtime understands. ``server_vad``
// is the energy-threshold default; ``semantic_vad`` ends a turn on semantic
// completeness (no threshold/silence knobs).
export const VAD_TYPES = ["server_vad", "semantic_vad"] as const;
export type VadType = (typeof VAD_TYPES)[number];

// User-tunable live-session settings, surfaced in the panel's settings disclosure
// and threaded into the session.update. Every field DEFAULTS to the value the relay
// has always sent, so an untouched session is byte-for-byte identical to before.
// ``null``/empty fields are omitted from the payload entirely (the model applies
// its own default), which is how today's payload omits e.g. temperature.
export interface VoiceSessionSettings {
  // Browser-side startup/recovery buffering. This never leaves the client.
  playbackProfile: PlaybackProfile;
  // Sampling temperature, or null to omit (model default — today's behavior).
  temperature: number | null;
  vadType: VadType;
  // server_vad energy threshold (0–1), or null to omit (model default).
  vadThreshold: number | null;
  // server_vad trailing-silence cutoff in ms, or null to omit (model default).
  vadSilenceMs: number | null;
  // Input-audio transcription model.
  transcriptionModel: string;
  // Optional transcription language hint (ISO-639-1, e.g. "en"), or "" to omit.
  language: string;
}

export const DEFAULT_VOICE_SETTINGS: VoiceSessionSettings = {
  playbackProfile: DEFAULT_PLAYBACK_PROFILE,
  temperature: null,
  vadType: "server_vad",
  vadThreshold: null,
  vadSilenceMs: null,
  transcriptionModel: DEFAULT_TRANSCRIPTION_MODEL,
  language: "",
};

export function isSpeechVoiceProvider(
  provider: VoiceProvider | undefined,
): provider is SpeechVoiceProvider {
  return provider?.id === "speech_voice_live";
}

export function resolveSpeechManagedModel(
  modelId: string | null | undefined,
  provider: SpeechVoiceProvider | undefined = SPEECH_PROVIDER,
): SpeechManagedModel | undefined {
  if (!provider) return undefined;
  return (
    provider.managedModels.find((model) => model.id === modelId) ??
    provider.managedModels.find((model) => model.id === provider.defaultManagedModelId) ??
    provider.managedModels[0]
  );
}

// The catalog transcription options a session on ``managedModel`` may use in
// place of the model's own default: only those listing its profile. The relay
// applies the same rule, so this only decides what the browser offers.
export function speechTranscriptionOptions(
  managedModel: SpeechManagedModel | undefined,
  provider: SpeechVoiceProvider | undefined = SPEECH_PROVIDER,
): readonly SpeechTranscriptionOption[] {
  if (!provider || !managedModel) return [];
  // Optional: a provider served by an older API has no such capability.
  return (
    provider.capabilities.inputTranscription?.options.filter((option) =>
      (option.profiles as readonly string[]).includes(managedModel.profile),
    ) ?? []
  );
}

export function resolveSpeechTranscriptionOption(
  managedModel: SpeechManagedModel | undefined,
  selected: string | null | undefined,
  provider: SpeechVoiceProvider | undefined = SPEECH_PROVIDER,
): SpeechTranscriptionOption | undefined {
  if (!selected) return undefined;
  return speechTranscriptionOptions(managedModel, provider).find(
    (option) => option.model === selected,
  );
}

// Whether a Speech managed model honours temperature. The catalog says no for
// the GPT-5.x reasoning models; the relay then omits any temperature, so the
// browser neither offers nor sends one. A provider served by an older API has
// no flag, which keeps the control.
export function speechModelSupportsSampling(
  managedModel: SpeechManagedModel | undefined,
): boolean {
  return managedModel?.samplingSupported !== false;
}

// "MAI Transcribe 2 (preview)": the catalog's own name plus its release stage.
export function transcriptionOptionLabel(
  option: Pick<SpeechTranscriptionOption, "displayName" | "preview">,
): string {
  return option.preview ? `${option.displayName} (preview)` : option.displayName;
}

// The bounds of a numeric session voice parameter in a Speech catalog.
export interface SpeechVoiceParameterRange {
  min: number;
  max: number;
}

function speechCapabilities(
  provider: VoiceProvider | null | undefined,
): Record<string, unknown> | null {
  return provider?.id === "speech_voice_live"
    ? (provider.capabilities as Record<string, unknown>)
    : null;
}

function voiceParameterRange(value: unknown): SpeechVoiceParameterRange | null {
  if (!value || typeof value !== "object") return null;
  const { min, max } = value as { min?: unknown; max?: unknown };
  return typeof min === "number" &&
    typeof max === "number" &&
    Number.isFinite(min) &&
    Number.isFinite(max) &&
    min < max
    ? { min, max }
    : null;
}

/**
 * The speaking rate range a Speech provider offers, or null. Voice settings pass
 * the server's advertised provider (an older API offers none, and its relay
 * would drop a rate); a session reads the catalog bundled with this build.
 */
export function speechSpeakingRateRange(
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): SpeechVoiceParameterRange | null {
  return voiceParameterRange(speechCapabilities(provider)?.speakingRate);
}

/** The Dragon HD voice temperature range a Speech provider offers, or null. */
export function speechHdVoiceTemperatureRange(
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): SpeechVoiceParameterRange | null {
  return voiceParameterRange(speechCapabilities(provider)?.hdVoiceTemperature);
}

// Whether the catalog lists ``voice`` as a Dragon HD voice: the only voices that
// take a voice temperature. The relay applies the same list.
export function isSpeechHdVoice(
  voice: string,
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): boolean {
  const voices = speechCapabilities(provider)?.voices as
    | { hdOptions?: readonly string[] }
    | undefined;
  return voices?.hdOptions?.includes(voice) ?? false;
}

/** A finite number clamped into ``range``; anything else, or no range, is null. */
export function clampToRange(
  value: unknown,
  range: SpeechVoiceParameterRange | null,
): number | null {
  if (!range || typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(range.max, Math.max(range.min, value));
}

export type SpeechVoiceFamily = "hd" | "multilingual" | "neural" | "mai";

export interface SpeechVoiceGroup {
  family: SpeechVoiceFamily;
  label: string;
  voices: string[];
}

const SPEECH_VOICE_FAMILIES: readonly SpeechVoiceFamily[] = ["hd", "multilingual", "neural", "mai"];
const SPEECH_VOICE_FAMILY_LABELS: Record<SpeechVoiceFamily, string> = {
  hd: "Dragon HD",
  multilingual: "Multilingual",
  neural: "Neural",
  mai: "MAI",
};

// A catalog voice's family: Dragon HD from the catalog's own list, the others by
// the shape of the Azure voice name.
export function speechVoiceFamily(
  voice: string,
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): SpeechVoiceFamily {
  if (isSpeechHdVoice(voice, provider)) return "hd";
  if (voice.includes(":MAI-Voice-")) return "mai";
  if (voice.endsWith("MultilingualNeural")) return "multilingual";
  return "neural";
}

/**
 * A Speech provider's catalog voices by family (Dragon HD, Multilingual, Neural,
 * MAI), in catalog order within each. A family of only preview voices says so.
 */
export function speechVoiceGroups(
  provider: VoiceProvider | null = SPEECH_PROVIDER ?? null,
): SpeechVoiceGroup[] {
  const voices = speechCapabilities(provider)?.voices as
    | { options?: readonly string[]; previewOptions?: readonly string[] }
    | undefined;
  const options = voices?.options ?? [];
  const preview = new Set(voices?.previewOptions ?? []);
  return SPEECH_VOICE_FAMILIES.flatMap((family) => {
    const members = options.filter((voice) => speechVoiceFamily(voice, provider) === family);
    if (members.length === 0) return [];
    const allPreview = members.every((voice) => preview.has(voice));
    const label = `${SPEECH_VOICE_FAMILY_LABELS[family]}${allPreview ? " (preview)" : ""}`;
    return [{ family, label, voices: members }];
  });
}

export function isVadType(value: string): value is VadType {
  return (VAD_TYPES as readonly string[]).includes(value);
}

// The realtime-category models offered in the voice model picker. The voice panel
// (and its model picker) only ever deals with realtime models; chat/capability
// models are reached through their own surfaces. Pure + structural so it is unit
// testable without the full ModelEntry type.
export function realtimeModels<
  T extends { category: string; runtimeEnabled?: boolean; requiredRealtimeProtocol?: "ga" | null },
>(models: T[], protocol: "preview" | "ga" = "preview"): T[] {
  return models.filter(
    (m) =>
      m.category === "realtime" &&
      m.runtimeEnabled !== false &&
      (m.requiredRealtimeProtocol == null || m.requiredRealtimeProtocol === protocol),
  );
}

// Builds the session.update frame the browser sends on connect. With the default
// settings this is byte-for-byte the original payload: optional fields
// (temperature, VAD threshold/silence, language) are only added when explicitly
// set, so the relay's transparent-pump behavior is preserved until a user opts in.
export function sessionUpdate(
  voice: string,
  settings: VoiceSessionSettings = DEFAULT_VOICE_SETTINGS,
): string {
  // Guard against a stale/invalid stored value reaching the upstream model.
  const selected = isRealtimeVoice(voice) ? voice : DEFAULT_VOICE;
  const turnDetection: Record<string, unknown> = { type: settings.vadType };
  // threshold / silence are server_vad knobs; semantic_vad ignores them, so only
  // attach them for server_vad (and only when explicitly set).
  if (settings.vadType === "server_vad") {
    if (settings.vadThreshold != null) turnDetection.threshold = settings.vadThreshold;
    if (settings.vadSilenceMs != null) {
      turnDetection.silence_duration_ms = settings.vadSilenceMs;
    }
  }
  const transcription: Record<string, unknown> = {
    model: settings.transcriptionModel || DEFAULT_TRANSCRIPTION_MODEL,
  };
  if (settings.language) transcription.language = settings.language;
  const session: Record<string, unknown> = {
    voice: selected,
    input_audio_format: "pcm16",
    output_audio_format: "pcm16",
    turn_detection: turnDetection,
    input_audio_transcription: transcription,
  };
  if (settings.temperature != null) session.temperature = settings.temperature;
  return JSON.stringify({ type: "session.update", session });
}

export function speechSessionUpdate(
  modelId: string | null | undefined,
  settings: SpeechVoiceLiveSettings = DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
  echoReference: SpeechEchoReference | null = null,
): string {
  const provider = SPEECH_PROVIDER;
  const managedModel = resolveSpeechManagedModel(modelId, provider);
  const allowedVoices: readonly string[] =
    provider?.capabilities.voices.options ?? [DEFAULT_SPEECH_VOICE];
  const allowedLocales: readonly string[] =
    provider?.capabilities.locale?.options ?? [DEFAULT_SPEECH_LOCALE];
  const allowedTurnDetection =
    (provider?.capabilities.turnDetection.options ?? [
      DEFAULT_SPEECH_TURN_DETECTION,
      "azure_semantic_vad_multilingual",
    ]) as readonly string[];
  const voice =
    typeof settings.voice === "string" && allowedVoices.includes(settings.voice)
      ? settings.voice
      : allowedVoices[0] ?? DEFAULT_SPEECH_VOICE;
  const locale =
    typeof settings.locale === "string" && allowedLocales.includes(settings.locale)
      ? settings.locale
      : allowedLocales[0] ?? DEFAULT_SPEECH_LOCALE;
  const turnDetection =
    typeof settings.turnDetection === "string" &&
    allowedTurnDetection.includes(settings.turnDetection)
      ? settings.turnDetection
      : allowedTurnDetection[0] ?? DEFAULT_SPEECH_TURN_DETECTION;
  const noiseSuppression =
    provider?.capabilities.noiseSuppression?.default ??
    DEFAULT_SPEECH_NOISE_SUPPRESSION;
  const echoCancellation =
    provider?.capabilities.echoCancellation?.default ??
    DEFAULT_SPEECH_ECHO_CANCELLATION;
  const transcriptionOption = resolveSpeechTranscriptionOption(
    managedModel,
    settings.transcriptionModel,
    provider,
  );
  const speechVoice: Record<string, unknown> = {
    type: provider?.capabilities.voices.kind ?? "azure-standard",
    name: voice,
    locale,
  };
  // Both are omitted unless set, which keeps the default frame unchanged. The
  // relay clamps them again and sends a voice temperature only for an HD voice.
  const voiceTemperature = isSpeechHdVoice(voice, provider ?? null)
    ? clampToRange(settings.voiceTemperature, speechHdVoiceTemperatureRange(provider ?? null))
    : null;
  if (voiceTemperature !== null) speechVoice.temperature = voiceTemperature;
  const speakingRate = clampToRange(
    settings.speakingRate,
    speechSpeakingRateRange(provider ?? null),
  );
  if (speakingRate !== null) speechVoice.rate = speakingRate;
  const session: Record<string, unknown> = {
    voice: speechVoice,
    input_audio_transcription: {
      model:
        transcriptionOption?.model ??
        managedModel?.inputTranscription.model ??
        (managedModel?.profile === "azure_speech_chain"
          ? "azure-speech"
          : "gpt-4o-transcribe"),
      language: locale,
    },
    turn_detection: {
      type: turnDetection,
      interrupt_response: settings.interruptResponse,
      auto_truncate: settings.autoTruncate,
    },
    input_audio_noise_reduction: { type: noiseSuppression },
    // With the client echo reference the microphone audio is stereo: channel 0
    // the microphone, channel 1 what this page plays. The relay sets the same
    // fields itself; Azure can't change them during the session.
    input_audio_echo_cancellation: echoReference
      ? { type: echoCancellation, reference_source: "client", channels: echoReference.channels }
      : { type: echoCancellation },
  };
  if (
    speechModelSupportsSampling(managedModel) &&
    typeof settings.temperature === "number" &&
    Number.isFinite(settings.temperature)
  ) {
    session.temperature = Math.min(2, Math.max(0, settings.temperature));
  }
  return JSON.stringify({ type: "session.update", session });
}

export function buildVoiceLiveWebSocketUrl(
  baseUrl: string,
  input: {
    providerId: VoiceProviderId;
    model?: string | null;
    region?: string | null;
    sessionId?: string | null;
    agent?: string | null;
    tools?: boolean;
    avatar?: string | null;
    // Live-Reference AEC (preview): only with a photo avatar.
    echoReference?: boolean;
  },
): string {
  const params = new URLSearchParams();
  params.set("provider", input.providerId);
  if (input.sessionId) params.set("session", input.sessionId);
  if (input.providerId === "azure_openai") {
    if (input.model) params.set("model", input.model);
    if (input.region) params.set("region", input.region);
  } else if (input.providerId === "speech_voice_live" && input.model) {
    params.set("model", input.model);
  }
  // Photo avatars are a Speech Voice Live feature; only a well-formed record id
  // is ever sent, and the server re-checks ownership on every connection.
  if (input.providerId === "speech_voice_live" && isPhotoAvatarId(input.avatar)) {
    params.set("avatar", input.avatar);
    // The relay alone decides whether the catalog offers the client echo reference.
    if (input.echoReference) params.set("echoRef", "client");
  }
  if (input.agent) params.set("agent", input.agent);
  if (input.tools) params.set("tools", "1");
  const qs = params.toString();
  return qs ? `${baseUrl}?${qs}` : baseUrl;
}

// A readable label for a server-executed tool name (e.g. "get_current_time" ->
// "get current time") for the live-voice activity hint.
export function friendlyToolName(name: string): string {
  return name.replace(/[_-]+/g, " ").trim() || name;
}

// One prior text-chat turn used to seed a fresh live session with context.
export interface VoiceSeedTurn {
  role: "user" | "assistant";
  text: string;
}

// Bounds on how much prior text history we replay into a new live session: seed
// useful context without flooding the model or the seed payload.
const MAX_SEED_TURNS = 20;
const MAX_SEED_CHARS = 6000;

// Builds the conversation.item.create frames that seed a fresh live session with
// recent text-chat history so voice continues the SAME conversation. These pass
// through the relay's protocol adapter (GA renames assistant content). The newest turns
// are kept within the char budget, then emitted oldest-first to preserve order.
// Seeded items are passive context — they do not trigger a model response (only
// the user speaking does), so the session opens silently with memory of the chat.
export function seedFrames(history: VoiceSeedTurn[]): string[] {
  const recent = history
    .filter((t) => t.text && t.text.trim())
    .slice(-MAX_SEED_TURNS);
  const selected: VoiceSeedTurn[] = [];
  let budget = MAX_SEED_CHARS;
  for (let i = recent.length - 1; i >= 0 && budget > 0; i--) {
    const text = recent[i].text.trim().slice(0, budget);
    selected.unshift({ role: recent[i].role, text });
    budget -= text.length;
  }

  return selected.map((t) =>
    JSON.stringify({
      type: "conversation.item.create",
      item: {
        type: "message",
        role: t.role,
        content: [
          { type: t.role === "user" ? "input_text" : "text", text: t.text },
        ],
      },
    }),
  );
}

export function buildInitialVoiceFrames(input: {
  providerId: VoiceProviderId;
  model?: string | null;
  voice: string;
  history?: VoiceSeedTurn[];
  settings?: VoiceSessionSettings;
  speechSettings?: SpeechVoiceLiveSettings;
  echoReference?: SpeechEchoReference | null;
}): string[] {
  const sessionFrame =
    input.providerId === "speech_voice_live"
      ? speechSessionUpdate(input.model, input.speechSettings, input.echoReference ?? null)
      : sessionUpdate(input.voice, input.settings);
  return [sessionFrame, ...seedFrames(input.history ?? [])];
}

// Builds the WebSocket auth subprotocols. Under Entra we pass a real bearer token;
// otherwise we carry the dev identity (honored by the relay only when dev auth is
// permitted). Returns null when Entra is on but no token can be acquired (the
// caller surfaces a sign-in error rather than opening an unauthenticated socket).
async function buildSubprotocols(
  config: VoiceLiveConfig,
): Promise<string[] | null> {
  if (isEntraEnabled()) {
    const token = await getApiAccessToken();
    if (!token) return null;
    return [BEARER_SUBPROTOCOL, token];
  }
  return [DEV_SUBPROTOCOL, encodeDevCredential(config.devUser || "dev")];
}

interface LiveSession {
  ws: WebSocket;
  ctx: AudioContext;
  stream: MediaStream;
  worklet: AudioWorkletNode;
  source: MediaStreamAudioSourceNode;
  scheduled: Set<AudioBufferSourceNode>;
  nextPlayTime: number;
  // Set once ws.onopen fires. Distinguishes a handshake failure (the browser
  // can't surface the HTTP status of a rejected upgrade, e.g. a 503 from the
  // gateway) from a drop of an already-live session, so onerror/onclose can
  // report the right message.
  opened: boolean;
  cleaned: boolean;
  errorReported: boolean;
  protocolError: SafeProtocolError | null;
  // Bound to every captured track's "ended" event so cleanup can remove the
  // listener deterministically (see onTrackEnded wiring in start()).
  onTrackEnded: (() => void) | null;
  // Same deterministic-removal pattern as onTrackEnded, but for "mute" (see
  // MIC_TRACK_MUTED_MESSAGE for why this needs its own listener).
  onTrackMuted: (() => void) | null;
  // Bounded grace-period timer started when ctx.onstatechange observes the
  // AudioContext go "suspended" mid-session (see AUDIO_CONTEXT_SUSPENDED_MESSAGE).
  // Tracked on the session so cleanupSession can clear it deterministically.
  suspendRecoveryTimer: ReturnType<typeof setTimeout> | null;
  // Present only for a live photo avatar session.
  avatarPlayer: AvatarVideoPlayer | null;
  releaseAvatarSound?: () => void;
  // Why the relay ended an avatar session on purpose (idle or time limit).
  avatarEndReason: string | null;
  // Sends a typed line into this live session (see start()); false when the
  // session can't take it right now.
  sendText?: (text: string) => boolean;
  // Releases queued typed lines if the server never answers the user's speech.
  typedReleaseTimer: ReturnType<typeof setTimeout> | null;
  // Releases a microphone pause the avatar's player failed to end on time.
  micPauseTimer: ReturnType<typeof setTimeout> | null;
  // The catalog transcription option this session's setup frame chose, or null
  // for the managed model's own default (or Azure OpenAI).
  transcriptionOption: SpeechTranscriptionOption | null;
  // Live-Reference AEC (preview): the catalog contract this session asked the
  // relay for, or null. The avatar's audio then plays through `referenceBus`,
  // which feeds the speakers and the capture worklet's reference input.
  echoReference: SpeechEchoReference | null;
  avatarAudio: MediaElementAudioSourceNode | null;
  referenceBus: GainNode | null;
  // The microphone feeds the capture worklet. With the echo reference it waits
  // for Azure's session.updated, bounded by echoReferenceTimer.
  micConnected: boolean;
  echoReferenceTimer: ReturnType<typeof setTimeout> | null;
}

// The message shown when the WebSocket fails or closes before ever reaching
// ws.onopen. A rejected upgrade handshake (e.g. the gateway or upstream
// realtime service returning a non-101 status) is invisible to the browser as
// anything but a bare error/close — there is no HTTP status to read — so this
// is the most specific, actionable message that can be shown.
const GATEWAY_UNAVAILABLE_MESSAGE =
  "Voice gateway or realtime service is unavailable. Try again.";
const LIVE_CONNECTION_ERROR_MESSAGE = "Live voice connection error.";
// The browser/OS can kill the mic track out from under an otherwise-healthy
// WebSocket (permission revoked from the address bar mid-call, input device
// unplugged/disconnected, another app taking exclusive access, a laptop lid
// close). Nothing else observes this — the socket stays open and "live" — so
// without an explicit `ended` listener the session silently stops hearing the
// user with no error at all. This is surfaced through the same finishSession
// path as a protocol error so it gets one consistent teardown + message.
const MIC_TRACK_ENDED_MESSAGE =
  "Microphone stopped providing audio (permission revoked or device disconnected). Reconnect to continue.";
// `track.muted` is a *different* failure mode than "ended": the track stays
// `readyState === "live"` (so `onended` never fires) while the underlying
// source stops delivering samples -- e.g. an OS-level privacy mute toggle, a
// hardware conflict with another app grabbing the mic, or a Bluetooth/OS
// audio-routing hiccup. Unlike "ended", `muted` doesn't consistently signal a
// *permanent* loss (browsers can unmute on their own), but silently staying
// "live" with a muted track is exactly the "voice no longer hears me" failure
// mode this reconnect message exists to make explicit rather than silent.
const MIC_TRACK_MUTED_MESSAGE =
  "Microphone stopped receiving audio (it may have been muted by your system or another app). Reconnect to continue.";
// Chrome (since v66) and Safari can and do suspend an active AudioContext --
// even one with a live MediaStreamTrack source feeding an AudioWorkletNode --
// when a tab is backgrounded, to save power; this is not reliably prevented
// just because audio capture is in progress. Suspension silently stops the
// capture worklet with no other observable signal (the mic track stays
// "live" and unmuted, the socket stays open) -- another way "voice no longer
// hears them" can happen with everything else looking healthy. A brief grace
// period lets a quick resume() (e.g. the user glances right back at the tab)
// self-heal silently; only a suspension that outlasts the grace period is
// treated as the same explicit, fatal failure as a dead/muted mic.
const AUDIO_CONTEXT_SUSPENDED_MESSAGE =
  "Live voice paused because the browser suspended audio processing (often from backgrounding the tab). Reconnect to continue.";
const AUDIO_CONTEXT_RESUME_GRACE_MS = 4000;

// Live-Reference AEC (preview). A session that can't start it names the way back
// instead of silently switching to another mode.
const ECHO_REFERENCE_HINT =
  "Precise echo cancellation is a preview: set \u201cWhile the avatar talks\u201d to \u201cPause my microphone\u201d in Voice settings and start again.";
const ECHO_REFERENCE_UNAVAILABLE_MESSAGE = `This browser can't route the avatar's audio for precise echo cancellation. ${ECHO_REFERENCE_HINT}`;
const ECHO_REFERENCE_UNCONFIRMED_MESSAGE = `Azure didn't confirm the session settings, so live voice stopped. ${ECHO_REFERENCE_HINT}`;
// How long the microphone waits for Azure's session.updated before giving up.
export const ECHO_REFERENCE_CONFIRM_TIMEOUT_MS = 15_000;
// Azure's refusals of a client echo reference configuration.
const ECHO_REFERENCE_ERROR_CODE_RE = /^(?:invalid_ec_|change_in_ec_)/;

// The hint for a failed echo-reference session: before Azure confirmed the
// session, or for Azure's own echo-reference refusals afterwards.
function echoReferenceHint(session: LiveSession, code: string | null): string {
  if (!session.echoReference) return "";
  return !session.micConnected || (code !== null && ECHO_REFERENCE_ERROR_CODE_RE.test(code))
    ? ` ${ECHO_REFERENCE_HINT}`
    : "";
}

interface PendingLiveSession {
  ctx: AudioContext | null;
  stream: MediaStream | null;
  avatarPlayer: AvatarVideoPlayer | null;
  cleaned: boolean;
}

const AVATAR_IDLE_ENDED_MESSAGE =
  "The avatar session ended because nobody spoke for a while. Start Voice Live again to continue.";
const AVATAR_LIMIT_ENDED_MESSAGE =
  "The avatar session reached its time limit. Start Voice Live again to continue.";
const AVATAR_VIDEO_FAILED_MESSAGE =
  "The avatar video couldn't play in this browser. Choose \u201cNone (voice only)\u201d as the avatar in Voice settings to continue.";
const AVATAR_REQUIRED_MESSAGE = "This session requires a playable avatar. Check your browser and avatar selection.";

function avatarEndMessage(reason: string | null): string | null {
  if (reason === "idle_timeout") return AVATAR_IDLE_ENDED_MESSAGE;
  if (reason === "session_limit") return AVATAR_LIMIT_ENDED_MESSAGE;
  return null;
}

function retryPhrase(seconds: unknown): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) {
    return " Try again later.";
  }
  const minutes = Math.ceil(seconds / 60);
  return minutes <= 1
    ? " Try again in a minute."
    : ` Try again in ${minutes} minutes.`;
}

/**
 * A readable message for the relay's bounded avatar errors, or null for any
 * other error (which keeps the generic protocol-error formatting).
 */
export function avatarErrorMessage(value: unknown): string | null {
  const error =
    value && typeof value === "object" ? (value as Record<string, unknown>) : {};
  if (error.type !== "avatar_error") return null;
  switch (error.code) {
    case "cost_unknown_under_cap":
      return "Live avatar time can't be priced while your usage has a spending cap, so the avatar can't start.";
    case "avatar_frame_too_large":
    case "avatar_stream_refused":
      return "The avatar video stream failed, so the session ended.";
    case "avatar_connect_refused":
      return "This session doesn't accept WebRTC avatar connections.";
    case "avatar_unavailable":
      break;
    default:
      return "Live avatars are unavailable right now.";
  }
  switch (error.reason) {
    case "not_found":
      return "This avatar no longer exists. Choose another avatar in Voice settings.";
    case "not_ready":
      return "This avatar isn't ready for live voice yet.";
    case "needs_reverification":
      return `The avatar service couldn't verify this avatar.${retryPhrase(error.retry_after_seconds)}`;
    case "verification_failed":
      return "The avatar service couldn't verify this avatar, so the session ended.";
    case "not_confirmed":
      return "The avatar service didn't start this avatar, so the session ended.";
    case "home_changed":
    case "home_mismatch":
      return "This avatar can't be used with live voice in this deployment.";
    case "policy_denied":
      return "Live avatars aren't permitted for your account.";
    case "disabled":
      return "Photo avatars are turned off.";
    case "capability_unavailable":
      return "Live avatars are waiting on access approval.";
    default:
      return "Live avatars are unavailable right now.";
  }
}

const MAX_SAFE_ERROR_CHARS = 512;
const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f-\u009f]/g;
const JWT_RE = /\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b/g;
const BEARER_RE = /\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi;
const SECRET_QUERY_RE =
  /([?&](?:api[_-]?key|access[_-]?token|token|sig)=)[^&#\s]+/gi;
const SECRET_VALUE_RE =
  /(\b(?:api[_-]?key|access[_-]?token|token|authorization)\b\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)/gi;

export function sanitizeVoiceErrorValue(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const safe = value
    .replace(CONTROL_CHARS_RE, " ")
    .replace(BEARER_RE, "Bearer [REDACTED]")
    .replace(JWT_RE, "[REDACTED]")
    .replace(SECRET_QUERY_RE, "$1[REDACTED]")
    .replace(SECRET_VALUE_RE, "$1[REDACTED]")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, MAX_SAFE_ERROR_CHARS);
  return safe || null;
}

export interface SafeProtocolError {
  type: string | null;
  code: string | null;
  param: string | null;
  eventId: string | null;
  message: string;
}

export function parseVoiceProtocolError(value: unknown): SafeProtocolError {
  const error =
    value && typeof value === "object" ? (value as Record<string, unknown>) : {};
  const metadataValue = (field: unknown) =>
    sanitizeVoiceErrorValue(field)?.slice(0, 96) ?? null;
  return {
    type: metadataValue(error.type),
    code: metadataValue(error.code),
    param: metadataValue(error.param),
    eventId: metadataValue(error.event_id),
    message:
      sanitizeVoiceErrorValue(error.message) ?? "Live voice reported an error.",
  };
}

export function formatVoiceProtocolError(error: SafeProtocolError): string {
  const metadata = [
    error.type ? `type: ${error.type}` : null,
    error.code ? `code: ${error.code}` : null,
    error.param ? `param: ${error.param}` : null,
    error.eventId ? `event_id: ${error.eventId}` : null,
  ].filter(Boolean);
  const suffix = metadata.length ? ` (${metadata.join("; ")})` : "";
  return `${error.message.slice(0, MAX_SAFE_ERROR_CHARS - suffix.length)}${suffix}`;
}

/**
 * Explains a ``conversation.item.input_audio_transcription.failed`` event. The
 * session stays connected (a native-audio model may still answer), but that
 * turn has no transcript, and nothing switches to another model on its behalf.
 * ``option`` is the catalog transcription option the session chose, if any.
 */
export function transcriptionFailureNotice(
  error: unknown,
  option: Pick<SpeechTranscriptionOption, "displayName" | "preview"> | null = null,
): string {
  const lead = option
    ? `${transcriptionOptionLabel(option)} couldn't transcribe your last turn: `
    : "Your last turn couldn't be transcribed: ";
  const advice = option
    ? " If this continues, choose Model default transcription in Voice settings."
    : "";
  // The upstream detail yields room first, so the guidance is never cut off.
  const room = Math.max(0, MAX_SAFE_ERROR_CHARS - lead.length - advice.length - 1);
  let detail = formatVoiceProtocolError(parseVoiceProtocolError(error)).slice(0, room);
  if (!/[.!?]$/.test(detail)) detail += ".";
  return `${lead}${detail}${advice}`;
}

const RESPONSE_FAILURE_ADVICE = " Try another speech model or voice in Setup > Voice.";

/**
 * Explains a reply Azure ended with ``status: "failed"``: its error type, code
 * and param, plus its message as bounded plain text (rendered as text, never
 * HTML). The session stays connected, and nothing retries on the user's behalf.
 */
function responseFailureNotice(error: unknown): string {
  const lead = "Azure couldn't complete the reply";
  const record =
    error && typeof error === "object" ? (error as Record<string, unknown>) : {};
  const parsed = parseVoiceProtocolError(record);
  const message = sanitizeVoiceErrorValue(record.message);
  const metadata = [
    parsed.type ? `type: ${parsed.type}` : null,
    parsed.code ? `code: ${parsed.code}` : null,
    parsed.param ? `param: ${parsed.param}` : null,
  ].filter(Boolean);
  const suffix = metadata.length ? ` (${metadata.join("; ")})` : "";
  // The message yields room first, so the error codes and guidance are never cut off.
  const room = Math.max(
    0,
    MAX_SAFE_ERROR_CHARS - lead.length - suffix.length - RESPONSE_FAILURE_ADVICE.length - 3,
  );
  let detail = `${message ? `: ${message.slice(0, room)}` : ""}${suffix}`;
  if (!/[.!?]$/.test(detail)) detail += ".";
  return `${lead}${detail}${RESPONSE_FAILURE_ADVICE}`;
}

/**
 * The notice for a ``response.done`` that did not complete, or null. A failed
 * reply, or one Azure ended early for a reason other than the user's own turn
 * or cancel (a content filter, the output limit), is explained; a barge-in or
 * Interrupt needs no explanation.
 */
export function responseDoneNotice(response: unknown): string | null {
  if (!response || typeof response !== "object") return null;
  const { status, status_details: details } = response as {
    status?: unknown;
    status_details?: unknown;
  };
  const detail =
    details && typeof details === "object" ? (details as Record<string, unknown>) : {};
  if (status === "failed") return responseFailureNotice(detail.error);
  if (status !== "incomplete") return null;
  switch (detail.reason) {
    case "turn_detected":
    case "client_cancelled":
      return null;
    case "content_filter":
      return "Azure's content filter stopped the reply.";
    case "max_output_tokens":
      return "The reply reached its length limit and was cut short.";
    default: {
      const reason = sanitizeVoiceErrorValue(detail.reason)?.slice(0, 96);
      return reason
        ? `Azure ended the reply early (reason: ${reason}).`
        : "Azure ended the reply early.";
    }
  }
}

export function formatVoiceCloseError(
  opened: boolean,
  event?: Pick<CloseEvent, "code" | "reason"> | null,
): string {
  if (opened && event?.code === 1011 && event.reason.trim().toLowerCase() === "keepalive ping timeout") {
    return "The live voice connection stopped responding. Your microphone was stopped; start a new session to try again.";
  }
  const base = opened ? LIVE_CONNECTION_ERROR_MESSAGE : GATEWAY_UNAVAILABLE_MESSAGE;
  const reason = sanitizeVoiceErrorValue(event?.reason);
  const details = [
    typeof event?.code === "number" && event.code > 0 ? `code: ${event.code}` : null,
    reason ? `reason: ${reason}` : null,
  ].filter(Boolean);
  return `${base}${details.length ? ` (${details.join("; ")})` : ""}`.slice(
    0,
    MAX_SAFE_ERROR_CHARS,
  );
}

// Real-time speech-to-speech controller. Owns the WS + mic capture + playback
// lifecycle and tears everything down on stop or unmount.
export function useVoiceLive(
  config: VoiceLiveConfig,
  providerId: VoiceProviderId,
  model: string | null,
  region: string | null,
  voice: string,
  onError: (message: string) => void,
  agent: string | null = null,
  history: VoiceSeedTurn[] = [],
  settings: VoiceSessionSettings = DEFAULT_VOICE_SETTINGS,
  speechSettings: SpeechVoiceLiveSettings = DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
  tools: boolean = false,
  sessionId: string | null = null,
  avatar: LiveAvatarSelection | null = null,
): VoiceLiveController {
  const [status, setStatus] = useState<VoiceLiveStatus>("idle");
  const supported = useSyncExternalStore(
    subscribeVoiceSupport,
    supportsVoiceLive,
    () => false,
  );
  const [userTranscript, setUserTranscript] = useState("");
  const [assistantTranscript, setAssistantTranscript] = useState("");
  const [toolActivity, setToolActivity] = useState("");
  const [turns, setTurns] = useState<LiveTurn[]>([]);
  const [listening, setListening] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [avatarView, setAvatarView] = useState<LiveAvatarView | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const sessionRef = useRef<LiveSession | null>(null);
  const pendingRef = useRef<PendingLiveSession | null>(null);
  const startingRef = useRef(false);
  const attemptRef = useRef(0);
  const mountedRef = useRef(true);

  const onErrorRef = useRef(onError);
  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  // The voice is read at connect time (it locks for the session after the first
  // audio reply). A ref keeps the latest selection without re-creating ``start``
  // or restarting a live session when the picker changes.
  const voiceRef = useRef(voice);
  useEffect(() => {
    voiceRef.current = voice;
  }, [voice]);
  const providerIdRef = useRef(providerId);
  useEffect(() => {
    providerIdRef.current = providerId;
  }, [providerId]);
  const regionRef = useRef(region);
  useEffect(() => {
    regionRef.current = region;
  }, [region]);
  const modelRef = useRef(model);
  useEffect(() => {
    modelRef.current = model;
  }, [model]);
  const sessionIdRef = useRef(sessionId);
  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  // Recent text-chat history to seed into the next live session, kept in a ref so
  // updates don't re-create ``start`` or restart a live session mid-conversation.
  const historyRef = useRef(history);
  useEffect(() => {
    historyRef.current = history;
  }, [history]);

  // Session settings + the per-session tools opt-in are read at connect time only,
  // so refs keep ``start`` stable while the user edits them in the panel.
  const settingsRef = useRef(settings);
  useEffect(() => {
    settingsRef.current = settings;
  }, [settings]);
  const speechSettingsRef = useRef(speechSettings);
  useEffect(() => {
    speechSettingsRef.current = speechSettings;
  }, [speechSettings]);
  const toolsRef = useRef(tools);
  useEffect(() => {
    toolsRef.current = tools;
  }, [tools]);
  // Read at connect time like the other settings, so a picker change applies to
  // the next session without restarting the current one.
  const avatarRef = useRef(avatar);
  useEffect(() => {
    avatarRef.current = avatar;
  }, [avatar]);

  const cleanupPending = useCallback((pending: PendingLiveSession) => {
    if (pending.cleaned) return;
    pending.cleaned = true;
    if (pendingRef.current === pending) pendingRef.current = null;
    if (pending?.stream) {
      for (const track of pending.stream.getTracks()) track.stop();
    }
    if (pending?.ctx) {
      void pending.ctx.close().catch(() => {});
    }
    pending.avatarPlayer?.destroy();
  }, []);

  const cleanupSession = useCallback((s: LiveSession) => {
    if (s.cleaned) return;
    s.cleaned = true;
    if (sessionRef.current === s) sessionRef.current = null;
    s.releaseAvatarSound?.();
    try {
      for (const node of s.scheduled) {
        try {
          node.stop();
        } catch {
          /* already stopped */
        }
      }
      s.scheduled.clear();
    } catch {
      /* ignore */
    }
    try {
      s.worklet.port.onmessage = null;
      s.worklet.disconnect();
      s.source.disconnect();
    } catch {
      /* ignore */
    }
    // The avatar's audio route for the client echo reference, if any.
    try {
      s.avatarAudio?.disconnect();
      s.referenceBus?.disconnect();
    } catch {
      /* ignore */
    }
    if (s.echoReferenceTimer !== null) {
      clearTimeout(s.echoReferenceTimer);
      s.echoReferenceTimer = null;
    }
    for (const t of s.stream.getTracks()) {
      if (typeof t.removeEventListener === "function") {
        if (s.onTrackEnded) t.removeEventListener("ended", s.onTrackEnded);
        if (s.onTrackMuted) t.removeEventListener("mute", s.onTrackMuted);
      }
      t.stop();
    }
    try {
      if (s.ws.readyState === WebSocket.OPEN || s.ws.readyState === WebSocket.CONNECTING) {
        s.ws.close(1000, "client closed");
      }
    } catch {
      /* ignore */
    }
    if (s.suspendRecoveryTimer !== null) {
      clearTimeout(s.suspendRecoveryTimer);
      s.suspendRecoveryTimer = null;
    }
    if (s.typedReleaseTimer !== null) {
      clearTimeout(s.typedReleaseTimer);
      s.typedReleaseTimer = null;
    }
    if (s.micPauseTimer !== null) {
      clearTimeout(s.micPauseTimer);
      s.micPauseTimer = null;
    }
    // A microphone pause belongs to its session; the ended session's view drops it.
    if (s.avatarPlayer && mountedRef.current) {
      setAvatarView((prev) => (prev?.micPaused ? { ...prev, micPaused: false } : prev));
    }
    // Detach before close() so our own shutdown never re-enters this session
    // via a self-triggered "closed" statechange notification.
    s.ctx.onstatechange = null;
    void s.ctx.close().catch(() => {});
    s.avatarPlayer?.destroy();
  }, []);

  const teardown = useCallback(() => {
    const pending = pendingRef.current;
    if (pending) cleanupPending(pending);
    const session = sessionRef.current;
    if (session) cleanupSession(session);
  }, [cleanupPending, cleanupSession]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      attemptRef.current += 1;
      startingRef.current = false;
      teardown();
    };
  }, [teardown]);

  const start = useCallback(async () => {
    if (startingRef.current || sessionRef.current) return;
    if (!config.enabled || !config.wsUrl) {
      onErrorRef.current("Live voice isn't available.");
      return;
    }
    if (!supportsVoiceLive()) {
      onErrorRef.current("Live voice isn't supported in this browser.");
      return;
    }
    const attempt = ++attemptRef.current;
    startingRef.current = true;
    setStatus("connecting");
    setUserTranscript("");
    setAssistantTranscript("");
    setToolActivity("");
    setTurns([]);
    setListening(false);
    setSpeaking(false);
    setAvatarView(null);
    setNotice(null);
    const pending: PendingLiveSession = {
      ctx: null,
      stream: null,
      avatarPlayer: null,
      cleaned: false,
    };
    pendingRef.current = pending;
    // Transcript and response events arrive many times a second; a patch that
    // changes nothing keeps the same view so the stage does not re-render.
    const patchAvatar = (patch: Partial<LiveAvatarView>) => {
      if (!mountedRef.current) return;
      setAvatarView((prev) => {
        if (!prev) return prev;
        const keys = Object.keys(patch) as (keyof LiveAvatarView)[];
        return keys.some((key) => prev[key] !== patch[key]) ? { ...prev, ...patch } : prev;
      });
    };
    // Set once the session exists; the player may fail before that.
    const avatarEvents: {
      onFailure?: (reason: AvatarVideoFailure) => void;
      interrupt?: () => void;
      syncSound?: () => void;
    } = {};
    try {
      // A photo avatar (Speech Voice Live only) is attached and primed here,
      // inside the start gesture, so its video element may play sound later.
      // An avatar always requires a playable video stream.
      const avatarSelection =
        providerIdRef.current === "speech_voice_live" &&
        avatarRef.current &&
        isPhotoAvatarId(avatarRef.current.id)
          ? avatarRef.current
          : null;
      const avatarLiveEdgeSeconds =
        PLAYBACK_BUFFER_MS[settingsRef.current.playbackProfile] / 1000;
      // Read once per connection, like the other settings.
      const listening = effectiveAvatarListening(speechSettingsRef.current.avatarListening);
      let avatarElement: HTMLVideoElement | null = null;
      if (avatarSelection) {
        const env = browserAvatarVideoEnvironment();
        if (env && supportsAvatarVideo(env)) {
          const element = document.createElement("video");
          avatarElement = element;
          element.playsInline = true;
          element.autoplay = true;
          element.setAttribute("aria-label", `${avatarSelection.label} avatar video`);
          // Framing (fit or fill) belongs to the stage's stylesheet.
          element.style.cssText = "display:block;width:100%;height:100%";
          hardenAvatarVideoElement(element);
          const player = new AvatarVideoPlayer(element, env, {
            liveEdgeSeconds: avatarLiveEdgeSeconds,
            onFailure: (reason) => {
              patchAvatar({ failure: reason });
              avatarEvents.onFailure?.(reason);
            },
            onPlaybackBlocked: () => {
              patchAvatar({ playbackBlocked: true });
              avatarEvents.syncSound?.();
            },
            onFirstFrame: () => {
              patchAvatar({ started: true });
              avatarEvents.syncSound?.();
            },
          });
          pending.avatarPlayer = player;
          setAvatarView({
            element,
            label: avatarSelection.label,
            unsupported: false,
            failure: null,
            started: false,
            speaking: false,
            idleEndsAt: null,
            sessionEndsAt: null,
            playbackBlocked: false,
            resume: () => {
              if (attempt !== attemptRef.current) return;
              player.resume();
              patchAvatar({ playbackBlocked: false });
              avatarEvents.syncSound?.();
            },
            micPaused: false,
            interrupt: () => avatarEvents.interrupt?.(),
          });
          player.prime();
        } else if (config.avatarRequired) {
          throw new Error(AVATAR_REQUIRED_MESSAGE);
        } else {
          setAvatarView({
            element: null,
            label: avatarSelection.label,
            unsupported: true,
            failure: null,
            started: false,
            speaking: false,
            idleEndsAt: null,
            sessionEndsAt: null,
            playbackBlocked: false,
            resume: () => {},
            micPaused: false,
            interrupt: () => {},
          });
        }
      }
      if (config.avatarRequired && (!pending.avatarPlayer || pending.avatarPlayer.failed)) {
        throw new Error(AVATAR_REQUIRED_MESSAGE);
      }
      // Begin permission-gated browser APIs before the first await so this work is
      // still directly attributable to the microphone button's user gesture.
      const streamPromise = navigator.mediaDevices
        .getUserMedia({
          audio: microphoneConstraints(
            providerIdRef.current,
            Boolean(pending.avatarPlayer && !pending.avatarPlayer.failed),
            listening,
          ),
        })
        .catch((error: unknown) => {
          if (attempt === attemptRef.current) {
            reportClientEvent("microphone_error", {
              code:
                error instanceof Error || error instanceof DOMException
                  ? error.name
                  : null,
            });
          }
          throw error;
        })
        .then((stream) => {
          if (attempt !== attemptRef.current) {
            for (const track of stream.getTracks()) track.stop();
            throw new DOMException("Voice start cancelled.", "AbortError");
          }
          pending.stream = stream;
          return stream;
        });
      const ctx = makeAudioContext();
      pending.ctx = ctx;
      const resumePromise = ctx.resume();
      const [subprotocols, stream] = await Promise.all([
        buildSubprotocols(config),
        streamPromise,
        resumePromise,
      ]).then(([protocols, mediaStream]) => [protocols, mediaStream] as const);

      if (attempt !== attemptRef.current) return;
      if (!subprotocols) {
        onErrorRef.current("Please sign in to use live voice.");
        teardown();
        setStatus("idle");
        return;
      }
      if (!mountedRef.current) {
        for (const t of stream.getTracks()) t.stop();
        return;
      }
      await ctx.audioWorklet.addModule(CAPTURE_WORKLET_PATH);
      if (attempt !== attemptRef.current) return;
      const source = ctx.createMediaStreamSource(stream);

      // The relay resolves the realtime deployment and (when ?agent= is set) the
      // agent's server-authoritative persona + tool allowlist; the browser only
      // names them. An unknown/disabled agent falls back to the generic assistant.
      const boundSessionId = sessionIdRef.current;
      // A player that already failed (for example, no MediaSource object) means
      // this session is voice only: the relay is never asked for an avatar.
      if (pending.avatarPlayer?.failed) {
        if (config.avatarRequired) throw new Error(AVATAR_REQUIRED_MESSAGE);
        pending.avatarPlayer.destroy();
        patchAvatar({ element: null, unsupported: true });
      }
      const avatarPlayer =
        pending.avatarPlayer && !pending.avatarPlayer.failed ? pending.avatarPlayer : null;
      // Live-Reference AEC (preview): only an avatar session that chose it. The
      // relay checks the catalog again on every connection.
      const echoReference =
        avatarPlayer && avatarElement && listening === "reference" ? speechEchoReference() : null;
      const worklet = echoReference
        ? new AudioWorkletNode(ctx, STEREO_CAPTURE_PROCESSOR, {
            numberOfInputs: 2,
            numberOfOutputs: 1,
            outputChannelCount: [1],
            channelCount: 1,
            channelCountMode: "explicit",
            channelInterpretation: "speakers",
          })
        : new AudioWorkletNode(ctx, CAPTURE_PROCESSOR);
      // With the echo reference the avatar's voice plays through this context
      // instead of straight from its element: one bus feeds the speakers and the
      // worklet's reference input, so the reference is exactly what the page
      // plays, rendered in the same quantum as the microphone. The blob-backed
      // MediaSource is same-origin, so the element's audio is readable.
      let avatarAudio: MediaElementAudioSourceNode | null = null;
      let referenceBus: GainNode | null = null;
      if (echoReference && avatarElement) {
        try {
          avatarAudio = ctx.createMediaElementSource(avatarElement);
        } catch {
          throw new Error(ECHO_REFERENCE_UNAVAILABLE_MESSAGE);
        }
        referenceBus = ctx.createGain();
        avatarAudio.connect(referenceBus);
        referenceBus.connect(ctx.destination);
        referenceBus.connect(worklet, 0, 1);
      }
      const wsUrl = buildVoiceLiveWebSocketUrl(config.wsUrl, {
        providerId: providerIdRef.current,
        model: modelRef.current,
        region: regionRef.current,
        sessionId: boundSessionId,
        avatar: avatarPlayer && avatarSelection ? avatarSelection.id : null,
        echoReference: echoReference !== null,
        ...(boundSessionId ? {} : { agent, tools: toolsRef.current }),
      });
      const ws = new WebSocket(wsUrl, subprotocols);
      ws.binaryType = "arraybuffer";

      const session: LiveSession = {
        ws,
        ctx,
        stream,
        worklet,
        source,
        scheduled: new Set(),
        nextPlayTime: 0,
        opened: false,
        cleaned: false,
        errorReported: false,
        protocolError: null,
        onTrackEnded: null,
        onTrackMuted: null,
        suspendRecoveryTimer: null,
        avatarPlayer,
        avatarEndReason: null,
        typedReleaseTimer: null,
        micPauseTimer: null,
        transcriptionOption: null,
        echoReference,
        avatarAudio,
        referenceBus,
        micConnected: false,
        echoReferenceTimer: null,
      };
      sessionRef.current = session;
      pendingRef.current = null;

      // The mic track can die out from under an otherwise-healthy socket
      // (permission revoked mid-call, device unplugged, another app taking
      // exclusive access, lid close). Without this, the session silently
      // stops hearing the user forever with no error. finishSession() is a
      // hoisted function declaration defined below in this same scope, so
      // it's safe to reference here. Guarded with a typeof check because
      // some test doubles for MediaStreamTrack only implement stop().
      const handleTrackEnded = () => finishSession(MIC_TRACK_ENDED_MESSAGE, true);
      // A track can also go silent while staying readyState === "live" (so
      // "ended" never fires): the spec requires the browser to flip `muted`
      // true and fire "mute" whenever it "receives no data from the source"
      // (OS-level privacy toggle, another app grabbing exclusive access,
      // audio-routing hiccups). Left unhandled, this reproduces "voice no
      // longer hears them" with the socket otherwise looking perfectly
      // healthy. Treated as fatal (same as "ended") rather than a recoverable
      // wait-for-unmute, matching this app's "capture failures are explicit"
      // requirement.
      const handleTrackMuted = () => finishSession(MIC_TRACK_MUTED_MESSAGE, true);
      session.onTrackEnded = handleTrackEnded;
      session.onTrackMuted = handleTrackMuted;
      for (const track of stream.getTracks()) {
        if (typeof track.addEventListener === "function") {
          track.addEventListener("ended", handleTrackEnded);
          track.addEventListener("mute", handleTrackMuted);
        }
      }
      // The stream was captured well before this point -- ctx.resume(),
      // buildSubprotocols() (an auth round-trip), and addModule() were all
      // awaited above with no listeners attached yet. A track that already
      // ended somewhere in that gap (permission revoked, device unplugged)
      // won't refire "ended" for the listener just attached above -- that
      // only catches a *future* transition. Query the current readyState
      // directly so a track that died during the gap is still caught before
      // ever reaching "live".
      const endedTrack = stream.getTracks().find(
        (track) => track.readyState === "ended",
      );
      if (endedTrack) {
        handleTrackEnded();
        return;
      }
      // Same gap, different failure mode: a track can likewise already be
      // muted -- from the OS toggle, another app grabbing exclusive access,
      // or simply having muted itself during the startup await above -- in
      // which case no "mute" *transition* event ever fires for the listener
      // just attached (there's nothing to transition from, or the
      // transition already happened). Catch that immediately instead of
      // reaching "live" with a track that will never deliver audio for the
      // whole call.
      const alreadyMutedTrack = stream.getTracks().find((track) => track.muted);
      if (alreadyMutedTrack) {
        handleTrackMuted();
        return;
      }

      // See AUDIO_CONTEXT_SUSPENDED_MESSAGE: browsers can suspend an active
      // AudioContext (silently halting the capture worklet) purely from tab
      // backgrounding, independent of mic/track/socket health. finishSession()
      // is a hoisted function declaration, safe to reference here (see the
      // comment on handleTrackEnded above).
      const clearSuspendRecoveryTimer = () => {
        if (session.suspendRecoveryTimer !== null) {
          clearTimeout(session.suspendRecoveryTimer);
          session.suspendRecoveryTimer = null;
        }
      };
      const handleContextStateChange = () => {
        if (sessionRef.current !== session) return;
        if (ctx.state === "running") {
          clearSuspendRecoveryTimer();
          return;
        }
        // "closed" only happens via our own cleanupSession() calling
        // ctx.close(); that path already tears everything down, so this is a
        // no-op rather than a second, redundant finishSession(). Every other
        // state falls through to the same bounded recovery below --
        // including Safari/WebKit's non-standard "interrupted" (fired e.g.
        // on a phone call or Siri taking the mic), which TypeScript's
        // AudioContextState type doesn't even know about. Treating anything
        // other than "running"/"closed" as recoverable-or-fatal, rather than
        // matching only the literal "suspended" string, ensures the client
        // never keeps reporting a live/open session against a context that
        // silently stopped producing audio for any reason.
        if (ctx.state === "closed" || session.suspendRecoveryTimer !== null) {
          return;
        }
        void ctx.resume().catch(() => {});
        session.suspendRecoveryTimer = setTimeout(() => {
          session.suspendRecoveryTimer = null;
          if (sessionRef.current === session && ctx.state !== "running") {
            finishSession(AUDIO_CONTEXT_SUSPENDED_MESSAGE);
          }
        }, AUDIO_CONTEXT_RESUME_GRACE_MS);
      };
      ctx.onstatechange = handleContextStateChange;
      // ctx.resume() was already awaited above, but some browsers defer or
      // silently ignore resume() while the tab is hidden, or require a fresh
      // user gesture -- onstatechange only fires on a *future* transition,
      // so a context that is already stuck "suspended" right now (rather
      // than transitioning to it later) would otherwise never start the
      // recovery grace period. Evaluate the current state immediately
      // through the same handler a real transition would use.
      handleContextStateChange();

      let activeResponseId: string | null = null;
      let activeAssistantItemId: string | null = null;
      let activeAssistantContentIndex: number | null = null;
      let responseAudioStartTime: number | null = null;
      let responseAudioDurationMs = 0;
      let responsePlaybackGapMs = 0;
      let cancellationRequested = false;
      // The notice explains a reply that failed; a later completed reply clears it.
      let replyNoticeShown = false;
      let pcmGain: GainNode | null = null;
      const earlyPcm: string[] = [];
      let earlyChars = 0;
      let pcmReceived = false;
      let discardAvatarPcm = false;
      let pcmPauseUntil = 0;
      let reportPlayback = false;
      let reportCount = 0;
      let lastReport = "";

      const enqueuePlayback = (b64: string) => {
        const int16 = base64ToInt16(b64);
        if (int16.length === 0) return;
        const float = int16ToFloat32(int16);
        const buffer = ctx.createBuffer(1, float.length, PCM_SAMPLE_RATE);
        buffer.copyToChannel(float, 0);
        const starved =
          responseAudioStartTime !== null &&
          session.nextPlayTime > 0 &&
          session.nextPlayTime <= ctx.currentTime;
        const previousEnd = session.nextPlayTime;
        const startAt =
          session.nextPlayTime > ctx.currentTime
            ? session.nextPlayTime
            : ctx.currentTime +
              PLAYBACK_BUFFER_MS[settingsRef.current.playbackProfile] / 1000;
        if (pcmGain && (session.scheduled.size >= 250 || startAt + buffer.duration - ctx.currentTime > 10)) {
          finishSession("Avatar audio fell too far behind, so the session ended.");
          return;
        }
        const node = ctx.createBufferSource();
        node.buffer = buffer;
        node.connect(pcmGain ?? ctx.destination);
        if (starved) {
          responsePlaybackGapMs +=
            Math.max(0, startAt - previousEnd) * 1000;
          // The telemetry bridge intentionally emits one event of each shape per
          // page load. Presence diagnoses an underrun without turning audio chunk
          // timing into high-cardinality or flood-prone telemetry.
          reportClientEvent("voice_playback_rebuffer", {
            severity: "warning",
          });
        }
        if (responseAudioStartTime === null) responseAudioStartTime = startAt;
        responseAudioDurationMs += buffer.duration * 1000;
        node.start(startAt);
        session.nextPlayTime = startAt + buffer.duration;
        session.scheduled.add(node);
        node.onended = () => session.scheduled.delete(node);
      };

      const stopPlayback = () => {
        discardAvatarPcm = true;
        earlyPcm.length = earlyChars = 0;
        for (const node of session.scheduled) {
          try {
            node.stop();
          } catch {
            /* already stopped */
          }
        }
        session.scheduled.clear();
        session.nextPlayTime = 0;
      };

      // Returns whether the reply was interrupted (Speech can turn that off).
      const bargeIn = (): boolean => {
        if (
          providerIdRef.current === "speech_voice_live" &&
          !speechSettingsRef.current.interruptResponse
        ) {
          return false;
        }
        const playedMs =
          responseAudioStartTime === null
            ? 0
            : Math.max(
                0,
                Math.min(
                  responseAudioDurationMs,
                  Math.round(
                    ctx.currentTime * 1000 -
                      responseAudioStartTime * 1000 -
                      responsePlaybackGapMs,
                  ),
                ),
              );
        stopPlayback();
        if (activeResponseId && !cancellationRequested) {
          // Both Realtime server VAD and Speech Voice Live interrupt the active
          // response before emitting speech_started. Sending response.cancel
          // here races that server-owned cancellation and produces the fatal
          // response_cancel_not_active error observed in production.
          cancellationRequested = true;
          if (
            activeAssistantItemId &&
            activeAssistantContentIndex !== null &&
            !speechSettingsRef.current.autoTruncate &&
            playedMs > 0
          ) {
            ws.send(
              JSON.stringify({
                type: "conversation.item.truncate",
                item_id: activeAssistantItemId,
                content_index: activeAssistantContentIndex,
                audio_end_ms: Math.max(0, Math.min(Math.round(playedMs), responseAudioDurationMs)),
              }),
            );
          }
        }
        return true;
      };

      // --- the microphone while a photo avatar speaks (AvatarListeningMode) ---
      // Azure's server echo cancellation assumes reply audio plays as soon as it
      // arrives, but the avatar speaks from its video later than that, so on
      // speakers it can hear itself and barge in on its own reply. In "pause"
      // mode each microphone frame becomes silence of the same length while the
      // avatar is audibly speaking: the server's audio timeline stays continuous,
      // and nothing is dropped or replayed. The pause starts at
      // switch_to_speaking and ends once playback passes the speech the server
      // sent before switch_to_idle, plus an echo tail. Wall-clock bounds end it
      // even if the player stalls. Keep listening and the client echo reference
      // never pause: with the reference, Azure removes the avatar's voice itself.
      const pauseFor = avatarPlayer && listening === "pause" ? avatarPlayer : null;
      let micPause: "open" | "speaking" | "tail" = "open";
      let micPausedShown = false;
      // The server is streaming the avatar's speech (switch_to_speaking to switch_to_idle).
      let avatarSpeakingUpstream = false;
      let outputClearRequested = false;
      // Until when Interrupt's own response.cancel may still meet a finished reply.
      let ownCancelRaceUntil = Number.NEGATIVE_INFINITY;
      const showMicPaused = (paused: boolean) => {
        if (paused === micPausedShown) return;
        micPausedShown = paused;
        patchAvatar({ micPaused: paused });
      };
      const releaseMicPause = () => {
        micPause = "open";
        if (session.micPauseTimer !== null) {
          clearTimeout(session.micPauseTimer);
          session.micPauseTimer = null;
        }
        showMicPaused(false);
      };
      const boundMicPause = (ms: number) => {
        if (session.micPauseTimer !== null) clearTimeout(session.micPauseTimer);
        session.micPauseTimer = setTimeout(() => {
          session.micPauseTimer = null;
          if (!session.cleaned) releaseMicPause();
        }, ms);
      };
      // Whether the next microphone frame is silence. It runs for every frame
      // without rendering; only a change reaches the stage. A player failure
      // ends the session, which ends any pause with it.
      const micPausedNow = (): boolean => {
        if (pauseFor && pcmGain) {
          const paused = pcmGain.gain.value > 0 && ctx.state === "running" &&
            session.nextPlayTime > 0 && ctx.currentTime < pcmPauseUntil &&
            ctx.currentTime < session.nextPlayTime + AVATAR_ECHO_TAIL_SECONDS;
          showMicPaused(paused);
          return paused;
        }
        if (micPause === "open" || !pauseFor) return false;
        if (micPause === "tail") {
          const end = pauseFor.speechEnd;
          if (end !== null && pauseFor.currentTime >= end + AVATAR_ECHO_TAIL_SECONDS) {
            releaseMicPause();
            return false;
          }
        }
        // A paused element (blocked autoplay) can't echo, so the microphone stays open.
        const paused = pauseFor.audible;
        showMicPaused(paused);
        return paused;
      };
      // The stage's Interrupt. At most one upstream stop: response.cancel while
      // the reply is still generating (that also stops the avatar), otherwise
      // output_audio_buffer.clear while the server is still streaming the
      // avatar's speech, because response.done arrives before the avatar
      // finishes. Either way the buffered video is skipped and the microphone
      // reopens.
      const interrupt = () => {
        if (session.cleaned || !avatarPlayer) return;
        if (!cancellationRequested && ws.readyState === WebSocket.OPEN) {
          if (activeResponseId) {
            cancellationRequested = true;
            ownCancelRaceUntil = Date.now() + OWN_CANCEL_RACE_WINDOW_MS;
            ws.send(JSON.stringify({ type: "response.cancel" }));
          } else if (avatarSpeakingUpstream && !outputClearRequested) {
            outputClearRequested = true;
            ws.send(JSON.stringify({ type: "output_audio_buffer.clear" }));
          }
        }
        stopPlayback();
        avatarPlayer.jumpToLiveEdge();
        releaseMicPause();
        if (mountedRef.current) setSpeaking(false);
        patchAvatar({ speaking: false });
      };
      avatarEvents.interrupt = interrupt;
      avatarEvents.onFailure = () => finishSession(config.avatarRequired ? AVATAR_REQUIRED_MESSAGE : AVATAR_VIDEO_FAILED_MESSAGE);

      // Keep PCM only until MediaSource accepts the init. An AAC stream owns
      // sound even when silent, muted or blocked. Never switch on a timeout.
      const playAvatarPcm = (delta: string) => {
        if (session.cleaned) return;
        try {
          if (!session.nextPlayTime || ctx.currentTime >= session.nextPlayTime + AVATAR_ECHO_TAIL_SECONDS) {
            pcmPauseUntil = ctx.currentTime + AVATAR_SPEAKING_PAUSE_MAX_MS / 1000;
          }
          enqueuePlayback(delta);
        } catch {
          finishSession("The avatar audio couldn't play, so the session ended.");
        }
      };
      const syncSound = () => {
        if (!avatarPlayer || !avatarElement || session.cleaned) return;
        const track = avatarPlayer.hasAudioTrack;
        const blocked = avatarPlayer.blocked;
        const { muted, volume, paused } = avatarElement;
        if (track === false && earlyPcm.length && !pcmGain) {
          try {
            pcmGain = ctx.createGain();
            pcmGain.connect(referenceBus ?? ctx.destination);
          } catch {
            finishSession("The avatar audio couldn't connect, so the session ended.");
            return;
          }
        }
        if (pcmGain) pcmGain.gain.value = muted || blocked || paused ? 0 : volume;
        if (track !== null && earlyPcm.length) {
          if (pcmGain) earlyPcm.forEach(playAvatarPcm);
          earlyPcm.length = earlyChars = 0;
          if (session.cleaned) return;
        }
        const playing = pcmGain
          ? pcmGain.gain.value > 0 && ctx.state === "running" && session.nextPlayTime > ctx.currentTime
          : avatarPlayer.audible;
        patchAvatar({ playbackBlocked: blocked || (avatarSpeakingUpstream && !playing) });
        if (!reportPlayback || reportCount >= 12 || ws.readyState !== WebSocket.OPEN) return;
        const report = JSON.stringify({
          type: "ai4ia.avatar.playback",
          path: track === null ? "pending" : track ? "aac" : pcmGain ? "pcm" : "video_only",
          muted, zeroVolume: volume === 0, blocked,
          decoded: pcmGain ? session.nextPlayTime > 0 : avatarPlayer.audioDecoded,
          playing: playing && avatarSpeakingUpstream, speaking: avatarSpeakingUpstream, pcmReceived,
        });
        if (lastReport === report || ws.bufferedAmount > 0) return;
        lastReport = report;
        reportCount++;
        ws.send(report);
      };
      if (avatarPlayer && avatarElement) {
        avatarEvents.syncSound = syncSound;
        const events = ["volumechange", "playing", "pause", "waiting", "timeupdate"];
        for (const event of events) avatarElement.addEventListener(event, syncSound);
        session.releaseAvatarSound = () => {
          for (const event of events) avatarElement.removeEventListener(event, syncSound);
          earlyPcm.length = 0;
          pcmGain?.disconnect();
        };
      }

      // --- live timeline state (per session; closed over by the event handler) ---
      // The id of the user turn awaiting its transcription, and of the assistant
      // turn currently open (it spans one exchange: it accumulates the spoken
      // reply + any tool label until the user speaks again, so each exchange is a
      // single user bubble + single assistant bubble even when a tool call splits
      // the model's output into two upstream responses).
      let userTurnId: string | null = null;
      let assistantTurnId: string | null = null;
      let turnSeq = 0;
      const nextTurnId = () => `lt${++turnSeq}`;

      const pushTurn = (turn: LiveTurn) => {
        if (mountedRef.current) setTurns((prev) => [...prev, turn]);
      };
      const patchTurn = (id: string, patch: (t: LiveTurn) => LiveTurn) => {
        if (mountedRef.current) {
          setTurns((prev) => prev.map((t) => (t.id === id ? patch(t) : t)));
        }
      };
      const dropTurn = (id: string) => {
        if (mountedRef.current) setTurns((prev) => prev.filter((t) => t.id !== id));
      };
      // Get (or lazily open) the assistant turn for the current exchange.
      const ensureAssistantTurn = (): string => {
        if (assistantTurnId) return assistantTurnId;
        const id = nextTurnId();
        assistantTurnId = id;
        pushTurn({
          id,
          role: "assistant",
          text: "",
          streaming: true,
          pending: false,
          createdAt: new Date().toISOString(),
          tool: "",
        });
        return id;
      };

      // --- typed input into this live session ---
      // A typed line is a user input_text item plus a configuration-free
      // response.create: the same frames the relay already governs for the
      // seeded chat history, so it carries no new authority. Upstream refuses a
      // second response.create while one is active (and that refusal ends the
      // session), so lines wait while a reply is in progress, while the user is
      // mid-utterance, and between the end of their speech and the server's own
      // reply to it; they are sent together once the reply finishes.
      let typedQueue: string[] = [];
      let serverReplyPending = false;
      const releaseTyped = () => {
        if (session.typedReleaseTimer !== null) {
          clearTimeout(session.typedReleaseTimer);
          session.typedReleaseTimer = null;
        }
      };
      const flushTyped = () => {
        if (
          typedQueue.length === 0 ||
          session.cleaned ||
          ws.readyState !== WebSocket.OPEN ||
          activeResponseId !== null ||
          serverReplyPending ||
          userTurnId !== null
        ) {
          return;
        }
        const lines = typedQueue;
        typedQueue = [];
        // The reply to these lines opens its own assistant turn after them.
        if (assistantTurnId) {
          const id = assistantTurnId;
          patchTurn(id, (t) => ({ ...t, streaming: false }));
          assistantTurnId = null;
        }
        for (const line of lines) {
          ws.send(
            JSON.stringify({
              type: "conversation.item.create",
              item: {
                type: "message",
                role: "user",
                content: [{ type: "input_text", text: line }],
              },
            }),
          );
        }
        ws.send(JSON.stringify({ type: "response.create" }));
        serverReplyPending = true;
      };
      session.sendText = (text: string): boolean => {
        const line = text.trim();
        if (!line || session.cleaned || !session.opened || ws.readyState !== WebSocket.OPEN) {
          return false;
        }
        pushTurn({
          id: nextTurnId(),
          role: "user",
          text: line,
          streaming: false,
          pending: false,
          createdAt: new Date().toISOString(),
          tool: "",
        });
        typedQueue.push(line);
        flushTyped();
        return true;
      };

      const handleServerEvent = (ev: MessageEvent) => {
        if (session.cleaned || typeof ev.data !== "string") return;
        let msg: {
          type?: unknown;
          delta?: unknown;
          response_id?: unknown;
          id?: unknown;
          response?: { id?: unknown; status?: unknown; status_details?: unknown };
          item_id?: unknown;
          item?: { id?: unknown };
          content_index?: unknown;
          content?: { index?: unknown };
          name?: unknown;
          transcript?: unknown;
          error?: unknown;
          max_session_seconds?: unknown;
          playback_diagnostics?: unknown;
          seconds_remaining?: unknown;
          reason?: unknown;
        } | null = null;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (!msg) return;
        const type = typeof msg.type === "string" ? msg.type : "";
        const avatarPlayerForSession = session.avatarPlayer;
        if (avatarPlayerForSession && type && type !== "response.video.delta") {
          // Any other server event is conversation the relay's idle timer also sees.
          if (type !== "ai4ia.avatar.idle_warning") patchAvatar({ idleEndsAt: null });
        }
        switch (type) {
          case "response.video.delta": {
            if (avatarPlayerForSession && typeof msg.delta === "string") {
              avatarPlayerForSession.push(msg.delta);
            }
            break;
          }
          case "session.avatar.switch_to_speaking": {
            if (!avatarPlayerForSession) break;
            avatarSpeakingUpstream = true;
            syncSound();
            outputClearRequested = false;
            if (mountedRef.current) {
              setSpeaking(true);
              patchAvatar({ speaking: true });
            }
            if (pauseFor) {
              micPause = "speaking";
              boundMicPause(AVATAR_SPEAKING_PAUSE_MAX_MS);
              micPausedNow();
            }
            break;
          }
          case "session.avatar.switch_to_idle": {
            if (!avatarPlayerForSession) break;
            avatarSpeakingUpstream = false;
            syncSound();
            if (mountedRef.current) {
              setSpeaking(false);
              patchAvatar({ speaking: false });
            }
            if (micPause === "speaking") {
              // The video still holds the end of the speech: stay paused until it plays.
              micPause = "tail";
              avatarPlayerForSession.markSpeechEnd();
              boundMicPause(avatarPauseTailBoundMs(avatarLiveEdgeSeconds));
              micPausedNow();
            }
            break;
          }
          case "ai4ia.avatar.session": {
            reportPlayback = msg.playback_diagnostics === true;
            syncSound();
            const max =
              typeof msg.max_session_seconds === "number" &&
              Number.isFinite(msg.max_session_seconds) &&
              msg.max_session_seconds > 0
                ? msg.max_session_seconds
                : null;
            patchAvatar({ sessionEndsAt: max === null ? null : Date.now() + max * 1000 });
            break;
          }
          case "ai4ia.avatar.idle_warning": {
            const seconds =
              typeof msg.seconds_remaining === "number" &&
              Number.isFinite(msg.seconds_remaining)
                ? Math.max(0, msg.seconds_remaining)
                : null;
            patchAvatar({ idleEndsAt: seconds === null ? null : Date.now() + seconds * 1000 });
            break;
          }
          case "ai4ia.avatar.session_ended": {
            session.avatarEndReason = typeof msg.reason === "string" ? msg.reason : null;
            if (avatarPlayerForSession) {
              stopPlayback();
              releaseMicPause();
            }
            break;
          }
          case "session.updated": {
            // Live-Reference AEC: Azure has the stereo layout, so the microphone starts.
            if (session.echoReference && !session.micConnected) {
              if (session.echoReferenceTimer !== null) {
                clearTimeout(session.echoReferenceTimer);
                session.echoReferenceTimer = null;
              }
              source.connect(worklet, 0, 0);
              session.micConnected = true;
            }
            break;
          }
          case "response.audio.delta": {
            if (cancellationRequested) break;
            const delta = typeof msg.delta === "string" ? msg.delta : "";
            if (avatarPlayerForSession) {
              if (!delta || discardAvatarPcm || session.avatarEndReason !== null) break;
              const first = !pcmReceived;
              pcmReceived = true;
              if (pcmGain) {
                playAvatarPcm(delta);
              } else if (avatarPlayerForSession.hasAudioTrack !== true) {
                if (earlyPcm.length >= 128 || earlyChars + delta.length > 128 * 1024) {
                  finishSession("Avatar audio arrived without a usable video stream, so the session ended.");
                  break;
                }
                earlyPcm.push(delta);
                earlyChars += delta.length;
                syncSound();
              } else if (first) syncSound();
              break;
            }
            if (delta) {
              const responseId =
                typeof msg.response_id === "string"
                  ? msg.response_id
                  : typeof msg.response?.id === "string"
                    ? msg.response.id
                    : activeResponseId;
              if (responseId) activeResponseId = responseId;
              const itemId =
                typeof msg.item_id === "string"
                  ? msg.item_id
                  : typeof msg.item?.id === "string"
                    ? msg.item.id
                    : null;
              if (itemId) activeAssistantItemId = itemId;
              const contentIndex =
                typeof msg.content_index === "number"
                  ? msg.content_index
                  : typeof msg.content?.index === "number"
                    ? msg.content.index
                    : null;
              if (contentIndex !== null) activeAssistantContentIndex = contentIndex;
              enqueuePlayback(delta);
              if (mountedRef.current) setSpeaking(true);
            }
            break;
          }
          case "response.audio_transcript.delta": {
            if (cancellationRequested) break;
            const delta = typeof msg.delta === "string" ? msg.delta : "";
            if (delta && mountedRef.current) {
              setAssistantTranscript((p) => p + delta);
              const id = ensureAssistantTurn();
              patchTurn(id, (t) => ({ ...t, text: t.text + delta, streaming: true }));
            }
            const itemId =
              typeof msg.item_id === "string"
                ? msg.item_id
                : typeof msg.item?.id === "string"
                  ? msg.item.id
                  : null;
            if (itemId) activeAssistantItemId = itemId;
            const contentIndex =
              typeof msg.content_index === "number"
                ? msg.content_index
                : typeof msg.content?.index === "number"
                  ? msg.content.index
                  : null;
            if (contentIndex !== null) activeAssistantContentIndex = contentIndex;
            break;
          }
          case "response.function_call_arguments.done": {
            // The relay executes governed tools server-side; show a brief hint so
            // the user understands why the assistant paused / what grounded its
            // answer. The spoken reply still arrives as normal audio deltas.
            const name = typeof msg.name === "string" ? msg.name : "";
            if (name && mountedRef.current) {
              const label = friendlyToolName(name);
              setToolActivity(label);
              const id = ensureAssistantTurn();
              patchTurn(id, (t) => ({ ...t, tool: label }));
            }
            break;
          }
          case "conversation.item.input_audio_transcription.completed": {
            const t = typeof msg.transcript === "string" ? msg.transcript : "";
            const trimmed = t.trim();
            if (mountedRef.current) {
              // A later transcript supersedes an earlier failure notice.
              if (trimmed) {
                setNotice(null);
                replyNoticeShown = false;
                setUserTranscript((p) => (p ? `${p} ` : "") + trimmed);
              }
              // Resolve the pending user bubble created on speech start, or push a
              // completed one if none is open. Empty transcripts drop the bubble.
              if (userTurnId) {
                const id = userTurnId;
                if (trimmed) patchTurn(id, (u) => ({ ...u, text: trimmed, pending: false }));
                else dropTurn(id);
              } else if (trimmed) {
                pushTurn({
                  id: nextTurnId(),
                  role: "user",
                  text: trimmed,
                  streaming: false,
                  pending: false,
                  createdAt: new Date().toISOString(),
                  tool: "",
                });
              }
            }
            userTurnId = null;
            flushTyped();
            break;
          }
          case "conversation.item.input_audio_transcription.failed": {
            // This turn has no transcript. Close its pending bubble rather than
            // leave it (and any queued typed lines) waiting, and say so. The
            // session stays up: a native-audio model may still answer, and no
            // other transcription model is tried in its place.
            const failure = transcriptionFailureNotice(msg.error, session.transcriptionOption);
            if (mountedRef.current) {
              if (userTurnId) dropTurn(userTurnId);
              setNotice(failure);
              replyNoticeShown = false;
            }
            userTurnId = null;
            flushTyped();
            break;
          }
          case "response.created": {
            cancellationRequested = false;
            discardAvatarPcm = false;
            serverReplyPending = false;
            releaseTyped();
            responseAudioStartTime = null;
            responseAudioDurationMs = 0;
            responsePlaybackGapMs = 0;
            activeAssistantItemId = null;
            activeAssistantContentIndex = null;
            const responseId =
              typeof msg.response_id === "string"
                ? msg.response_id
                : typeof msg.response?.id === "string"
                  ? msg.response.id
                  : typeof msg.id === "string"
                    ? msg.id
                    : null;
            if (responseId) activeResponseId = responseId;
            if (mountedRef.current) setAssistantTranscript("");
            break;
          }
          case "response.done": {
            if (avatarPlayerForSession && msg.response?.status && msg.response.status !== "completed") {
              stopPlayback();
              releaseMicPause();
            }
            // The model finished this response. Mark the open assistant turn idle
            // and stop the speaking indicator; the turn stays open (a tool call can
            // chain a second response into the same bubble) until the user speaks.
            // An avatar is still speaking its buffered video here; its own
            // switch_to_idle event ends the indicator instead.
            // A reply Azure refused or cut short gets a notice; the session stays
            // open, and nothing is retried, replayed or re-requested for it.
            const replyNotice = responseDoneNotice(msg.response);
            if (mountedRef.current) {
              if (!avatarPlayerForSession) setSpeaking(false);
              if (assistantTurnId) patchTurn(assistantTurnId, (t) => ({ ...t, streaming: false }));
              if (replyNotice) {
                setNotice(replyNotice);
                replyNoticeShown = true;
              } else if (replyNoticeShown && msg.response?.status === "completed") {
                setNotice(null);
                replyNoticeShown = false;
              }
            }
            activeResponseId = null;
            activeAssistantItemId = null;
            activeAssistantContentIndex = null;
            responseAudioStartTime = null;
            responseAudioDurationMs = 0;
            responsePlaybackGapMs = 0;
            cancellationRequested = false;
            // Lines typed during the reply go out now, as one new exchange.
            flushTyped();
            break;
          }
          case "input_audio_buffer.speech_started": {
            // Skip whatever speech the avatar had buffered, but only when the
            // reply is actually interrupted; otherwise the avatar keeps talking.
            // Skipped speech can't echo, so a microphone pause ends with it.
            if (bargeIn() && avatarPlayerForSession) {
              avatarPlayerForSession.jumpToLiveEdge();
              releaseMicPause();
            }
            // A new user turn supersedes the last tool hint, closes the assistant
            // turn, and stops playback/indicators.
            if (mountedRef.current) {
              setToolActivity("");
              setListening(true);
              setSpeaking(false);
              if (assistantTurnId) {
                patchTurn(assistantTurnId, (t) => ({ ...t, streaming: false }));
              }
            }
            assistantTurnId = null;
            userTurnId = nextTurnId();
            pushTurn({
              id: userTurnId,
              role: "user",
              text: "",
              streaming: false,
              pending: true,
              createdAt: new Date().toISOString(),
              tool: "",
            });
            break;
          }
          case "input_audio_buffer.speech_stopped": {
            if (mountedRef.current) setListening(false);
            // Server VAD answers the speech itself; hold typed lines until that
            // reply starts, with a bounded release in case it never does.
            serverReplyPending = true;
            releaseTyped();
            session.typedReleaseTimer = setTimeout(() => {
              session.typedReleaseTimer = null;
              serverReplyPending = false;
              flushTyped();
            }, TYPED_RELEASE_MS);
            break;
          }
          case "error": {
            const protocolError = parseVoiceProtocolError(msg.error);
            // Interrupt's own response.cancel can reach Azure just after the reply
            // finished. That one refusal ends nothing, so the session stays up;
            // the same error without a recent cancel of ours, and every other
            // error, still ends the session.
            if (
              protocolError.code === CANCEL_NOT_ACTIVE_CODE &&
              Date.now() <= ownCancelRaceUntil
            ) {
              ownCancelRaceUntil = Number.NEGATIVE_INFINITY;
              break;
            }
            if (!session.protocolError) {
              session.protocolError = protocolError;
            }
            finishSession(
              avatarErrorMessage(msg.error) ??
                formatVoiceProtocolError(session.protocolError) +
                  echoReferenceHint(session, protocolError.code),
            );
            break;
          }
          default:
            break;
        }
      };

      // Stereo audio doubles the bytes per second, so the bound scales with it.
      const microphoneBufferLimit = microphoneBufferLimitBytes(
        echoReference ? echoReference.channels : 1,
      );
      worklet.port.onmessage = (ev: MessageEvent) => {
        if (ws.readyState !== WebSocket.OPEN) return;
        let pcm: Int16Array;
        if (session.echoReference) {
          // Already interleaved PCM16 by the worklet: microphone, then reference.
          pcm = ev.data as Int16Array;
        } else {
          const samples = ev.data as Float32Array;
          // While the avatar is audibly speaking in "pause" mode, the frame keeps
          // its length but carries silence.
          pcm = micPausedNow() ? new Int16Array(samples.length) : floatTo16BitPCM(samples);
        }
        const frame = JSON.stringify({
          type: "input_audio_buffer.append",
          audio: int16ToBase64(pcm),
        });
        if (ws.bufferedAmount + frame.length > microphoneBufferLimit) {
          finishSession(
            "The connection can't keep up with microphone audio. Your microphone was stopped; start a new session to try again.",
            true,
          );
          return;
        }
        ws.send(frame);
      };

      ws.onopen = () => {
        if (sessionRef.current !== session || session.cleaned) return;
        session.opened = true;
        // Read from the same refs as the setup frame below, so a failure notice
        // names the transcription model this session actually asked for.
        session.transcriptionOption =
          providerIdRef.current === "speech_voice_live"
            ? resolveSpeechTranscriptionOption(
                resolveSpeechManagedModel(modelRef.current),
                speechSettingsRef.current.transcriptionModel,
              ) ?? null
            : null;
        for (const frame of
          buildInitialVoiceFrames({
            providerId: providerIdRef.current,
            model: modelRef.current,
            voice: voiceRef.current,
            history: historyRef.current,
            settings: settingsRef.current,
            speechSettings: speechSettingsRef.current,
            echoReference: session.echoReference,
          })) {
          ws.send(frame);
        }
        // Connect the capture graph. The worklet emits silence to the
        // destination (it only forwards mic frames via its port), so wiring it to
        // the destination keeps it in the active render graph without echo.
        if (!session.echoReference) {
          source.connect(worklet);
          session.micConnected = true;
        }
        worklet.connect(ctx.destination);
        if (session.echoReference) {
          // Like Microsoft's Live-Reference AEC sample, stereo audio waits for
          // Azure to confirm the session: a refused configuration would read it
          // as mono. Bounded, so a missing confirmation ends the session.
          session.echoReferenceTimer = setTimeout(() => {
            session.echoReferenceTimer = null;
            finishSession(ECHO_REFERENCE_UNCONFIRMED_MESSAGE);
          }, ECHO_REFERENCE_CONFIRM_TIMEOUT_MS);
        }
        if (mountedRef.current) setStatus("live");
      };
      ws.onmessage = handleServerEvent;
      // A handshake the browser can't complete (e.g. the gateway or upstream
      // realtime service rejects the upgrade with a 503) surfaces only as a
      // bare error/close — the HTTP status is not readable from WebSocket. Both
      // onerror and onclose can fire for the same failure (and both fire for a
      // clean, user-initiated stop() too), so this is guarded on
      // ``sessionRef.current === session``: stop()'s teardown() nulls that ref
      // synchronously before closing the socket, so a later, expected onclose
      // is a no-op here, while an unhandled failure (whichever of
      // onerror/onclose fires first) tears down and reports exactly once. The
      // message depends on whether the session ever reached "live"
      // (session.opened).
      function finishSession(message: string, reportMicrophoneError = false) {
        if (sessionRef.current !== session) return;
        if (!session.errorReported) {
          session.errorReported = true;
          if (reportMicrophoneError) reportClientEvent("microphone_error");
          onErrorRef.current(message);
        }
        cleanupSession(session);
        if (mountedRef.current) {
          setListening(false);
          setSpeaking(false);
          setStatus("idle");
        }
      }
      // The message for a socket error or close, with the echo-reference hint
      // when that preview is what failed.
      const endedMessage = (event?: Pick<CloseEvent, "code" | "reason">): string =>
        avatarEndMessage(session.avatarEndReason) ??
        (session.protocolError
          ? formatVoiceProtocolError(session.protocolError)
          : formatVoiceCloseError(session.opened, event)) +
          echoReferenceHint(session, session.protocolError?.code ?? null);
      ws.onerror = () => finishSession(endedMessage());
      ws.onclose = (event) => finishSession(endedMessage(event));
    } catch (e) {
      const cancelled =
        attempt !== attemptRef.current ||
        (e instanceof DOMException && e.name === "AbortError");
      if (cancelled) {
        // A later retry may already own the shared refs. Only clean resources that
        // still belong to this cancelled attempt; never tear down the newer start.
        if (pendingRef.current === pending) {
          cleanupPending(pending);
        }
      } else {
        onErrorRef.current((e as Error).message || "Couldn't start live voice.");
        // Invalidate this attempt before releasing known resources. If the mic
        // permission promise resolves later, its continuation sees the mismatch
        // and stops the newly returned track instead of retaining it.
        if (attempt === attemptRef.current) {
          attemptRef.current += 1;
          startingRef.current = false;
        }
        teardown();
        if (mountedRef.current) setStatus("idle");
      }
    } finally {
      if (attempt === attemptRef.current) startingRef.current = false;
    }
  }, [agent, cleanupPending, cleanupSession, config, teardown]);

  const stop = useCallback(() => {
    attemptRef.current += 1;
    startingRef.current = false;
    setStatus("closing");
    teardown();
    if (mountedRef.current) {
      setListening(false);
      setSpeaking(false);
      setStatus("idle");
    }
  }, [teardown]);

  const toggle = useCallback(() => {
    if (sessionRef.current || status !== "idle") stop();
    else void start();
  }, [status, start, stop]);

  const sendText = useCallback(
    (text: string) => sessionRef.current?.sendText?.(text) ?? false,
    [],
  );

  return {
    status,
    active: status === "live" || status === "connecting",
    supported,
    userTranscript,
    assistantTranscript,
    toolActivity,
    turns,
    listening,
    speaking,
    avatar: avatarView,
    notice,
    start,
    toggle,
    stop,
    sendText,
  };
}
