// Which workspace surface is on screen. The conversation is the default; the
// destinations (document library, photo avatars, the agents & workflows studio,
// Decisions, settings) are pages in the same shell, addressed by the URL hash so the
// browser's back/forward buttons and deep links work without a route change
// that would unmount the conversation (and any live voice session) behind them.

export type WorkspaceView = "chat" | "library" | "avatars" | "video" | "studio" | "decisions" | "settings" | "activity";

const VIEW_SLUGS: Record<Exclude<WorkspaceView, "chat">, string> = {
  library: "library",
  avatars: "avatars",
  video: "video",
  studio: "build",
  decisions: "decisions",
  settings: "settings",
  activity: "activity",
};

export function mediaIdFromHash(hash: string): string | null {
  return /^#\/(?:video|avatars)\/([a-f0-9]{32})$/.exec(hash)?.[1] ?? null;
}

export function viewFromHash(hash: string): WorkspaceView {
  const slug = hash.replace(/^#\/?/, "").split(/[/?#]/, 1)[0]?.toLowerCase() ?? "";
  if (slug === "studio") return "studio";
  for (const [view, value] of Object.entries(VIEW_SLUGS)) {
    if (value === slug) return view as WorkspaceView;
  }
  return "chat";
}

export function hashForView(view: WorkspaceView): string {
  return view === "chat" ? "" : `#/${VIEW_SLUGS[view]}`;
}

export const VIEW_TITLES: Record<WorkspaceView, string> = {
  chat: "Conversation",
  library: "Document library",
  avatars: "Photo avatars",
  video: "Private video",
  studio: "Build",
  decisions: "Decisions",
  settings: "Settings",
  activity: "Activity",
};
