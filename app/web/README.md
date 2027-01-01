# app/web — AI4IA Web

Next.js App Router frontend for chat, agents, workflows, voice, document library,
image and video creation, MCP server management, and the admin dashboard.

## Responsibilities

- Chat shell: sessions, streaming messages, responsive Conversation Inspector,
  catalog model controls, one authoritative prompt, governed agent/tool selection,
  document context, memory, usage, voice, and command affordances.
- Auth: runtime-selected dev or Entra/MSAL mode. The API remains the enforcement
  boundary; the web app only acquires and forwards tokens.
- Voice: feature-gated Voice Live over the API WebSocket relay. Provider/audio
  settings apply to the next connection; the API injects the selected agent or
  conversation prompt and governed tools.
- Library/media: cross-session document library, ingest status, sharing,
  annotations, save/forget memory actions, audio/video playback, and citation
  deep-links.
- Build: save agents, workflows and custom MCP connections. In tool-capable
  text chat, members can select image generation or video drafting directly
  or through an agent. **Review in Video** opens a draft without submitting.
- Memory: **Context > Memory > Automatic memory** controls automatic recall,
  saving and memory tools across conversations without deleting records.
- Admin: usage rollups and Azure Monitor resource panels, hidden from non-admins
  in the UI and enforced by the API, plus fixed-KQL operations/security panels
  with explicit source, freshness, partial, stale, and unavailable states.

## Local dev

Run from `app/web`, with the [API](../api/README.md#local-dev) on port 8080.

```powershell
npm ci
# First setup only; retain an existing local .env.local.
Copy-Item .env.example .env.local
npm run dev
```

Use the Node 22 range declared by `package.json`'s `engines.node` to match CI
and the production image. npm only warns about engine mismatches; it does not
prevent an unsupported local run. Corporate registry and dependency-junction
workarounds are documented in [AGENTS.md](../../AGENTS.md), not in the lockfile.

Run checks from this folder:

```powershell
npm run lint
npm test
npm run build
```

## Runtime configuration

### Interface system

The visual authority is [DESIGN.md](../../DESIGN.md). Theme colors, spacing,
type roles and control geometry live in `src/app/globals.css`; reusable buttons
(`.btn`), fields (`.field-control`), tabs (`.workspace-tab`), badges
(`.status-pill`) and feedback (`.ui-state`) live in `src/app/ui.css`.
Studio's existing `builderStyles.ts` exports adapt the same control tokens for
inline-style consumers. Decision's CSS module owns layout, not a second set of
button or field rules.

Selected navigation uses a neutral surface, weight and an accent underline;
filled accent buttons identify actions. Preserve the 44px control target,
theme-derived foregrounds, global keyboard focus, high-contrast theme and
font-scale reflow when extending these primitives. Loading, empty and unavailable
states stay distinct; styling must never change request or approval behavior.

### Server environment

The protected layout and page in `src/app/(protected)` and the `/api` proxy
read these server settings at runtime. The root layout stays auth-free so
404 and error routes can render. Do not use `NEXT_PUBLIC_*` for these gates.

| Var | Purpose |
| --- | --- |
| `WEB_AUTH_PROVIDER` | `dev` shares the configured development identity. `entra` shows a configuration error if required settings are missing. |
| `ENTRA_CLIENT_ID` / `ENTRA_TENANT_ID` / `ENTRA_API_SCOPE` | MSAL SPA settings (Entra mode) |
| `ENTRA_REDIRECT_URI` | Optional MSAL redirect URI; defaults to `window.location.origin` |
| `VOICE_LIVE_ENABLED` + `API_PUBLIC_URL` | Show ordinary Voice Live and connect directly to the API ingress, not the Next.js HTTP proxy. The API must also enable Voice Live with `AI4IA_SPEECH_TRANSPORT=apps_gateway`. |
| `VOICE_LIVE_TOOLS_ENABLED` | Offer the voice tools opt-in. Match `AI4IA_REALTIME_TOOLS_ENABLED` manually; `web.bicep` does not set it. |
| `AVATAR_LIVE_API_PUBLIC_URL` | Overrides ordinary voice even when empty. A valid app origin matching `API_BASE_URL` enables only the avatar relay without tools; invalid settings disable voice. |
| `AI4IA_ACTIVITY_ENABLED` | Show Activity and trace links. The API checks access separately. |
| `CHAT_PILOT_UI_ENABLED` | Show only the text chat pilot and restrict the proxy to pilot routes. |
| `CHAT_PILOT_API_ALLOWED_HOST` | Pilot only: internal Container Apps hostname matching the HTTPS `API_BASE_URL`. A mismatch returns 503 on allowed routes. |
| `DOCUMENT_LIBRARY_ENABLED` | Show the cross-session document library |
| `CUSTOM_TOOLS_ENABLED` | Show user MCP server management |
| `DEV_USER` | Dev-auth identity the proxy injects as `X-Dev-User` (dev only; dropped when unset) |
| `API_BASE_URL` | Backend base URL for the same-origin proxy (server-side only) |

Under a signed avatar profile, `GET /api/voice/live/config` reports
`avatarRequired: true`. The API requires exactly one avatar per session.

## Current gaps

- Exact proxy/APIM/provider stage percentiles depend on telemetry dimensions that
  are not available in every environment; unknown/freshness states are explicit.
