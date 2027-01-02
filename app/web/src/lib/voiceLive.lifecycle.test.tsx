// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import protocolFixtures from "../../test-fixtures/realtime_protocol.json";

import {
  avatarPauseTailBoundMs,
  AVATAR_ECHO_TAIL_SECONDS,
  AVATAR_SPEAKING_PAUSE_MAX_MS,
  base64ToInt16,
  ECHO_REFERENCE_CONFIRM_TIMEOUT_MS,
  int16ToBase64,
  microphoneConstraints,
  MAX_MICROPHONE_BUFFERED_BYTES,
  OWN_CANCEL_RACE_WINDOW_MS,
  PLAYBACK_BUFFER_MS,
  supportsVoiceLive,
  TYPED_RELEASE_MS,
  useVoiceLive,
} from "./voiceLive";
import {
  DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
  DEFAULT_VOICE_SETTINGS,
  type LiveAvatarSelection,
} from "./voiceLive";
import { AVATAR_FALLBACK_MIME, AvatarVideoPlayer } from "./avatarVideo";
import { initSegment, mediaFragment, toBase64 } from "../../test-fixtures/avatarFmp4";

const auth = vi.hoisted(() => ({
  getToken: vi.fn<() => Promise<string | null>>(),
}));
const telemetry = vi.hoisted(() => ({
  reportClientEvent: vi.fn(),
}));

vi.mock("./auth", () => ({
  isEntraEnabled: () => true,
  getApiAccessToken: () => auth.getToken(),
}));
vi.mock("./clientTelemetry", () => telemetry);

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];

  currentTime = 0;
  destination = {};
  audioWorklet = { addModule: vi.fn(async () => {}) };
  // Real AudioContexts start "suspended" until a user-gesture-driven
  // resume(); voiceLive.ts's start() awaits that resume before proceeding,
  // so by the time any of this file's tests reach a running session the
  // context is already "running" -- matching every existing test's implicit
  // assumption. onstatechange models the real "statechange" event so tests
  // can drive AudioContext suspension (e.g. tab backgrounding) explicitly.
  // "interrupted" is Safari/WebKit's non-standard state (e.g. a phone call or
  // Siri taking the mic) that TypeScript's built-in AudioContextState type
  // doesn't know about -- included here so tests can drive it explicitly too.
  state: "running" | "suspended" | "interrupted" | "closed" = "running";
  onstatechange: (() => void) | null = null;
  resume = vi.fn(async () => {
    this.state = "running";
    this.onstatechange?.();
  });
  close = vi.fn(async () => {});
  createMediaStreamSource = vi.fn(() => ({
    connect: vi.fn(),
    disconnect: vi.fn(),
  }));
  // The avatar's audio route for the client echo reference.
  mediaElementSources: { element: unknown; connect: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }[] = [];
  gains: { connect: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }[] = [];
  createMediaElementSource = vi.fn((element: unknown) => {
    const node = { element, connect: vi.fn(), disconnect: vi.fn() };
    this.mediaElementSources.push(node);
    return node;
  });
  createGain = vi.fn(() => {
    const node = { connect: vi.fn(), disconnect: vi.fn(), gain: { value: 1 } };
    this.gains.push(node);
    return node;
  });
  bufferSources: FakeAudioBufferSource[] = [];
  createBuffer = vi.fn(() => ({
    duration: 0.1,
    copyToChannel: vi.fn(),
  }));
  createBufferSource = vi.fn(() => {
    const source = new FakeAudioBufferSource();
    this.bufferSources.push(source);
    return source;
  });

  constructor() {
    FakeAudioContext.instances.push(this);
    FakeAudioContext.configure?.(this);
  }

  // Lets a test adjust a context the hook creates, before the hook uses it.
  static configure: ((context: FakeAudioContext) => void) | null = null;
}

class FakeAudioBufferSource {
  buffer: unknown = null;
  onended: (() => void) | null = null;
  connect = vi.fn();
  start = vi.fn();
  stop = vi.fn();
}

class FakeAudioWorkletNode {
  static instances: FakeAudioWorkletNode[] = [];
  port = { onmessage: null as ((event: MessageEvent) => void) | null };
  connect = vi.fn();
  disconnect = vi.fn();

  constructor(
    public readonly context?: unknown,
    public readonly name?: string,
    public readonly options?: Record<string, unknown>,
  ) {
    FakeAudioWorkletNode.instances.push(this);
  }
}

// A minimal MediaStreamTrack double with real (not stubbed) addEventListener/
// removeEventListener semantics, so tests can prove the "ended"/"mute"
// listeners voiceLive.ts attaches in start() are both invoked and later
// detached — jsdom does not implement MediaStreamTrack at all, and the plain
// `{ stop }` objects used elsewhere in this file intentionally have no event
// target behavior (some browsers' tracks don't extend EventTarget either).
class FakeMediaStreamTrack {
  stop = vi.fn();
  muted = false;
  readyState: "live" | "ended" = "live";
  private listeners = new Map<string, Set<() => void>>();

  addEventListener(type: string, listener: () => void) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }

  removeEventListener(type: string, listener: () => void) {
    this.listeners.get(type)?.delete(listener);
  }

  listenerCount(type: string): number {
    return this.listeners.get(type)?.size ?? 0;
  }

  dispatchEnded() {
    this.readyState = "ended";
    for (const listener of [...(this.listeners.get("ended") ?? [])]) listener();
  }

  dispatchMute() {
    this.muted = true;
    for (const listener of [...(this.listeners.get("mute") ?? [])]) listener();
  }
}

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  bufferedAmount = 0;
  binaryType = "";
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((event?: Pick<CloseEvent, "code" | "reason">) => void) | null = null;
  send = vi.fn();
  close = vi.fn(() => {
    this.readyState = FakeWebSocket.CLOSED;
  });

  constructor(
    public readonly url: string,
    public readonly protocols: string[],
  ) {
    FakeWebSocket.instances.push(this);
  }
}

const CONFIG = {
  enabled: true,
  wsUrl: "wss://api.example.test/api/voice/live",
  devUser: "dev",
  toolsAvailable: false,
};

