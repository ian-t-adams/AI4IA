# AI4IA

AI4IA lets you ask questions, compare models, work with documents and create
images and videos in one conversation. You can see which model answered, what
context it received and which tools ran. The API checks access before use.

The app also demonstrates how to run a multi-model workspace on Azure. Its
[design limits](#design-implications) matter when evaluating it for production.

## Start here

| Goal | Read |
| --- | --- |
| Use chat, media, documents, agents and tools | [User guide](docs/user-guide.md) |
| Understand the design and its Azure tradeoffs | [Architecture](docs/architecture.md) |
| Understand regions, processing location, and model capacity | [Region and capability map](docs/region-capability-matrix.md) |
| Deploy into your own tenant | [Guided Azure deployment](docs/runbooks/deploy-to-azure.md) |
| Change code or contribute a capability | [Contributor guide](AGENTS.md) |
| Browse the complete documentation and dated deployment status | [Documentation portal](https://ian-t-adams.github.io/AI4IA/) |

## What the workspace does

| To... | Start here |
| --- | --- |
| Ask a question | **New chat** → **Text**. Use **Find a model** to switch models or **Compare** to review two answers. |
| Work from sources | **Attach** a file for one chat or reuse a ready source from **Document library**. Check selections and automatic memory in **Context**. |
| Make an image | Choose **Image** and describe it. The **Image generation** tool can also create a private image in a chat reply. |
| Make a video | Choose **Video** or open a tool draft with **Review in Video**. Review the fixed settings and estimate, then consent to Fal processing before **Generate video**. A draft never starts a job. |
| Reuse instructions or tools | **Build** opens the studio for agents, workflows and custom tools. Try an agent in chat or run a workflow from its editor. |
| Try structured questions | [Decisions](docs/user-guide.md#decision-playground) has an offline demo. The current catalog has no live Decision model. |
| Check use and access | Open **Usage** in the conversation inspector. Authorized operators can also open **Settings & more** → **Admin**. |

Tools depend on the model, deployment and your permissions. Selecting one does
not approve a call. Review the destination and arguments before approving.
[Execution receipts](docs/user-guide.md#agent-activity) show what ran, not the
model's private reasoning.

## How it fits together

```text
Browser -> Next.js -> FastAPI -> shared apps gateway (/ai4ia/v1)
                        |
                        +-> Cosmos: records and memory text/vectors
                        +-> Blob: source documents and generated artifacts
                        +-> AI Search: rebuildable document retrieval
```

FastAPI enforces identity, ownership, feature settings and tool permissions.
All model traffic uses the gateway-owned shared apps route
(`AI4IA_APPS_GATEWAY_ENABLED=true`), including Claude Messages. Content
Understanding and the Foundry toolbox also use the gateway. AI4IA authenticates with managed identity;
the gateway owns the proxy, APIM, model deployments, routing, retries and quotas.
There is no direct provider fallback. Turning off the flag is not a rollback.
See the [route requirements](docs/apps-gateway-requirements.json) and
[ownership boundary](docs/runbooks/gateway-ownership.md).

Only verified app admins can try models marked `admin-pending`. Azure OpenAI
Realtime, image edits and Code Interpreter are not served on this route.
Speech Voice Live and photo avatars are off by default. The
[signed avatar profiles](docs/runbooks/deployment.md#signed-avatar-profiles)
use the apps Speech transport and require an avatar for each session.

## Design implications

- **Multi-region models are not a multi-region application.** The gateway,
  application, and canonical data have their own availability boundaries.
  Selecting an EU model does not relocate saved conversations or documents.
- **Durable data is not disposable infrastructure.** Cosmos records and Blob
  source bytes are canonical; rebuilding a search index is different from
  recovering deleted user data.
- **An enabled feature is not evidence that every endpoint works.** Provider
  entitlement, model availability, credentials, and runtime prerequisites still
  apply. Template defaults and live observations are recorded separately.
- **Unknown means unknown.** Missing usage, cost, telemetry, or safety
  assessments must not be shown as zero, healthy, or safe.

Production uses the [private API network phase](docs/runbooks/deployment.md#api-only-private-cosmos-recovery).
This protects data connections, not browser ingress. In **Context > Memory**
you can [turn automatic memory off](docs/user-guide.md#memory) without deleting
saved records or past conversations. The [Responsible AI record](docs/rai-decision-record.md)
explains non-blocking assessments and coverage gaps.

## Run or deploy

For local development, use the [API](app/api/README.md#local-dev) and
[web](app/web/README.md#local-dev) instructions. Local identity and in-memory
stores support UI development; model responses still require a configured
gateway.

Azure deployment is a staged setup involving quota, identity, RBAC, configuration,
and data-plane assets. Start with the [deployment guide](docs/runbooks/deploy-to-azure.md);
use the [routine release runbook](docs/runbooks/deployment.md) for later releases.
The release workflow builds each image once and deploys its registry digest.
A standalone `azd provision` is not an application release and can temporarily
restore greenfield placeholder images.

Coding agents must also follow [the agent deployment rules](docs/deploy-with-an-agent.md).
New resources, privilege changes, destructive operations, and deployments require
the owner's approval.

## Repository

| Path | Responsibility |
| --- | --- |
| `app/web` | Next.js/React experience and same-origin HTTP proxy |
| `app/api` | FastAPI application, governance, integrations, and stores |
| `infra` | Bicep, deployable parameters, model/tool/voice catalogs |
| `foundry` | Active toolbox contract, reference manifest and repository-owned skills |
| `scripts` | Generation, validation, release, inventory, and recovery tooling |
| `docs` / `site` | Explanatory documentation, operator runbooks, and static portal |

The [configuration reference](docs/configuration-reference.md) owns deployment
settings; the [feature runbook](docs/runbooks/feature-enablement.md) separates
defaults from observed posture. The portal's [status page](https://ian-t-adams.github.io/AI4IA/status.html)
is timestamped evidence, not a real-time availability guarantee.
