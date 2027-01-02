// Which workspace surface is on screen. The conversation is the default; the
// destinations (library, photo avatars, Build, Decisions, settings) are pages in
// the same shell, addressed by the URL hash so the browser's back/forward buttons
// and deep links work without a route change that would unmount the
// conversation (and any live voice session) behind them.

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

function slugFromHash(hash: string): string {
  return hash.replace(/^#\/?/, "").split(/[/?#]/, 1)[0]?.toLowerCase() ?? "";
}

// Video is created from the composer's Video task; `#/video` alone names that
// task, while `#/video/<id>` (or any other suffix) names one private job.
function isBareVideoHash(hash: string): boolean {
  return /^#\/?video\/?(?:[?#].*)?$/i.test(hash);
}

export function viewFromHash(hash: string): WorkspaceView {
  const slug = slugFromHash(hash);
  if (slug === "studio") return "studio";
  if (isBareVideoHash(hash)) return "chat";
  for (const [view, value] of Object.entries(VIEW_SLUGS)) {
    if (value === slug) return view as WorkspaceView;
  }
  return "chat";
}

// The address a legacy or task link should show once it has been followed:
// `#/studio` is Build, and `#/video` is the conversation with the Video task.
// Null when the hash is already canonical.
export function canonicalHash(hash: string): string | null {
  if (slugFromHash(hash) === "studio") return hashForView("studio");
  if (isBareVideoHash(hash)) return "";
  return null;
}

export function composerTaskFromHash(hash: string): "Video" | null {
  return isBareVideoHash(hash) ? "Video" : null;
}

export function hashForView(view: WorkspaceView): string {
  return view === "chat" ? "" : `#/${VIEW_SLUGS[view]}`;
}

export const VIEW_TITLES: Record<WorkspaceView, string> = {
  chat: "Conversation",
  library: "Library",
  avatars: "Photo avatars",
  video: "Private video",
  studio: "Build",
  decisions: "Decisions",
  settings: "Settings",
  activity: "Activity",
};
