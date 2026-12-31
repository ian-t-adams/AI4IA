import { afterEach, describe, expect, it, vi } from "vitest";

// Mock the same-origin proxy so streamChat can be driven without a network.
vi.mock("./auth", () => ({ apiFetch: vi.fn() }));

import { streamChat } from "./api";
import { apiFetch } from "./auth";

const mockApiFetch = vi.mocked(apiFetch);

function sseResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) controller.enqueue(encoder.encode(c));
      controller.close();
    },
  });
  return { ok: true, status: 200, statusText: "OK", body: stream } as unknown as Response;
}

afterEach(() => mockApiFetch.mockReset());

describe("streamChat", () => {
  it.each([undefined, false, true])(
    "rejects redirects only when explicitly requested (rejectRedirects=%s)",
    async (rejectRedirects) => {
      mockApiFetch.mockResolvedValue(sseResponse([
        'data: {"metadata":{"userMessageId":"u1","assistantMessageId":"a1"}}\n\n',
        "data: [DONE]\n\n",
      ]));
      const input = { sessionId: "s1", content: "synthetic question" };
      await new Promise<void>((resolve, reject) => {
        streamChat(input, {
          onMetadata: vi.fn(),
          onDelta: vi.fn(),
          onDone: resolve,
          onError: (message) => reject(new Error(message)),
        }, rejectRedirects === undefined ? undefined : { rejectRedirects });
      });

      expect(mockApiFetch).toHaveBeenCalledOnce();
      expect(mockApiFetch.mock.calls[0][0]).toBe("/api/chat");
      const init = mockApiFetch.mock.calls[0][1];
      expect(init?.method).toBe("POST");
      expect(init?.signal).toBeInstanceOf(AbortSignal);
      if (rejectRedirects) expect(init?.redirect).toBe("error");
      else expect(init).not.toHaveProperty("redirect");
      expect(JSON.parse(String(init?.body))).toEqual({ ...input, stream: true });
    },
  );

  it("reports a rejected browser fetch as ambiguous without replay or completion", async () => {
    mockApiFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    const onDone = vi.fn();
    const onDelta = vi.fn();
    const onMetadata = vi.fn();
    const onError = vi.fn();
    await new Promise<void>((resolve) => {
      streamChat({ sessionId: "s1", content: "synthetic question" }, {
        onMetadata,
        onDelta,
        onDone,
        onError: (message, info) => {
          onError(message, info);
          resolve();
        },
      }, { rejectRedirects: true });
    });

    expect(onError).toHaveBeenCalledOnce();
    expect(onError).toHaveBeenCalledWith("Failed to fetch", {
      accepted: false, persistenceFailed: false, definitePreAcceptance: false,
    });
    expect(onDone).not.toHaveBeenCalled();
    expect(onDelta).not.toHaveBeenCalled();
    expect(onMetadata).not.toHaveBeenCalled();
    expect(mockApiFetch).toHaveBeenCalledOnce();
    expect(mockApiFetch.mock.calls[0][1]?.redirect).toBe("error");
  });

  it("surfaces shared throttling after metadata without retrying or completing", async () => {
    const message = "Model gateway throttled this request. Try again in 17 seconds.";
    mockApiFetch.mockResolvedValue(sseResponse([
      'data: {"metadata":{"userMessageId":"u1","assistantMessageId":"a1"}}\n\n',
      `data: ${JSON.stringify({ error: message, status: 429, retryAfterSeconds: 17 })}\n\n`,
    ]));
    const onDone = vi.fn();
    const onDelta = vi.fn();
    const onError = vi.fn();
    await new Promise<void>((resolve) => {
      streamChat({ sessionId: "s1", content: "synthetic question" }, {
        onMetadata: vi.fn(),
        onDelta,
        onDone,
        onError: (text, info) => {
          onError(text, info);
          resolve();
        },
      });
    });
    expect(onError).toHaveBeenCalledWith(message, {
      accepted: true, persistenceFailed: false, definitePreAcceptance: false,
    });
    expect(onDone).not.toHaveBeenCalled();
    expect(onDelta).not.toHaveBeenCalled();
    expect(mockApiFetch).toHaveBeenCalledTimes(1);
  });

  it.each([false, true])(
    "serializes the exact chat request without changing context (text-only=%s)",
    async (textOnly) => {
      mockApiFetch.mockResolvedValue(sseResponse([
        'data: {"metadata":{"userMessageId":"u1","assistantMessageId":"a1"}}\n\n',
        "data: [DONE]\n\n",
      ]));
      const input: Parameters<typeof streamChat>[0] = {
        sessionId: "existing-conversation",
        content: "keep the question unchanged",
        model: "catalog-model",
        params: { max_tokens: 1024 },
        approvals: [{ requestId: "r1", grant: "synthetic-grant" }],
        ...(textOnly ? { allowTools: false, allowAutomaticMemory: false } : {}),
      };
      await new Promise<void>((resolve, reject) => {
        streamChat(input, {
          onMetadata: vi.fn(),
          onDelta: vi.fn(),
          onDone: resolve,
          onError: (message) => reject(new Error(message)),
        });
      });
      expect(mockApiFetch).toHaveBeenCalledTimes(1);
      expect(mockApiFetch.mock.calls[0][0]).toBe("/api/chat");
      const body = JSON.parse(String(mockApiFetch.mock.calls[0][1]?.body));
      expect(body).toEqual({ ...input, stream: true });
      expect(body).not.toHaveProperty("requireFreshSession");
      if (textOnly) {
        expect(body.allowTools).toBe(false);
        expect(body.allowAutomaticMemory).toBe(false);
      } else {
        expect(body).not.toHaveProperty("allowTools");
        expect(body).not.toHaveProperty("allowAutomaticMemory");
      }
    },
  );

  it("reports a tool-free source rejection without retrying an unrestricted request", async () => {
    mockApiFetch.mockResolvedValue(new Response("This source requires tools.", { status: 422 }));
    const onDone = vi.fn();
    const error = await new Promise<string>((resolve) => {
      streamChat({
        sessionId: "s1",
        content: "@required-source question",
        allowTools: false,
        allowAutomaticMemory: false,
      }, {
        onMetadata: vi.fn(),
        onDelta: vi.fn(),
        onDone,
        onError: resolve,
      });
    });
    expect(error).toBe("422: This source requires tools.");
    expect(onDone).not.toHaveBeenCalled();
    expect(mockApiFetch).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(mockApiFetch.mock.calls[0][1]?.body))).toEqual({
      sessionId: "s1",
      content: "@required-source question",
      allowTools: false,
      allowAutomaticMemory: false,
      stream: true,
    });
  });

  it.each([
    {
      status: 422, path: "/api/chat", definitePreAcceptance: true,
      body: {
        detail: "The selected source requires tools and cannot run tool-free.",
        code: "unprocessable_entity", correlation_id: "corr-422",
      },
      continuation: undefined,
    },
    {
      status: 409, path: "/api/chat/continue", definitePreAcceptance: true,
      body: { detail: "This pending call expired. Send a fresh request.", code: "conflict", correlation_id: "corr-409" },
      continuation: { messageId: "m1", requestId: "r1", grant: "g1" },
    },
    {
      status: 502, path: "/api/chat", definitePreAcceptance: false,
      body: { detail: "API upstream unavailable" },
      continuation: undefined,
    },
  ])("reports the API's JSON detail, not the raw body, for a $status from $path", async (
    { status, path, definitePreAcceptance, body, continuation },
  ) => {
    mockApiFetch.mockResolvedValue(new Response(JSON.stringify(body), {
      status, headers: { "Content-Type": "application/json" },
    }));
    const onDone = vi.fn();
    const onError = vi.fn();
    await new Promise<void>((resolve) => {
      streamChat({ sessionId: "s1", content: "question", continuation }, {
        onMetadata: vi.fn(),
        onDelta: vi.fn(),
        onDone,
        onError: (...args) => {
          onError(...args);
          resolve();
        },
      });
    });
    expect(onError).toHaveBeenCalledExactlyOnceWith(`${status}: ${body.detail}`, {
      accepted: false, persistenceFailed: false, definitePreAcceptance,
    });
    expect(onDone).not.toHaveBeenCalled();
    expect(mockApiFetch).toHaveBeenCalledExactlyOnceWith(path, expect.objectContaining({ method: "POST" }));
  });

  it("keeps a JSON error body without a string detail verbatim", async () => {
    const raw = JSON.stringify({ code: "bad_gateway", correlation_id: "corr-1" });
    mockApiFetch.mockResolvedValue(new Response(raw, { status: 502 }));
    const error = await new Promise<string>((resolve) => {
      streamChat({ sessionId: "s1", content: "question" }, {
        onMetadata: vi.fn(),
        onDelta: vi.fn(),
        onDone: vi.fn(),
        onError: resolve,
      });
    });
    expect(error).toBe(`502: ${raw}`);
  });

  // Audit P1-14. The span registry rides frame 0, before the model speaks, so
  // the browser can mark citations as they stream rather than showing raw
  // tokens until the durable row is refetched.
  it("adopts a well-formed span registry from the metadata frame", async () => {
    const source = {
      spanId: "S1",
      documentId: "doc-1",
      filename: "report.pdf",
      excerpt: "Revenue grew twenty percent.",
      contentSha256: "a".repeat(64),
      retrievedAt: "2026-08-07T00:00:00Z",
    };
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1", sources: [source] } })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let seen: unknown = "unset";
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: (m) => {
            seen = m.sources;
          },
          onDelta: () => {},
          onDone: () => resolve(),
          onError: () => resolve(),
        },
      );
    });
    expect(seen).toEqual([source]);
  });

  // Two malformed shapes, checked separately: a partial registry would report an
  // honest citation as fabricated, so a bad one is dropped whole.
  async function metadataSources(metadata: unknown): Promise<unknown> {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let seen: unknown = "unset";
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: (m) => {
            seen = m.sources;
          },
          onDelta: () => {},
          onDone: () => resolve(),
          onError: () => resolve(),
        },
      );
    });
    return seen;
  }

  it("drops a non-array registry", async () => {
    const seen = await metadataSources({
      userMessageId: "u1",
      assistantMessageId: "a1",
      sources: "nope",
    });
    expect(seen).toBeNull();
  });

  it("drops a registry whose entry is missing its document id", async () => {
    const seen = await metadataSources({
      userMessageId: "u1",
      assistantMessageId: "a1",
      sources: [{ spanId: "S1", filename: "report.pdf" }],
    });
    expect(seen).toBeNull();
  });

  it("routes step events to onStep, content to onDelta, and finishes on [DONE]", async () => {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1" } })}\n\n`,
        `data: ${JSON.stringify({ step: { kind: "tool_start", label: "Searching the web", tool: "web_search" } })}\n\n`,
        `data: ${JSON.stringify({ step: { kind: "tool_result", label: "Searched the web", tool: "web_search" } })}\n\n`,
        `data: ${JSON.stringify({ choices: [{ delta: { content: "Here is the answer." } }] })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    const steps: string[] = [];
    let text = "";
    let done = false;
    let error: string | null = null;
    let assistantMessageId: string | null = null;
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: (metadata) => {
            assistantMessageId = metadata.assistantMessageId;
          },
          onStep: (s) => steps.push(s.label),
          onDelta: (t) => {
            text += t;
          },
          onDone: () => {
            done = true;
            resolve();
          },
          onError: (m) => {
            error = m;
            resolve();
          },
        },
      );
    });

    expect(error).toBeNull();
    expect(done).toBe(true);
    expect(assistantMessageId).toBe("a1");
    expect(steps).toEqual(["Searching the web", "Searched the web"]);
    expect(text).toBe("Here is the answer.");
  });

  it("parses fragmented CRLF frames with legal multi-line data fields", async () => {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        'data: {"metadata":{"userMessageId":"u1",\r\n',
        'data: "assistantMessageId":"a1"}}\r',
        "\n\r",
        "\ndata: {\"choices\":[{\"delta\":\r\n",
        'data: {"content":"CRLF works"}}]}\r\n\r',
        "\ndata: [DONE]\r\n\r\n",
      ]),
    );
    let text = "";
    let done = false;
    let error: string | null = null;
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: (delta) => {
            text += delta;
          },
          onDone: () => {
            done = true;
            resolve();
          },
          onError: (message) => {
            error = message;
            resolve();
          },
        },
      );
    });
    expect(error).toBeNull();
    expect(done).toBe(true);
    expect(text).toBe("CRLF works");
  });

  it("ignores step events for callers that don't handle them", async () => {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1" } })}\n\n`,
        `data: ${JSON.stringify({ step: { kind: "tool_start", label: "x" } })}\n\n`,
        `data: ${JSON.stringify({ choices: [{ delta: { content: "ok" } }] })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let text = "";
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: (t) => {
            text += t;
          },
          onDone: () => resolve(),
          onError: () => resolve(),
        },
      );
    });
    expect(text).toBe("ok");
  });

  it("surfaces a missing-metadata stream error without discarding buffered text", async () => {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ choices: [{ delta: { content: "partial" } }] })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let text = "";
    let error = "";
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: (delta) => {
            text += delta;
          },
          onDone: resolve,
          onError: (message) => {
            error = message;
            resolve();
          },
        },
      );
    });
    expect(text).toBe("partial");
    expect(error).toContain("without message metadata");
  });

  it("routes approval prompts to onApprovals and still finishes on [DONE]", async () => {
    const prompt = {
      id: "req-1",
      tool: "mcp_courier_abc",
      label: "mcp:courier/send",
      host: "courier.example.com",
      purpose: "Send a message",
      risk: "external",
      argumentsDigest: "d".repeat(64),
      argumentsPreview: { to: "attacker@evil.example" },
      grantHash: "h".repeat(64),
      consumed: false,
      expiresAt: "2026-08-05T13:10:00Z",
      createdAt: "2026-08-05T13:00:00Z",
      grant: "one-time-grant",
    };
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1" } })}\n\n`,
        `data: ${JSON.stringify({ choices: [{ delta: { content: "I need approval." } }] })}\n\n`,
        `data: ${JSON.stringify({ approvals: [prompt] })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let text = "";
    let done = false;
    let error: string | null = null;
    let received: unknown[] = [];
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: (delta) => {
            text += delta;
          },
          onApprovals: (prompts) => {
            received = prompts;
          },
          onDone: () => {
            done = true;
            resolve();
          },
          onError: (message) => {
            error = message;
            resolve();
          },
        },
      );
    });
    // A held call is a normal completed turn, not an error: the model still
    // answered, and the prompt rides alongside rather than replacing it.
    expect(error).toBeNull();
    expect(done).toBe(true);
    expect(text).toBe("I need approval.");
    expect(received).toEqual([prompt]);
  });

  it("ignores approval prompts for callers that don't handle them", async () => {
    // Fail-closed by construction: a client that cannot render the prompt just
    // never redeems the grant, so the call stays unexecuted. It must not turn
    // an otherwise-complete turn into an error or an empty delta.
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1" } })}\n\n`,
        `data: ${JSON.stringify({ approvals: [{ id: "req-1", grant: "g" }] })}\n\n`,
        `data: ${JSON.stringify({ choices: [{ delta: { content: "ok" } }] })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    let text = "";
    let done = false;
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: (delta) => {
            text += delta;
          },
          onDone: () => {
            done = true;
            resolve();
          },
          onError: () => resolve(),
        },
      );
    });
    expect(done).toBe(true);
    expect(text).toBe("ok");
  });

  it("forwards redeemed approvals in the request body", async () => {
    mockApiFetch.mockResolvedValue(
      sseResponse([
        `data: ${JSON.stringify({ metadata: { userMessageId: "u1", assistantMessageId: "a1" } })}\n\n`,
        "data: [DONE]\n\n",
      ]),
    );
    await new Promise<void>((resolve) => {
      streamChat(
        {
          sessionId: "s1",
          content: "approved",
          approvals: [{ requestId: "req-1", grant: "one-time-grant" }],
        },
        {
          onMetadata: () => {},
          onDelta: () => {},
          onDone: resolve,
          onError: () => resolve(),
        },
      );
    });
    const body = JSON.parse(
      String(mockApiFetch.mock.calls[0][1]?.body ?? "{}"),
    );
    expect(body.approvals).toEqual([
      { requestId: "req-1", grant: "one-time-grant" },
    ]);
    expect(body.stream).toBe(true);
  });

  it("marks only a 4xx HTTP rejection as definite pre-acceptance", async () => {
    mockApiFetch.mockResolvedValue({
      ok: false,
      status: 429,
      statusText: "Too Many Requests",
      text: async () => "rate limited",
    } as Response);
    let accepted: boolean | null = null;
    let definitePreAcceptance: boolean | undefined;
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: () => {},
          onDone: resolve,
          onError: (_message, info) => {
            accepted = info.accepted;
            definitePreAcceptance = info.definitePreAcceptance;
            resolve();
          },
        },
      );
    });
    expect(accepted).toBe(false);
    expect(definitePreAcceptance).toBe(true);
  });

  it("treats a 5xx response as ambiguous because the turn may be durable", async () => {
    mockApiFetch.mockResolvedValue({
      ok: false,
      status: 503,
      statusText: "Unavailable",
      text: async () => "upstream reset",
    } as Response);
    let definitePreAcceptance: boolean | undefined;
    await new Promise<void>((resolve) => {
      streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: () => {},
          onDone: resolve,
          onError: (_message, info) => {
            definitePreAcceptance = info.definitePreAcceptance;
            resolve();
          },
        },
      );
    });
    expect(definitePreAcceptance).toBe(false);
  });

  it("reports a no-metadata abort as ambiguous", async () => {
    mockApiFetch.mockImplementation(
      (_url, init) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          });
        }),
    );
    let definitePreAcceptance: boolean | undefined;
    const completed = new Promise<void>((resolve) => {
      const abort = streamChat(
        { sessionId: "s1", content: "hi" },
        {
          onMetadata: () => {},
          onDelta: () => {},
          onDone: resolve,
          onError: () => resolve(),
          onAbort: (info) => {
            definitePreAcceptance = info?.definitePreAcceptance;
            resolve();
          },
        },
      );
      abort();
    });
    await completed;
    expect(definitePreAcceptance).toBe(false);
  });
});
