"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as api from "@/lib/api";
import { MODEL_CATEGORY_HELP } from "@/lib/modelHelp";
import type { AgentSummary, ModelEntry, UserAgent } from "@/lib/types";
import {
  ATTACHABLE_TOOLS,
  MAX_DESCRIPTION_LEN,
  MAX_DISPLAY_NAME_LEN,
  MAX_LINKS,
  MAX_SYSTEM_PROMPT_LEN,
  MAX_TOOLS,
  nameError,
  suggestedStudioName,
} from "@/lib/studio";
import {
  approvalPosture,
  attachableMcpTools,
  attachableToolApprovalPosture,
  healthBadge,
  isMcpToolName,
  parseMcpToolName,
  quarantineReason,
  type AttachableMcpTool,
  type UserMcpServer,
} from "@/lib/customTools";
import { BUILT_IN_TOOL_HELP, TOOL_LABELS, toolRiskSummary } from "@/lib/toolHelp";
import { HelpTooltip } from "./HelpTooltip";
import {
  formatContextWindow,
  groupConversationalModels,
  ModelCategoryNote,
} from "./ModelPicker";
import { Pill } from "./Pill";
import { PublicationControls } from "./PublicationControls";
import { useStudioDraft } from "./useStudioDraft";
import { useOptionalCurrentOwner } from "./MemoryPreferenceProvider";
import {
  checkRow,
  fieldset,
  inputStyle,
  labelStyle,
  primaryBtn,
  secondaryBtn,
} from "./builderStyles";

// Friendly names for the attachable tools (the registry uses snake_case ids).
interface AgentForm {
  name: string;
  displayName: string;
  description: string;
  systemPrompt: string;
  defaultModel: string; // "" = session default
  tools: string[];
  links: string[];
  enabled: boolean;
}

const ACCOUNT_CHANGED = "The signed-in account changed. Wait for your agents to reload, then try again.";

function blankForm(): AgentForm {
  return {
    name: "",
    displayName: "",
    description: "",
    systemPrompt: "",
    defaultModel: "",
    tools: [],
    links: [],
    enabled: true,
  };
}

function formFrom(a: UserAgent): AgentForm {
  return {
    name: a.name,
    displayName: a.displayName,
    description: a.description,
    systemPrompt: a.systemPrompt,
    defaultModel: a.defaultModel ?? "",
    tools: [...a.tools],
    links: [...a.links],
    enabled: a.enabled,
  };
}

