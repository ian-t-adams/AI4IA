# AI4IA User Guide

AI4IA keeps chat, agents, documents, memory, tools, and voice in one workspace.
The most useful distinction is between **what you ask for**, **what context the
model receives**, and **what actions it is allowed to take**. The Conversation
Inspector makes those choices visible; the API enforces them.

## Start

1. Open your environment's web app and sign in with Microsoft Entra ID.
   Local development may instead use a configured development identity.
2. Start a conversation with **New chat**, or reopen one from the sidebar. The
   sidebar puts **Chat**, **Build**, **Library** (when available) and
   **Decisions** (when available) first, followed by conversations grouped by
   recency. A search field appears once the list is long. Its panel button
   collapses it to a slim rail.
3. Open the Conversation Inspector with the settings button in the conversation
   header, or select the model name there to go straight to its controls.
   **Setup** controls the model, instructions, agent, tools, and voice;
   **Context** controls documents and memory; **Usage** explains the recorded
   consumption.
4. Describe the outcome you need and attach or select only the relevant sources.

**Settings & more** at the foot of the sidebar holds **Settings**, **Activity**
and **Photo avatars** when offered, **Help & docs**, deployment **Status**, and
account/admin actions when offered. **Workflow approvals** stays beside it,
including its pending-count badge. On the collapsed rail, **Settings & more**
expands the sidebar with those actions open. **Usage** remains in the Conversation
Inspector, not a second sidebar destination.

**Build** opens **Agents & workflows**. It, **Library**, **Decisions**, the pages
under **Settings & more** and **Settings** open in the same workspace. The
browser's back button returns to the conversation, and a live voice session keeps
running in a small player while a page is open. **Settings** holds appearance and
accessibility options and, under **Data & privacy**, deletion status. Older links
still work: `#/studio` opens **Build** and a bare `#/video` opens the composer's
**Video** task when video is available (a link to a particular video still opens
that video). On a phone, the menu button opens the sidebar and the
inspector opens over the conversation. The whole sidebar scrolls on short screens
or with enlarged text, so history and utilities stay reachable. **Escape** inside
the expanded utilities closes just that section and returns focus to
**Settings & more**; another Escape closes a phone drawer.

Features vary by deployment. A hidden control can mean the operator disabled the
capability or the selected model cannot use it; it is not a permission you can
grant by changing a browser setting.

## Chat well

Give the assistant a goal, constraints, and an expected output. Use attachments
for one-off material and the library for sources you expect to reuse.
Check citations against the original source before relying on an answer.

In **Setup > Agent & tools**, switch **Tools off** to pause every tool in this
conversation's text chat, including automatically offered tools. Your individual
selections stay checked but paused; switching on restores them subject to current
availability and policy, not new permissions or approvals. The setting survives
sending, switching conversations, and reload. A new chat defaults to tools on;
changing its draft applies when the conversation is created.

**Select all** and **Clear all** change selectable tools in the current search.
Unavailable, policy-denied and read-only published selections are excluded. The
existing limits of 8 additions and 16 removals still apply; narrow the search if
needed. Clearing the list is not a substitute for **Tools off**: other tools can
be offered automatically.

**Context > Memory > Automatic memory** is independent and saved across your
conversations and workflows. Tools off does not stop automatic recall or saving;
disable automatic memory there when you want neither. Neither switch clears
history, instructions, selected documents, attachments, saved memories or receipts.
Agents and published sources requiring tools cannot run tool-free; choose the
generic assistant instead. These conversation controls do not change Voice Live's
tool configuration; while connected, **Send to: Text chat** uses them.

Turning tools off invalidates a waiting tool call, even if you turn them on again.
Send a fresh request rather than retrying that approval. Valid approval continuations
still resume the original exact call, never a new model-authored attempt.

For a tool-free routing demonstration, start a **new generic chat** with no
selected agent, added documents, custom instructions, or earlier messages, then
switch **Tools off** and independently turn automatic memory off. Balanced routing
still chooses the model: neither setting forces Astra or guarantees a difficulty-to-model
mapping. Use the reply's recorded model evidence to see which model answered.

Model controls reflect the server's catalog. Context size, output limits,
reasoning effort, sampling, input modalities, and tool support vary by model.
GPT-6.1 Sol uses Responses with low through maximum effort, without a skip-reasoning
setting. GPT-6 Astra also starts at low; GPT-6 Sol and Luna retain an explicit
**None (skip reasoning)** option, which enables their Temperature and Top P controls.
Other effort settings leave those sampling controls inactive rather than pretending
they were applied. GPT-6 and GPT-5.6 Responses profiles also offer **Maximum** effort.
Existing live-supported choices on older models, such as GPT-5.4's minimal effort,
are retained.

Grok 4.7 supports text, images and tools with low, medium, high or extra-high effort.
Its 500,000-token context is shared by input and output, not two additive limits.
The application uses a 16,384-token default output budget to leave room for input;
the published output ceiling remains visible. A larger explicit output limit
reduces the context left for the conversation.

**Plain chat only** models can answer ordinary questions but cannot run agents
or workflows that need tools. A larger context window is a capacity limit, not
a promise that every document will be included or every fact recalled.

A selected agent is the standing persona. A leading `@agent` mention overrides
it for one turn, for example `@coder explain this function`; a mention later in
the message is ordinary text. Type `@` at the start for available agents, or
use `/agents`. The internal `@conversation` badge means conversation-attached
tools without a selected agent, not another agent to invoke.

The inspector shows inherited instructions and tools alongside conversation
overrides. Saved server values, not an unsaved control or a model's claim about
its abilities, determine the next turn.

## Agents and workflows

| Use | Best fit | Important boundary |
| --- | --- | --- |
| Plain conversation | A question or exploratory task | Context and model limits still apply |
| Agent | A reusable persona, model, and tool bundle | Attach only the tools it needs |
| Workflow | An ordered, repeatable set of steps | Each step has its own effective capabilities |
| Durable workflow | Work that should survive an API restart | Requires deployment support and an explicit per-run choice |

Open **Agents & workflows** and choose a tab. Your saved items are listed beside
the editor; **New agent**, **New workflow**, or **New connection** starts a draft.
Switching items, tabs, or pages asks before discarding unsaved changes.

