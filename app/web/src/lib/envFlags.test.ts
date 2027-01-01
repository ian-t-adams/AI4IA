import { afterEach, describe, expect, it, vi } from "vitest";

import { getCustomToolsConfig } from "./customToolsConfig";
import { parseEnabledFlag } from "./envFlags";
import { getLibraryConfig } from "./libraryConfig";
import { getVoiceLiveServerConfig } from "./voiceLiveConfig";

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("parseEnabledFlag", () => {
  it.each(["1", "true", "yes", "on", " true ", "TRUE"])(
    "accepts %j",
    (value) => expect(parseEnabledFlag(value)).toBe(true),
  );

  it.each([undefined, null, "", "0", "off", "false"])("rejects %j", (value) =>
    expect(parseEnabledFlag(value)).toBe(false),
  );
});

describe("server feature configs", () => {
  it("publishes only a matching canonical app relay for the separate avatar-only profile", () => {
    const origin = "https://api.synthetic.eastus2.azurecontainerapps.io";
    vi.stubEnv("API_BASE_URL", origin);
    vi.stubEnv("VOICE_LIVE_ENABLED", "false");
    vi.stubEnv("VOICE_LIVE_TOOLS_ENABLED", "true");
    vi.stubEnv("AVATAR_LIVE_API_PUBLIC_URL", undefined);
    expect(getVoiceLiveServerConfig().enabled).toBe(false);
    vi.stubEnv("AVATAR_LIVE_API_PUBLIC_URL", origin);
    expect(getVoiceLiveServerConfig()).toEqual({
      enabled: true, wsUrl: `${origin.replace("https:", "wss:")}/api/voice/live`,
      devUser: "", avatarRequired: true, toolsAvailable: false,
    });
    for (const bad of [origin + "/api", origin + "?key=test", origin.replace("https:", "http:"),
      "https://other.azurecontainerapps.io", "https://voice.azure-api.net"]) {
      vi.stubEnv("AVATAR_LIVE_API_PUBLIC_URL", bad);
      expect(getVoiceLiveServerConfig().enabled).toBe(false);
    }
  });

  it("applies the same whitespace-tolerant flag parsing", () => {
    vi.stubEnv("CUSTOM_TOOLS_ENABLED", " true ");
    vi.stubEnv("DOCUMENT_LIBRARY_ENABLED", " TRUE ");
    vi.stubEnv("VOICE_LIVE_ENABLED", " yes ");
    vi.stubEnv("VOICE_LIVE_TOOLS_ENABLED", " on ");
    vi.stubEnv("API_PUBLIC_URL", "https://api.example.test/");

    expect(getCustomToolsConfig().enabled).toBe(true);
    expect(getLibraryConfig().enabled).toBe(true);
    expect(getVoiceLiveServerConfig()).toMatchObject({
      enabled: true,
      toolsAvailable: true,
      wsUrl: "wss://api.example.test/api/voice/live",
    });
  });
});