export function AgentBuilder({
  agents,
  models,
  customToolsEnabled = false,
  onChanged,
  onTry,
  tryDisabledReason,
}: {
  agents: AgentSummary[];
  models: ModelEntry[];
  customToolsEnabled?: boolean;
  onChanged: () => Promise<void>;
  onTry?: (name: string) => void;
  tryDisabledReason?: string | null;
}) {
  const [mine, setMine] = useState<UserAgent[]>([]);
  const [mcpServers, setMcpServers] = useState<UserMcpServer[]>([]);
  const [officialMcpServers, setOfficialMcpServers] = useState<UserMcpServer[]>(
    [],
  );
  const [editing, setEditing] = useState<string | null>(null); // name, or null = new
  const [savedAgent, setSavedAgent] = useState<UserAgent | null>(null);
  const [form, setForm] = useState<AgentForm>(blankForm);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [listUnavailable, setListUnavailable] = useState(false);
  const [toolError, setToolError] = useState<string | null>(null);
  const [officialToolError, setOfficialToolError] = useState<string | null>(null);
  const [mediaTools, setMediaTools] = useState<string[] | null>([]);
  const nameInput = useRef<HTMLInputElement>(null);
  const instructionsInput = useRef<HTMLTextAreaElement>(null);
  const dirty = JSON.stringify(form) !== JSON.stringify(savedAgent ? formFrom(savedAgent) : blankForm());
  const confirmDiscard = useStudioDraft(dirty, busy);
  // Agents belong to the signed-in owner. An account change can't be blocked
  // by a confirmation, so the previous owner's list, selection and draft are
  // cleared before the next render shows them, and late responses are ignored.
  // Outside an owner-scoped provider the key is undefined and never changes.
  const ownerScope = useOptionalCurrentOwner();
  const ownerKey = ownerScope?.key;
  const signedOut = ownerKey === null;
  const [scopedOwner, setScopedOwner] = useState(ownerKey);
  if (scopedOwner !== ownerKey) {
    setScopedOwner(ownerKey);
    setMine([]);
    setMcpServers([]);
    setOfficialMcpServers([]);
    setEditing(null);
    setSavedAgent(null);
    setForm(blankForm());
    setBusy(false);
    setError(null);
    setToolError(null);
    setOfficialToolError(null);
    setMediaTools([]);
    setListUnavailable(false);
    setLoading(true);
    setNotice(dirty ? "Unsaved agent changes were cleared because the signed-in account changed." : null);
  }
  const ownerGeneration = useRef(0);
  useLayoutEffect(() => {
    ownerGeneration.current += 1;
  }, [ownerKey]);
  // The external account can change before the provider re-renders, so the
  // rendered owner's live check runs too; the generation also rejects A→B→A.
  const isCurrentOwner = useCallback(
    (generation: number) => ownerGeneration.current === generation && (ownerScope?.isCurrent() ?? true),
    [ownerScope],
  );
  useEffect(() => {
    if (signedOut) return;
    const generation = ownerGeneration.current;
    api.getToolCatalog().then(({ tools }) => {
      if (isCurrentOwner(generation)) {
        setMediaTools(tools.filter((t) => t.available && t.selectable).map((t) => t.name));
      }
    }, () => {
      if (isCurrentOwner(generation)) setMediaTools(null);
    });
  }, [isCurrentOwner, ownerKey, signedOut]);
  const newName = form.name || suggestedStudioName(form.displayName, [...agents, ...mine].map((a) => a.name), "agent");
  const tryUnavailable = tryDisabledReason || (error || listUnavailable
    ? "Resolve the save or refresh error above, then save again before trying this agent."
    : null);

  const groupedModels = useMemo(
    () => groupConversationalModels(models),
    [models],
  );
  const selectedModel = useMemo(
    () => models.find((m) => m.id === form.defaultModel) ?? null,
    [models, form.defaultModel],
  );
  const modelNoteId = useId();
  const modelCategoryHelp = selectedModel?.category
    ? MODEL_CATEGORY_HELP[selectedModel.category]
    : undefined;
  const linkOptions = useMemo(
    () => agents.filter((a) => a.name !== form.name),
    [agents, form.name],
  );
  // Names of the signed-in user's own agents, so the "Delegate to" list can
  // distinguish an agent you authored from a pre-created one shared by an
  // administrator (both are valid delegation targets, but only "yours" can be
  // edited/deleted from this picker).
  const myAgentNames = useMemo(() => new Set(mine.map((m) => m.name)), [mine]);
  // Attachable MCP tools grouped by server (only when the feature is on). Each
  // carries its namespaced name + governance posture so the user understands the
  // stance before attaching.
  // Official (curated, APIM-fronted) tools first, then the caller's BYO tools.
  // Official servers win a name collision (mirrors the backend merge), and BYO is
  // only surfaced when the custom-tools feature is on; the official plane stands
  // on its own otherwise. Each carries its namespaced name + governance posture so
  // the user understands the stance before attaching.
  const mcpTools = useMemo(() => {
    const official = attachableMcpTools(officialMcpServers, { official: true });
    const officialNames = new Set(officialMcpServers.map((s) => s.name));
    const byo = customToolsEnabled
      ? attachableMcpTools(mcpServers.filter((s) => !officialNames.has(s.name)))
      : [];
    return [...official, ...byo];
  }, [officialMcpServers, mcpServers, customToolsEnabled]);
  const mcpByServer = useMemo(() => groupByServer(mcpTools), [mcpTools]);
  // Server records keyed by name so a group can surface its health/quarantine badge.
  // Official records override BYO on a name clash so the surviving group's health shows.
  const mcpServerByName = useMemo(
    () => new Map([...mcpServers, ...officialMcpServers].map((s) => [s.name, s])),
    [mcpServers, officialMcpServers],
  );
  // MCP tools still attached to this agent whose server/tool no longer exists, so
  // the user can detach them even though there's no checkbox to render otherwise.
  const orphanMcpTools = useMemo(() => {
    const known = new Set(mcpTools.map((t) => t.namespacedName));
    return form.tools.filter((t) => isMcpToolName(t) && !known.has(t));
  }, [form.tools, mcpTools]);
  const unavailableBuiltinTools = useMemo(() => {
    const attachable = new Set<string>(ATTACHABLE_TOOLS);
    return form.tools.filter((tool) => !isMcpToolName(tool) && !attachable.has(tool));
  }, [form.tools]);

  const refreshMine = useCallback(async (failurePrefix = "") => {
    const generation = ownerGeneration.current;
    if (!isCurrentOwner(generation)) return;
    try {
      const list = await api.listMyAgents();
      if (!isCurrentOwner(generation)) return;
      setMine(list);
      setListUnavailable(false);
    } catch (e) {
      if (!isCurrentOwner(generation)) return;
      setListUnavailable(true);
      setError(`${failurePrefix}${(e as Error).message}`);
    } finally {
      if (isCurrentOwner(generation)) setLoading(false);
    }
  }, [isCurrentOwner]);

  const refreshMcp = useCallback(async () => {
    if (!customToolsEnabled) return;
    const generation = ownerGeneration.current;
    if (!isCurrentOwner(generation)) return;
    try {
      const servers = await api.listMcpServers();
      if (!isCurrentOwner(generation)) return;
      setMcpServers(servers);
      setToolError(null);
    } catch {
      if (!isCurrentOwner(generation)) return;
      setToolError("Custom tools could not be loaded. Existing selections are retained; reopen this editor to retry.");
    }
  }, [customToolsEnabled, isCurrentOwner]);

  const refreshOfficialMcp = useCallback(async () => {
    const generation = ownerGeneration.current;
    if (!isCurrentOwner(generation)) return;
    try {
      const servers = await api.listOfficialMcpServers();
      if (!isCurrentOwner(generation)) return;
      setOfficialMcpServers(servers);
      setOfficialToolError(null);
    } catch {
      if (!isCurrentOwner(generation)) return;
      setOfficialToolError("Official tools could not be loaded. Existing selections are retained; reopen this editor to retry.");
    }
  }, [isCurrentOwner]);

  useEffect(() => {
    if (signedOut) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch on mount and owner change; setState only runs after the awaited call resolves
    void refreshMine();
  }, [refreshMine, signedOut, ownerKey]);

  useEffect(() => {
    if (signedOut) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch that also re-runs when `customToolsEnabled` flips or the owner changes; kept separate from the other refreshes so toggling it doesn't re-fetch unrelated data
    void refreshMcp();
  }, [refreshMcp, signedOut, ownerKey]);

  useEffect(() => {
    if (signedOut) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- async fetch on mount and owner change; setState only runs after the awaited call resolves
    void refreshOfficialMcp();
  }, [refreshOfficialMcp, signedOut, ownerKey]);

  const startNew = useCallback(() => {
    setEditing(null);
    setSavedAgent(null);
    setForm(blankForm());
    setError(null);
    setNotice(null);
    instructionsInput.current?.focus();
  }, []);

  const startEdit = useCallback((a: UserAgent) => {
    setEditing(a.name);
    setSavedAgent(a);
    setForm(formFrom(a));
    setError(null);
    setNotice(null);
  }, []);

  const toggleIn = useCallback(
    (key: "tools" | "links", value: string) =>
      setForm((f) => {
        const has = f[key].includes(value);
        return { ...f, [key]: has ? f[key].filter((x) => x !== value) : [...f[key], value] };
      }),
    [],
  );

  const submit = useCallback(async () => {
    setError(null);
    setNotice(null);
    if (!editing) {
      if (!form.displayName.trim()) {
        setError("Agent name is required.");
        nameInput.current?.focus();
        return;
      }
      const ne = nameError(newName);
      if (ne) {
        setError(ne);
        return;
      }
    }
    if (!form.systemPrompt.trim()) {
      setError("Instructions are required. Describe what this agent should do.");
      instructionsInput.current?.focus();
      return;
    }
    const body = {
      displayName: form.displayName || null,
      description: form.description,
      systemPrompt: form.systemPrompt,
      defaultModel: form.defaultModel || null,
      tools: form.tools,
      links: form.links,
      enabled: form.enabled,
    };
    const generation = ownerGeneration.current;
    if (!isCurrentOwner(generation)) {
      setError(ACCOUNT_CHANGED);
      return;
    }
    setBusy(true);
    try {
      const saved = editing
        ? await api.updateAgent(editing, { ...body, expectedRevision: savedAgent?.revision })
        : await api.createAgent({ name: newName, ...body });
      if (!isCurrentOwner(generation)) return;
      setSavedAgent(saved);
      setEditing(saved.name);
      setForm(formFrom(saved)); // reflect server-sanitized links
      setNotice(`Saved. Use @${saved.name} in a chat or select it in a workflow.`);
      await refreshMine();
      if (!isCurrentOwner(generation)) return;
      await onChanged(); // keep the @-mention menu + link pickers fresh
    } catch (e) {
      if (isCurrentOwner(generation)) setError((e as Error).message);
    } finally {
      if (isCurrentOwner(generation)) setBusy(false);
    }
  }, [editing, form, newName, savedAgent, refreshMine, onChanged, isCurrentOwner]);

  const remove = useCallback(
    async (name: string) => {
      const generation = ownerGeneration.current;
      const label = mine.find((agent) => agent.name === name)?.displayName || name;
      if (!isCurrentOwner(generation)) {
        setError(ACCOUNT_CHANGED);
        return;
      }
      if (!window.confirm(`Permanently delete agent "${label}"? This can't be undone.`)) return;
      // The account may have changed while the confirmation was open.
      if (!isCurrentOwner(generation)) {
        setError(ACCOUNT_CHANGED);
        return;
      }
      setBusy(true);
      setError(null);
      let deleted = false;
      try {
        await api.deleteAgent(name);
        deleted = true;
        if (!isCurrentOwner(generation)) return;
        setMine((current) => current.filter((agent) => agent.name !== name));
        if (editing === name) startNew();
        setNotice(`Deleted "${label}".`);
        await refreshMine("Agent deleted, but refreshing your saved agents failed: ");
        if (!isCurrentOwner(generation)) return;
        await onChanged();
      } catch (e) {
        if (isCurrentOwner(generation)) {
          setError(`${deleted ? "Agent deleted, but refreshing available agents failed: " : ""}${(e as Error).message}`);
        }
      } finally {
        if (isCurrentOwner(generation)) {
          if (deleted) setMine((current) => current.filter((agent) => agent.name !== name));
          setBusy(false);
        }
      }
    },
    [editing, mine, refreshMine, onChanged, startNew, isCurrentOwner],
  );

  return (
    <div className={`studio-pane agent-builder${!loading && !listUnavailable && mine.length === 0 ? " agent-builder-empty" : ""}`}>
      {(loading || listUnavailable || mine.length > 0) && (
      <div className="studio-list">
        <button onClick={() => { if (confirmDiscard()) startNew(); }} disabled={busy || loading} style={secondaryBtn}>
          New agent
        </button>
        <h3 className="studio-list-heading">Your agents</h3>
        <ul className="studio-list-scroll">
          {loading && <li role="status">{signedOut ? "Sign in to load your agents." : "Loading your agents..."}</li>}
          {listUnavailable && <li role="status">Your agents could not be loaded. <button onClick={() => { setError(null); void refreshMine(); }} style={secondaryBtn}>Retry</button></li>}
          {mine.map((a) => (
            <li key={a.id} className="studio-list-row">
              <button
                className="studio-list-select"
                onClick={() => { if (editing !== a.name && confirmDiscard()) startEdit(a); }}
                disabled={busy}
                aria-current={editing === a.name ? "true" : undefined}
              >
                {a.displayName || a.name}
                {!a.enabled && <span style={{ color: "var(--fg-muted)" }}> (off)</span>}
              </button>
              <button
                className="studio-list-delete"
                onClick={() => remove(a.name)}
                disabled={busy}
                aria-label={`Delete ${a.name}`}
                title="Delete"
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      </div>
      )}

      <fieldset className="studio-workpanel studio-form" disabled={busy}>
        <div className="studio-editor-header">
          <div>
            <h3>{editing ? `Edit ${savedAgent?.displayName || editing}` : "Create an agent"}</h3>
            <p className="studio-help">Describe the help you want, give it a name, and save. You can try it in chat next.</p>
          </div>
          <button onClick={submit} disabled={busy || loading} style={primaryBtn}>
            {busy ? "Saving…" : editing ? "Save changes" : "Create agent"}
          </button>
          {!editing && dirty && !loading && !listUnavailable && mine.length === 0 && (
            <button onClick={() => { if (confirmDiscard()) startNew(); }} style={secondaryBtn}>
              Start over
            </button>
          )}
          {error && <p role="alert" className="studio-alert">{error}</p>}
          <p role="status" className="studio-save-status">{busy ? "Saving your agent..." : dirty ? "Unsaved changes" : notice || (savedAgent ? "Saved" : "Only the task and name are required.")}</p>
        </div>

        <div>
          <label style={labelStyle} htmlFor="ag-sys">What should this agent do?</label>
          <textarea
            id="ag-sys"
            ref={instructionsInput}
            value={form.systemPrompt}
            maxLength={MAX_SYSTEM_PROMPT_LEN}
            rows={5}
            placeholder="e.g. Turn my meeting notes into a short summary, decisions, and next steps. Ask when an owner or deadline is missing."
            onChange={(e) => setForm((f) => ({ ...f, systemPrompt: e.target.value }))}
            style={{ ...inputStyle, resize: "vertical" }}
          />
        </div>

        <div>
          <label style={labelStyle} htmlFor="ag-display">Agent name</label>
          <input
            id="ag-display"
            ref={nameInput}
            value={form.displayName}
            maxLength={MAX_DISPLAY_NAME_LEN}
            placeholder="e.g. Notes helper"
            onChange={(e) => setForm((f) => ({ ...f, displayName: e.target.value }))}
            style={inputStyle}
          />
        </div>

        <p className="studio-help">
          {form.defaultModel
            ? `Preferred model: ${selectedModel?.displayName || `${form.defaultModel} (unavailable)`}. Your chat's chosen model takes priority.`
            : "Uses your chat's chosen model."}{" "}
          {form.tools.length === 0 ? "No extra tools selected." : `${form.tools.length} tools selected.`} Optional choices are below.
        </p>

        {savedAgent && onTry && (
          <div className="agent-try">
            <button
              onClick={() => { if (!dirty && savedAgent.enabled && !tryUnavailable) onTry(savedAgent.name); }}
              disabled={busy || dirty || !savedAgent.enabled || !!tryUnavailable}
              aria-describedby="ag-try-help"
              style={secondaryBtn}
            >
              Try it in chat
            </button>
            <p id="ag-try-help" className="studio-help">
              {dirty ? "Save your changes before trying this version."
                : !savedAgent.enabled ? "Enable and save this agent before trying it."
                : tryUnavailable || "Adds this agent's @mention to your current chat draft. Nothing is sent until you press Send."}
            </p>
          </div>
        )}

        <details className="studio-details">
          <summary>Tools <span>({form.tools.length} selected, optional)</span></summary>
          <p className="studio-help">Choose capabilities this agent may use. Selecting a tool does not approve its execution.</p>
          {toolError && <p role="alert" className="studio-alert">{toolError}</p>}
          {officialToolError && <p role="alert" className="studio-alert">{officialToolError}</p>}
          {mediaTools === null && <p role="alert" className="studio-alert">
            Media tools could not be checked. Reopen this editor to retry.
          </p>}
        <fieldset style={fieldset}>
          <legend style={labelStyle}>Tools (max {MAX_TOOLS})</legend>
          {ATTACHABLE_TOOLS.map((t) => {
            const unavailable = (t === "generate_image" || t === "draft_video") &&
              (!mediaTools?.includes(t) || selectedModel?.supportsTools === false);
            if (unavailable && !form.tools.includes(t)) return null;
            const help = BUILT_IN_TOOL_HELP[t];
            const label = TOOL_LABELS[t] ?? t;
            const inputId = `ag-tool-${t}`;
            return (
              // A HelpTooltip renders its own button; nesting it inside a
              // <label> would fold its "Help: …" text into the checkbox's
              // accessible name (or, without an override, into a single
              // ambiguous name shared by two interactive controls). Keep the
              // tooltip as a sibling of a narrow <label htmlFor> instead.
              <span key={t} style={checkRow}>
                <input type="checkbox" id={inputId} checked={form.tools.includes(t)} onChange={() => toggleIn("tools", t)} />
                <label htmlFor={inputId}>{label}{unavailable ? " (unavailable, uncheck to remove)" : ""}</label>
                {help && (
                  <HelpTooltip label={label} size="sm">
                    {help.what} {help.when} {help.tradeoffs}{" "}
                    {toolRiskSummary(help.risk)}
                  </HelpTooltip>
                )}
              </span>
            );
          })}
          {unavailableBuiltinTools.length > 0 && (
            <div className="studio-unavailable-tools" role="group" aria-label="Unavailable saved tools">
              <strong>Unavailable saved tools</strong>
              <p className="studio-help">
                These saved tools can’t be selected for new agents. Remove them here before
                saving; the saved agent is unchanged until you save.
              </p>
              {unavailableBuiltinTools.map((tool) => (
                <div key={tool} style={checkRow}>
                  <code>{tool}</code>
                  <button
                    type="button"
                    aria-label={`Remove unavailable tool ${tool}`}
                    onClick={() => toggleIn("tools", tool)}
                    style={secondaryBtn}
                  >
                    Remove
                  </button>
                </div>
              ))}
            </div>
          )}
        </fieldset>

        {(customToolsEnabled || mcpByServer.length > 0 || orphanMcpTools.length > 0) && (
          <fieldset style={fieldset}>
            <legend style={labelStyle}>MCP tools</legend>
            {!toolError && !officialToolError && mcpByServer.length === 0 && orphanMcpTools.length === 0 && (
              <p style={{ ...labelStyle, margin: 0 }}>
                No MCP tools yet. Register a server in the Custom tools tab, then its
                tools appear here to attach.
              </p>
            )}
            {mcpByServer.map((g, gi) => {
              const serverRec = mcpServerByName.get(g.serverName);
              const health = serverRec ? healthBadge(serverRec) : null;
              const quarantineMsg = serverRec ? quarantineReason(serverRec) : null;
              const quarantined = health?.status === "quarantined";
              const posture = approvalPosture({
                trusted: g.trusted,
                host: g.host,
                blocking: !g.enabled ? "disabled" : quarantined ? "quarantined" : null,
              });
              return (
                <div key={g.serverName} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: "0.82em" }}>
                      {g.serverDisplayName}
                      {!g.enabled && <span style={{ color: "var(--fg-muted)" }}> (server off)</span>}
                    </strong>
                    {health && health.tone !== "ok" && (
                      <Pill
                        label={health.label}
                        tone={health.tone}
                        detail={health.detail}
                        helpLabel={`Health: ${health.label}`}
                      />
                    )}
                    {g.official ? (
                      <Pill
                        label="official · curated"
                        tone="ok"
                        detail="Curated for discovery and reached through the MCP APIM front door. Invocation is governed separately; the default interactive policy holds external or destructive calls for exact-call approval."
                        helpLabel="Official server"
                      />
                    ) : (
                      <Pill
                        label={posture.label}
                        tone={posture.requiresApproval ? "muted" : "ok"}
                        detail={posture.detail}
                        helpLabel="Approval posture"
                      />
                    )}
                  </div>
                  {quarantineMsg && (
                    <p role="alert" style={{ color: "var(--danger)", fontSize: "0.75em", margin: 0 }}>
                      {quarantineMsg}
                    </p>
                  )}
                  {g.tools.map((t, ti) => {
                    // Index-based, not name-derived: a discovered tool name can
                    // contain whitespace or (across servers/tools) collide, and
                    // an id built from it wouldn't be a stable/unique DOM token.
                    const mcpInputId = `ag-mcp-${gi}-${ti}`;
                    // Folds in the server's disabled/quarantined state, not
                    // just the tool's own standing override — an attachable tool
                    // is still "unavailable" if its server
                    // is off or quarantined, and the status word + tooltip
                    // below must say so, not just the persistent posture
                    // pill above.
                    const approval = attachableToolApprovalPosture(t, quarantined);
                    return (
                      <span key={t.namespacedName} style={checkRow}>
                        <input
                          type="checkbox"
                          id={mcpInputId}
                          checked={form.tools.includes(t.namespacedName)}
                          onChange={() => toggleIn("tools", t.namespacedName)}
                        />
                        <label htmlFor={mcpInputId}>{t.toolName}</label>
                        {t.description && (
                          <HelpTooltip label={t.toolName} size="sm">
                            {t.description}
                          </HelpTooltip>
                        )}
                        <span
                          style={{
                            fontSize: "0.72em",
                            color: approval.requiresApproval ? "var(--fg-muted)" : "var(--success)",
                          }}
                        >
                          {approval.requiresApproval
                            ? !t.enabled || quarantined
                              ? "· unavailable"
                              : "· withheld"
                            : "· attachable"}
                        </span>
                        {/* Standing discovery posture needs its enabling path
                            explained without implying that attachment replaces
                            interactive invocation approval. */}
                        {approval.requiresApproval && (
                          <HelpTooltip label={`${t.toolName} approval`} size="sm">
                            {approval.detail}
                          </HelpTooltip>
                        )}
                      </span>
                    );
                  })}
                </div>
              );
            })}
            {orphanMcpTools.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <strong style={{ fontSize: "0.82em", color: "var(--fg-muted)" }}>
                  {toolError || officialToolError ? "Previously selected tools (availability unknown)" : "Unavailable (server removed)"}
                </strong>
                {orphanMcpTools.map((name) => {
                  const parsed = parseMcpToolName(name);
                  return (
                    <label key={name} style={{ ...checkRow, color: "var(--fg-muted)" }}>
                      <input
                        type="checkbox"
                        checked
                        onChange={() => toggleIn("tools", name)}
                      />
                      {parsed ? `${parsed.server} / ${parsed.tool}` : name}
                    </label>
                  );
                })}
              </div>
            )}
          </fieldset>
        )}
        </details>

        <details className="studio-details">
          <summary>Delegation <span>({form.links.length} linked agents, optional)</span></summary>
        <fieldset style={fieldset} aria-label={`Delegate to (links, max ${MAX_LINKS})`}>
          <legend style={labelStyle}>
            Delegate to (links, max {MAX_LINKS}){" "}
            <HelpTooltip label="Delegate to (links)" size="sm">
              Lets this agent hand off part of a conversation to another agent by name (e.g.
              &ldquo;ask the Research agent to&hellip;&rdquo;). Linking an agent only makes it
              available to delegate to &mdash; it does not run automatically and does not give
              this agent the linked agent&apos;s tools directly.
            </HelpTooltip>
          </legend>
          {linkOptions.length === 0 && (
            <p style={{ ...labelStyle, margin: 0 }}>No other agents to link.</p>
          )}
          {linkOptions.map((a, li) => {
            // Index-based: an agent's @mention name is validated whitespace-free
            // today, but deriving the id from it is still one data-shape change
            // away from a collision — an index is unconditionally unique.
            const linkInputId = `ag-link-${li}`;
            return (
              <span key={a.name} style={checkRow}>
                <input
                  type="checkbox"
                  id={linkInputId}
                  checked={form.links.includes(a.name)}
                  onChange={() => toggleIn("links", a.name)}
                />
                <label htmlFor={linkInputId}>{a.displayName || a.name}</label>
                <span style={{ fontSize: "0.72em", color: "var(--fg-muted)" }}>
                  {myAgentNames.has(a.name) ? "· yours" : "· pre-created"}
                </span>
                {a.description && (
                  <HelpTooltip label={a.displayName || a.name} size="sm">
                    {a.description}
                  </HelpTooltip>
                )}
              </span>
            );
          })}
        </fieldset>
        </details>

        <details className="studio-details">
          <summary>Agent settings <span>Model, description, ID and availability</span></summary>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <label style={{ ...labelStyle, marginBottom: 0 }} htmlFor="ag-model">
                Preferred model
              </label>
              <HelpTooltip label="Preferred model" size="sm">
                A fallback only, used when a conversation has no model chosen
                yet. An explicit chat-header pick or the session&apos;s current
                model both take priority over this. Leave as &quot;Session
                default&quot; to defer to the model chosen in chat.
              </HelpTooltip>
            </div>
            <select
              id="ag-model"
              value={form.defaultModel}
              onChange={(e) => setForm((f) => ({ ...f, defaultModel: e.target.value }))}
              style={inputStyle}
              aria-describedby={modelCategoryHelp ? modelNoteId : undefined}
            >
              <option value="">Session default</option>
              {form.defaultModel && !selectedModel && (
                <option value={form.defaultModel}>{form.defaultModel} (unavailable)</option>
              )}
              {Object.entries(groupedModels).map(([category, entries]) => (
                <optgroup key={category} label={category}>
                  {entries.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.displayName}
                      {m.contextWindow != null ? ` — ${formatContextWindow(m.contextWindow)} ctx` : ""}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            <ModelCategoryNote id={modelNoteId} category={selectedModel?.category} />
          </div>
          <div>
            <label style={labelStyle} htmlFor="ag-desc">Description</label>
            <input id="ag-desc" value={form.description} maxLength={MAX_DESCRIPTION_LEN}
              onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))} style={inputStyle} />
          </div>
          <div>
            <label style={labelStyle} htmlFor="ag-name">Name (@mention)</label>
            <input id="ag-name" value={editing ? form.name : newName} disabled={!!editing}
              onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} style={inputStyle} />
            <p className="studio-help">Stable ID used by @mentions and workflows. Suggested from the name for new agents; saved IDs never change.</p>
          </div>
        <label style={{ ...checkRow, fontSize: "0.9em" }}>
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(e) => setForm((f) => ({ ...f, enabled: e.target.checked }))}
          />
          Enabled
        </label>
        </details>
        <PublicationControls
          kind="agent"
          saved={savedAgent}
          ownerId={mine[0]?.userId}
          dirty={savedAgent === null || JSON.stringify(form) !== JSON.stringify(formFrom(savedAgent))}
          busy={busy}
          models={models}
          defaultModelId={savedAgent?.defaultModel}
        />
      </fieldset>
    </div>
  );
}

interface McpServerGroup {
  serverName: string;
  serverDisplayName: string;
  trusted: boolean;
  enabled: boolean;
  host: string;
  official: boolean;
  tools: AttachableMcpTool[];
}

// Groups flat attachable MCP tools by their server, preserving first-seen order so
// the builder can render one posture badge + a tool checklist per server.
function groupByServer(tools: AttachableMcpTool[]): McpServerGroup[] {
  const order: string[] = [];
  const byName = new Map<string, McpServerGroup>();
  for (const t of tools) {
    let g = byName.get(t.serverName);
    if (!g) {
      g = {
        serverName: t.serverName,
        serverDisplayName: t.serverDisplayName,
        trusted: t.trusted,
        enabled: t.enabled,
        host: t.host,
        official: t.official,
        tools: [],
      };
      byName.set(t.serverName, g);
      order.push(t.serverName);
    }
    g.tools.push(t);
  }
  return order.map((n) => byName.get(n)!);
}