For an agent, start with **What should this agent do?** in your own words, add an
**Agent name**, then **Create agent**. These are the only required fields; no
generation step or model call is needed to create one. With no saved agents, the
editor opens directly without an empty list in the way.
Expand **Tools** or **Delegation** only when needed; selecting tools never grants
execution approval. **Agent settings** holds the optional preferred model
(the conversation's choice takes priority), description, availability, and
stable `@mention` ID. New IDs are suggested from the name and can be adjusted
before saving. Renaming a saved display name never changes its ID or references.
Choose a saved agent to edit it in the same panel and use **Save changes**.
The save state remains visible; failed saves retain your draft. If the signed-in
account changes, the agent list and any unsaved agent draft are cleared and a
notice says so; only the new account's agents are listed or offered for trying.

After saving, **Try it in chat** returns to the current conversation and adds the
saved agent's `@mention` before your draft, without sending anything or replacing
your conversation settings. Review the message and press **Send** when ready.
Normal model, tool, approval and availability checks still apply. Save edits and
enable the agent first; during a live session or streaming reply, finish that
work before trying the agent in text chat. If your unsent message or open
conversation was started under a different account, **Try it in chat** stays
unavailable and explains why; switch back to that account or clear the message,
or open one of your own conversations or start a new chat, first. The message is
kept, never deleted.

For a workflow, enter a **Workflow name**, or choose a template to review first.
Choose an agent and instructions for each numbered step. **Insert run input**
adds `{input}` (required in the first step); **Insert previous result** adds
`{previous}` in later steps. **Add step**, **Move up**, **Move down**, and **Remove**
edit the actual saved order. **Create workflow** saves without running it.
Description, stable ID, and availability are under **Workflow settings**.

In the workflow editor, **Build** defines the steps; **Run & test** runs them and
keeps their results visible. The result distinguishes completed, failed, and
unstarted steps. **Open in chat** opens the run's conversation.

Expand **Step tools and capabilities** to see what a step can use.
**Tools for this step** adds capabilities to the selected agent's tools. Read
the effective capability list: chat-only capabilities are not promised in a
workflow. In particular, a step cannot upload or analyze a new library document;
document-review templates work on sources already uploaded and ready.

Memory tools are explicit per step. Enable **Save memory** when a step must
store a fact, and look for the tool's result rather than trusting text such as
"I've remembered that." A deduplicated fact can correctly report that nothing
new was stored. Under **Documents**, a non-empty workflow selection restricts
the run; selecting none allows the run to read your ready library documents.

**Keep running if the app restarts** uses Azure Durable Task Scheduler.
The page may stop waiting after two minutes without cancelling the run; its
result can still arrive in the run's chat. Without this option, a replica
restart can interrupt the request. Durability does not grant additional tools,
remove approval requirements, or undo a tool's external effects.

The chat **Run workflow** tool is deliberately narrower than the workflow
editor. It advertises only enabled workflows whose resolved steps are safe,
read-only, non-recursive, and compatible with that execution path.

### Decision playground

Open **Decisions** in the sidebar (or the navigation menu on a phone) to try
Microsoft Decision 1 (Preview). This is a separate typed-decision capability, not a chat model,
agent, workflow or explanation generator.

If availability cannot be checked, the sidebar says so and offers **Retry Decision
availability**, rather than treating a failed read as a disabled feature. The
`#/decisions` link also opens the playground's own availability and reload states.

Enter text, or choose **JSON (parsed)** to evaluate a JSON value. Add uniquely
named questions and their instructions. **Yes/no** returns the probability that
the condition holds; its optional criteria define both yes and no. **Choice**
uses named options with descriptions. **Score** uses ordered labels, lowest
first: a three-level scale is 0 through 2, and its result can be fractional.
Changing answer type retains your options. If a Choice has more than ten
options, Score asks you to remove the excess before running; switch back to
Choice to keep them all.
**Load synthetic example** fills an editable demo without making a model call.

Availability loading waits at most 20 seconds, including sign-in token
acquisition and the API response. If either service stalls, an explicit error
and **Reload availability** replace the loading message; nothing is retried
automatically. An unavailable API is not an empty model catalog. Reloading
availability does not send a model call or discard your question/input drafts.

Only **Run decision** sends a call. Editing and duplicate submissions are blocked
while it runs; **Cancel run** stops waiting and cancels the outbound request where
possible, but already accepted work may still be billed. There is no automatic
retry. Cancellation unlocks the form even if sign-in, fetch or a response-body
read is still pending; late completion cannot replace a later explicit run.
A rate-limit error shows a bounded provider retry delay when supplied,
but only another explicit Run can retry. Errors never become an empty successful result. Changing a field clears
the previous result. Leaving the tab discards its transient input and results.

Results show the native typed answer and probability distribution, optional
reported confidence, reported model, API elapsed time, processing residency and
reported input/output tokens. Confidence is separate from each outcome's
probability. Cost remains **Unknown**: the public Global meter does not prove the
price or billing semantics of this US DataZone deployment. Unknown usage is not
zero. Only owner-scoped usage metadata is saved, not the input, instructions or
answers.

These are model judgments, not calibrated guarantees, explanations or permission
to take action. Wording and option order can change results. Use representative
labeled examples and human review; do not use this playground as the sole basis
for consequential decisions about people.

First-version limits: 16,000 input characters; 8 questions; 2,000 instruction
characters per question; 64-character names starting with a letter, followed by
letters, digits, dots, underscores or hyphens; 2-12 choice options; 2-10 distinct
score levels; and 512 characters per criterion. Request and native response are
each limited to 64 KiB, with a 60-second maximum provider deadline. Parsed JSON
rejects duplicate keys, nonfinite numbers, null input, more than 16 nested levels
or 4,096 values. Availability and execution both honor catalog enablement,
authenticated model policy and processing residency. A US-only deployment is
unavailable under EU-only policy; it is never silently rerouted.

#### Try Decisions locally without a model call

From the repository root, with Node 22 and Python 3.12, restore the normal
development dependencies, build the web app, and install the optional browser
runner outside the repository:

```powershell
uv sync --project app\api --frozen --extra dev
npm ci --prefix app\web
npm run build --prefix app\web
npm install --prefix "$env:TEMP\ai4ia-decision-browser" --no-save playwright@1.64.1
$env:AI4IA_PLAYWRIGHT_MODULE = "$env:TEMP\ai4ia-decision-browser\node_modules\playwright"
node "$env:AI4IA_PLAYWRIGHT_MODULE\cli.js" install chromium
npm run test:decisions-browser --prefix app\web
```

The runner starts and stops its own loopback-only Next.js and FastAPI servers.
It checks `#/decisions`, real options loading, text and parsed-JSON runs with all
three answer types, a visible upstream failure and explicit recovery. It also
intercepts options responses to check unavailable/error/reload states. The
cancel check stalls one browser POST without sending it, verifies that Cancel
unlocks the form, then checks a real explicit run and ignores the stale completion.
The browser, same-origin proxy, API validation, catalog admission, native Decision
adapter and in-memory usage are real; only the native model HTTP transport is a
deterministic fixture. No Azure credentials, cloud access or billing are involved.
The fixture ignores workstation API configuration and refuses non-loopback
connections. It is under API `tests`, never a production feature flag or route.

For hands-on testing, run the same command with `-- --interactive`. After the
checks pass, an offline browser and Playwright Inspector remain open: use
**Load synthetic example**, edit questions and **Run decision**. Enter the exact
text `fixture:upstream-error` in Text mode for a visible failure, then replace it
and run again. Click **Resume** in the Inspector to finish. If using installed Edge,
set `$env:AI4IA_BROWSER_CHANNEL = "msedge"` instead of installing Chromium.
`AI4IA_TEST_PYTHON` can point to another prepared API virtual environment.
These synthetic answers prove integration, not model quality or a live deployment.
A live test still needs separately approved authenticated access, an eligible
Decision catalog binding and authorization for a potentially billable Run.
Decision-1 has been removed from the catalog. The only path back is the
gateway-issued, admin-pending Decision 1.1 apps operation (see the
configuration reference's apps gateway section), which is not issued yet. Until
it is, the live workspace is unavailable; the offline fixture remains available
for adapter testing.

### Reviewed shared agents and workflows

When the operator enables publishing, saved builder definitions can be submitted
for independent review. Save edits first: the submission uses the saved
revision, not an unsaved form. **Shared** names explicit recipients or group IDs;
**Tenant-visible** is visible only within the application's authenticated tenant.
Neither setting makes the asset public on the Internet.

Submission explicitly permits an authorized reviewer to inspect that frozen
version. Optional operator review is a separate choice. The author cannot
self-approve. After approval, the author activates the exact reviewed version.
Changed source, audience, models, tools or resource metadata needs another review.
Personal MCP connections and unreviewed private dependencies are not copied.

Published catalog entries have stable handles and exact source-version
references. Your own permissions, model constraints and tool approvals still
apply. A withdrawn, superseded or changed selection is refused rather than
silently replaced. Required tools cannot be removed; supported optional
narrowing is recorded. A reviewed **Exclude skills** profile does not load skills
and cannot remove a required skill. Otherwise, publication requires explicitly
versioned official skill resources rather than mutable defaults.

Receipts distinguish the approved profile from the actual offered subset.
Published voice requires an owned conversation and retains a bounded server
session-end receipt; provider usage/parameters that the relay does not observe
remain unknown. Expiry blocks new work without discarding accepted work's
accounting or cleanup. Group-dependent unattended execution cannot use a stored
token-claim snapshot as current authorization.

### Agent activity

Activity shows observable work: searching, reading, invoking tools, being
blocked, or failing. A completed turn retains that bounded activity history.

An **Execution receipt** gives more detail: the effective redacted prompt,
model/region, admitted and displaced context, source versions, offered and
invoked tools, bounded arguments/results, approvals, usage, and safety coverage.
Loaded skills include their source URI, version resolution, hash, and truncation.
Long workflows also retain independently bounded step receipts.

Completed replies show **Answered by** beside the assistant when response-model
evidence is available. For Model Router this distinguishes the requested router
from the model reported in the provider response, including its version when
reported. Open **Execution receipt > Model calls and parameters** for
each call: a tool-using turn can route its successive calls to different models.
The summary uses the final call, never a preceding call retained in a capped receipt.
Old turns show **Not recorded**; missing, unrecognized or conflicting provider
metadata stays explicit. The app does not identify a model from its writing,
the prompt, or token cost, and cannot recover metadata it did not record.
Empty model fields on stream setup or usage frames are not identity reports;
they do not erase a model reported elsewhere in that same call.

**Model calls and parameters**, beside **Runtime**, also shows the controls
actually sent for each model call after the application adapted them for the
chosen model. An omitted control says its provider default is unknown. Workflow
steps and delegated agents show their own defaults rather than inheriting the
parent turn's sliders.
Long values, source excerpts and tool descriptions wrap instead of being clipped.
Payload digests are shown in full and can be selected for copying. Controls that
were not sent are grouped once per call; unknown historical controls stay unknown.
New tool-description snapshots retain up to the existing 2 KiB payload limit with
their redacted original size and digest. A saved truncation is labelled explicitly,
and descriptions are compacted before larger operational payloads when the unchanged
32 KiB receipt budget needs space. Older saved descriptions may already be shortened;
the app does not reconstruct them from today's tool definitions.

**Estimated model cost** uses the token rates and price version recorded during
execution. **Known subtotal** means some calls could be priced but the total is
unknown; **Unknown** is not zero. These are model-token estimates, not a bill, and
exclude tool, media, and other service charges. Changing session settings or
updating prices does not change a saved receipt. Older receipts show parameters
and cost as **not recorded**, rather than reconstructing them from current settings.
Response-model metadata does not reprice the call or establish its actual billed cost.

For new calls, a reported total that differs from input plus output makes cost
**Unknown**, even when token prices are available. The call details retain the
input, output and total counts and explain the mismatch; the app does not assign
the difference to reasoning, cached tokens or any other billing category.
Other fully priced calls can still contribute a **Known subtotal**.
Previously saved estimates are not recalculated or reclassified. In particular,
older Grok estimates with this discrepancy remain provisional, not verified bills.

For new Chat Completions and Responses calls, **Native usage fields** inside
each model-call detail shows a small numeric-only selection from the provider's
usage object, using its original field names. It is collapsed by default.
Missing fields are not zero; invalid values are labelled without retaining
their contents. A reported `reasoning_tokens` count is a count, not reasoning
text, and may already be included in another count. These fields do not explain
an inconsistent total or change its cost estimate. Reported cost ticks or
nano-USD are not verified Azure charges and are not converted or added to spend.
Older receipts do not acquire this evidence on read.

**These are not chain-of-thought.** They show what the application supplied and
executed, not the model's private reasoning or proof of which source caused an
answer. Shortened payloads retain their original redacted size and digest.

## Documents and media

The single **Attach** control accepts the types and limits advertised by the
server. Uploads run sequentially with visible progress and retry/dismiss actions.
A library upload becomes selected conversation context only after association
succeeds. Navigation is temporarily blocked while an upload is active so it
cannot land in a different conversation.

| Path | Use it for | Lifetime and scope |
| --- | --- | --- |
| Session attachment | One-off material for this chat | Bounded, session-scoped context; not a reusable library entry |
| Document library | Reusable documents, images, audio, or video | Owner-scoped source bytes, analysis, manifest, and retrieval index |

Only **ready** library documents participate in retrieval, sharing, media
deep-links, memory saves, and document tools. Upload acceptance alone does not
mean analysis and indexing have completed.

### Choose an analyzer

- **Automatic - Content Understanding** chooses the modality-appropriate Azure
  analyzer and is the normal default.
- **Mistral Document AI / Mistral OCR 4** are explicit PDF/image alternatives,
  limited to 30 pages and 30 MB per request.
- When enabled, **Content Understanding Read / Layout** are preview,
  synchronous options for small files: 10 MB and the first five PDF pages.

The analyzer is part of deduplication: the same bytes analyzed two ways produce
separately attributable results. Ready Content Understanding documents can expose
**Evidence** with structured fields, confidence, grounding, and provider details.
Confidence needs workload-specific interpretation; it is not a correctness
guarantee. See [document and multimodal understanding](document-multimodal-understanding.md).

### Where Azure AI Search fits

You do not upload separately to Search. Library ingestion extracts content,
chunks it, obtains embeddings, and indexes the chunks. Retrieval combines
keyword and vector search, with semantic reranking when configured.

Deployments can use per-user or shared indexes; access filtering still applies
to every query. An explicit conversation selection is an allowlist. Clearing it
to an empty selection disables library context; older sessions without a
selection retain the all-accessible behavior. Revoked sharing is rechecked, so
a stale selected id cannot restore access.

Search is derived state. Cosmos owns the manifest and Blob owns the source
bytes and parsed artifacts. Without a Search endpoint, the library uses an
in-memory chunk store even outside local development. That index is replica-local
and lost on restart; stored summaries and parsed-document reads remain available.
It is not equivalent to shared, persistent retrieval on a scaled deployment.

### Managing the index

Owner-scoped maintenance endpoints under `/api/library` separate retrieval from
the original document:

| Action | Endpoint | Additional model work |
| --- | --- | --- |
| Inspect one | `GET /documents/{id}/index` | None |
| Rebuild one | `POST /documents/{id}/reindex` | Embeddings |
| Rebuild all your ready documents | `POST /documents/reindex` | Embeddings |
| Remove one from retrieval | `DELETE /documents/{id}/chunks` | None |

Reindexing reuses saved extraction, not another analyzer run. The saved
`chunks.jsonl` sidecar preserves boundaries and media grounding; older documents
without it fall back to parsed Markdown and may lose time grounding.
Removing chunks leaves the document and analysis intact. These are maintenance
operations, not agent tools; rebuilding is metered and entitlement-gated.

### Sharing

**Private** means owner-only, **shared** grants read access by email, and
**public** means readable by authenticated users of the configured tenant.
Public does **not** create an anonymous internet link.

Sharing revocation affects subsequent reads. It does not erase snippets already
saved in another conversation or its historical receipt.

## Voice

The orange microphone starts and stops Voice Live in the current conversation.
Finalized spoken turns are saved to the normal transcript. **Play** on an
assistant message is separate text-to-speech and does not require a live socket.

Open **Setup > Voice** for provider, model, voice, locale, and supported audio
options. Azure OpenAI uses catalogued realtime deployments. Optional Azure
Speech uses a curated managed-model catalog in East US 2; it does not accept
arbitrary model names, custom endpoints, or personal voices.

Azure Speech also offers MAI voices, marked *preview* in the **Voice** list, and
MAI Transcribe 2 (preview) under **Transcription** in place of the model's
default. Preview options have no service-level agreement. If Azure refuses one,
Voice Live shows Azure's error instead of switching to another model. A turn it
can't transcribe is flagged in the call bar while the session continues.

The Azure Speech **Voice** list groups its US English voices by family:
**Dragon HD**, **Multilingual**, **Neural** and **MAI (preview)**. **Speaking
rate** (0.5 to 1.5) makes any Speech voice slower or faster; Microsoft doesn't
document it for the preview MAI voices. **Voice variation (HD voices)** (0 to 1)
sets how much a Dragon HD voice varies its intonation. It is disabled for other
voices and keeps your value for the next HD voice. It is separate from
**Temperature**, which shapes the reply itself. Leave either empty for the
voice's own default.

The GPT-5.x Azure Speech models ignore **Temperature**, so it is disabled for them
(your saved value still applies to the other models). GPT-5.2, GPT-5.4 and the
GPT-5.6 models also answer at the lowest reasoning effort, *none*, so spoken
replies start quickly. If Azure refuses a reply, the call bar shows Azure's
reason while the session stays connected; try another speech model or voice in
**Setup > Voice**.

With Azure Speech, **Turn detection** sets how Azure tells that you've finished
speaking: **Semantic (English)** or **Semantic (multilingual)**. **Stop the reply
when I start talking** lets you cut in by speaking, and **Let Azure trim
interrupted replies** keeps only the part of an interrupted reply you heard in
the conversation.

Settings apply to the **next connection** without silently reconnecting the
current one. The API supplies the selected agent persona or saved conversation
instructions; voice has no competing instructions field. Every live session also
gets short spoken-delivery guidance from the API, after any persona: answer the
way people talk, usually in a few sentences, offer more instead of listing, and
never read out lists, markdown, links or emoji. It asks the assistant to stay
in your language unless you clearly switch or ask for another, and to clarify
when unsure. English is the fallback only before a language is established.
The persona's own instructions still apply.

If AI4IA is updated while your tab is open, a banner says **A new version of
AI4IA is available.** Choose **Reload** when convenient; it waits while a voice
session, transcript save, reply or upload is in progress, and asks before
clearing a message you haven't sent. Until you reload, Voice Live asks you to
reload before starting a new session, because voice behavior lives in the page.

You can also type while connected. The composer then shows **Send to**: with
the live session selected (the default), a typed line goes to it, joins the
voice transcript and is answered out loud. A line typed while the assistant is
replying, or while you are speaking, waits and is sent as soon as it can be.
Choose **Text chat** to send to the conversation's text model instead; that
reply is not spoken, and it enters the live session's context on its next
connection. A failed microphone permission or
connection attempt does not create an empty conversation. If saving finalized
turns fails, use **Retry** or **Discard**; stopping still releases the microphone
and socket. A lost/muted microphone or unrecoverable audio context closes the
connection rather than leaving a misleading "live" indicator.

Voice connects directly to the API's WebSocket ingress, through its separately
scoped APIM route. It does not bypass authentication, Origin validation,
entitlements, metering, or tool governance.

## Generated artifacts

Image, processing, and export tools create durable artifacts when enabled.
Downloads use authenticated API routes, not anonymous Blob links.

To use media tools during text chat, choose a model that supports tools, open
**Setup > Agent & tools > Tools** and select **Image generation** or
**Video generation**. For a reusable agent, select the same checkboxes under
**Tools** in the agent editor, save, then select or mention the agent in chat.
Availability depends on your access. Selecting a tool is not approval to run it.

**Image generation** can spend on a request and attaches the private result to
the reply. **Video generation** only prepares a draft. Its card shows the scene,
profile, fixed default settings and estimate (or **Unknown**). Choose **Review
in Video** to copy only the scene and profile into the composer. You can edit
the text and choose settings offered there. Review all text and
the current estimate. Only check the non-sensitive text and Fal processing box
if you agree, then choose **Generate video**. Changing the request clears
consent. The video service receives only the prompt and selected settings, not
the conversation, attachments or memory. Actual cost can differ from the estimate.

For images, open **Setup > Agent & tools > Image generation** in a saved
conversation. Select one to three models and a size/quality they share, then
save. **Start image in chat** or **Start comparison in chat** adds
`/generate_image` without discarding your draft. Each request snapshots the setup;
comparison output stays in selection order and records its model and deployment
provenance.

When image editing is enabled, choose **Edit** under an image in the
conversation, or the ✏️ button on one of your own PNG or JPEG library images
selected for the conversation. Describe the change and keep the recommended
model (GPT Image 2.5 Sunburst) or pick another editing model. **Whole image**
edits everything; **Selected region** marks a rectangle to change: drag across
the preview or set its edges with the sliders. The result arrives as a new image
in the conversation; the source is never changed. You can also type
`/edit_image <what to change>` to edit the latest image, or attach the
`edit_image` tool to an agent. Region edits are unavailable for rotated phone
photos; edit the whole image instead.

### Create a video

On versions with the video pilot, choose **Create video** in a new chat or
**Video** in the composer. **Find a model** > **Video** also shows all five
options: MiniMax H3 Max, MiniMax H3 Max Turbo, LTX 2.5 Fast, LTX 2.5 Pro
and Kling v3 Pro (US Data Zone). The first four use Global Standard.
Choose a model to see its processing scope, duration, aspect ratio, audio
and other supported settings. MiniMax offers prompt expansion and an optional
seed. LTX offers frame rate and camera motion; higher resolutions or frame
rates can limit the duration. If a change rules out your duration, select a new
one. Kling offers prompt adherence (CFG) and an optional negative prompt for
things to leave out.

The requested estimate updates with your choices. **Auto** lets LTX choose the
duration, so the total is **Unknown**. Missing or expired pricing also appears
as **Unknown**. The estimate is not an invoice or spending limit. Pending and
held models are visible but cannot be run. In read-only mode you can check
recent jobs.

Generation is off by default. If you have pilot access and an available model,
enter a new, non-sensitive, single-line prompt (up to 1,000 UTF-16 units).
The same rules apply to a negative prompt.
Do not include links, files, references or personal or confidential information.
No conversation, memory, documents or tools are sent. Fal processes your prompt
outside Microsoft under [its own terms](https://fal.ai/legal). Microsoft customer
agreements, the DPA and Microsoft certifications do not cover this processing.
Confirm consent for this request and choose **Generate video**. This may incur
charges. Editing the prompt, model or settings clears consent.

**Stop waiting** stops status checks, not generation or billing. Waiting ends
after ten minutes. If the outcome is unknown, check recent jobs before creating
another request. AI4IA does not resubmit automatically. A completed job does
not guarantee playback: only independently verified clips can be loaded and
downloaded privately, for a limited time. Choose **Load private clip** to play
the clip, then **Download MP4** to save a copy. No provider link is returned.
**Open private job** links to that result in AI4IA. Opening the link requires
the original account, does not start or poll a job, and never extends its expiry.

**Invited admin video checks.** During an approved window, open **Video** in
the signed-in app. **Check availability** refreshes the offer. **Start video
checks** opens the first check without generating anything. Review the model,
fixed paper-boat prompt, settings and estimated cost. Confirm Fal processing
for this request, then choose **Generate test video** once. **Check status**
retrieves the finished clip when ready. Validation can take another check;
wait until the button is available. **Clip verification failed** is final,
not a free attempt. Choose **Load private clip** for a verified clip, play it
to the end and choose **Confirm playback** only if it worked. This offers the
next model; it never generates it. You can inspect the gateway request IDs
in the result. Stop on an uncertain outcome; do not repeat the request.

Old conversations still show where an earlier clip was, marked
"Video unavailable", but it can no longer be played; no saved clips or
conversations are deleted. Video uploads, analysis and live avatars are unchanged.

If a conversation, agent or workflow still selects the retired
`generate_video` tool, the app refuses to run it and asks you to remove that
tool. For direct chat with that conversation or agent, refusal happens before
any model call and the refused chat message is not saved. Workflow runs and
schedules refuse before execution or scheduling. For a delegated specialist,
only the specialist's own model call and checkpoint are prevented: the parent
model may already have run and its chat context may already be saved when it
requests delegation. Turning conversation tools off avoids this retired-tool
refusal, but the selected source must still satisfy the existing tool-free
requirements: sources with other required tools, published tool selections or
linked agents cannot run tool-free.

To fix it, remove the tool from the conversation's tool settings, the agent
editor or the workflow step. The agent and workflow editors list it under
**Unavailable saved tools** with a **Remove** button; conversation tool
settings show **Remove unavailable selection** while tools are on. In the
agent and workflow editors, the stored definition doesn't change until you
choose Save, and your other tools stay selected. In conversation tool
settings, removing the tool saves the change right away; for a tool inherited
from an agent, it records a removal for that conversation only. Retired tools
can't be added again or run.

**Cost estimate unavailable** is not free. Published estimates can differ from
Azure billing, especially for provider-specific media meters.

## Photo avatars

Photo avatars are off by default. An operator can turn them on only after
Microsoft approves the deployment's Limited Access registration for custom
avatars; until then **Settings & more** shows no **Photo avatars** entry. See
[custom photo avatars](photo-avatars.md) for the design and its boundaries.

When your account has access, **Photo avatars** under **Settings & more** opens your
private gallery. You can view saved portraits and use a ready avatar without
creating a new one. If **New avatar** is available, describe a
fictional adult and give the avatar a name. Style, age, gender, and ethnicity are
optional and start unspecified. One checkbox confirms that the character is
fictional, an adult, and not modeled on a real or identifiable person. Each
creation is billed and counts toward your avatar and 24-hour limits, which the form
shows along with the estimated cost. Changing the description or attributes
clears the confirmation. Select a name to open a private link to that avatar.
Only the signed-in owner can open it. Creation and live use are separate:
you may be able to use an existing avatar even when creation is unavailable.

Generation typically takes under a minute, and the gallery shows its progress while
it is open. Every preview is labelled **AI-generated**. An avatar marked
**Re-verifying…** can't be used in a live session until the avatar service confirms
it again; its preview stays available. **Report** records a problem
with an avatar and links to Microsoft's abuse report form. When separately enabled, **Delete** asks first,
then removes the avatar and its preview. Right after a creation it may ask you to
wait a few seconds. An avatar created under an earlier avatar configuration can't
be deleted from the gallery; ask an operator to remove it.

### Talking with your avatar

In **Photo avatars**, choose **Use in Voice Live** on a ready avatar. This selects
Azure Speech and returns to the conversation, where the avatar's portrait stands
on a stage beside the transcript (above it on narrow or tall screens) with
**Start talking**. Selection alone does not open the microphone or start
billing. Choose **Start talking** (or the chat microphone) to speak with it using
the current conversation's instructions and agent. Its live video speaks the
replies, labelled **AI-generated** for the whole session.

If you see replies but hear nothing, choose **Play avatar sound** when shown.
It resumes playback and unmutes the video without opening a new session.
Check tab mute and the device's speaker selection and volume too. If speech is
still missing, choose **End session** to stop billing. Saved voice turns keep
their **Voice** label without empty text-chat run details.

Speak, or type: while the session is connected, **Send to** is set to the avatar,
so a typed line is answered out loud. Choose **Text chat** to send a line to the
conversation's text model instead; that reply is not spoken.

The stage follows your screen. On a wide screen, the Conversation Inspector steps
aside for the session; reopen it from the header at any time. **Focus view**
gives the avatar the whole conversation area with captions, **Fill frame** crops
the video to fill the stage, and **Full screen** enlarges the stage, label
included. On a phone, the stage's buttons become a slim column beside the video.
Before a session, the minimize button shrinks the stage to a slim bar above the
composer; that choice is remembered, and choosing an avatar again brings the
stage back. Opening another page keeps the session in a small player with
**Return to conversation** and **End session**.

**Choose avatar** opens the gallery. In avatar-only mode, **Clear avatar**
returns you to text chat; choose another ready avatar before starting voice.
Where audio-only sessions are enabled, **Voice only** removes the avatar without
changing the Speech voice. You can also use **Setup > Voice > Choose avatar**, or
pick a ready avatar from the **Avatar** list with Azure Speech selected.
Unavailable avatars and failed availability checks are explained explicitly;
they never silently start an audio-only session.

The gallery shows the session limit and a standard per-minute estimate
separately from voice usage. Actual rates may differ. Avatar time is billed per second while the session is connected, even when nobody
is talking, so a session ends on its own after a stretch of silence (a countdown
warns you first) or at its time limit. **End session** stops it at once. If your
browser can't play the avatar video, live avatar use is disabled with an
explanation. Choose **Voice only** to continue without video if offered.

On speakers, your microphone can pick up the avatar's own voice. So by default
(**While the avatar talks: Pause my microphone**, in **Setup > Voice** under the
avatar), your microphone sends silence while the avatar is speaking, and the
stage and call bar read **Speaking · mic paused**. To cut in, choose
**Interrupt**: it stops the reply and opens your microphone again. With
headphones, choose **Keep listening** instead and interrupt simply by talking.
Either way, the browser is also asked to cancel the avatar's voice from your
microphone. The choice applies to your next session.

To interrupt by talking while using speakers, choose **Keep listening with
precise echo cancellation (preview)**. This page then also sends Azure what it
plays, so Azure can remove the avatar's voice from your microphone. Your
microphone opens once Azure confirms the session and stays open while the avatar
talks. **Interrupt** still works.

This mode is a preview, offered only where your deployment's catalog has it. It
removes only this page's own sound: other tabs or apps playing on your speakers
still reach the microphone. If Azure doesn't accept the mode, the session ends
with Azure's message. Switch back to **Pause my microphone** and start again.

If the connection stops responding, the client stops its microphone rather than
queueing increasingly stale audio. A keepalive timeout is a connection failure,
not a successful avatar response. Start a new session only after the connection
has recovered; accepted audio is not replayed automatically.

## Memory

Memory can carry personal context between conversations. In **Context > Memory**,
**Automatic memory** is on by default. Turn it off to stop automatic recall,
saving, and model memory tools across chats, agents, and workflows, including
delayed/resumed work. This is a capability switch, not a consent ceremony or
tool approval. It does not enable a backend disabled by the operator.

You can still create, list, edit, or delete your own records while it is off.
User-created or edited memories are protected from automatic consolidation.
The control keeps a change pending even if you switch conversations or close and
reopen the inspector. After the request settles it reloads your current server
setting. If confirmation fails, the last confirmed setting is restored visually
but marked unconfirmed; reload it before trying again. Changing accounts never
applies one owner's pending result to another. Turning memory back on makes
retained records available to new work.

`/forget` removes this conversation's memories; `/forget me` removes all active
memories for your profile. Deleting a document also fences and removes memory
derived from it. A stale edit produces a conflict rather than overwriting a
newer version.

Expand **Memories supplied** below an answer for the bounded memory context
recorded in its execution receipt, links to your inspector items, and an entry
point to the full receipt. It describes supplied context, not which memory
influenced a sentence or hidden reasoning. Memory tool returns are shown
separately because a return alone does not prove later model delivery. Old
answers without provenance stay **unrecorded**, and truncated or missing
references are not reconstructed from your current records.

Disabling or deleting memory does not rewrite old answers or historical receipts.
Already-sent prompts cannot be withdrawn, and existing transcript text can still
be sent as conversation history. Provider backups retain their own retention
window.
See [memory architecture](memory.md) for the deletion boundary.

## Custom tools and web search

Custom MCP servers and WebIQ require deployment support. MCP connection secrets
live in Key Vault outside local development. Remote endpoints are checked before
discovery and again when invoked. Neither a remote server nor a retrieved page
can grant itself permission.

In **Custom tools**, enter a **Connection name**, HTTPS endpoint, and the
authentication the existing MCP server requires, then **Connect & save**.
Trust for discovery is off by default and remains separate from invocation
approval. Saving connects and discovers tools; failures stay visible without
clearing the draft. Saved connections show tool health and standing approval
controls. Save pending edits before **Test** or changing tool approvals so those
actions cannot overwrite your draft.

Under **Connection settings**, the **MCP protocol** setting defaults to
**2025-06-18 (legacy)**. **2025-11-25 (stateful)** is a separate explicit choice,
not a switch to stateless. Choose it or **2026-07-28 (stateless)** only after
verifying that specific server supports the selected version, then
**Save & reconnect**. The curated Foundry Toolbox selects November independently;
that does not change your servers' defaults. The API also accepts
an explicit `protocolVersion` on create/update; older update clients that omit it
preserve the saved selection. Protocol and routing-schema changes require renewed
tool consent. A rejected request never automatically switches protocol, drops
authentication or replays a tool call; change the saved selection explicitly if
you need to return to legacy. Official/Foundry protocol selection is catalog-owned,
not editable through the BYO server builder.

Ask for live information in chat, or use `/research <query>`. Web search and
browsing are on by default when WebIQ is available, including with **Generic
assistant**; you do not need to create a saved agent. **Setup > Agent & tools**
shows those tools as enabled and lets you turn individual tools off or back on,
even while setting up a new conversation. Your selections apply when that
conversation starts. Selecting a tool does not skip a required approval.
An explicit `/research` request uses the web tools for that turn.

WebIQ is a tool provider, not an `@webiq` agent. The available model tools are:

| Tool | Purpose |
| --- | --- |
| `web_search` | Web results and source content |
| `news_search` | News, publisher information, and timestamps |
| `video_search` | Videos, playlists, summaries, and timestamped moments |
| `image_search` | Existing images and source-page metadata |
| `browse_url` | Public HTTPS page content and returned links |
| `classic_search` | Structured answers such as weather, finance, places, and events |
| `finance_search` | Instrument prices and available as-of metadata |
| `places_search` | Places, businesses, hours, and available contact data |
| `sports_search` | Schedules, scores, and event data |
| `sonic_search` | Blended web/news/finance search |
| `web_autosuggest` | Query suggestions; beta entitlement, not an answer source |

These are tools, not eleven slash commands. Filters vary by endpoint. Classic
search supports 30 categories but returns at most six answer types per call.
An omitted type is not evidence that no information exists.

Safe search stays strict; output is bounded, redacted, and treated as untrusted.
Returned links are not followed automatically. A crawl may report `pending`
instead of content; there is no implied background polling. Credentials do not
prove entitlement to every vertical or beta endpoint.

### Approving a call

Under the default policy, browsing and sandbox computation require approval
because the model chooses a destination or program. Other outbound first-party
tools, such as WebIQ search, prompt when the turn also carries untrusted
document, memory, or tool context.

The card identifies the tool, destination, and bounded argument preview.
Warnings identify hidden or omitted arguments. Approve only if the action
matches your intent: a source can contain instructions designed to steer the
assistant. **Approve and continue** runs the saved exact call in the same turn,
without asking the model to recreate it or adding another user message.
Each approval is bound to one invocation, expires within ten minutes, and cannot
authorize a different call or conversation. Activity updates the same operation
from waiting through running to its outcome; a genuinely repeated call remains
separate.

After reloading, **Review pending call** obtains a fresh one-time challenge for
the same saved operation, then lets you approve it. **Deny** cancels the held
work. A new message supersedes pending work. Older approval cards created before
exact-call continuation require a fresh request; they cannot safely reconstruct
their arguments. An interrupted call with an unknown external outcome is not
automatically retried.

### Auto-approving enabled tools

When available, **Setup > Agent & tools** lets you opt in for the current saved
conversation. **Run & test** has a separate per-run workflow choice that resets
for the next invocation. Consent is not active until the server confirms it.
Auto-approval is optional: tools work with individual confirmations when it is
off. Its help explains the tradeoff without blocking new-chat tool selection.

Consent covers only the recorded enabled-tool contracts, lasts at most eight
hours, and can be revoked. New tools or changed contracts need renewed consent.
Session consent does not authorize a workflow invocation. A workflow step that
requires approval but has no run consent fails visibly rather than running with
unattended authority.

**The tradeoff is real:** hostile source content can influence later calls
while per-call prompts are skipped. Ownership, scopes, destination checks, and
usage limits still apply, and activity/receipts retain approval provenance.
Revocation stops subsequent dispatch; it cannot undo an external request already
in flight. **Revoke auto-approval & stop run** preserves completed/partial
workflow evidence.

## Usage and admin views

Usage reports known token, image, page, and estimated-cost subtotals with coverage.
Missing billing dimensions remain **Unknown**, not zero. Prompt pressure
describes the latest token-metered turn and may be unavailable after switching
models or when the provider omits prompt usage.

Application quotas are **soft preflight checks, not hard spending caps**.
Concurrent requests can overshoot, missing provider prices/usage can undercount,
and ledger-check failures can allow work. Azure budget notifications are also
alerts rather than a mechanism that stops spending.

Admin access is enforced by the API. Admins can inspect usage by model, user,
agent, date, deployment, and request outcome, plus Azure resource metrics and
fixed-query operations panels. Capped scans are labelled truncated; unavailable,
partial, and stale sources remain distinguishable. Telemetry does not provide
complete proxy queue/fairness or provider-quota forecasting.

Admins are also unrestricted on their own usage. Anyone the deployment makes an
admin (`AI4IA_ADMIN_SUBJECTS` or the `admin` app role) skips per-user limits:
entitlement caps and an account disable, the photo avatar count and
daily-creation limits, the live avatar minute cap, the document library cap, and
the limits on how many agents, workflows and custom MCP servers they can save.
The admin dashboard shows **Your usage limits: Unlimited (admin)**, and the photo
avatar gallery shows **Unlimited (admin)**. Their usage is still metered and
appears in the admin views. Approvals and security checks, feature switches,
provider terms and safety systems, technical size bounds, Azure quotas and
throttling, group-policy restrictions and hard quota still apply, and a live
avatar session still ends after the idle timeout.

## Data boundaries

Cosmos is canonical for conversations, usage, agents/workflows, document
manifests, and **memory text and vectors**. Blob holds source documents and
generated artifacts. Search indexes and document chunks are rebuildable;
deleting canonical data is a different operation.

To delete a conversation, choose the bin icon on its sidebar row and confirm on
the row. The icon is always shown on the open conversation; on other rows, hover
over it or tab to it. The conversation leaves your list and the app cleans up its
messages and attachments right away, then tells you when it's done. If cleanup
doesn't finish, the notice offers **Finish cleanup**, or **View deletion status**
when the outcome needs checking or an upload or configuration problem must be
resolved first. **Deletion status**, under **Settings › Data & privacy**, focuses on unfinished
deletions. Completed requests are under **Completed history**; identifiers,
verification timestamps and progress details are under **Troubleshooting**.
If more requests have not been checked, choose **Load more deletion requests**;
an empty loaded page does not mean all cleanup is finished. Opening these views
never runs cleanup. If the app can't confirm what
happened, the row says so and offers **Try again**, which checks the same request
and won't delete twice. Conversations created before resumable deletion was
turned on are deleted the older, best-effort way.

Conversation deletion is not transactional erasure across all stores: an
already-authorized concurrent write can leave an orphaned child record, which is
most likely for those older conversations because they have no write fences.
Library documents, memories, generated media and backups follow their own
retention; do not treat a successful delete as a physical-erasure guarantee.

A model's region or data-zone selection concerns inference routing, not where
your conversation and documents are stored. Global deployments are not
region-resident just because their account has a regional name. Read the
[region and capability map](region-capability-matrix.md) before using sensitive
material with a residency requirement.

Provider safety assessments are observations, not proof of safety. AI4IA's
recorded policy is non-blocking assessment visibility; provider-native refusals
still apply and modality coverage remains incomplete.

## Troubleshooting

| Symptom | First thing to check |
| --- | --- |
| A control is missing | Deployment availability and the selected model's capabilities |
| A document is absent from context | Ready state, access, explicit selection, and the turn's context budget |
| A memory edit conflicts | Reload the latest record before retrying |
| A conversation won't delete | Read the message on its sidebar row. For an unconfirmed result, choose **Try again**; if cleanup didn't finish, choose **Finish cleanup** or open **Deletion status** |
| Voice fails before connecting | Microphone permission, sign-in, API URL, and allowed Origin |
| Voice settings seem unchanged | Stop and reconnect; settings affect the next connection |
| Voice won't start and a new version is available | Choose **Reload** in the banner, then start Voice Live again |
| Speech is not offered | The operator's provider allowlist and Speech feature gate |
| Photo avatars are missing | They are off by default and need Microsoft's Limited Access approval |
| Can't use an avatar | Choose **Use in Voice Live** in the gallery. The avatar must be ready and verified, Azure Speech Voice Live must be available, and the browser must support avatar video. End an active session or finish saving its transcript before choosing another avatar |
| An avatar session ended by itself | It ends after a stretch of silence or at its time limit; start Voice Live again |
| A typed line isn't spoken | While connected, check that **Send to** is set to the live session or avatar, not **Text chat** |
| The avatar looks small | Use **Focus view** or **Full screen**, or minimize other panels; the stage grows with the space it has |
| The avatar interrupts itself or answers its own words | On speakers, keep **While the avatar talks** on **Pause my microphone**, or use headphones |
| The avatar doesn't stop when I talk | While it speaks your microphone is paused: choose **Interrupt**, use headphones with **Keep listening**, or try **Keep listening with precise echo cancellation (preview)** on speakers |
| An avatar session with precise echo cancellation ends at once | The preview isn't accepted there: choose **Pause my microphone** and start again |
| Voice or the avatar hears you but never answers | The call bar shows Azure's reason for a refused reply. Try another speech model or voice in **Setup > Voice** |
| Search or another tool fails | Its visible error/approval state; an enabled gate does not prove upstream entitlement |
| An admin panel is unavailable | Resource wiring, API identity permissions, and source freshness |

Report the time, selected model/provider, and safe correlation/error code.
Do not paste access tokens, prompts, audio, documents, or tool payloads into
general operational logs.
