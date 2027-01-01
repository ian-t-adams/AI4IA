import { describe, expect, it } from "vitest";

import { hashForView, mediaIdFromHash, viewFromHash, type WorkspaceView } from "./workspaceView";

describe("workspace view routing", () => {
  it("round-trips every destination through the URL hash", () => {
    const views: WorkspaceView[] = ["chat", "library", "avatars", "studio", "decisions", "settings"];
    for (const view of views) {
      expect(viewFromHash(hashForView(view))).toBe(view);
    }
    expect(hashForView("chat")).toBe("");
    expect(hashForView("avatars")).toBe("#/avatars");
    expect(hashForView("decisions")).toBe("#/decisions");
    expect(hashForView("studio")).toBe("#/build");
  });

  it("accepts the short and slash forms, case-insensitively, ignoring any tail", () => {
    expect(viewFromHash("#avatars")).toBe("avatars");
    expect(viewFromHash("#/Library")).toBe("library");
    expect(viewFromHash("#/Decisions")).toBe("decisions");
    expect(viewFromHash("#/studio/runs/abc")).toBe("studio");
    expect(viewFromHash("#/Build/runs/abc")).toBe("studio");
    expect(viewFromHash("#/settings?tab=appearance")).toBe("settings");
  });

  it("falls back to the conversation for anything it does not know", () => {
    for (const hash of ["", "#", "#/", "#/admin", "#chat", "#/avatarsX", "#/../settings"]) {
      expect(viewFromHash(hash)).toBe("chat");
    }
  });

  it("treats only exact media references as app IDs", () => {
    const id = "ab".repeat(16);
    expect(viewFromHash(`#/video/${id}`)).toBe("video");
    for (const slug of ["avatars", "video"]) {
      expect(mediaIdFromHash(`#/${slug}/${id}`)).toBe(id);
      for (const value of ["..", id.toUpperCase(), `${id}?x=1`, `${id}/content`, `${id}%2f`]) {
        expect(mediaIdFromHash(`#/${slug}/${value}`)).toBeNull();
      }
    }
    expect(mediaIdFromHash(`#/chat/${id}`)).toBeNull();
  });
});