beforeEach(() => {
  FakeAudioContext.instances = [];
  FakeAudioContext.configure = null;
  FakeAudioWorkletNode.instances = [];
  FakeWebSocket.instances = [];
  Object.defineProperty(window, "AudioContext", {
    configurable: true,
    value: FakeAudioContext,
  });
  Object.defineProperty(window, "AudioWorkletNode", {
    configurable: true,
    value: FakeAudioWorkletNode,
  });
  Object.defineProperty(window, "WebSocket", {
    configurable: true,
    value: FakeWebSocket,
  });
  Object.defineProperty(globalThis, "AudioWorkletNode", {
    configurable: true,
    value: FakeAudioWorkletNode,
  });
  Object.defineProperty(globalThis, "WebSocket", {
    configurable: true,
    value: FakeWebSocket,
  });
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn(() => "blob:worklet"),
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("useVoiceLive lifecycle", () => {
  it("plays every phased output item and retains tool events in one RT2 response", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "gpt-realtime-2", "eastus2", "alloy", vi.fn()),
    );
    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const context = FakeAudioContext.instances[0];
    const emit = (name: string) => {
      const fixture = protocolFixtures.server.find((item) => item.name === name);
      if (!fixture) throw new Error(`Missing protocol fixture: ${name}`);
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(fixture.application) }));
    };
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      socket.onmessage?.(new MessageEvent("message", {
        data: JSON.stringify({ type: "response.created", response: { id: "resp_1" } }),
      }));
      emit("audio-delta");
      emit("transcript-delta");
      emit("output-item");
      emit("function-call-done");
      emit("second-item-audio-delta");
      emit("second-item-transcript-delta");
    });
    expect(context.createBuffer).toHaveBeenCalledTimes(2);
    expect(context.bufferSources.every((source) => source.start.mock.calls.length === 1)).toBe(true);
    expect(result.current.assistantTranscript).toBe("HelloReady");
    const turn = result.current.turns.find((item) => item.role === "assistant");
    expect(turn?.text).toBe("HelloReady");
    expect(turn?.tool).toMatch(/calculat/i);
    expect(result.current.speaking).toBe(true);
    act(() => emit("response-done"));
    expect(result.current.speaking).toBe(false);
    expect(result.current.turns.find((item) => item.role === "assistant")?.streaming).toBe(false);
    expect(context.createBuffer).toHaveBeenCalledTimes(2);
  });

  it("plays normalized GA audio, preserves transcripts, and suppresses barged-in output", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "gpt-realtime", "eastus2", "alloy", vi.fn()),
    );
    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const context = FakeAudioContext.instances[0];
    const emit = (event: object) =>
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
    const fixture = (name: string) => {
      const found = protocolFixtures.server.find((item) => item.name === name);
      if (!found) throw new Error(`Missing protocol fixture: ${name}`);
      return found.application;
    };
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      emit({ type: "response.created", response: { id: "resp_1" } });
      emit(fixture("audio-delta"));
      emit(fixture("transcript-delta"));
    });
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
    expect(result.current.assistantTranscript).toBe("Hello");
    expect(result.current.turns.find((turn) => turn.role === "assistant")?.text).toBe("Hello");

    act(() => {
      context.currentTime = PLAYBACK_BUFFER_MS.balanced / 1000 + 0.05;
      emit({ type: "input_audio_buffer.speech_started", item_id: "user_1" });
      emit(fixture("audio-delta"));
      emit(fixture("transcript-delta"));
      emit({ type: "conversation.item.input_audio_transcription.completed", item_id: "user_1", transcript: "Hi" });
    });
    expect(context.bufferSources[0].stop).toHaveBeenCalledTimes(1);
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
    expect(result.current.assistantTranscript).toBe("Hello");
    expect(result.current.turns.find((turn) => turn.role === "user")?.text).toBe("Hi");
    const sent = socket.send.mock.calls.map(([frame]) => JSON.parse(frame));
    expect(sent).toContainEqual({
      type: "conversation.item.truncate", item_id: "item_1", content_index: 0, audio_end_ms: 50,
    });
    expect(sent.some((event) => event.type === "response.cancel")).toBe(false);
    act(() => emit(fixture("response-done")));
    expect(result.current.speaking).toBe(false);
    expect(result.current.turns.find((turn) => turn.role === "assistant")?.streaming).toBe(false);
  });

  it("does not request auth, microphone access, or an Azure OpenAI socket while disabled", () => {
    const getUserMedia = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(
        { ...CONFIG, enabled: false },
        "azure_openai",
        "gpt-realtime",
        "eastus2",
        "alloy",
        onError,
      ),
    );

    act(() => {
      result.current.start();
    });

    expect(onError).toHaveBeenCalledWith("Live voice isn't available.");
    expect(auth.getToken).not.toHaveBeenCalled();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(FakeAudioContext.instances).toHaveLength(0);
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("stops a microphone stream that resolves after another startup step fails", async () => {
    auth.getToken.mockRejectedValue(new Error("token acquisition failed"));
    const microphone = deferred<{ getTracks: () => { stop: () => void }[] }>();
    const track = { stop: vi.fn() };
    const getUserMedia = vi.fn(() => microphone.promise);
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith("token acquisition failed"),
    );
    expect(result.current.status).toBe("idle");
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);

    act(() => microphone.resolve({ getTracks: () => [track] }));
    await waitFor(() => expect(track.stop).toHaveBeenCalledTimes(1));
  });

  it("starts permission work in the click stack, cancels pending resources, and retries after failure", async () => {
    const token = deferred<string | null>();
    auth.getToken.mockReturnValue(token.promise);
    const firstTrack = { stop: vi.fn() };
    const secondTrack = { stop: vi.fn() };
    const getUserMedia = vi
      .fn()
      .mockResolvedValueOnce({ getTracks: () => [firstTrack] })
      .mockResolvedValueOnce({ getTracks: () => [secondTrack] });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });

    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );
    expect(supportsVoiceLive()).toBe(true);

    act(() => {
      result.current.start();
    });
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(getUserMedia).toHaveBeenCalledWith({
      audio: microphoneConstraints("azure_openai"),
    });
    expect(FakeAudioContext.instances).toHaveLength(1);
    expect(result.current.status).toBe("connecting");

    act(() => {
      result.current.stop();
    });
    await waitFor(() => expect(firstTrack.stop).toHaveBeenCalledTimes(1));
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("idle");

    act(() => {
      result.current.start();
    });
    expect(getUserMedia).toHaveBeenCalledTimes(2);
    token.resolve("token");
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(FakeAudioContext.instances[1].close).not.toHaveBeenCalled();
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onerror?.());

    // The socket never reached onopen, so the browser-invisible handshake
    // failure (e.g. a 503 from the gateway) gets the actionable message
    // instead of the generic "connection error" text.
    expect(onError).toHaveBeenCalledWith(
      "Voice gateway or realtime service is unavailable. Try again.",
    );
    expect(result.current.status).toBe("idle");
    expect(secondTrack.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[1].close).toHaveBeenCalledTimes(1);
  });

  it("reports the actionable gateway message and fully cleans up on a pre-open close with no onerror", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = { stop: vi.fn() };
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];

    // Some browsers fire only onclose (no onerror) for a rejected upgrade.
    act(() => socket.onclose?.());

    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith(
      "Voice gateway or realtime service is unavailable. Try again.",
    );
    expect(result.current.status).toBe("idle");
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalled();
  });

  it("reports the pre-open message exactly once when both onerror and onclose fire", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onerror?.();
      socket.onclose?.();
    });

    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("reports the generic connection-error message once the session is live", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => socket.onerror?.());

    expect(onError).toHaveBeenCalledWith("Live voice connection error.");
    expect(result.current.status).toBe("idle");
  });

    it("retains and reports the first safe protocol error exactly once before close", async () => {
      auth.getToken.mockResolvedValue("token");
      const track = { stop: vi.fn() };
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: {
          getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }),
        },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => {
        socket.readyState = FakeWebSocket.OPEN;
        socket.onopen?.();
        socket.onmessage?.(
          new MessageEvent("message", {
            data: JSON.stringify({
              type: "error",
              error: {
                type: "invalid_request_error",
                code: "invalid_value",
                param: "session.voice",
                event_id: "evt-1",
                message:
                  "Rejected Bearer secret eyJaaaa.bbbbb.ccccc api_key=supersecret\u0000",
                transcript: "must never be retained",
              },
            }),
          }),
        );
        socket.onmessage?.(
          new MessageEvent("message", {
            data: JSON.stringify({
              type: "error",
              error: { message: "second error must not win" },
            }),
          }),
        );
        socket.onclose?.({ code: 1011, reason: "token=also-secret" });
      });

      expect(onError).toHaveBeenCalledTimes(1);
      expect(onError).toHaveBeenCalledWith(
        "Rejected Bearer [REDACTED] [REDACTED] api_key=[REDACTED] (type: invalid_request_error; code: invalid_value; param: session.voice; event_id: evt-1)",
      );
      expect(onError.mock.calls[0][0]).not.toContain("transcript");
      expect(track.stop).toHaveBeenCalledTimes(1);
      expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
      expect(socket.close).toHaveBeenCalledTimes(1);
    });

    it("reports bounded and redacted close metadata when no protocol error exists", async () => {
      auth.getToken.mockResolvedValue("token");
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: {
          getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
        },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => {
        socket.readyState = FakeWebSocket.OPEN;
        socket.onopen?.();
        socket.onclose?.({ code: 1011, reason: "token=supersecret\nupstream closed" });
      });

      expect(onError).toHaveBeenCalledWith(
        "Live voice connection error. (code: 1011; reason: token=[REDACTED] upstream closed)",
      );
      expect(onError.mock.calls[0][0].length).toBeLessThanOrEqual(512);
    });

  it("explains a keepalive timeout and releases the microphone without reconnecting", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "speech_voice_live", "gpt-realtime", null, "Fixture voice", onError),
    );
    act(() => { result.current.start(); });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      socket.onclose?.({ code: 1011, reason: "keepalive ping timeout" });
    });
    expect(onError).toHaveBeenCalledExactlyOnceWith(
      "The live voice connection stopped responding. Your microphone was stopped; start a new session to try again.",
    );
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(result.current.active).toBe(false);
  });

  it("sends the chosen MAI options and explains a failed turn without ending or reconfiguring", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const speechSettings = {
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      voice: "en-US-Harper:MAI-Voice-2.1-Flash",
      transcriptionModel: "mai-transcribe-2",
    };
    const { result } = renderHook(() =>
      useVoiceLive(
        CONFIG, "speech_voice_live", "gpt-4.1", null, "unused", onError,
        null, [], DEFAULT_VOICE_SETTINGS, speechSettings,
      ),
    );
    act(() => { result.current.start(); });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const emit = (event: object) =>
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
    });
    const setup = JSON.parse(socket.send.mock.calls[0][0] as string);
    expect(setup.session.input_audio_transcription.model).toBe("mai-transcribe-2");
    expect(setup.session.voice.name).toBe("en-US-Harper:MAI-Voice-2.1-Flash");
    socket.send.mockClear();

    act(() => emit({ type: "input_audio_buffer.speech_started", item_id: "user_1" }));
    expect(result.current.turns).toEqual([expect.objectContaining({ role: "user", pending: true })]);
    // A line typed mid-utterance waits for that turn to finish.
    act(() => {
      expect(result.current.sendText("Typed meanwhile")).toBe(true);
    });
    expect(socket.send).not.toHaveBeenCalled();

    act(() =>
      emit({
        type: "conversation.item.input_audio_transcription.failed",
        item_id: "user_1",
        content_index: 0,
        error: { type: "server_error", code: "transcription_failed", message: "Unavailable" },
      }),
    );
    expect(result.current.notice).toBe(
      "MAI Transcribe 2 (preview) couldn't transcribe your last turn: Unavailable " +
        "(type: server_error; code: transcription_failed). If this continues, choose Model " +
        "default transcription in Voice settings.",
    );
    // The empty pending bubble closes instead of waiting forever ...
    expect(result.current.turns.map((turn) => [turn.text, turn.pending])).toEqual([
      ["Typed meanwhile", false],
    ]);
    // ... so the queued line goes out now.
    const sent = socket.send.mock.calls.map(([frame]) => JSON.parse(frame as string));
    expect(sent.map((frame) => frame.type)).toEqual(["conversation.item.create", "response.create"]);
    // Nothing falls back to another transcription model, and the session stays up.
    expect(onError).not.toHaveBeenCalled();
    expect(result.current.status).toBe("live");
    expect(socket.close).not.toHaveBeenCalled();
    expect(track.stop).not.toHaveBeenCalled();

    act(() => {
      emit({ type: "response.done" });
      emit({ type: "input_audio_buffer.speech_started", item_id: "user_2" });
      emit({
        type: "conversation.item.input_audio_transcription.completed",
        item_id: "user_2",
        transcript: "Hello again",
      });
    });
    expect(result.current.notice).toBeNull();
    expect(result.current.turns.map((turn) => turn.text)).toEqual(["Typed meanwhile", "Hello again"]);
  });

  it("explains a default transcription failure without naming a preview model", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [new FakeMediaStreamTrack()] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "speech_voice_live", "gpt-realtime", null, "unused", vi.fn()),
    );
    act(() => { result.current.start(); });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
    });
    expect(
      JSON.parse(socket.send.mock.calls[0][0] as string).session.input_audio_transcription.model,
    ).toBe("gpt-4o-transcribe");
    act(() =>
      socket.onmessage?.(new MessageEvent("message", {
        data: JSON.stringify({
          type: "conversation.item.input_audio_transcription.failed",
          error: { message: "Audio too short" },
        }),
      })),
    );
    expect(result.current.notice).toBe("Your last turn couldn't be transcribed: Audio too short.");
    expect(result.current.status).toBe("live");
  });

  it("explains a failed reply without ending, retrying or re-requesting it", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "speech_voice_live", "gpt-5.6-terra", null, "unused", onError),
    );
    act(() => { result.current.start(); });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const emit = (event: object) =>
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
    });
    socket.send.mockClear();
    act(() => {
      emit({ type: "input_audio_buffer.speech_started", item_id: "user_1" });
      emit({ type: "input_audio_buffer.speech_stopped", item_id: "user_1" });
      emit({
        type: "conversation.item.input_audio_transcription.completed",
        item_id: "user_1",
        transcript: "Hello",
      });
      emit({ type: "response.created", response: { id: "resp_1" } });
    });
    expect(result.current.notice).toBeNull();

    act(() =>
      emit({
        type: "response.done",
        response: {
          id: "resp_1",
          status: "failed",
          status_details: {
            type: "failed",
            error: {
              type: "invalid_request_error",
              code: "unsupported_value",
              message: "Unsupported value",
            },
          },
        },
      }),
    );
    expect(result.current.notice).toBe(
      "Azure couldn't complete the reply: Unsupported value " +
        "(type: invalid_request_error; code: unsupported_value). " +
        "Try another speech model or voice in Setup > Voice.",
    );
    // The session stays up, and nothing is retried, replayed or re-requested.
    expect(result.current.status).toBe("live");
    expect(onError).not.toHaveBeenCalled();
    expect(socket.close).not.toHaveBeenCalled();
    expect(track.stop).not.toHaveBeenCalled();
    expect(socket.send).not.toHaveBeenCalled();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(socket.send).not.toHaveBeenCalled();

    // Control: the user's own typed line still goes out as one new exchange.
    act(() => {
      expect(result.current.sendText("Try again")).toBe(true);
    });
    expect(
      socket.send.mock.calls.map(([frame]) => JSON.parse(frame as string).type),
    ).toEqual(["conversation.item.create", "response.create"]);

    // A later completed reply clears the notice; a barge-in would not have set one.
    act(() => {
      emit({ type: "response.created", response: { id: "resp_2" } });
      emit({
        type: "response.done",
        response: {
          id: "resp_2",
          status: "cancelled",
          status_details: { type: "cancelled", reason: "turn_detected" },
        },
      });
    });
    expect(result.current.notice).not.toBeNull();
    act(() => {
      emit({ type: "response.created", response: { id: "resp_3" } });
      emit({ type: "response.done", response: { id: "resp_3", status: "completed" } });
    });
    expect(result.current.notice).toBeNull();
    expect(result.current.status).toBe("live");
  });

  it("admits the exact microphone queue bound and stops rather than dropping or replaying overflow", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "speech_voice_live", "gpt-realtime", null, "Fixture voice", onError),
    );
    act(() => { result.current.start(); });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
    });
    socket.send.mockClear();
    const worklet = FakeAudioWorkletNode.instances[0];
    const input = new MessageEvent("message", { data: new Float32Array(2400) });
    act(() => { worklet.port.onmessage?.(input); });
    const frame = socket.send.mock.calls[0][0] as string;
    expect(JSON.parse(frame).type).toBe("input_audio_buffer.append");
    expect(onError).not.toHaveBeenCalled();
    socket.bufferedAmount = MAX_MICROPHONE_BUFFERED_BYTES - frame.length;
    act(() => { worklet.port.onmessage?.(input); });
    expect(socket.send).toHaveBeenCalledTimes(2);
    socket.bufferedAmount += 1;
    act(() => { worklet.port.onmessage?.(input); });
    expect(socket.send).toHaveBeenCalledTimes(2);
    expect(onError).toHaveBeenCalledExactlyOnceWith(
      "The connection can't keep up with microphone audio. Your microphone was stopped; start a new session to try again.",
    );
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(result.current.status).toBe("idle");
  });
  it("does not report a spurious error when the user stops a live session cleanly", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => {
      result.current.stop();
    });
    // The browser eventually fires close for the socket we asked to close;
    // it must not be mistaken for an unexpected failure.
    act(() => socket.onclose?.());

    expect(onError).not.toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
  });

  it("buffers playback across network starvation and reports the recovered underrun", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi
          .fn()
          .mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(
        CONFIG,
        "azure_openai",
        "gpt-realtime",
        "eastus2",
        "alloy",
        vi.fn(),
        null,
        [],
        { ...DEFAULT_VOICE_SETTINGS, playbackProfile: "smooth" },
      ),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const context = FakeAudioContext.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      context.currentTime = 1;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.created",
            response: { id: "r1" },
          }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r1",
            item_id: "a1",
            content_index: 0,
            delta: "AQACAA==",
          }),
        }),
      );
    });
    expect(context.bufferSources[0].start).toHaveBeenCalledWith(
      1 + PLAYBACK_BUFFER_MS.smooth / 1000,
    );
    expect(telemetry.reportClientEvent).not.toHaveBeenCalled();

    act(() => {
      context.currentTime = 2;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "response.done" }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.created",
            response: { id: "r2" },
          }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r2",
            item_id: "a2",
            content_index: 0,
            delta: "AQACAA==",
          }),
        }),
      );
    });
    expect(context.bufferSources[1].start).toHaveBeenCalledWith(
      2 + PLAYBACK_BUFFER_MS.smooth / 1000,
    );
    expect(telemetry.reportClientEvent).not.toHaveBeenCalled();

    act(() => {
      context.currentTime = 2.35;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r2",
            item_id: "a2",
            content_index: 0,
            delta: "AQACAA==",
          }),
        }),
      );
    });
    expect(context.bufferSources[2].start).toHaveBeenCalledWith(
      2.35 + PLAYBACK_BUFFER_MS.smooth / 1000,
    );
    expect(telemetry.reportClientEvent).toHaveBeenCalledWith(
      "voice_playback_rebuffer",
      { severity: "warning" },
    );

    act(() => {
      context.currentTime = 2.35 + PLAYBACK_BUFFER_MS.smooth / 1000 + 0.05;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "input_audio_buffer.speech_started" }),
        }),
      );
    });
    const sent = socket.send.mock.calls.map(([frame]) => JSON.parse(frame));
    expect(sent).toContainEqual({
      type: "conversation.item.truncate",
      item_id: "a2",
      content_index: 0,
      audio_end_ms: 150,
    });
  });

  it("does not stop, cancel, or truncate Speech playback when interruption is disabled", async () => {
    auth.getToken.mockResolvedValue("token");
    const getUserMedia = vi
      .fn()
      .mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] });
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    const { result } = renderHook(() =>
      useVoiceLive(
        CONFIG,
        "speech_voice_live",
        null,
        null,
        "ignored",
        vi.fn(),
        null,
        [],
        DEFAULT_VOICE_SETTINGS,
        { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, interruptResponse: false },
      ),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(getUserMedia).toHaveBeenCalledWith({
      audio: microphoneConstraints("speech_voice_live"),
    });
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "response.created", response: { id: "r1" } }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r1",
            item_id: "a1",
            content_index: 0,
            delta: "AQACAA==",
          }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "input_audio_buffer.speech_started" }),
        }),
      );
    });

    expect(FakeAudioContext.instances[0].bufferSources[0].stop).not.toHaveBeenCalled();
    const sentTypes = socket.send.mock.calls.map(([frame]) => JSON.parse(frame).type);
    expect(sentTypes).not.toContain("response.cancel");
    expect(sentTypes).not.toContain("conversation.item.truncate");
  });

  it("relies on Speech auto-interrupt, truncates playback, and suppresses late deltas", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(
        CONFIG,
        "speech_voice_live",
        null,
        null,
        "ignored",
        vi.fn(),
        null,
        [],
        DEFAULT_VOICE_SETTINGS,
        { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, autoTruncate: false },
      ),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const context = FakeAudioContext.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "response.created", response: { id: "r1" } }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r1",
            item_id: "a1",
            content_index: 2,
            delta: "AQACAA==",
          }),
        }),
      );
      context.currentTime = PLAYBACK_BUFFER_MS.balanced / 1000 + 0.05;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "input_audio_buffer.speech_started" }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "response.audio.delta", delta: "AQACAA==" }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio_transcript.delta",
            delta: "late",
          }),
        }),
      );
    });

    expect(context.bufferSources[0].stop).toHaveBeenCalledTimes(1);
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
    expect(result.current.assistantTranscript).toBe("");
    const sent = socket.send.mock.calls.map(([frame]) => JSON.parse(frame));
    expect(sent).not.toContainEqual({ type: "response.cancel" });
    expect(sent).toContainEqual({
      type: "conversation.item.truncate",
      item_id: "a1",
      content_index: 2,
      audio_end_ms: 50,
    });
  });

  it("relies on Speech auto-truncate instead of sending a duplicate truncate", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result } = renderHook(() =>
      useVoiceLive(
        CONFIG,
        "speech_voice_live",
        null,
        null,
        "ignored",
        vi.fn(),
        null,
        [],
        DEFAULT_VOICE_SETTINGS,
        { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, autoTruncate: true },
      ),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "response.created", response: { id: "r1" } }),
        }),
      );
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({
            type: "response.audio.delta",
            response_id: "r1",
            item_id: "a1",
            content_index: 0,
            delta: "AQACAA==",
          }),
        }),
      );
      FakeAudioContext.instances[0].currentTime = 0.05;
      socket.onmessage?.(
        new MessageEvent("message", {
          data: JSON.stringify({ type: "input_audio_buffer.speech_started" }),
        }),
      );
    });

    const sentTypes = socket.send.mock.calls.map(([frame]) => JSON.parse(frame).type);
    expect(sentTypes).not.toContain("response.cancel");
    expect(sentTypes).not.toContain("conversation.item.truncate");
  });

  it("applies a provider switch to the next connection without reconnecting the live one", async () => {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const { result, rerender } = renderHook(
      ({
        provider,
        model,
      }: {
        provider: "azure_openai" | "speech_voice_live";
        model: string;
      }) => useVoiceLive(CONFIG, provider, model, "eastus2", "alloy", vi.fn()),
      {
        initialProps: {
          provider: "azure_openai" as "azure_openai" | "speech_voice_live",
          model: "catalog-model",
        },
      },
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    expect(FakeWebSocket.instances[0].url).toContain("provider=azure_openai");
    rerender({ provider: "speech_voice_live", model: "gpt-4.1" });
    expect(FakeWebSocket.instances).toHaveLength(1);

    act(() => result.current.stop());
    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(2));
    expect(FakeWebSocket.instances[1].url).toContain("provider=speech_voice_live");
    expect(FakeWebSocket.instances[1].url).toContain("model=gpt-4.1");
    expect(FakeWebSocket.instances[1].url).not.toContain("region=");
  });

  // Regression: the mic track can die out from under an otherwise-healthy
  // socket (permission revoked mid-call, device unplugged, another app
  // taking exclusive access, lid close). Previously nothing observed this —
  // the socket stayed open and status stayed "live" — so the session
  // silently stopped hearing the user with no error and no way to know
  // reconnecting was needed.
  it("reports an actionable error and fully tears down when the microphone track ends unexpectedly", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => track.dispatchEnded());

    expect(onError).toHaveBeenCalledWith(
      "Microphone stopped providing audio (permission revoked or device disconnected). Reconnect to continue.",
    );
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(telemetry.reportClientEvent).toHaveBeenCalledWith("microphone_error");
    await waitFor(() => expect(result.current.status).toBe("idle"));

    // A late, expected onclose for the socket we just asked to close must
    // not report a second, spurious error.
    act(() => socket.onclose?.());
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("does not leave a stale track listener that could fire after a clean stop", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    act(() => FakeWebSocket.instances[0].onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => {
      result.current.stop();
    });
    expect(result.current.status).toBe("idle");

    // stop() already called track.stop(); the browser can still fire "ended"
    // afterwards for a track that's already stopped. Because cleanupSession
    // removes the listener before stopping the track, this must be a no-op.
    act(() => track.dispatchEnded());
    expect(onError).not.toHaveBeenCalled();
  });

  // Regression: a track can go silent while staying readyState === "live" —
  // no "ended" event ever fires for this — via the browser flipping `muted`
  // true and firing "mute" (OS-level privacy toggle, another app grabbing
  // exclusive device access, audio-routing hiccups). Previously nothing
  // observed this either, so a muted-mid-call track reproduced "voice no
  // longer hears them" with status staying "live" and the socket looking
  // perfectly healthy throughout.
  it("reports an actionable error and fully tears down when the microphone track is muted mid-session", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => track.dispatchMute());

    expect(onError).toHaveBeenCalledWith(
      "Microphone stopped receiving audio (it may have been muted by your system or another app). Reconnect to continue.",
    );
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(result.current.status).toBe("idle"));

    // A late, expected onclose for the socket we just asked to close must
    // not report a second, spurious error.
    act(() => socket.onclose?.());
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it("does not leave a stale mute listener that could fire after a clean stop", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    act(() => FakeWebSocket.instances[0].onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    act(() => {
      result.current.stop();
    });
    expect(result.current.status).toBe("idle");

    // stop() already called track.stop(); a device driver can still fire
    // "mute" afterwards for a track that's already stopped. Because
    // cleanupSession removes the listener before stopping the track, this
    // must be a no-op.
    act(() => track.dispatchMute());
    expect(onError).not.toHaveBeenCalled();
  });

  // Regression: unlike "ended", `muted` can already be true the moment
  // getUserMedia resolves (another app already held exclusive access, or the
  // OS mic toggle was off when permission was granted). No "mute"
  // *transition* event ever fires for that case — there's nothing to
  // transition from — so relying on the event alone would let a
  // dead-on-arrival mic reach "live" and stay there for the whole call.
  it("reports an actionable error immediately when the microphone track starts already muted", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    track.muted = true;
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith(
        "Microphone stopped receiving audio (it may have been muted by your system or another app). Reconnect to continue.",
      ),
    );
    expect(track.stop).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(FakeWebSocket.instances[0]?.close).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(FakeAudioContext.instances[0]?.close).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.status).toBe("idle"));
    // The session must never have been allowed to reach "live" with a mic
    // that was already known to be dead.
    expect(result.current.status).not.toBe("live");
  });

  // Regression (independent re-review, MEDIUM): the "ended"/"mute" listeners
  // are only attached once getUserMedia(), ctx.resume(), and
  // buildSubprotocols() (an auth round-trip) have ALL settled, followed by
  // addModule(). A track that already ended somewhere in that gap won't
  // refire "ended" for a listener attached afterward -- that only catches a
  // *future* transition. The post-wiring readyState check must catch it
  // anyway by querying the track's current state directly, so a track that
  // died during the startup gap is still caught before ever reaching "live".
  it("catches a microphone track that already ended during the auth/addModule startup gap", async () => {
    const token = deferred<string | null>();
    auth.getToken.mockReturnValue(token.promise);
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const onError = vi.fn();
    const { result } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
    );

    act(() => {
      result.current.start();
    });
    // getUserMedia already resolved (it has no auth dependency), but the
    // auth round-trip is still pending, so no "ended" listener has been
    // attached to the track yet -- exactly the startup gap the finding
    // describes.
    await waitFor(() => expect(track.listenerCount("ended")).toBe(0));

    // The track ends while nothing is listening for it. Nothing re-fires
    // "ended" once a listener is attached later -- only the track's current
    // readyState reflects that this already happened.
    track.readyState = "ended";

    act(() => token.resolve("token"));

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith(
        "Microphone stopped providing audio (permission revoked or device disconnected). Reconnect to continue.",
      ),
    );
    await waitFor(() => expect(FakeWebSocket.instances[0]?.close).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(FakeAudioContext.instances[0]?.close).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.status).toBe("idle"));
    // The session must never have been allowed to reach "live" with a mic
    // that was already known to be dead.
    expect(result.current.status).not.toBe("live");
  });

  // Regression: Chrome/Safari can suspend an active AudioContext purely from
  // backgrounding the tab -- even with a live, unmuted mic track and a
  // healthy socket -- silently halting the capture worklet with no other
  // observable signal. A brief glance away and back must self-heal silently
  // rather than tearing the whole session down.
  it("self-heals silently when the AudioContext resumes within the grace period", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      auth.getToken.mockResolvedValue("token");
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => socket.onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      const ctx = FakeAudioContext.instances[0];
      // Drive the "browser recovered" notification explicitly, independently
      // of resume()'s own promise -- a real UA's resume() resolving and its
      // next genuine "statechange" event are two separate (if usually
      // near-simultaneous) things, so the fake shouldn't conflate them here.
      ctx.resume = vi.fn(async () => {});

      // The tab gets backgrounded; the UA suspends the context.
      act(() => {
        ctx.state = "suspended";
        ctx.onstatechange?.();
      });
      expect(ctx.resume).toHaveBeenCalledTimes(1);
      expect(onError).not.toHaveBeenCalled();

      // The user glances back well within the grace period; the UA reports
      // the context running again.
      act(() => {
        ctx.state = "running";
        ctx.onstatechange?.();
      });

      // Advancing all the way past the *original* 4s grace period must not
      // trigger the fatal path -- proving the recovery timer was actually
      // cleared, not just "hasn't fired yet".
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(onError).not.toHaveBeenCalled();
      expect(result.current.status).toBe("live");
      expect(ctx.close).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  // Regression: if the suspension outlasts the grace period -- the tab stays
  // backgrounded, or the browser defers/ignores resume() while hidden -- the
  // session must not stay silently stuck "live" forever. It must report an
  // explicit, actionable error and fully tear down, the same as a dead or
  // muted mic.
  it("reports an actionable error and fully tears down when AudioContext suspension outlasts the grace period", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      auth.getToken.mockResolvedValue("token");
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => socket.onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      const ctx = FakeAudioContext.instances[0];
      // Simulate a browser that defers/ignores resume() entirely while the
      // tab stays hidden -- resume() never actually flips state back.
      ctx.resume = vi.fn(async () => {});

      act(() => {
        ctx.state = "suspended";
        ctx.onstatechange?.();
      });
      expect(onError).not.toHaveBeenCalled();

      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(onError).toHaveBeenCalledWith(
        "Live voice paused because the browser suspended audio processing (often from backgrounding the tab). Reconnect to continue.",
      );
      expect(track.stop).toHaveBeenCalledTimes(1);
      expect(socket.close).toHaveBeenCalledTimes(1);
      expect(ctx.close).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(result.current.status).toBe("idle"));

      // A late, expected onclose for the socket we just asked to close must
      // not report a second, spurious error.
      act(() => socket.onclose?.());
      expect(onError).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not leave a stale AudioContext suspend-recovery timer that could fire after a clean stop", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      auth.getToken.mockResolvedValue("token");
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => socket.onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      const ctx = FakeAudioContext.instances[0];
      ctx.resume = vi.fn(async () => {});
      act(() => {
        ctx.state = "suspended";
        ctx.onstatechange?.();
      });

      act(() => {
        result.current.stop();
      });
      expect(result.current.status).toBe("idle");

      // The pending grace-period timer must not survive a clean, user-
      // initiated stop -- it must never fire a stale, spurious error for a
      // session that is already gone.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });
      expect(onError).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  // Regression (independent re-review, MEDIUM): onstatechange is assigned
  // only after the same auth/addModule startup gap as the track listeners
  // above, and only reacts to a *future* transition. A context that browsers
  // defer/ignore resume() for while the tab stays hidden can already be
  // stuck "suspended" the moment onstatechange is finally assigned, with no
  // further transition ever occurring to trigger it -- previously that meant
  // the recovery grace period (and eventual fatal teardown) never started at
  // all, so the client could report a live/open socket with an AudioContext
  // that had been silently dead since before the session even connected.
  it("starts the suspend-recovery grace period immediately if the AudioContext is already suspended the moment monitoring is wired up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const token = deferred<string | null>();
      auth.getToken.mockReturnValue(token.promise);
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      // ctx.resume() already ran synchronously (per the fake's default
      // behavior) and flipped state to "running". Simulate a browser that
      // defers/ignores resume() while the tab is hidden: the context is
      // (still, or again) "suspended" throughout the auth/addModule startup
      // gap, and a neutered resume() means nothing will ever bring it back
      // on its own.
      const ctx = FakeAudioContext.instances[0];
      ctx.resume = vi.fn(async () => {});
      ctx.state = "suspended";

      // onstatechange has not been assigned yet -- the auth round-trip is
      // still pending -- so there is nothing to observe this pre-existing
      // suspension until wiring completes a little later. No transition
      // into "suspended" ever happens in this test; it starts that way.
      expect(ctx.onstatechange).toBeNull();

      act(() => token.resolve("token"));
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      act(() => FakeWebSocket.instances[0].onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      // The grace period must already be running from the immediate
      // post-wiring evaluation, not waiting on a transition that will never
      // come -- advancing past it alone (with no manual onstatechange call)
      // must reach the same fatal, fully-torn-down outcome as an observed
      // mid-session suspension.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(onError).toHaveBeenCalledWith(
        "Live voice paused because the browser suspended audio processing (often from backgrounding the tab). Reconnect to continue.",
      );
      expect(track.stop).toHaveBeenCalledTimes(1);
      expect(FakeWebSocket.instances[0].close).toHaveBeenCalledTimes(1);
      expect(ctx.close).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(result.current.status).toBe("idle"));
    } finally {
      vi.useRealTimers();
    }
  });

  // Regression (final acceptance review, MEDIUM): Safari/WebKit's
  // non-standard "interrupted" AudioContext state (e.g. a phone call or Siri
  // taking the mic) used to be ignored entirely -- handleContextStateChange
  // only ever matched "running" or "closed" and no-op'd on anything else it
  // didn't recognize as a real transition trigger, when in fact it already
  // falls through to the same bounded resume+grace-period recovery as
  // "suspended". This proves that path handles "interrupted" the same way,
  // and eventually fails safe (actionable error + full teardown) if it
  // outlasts the grace period, the same as an ordinary suspension would.
  it("reports an actionable error and fully tears down when an interrupted AudioContext (Safari/WebKit) outlasts the grace period", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      auth.getToken.mockResolvedValue("token");
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      const socket = FakeWebSocket.instances[0];
      act(() => socket.onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      const ctx = FakeAudioContext.instances[0];
      // Simulate a browser that defers/ignores resume() entirely while the
      // interruption (e.g. a phone call) is ongoing -- resume() never
      // actually flips state back.
      ctx.resume = vi.fn(async () => {});

      act(() => {
        ctx.state = "interrupted";
        ctx.onstatechange?.();
      });
      expect(ctx.resume).toHaveBeenCalledTimes(1);
      expect(onError).not.toHaveBeenCalled();

      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(onError).toHaveBeenCalledWith(
        "Live voice paused because the browser suspended audio processing (often from backgrounding the tab). Reconnect to continue.",
      );
      expect(track.stop).toHaveBeenCalledTimes(1);
      expect(socket.close).toHaveBeenCalledTimes(1);
      expect(ctx.close).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(result.current.status).toBe("idle"));
    } finally {
      vi.useRealTimers();
    }
  });

  it("starts the suspend-recovery grace period immediately if the AudioContext is already interrupted (Safari/WebKit) the moment monitoring is wired up", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const token = deferred<string | null>();
      auth.getToken.mockReturnValue(token.promise);
      const track = new FakeMediaStreamTrack();
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
      });
      const onError = vi.fn();
      const { result } = renderHook(() =>
        useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", onError),
      );

      act(() => {
        result.current.start();
      });
      // Simulate a browser that is already mid-interruption (e.g. a phone
      // call started right as the session was opening) throughout the
      // auth/addModule startup gap, with a neutered resume() so nothing
      // brings it back on its own.
      const ctx = FakeAudioContext.instances[0];
      ctx.resume = vi.fn(async () => {});
      ctx.state = "interrupted";

      // onstatechange has not been assigned yet -- the auth round-trip is
      // still pending -- so there is nothing to observe this pre-existing
      // interruption until wiring completes a little later. No transition
      // into "interrupted" ever happens in this test; it starts that way.
      expect(ctx.onstatechange).toBeNull();

      act(() => token.resolve("token"));
      await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
      act(() => FakeWebSocket.instances[0].onopen?.());
      await waitFor(() => expect(result.current.status).toBe("live"));

      // The grace period must already be running from the immediate
      // post-wiring evaluation, not waiting on a transition that will never
      // come -- advancing past it alone (with no manual onstatechange call)
      // must reach the same fatal, fully-torn-down outcome as an observed
      // mid-session interruption.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(onError).toHaveBeenCalledWith(
        "Live voice paused because the browser suspended audio processing (often from backgrounding the tab). Reconnect to continue.",
      );
      expect(track.stop).toHaveBeenCalledTimes(1);
      expect(FakeWebSocket.instances[0].close).toHaveBeenCalledTimes(1);
      expect(ctx.close).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(result.current.status).toBe("idle"));
    } finally {
      vi.useRealTimers();
    }
  });

  it("deterministically tears down the microphone, audio context, and socket on unmount while live", async () => {
    auth.getToken.mockResolvedValue("token");
    const track = new FakeMediaStreamTrack();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [track] }) },
    });
    const { result, unmount } = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "catalog-model", "eastus2", "alloy", vi.fn()),
    );

    act(() => {
      result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    await waitFor(() => expect(result.current.status).toBe("live"));

    unmount();

    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalledTimes(1);
    expect(socket.close).toHaveBeenCalledTimes(1);
    // The track listeners must also be detached so a post-unmount "ended" or
    // "mute" event (the component is gone, but the OS/browser event can still
    // fire) can never touch React state on an unmounted hook.
    expect(track.listenerCount("ended")).toBe(0);
    expect(track.listenerCount("mute")).toBe(0);
  });
});


