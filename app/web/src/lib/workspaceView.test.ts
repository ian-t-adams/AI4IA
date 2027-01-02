import { describe, expect, it } from "vitest";

import {
  canonicalHash,
  composerTaskFromHash,
  hashForView,
  mediaIdFromHash,
  viewFromHash,
  type WorkspaceView,
} from "./workspaceView";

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

  it("opens the Video task for a bare video link and keeps job links on their page", () => {
    const id = "ab".repeat(16);
    for (const hash of ["#/video", "#video", "#/Video/", "#/video?from=guide"]) {
      expect(viewFromHash(hash)).toBe("chat");
      expect(composerTaskFromHash(hash)).toBe("Video");
      expect(canonicalHash(hash)).toBe("");
    }
    for (const hash of [`#/video/${id}`, "#/video/not-an-id"]) {
      expect(viewFromHash(hash)).toBe("video");
      expect(composerTaskFromHash(hash)).toBeNull();
      expect(canonicalHash(hash)).toBeNull();
    }
  });

  it("rewrites only the legacy Studio address, to Build", () => {
    expect(canonicalHash("#/studio")).toBe("#/build");
    expect(canonicalHash("#/Studio/runs/abc")).toBe("#/build");
    for (const hash of ["", "#/build", "#/library", "#/avatars", `#/avatars/${"ab".repeat(16)}`, "#/settings", "#/decisions", "#/activity"]) {
      expect(canonicalHash(hash)).toBeNull();
      expect(composerTaskFromHash(hash)).toBeNull();
    }
  });
});