// --------------------------------------------------------------------------
// Live photo avatar mode (Speech Voice Live, video over the governed socket).
// --------------------------------------------------------------------------

class FakeAvatarSourceBuffer {
  updating = false;
  appended: Uint8Array[] = [];
  buffered = { length: 0, start: () => 0, end: () => 0 };
  addEventListener = vi.fn();
  removeEventListener = vi.fn();
  appendBuffer(data: Uint8Array) {
    this.updating = true;
    this.appended.push(data);
  }
  remove = vi.fn();
}

class FakeAvatarMediaSource {
  static instances: FakeAvatarMediaSource[] = [];
  static supported = (type: string) => type.startsWith("video/mp4");
  static isTypeSupported(type: string) {
    return FakeAvatarMediaSource.supported(type);
  }
  readyState = "closed";
  types: string[] = [];
  buffers: FakeAvatarSourceBuffer[] = [];
  private listeners: (() => void)[] = [];
  endOfStream = vi.fn();
  constructor() {
    FakeAvatarMediaSource.instances.push(this);
  }
  addSourceBuffer(type: string) {
    this.types.push(type);
    const buffer = new FakeAvatarSourceBuffer();
    this.buffers.push(buffer);
    return buffer;
  }
  addEventListener(_type: string, listener: () => void) {
    this.listeners.push(listener);
  }
  open() {
    this.readyState = "open";
    for (const listener of this.listeners) listener();
  }
}

const AVATAR: LiveAvatarSelection = { id: "0123456789abcdef0123456789abcdef", label: "AI-generated" };

describe("useVoiceLive live photo avatar", () => {
  beforeEach(() => {
    FakeAvatarMediaSource.instances = [];
    FakeAvatarMediaSource.supported = (type: string) => type.startsWith("video/mp4");
    Object.defineProperty(window, "MediaSource", { configurable: true, value: FakeAvatarMediaSource });
    vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(() => Promise.resolve());
    vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
  });

  afterEach(() => {
    // Unmount (and destroy the player) while the media-element stubs are still in place.
    cleanup();
    vi.restoreAllMocks();
    Reflect.deleteProperty(window, "MediaSource");
  });

  async function startSpeech(
    avatar: LiveAvatarSelection | null,
    onError = vi.fn(),
    speechSettings = DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
    onRender: () => void = () => {},
    beforeOpen: () => void = () => {},
  ) {
    const hook = renderHook(() => {
      onRender();
      return useVoiceLive(
        CONFIG, "speech_voice_live", null, null, "ignored", onError, null, [],
        DEFAULT_VOICE_SETTINGS, speechSettings, false, null, avatar,
      );
    });
    act(() => {
      hook.result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const emit = (event: object) =>
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
    beforeOpen();
    act(() => {
      socket.readyState = FakeWebSocket.OPEN;
      socket.onopen?.();
    });
    return { ...hook, socket, emit, onError, context: FakeAudioContext.instances[0] };
  }

  it("asks the relay for the avatar, plays its video and never plays PCM", async () => {
    const { result, socket, emit, context } = await startSpeech(AVATAR);
    expect(new URL(socket.url).searchParams.get("avatar")).toBe(AVATAR.id);
    const avatar = result.current.avatar;
    expect(avatar?.element).toBeInstanceOf(HTMLVideoElement);
    expect(avatar?.element).toHaveAttribute("aria-label", "AI-generated avatar video");
    // The label is drawn by the stage, so the video can never leave it.
    expect(avatar?.element).toHaveAttribute("disablepictureinpicture");
    expect(avatar?.element?.getAttribute("controlslist")).toContain("nofullscreen");
    expect(avatar?.element?.muted).toBe(false); // the avatar's speech plays from the video
    expect(avatar?.label).toBe("AI-generated");
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled(); // primed in the click
    const source = FakeAvatarMediaSource.instances[0];
    act(() => {
      source.open();
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "response.audio.delta", response_id: "r1", delta: "AQACAA==" });
      emit({ type: "response.video.delta", delta: toBase64(initSegment()) });
    });
    expect(context.createBuffer).not.toHaveBeenCalled();
    expect(source.types).toEqual([AVATAR_FALLBACK_MIME]);
    expect(source.buffers[0].appended).toEqual([initSegment()]);

    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    expect(result.current.speaking).toBe(true);
    expect(result.current.avatar?.speaking).toBe(true);
    act(() => emit({ type: "response.done", response: { id: "r1" } }));
    expect(result.current.speaking).toBe(true); // the video is still speaking
    act(() => emit({ type: "session.avatar.switch_to_idle" }));
    expect(result.current.speaking).toBe(false);
  });

  it("primes avatar playback inside the start gesture, before anything is awaited", () => {
    const hook = renderHook(() =>
      useVoiceLive(
        CONFIG, "speech_voice_live", null, null, "ignored", vi.fn(), null, [],
        DEFAULT_VOICE_SETTINGS, DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, false, null, AVATAR,
      ),
    );
    act(() => {
      hook.result.current.start();
    });
    // Nothing has been awaited yet, so this play() is still inside the click.
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(1);
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it.each([null, AVATAR])("does not open the mic or socket without a playable required avatar (%s)", async (avatar) => {
    Reflect.deleteProperty(window, "MediaSource");
    const onError = vi.fn();
    const { result } = renderHook(() => useVoiceLive(
      { ...CONFIG, avatarRequired: true }, "speech_voice_live", null, null, "ignored", onError, null, [],
      DEFAULT_VOICE_SETTINGS, DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, false, null, avatar,
    ));
    await act(async () => { await result.current.start(); });
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/avatar/i));
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("stays voice only when the player cannot start, and never names the avatar", async () => {
    class ThrowingMediaSource {
      static isTypeSupported() {
        return true;
      }
      constructor() {
        throw new Error("MediaSource unavailable");
      }
    }
    Object.defineProperty(window, "MediaSource", { configurable: true, value: ThrowingMediaSource });
    const { result, socket, emit, context } = await startSpeech(AVATAR);
    expect(new URL(socket.url).searchParams.has("avatar")).toBe(false);
    expect(result.current.avatar?.unsupported).toBe(true);
    expect(result.current.avatar?.element).toBeNull();
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "response.audio.delta", response_id: "r1", delta: "AQACAA==" });
    });
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["on", true],
    ["off", false],
  ])("jumps the avatar to the live edge on barge-in only with interruption %s", async (_label, interrupt) => {
    const jump = vi.spyOn(AvatarVideoPlayer.prototype, "jumpToLiveEdge");
    const { emit } = await startSpeech(AVATAR, vi.fn(), {
      ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS,
      interruptResponse: interrupt,
    });
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "input_audio_buffer.speech_started", item_id: "u1" });
    });
    // With interruption off the avatar keeps talking, so its speech is never skipped.
    expect(jump).toHaveBeenCalledTimes(interrupt ? 1 : 0);
  });

  it("keeps the PCM path for a voice-only session (control)", async () => {
    const { result, socket, emit, context } = await startSpeech(null);
    expect(new URL(socket.url).searchParams.has("avatar")).toBe(false);
    expect(result.current.avatar).toBeNull();
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "response.audio.delta", response_id: "r1", delta: "AQACAA==" });
    });
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
    expect(FakeAvatarMediaSource.instances).toHaveLength(0);
  });

  it.each([
    ["no MediaSource", () => Reflect.deleteProperty(window, "MediaSource")],
    ["an unsupported codec", () => {
      FakeAvatarMediaSource.supported = () => false;
    }],
  ])("falls back to voice only with %s", async (_label, arrange) => {
    arrange();
    const { result, socket, emit, context } = await startSpeech(AVATAR);
    expect(new URL(socket.url).searchParams.has("avatar")).toBe(false);
    expect(result.current.avatar?.unsupported).toBe(true);
    expect(result.current.avatar?.element).toBeNull();
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "response.audio.delta", response_id: "r1", delta: "AQACAA==" });
    });
    expect(context.createBuffer).toHaveBeenCalledTimes(1);
  });

  it("surfaces the idle warning, clears it on conversation, and explains an idle end", async () => {
    const { result, socket, emit, onError } = await startSpeech(AVATAR);
    const before = Date.now();
    act(() => emit({ type: "ai4ia.avatar.session", max_session_seconds: 600, idle_timeout_seconds: 120 }));
    expect(result.current.avatar?.sessionEndsAt).toBeGreaterThanOrEqual(before + 600_000);
    act(() => emit({ type: "ai4ia.avatar.idle_warning", seconds_remaining: 30 }));
    expect(result.current.avatar?.idleEndsAt).toBeGreaterThanOrEqual(before + 30_000);
    act(() => emit({ type: "response.video.delta", delta: toBase64(initSegment()) }));
    expect(result.current.avatar?.idleEndsAt).not.toBeNull(); // idle video is not conversation
    act(() => emit({ type: "input_audio_buffer.speech_started" }));
    expect(result.current.avatar?.idleEndsAt).toBeNull();
    // A conversation event that changes nothing keeps the same view object.
    const settled = result.current.avatar;
    act(() => emit({ type: "response.audio_transcript.delta", delta: "Hi" }));
    expect(result.current.avatar).toBe(settled);
    act(() => {
      emit({ type: "ai4ia.avatar.session_ended", reason: "idle_timeout" });
      socket.onclose?.({ code: 1000, reason: "" });
    });
    expect(onError).toHaveBeenCalledWith(
      "The avatar session ended because nobody spoke for a while. Start Voice Live again to continue.",
    );
    expect(result.current.status).toBe("idle");
  });

  it("explains a bounded avatar refusal instead of the raw protocol error", async () => {
    const { emit, onError } = await startSpeech(AVATAR);
    act(() => emit({ type: "error", error: {
      type: "avatar_error", code: "avatar_unavailable", reason: "needs_reverification",
      message: "The avatar service couldn't verify this avatar. Try again later.",
      retry_after_seconds: 300,
    } }));
    expect(onError).toHaveBeenCalledWith(
      "The avatar service couldn't verify this avatar. Try again in 5 minutes.",
    );
  });

  it("explains a failed avatar reply and keeps the session, its video and its label", async () => {
    const { result, socket, emit, onError } = await startSpeech(AVATAR);
    const element = result.current.avatar?.element;
    socket.send.mockClear();
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({
        type: "response.done",
        response: {
          id: "r1",
          status: "failed",
          status_details: { type: "failed", error: { type: "server_error", code: "server_error" } },
        },
      });
    });
    expect(result.current.notice).toBe(
      "Azure couldn't complete the reply (type: server_error; code: server_error). " +
        "Try another speech model or voice in Setup > Voice.",
    );
    expect(result.current.status).toBe("live");
    expect(onError).not.toHaveBeenCalled();
    expect(socket.close).not.toHaveBeenCalled();
    // No retry: neither a new response.create nor an avatar stop event.
    expect(socket.send).not.toHaveBeenCalled();
    expect(result.current.avatar?.element).toBe(element);
    expect(result.current.avatar?.label).toBe("AI-generated");
    expect(result.current.avatar?.failure ?? null).toBeNull();
  });

  it("ends the session when the avatar stream cannot play", async () => {
    const { result, emit, onError } = await startSpeech(AVATAR);
    const source = FakeAvatarMediaSource.instances[0];
    act(() => {
      source.open();
      emit({ type: "response.video.delta", delta: toBase64(mediaFragment(1)) });
    });
    expect(result.current.avatar?.failure).toBe("stream_invalid");
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/avatar video couldn't play/));
    expect(result.current.status).toBe("idle");
  });

  // ------------------------------------------------------------------------
  // Echo: the avatar must not hear itself, and Interrupt stops it on demand.
  // ------------------------------------------------------------------------

  const MIC_FRAME_SAMPLES = 2400;
  const SPEECH_SETTINGS = DEFAULT_SPEECH_VOICE_LIVE_SETTINGS;

  function micFrame() {
    act(() => {
      FakeAudioWorkletNode.instances[0].port.onmessage?.(
        new MessageEvent("message", { data: new Float32Array(MIC_FRAME_SAMPLES).fill(0.25) }),
      );
    });
  }

  function sentAudio(socket: FakeWebSocket): Int16Array[] {
    return socket.send.mock.calls
      .map(([frame]) => JSON.parse(frame as string))
      .filter((event) => event.type === "input_audio_buffer.append")
      .map((event) => base64ToInt16(event.audio));
  }

  function lastAudio(socket: FakeWebSocket): Int16Array {
    const frames = sentAudio(socket);
    return frames[frames.length - 1];
  }

  const silent = (pcm: Int16Array) => pcm.every((sample) => sample === 0);

  const pcmDelta = { type: "response.audio.delta", delta: "AQACAA==" };
  function acceptInit(emit: (event: object) => void, audio: boolean) {
    const source = FakeAvatarMediaSource.instances[0];
    source.open();
    emit({ type: "response.video.delta", delta: toBase64(initSegment({ audioObjectType: audio ? 2 : null })) });
    const buffer = source.buffers[0];
    buffer.updating = false;
    buffer.addEventListener.mock.calls.find(([name]) => name === "updateend")![1]();
  }

  it.each([true, false])("selects exactly one avatar audio path after init (AAC=%s)", async (audio) => {
    const { result, emit, socket, context } = await startSpeech(AVATAR);
    const video = result.current.avatar!.element!;
    Object.defineProperty(video, "paused", { value: false });
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit(pcmDelta);
      expect(context.createBuffer).not.toHaveBeenCalled();
      acceptInit(emit, audio);
      emit(pcmDelta);
      emit({ type: "session.avatar.switch_to_speaking" });
    });
    expect(context.bufferSources).toHaveLength(audio ? 0 : 2);
    expect(result.current.status).toBe("live");
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(JSON.stringify(socket.send.mock.calls)).not.toContain("ai4ia.avatar.playback");
    if (audio) {
      expect(result.current.avatar?.playbackBlocked).toBe(true); // not decoding yet
      return;
    }
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    const gain = context.createGain.mock.results[0].value.gain;
    act(() => { video.muted = true; video.dispatchEvent(new Event("volumechange")); });
    expect(gain.value).toBe(0);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    act(() => { result.current.avatar!.resume(); video.dispatchEvent(new Event("volumechange")); });
    expect(gain.value).toBe(1);
    act(() => result.current.avatar!.interrupt());
    for (const node of context.bufferSources) expect(node.stop).toHaveBeenCalledOnce();
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
  });

  it("drops early PCM on cancellation and routes later video-only audio through the reference bus", async () => {
    const { emit, context, result } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit(pcmDelta);
      emit({ type: "response.done", response: { status: "cancelled" } });
      acceptInit(emit, false);
      expect(context.bufferSources).toHaveLength(0);
      emit({ type: "response.created", response: { id: "r2" } });
      emit(pcmDelta);
    });
    expect(context.gains[1].connect).toHaveBeenCalledWith(context.gains[0]);
    expect(context.bufferSources[0].connect).toHaveBeenCalledWith(context.gains[1]);
    act(() => result.current.stop());
    expect(context.bufferSources[0].stop).toHaveBeenCalledOnce();
    expect(context.gains[1].disconnect).toHaveBeenCalledOnce();
  });

  it("bounds unclassified PCM and never schedules it after shutdown", async () => {
    const { emit, context, result, onError } = await startSpeech(AVATAR);
    act(() => {
      for (let index = 0; index < 128; index++) emit(pcmDelta);
    });
    expect(result.current.status).toBe("live");
    act(() => emit(pcmDelta));
    expect(result.current.status).toBe("idle");
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/without a usable video stream/));
    expect(context.bufferSources).toHaveLength(0);
  });

  it("stops scheduled PCM on the relay deadline before the close frame", async () => {
    const { emit, context } = await startSpeech(AVATAR);
    act(() => {
      acceptInit(emit, false);
      emit(pcmDelta);
      emit({ type: "ai4ia.avatar.session_ended", reason: "session_limit" });
      emit(pcmDelta);
    });
    expect(context.bufferSources).toHaveLength(1);
    expect(context.bufferSources[0].stop).toHaveBeenCalledOnce();
  });

  it("counts the incoming buffer against the ten-second PCM bound before scheduling", async () => {
    const { emit, context, onError } = await startSpeech(AVATAR);
    act(() => {
      acceptInit(emit, false);
      emit(pcmDelta);
      context.createBuffer.mockReturnValueOnce({ duration: 9.9, copyToChannel: vi.fn() });
      emit(pcmDelta);
    });
    expect(context.bufferSources).toHaveLength(1);
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/fell too far behind/));
  });

  it("keeps the PCM echo tail but discards late audio from interrupted turns", async () => {
    const { result, context, socket, emit } = await startSpeech(AVATAR);
    Object.defineProperty(result.current.avatar!.element!, "paused", { value: false });
    act(() => {
      acceptInit(emit, false);
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "session.avatar.switch_to_speaking" });
      emit(pcmDelta);
      emit({ type: "response.done", response: { status: "completed" } });
      emit({ type: "session.avatar.switch_to_idle" });
    });
    const tail = PLAYBACK_BUFFER_MS.balanced / 1000 + 0.1 + AVATAR_ECHO_TAIL_SECONDS;
    context.currentTime = tail - 0.01;
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    context.currentTime = tail + 0.01;
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    act(() => {
      emit({ type: "response.created", response: { id: "r2" } });
      emit(pcmDelta);
      result.current.avatar!.interrupt();
      emit({ type: "response.done", response: { status: "cancelled" } });
      emit(pcmDelta);
    });
    expect(context.bufferSources).toHaveLength(2);
    act(() => {
      emit({ type: "response.created", response: { id: "r3" } });
      emit(pcmDelta);
    });
    expect(context.bufferSources).toHaveLength(3);
  });

  it("reports only bounded local playback facts after the relay opts in", async () => {
    const { result, emit, socket } = await startSpeech(AVATAR);
    const video = result.current.avatar!.element!;
    act(() => {
      emit({ type: "ai4ia.avatar.session", playback_diagnostics: true });
      acceptInit(emit, true);
      video.muted = true;
      emit({ type: "session.avatar.switch_to_speaking" });
      for (let n = 0; n < 40; n++) {
        video.muted = !video.muted;
        video.dispatchEvent(new Event("volumechange"));
      }
    });
    const reports = socket.send.mock.calls.map(([frame]) => JSON.parse(frame as string))
      .filter((event) => event.type === "ai4ia.avatar.playback");
    expect(reports.length).toBeLessThanOrEqual(12);
    expect(reports).toContainEqual({
      type: "ai4ia.avatar.playback", path: "aac", muted: true, zeroVolume: false,
      blocked: false, decoded: false, playing: false, speaking: true, pcmReceived: false,
    });
  });

  function stopFrames(socket: FakeWebSocket) {
    return socket.send.mock.calls
      .map(([frame]) => JSON.parse(frame as string))
      .filter((event) => event.type === "response.cancel" || event.type === "output_audio_buffer.clear");
  }

  // The player's playhead, audibility and marked speech end, as the browser would report them.
  function controlPlayback({ audible = true }: { audible?: boolean } = {}) {
    const playback = { time: 0, audible, end: null as number | null };
    vi.spyOn(AvatarVideoPlayer.prototype, "currentTime", "get").mockImplementation(() => playback.time);
    vi.spyOn(AvatarVideoPlayer.prototype, "audible", "get").mockImplementation(() => playback.audible);
    vi.spyOn(AvatarVideoPlayer.prototype, "speechEnd", "get").mockImplementation(() => playback.end);
    return playback;
  }

  const SPEECH_CAPTURE = { channelCount: 1, noiseSuppression: false, autoGainControl: false };

  it("asks the browser to cancel all playback echo for an avatar session", async () => {
    await startSpeech(AVATAR);
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenLastCalledWith({
      audio: { ...SPEECH_CAPTURE, echoCancellation: "all" },
    });
  });

  it.each([
    ["a voice-only Speech session", null, () => {}],
    ["a browser without MediaSource", AVATAR, () => Reflect.deleteProperty(window, "MediaSource")],
    [
      "an avatar player that can't start",
      AVATAR,
      () => {
        class ThrowingMediaSource {
          static isTypeSupported() {
            return true;
          }
          constructor() {
            throw new Error("MediaSource unavailable");
          }
        }
        Object.defineProperty(window, "MediaSource", { configurable: true, value: ThrowingMediaSource });
      },
    ],
  ] as const)("keeps browser echo cancellation off for %s (control)", async (_label, avatar, arrange) => {
    arrange();
    await startSpeech(avatar);
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenLastCalledWith({
      audio: { ...SPEECH_CAPTURE, echoCancellation: false },
    });
  });

  it("sends same-length silence while the avatar is audibly speaking, until its speech has played", async () => {
    const playback = controlPlayback();
    const mark = vi.spyOn(AvatarVideoPlayer.prototype, "markSpeechEnd");
    const { result, socket, emit } = await startSpeech(AVATAR);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false); // control: the open microphone

    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    expect(result.current.avatar?.micPaused).toBe(true);
    micFrame();
    expect(lastAudio(socket)).toHaveLength(MIC_FRAME_SAMPLES);
    expect(silent(lastAudio(socket))).toBe(true);

    // The server is done, but the video still holds the end of the speech.
    playback.time = 2.5;
    playback.end = 3;
    expect(mark).not.toHaveBeenCalled();
    act(() => emit({ type: "session.avatar.switch_to_idle" }));
    expect(mark).toHaveBeenCalledTimes(1);
    expect(result.current.avatar?.speaking).toBe(false);
    expect(result.current.avatar?.micPaused).toBe(true);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    playback.time = 3 + AVATAR_ECHO_TAIL_SECONDS - 0.01;
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    playback.time = 3 + AVATAR_ECHO_TAIL_SECONDS;
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    expect(result.current.avatar?.micPaused).toBe(false);
    // Every frame went out: silence replaced samples, nothing was dropped.
    expect(sentAudio(socket)).toHaveLength(5);
  });

  it("renders for a pause's start and end, never for each paused frame", async () => {
    const playback = controlPlayback();
    let renders = 0;
    const { result, socket, emit } = await startSpeech(
      AVATAR, vi.fn(), SPEECH_SETTINGS, () => {
        renders += 1;
      },
    );
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    const paused = renders;
    for (let frame = 0; frame < 5; frame += 1) micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    expect(renders).toBe(paused);

    playback.end = 1;
    act(() => emit({ type: "session.avatar.switch_to_idle" }));
    const tail = renders;
    for (let frame = 0; frame < 5; frame += 1) micFrame();
    expect(renders).toBe(tail);
    // Control: the release is a transition, so the stage hears about it.
    playback.time = 1 + AVATAR_ECHO_TAIL_SECONDS;
    micFrame();
    expect(result.current.avatar?.micPaused).toBe(false);
    expect(renders).toBeGreaterThan(tail);
  });

  it("never pauses the microphone in Keep listening mode (control)", async () => {
    controlPlayback();
    const { result, socket, emit } = await startSpeech(AVATAR, vi.fn(), {
      ...SPEECH_SETTINGS,
      avatarListening: "listen",
    });
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    expect(result.current.avatar?.speaking).toBe(true);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    expect(result.current.avatar?.micPaused).toBe(false);
  });

  // ------------------------------------------------------------------------
  // Keep listening with precise echo cancellation (Live-Reference AEC preview)
  // ------------------------------------------------------------------------

  const REFERENCE_SETTINGS = { ...DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, avatarListening: "reference" as const };
  // Interleaved stereo PCM16 as the worklet posts it: microphone, then reference.
  const STEREO = Int16Array.from({ length: 2 * MIC_FRAME_SAMPLES }, (_, i) => (i % 2 ? -(i + 1) : i + 1));

  function stereoFrame(samples: Int16Array = STEREO) {
    act(() => {
      FakeAudioWorkletNode.instances[0].port.onmessage?.(
        new MessageEvent("message", { data: samples.slice() }),
      );
    });
  }

  const microphone = (context: FakeAudioContext) =>
    context.createMediaStreamSource.mock.results[0].value as { connect: ReturnType<typeof vi.fn> };

  it("routes the avatar's voice to the speakers and the reference, and starts the microphone once Azure confirms", async () => {
    const { result, socket, emit, context } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    const url = new URL(socket.url);
    expect(url.searchParams.get("avatar")).toBe(AVATAR.id);
    expect(url.searchParams.get("echoRef")).toBe("client");
    // Azure removes the echo against what the page plays, so it hears the raw microphone.
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenLastCalledWith({
      audio: { ...SPEECH_CAPTURE, echoCancellation: false },
    });
    const worklet = FakeAudioWorkletNode.instances[0];
    expect(worklet.name).toBe("ai4ia-capture-stereo");
    expect(worklet.options).toMatchObject({
      numberOfInputs: 2, channelCount: 1, channelCountMode: "explicit",
    });
    // One bus feeds the speakers and the worklet's reference input (input 1).
    const [avatarAudio] = context.mediaElementSources;
    expect(avatarAudio.element).toBe(result.current.avatar?.element);
    const [bus] = context.gains;
    expect(avatarAudio.connect).toHaveBeenCalledWith(bus);
    expect(bus.connect).toHaveBeenCalledWith(context.destination);
    expect(bus.connect).toHaveBeenCalledWith(worklet, 0, 1);
    const setup = JSON.parse(socket.send.mock.calls[0][0] as string);
    expect(setup.session.input_audio_echo_cancellation).toEqual({
      type: "server_echo_cancellation", reference_source: "client", channels: 2,
    });

    // Stereo audio waits for Azure's confirmation of the session.
    expect(microphone(context).connect).not.toHaveBeenCalled();
    act(() => emit({ type: "session.updated", session: {} }));
    expect(microphone(context).connect).toHaveBeenCalledWith(worklet, 0, 0);
    act(() => emit({ type: "session.updated", session: {} }));
    expect(microphone(context).connect).toHaveBeenCalledTimes(1);

    // Never paused: the avatar speaking changes nothing about what is sent.
    controlPlayback();
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    stereoFrame();
    expect(result.current.avatar?.micPaused).toBe(false);
    expect(lastAudio(socket)).toEqual(STEREO);
  });

  it("keeps the mono microphone path and the element's own audio in Pause mode (control)", async () => {
    const { socket, context } = await startSpeech(AVATAR);
    expect(new URL(socket.url).searchParams.has("echoRef")).toBe(false);
    expect(FakeAudioWorkletNode.instances[0].name).toBe("ai4ia-capture");
    expect(context.createMediaElementSource).not.toHaveBeenCalled();
    expect(context.createGain).not.toHaveBeenCalled();
    expect(microphone(context).connect).toHaveBeenCalledWith(FakeAudioWorkletNode.instances[0]);
    const setup = JSON.parse(socket.send.mock.calls[0][0] as string);
    expect(setup.session.input_audio_echo_cancellation).toEqual({ type: "server_echo_cancellation" });
  });

  it("asks for the reference only with an avatar: a voice-only session stays mono (control)", async () => {
    const { socket, context } = await startSpeech(null, vi.fn(), REFERENCE_SETTINGS);
    expect(new URL(socket.url).searchParams.has("echoRef")).toBe(false);
    expect(FakeAudioWorkletNode.instances[0].name).toBe("ai4ia-capture");
    expect(context.createMediaElementSource).not.toHaveBeenCalled();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenLastCalledWith({
      audio: { ...SPEECH_CAPTURE, echoCancellation: false },
    });
  });

  it("bounds the stereo queue at the same two seconds of audio, then stops rather than drops", async () => {
    const { result, socket, emit, onError } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    act(() => emit({ type: "session.updated", session: {} }));
    const frameLength = JSON.stringify({
      type: "input_audio_buffer.append",
      audio: int16ToBase64(STEREO),
    }).length;
    // A mono-bound backlog is still under the stereo bound.
    socket.bufferedAmount = 2 * MAX_MICROPHONE_BUFFERED_BYTES - frameLength;
    stereoFrame();
    expect(sentAudio(socket)).toHaveLength(1);
    expect(result.current.status).toBe("live");
    socket.bufferedAmount += 1;
    stereoFrame();
    expect(sentAudio(socket)).toHaveLength(1);
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/can't keep up with microphone audio/));
    expect(result.current.status).toBe("idle");
  });

  it("ends a session Azure never confirms, naming the way back", async () => {
    try {
      const { result, onError } = await startSpeech(
        AVATAR, vi.fn(), REFERENCE_SETTINGS, () => {}, () => vi.useFakeTimers(),
      );
      act(() => {
        vi.advanceTimersByTime(ECHO_REFERENCE_CONFIRM_TIMEOUT_MS - 1);
      });
      expect(result.current.status).toBe("live");
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(onError).toHaveBeenCalledWith(expect.stringMatching(/didn't confirm.*Pause my microphone/));
      expect(result.current.status).toBe("idle");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a confirmed session past the confirmation bound (control)", async () => {
    try {
      const { result, emit, onError } = await startSpeech(
        AVATAR, vi.fn(), REFERENCE_SETTINGS, () => {}, () => vi.useFakeTimers(),
      );
      act(() => emit({ type: "session.updated", session: {} }));
      act(() => {
        vi.advanceTimersByTime(ECHO_REFERENCE_CONFIRM_TIMEOUT_MS * 2);
      });
      expect(onError).not.toHaveBeenCalled();
      expect(result.current.status).toBe("live");
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["precise echo cancellation", REFERENCE_SETTINGS, true],
    ["Pause my microphone (control)", DEFAULT_SPEECH_VOICE_LIVE_SETTINGS, false],
  ])("surfaces Azure's own refusal with %s", async (_label, settings, hinted) => {
    const { emit, onError } = await startSpeech(AVATAR, vi.fn(), settings);
    act(() => emit({ type: "error", error: {
      type: "invalid_request_error", code: "invalid_ec_reference_channels",
      message: "Client reference audio must be provided via the stereo channel.",
    } }));
    const message = onError.mock.calls[0][0] as string;
    expect(message).toContain("Client reference audio must be provided via the stereo channel.");
    expect(message).toContain("code: invalid_ec_reference_channels");
    expect(message.includes("Pause my microphone")).toBe(hinted);
  });

  it("names the way back when the session closes before Azure confirms it", async () => {
    const { socket, onError } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    act(() => socket.onclose?.({ code: 1011, reason: "" }));
    expect(onError).toHaveBeenCalledWith(expect.stringMatching(/Live voice connection error.*Pause my microphone/));
  });

  it("drops the hint for an unrelated close after Azure confirmed the session", async () => {
    const { socket, emit, onError } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    act(() => emit({ type: "session.updated", session: {} }));
    act(() => socket.onclose?.({ code: 1011, reason: "" }));
    expect(onError).toHaveBeenCalledWith("Live voice connection error. (code: 1011)");
  });

  it("releases the avatar's audio route, the worklet and the context on stop", async () => {
    const { result, emit, context } = await startSpeech(AVATAR, vi.fn(), REFERENCE_SETTINGS);
    act(() => emit({ type: "session.updated", session: {} }));
    act(() => result.current.stop());
    expect(context.mediaElementSources[0].disconnect).toHaveBeenCalled();
    expect(context.gains[0].disconnect).toHaveBeenCalled();
    expect(FakeAudioWorkletNode.instances[0].disconnect).toHaveBeenCalled();
    expect(context.close).toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
  });

  it("explains a browser that can't route the avatar's audio, before opening a socket", async () => {
    FakeAudioContext.configure = (context) => {
      context.createMediaElementSource.mockImplementation(() => {
        throw new DOMException("already connected", "InvalidStateError");
      });
    };
    const onError = vi.fn();
    const hook = renderHook(() =>
      useVoiceLive(
        CONFIG, "speech_voice_live", null, null, "ignored", onError, null, [],
        DEFAULT_VOICE_SETTINGS, REFERENCE_SETTINGS, false, null, AVATAR,
      ),
    );
    act(() => {
      hook.result.current.start();
    });
    await waitFor(() => expect(onError).toHaveBeenCalled());
    expect(onError.mock.calls[0][0]).toMatch(/can't route the avatar's audio.*Pause my microphone/);
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(FakeAudioContext.instances[0].close).toHaveBeenCalled();
    await waitFor(() => expect(hook.result.current.status).toBe("idle"));
  });

  it("never pauses the microphone in a voice-only session (control)", async () => {
    const { result, socket, emit } = await startSpeech(null);
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    expect(result.current.avatar).toBeNull();
  });

  it("keeps the microphone open while the avatar can't be heard", async () => {
    const playback = controlPlayback({ audible: false });
    const { result, socket, emit } = await startSpeech(AVATAR);
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
    expect(result.current.avatar?.micPaused).toBe(false);
    playback.audible = true; // the owner chose Play avatar sound
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    expect(result.current.avatar?.micPaused).toBe(true);
  });

  it("releases a pause a stalled player never ends, at the speaking cap and after the tail bound", async () => {
    controlPlayback(); // the playhead never moves and the speech end never resolves
    const { result, socket, emit } = await startSpeech(AVATAR);
    vi.useFakeTimers();
    try {
      act(() => emit({ type: "session.avatar.switch_to_speaking" }));
      act(() => {
        vi.advanceTimersByTime(AVATAR_SPEAKING_PAUSE_MAX_MS - 1);
      });
      micFrame();
      expect(silent(lastAudio(socket))).toBe(true);
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(result.current.avatar?.micPaused).toBe(false);
      micFrame();
      expect(silent(lastAudio(socket))).toBe(false);

      act(() => {
        emit({ type: "session.avatar.switch_to_speaking" });
        emit({ type: "session.avatar.switch_to_idle" });
      });
      const bound = avatarPauseTailBoundMs(PLAYBACK_BUFFER_MS.balanced / 1000);
      act(() => {
        vi.advanceTimersByTime(bound - 1);
      });
      micFrame();
      expect(silent(lastAudio(socket))).toBe(true);
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(result.current.avatar?.micPaused).toBe(false);
      micFrame();
      expect(silent(lastAudio(socket))).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("ends a pause with the session, when the avatar video fails", async () => {
    controlPlayback();
    const { result, emit } = await startSpeech(AVATAR);
    act(() => emit({ type: "session.avatar.switch_to_speaking" }));
    expect(result.current.avatar?.micPaused).toBe(true);
    act(() => {
      FakeAvatarMediaSource.instances[0].open();
      emit({ type: "response.video.delta", delta: toBase64(mediaFragment(1)) });
    });
    expect(result.current.status).toBe("idle");
    expect(result.current.avatar?.micPaused).toBe(false);
  });

  it.each([
    [true, false],
    [false, true],
  ])("ends the pause when a barge-in interrupts the reply (interruption %s)", async (interruptResponse, stillPaused) => {
    controlPlayback();
    const { result, socket, emit } = await startSpeech(AVATAR, vi.fn(), {
      ...SPEECH_SETTINGS,
      interruptResponse,
    });
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "session.avatar.switch_to_speaking" });
      emit({ type: "input_audio_buffer.speech_started", item_id: "u1" });
    });
    micFrame();
    expect(silent(lastAudio(socket))).toBe(stillPaused);
    expect(result.current.avatar?.micPaused).toBe(stillPaused);
  });

  it("Interrupt cancels a generating reply once, skips buffered speech and reopens the microphone", async () => {
    controlPlayback();
    const jump = vi.spyOn(AvatarVideoPlayer.prototype, "jumpToLiveEdge");
    const { result, socket, emit } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "session.avatar.switch_to_speaking" });
    });
    micFrame();
    expect(silent(lastAudio(socket))).toBe(true);
    expect(result.current.speaking).toBe(true);

    act(() => result.current.avatar?.interrupt());
    expect(stopFrames(socket)).toEqual([{ type: "response.cancel" }]);
    expect(jump).toHaveBeenCalledTimes(1);
    expect(result.current.avatar?.micPaused).toBe(false);
    expect(result.current.avatar?.speaking).toBe(false);
    expect(result.current.speaking).toBe(false);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);

    // A cancellation is already on its way, so a second press adds nothing.
    act(() => result.current.avatar?.interrupt());
    expect(stopFrames(socket)).toEqual([{ type: "response.cancel" }]);
  });

  it("Interrupt clears the avatar's queued speech once the reply has finished generating", async () => {
    controlPlayback();
    const { result, socket, emit } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "session.avatar.switch_to_speaking" });
      emit({ type: "response.done", response: { id: "r1" } });
    });
    act(() => result.current.avatar?.interrupt());
    expect(stopFrames(socket)).toEqual([{ type: "output_audio_buffer.clear" }]);
    act(() => result.current.avatar?.interrupt());
    expect(stopFrames(socket)).toHaveLength(1);

    // Once the server reports the avatar idle, nothing is left to stop upstream.
    act(() => {
      emit({ type: "session.avatar.switch_to_idle" });
      result.current.avatar?.interrupt();
    });
    expect(stopFrames(socket)).toHaveLength(1);
    // The next speech can be stopped again.
    act(() => {
      emit({ type: "session.avatar.switch_to_speaking" });
      result.current.avatar?.interrupt();
    });
    expect(stopFrames(socket)).toEqual([
      { type: "output_audio_buffer.clear" },
      { type: "output_audio_buffer.clear" },
    ]);
  });

  it("Interrupt during the tail skips the rest locally without asking the idle server to stop", async () => {
    const playback = controlPlayback();
    const jump = vi.spyOn(AvatarVideoPlayer.prototype, "jumpToLiveEdge");
    const { result, socket, emit } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit({ type: "session.avatar.switch_to_speaking" });
      emit({ type: "response.done", response: { id: "r1" } });
    });
    playback.end = 5;
    act(() => emit({ type: "session.avatar.switch_to_idle" }));
    expect(result.current.avatar?.micPaused).toBe(true); // the end of the speech is still playing

    act(() => result.current.avatar?.interrupt());
    expect(stopFrames(socket)).toEqual([]);
    expect(jump).toHaveBeenCalledTimes(1);
    expect(result.current.avatar?.micPaused).toBe(false);
    micFrame();
    expect(silent(lastAudio(socket))).toBe(false);
  });

  it("Interrupt does nothing once the session has ended", async () => {
    const jump = vi.spyOn(AvatarVideoPlayer.prototype, "jumpToLiveEdge");
    const { result, socket, emit } = await startSpeech(AVATAR);
    act(() => emit({ type: "response.created", response: { id: "r1" } }));
    const interrupt = result.current.avatar?.interrupt;
    act(() => result.current.stop());
    act(() => interrupt?.());
    expect(jump).not.toHaveBeenCalled();
    expect(stopFrames(socket)).toEqual([]);
  });

  const CANCEL_NOT_ACTIVE = {
    type: "error",
    error: {
      type: "invalid_request_error",
      code: "response_cancel_not_active",
      message: "Cancellation failed: no active response found",
    },
  };

  it("stays connected through its own cancel's race, once", async () => {
    const { result, emit, onError } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      result.current.avatar?.interrupt();
      // The reply finished before Azure read the cancel.
      emit({ type: "response.done", response: { id: "r1" } });
      emit(CANCEL_NOT_ACTIVE);
    });
    expect(onError).not.toHaveBeenCalled();
    expect(result.current.status).toBe("live");

    // That allowance is spent: the same refusal again ends the session.
    act(() => emit(CANCEL_NOT_ACTIVE));
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith(expect.stringContaining("code: response_cancel_not_active"));
    expect(result.current.status).toBe("idle");
  });

  it("ends the session on that refusal without its own cancel (control)", async () => {
    const { result, emit, onError } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      emit(CANCEL_NOT_ACTIVE);
    });
    expect(onError).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe("idle");
  });

  it("ends the session on any other error while its cancel is pending (control)", async () => {
    const { result, emit, onError } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      result.current.avatar?.interrupt();
      emit({ type: "error", error: { type: "server_error", code: "server_error", message: "Upstream failed" } });
    });
    expect(onError).toHaveBeenCalledWith(expect.stringContaining("code: server_error"));
    expect(result.current.status).toBe("idle");
  });

  it.each([
    [OWN_CANCEL_RACE_WINDOW_MS, "live"],
    [OWN_CANCEL_RACE_WINDOW_MS + 1, "idle"],
  ] as const)("bounds the race allowance in time (%s ms after the cancel)", async (elapsed, status) => {
    const now = vi.spyOn(Date, "now").mockReturnValue(1_000_000);
    const { result, emit } = await startSpeech(AVATAR);
    act(() => {
      emit({ type: "response.created", response: { id: "r1" } });
      result.current.avatar?.interrupt();
    });
    now.mockReturnValue(1_000_000 + elapsed);
    act(() => emit(CANCEL_NOT_ACTIVE));
    expect(result.current.status).toBe(status);
  });
});

describe("useVoiceLive typed input", () => {
  async function startLive() {
    auth.getToken.mockResolvedValue("token");
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: vi.fn() }] }),
      },
    });
    const hook = renderHook(() =>
      useVoiceLive(CONFIG, "azure_openai", "gpt-realtime", "eastus2", "alloy", vi.fn()),
    );
    act(() => {
      hook.result.current.start();
    });
    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const socket = FakeWebSocket.instances[0];
    const emit = (event: object) =>
      socket.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
    const open = () =>
      act(() => {
        socket.readyState = FakeWebSocket.OPEN;
        socket.onopen?.();
      });
    return { ...hook, socket, emit, open };
  }

  // Only the frames typing produces: typed user items and response triggers.
  function typedFrames(socket: FakeWebSocket, from = 0) {
    return socket.send.mock.calls
      .slice(from)
      .map(([frame]) => JSON.parse(frame as string))
      .filter(
        (event) =>
          event.type === "response.create" ||
          (event.type === "conversation.item.create" &&
            event.item?.content?.[0]?.type === "input_text"),
      );
  }

  const item = (text: string) => ({
    type: "conversation.item.create",
    item: { type: "message", role: "user", content: [{ type: "input_text", text }] },
  });

  it("sends a typed line as a user item and a bare response trigger when nothing is in flight", async () => {
    const { result, socket, open } = await startLive();
    let accepted = true;
    act(() => {
      accepted = result.current.sendText("Before the socket opens");
    });
    expect(accepted).toBe(false);

    open();
    const opened = socket.send.mock.calls.length;
    act(() => {
      accepted = result.current.sendText("  What's in my deployment?  ");
    });
    expect(accepted).toBe(true);
    // No session configuration rides along: the relay owns model, voice and tools.
    expect(typedFrames(socket, opened)).toEqual([
      item("What's in my deployment?"),
      { type: "response.create" },
    ]);
    expect(result.current.turns).toContainEqual(
      expect.objectContaining({ role: "user", text: "What's in my deployment?", pending: false }),
    );

    act(() => {
      accepted = result.current.sendText("   ");
    });
    expect(accepted).toBe(false);
    expect(typedFrames(socket, opened)).toHaveLength(2);
  });

  it("holds typed lines while a reply is in flight and sends them as one exchange once it finishes", async () => {
    const { result, socket, emit, open } = await startLive();
    open();
    const opened = socket.send.mock.calls.length;
    act(() => {
      emit({ type: "response.created", response: { id: "resp_1" } });
      result.current.sendText("First");
      result.current.sendText("Second");
    });
    // Upstream refuses a second response.create while one is active, and that
    // refusal ends the session, so nothing may go out yet.
    expect(typedFrames(socket, opened)).toEqual([]);
    expect(result.current.turns.filter((turn) => turn.role === "user").map((turn) => turn.text)).toEqual([
      "First",
      "Second",
    ]);

    act(() => emit({ type: "response.done", response: { id: "resp_1" } }));
    expect(typedFrames(socket, opened)).toEqual([
      item("First"),
      item("Second"),
      { type: "response.create" },
    ]);
    act(() => emit({ type: "response.created", response: { id: "resp_2" } }));
    expect(typedFrames(socket, opened)).toHaveLength(3);
  });

  it("waits for the server's own reply to the user's speech before sending typed lines", async () => {
    const { result, socket, emit, open } = await startLive();
    open();
    const opened = socket.send.mock.calls.length;
    act(() => {
      emit({ type: "input_audio_buffer.speech_started", item_id: "user_1" });
      result.current.sendText("Typed mid-sentence");
    });
    expect(typedFrames(socket, opened)).toEqual([]);

    act(() => {
      emit({ type: "input_audio_buffer.speech_stopped", item_id: "user_1" });
      emit({
        type: "conversation.item.input_audio_transcription.completed",
        item_id: "user_1",
        transcript: "Spoken words",
      });
    });
    // Server VAD is about to answer the speech itself.
    expect(typedFrames(socket, opened)).toEqual([]);
    act(() => emit({ type: "response.created", response: { id: "resp_1" } }));
    expect(typedFrames(socket, opened)).toEqual([]);
    act(() => emit({ type: "response.done", response: { id: "resp_1" } }));
    expect(typedFrames(socket, opened)).toEqual([
      item("Typed mid-sentence"),
      { type: "response.create" },
    ]);
  });

  it("releases typed lines after a bounded wait when no reply to the user's speech arrives", async () => {
    const { result, socket, emit, open } = await startLive();
    open();
    const opened = socket.send.mock.calls.length;
    vi.useFakeTimers();
    try {
      act(() => {
        emit({ type: "input_audio_buffer.speech_started", item_id: "user_1" });
        emit({ type: "input_audio_buffer.speech_stopped", item_id: "user_1" });
        emit({
          type: "conversation.item.input_audio_transcription.completed",
          item_id: "user_1",
          transcript: "Hmm",
        });
        result.current.sendText("Are you there?");
      });
      act(() => {
        vi.advanceTimersByTime(TYPED_RELEASE_MS - 1);
      });
      expect(typedFrames(socket, opened)).toEqual([]);
      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(typedFrames(socket, opened)).toEqual([
        item("Are you there?"),
        { type: "response.create" },
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("refuses typed text once the session has ended", async () => {
    const { result, socket, open } = await startLive();
    open();
    act(() => {
      result.current.stop();
    });
    let accepted = true;
    act(() => {
      accepted = result.current.sendText("Too late");
    });
    expect(accepted).toBe(false);
    expect(typedFrames(socket)).toEqual([]);
  });
});
