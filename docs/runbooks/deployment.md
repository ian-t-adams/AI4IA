# Runbook: Routine deployment (CI/CD to Azure)

> How an already configured AI4IA environment promotes a commit from `main` to
> Azure, proves the running digests, and rolls back failed application revisions.
>
> **New subscription or tenant?** Start with
> [`greenfield-standup.md`](./greenfield-standup.md). This runbook assumes its
> identity, repository variables, Entra registrations, first provision, and
> optional custom-domain cutover are complete.
>
> Source of truth: `.github/workflows/deploy.yml`, `azure.yaml`,
> `infra/main.bicep`, and `infra/main.parameters.json`.

## TL;DR - does merging to `main` redeploy?

Yes, when deployment is not explicitly disabled. A push to `main` that touches
application, infrastructure, proxy, Foundry, deployment workflow, or directly
executed release-script paths runs `.github/workflows/deploy.yml`.
Documentation-only changes do not deploy; use **Actions → deploy → Run
workflow** with the **main** branch when an explicit redeploy is needed.

The first admission step rejects every ref except `refs/heads/main`, including
tags named `main`, before evaluating configuration. It has no token permissions,
checkout, or Azure login. Only the admitted deployment job can request OIDC, and
its read-only checkout does not retain Git credentials.

The workflow then validates `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
`AZURE_SUBSCRIPTION_ID`, `AZURE_ENV_NAME`, and `AZURE_LOCATION` before the
deployment job can start. Missing values fail the workflow with their names;
they never produce a successful skipped job. A repository with no deployment
target must declare that posture with `AI4IA_DEPLOYMENT_ENABLED=false`.

Before Azure login, the deployment job classifies the **complete push range**
(`before` to the exact checked-out push SHA), not just the last commit or GitHub's
path-filter sample. Only a nonempty diff whose every changed path is under
`app/` skips root infrastructure provisioning. All other known changes retain
reconciliation, including mixed app/docs changes, `infra/`, `foundry/`, any
`proxy/` change, `azure.yaml`, workflow changes and release scripts. Renames
include both old and new paths; deletions participate too.

| Release scope | Root provision before | Root provision now |
| --- | --- | --- |
| Push: only `app/**` (web, API, or both) | Yes | No |
| Push: `app/**` plus any non-app path | Yes | Yes |
| Push: `infra/**` or `foundry/**` | Yes | Yes |
| Push: `proxy/**`, release workflow/scripts, or `azure.yaml` | Yes | Yes |
| Push: missing/invalid endpoints, unavailable history, non-ancestor range, failed/empty diff | Yes if otherwise admitted | Refuse release before Azure login |
| Manual dispatch: `provision=false` / `true` | No / Yes | No / Yes |

These choices only reduce the existing ordinary-release path; private migration
preview, image-only preparation and separately approved packet admission remain
unchanged. An app-only release follows the manual `provision=false` path: no
provision-only principal lookup, provider registration, custom-domain
registration/binding preflight, root provision or postprovision setup. It still
builds and deploys **all three** service images, with the same signing, exact-image
verification, health/domain checks, canary, revision capture and rollback.
Unknown changed-file coverage stops the release rather than choosing either a
provisioning fallback or an image-only success.

A fresh runner's azd environment has no Bicep outputs unless provisioning ran,
so every admitted release with `provision` not `true` first runs
`azd env refresh --no-prompt`. In the pinned azd this only reads the newest
completed subscription deployment tagged with the same `azd-env-name`, using
the job's `AZURE_ENV_NAME`, `AZURE_SUBSCRIPTION_ID` and `AZURE_LOCATION`, and
writes its outputs to the local `.env`; it creates or modifies no deployment and
runs no provision hooks. Because it succeeds even when no deployment exists, the
step then fails closed unless the resource group, location, container registry
endpoint and web/API/proxy app names are present, the group is
`rg-<workload>-<environment>`, the location matches `AZURE_LOCATION` and, with
the Claude gateway enabled, `AZURE_APIM_RESOURCE_ID` names an APIM service in
that subscription and group. The gateway route check itself also refuses an
empty APIM ID. Release mode reports its validated API app target, migration
state and execution blockers for this check. When the deployment reports
`AZURE_API_NETWORK_PHASE`, it must equal the job's phase and its API app must
equal that target.

One phase-less shape is accepted: the last root deployment predates the private
recovery, which used reviewed packets and template-only PATCHes rather than a
root provision. This requires the output API app to be the legacy
`ca-api-<environment>`, the job phase `private`, migration pending `false`, no
execution blockers, and a release target of `ca-api-private-<environment>`.
Only then does the step run `azd env set AZURE_API_APP_NAME` to that target in
the runner's local `.env`. It re-reads the value and refuses on a mismatch, so
`azd deploy api` resolves the validated private app and never the drained legacy
app. No other output is rewritten and Azure is not changed. Any other
phase-less shape, a different reported phase, another API app name, or pending
migration refuses. There is no provisioning fallback.

After this step the workflow reads only `AZURE_APIM_RESOURCE_ID` from the azd
environment, plus `AZURE_FOUNDRY_PROJECT_ENDPOINT` after a successful provision.
The image registry comes from `az acr list` in the derived group. The stale
`AZURE_API_URL` output is read only by the postprovision hook, which does not run
here, and `azure.yaml` declares no deploy hooks.

The provisioning step uses `azd provision --no-prompt --no-state`. In the pinned
azd, unchanged templates and parameters can otherwise produce a successful
"There are no changes to provision" result without reconciling live resources.
That is not a drift check: an application rollback can restore an older template
after provisioning succeeded, while leaving azd's stored deployment state
unchanged. `--no-state` requests a fresh Bicep deployment; it does not change the
declared resources, feature choices, permissions, or ARM deployment mode. The
pre-provision rollback capture remains mandatory. A manual workflow run with
`provision=false` still deliberately skips provisioning; it is not configuration
reconciliation. Do not delete state files or use the unsupported `--force` flag
as a substitute.

This source guard does not replace the independently configured `production`
environment branch policy. An operator must still restrict that environment as
described in the standup guide: allow only an exact **branch** rule named `main`,
not a tag rule or a wildcard. Changing workflow source alone does not update
live GitHub environment/security settings.

### Repository policy is configured separately

Configure and read back the live controls independently of a source PR. The
`main` ruleset should require `Analyze (csharp)` alongside the existing
`Analyze (python)` and `Analyze (javascript-typescript)` contexts, but only after
a PR without C# changes proves the C# check reports. Keep required approving
reviews at **0**, no bypass actors, and the existing allowed merge methods.
`scripts/tests/test_gating_workflows.py` separately guards CodeQL's PR events,
matrix-derived context names, and non-skipping/non-cancelling job configuration;
it neither reads nor changes the live required-check list.

Repository Actions full-length SHA enforcement, private vulnerability reporting,
and supported secret-scanning validity/non-provider checks also need explicit
configuration and readback. Committed SHA pins, checkout credential suppression,
and the job-permission consumer inventory are source contracts, not proof that
those live settings are enabled.

Keep strict up-to-date checks, merge queue, and the publisher allowlist unchanged
unless separately approved. Strictness adds full-suite rerun/rebase churn for a
solo maintainer; a queue first needs merge-group check coverage to avoid blocked
merges. Release provenance binds the actual merged commit, but does not prove an
untested merge combination safe. Full-SHA enforcement and reviewed action
consumers do not replace publisher trust review; a publisher allowlist adds
ongoing maintenance and a separate approval step for each new publisher.

## Moved setup sections

The former one-time setup and tenant-migration sections now live in the
[greenfield standup guide](./greenfield-standup.md). These compatibility anchors
preserve old inbound links while keeping setup instructions in one place:

<a id="2-one-time-setup-make-merges-deploy"></a>
<a id="25-custom-domains-vanity-hostnames--required-if-you-use-them"></a>
<a id="26-web-iq-api-key-secret"></a>
<a id="27-application-entra-app-registrations-required-when-ai4ia_auth_providerentra"></a>
<a id="3-moving-to-a-new-subscription-or-tenant-11-standup"></a>
<a id="3a-custom-domains-bind-them-after-the-first-provision-not-during-it"></a>

- [Subscription, provider, quota, and model preflight](./greenfield-standup.md#1-preflight-the-target)
- [Deployment identity, both GitHub OIDC subjects, and RBAC](./greenfield-standup.md#2-create-the-deployment-identity-and-oidc-trust)
- [Repository variables and secrets](./greenfield-standup.md#3-configure-github)
- [Application Entra registrations and consent](./greenfield-standup.md#4-create-the-application-entra-registrations)
- [First provision and two-phase custom domains](./greenfield-standup.md#6-provision-in-two-phases)
- [Tenant migration and first validation](./greenfield-standup.md#8-migrate-an-existing-deployment)

## 1. Exact-digest release flow

```text
push to main (app/infra/proxy/azure.yaml)       manual dispatch on main
                    |                                   |
                    +----------------+------------------+
                                     v
                         deploy.yml (production)
                                     |
                                     v
                     ref/configuration admission
                            (no permissions)
                                     |
                                     v
             deploy job: full checkout + push scope, then OIDC
                                     |
                                     v
             provision-only provider + custom-domain preflights
                                     |
                                     v
               capture pre-provision Container App revisions
                                     |
                                     v
           azd provision --no-prompt --no-state (when selected)
                                     |
                                     v
             build/push web + api + proxy once at commit SHA
                                     |
                                     v
                  resolve and record registry digests
                                     |
                                     v
                  scan all three digests as SPDX 2.3
                                     |
                                     v
           sign provenance + SPDX; publish to GitHub and ACR
                                     |
                                     v
             verify all six current-run image attestations
                                     |
                                     v
       azd deploy <service> --from-package <registry>@sha256:<digest>
                                     |
                                     v
          verify exact images, rollout, health, domains, and model canary
                                     |
                          failure ---+---> restore captured revisions
```

The capture happens **before `azd provision`**, not after the build. This ordering
is load-bearing: each Container App Bicep module must submit an image, and a
greenfield template can use a quickstart placeholder. Provisioning can therefore
create a new placeholder revision before release images exist. Capturing after
provision could lose the prior rollback target once the placeholder becomes ready.
Capture reads the exact selected revision's image and scale, not the app's
desired template: while a replacement is pending, those templates can differ.

The workflow then builds each service once, tags it with the commit SHA, pushes
it to the azd-managed ACR, reads the digest assigned by the registry, and deploys
that fully qualified digest. `azd deploy --from-package` receives a registry
reference and therefore does not rebuild or repush it. The job summary records
all three immutable references.

Other operational properties:

- Deploys are serialized in the `deploy-production` concurrency group and are
  not cancelled mid-flight.
- Push deployments always reconcile infrastructure. A manual run may uncheck
  **provision**.
- A local `azd deploy` still builds from the workstation and does not execute the
  workflow's verification or rollback gate.
- Rollback restores Container App revisions, not infrastructure. APIM policies,
  fragments, named values, model deployments, and RBAC changed by provision must
  be fixed forward or explicitly reverted and reprovisioned.
- Code Interpreter's APIM migration has a one-time RBAC gate. Incremental ARM
  cannot delete the API identity's legacy `Cognitive Services OpenAI User` or
  broader `Cognitive Services User` assignments. Before image promotion, the
  workflow lists assignments at each AIServices account scope and fails if either
  remains. Review the literal IDs it prints, revoke only those IDs with
  `az role assignment delete --ids ...`, then rerun the deployment. The workflow
  deliberately never performs that deletion itself.

That last limit is real, not theoretical. A runtime-only APIM policy failure is not
covered by rollback, which restores container revisions only. `scripts/tests/test_policy_json_shape.py`
fails CI on a duplicate `JObject` property — the specific defect class that has caused a
complete model-plane outage here; any other runtime-only policy failure can still ship.
Treat a policy change as higher risk than a code change: a broken policy requires a fix
commit and a fresh provision, not a rollback.

### Production image attestations

The release workflow generates SPDX 2.3 inventories from the **exact registry
digests** of web, API and proxy, then signs both an SPDX and a SLSA v1 provenance
statement for each image. The scanner is Trivy 0.71.2, the same version used by
the PR proxy image gate; these are production scans, not copied PR SBOMs.
`actions/attest` v4.2.2 is pinned by full commit SHA. Its explicit subject inputs
prevent automatic discovery from signing another job's artifact.

The action uses short-lived Sigstore certificates issued from GitHub OIDC and
uploads each signed bundle to GitHub's attestation API and the existing ACR as an
OCI referrer. The public repository uses Sigstore's public-good infrastructure.
Only the admitted deploy job receives `attestations: write`; `id-token: write`
and the existing ACR login are reused. Organization-only artifact storage records
are explicitly disabled, so neither `artifact-metadata: write` nor
`packages: write` is granted. No long-lived signing secret or additional Azure
role is created. A registry, signing service or GitHub plan that cannot perform
these operations fails the release, rather than silently dropping signatures.

Both Trivy and GitHub CLI 2.100.0 are installed from versioned official releases
with committed SHA-256 checksums **before** unpacking or putting them on PATH.
Tool installation runs before provision. No `latest` binary, cached substitute,
anonymous retry or unsigned fallback is used.

After all six publication actions succeed,
`scripts/verify-image-provenance.py` invokes `gh attestation verify` for each exact
`oci://` image and each action's **current-run local bundle**. The CLI reads the
image through the authenticated registry connection and verifies the bundle's
signature and trusted signing timestamps. Using explicit bundles, rather than a
registry/API list of historical attestations, prevents an older signature for
identical image bytes from satisfying this release. Publication success is
required; this gate does not claim to enumerate/read back every OCI referrer.

The fail-closed policy requires all of the following:

| Evidence | Required value |
| --- | --- |
| Signed certificate issuer | `https://token.actions.githubusercontent.com` |
| Repository and source ref | The running workflow's repository, `refs/heads/main` |
| Signing and initiating workflow | Exact `.github/workflows/deploy.yml@refs/heads/main` identity |
| Source, signer and workflow revisions | This run's `GITHUB_SHA` |
| Execution identity | This run ID **and attempt**, on a GitHub-hosted runner |
| Subject | Exactly one fully qualified expected image name and SHA-256 digest |
| Predicates | SLSA `https://slsa.dev/provenance/v1` and SPDX `https://spdx.dev/Document/v2.3` for every service |
| SPDX content | The same generated document, with the exact image root and reachable versioned dependencies |
| SLSA content | This workflow, main ref, source commit and run invocation |

Identity comes from the verified certificate extensions, not merely from
user-controllable SLSA predicate fields. In pinned gh 2.100.0 (sigstore-go 1.3.0),
those extensions serialize as **flat fields** of
`verificationResult.signature.certificate`, not a nested `extensions` object.
`verifiedIdentity` describes the supplied matchers, not the observed certificate
claims. Missing claims must never be recovered from that policy object, a nested
copy, or the raw attestation bundle.

Empty arrays, absent services, missing or contradictory claims, unsupported
schemas, CLI errors and timeouts do not produce an authorization. The per-command
deadline is 120 seconds; SPDX files are bounded
to 16 MiB, bundles to 24 MiB, CLI output to 64 MiB while it is read, and the final
manifest to 64 KiB. JSON rejects duplicate keys, non-finite numbers, depth over 48
and more than one million nodes.

Only complete verification emits a proof hash. The deploy step immediately
rechecks it against the sealed manifest, the original build-step image outputs,
the run identity and every retained evidence file. All three images must pass
before the **first** `azd deploy --from-package`; the existing post-deploy
assertions then separately require those same three references to be running.
There is no attestation skip flag.

The workflow retains `production-image-evidence-<commit>-<run>-<attempt>` for
30 days: three SPDX documents, six Sigstore bundles, six CLI verification results,
the subject manifest and `verified-images.json`. The job summary links the
signing run and names the verified digests/predicates. Retained files contain
image/dependency/build metadata, not runtime prompts, environment dumps or
credentials. Failed runs can retain partial evidence; its presence alone is not
proof of verification or rollout. GitHub attestation links and ACR referrers are
also available independently of the Actions artifact retention window.

A signing or verification failure occurs before application deployment but may
occur **after provision**. The existing rollback condition therefore restores
pre-provision Container App revisions when appropriate; it does not undo ARM
changes. A manual no-provision run leaves active revisions untouched if signing
fails. The canary-token failure exclusions and cancellation limits remain as
described in section 6.

This proves the workflow origin and signed claims for the release bytes. It
does not make release images the same artifacts built on a PR, freeze isolated
Hatchling/build tooling, prove a scanner finds every dependency, or provide
byte-for-byte reproducibility or an isolated SLSA trusted builder. Source tests
exercise policy with offline fixtures; #414 needs actual merged production
signing, verification and rollout evidence before closure.

## 2. Before a routine deployment

### Read-only base image drift

Inspect the current public base-tag indexes before proposing a pin refresh:

```powershell
python scripts/check-base-image-drift.py
python scripts/check-base-image-drift.py --format json
```

This stdlib-only check derives owned Dockerfiles from Git using the same helper
as the existing base-pin CI contract. It excludes only the pinned vendored proxy
Dockerfile, resolves earlier build-stage aliases, and deduplicates repeated
`FROM` references while retaining every file/line source. It does not require
Docker, an Azure login, stored registry credentials or a running daemon.

The check reads tag metadata from public Docker Hub and Microsoft Container
Registry. It accepts only OCI indexes or Docker manifest lists with at least two
distinct runnable platform identities; attestation entries do not inflate that
count. The observed digest is SHA-256 over the exact index bytes, checked against
the registry digest header when present. Platform-specific manifests,
contradictory media/digest evidence, unsupported registries, malformed sources and
network failures are unknown, not up-to-date. Docker Hub's anonymous token
challenge is restricted to its official token endpoint and the exact repository's
pull-only scope; redirects, stored credentials and image-layer downloads are not
used.

Exit codes are **0** for all pins current, **1** for observed drift, and **2**
for incomplete/unknown coverage. Unknown takes precedence over drift, but healthy
and changed rows remain in the report when a different observation fails. Each
row records its attempted observation time, pinned/observed digest, platform
coverage and safe failure category without publishing token responses or raw
network errors.

Limits are 32 owned Dockerfiles, 32 distinct base references, 128 reference
locations, 128 KiB per Dockerfile, 1 MiB per manifest, 64 KiB per token response,
256 index descriptors and 128 KiB per final report. A 30-second child-process
deadline bounds each entire metadata/auth/body observation, including a peer that
drips bytes; individual TLS operations also have a 10-second timeout. Public
HTTPS connectivity to the named registries is required. Coverage failures remain
nonzero rather than falling back to cached/private credentials.

No new workflow or schedule is activated. A report never rewrites a Dockerfile,
refreshes a pin, pushes an image or deploys the app. Review a proposed
multi-platform pin update separately and run the existing image-build gates.
The report is independent of the
[production image attestation gate](#production-image-attestations); it neither
signs release artifacts nor authorizes deployment.

### 2.1 Confirm configuration and generated artifacts

The deploy workflow runs the catalog, gateway-policy, and prerequisite checks
before provisioning. Run the same checks before merging changes to those inputs:

```powershell
python scripts/gen-model-catalog.py --check
python scripts/gen-mcp-catalog.py --check
python scripts/gen-voice-provider-catalog.py --check
python scripts/gen-gateway-policy.py --check
python scripts/validate-feature-prereqs.py
```

Feature flags and their fail-closed prerequisites are maintained in
[`feature-enablement.md`](./feature-enablement.md). Repository variables only
reach Bicep when `.github/workflows/deploy.yml` exports them and
`infra/main.parameters.json` consumes the matching token; the configuration
reachability test guards that contract.

JSON-valued variables are the one exception to that one-to-one mapping:
`AI4IA_GROUP_POLICY_JSON`, `AI4IA_CLAUDE_BINDING_JSON` and the secret
`AI4IA_PROXY_PROFILE_PROJECTION_JSON`. Set each to raw JSON. azd cannot
substitute JSON into the parameters file, so the workflow step **Derive azd
transports for JSON-valued variables** and the first preprovision hook entry
derive `*_JSON_B64` transports, and Bicep decodes them. Never set a transport
yourself; the prerequisite check refuses one that does not decode to its raw
variable exactly. To run the checks against a local azd environment without
provisioning, use `azd hooks run preprovision`, which derives the transports
first. See [JSON-valued variables](../configuration-reference.md#json-valued-variables)
and [§7.18](#718-provision-infrastructure-fails-immediately-error-unmarshalling-bicep-template-parameters).

#### Claude Marketplace attestation

Claude is a default-off entitlement. Set `AI4IA_CLAUDE_ENABLED=true` only after
the subscription can complete Anthropic Marketplace fulfillment. Enabling it
makes all three attestation variables mandatory:

| Variable | Meaning |
|---|---|
| `AI4IA_CLAUDE_ENABLED` | Deploy and advertise Claude (`false` or unset omits it) |
| `AI4IA_CLAUDE_ORGANIZATION_NAME` | Legal entity accepting Anthropic's Marketplace terms |
| `AI4IA_CLAUDE_COUNTRY_CODE` | Uppercase ISO-2 country code |
| `AI4IA_CLAUDE_INDUSTRY` | Lowercase Foundry Marketplace industry value |

`modelProviderData` sends those values with each Claude deployment and
auto-accepts the offer. The workflow and `validate-feature-prereqs.py` fail
before `azd provision` when Claude is enabled and a value is missing, malformed,
or placeholder-shaped. With the gate off, the preflight, Bicep deployment list,
postprovision expected-deployment list, and runtime model catalog all omit
Anthropic entries.

Claude Opus 4.8 is pinned to Azure-hosted version 2 in East US 2. The catalog
allocates the production subscription's measured quota: Global Standard 40K TPM
and US Data Zone Standard 13K TPM. Re-run
`python scripts/check-model-availability.py --region eastus2` immediately before
provision because the counters are subscription/data-zone shared and can change.

Microsoft internal/sandbox subscriptions can still reject the paid Marketplace
fulfillment after model access/quota approval. Treat
`This subscription is internal or sandbox` / `Marketplace purchases are
disabled` as a Marketplace-fulfillment issue, not a quota increase. Keep
`AI4IA_CLAUDE_ENABLED=false`, reopen the approved Anthropic Model Access case,
and enable only after a direct deployment attempt succeeds.

### 2.2 Protect existing custom domains

For an environment with vanity hostnames, every provision must receive all four
values:

| Variable | Purpose |
|---|---|
| `AI4IA_WEB_CUSTOM_DOMAIN` | Web hostname |
| `AI4IA_WEB_MANAGED_CERT_NAME` | Existing web managed certificate |
| `AI4IA_PROXY_CUSTOM_DOMAIN` | Proxy hostname |
| `AI4IA_PROXY_MANAGED_CERT_NAME` | Existing proxy managed certificate |

An empty custom-domain value tells Bicep to set `customDomains: []`; it does not
mean "leave the current binding unchanged." The workflow's custom-domain
preflight fails before capture/provision when a live binding exists but its
variable is missing. DNS remains external to Azure.

Read the current custom-domain bindings for your environment with:

```powershell
az containerapp hostname list -g rg-ai4ia-<env> -n ca-web-<env>
az containerapp hostname list -g rg-ai4ia-<env> -n ca-proxy-<env>
```

First-time bindings belong in the
[greenfield two-phase sequence](./greenfield-standup.md#62-bind-custom-domains-optional).
The workflow registers a new hostname before provision; a local provision needs
the documented `az containerapp hostname add` step.

### 2.3 Validate gateway direction

After gateway changes and before application smoke tests, confirm:

1. `AZURE_MODEL_GATEWAY_URL` is the proxy `/openai` URL.
2. `AZURE_APIM_GATEWAY_URL` is different and is not an application model URL.
3. APIM's `openai` API terminates at Foundry, never at `ca-proxy`.
4. The proxy `Host1` terminates at APIM and holds its subscription key as an ACA
   secret.
5. Voice Live uses the FastAPI relay to its provider-specific APIM WebSocket
   route, never SimpleL7Proxy.
6. `AZURE_PROXY_APP_NAME` names the Container App used for revision inspection
   and rollback.

Do not add a second model-write retry loop. APIM owns bounded same-dispatch
regional failover; SimpleL7Proxy owns delayed requeue through `S7PREQUEUE`.

## 3. Trigger or perform a deployment

Normal releases are merges to `main`. To rerun the workflow:

```powershell
gh workflow run deploy.yml -f provision=true --ref main
```

For a manual break-glass deployment from a workstation:

```powershell
az login
azd env select <environment>
azd provision
azd deploy
```

The App Configuration sentinel is owned by the OIDC deployment identity. A local
`azd provision` therefore leaves an existing sentinel unchanged when
`AZURE_PRINCIPAL_ID` is absent; it does not wait on or fabricate a data-plane role
for the signed-in human. Use the workflow for greenfield setup or any repair that
must reconcile the sentinel.

The hook writes the sentinel with a `PUT /kv/Warm:Sentinel` to the store's
data-plane REST API. Each attempt first mints a Microsoft Entra token with
`azd auth token` for App Configuration's documented global-cloud audience,
`https://appconfig.azure.com`. In the workflow that token comes from azd's GitHub
federated credential, which fetches a fresh OIDC assertion for every token, so the
gate does not depend on how long `azd provision` ran. The Azure CLI
(`az account get-access-token`) is only a fallback for local runs where azd has no
credential. See [§7.17](#717-app-configuration-sentinel-fails-after-a-long-provision-aadsts700024)
for the failure this replaced.

This local path rebuilds and has no automatic post-deploy rollback. Prefer the
workflow when the goal is a production release with recorded digest evidence.
Validate potentially destructive infrastructure changes in an isolated
environment first. Full-catalog validation requires a separate subscription when
subscription-wide model quota is consumed; otherwise use the explicitly reduced
profile and claims in the [teardown runbook](./teardown.md#1-validate-iac-without-pretending-subscription-wide-quota-is-duplicable).

## 4. APIM policy changes and gateway canaries

ARM what-if validates resources, not APIM's policy-expression compiler. A policy
fragment `PUT` can also return `201 InProgress` before its async operation fails.
Before merging a policy-fragment change, run the disposable compiler harness
against the target APIM under separate explicit approval:

```powershell
.\scripts\test-apim-policy-compiler.ps1 `
  -SubscriptionId <subscription-id> `
  -ResourceGroup <resource-group> `
  -ServiceName <apim-service-name>
```

The harness creates uniquely named temporary fragments and an API, compiles the
full production include chain, deletes only those temporary names in `finally`,
and verifies cleanup. It never changes a production API, policy, or fragment.
This runbook does not claim the live harness has been run.

`ca-proxy` uses single-revision mode, so validate gateway changes in an isolated
azd environment rather than attempting weighted traffic inside the production
app. Follow the same separate-subscription/reduced-profile quota boundary above:

1. Deploy the branch with a separate proxy hostname.
2. Verify proxy `/startup`, `/liveness`, and `/readiness`.
3. Send one non-streaming and one streaming model request through the proxy.
4. Run the authenticated Voice Live canary for each enabled provider/model, then
   perform a signed-in browser microphone retest.
5. Confirm APIM diagnostics show the proxy subscription for HTTP/SSE and the
   correct distinct subscription for each realtime route.
6. Move production DNS/custom-domain bindings only after those checks pass.

Use an operator-obtained Entra API token in an environment variable, never a CLI
argument. Derive the socket from `AZURE_API_URL`, which is the direct FastAPI
Container App origin:

```powershell
$apiUrl = azd env get-value AZURE_API_URL
$voiceUrl = ($apiUrl -replace '^https://', 'wss://').TrimEnd('/') + '/api/voice/live'

python scripts/voice-live-canary.py `
  --url $voiceUrl `
  --origin https://<web-origin> `
  --provider azure_openai `
  --model gpt-realtime `
  --region eastus2 `
  --token-env AI4IA_VOICE_CANARY_TOKEN
```

Repeat without `--region` for each enabled Speech managed model. A successful
protocol canary receives `session.created` and `session.updated`; it sends no
audio or conversation content. Direct APIM handshakes are infrastructure
diagnostics, not proof of the authenticated app path. Never use the web/Next.js
hostname for `--url`: it cannot proxy WebSockets. The HTTPS web origin remains
the correct `--origin` value.

For a policy regression, restore the known-good source and run `azd provision`
as well as `azd deploy`. Restoring a Container App revision does not change APIM.
The preserved emergency policy
`infra/policies/simplel7proxy-rollback-policy.xml` requires a separately
authorized operator change and is never deployed automatically by Bicep.

Generated policy fragments use content-addressed names. Incremental deployment
retains older generations intentionally. Keep the active generation and one
known-good rollback generation; deleting older fragments is a separate
destructive operation requiring approval.

## 5. Data recovery posture

Application rollback does not restore data.

| Property | Current posture |
|---|---|
| Cosmos backup mode | `Continuous7Days`, declared in `infra/modules/data.bicep` |
| Recovery point | Any second within the last seven days |
| Restore mechanism | Self-service `az cosmosdb restore` |
| Restore target | A new serverless account; the source is untouched |
| Backup storage charge | No charge for the 7-day tier; restore operations are billed |

This was verified with a throwaway serverless account: enabling continuous
backup and restoring it produced a new serverless account with the container and
partition key intact. The contrary historical claim that serverless required a
support-ticket restore confused continuous backup with Azure Backup vaulted
backup, which is a different feature.

```bash
az cosmosdb restore \
  --resource-group <resource-group> \
  --account-name <source-account> \
  --target-database-account-name <new-account-name> \
  --restore-timestamp <UTC-timestamp> \
  --location <region>
```

The source must contain data at the chosen time. A failed restore reserves the
target name in a failed state until that target is deleted. Repoint
`AI4IA_COSMOS_ENDPOINT` or copy only the affected documents after validating the
restored account.

Changing backup mode must be a standalone operation; Azure rejects a backup-mode
change bundled with other account property updates. The live account was moved
with `az cosmosdb update`, and Bicep now restates the resulting mode.

Key Vault has seven-day soft delete. Purge protection defaults off so a teardown
can recreate the name; setting `AI4IA_KEYVAULT_PURGE_PROTECTION=true` is
irreversible and prevents same-name recreation during the retention period.
Blob source files and generated media have no equivalent restore path here.
Document chunks, search indexes, and parsed artifacts are derived and rebuildable.

## 6. Post-deploy verification and rollback

Every workflow deployment is gated. The implementation is
[`scripts/post-deploy-verify.py`](../../scripts/post-deploy-verify.py), with
contract tests in `scripts/tests/test_post_deploy_verify.py`.

### Why the gate exists

`azd deploy` returning zero proves ARM accepted a Container App template, not
that the application runs. A crash-looping image, missing secret, import error,
stale APIM route, or catalog/policy mismatch can all produce a green deployment.
The `azure.yaml` postprovision hook runs before application deployment and cannot
close this gap.

The workflow captures active revisions before provision. If provision starts,
later provision, build, preflight, deploy, or verification failures restore the
pre-provision revisions. A manual workflow run that skips provision does not
roll back for a build/preflight failure that touched no app. Deploy and
verification failures still roll back.

The separate `azure.yaml` postprovision model-deployment hard gate requires the
complete live inventory to equal the catalog-derived Bicep output, except for
the exact fleet-owned rows declared in
[`scripts/external-model-deployments.json`](../../scripts/external-model-deployments.json).
Each declaration is bound to an exact account ARM ID, deployment name, model
format/name/version and SKU; wildcard/prefix forms are rejected. A matching row
is reported as `INFO` and is not included in Bicep, catalog inventory or
AI4IA capacity planning. Missing or mismatched declarations and every
undeclared deployment still fail. `sync-model-capacity.py` applies the same
identity check and excludes declared rows from its catalog allocation projection.
Both checks require complete inventory of every declared account within the exact
current subscription/resource-group scope; omitting an account from target
selection cannot bypass its mandatory declarations. Declarations in other
subscriptions or resource groups do not require inventory in the current run.
The fleet-owned declarations include the Fal deployments and the exact
`gpt-6.1-sol` (`2026-09-29`) and `gpt-6-sol` (`2026-09-22`) OpenAI
GlobalStandard deployments in the eastus2 account. This is inventory recognition
only, not AI4IA model exposure or capacity allocation. Sora deployments
remain undeclared and would still fail this gate if present; this declaration
does not authorize their deletion or restore video generation.

Capture, rollout, and rollback confirmation bind an exact, scoped revision read
to app reads on both sides. In `Single` mode the selected revision is
`latestReadyRevisionName`, never the latest-created fallback; in `Multiple` mode
it is the heaviest positive traffic target. Images and minimum replicas come from
that revision, not `properties.template` on the app. Missing revision identity,
image, scale, readiness metadata, or changing app observations fail closed.
An existing app with no ready revision records no rollback image or target.

A failure to reacquire the **post-deploy** canary token is the deliberate
exception: the exact-digest release remains live but is reported unverified.
The grant is preflighted before deploy, and verification acquires a fresh token
after deploy so an expired token cannot roll back a healthy release.

### What verification asserts

| Assertion | Failure it detects |
|---|---|
| Active revision moved when expected | Deployment never promoted a new template |
| Running image equals this run's `--expect-image` digest | A stale or unrelated revision is serving |
| Revision is active, provisioned, healthy, and running | ARM accepted a revision that never became ready |
| Single-mode latest and desired template match the ready revision | An unverified pending replacement can still cut over |
| Running replicas are positive where minimum replicas require them | Crash loop or failed replica startup |
| API `/health/live` and `/health/ready` return 200 | Process failure or inability to reach the canonical session store (cached, bounded check) |
| Web `/` returns 2xx/3xx without following redirects | Next.js failed to render |
| Proxy ingress returns below 500 | No proxy replica is serving |
| Configured domains remain bound and `SniEnabled` | Provision removed a binding or certificate failed |
| Authenticated models/session/chat/cleanup turn succeeds | Entra, catalog, proxy, APIM, and Foundry path failure |

The assertions share a 20-minute wall-clock budget inside a 30-minute step
timeout. The canary intersects `infra/models.json` with the models the live API
advertises, never hardcodes a deployment, never prints its bearer token or model
reply, and logs successful replies only as a character count.

Each `rollout` event also records `cutover` evidence from the same stable app and
revision reads, without another Azure call. In Single mode this distinguishes
`latestMatchesServing`, `appProvisioningSucceeded`, and an equal, different,
invalid, or unavailable writable-template comparison. A difference reports at
most twelve fixed area labels, such as `containers.env` or `scale.maxReplicas`,
plus an explicit truncation flag. The difference summary never logs template
values, environment-variable names, custom field names, or template hashes.
Multiple mode does not claim these Single-mode checks passed.

Differing probe fields also record at most two container-array positions in
`probeFieldShapes`: a fixed collection label, index, desired/serving JSON kinds
(including `missing`), and an item count for arrays. `probeFieldShapesTruncated`
marks additional differences. Probe paths, header names, values, and container
names are never emitted. Missing, null, and empty arrays remain distinct in the
comparison; identical kinds/counts do not prove equal probe configurations. This
retains representation evidence from the actual failed observation without
changing health probes, adding Azure calls, or weakening the cutover guard.

The web Bicep container explicitly declares `probes: []`, matching the verified
serving configuration with no custom web probes. A full provision exposed an
omitted desired field versus an empty serving array; declaring the intended
empty list keeps that representation stable without ignoring probe differences.
API and proxy container health probes, proxy backend polling, and post-deploy
HTTP checks are unchanged. Null, missing, and configured probes remain distinct
in verification; this is not a new comparison-normalization exception.

Inspect this evidence before retrying a failed release. A healthy serving image
alone does not clear a pending cutover, and an app read after rollback cannot
reconstruct the historical desired template. Missing historical evidence remains
unknown; the diagnostics do not relax verification or authorize a restore.

The same proof can run independently of a deployment or rollback state file:

```powershell
$env:AI4IA_DEPLOY_VERIFY_TOKEN = '<short-lived Entra bearer token>'
python scripts/post-deploy-verify.py canary --api-url https://<api-fqdn>
```

This canary-only mode authenticates, lists models, creates a Cosmos-backed
session, completes one governed FastAPI -> proxy -> APIM -> Foundry turn, and
cleans only that owner's newly created session. Empty legacy DELETE 204 remains
best effort. V1 DELETE acceptance is not success: up to two bounded reconcile
passes and an identical owner-status readback must establish the scoped
`cleanup_verified` evidence. Cleanup permits at most four requests, 60 seconds
(also bounded by the remaining verification deadline), and 8 KiB per response.
Unknown uploads, 404, malformed proof, HTTP/authentication errors and exhausted
budgets fail rather than becoming release evidence. See the
[cleanup contract](conversation-deletion.md#existing-post-deployment-canary-cleanup).
Session creation remains single-attempt; existing operator-helper chat retries
are unchanged, and cleanup never dispatches another chat. It emits only model
id, reply length, elapsed time, and bounded/redacted failure detail; new cleanup
diagnostics contain no response bodies or owner/session identifiers. Cleanup
failure fails the command without changing rollback policy.

It does not assess response quality, streaming, tools, MCP, documents, memory,
media, or realtime. It is one identity and cannot detect per-user entitlement or
ownership defects. Rollback does not run after manual cancellation or the
180-minute job timeout because the runner is terminated.

### Anonymous uptime monitoring

`.github/workflows/uptime.yml` replaces the scheduled model canary with four
anonymous GET observations every 15 minutes: the web root, proxy `/liveness`,
API `/health/live`, and API `/health/ready`. It makes **no model calls**, creates
or deletes no conversations, needs no monitoring identity or lease, and performs
no Azure resource queries. The post-deployment authenticated chat smoke test
above is unchanged.

Configure these **workflow-only repository variables**, not azd settings:

| Variable | Meaning |
| --- | --- |
| `AI4IA_WEB_CUSTOM_DOMAIN` | Existing public web hostname, without a scheme or path. |
| `AI4IA_PROXY_CUSTOM_DOMAIN` | Existing public proxy hostname, without a scheme or path. |
| `AI4IA_UPTIME_API_URL` | Exact public direct API HTTPS origin, without a path or credentials. Independent of the retired canary configuration. |

The observer has only repository read access. It reuses the existing
DNS-pinned, bounded HTTPS transport and its lock-derived aiohttp runtime;
no cookies, default credentials, auth headers, redirects, TLS bypass or ambient
proxy configuration are used. Each health request is limited to 20 seconds;
API/proxy bodies are limited to 4 KiB and the web page to 512 KiB. HTTP 200 HTML
establishes web availability, proxy liveness requires its `OK` payload, and
the API requires its expected JSON status. Readiness also requires
`stage=session_store`. An auth challenge or redirect is not healthy.

The status page reads `site/data/uptime.json` separately from the twice-daily
Azure snapshot. It shows observation time, status and latency; a failed read,
unconfigured target or evidence older than 45 minutes is **unknown**, not green.
GitHub's schedule is best effort. These samples are not a continuous uptime
percentage/SLA, a user-auth check, a model-path check, or a voice-quality test.
Readiness covers the canonical session store, not Search or every downstream
dependency.

The latest public report carries small per-endpoint failure counters. Three
consecutive non-passing observations open an incident; unknown coverage also
counts as non-passing but is never labeled a confirmed endpoint outage.
Only a **new** incident fails the notification step, after the report has been
published, so ongoing outages do not generate the old repeated-failure noise.
The next passing observation automatically clears that endpoint's incident.
No expiry renewal, operator digest, bootstrap or manual recovery is required.
Missing, invalid or stale history is reported and restarts counting; it never
prevents current anonymous checks or invents a healthy baseline. A target change
restarts only that target's counter.

**A green workflow means collection/publication succeeded, not that the app is
healthy.** Check the report or the status cards for actual health during an
ongoing incident. GitHub Actions failure notifications depend on the recipient's
existing notification preferences; this change creates no email subscription,
webhook, action group or new alert service. Recovery is recorded in the next
report and workflow summary.

The existing Pages deployment permission is isolated in the publish job and
is not an Azure login or application token. Uptime and the twice-daily Pages
workflow share one publisher lock. Fast publishes carry forward the **original
timestamp** of the latest published Azure inventory/status, never relabel it as
fresh or replace a failed read with the committed seed. A missing published
snapshot is shown as unavailable. The Azure-backed publisher continues to
require its normal successful inventory refresh and carries forward uptime
observations without probing models.

Public output is deliberately a generic service view, not an Azure inventory
export. Both entry workflows forward their existing variables as explicit
`workflow_call` secrets to their local publisher workflows, so runner input/env
logging and Azure login cannot print the configured IDs or origins in clear text.
The called jobs retain separate observer/build and Pages permissions, the same
main-ref federation and the existing shared publisher lock. No repository
settings or credentials need changing.

The Azure refresh uses `status-snapshot.ps1 -Public`; the shared allowlist in
`scripts/public_status.py` discards names, IDs, exact regions, suffixes, backend
URLs and free-text provider notes before writing a site file. Uptime carry
reprojects legacy snapshots through the same boundary. Invalid historical data
is unavailable, never a healthy seed. Version-2 uptime reports use opaque
SHA-256 target bindings rather than URLs, retaining incident continuity and
per-target reset behavior when migrating a valid version-1 report. These hashes
are continuity pseudonyms, not credentials or guaranteed hostname anonymity.
Both publishers validate the final site before upload. See
[the portal privacy boundary](../../site/README.md#public-privacy-boundary)
for offline checks, private diagnostic handling and residual public history.
An unreleased change does not fix live Pages; old logs/artifacts/caches and
other public repository sources are not erased by publishing sanitized files.

To pause this read-only monitor, disable the `uptime` workflow. Re-enabling it
resumes health checks; there is no blocked lease to resolve.

### Continuous application canaries

**Retired.** The scheduled model-monitor workflow, CLI, lease/predecessor chain,
and digest-based recovery program have been removed. Use the
[anonymous uptime monitor](#anonymous-uptime-monitoring) for normal operations;
the post-deployment authenticated smoke test remains unchanged.

Retirement does not delete GitHub run evidence, an Entra identity, or an old
test conversation, and does not attest that an unresolved write was cleaned up.
Any remaining conversation cleanup is a separate exact-owner operation under
the [conversation deletion contract](conversation-deletion.md), not an uptime
prerequisite. Old workflow configuration is inert and must not be copied into
uptime settings. No lease renewal or state reset is needed.

The API's existing execution-actor restrictions remain in force for configured
identities. Removing the monitor client does not grant an actor ordinary user,
tool, document, or model permissions.

### Automatic and manual rollback

Rollback restores an app when its serving revision moved **or** a different
Single-mode latest/desired template is pending. An unchanged ready revision is
not enough to skip restoration. A pending placeholder can coexist with an old,
healthy serving revision; computed revision-list traffic weights alone do not
prove a placeholder is serving or that an outage occurred.

| Revision mode | Restore primitive |
|---|---|
| `Single` (this stack) | `az containerapp revision copy --from-revision <captured>` |
| `Multiple` | `az containerapp ingress traffic set --revision-weight <captured>=100` |

Before either write, the captured image and minimum replicas must match an exact
read of the captured revision in the current app's resource scope. State version
1 remains supported, but an unknown image or an older mixed ready-name/desired-image
capture is refused, even when the ready name has not moved. Do not repair such a
state by guessing from logs; recovery requires independently verified revision
and image evidence. Inactive immutable source revisions need not report running
states, but active sources must still pass the readiness checks.

A successful copy command is not restoration proof. Confirmation reads the
actual new serving revision, requires the captured full template (apart from
the generated revision suffix and the exact schema-backed projection rules
below), health, provisioning and replica posture, and
checks that latest/desired state has settled onto it. The previous latest
candidate must also read back inactive, so finishing its readiness checks cannot
later promote the known pending failure. Multiple-mode confirmation instead
requires all traffic pinned to the captured named revision, not a dynamic
`latestRevision` rule; an unrelated unrouted latest revision is not copied.
These checks use the platform's
[revision lifecycle and Single-mode promotion contract](https://learn.microsoft.com/azure/container-apps/revisions).
They detect changes across the reads, not lock out a later external writer.

App and revision GETs can represent the same writable template differently,
even under the same ARM API version. Comparison uses only these published
exceptions from the pinned
[ARM 2025-01-01 CommonDefinitions](https://github.com/Azure/azure-rest-api-specs/blob/885bc71210faa273dae935ca980c86b244b37fa3/specification/app/resource-manager/Microsoft.App/ContainerApps/stable/2025-01-01/CommonDefinitions.json):
`containers[*].resources.ephemeralStorage` and the same field in `initContainers`
are explicitly `readOnly`, so they are excluded from writable-intent comparison.
Only unset/missing `scale.cooldownPeriod` and `scale.pollingInterval` resolve to
their documented defaults of 300 and 30 seconds. The
[SDK's nullable scale contract](https://learn.microsoft.com/python/api/azure-mgmt-appcontainers/azure.mgmt.appcontainers.models.scale)
also represents these optional fields as `int | None`.

Explicit zero and nondefault integers remain distinct from unset/default values;
Boolean, floating-point, string and out-of-int32 substitutes are refused, not
coerced. All other fields, including CPU, memory, environment values, secret
references, probes, min/max replicas, volumes and unknown/null fields, remain in
the comparison. Inputs are not mutated, and comparison errors contain no template
values. These rules compare writable configuration, not physical ephemeral-storage
capacity. Do not replace them with broad null removal or a writable-field allowlist.
Capture-only evidence does not exercise this comparison: a candidate acceptance
must execute the pending-cutover, restoration and rollout predicates on real
scoped observations, with the currently verified images supplied independently.

A failed or unknown confirmation remains a failed job. An ambiguous write
acknowledgement is not replayed, and one app's failure does not abandon the other
apps. A greenfield app has no prior revision and cannot be rolled back on its
first deployment. Only a healthy, genuinely unchanged app without a pending
cutover is left unchanged.

To disable only the end-to-end model turn, set
`AI4IA_DEPLOY_VERIFY_CANARY=false`. Rollout, health, web, proxy, and domain checks
still run. An empty audience never silently disables the canary; without the
explicit variable, preflight fails.

Manual recovery:

```powershell
$rg = '<resource-group>'
az containerapp revision list -g $rg -n <container-app> `
  --query "[].{name:name,created:properties.createdTime,active:properties.active}" -o table
az containerapp revision copy -g $rg -n <container-app> --from-revision <previous>
```

Redeploying a known-good commit through the workflow is preferable because it
also re-verifies the release. If an infrastructure regression persists after
containers roll back, correct or revert the infrastructure source and provision
again.

## 7. Troubleshooting


> Entry numbers are stable identifiers, not positions — they are referenced from
> other docs, from commit messages, and from CI failure output. A retired entry
> leaves its number vacant rather than renumbering everything below it.
> §7.1 (Postgres `LocationIsOfferRestricted`) was retired with the PostgreSQL server.
> §7.7 (Postgres `ServerIsBusy`) was retired at the same time.

### 7.2 `Provision infrastructure` fails with `Start date of budgets cannot be updated`

Symptom — the deploy job fails in **Provision infrastructure**, after every other resource
succeeds, with:

```
400: Start date of budgets cannot be updated. Please delete and create a new budget.
```

Cause — the resource-group budget (`infra/modules/cost.bicep`) needs a start date that is the
first of a month. When `AI4IA_BUDGET_START_DATE` is unset, bicep defaults it to the first of the
*current* month (`utcNow`). Azure forbids changing an existing budget's start date, so the first
deploy of each new month tries to move the start date forward and is rejected. It is unrelated to
any application or infra change in the triggering commit.

Fix — pin the start date so it never drifts, then reconcile the existing budget once. Pick one:

- **Match the existing budget (no deletion).** In the portal open Cost Management → Budgets →
  `budget-ai4ia-<env>` and read its start date. Set the `AI4IA_BUDGET_START_DATE` repo variable to
  that exact `yyyy-MM-01`. The next deploy sends the unchanged value, so there is no update to
  reject, and it stays idempotent forever.
- **Delete and recreate.** Delete `budget-ai4ia-<env>` in the target subscription (Azure's own
  suggestion), set `AI4IA_BUDGET_START_DATE` to the first of the current month (`yyyy-MM-01`), then
  re-run the deploy. It is recreated with the pinned date and stays idempotent.

Set the variable with the CLI:

```powershell
gh variable set AI4IA_BUDGET_START_DATE --body "2026-07-01"
```

The value is a global repo variable, so use the first of the month in which the budget is (re)created.
A brand-new environment created in a later month should use that later month (a monthly budget's start
date cannot be more than the current period in the past).

### 7.3 Speech Voice Live fails startup or handshake

Symptom — the API refuses to start with an `AI4IA_SPEECH_VOICE_LIVE_*`/`AI4IA_VOICE_PROVIDER_ALLOWLIST`
error, or a Speech Voice Live connection gets a bounded handshake failure instead
of audio.

Cause and fix, by message:

| Error | Cause | Fix |
|---|---|---|
| `speech_voice_live requires AI4IA_SPEECH_VOICE_LIVE_ENABLED=true` | Provider listed in the allowlist without the feature flag | Set `AI4IA_SPEECH_VOICE_LIVE_ENABLED=true` or drop it from the allowlist |
| `Speech Voice Live requires AI4IA_REALTIME_ENABLED=true` | Speech enabled while the master Voice Live gate is off | Enable `AI4IA_REALTIME_ENABLED` first, or leave Speech off |
| `Speech Voice Live requires AI4IA_VOICE_PROVIDER_ALLOWLIST to include speech_voice_live` | Flag on but allowlist missing the provider | Add `speech_voice_live` to `AI4IA_VOICE_PROVIDER_ALLOWLIST` |
| `Speech Voice Live requires AI4IA_SPEECH_VOICE_LIVE_BASE_URL and AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY` | One or both are empty | Confirm the gateway module outputs are wired through; do not hand-enter these |
| `Speech Voice Live requires an APIM-style HTTPS/WSS base URL at /speech/voice-live` | URL is not HTTPS/WSS, missing a host, wrong path, or points at `*.services.ai.azure.com` / `*.cognitiveservices.azure.com` directly | The URL must be the shared APIM gateway's `/speech/voice-live` path, never a Foundry/AIServices hostname |
| `Speech Voice Live requires a distinct gateway key; do not reuse ...` | The Speech key equals the Azure OpenAI realtime key or FastAPI's proxy-ingress (`AI4IA_MODEL_GATEWAY_API_KEY`) key | Regenerate/rotate the FastAPI-held keys; the separate proxy-to-model-APIM key remains held only by SimpleL7Proxy |
| Handshake fails with a bounded, provider-neutral error and no audio | The Speech Voice Live APIM API, its subscription, or the selected AIServices account's RBAC/audience is unhealthy | Check APIM diagnostics for the `speech-voice-live-realtime` API; confirm the managed identity still holds Cognitive Services User + Foundry User on the selected account and that the audience matches (see [`configuration-reference.md`](../configuration-reference.md#speech-voice-live-second-voice-provider)) |

Speech Voice Live never falls back to Azure OpenAI, the proxy, or another host on
failure — a failed Speech connection surfaces a bounded error to the browser rather
than silently degrading to a different provider or deployment.

The safe protocol-error/close capture, correlation/outcome/frame-count completion
record, deterministic cleanup, retry messaging, and isolated inline selectors are
confirmed code-level diagnostics/UX fixes. Run the authenticated canary for both
`azure_openai/gpt-realtime` and `speech_voice_live/gpt-realtime` providers after any
change and correlate the canary output with API and APIM diagnostics before assigning
an upstream service or model root cause; the signed-in microphone retest is the
end-to-end audio/UX check.

### 7.4 `Provision infrastructure` fails: Cosmos "Container Vector Policy ... capability has not been enabled"

Symptom — `azd provision` fails creating the Cosmos `memories` container with
`BadRequest ... "A Container Vector Policy has been provided, but the capability has not
been enabled on your account"` (request URI `/dbs/ai4ia/colls`).

Cause — `infra/modules/data.bicep` declares the account capability
`EnableNoSQLVectorSearch` **and** the vector `memories` container in the same
deployment. `EnableNoSQLVectorSearch` must propagate to the Cosmos **data plane** before
a vector container can be created; when the capability is newly added to an existing
account (the upgrade path) the container create can race ahead of propagation and fail.
A brand-new (greenfield) account usually succeeds on the first pass because account
creation itself gives the capability time to activate.

Fix — enable the capability out-of-band, then **re-run the deploy** (`azd provision` is
idempotent, exactly like §7.2):

```powershell
# Preserve EnableServerless; add the vector capability. Takes ~1-2 min to propagate.
az cosmosdb update -g "rg-ai4ia-<env>" -n "<cosmos-account>" `
  --capabilities EnableServerless EnableNoSQLVectorSearch

# Then re-run the deploy workflow (or `azd provision` locally). The memories container
# is created once the capability is active; the second run is otherwise a no-op.
gh workflow run deploy.yml -f provision=true --ref main
```

If the account already has the capability but the container still doesn't exist, create
it directly with the exact policy from `data.bicep` (partition key `/userId`, vector
`/embedding` float32/cosine/3072 `quantizedFlat`, `/embedding/*` excluded, TTL `-1`) via
an ARM `PUT` to `.../sqlDatabases/ai4ia/containers/memories?api-version=2024-11-15`; a
subsequent `azd provision` reconciles it idempotently.

### 7.5 Every deploy fails validation with `DeploymentActive` (cancelled/timed-out provision)

Symptom — `azd provision` fails within ~30s of "Validating deployment", and **every**
subsequent run fails the same way:

```text
DeploymentActive: The deployment with resource id '.../deployments/<name>' cannot be saved,
because this would overwrite an existing deployment which is still active. ...
The previous deployment was started at '<t0>' ... and will expire at '<t0 + 7 days>'.
```

Cause — a previous run was **cancelled** rather than failed, most often by the job's
`timeout-minutes` (GitHub reports a timed-out job as `cancelled`). Killing the runner does
not stop ARM: the in-flight deployment stays **active server-side for up to 7 days**, and
ARM refuses to start another deployment with the same name. So one cancelled provision
wedges the subscription for a week — this is not a transient error that clears on retry,
and it is why `deploy.yml` sets a deliberately generous `timeout-minutes` (see the comment
on that setting).

Fix — cancel the orphaned deployment, then re-run. Cancelling is safe: the run that owned
it is already gone, and `azd provision` is idempotent.

```powershell
$rg = "rg-ai4ia-<env>"

# 1. Find what is still running (this is the deployment named in the error).
az deployment group list -g $rg `
  --query "[?properties.provisioningState=='Running'].{name:name, started:properties.timestamp}" -o table

# 2. Cancel each one. Repeat for nested deployments if more than one is Running.
az deployment group cancel -g $rg -n "<name-from-step-1>"

# 3. Confirm nothing is Running any more, then re-deploy.
az deployment group list -g $rg --query "[?properties.provisioningState=='Running'].name" -o tsv
gh workflow run deploy.yml -f provision=true --ref main
```

If the deployment is at **subscription** scope rather than inside the resource group, use
`az deployment sub list` / `az deployment sub cancel` instead. If a resource is genuinely
stuck mid-create (rather than the deployment record merely being orphaned), cancel still
succeeds but the resource may need deleting before the next provision can recreate it.

### 7.6 `ServiceAlreadyExists` / "The name … is already taken" (APIM, API Center, Foundry)

Symptom — the first provision into a **new** subscription fails on names that have always
worked, while the resource group is demonstrably empty:

```text
apimcore   ServiceAlreadyExists: Api service already exists: apim-mcp-ai4ia-<env>
apicenter  ValidationError: The name "apic-ai4ia-<env>" is already taken. Please choose another one.
```

Cause — these names are unique across **all of Azure**, not just the subscription, because
they back public DNS (`<name>.azure-api.net`, `<account>.services.ai.azure.com`). The name
is still held by the *previous* tenant's stack, which is not visible from the new
subscription at all. A template that omits a per-subscription suffix therefore deploys
forever in the subscription that first claimed the name and can never be stood up beside it.

Fix — already fixed in-template: `apim-mcp-*`, `apim-*`, `apic-*`, and the `mf-*` Foundry
accounts all interpolate `uniqueSuffix` (`uniqueString(subscription().id, environmentName)`).
`scripts/tests/test_bicep_naming.py` fails CI if any globally unique name loses it. If you
hit this on a resource type not yet covered, add it to `GLOBALLY_UNIQUE` in that test rather
than renaming the environment.

Note this changes resource names, so the old and new environments are independent — the new
subscription gets its own APIM/Foundry endpoints. Nothing in the generated runtime catalog
or gateway policy hardcodes these names; they flow from Bicep outputs.

### 7.8 `ServiceModelDeprecating` on a model deployment

```text
models-eastus2  DeploymentFailed
  ServiceModelDeprecating: The model 'Format:OpenAI,Name:gpt-4.1-mini,Version:2025-04-14'
  is in deprecating state and cannot be used for new deployments.
```

Cause — Azure moved the model to the `Deprecating` lifecycle state. This blocks **new**
deployments while **existing** ones keep serving until the retirement date, which is what
makes it so easy to miss: the model is still listed by `az cognitiveservices model list`,
still has quota, and still works in the environment you already have. An incremental
deploy into an established environment never re-creates the deployment, so it never
fails. Only a **clean provision** — i.e. exactly a tenant/subscription migration — hits it.

Note the blast radius: ARM aborts the whole `models-<region>` nested deployment on the
first such model, so the error names one model even when several are affected. Check them
all in one pass rather than fixing one at a time.

Prevention — `scripts/check-model-availability.py` checks lifecycle as a third axis
alongside availability and quota. `azure.yaml` runs it automatically in `preprovision`,
before ARM creates shared or paid resources. The check is existing-state-aware: it
lists only the target environment's Foundry accounts/deployments and permits an exact
`Succeeded` deployment (same name, model, version, SKU, capacity, and version-upgrade
posture) with a loud migration warning. A greenfield/addition, missing deployment, or
any drift still blocks because provision would create or change the deprecated model.
The same rule applies when Azure no longer lists the model/SKU or quota has since
fallen below its existing capacity: an all-exact group warns and reconciles without
adding capacity, while a mixed group with any new/drifted deployment evaluates the
full desired capacity and remains blocking.
If target identity is ambiguous or inventory fails, the check fails rather than guessing.
Run it directly for diagnosis ([greenfield preflight](./greenfield-standup.md#1-preflight-the-target)).
It reports whether a deployable version exists to repin to, or that the model must be removed.

The same preflight now emits typed retirement observations with dated 90/30/7-day
warnings, including exact existing deployments. Under `retirement-admission-v1`,
an authoritative desired-target SKU/inference date within seven days (or already
expired) blocks additions/changes, not exact reconciles. Unknown dates warn but
do not introduce a guessed retirement block. A preflight exit 0 means no blocking
admission finding; it is **not** a clean retirement report or a serving-health
claim. See the [evidence policy](../region-capability-matrix.md#retirement-evidence-and-reporting).

Fix — if another version of the same model is `GenerallyAvailable`/`Preview`, repin
`version` in `infra/models.json`. If not (the whole family may go at once, as GPT-4.1 did),
remove the model and **review source dependencies and saved selections that reference it**.
Do not rewrite user sessions, agents, workflows, receipts or price history as part
of a catalog change. Users must explicitly choose a supported alternative; an
unavailable saved model continues to fail rather than silently changing models.
Source dependencies need particular care: `config.py memory_extraction_model` and `main.bicep
effectiveCodeInterpreterModel` both name a model directly, and an unresolvable
memory-extraction model degrades to `NoopMemoryService` with only a log line — memory
silently stops working. `docs/region-capability-matrix.md` tracks which models are
load-bearing for exactly this reason.

```powershell
python scripts/check-model-availability.py        # find every affected model at once
# edit infra/models.json, then:
python scripts/gen-model-catalog.py
python scripts/gen-gateway-policy.py
python scripts/validate-catalog.py
```

### Coordinated catalog retirement

The owner-approved first wave removes these deployment-backed models from the
desired catalog; it does not assert that every removed model has already retired.
Retained choices are alternatives to evaluate, **not aliases or equivalent outputs**:

| Removed models | Retained alternatives |
| --- | --- |
| `gpt-5.1`, `gpt-5`, `gpt-5-nano`, `o3`, `gpt-5-pro`, `gpt-5-codex` | `gpt-6-astra`, the GPT-5.6 family, `gpt-5.4`, `gpt-5.4-nano`, `gpt-5.4-pro`, `gpt-5.3-codex` |
| `MAI-Image-2.5`, `MAI-Image-2.5-Pro`, `MAI-Image-2.5-Flash` | `MAI-Image-2.6`, `MAI-Image-2.6-Flash` |
| `FLUX.1-Kontext-pro`, `FLUX-1.1-pro` | `FLUX.2-pro`, `FLUX.2-flex` |
| `gpt-audio` | `gpt-audio-1.5` |

Keep `gpt-image-1.5` for its distinct DataZoneStandard image capability.
Video generation was subsequently removed; see
[video generation removal](#video-generation-removal).
Content Understanding's `gpt-5.2`,
memory/Code Interpreter's `gpt-5.4-mini`, `text-embedding-3-large` and its
3072-dimensional vectors, the `gpt-5-mini` canary, preview `gpt-realtime`,
explicit Mistral analyzer names and `o3-deep-research` remain unchanged.
Speech Voice Live's independent managed `gpt-5.1` is not a deployment row in
this removal set. Claude remains disabled by default.

The same source change repins only `gpt-4o-mini-tts` from `2025-03-20` to
GA `2025-12-15`, keeping eastus2/GlobalStandard, baseline 10, maximum 600,
deployment name and pool metadata. The 2026-09-19 subscription offering
observation supports that target; it is not live TTS, quota or rollback proof.
Realtime migration, GA cutover and live acceptance remain separate work under
[issue #413](https://github.com/ian-t-adams/AI4IA/issues/413).

For an existing environment, coordinate these steps before provisioning:

1. Review fresh, exact subscription/resource/deployment inventory against the
   source diff: 25 removals and one TTS version repin, no retained allocation
   changes. Unknown traffic is not measured zero. Obtain separate approval for
   the exact live actions, interruption window and rollback limits.
2. Coordinate the regenerated application/APIM catalog rollout with
   operator-controlled removal of only the approved live deployment IDs and the
   in-place TTS version change. Incremental ARM does not delete omitted children;
   the strict postprovision topology check must still reject removed-but-live
   resources. Do not bypass it or add an automatic cleanup sweep.
3. Read back exact surviving model/version/SKU/capacity and serving image state;
   perform separately authorized governed application/TTS validation. Preserve
   canonical user data, explicit unavailable-model errors and historical prices.

Deletion may be irreversible: a deprecating model can be impossible to recreate.
Application-image rollback does not restore deleted deployments, and repinning
TTS back to a preview version is not guaranteed. Source review and green CI do
not authorize cleanup, tenant/Claude changes, capacity-profile changes or release.

### Video generation removal

Video generation is removed, not runtime-disabled. The desired catalog no longer
contains Sora 2 `2025-12-08` in East US 2 or Sweden Central, and generated APIM
catalogs contain no video route. The generation tool, gateway create/poll/content
client, generation configuration and clip-container provisioning are removed.
Do not restore the retired flag: it no longer controls anything.

Historical clip playback is removed too: there is no `/api/videos` route, video
artifact store, `AI4IA_VIDEO_BLOB_*` setting or root/API video Blob parameter.
Stored conversations keep their `kind: "video"` attachment records unchanged; the
web app shows an inert "Video unavailable" notice for them and makes no request.
Greenfield installs create no video container. Retained clip containers and blobs
stay in place, unread, until a separately approved data disposition.

No user data,
stored clip, account, model deployment, secret or role is deleted by this source
change. Shared media-account permissions remain needed by images and avatars.

An active `generate_video` selection in a conversation override or inherited
agent refuses HTTP/SSE chat with an actionable 422 before inference or message
persistence. Manual, durable and scheduled workflow paths refuse before
inference, enqueue or schedule activation. Delegated specialists instead return
an actionable tool error before the specialist's own inference or checkpoint;
the parent model may already have run and its chat context may already be
persisted when delegation is requested. Explicit tools-off chats avoid the
retired-tool refusal but remain subject to existing source/tool requirements;
sources with other required tools, published tool selections or linked agents
cannot run tool-free. Only this exact
retired name refuses; other unknown or unavailable tools keep their existing
behavior. Stored records are never rewritten automatically. Owners remove the
selection in the agent, workflow-step or conversation-tool editor; agent and
workflow edits apply on Save, and conversation edits through the existing
tool-override PATCH. Catalog
and offered-tool changes invalidate affected consent and publication environment
digests: renew consent and review/republish affected published versions. Do not
silently rewrite persisted definitions or replay held operations. Historical tool
results and attachment records remain in history but clips are not playable;
video understanding, uploads, WebIQ video search and avatar streaming are
unrelated and unchanged.

**Release boundary:** merging app/infra changes to `main` normally starts
`deploy.yml`, including provisioning unless its existing admission/phase rules
skip it. Source review is not rollout approval. Incremental ARM retains omitted
live deployments and the strict desired-inventory check can reject those retained
Sora children. Obtain exact-resource inventory and separate owner-approved
cleanup/release coordination before merging; do not weaken that check or add
automatic deletion to make deployment pass. Cleanup can be irreversible and
application-image rollback cannot recreate a deprecated deployment. See
[coordinated cleanup](#coordinated-catalog-retirement).

### Read-only model retirement reporting

`.github/workflows/model-retirements.yml` supports daily scheduled collection and
manual dispatch on `main`, but both paths are **default-off**. A disabled run
explicitly reports disabled/unobserved and performs no Azure authentication or
reads. This monitoring job is not a required PR check; the existing full
preprovision checks remain mandatory on Windows and POSIX.

Activation requires separate human approval. Configure a **dedicated read-only**
identity with the minimum management-plane read scope needed for subscription
model offerings and the target resource group's Cognitive Services inventory,
plus a main-branch OIDC credential. Confirm its actual grants do not include
deployment, quota, registration or other write authority. No identity, RBAC,
credential or repository setting is created by the workflow; it rejects the
deployment client ID and never falls back to deploy credentials. Different
client IDs alone do not prove read-only grants: the operator must verify them.

| Repository variable | Required value before activation |
| --- | --- |
| `AI4IA_MODEL_RETIREMENT_REPORT_ENABLED` | Literal `true`, only after reader/scope approval; absent or any other value stays off |
| `AI4IA_MODEL_RETIREMENT_CLIENT_ID` | Approved reader client ID, different from `AZURE_CLIENT_ID` |
| `AI4IA_MODEL_RETIREMENT_TENANT_ID` | Reader's tenant |
| `AI4IA_MODEL_RETIREMENT_SUBSCRIPTION_ID` | Explicit target subscription |
| `AI4IA_MODEL_RETIREMENT_RESOURCE_GROUP` | Exact existing target resource group |
| `AI4IA_MODEL_RETIREMENT_ENV_NAME` | Existing azd environment used with catalog naming to identify Foundry accounts |
| `AI4IA_MODEL_RETIREMENT_CAPACITY_PROFILE` | Explicit `baseline`, `production` or `maximum`, matching the environment; production requires the reviewed catalog policy but report mode remains inventory/offerings-only, never quota collection or activation |
| `AI4IA_MODEL_RETIREMENT_CLAUDE_ENABLED` | Explicit `true` or `false`, matching the environment's desired catalog scope |

#### Set up the dedicated reader (operator approval required)

`scripts/setup-retirement-reader.py` is the concrete setup command, **not a
deployment hook**. Its default is a read-only plan. It never writes GitHub
settings, activates or dispatches a workflow, selects a subscription, logs in,
queries quotas, invokes models, or changes an existing resource. Source/CI
delivery of this command is **not approval to execute its Azure apply path**.
Keep #408 open until separately approved activation and real scheduled evidence.

The reviewed reader grants are deliberately asymmetric:

| Scope | Reader authority |
| --- | --- |
| Exact existing `rg-<workload>-<environment>` | Built-in **Reader**, `b24988ac-6180-42a0-ab88-20f7382dd24c`, for group/account/deployment metadata |
| Exact subscription | One custom role with **only** `Microsoft.CognitiveServices/locations/models/read`; empty `notActions`, `dataActions`, and `notDataActions`; exactly that subscription in `assignableScopes` |

Do not substitute subscription Reader, Contributor, Cognitive Services User,
Foundry User, keys, or data-plane grants. **Cognitive Services Usages Reader**
(`bba48692-92b0-4667-a9ad-c31c7b334ac2`) grants `locations/usages/read`, not the
model-offering read required here. The scheduled retirement report does not need
quota-counter access. If this exact action is insufficient for an upstream API,
stop with unknown coverage; do not broaden it speculatively.

Use Python and the existing Azure CLI/GitHub CLI installations, with separately
approved operator sign-ins already established. The operator needs read access
to the exact subscription/tenant, workload group/accounts, identities,
federations, custom-role definitions, and role assignments (including inherited
and group-based assignments), plus repository variables and current-main source.
Approved apply additionally needs identity/federation writes at the workload
group and custom-role/assignment writes at the named scopes. The script does not
grant these operator permissions. GitHub variable editing authority is a
separate approval, not part of Azure setup.

Start from an up-to-date main checkout. Choose values from the approved existing
environment, not another reporter or the deployment principal:

```powershell
$reader = @(
  '--subscription', '<approved-subscription-uuid>',
  '--tenant', '<approved-tenant-uuid>',
  '--resource-group', 'rg-<workload>-<environment>',
  '--environment', '<existing-environment>',
  '--workload', '<existing-workload>',
  '--repository', 'ian-t-adams/AI4IA',
  '--capacity-profile', '<approved-current-profile>',
  '--claude-enabled', '<true-or-false>'
)
python scripts\setup-retirement-reader.py @reader
if ($LASTEXITCODE -ne 0) { throw 'Reader plan failed; do not apply or activate.' }
```

The profile allowlist is read from the **current main workflow's guard**, not
maintained separately in the setup script. Workload/environment names must be
lowercase Azure tokens of at most 20 characters, and the resource group must
match Bicep's naming rule and ownership tags. The same-evidence account context
must contain exactly one properly tagged, Succeeded AI Services account per
selected catalog region. No model offerings are fetched by setup.

Review the complete JSON plan before applying: exact subscription, tenant,
group, repository, account coverage, resource IDs, identity tags, custom-role
action/assignable scope, two role assignments, and OIDC properties. The stable
identity and custom-role names/UUIDs are derived from this scope; name/ID or
permission collisions are refused, never overwritten. The trust is exactly
`https://token.actions.githubusercontent.com`, audience
`api://AzureADTokenExchange`, subject
`repo:ian-t-adams/AI4IA:ref:refs/heads/main`. The workflow must not acquire a
GitHub environment: that would change its OIDC subject.

The `plan_sha256` binds those inputs, source hashes, selected repository
configuration, observed IDs and resource versions (including returned ETags).
It is a freshness/scope acknowledgement, **not proof of human review or Azure
authority**. Values and resource IDs in local plans are operator evidence; do
not commit them. Plans and `--what-if` do not prove reader permissions work.
Costs are not estimated: the command creates no new workload service, but
activating reporting can incur Actions and artifact-retention charges.

Only after **specific Azure authority approval**, use the exact reviewed digest:

```powershell
$approvedPlan = '<sha256-from-the-reviewed-plan>'
# Python's explicit --what-if is the guard; PowerShell's ambient -WhatIf is not.
python scripts\setup-retirement-reader.py @reader --apply --approve-plan $approvedPlan --what-if
if ($LASTEXITCODE -ne 0) { throw 'Reader preview failed.' }
python scripts\setup-retirement-reader.py @reader --apply --approve-plan $approvedPlan
if ($LASTEXITCODE -ne 0) { throw 'Reader setup is partial/unknown; do not configure or activate.' }
```

Apply performs fresh same-scope reads before the first write and before each
missing step, then strict readback. The only writes are creation of the dedicated
UAMI, the one custom role, the two assignments, and its one federation. Role
assignments use the UAMI's **`principalId`** from ARM; only its different
**`clientId`** is emitted for GitHub login. Verification uses literal IDs at the
scope, never an assignee-name/directory lookup. Role references accept the
documented provider-root or same-subscription spelling of the **same exact**
role UUID, never another subscription or role. Each create requests
`If-None-Match: *`; there is no replace/update fallback when a provider refuses a
condition or a collision. This is not a cross-resource transaction or a lock on
another administrator: do not perform concurrent identity/RBAC/configuration
maintenance while applying.

Re-running after success creates nothing. To resume an approved existing reader,
the same generated ID is sufficient; `--identity-resource-id '<exact-UAMI-ID>'`
also accepts an explicitly selected identity in the same group **only if its
dedicated ownership tags already match**. The script never retags or adopts a
deployment identity. Additional trust, role permissions, extra/inherited/group
grants, mismatched tenant, or stale dedicated variables block setup/readiness;
nothing is auto-revoked. ARM role inspection covers the subscription, its
ancestors, and child scopes, including transitive group grants through the
documented `assignedTo` filter. It does **not** certify directory roles, external
subscriptions, or Azure Lighthouse authority; approve the identity's dedication
separately. See [REST role-assignment scope semantics](https://learn.microsoft.com/rest/api/authorization/role-assignments/list-for-scope)
and [transitive assignment filtering](https://learn.microsoft.com/azure/role-based-access-control/role-assignments-list-rest).

Unknown reads, warnings and malformed/duplicate rows fail closed. **Only the
Cognitive Services account inventory** may continue pages, using the capacity
reporter's shared continuation validator. Each link must retain the exact
subscription/resource-group account-list path, HTTPS ARM host, API version and
the two observed query keys `api-version`/`$skiptoken`. The next request is rebuilt
from the approved scope and decoded opaque cursor; server URLs are never
followed directly. Changed filters, host/port/credentials, paths, versions,
unknown/duplicate query keys, fragments and oversized cursors are refused.
This does not add paging for identities, roles, assignments or federations.

Account discovery is bounded to 64 pages and 4,096 **total** rows, including
unselected accounts. Every page must have exact scoped IDs and unique names/IDs;
selected catalog accounts must retain their ownership/provisioning proof.
Repeated decoded cursors or a later failed/ambiguous page refuse the whole plan,
including when the first page already contains all expected regions. A terminal
empty page is valid; first-page candidates alone are not verified inventory.
Cursor values and pagination layout are not added to plan output or digests;
the same complete account evidence retains stable intents and ordering. The
existing source hashes bind the shared validator as well as setup.

There are no polling/replay loops: each CLI call is bounded to 30 seconds/4 MiB
or the remaining allowance, and the whole command retains its 600-second,
192-call and 128-MiB limits across pages. Other ARM inventories remain bounded
to 4,096 rows with continuation refused. GitHub variable inventory is bounded
to eight pages and excludes unrelated values from the plan. Unsupported
pagination needs a separately reviewed collection change, not an operator skip
flag. Offline page fixtures do not prove the dedicated reader's live permissions
or authorize setup, configuration or activation.

On Ctrl+C interruption or failure, keep the exact attempted resource IDs printed on
stderr. A timed-out write may have succeeded. **Do not automatically retry,
delete, revoke, or activate.** After resolving the read/propagation issue, obtain
a fresh plan: it classifies each exact existing resource and each missing step.
After a forced process termination that cannot emit recovery output, use the
reviewed plan's exact target IDs and the same fresh-plan procedure.
Review and approve that new digest to resume only the missing steps. If rollback
is chosen, obtain fresh scope-specific deletion approval; inspect the exact
assignment IDs and federation first, and remove only this reader's grants/trust,
then the dedicated identity/custom role after confirming no other consumers.
Never remove an unrelated role or use a broad cleanup command.

#### Configure and activate separately

A completely read-back setup emits seven **manual** `configuration_commands`
using the actual UAMI client ID, tenant and approved scope/profile inputs.
There are no secrets to copy and no command sets `REPORT_ENABLED`. With separate
GitHub configuration approval, run those exact `gh variable set ... --repo
'ian-t-adams/AI4IA' --body ...` commands, checking `$LASTEXITCODE` after **each**.
Leave `AI4IA_MODEL_RETIREMENT_REPORT_ENABLED` absent or literal `false` throughout;
an already enabled or ambiguous flag is refused by setup.

Re-run the read-only pre-activation check with the same operator inputs:

```powershell
python scripts\setup-retirement-reader.py @reader --verify-configuration
if ($LASTEXITCODE -ne 0) { throw 'Reader readiness is unknown; do not enable reporting.' }
```

Only complete exact RBAC/trust, account context, matching dedicated variables,
and unchanged current-main workflow/catalog observations produce an
`activation_command`. It is **printed, not executed**. Review it and obtain
separate schedule/activation approval before running it. This check does not
exercise OIDC, and an enabled flag alone is not live evidence. The main-only
workflow will collect on its next daily `06:17 UTC` schedule; if a manual dispatch
is desired, obtain that separate approval and run:

```powershell
gh workflow run model-retirements.yml --repo ian-t-adams/AI4IA --ref main
if ($LASTEXITCODE -ne 0) { throw 'Retirement report dispatch failed.' }
gh run list --repo ian-t-adams/AI4IA --workflow model-retirements.yml --limit 5
```

Inspect the actual OIDC login, job result, unknown/omitted coverage and the three
same-run artifacts. A report exit `1` can be complete attention evidence; `2` or
missing artifacts cannot. Retain a real **scheduled** run for #408, then review
and separately promote the generated documentation preview. To suspend
collection, obtain approval and set only
`AI4IA_MODEL_RETIREMENT_REPORT_ENABLED=false`; retain the identity/grants and
evidence pending any separately approved cleanup. Neither setup nor this source
PR performs activation, dispatch, documentation promotion or issue closure.

These are workflow-only settings, not new azd/app feature flags. No live
activation is part of the code implementation. Desired Anthropic targets respect
the flag; actual retained deployments inside the selected accounts remain
observable even when absent from the desired catalog. Ambiguous accounts or
failed inventory reads are unavailable, never evidence of missing deployments.
Reports retain successfully read regions, including their old or out-of-catalog
deployments, when another regional account fails. The full preprovision path
still fails closed on any inventory error.

With an already-approved local read-only login, collection is also available
without provisioning or model calls:

```powershell
$env:AZURE_SUBSCRIPTION_ID = '<approved-subscription-id>'
$out = Join-Path $env:TEMP 'ai4ia-model-retirements' # Must be outside the checkout.
python scripts/check-model-availability.py `
  --resource-group '<approved-resource-group>' `
  --environment-name '<existing-environment>' `
  --capacity-profile baseline `
  --retirement-report $out
```

Select the correct capacity profile and Claude posture rather than copying the
example blindly. The collector checks the selected CLI subscription once against
`AZURE_SUBSCRIPTION_ID`; missing or mismatched context refuses resource collection.
It then carries that checked ID as `--subscription` on every resource-group,
account, deployment and regional-offering read. Later CLI-default or
`AZURE_SUBSCRIPTION_ID` changes cannot retarget the checked subscription, and a
scoped read failure never retries against the default. It never logs in or
selects a subscription on your behalf.
It reads only account context, resource-group existence, Cognitive
Services accounts/deployments and regional model offerings. It never runs the
provider preflight, queries/changes quota, invokes inference, updates capacity,
rewrites the catalog, registers providers or creates/updates/deletes deployments.

| Report exit | Meaning |
| --- | --- |
| `0` | All observed target/deployed evidence is known, with no retirement-window, drift or conflicting-date finding |
| `1` | Complete evidence needs attention; this includes warnings on exact existing deployments and safe migrations away from old versions |
| `2` | Unknown/incomplete evidence, unavailable reads, empty coverage, or omitted records; inspect known findings too |

The workflow treats exit `0` as success and exit `1` as success with a warning
annotation directing readers to the job summary. Exit `2` and every other
unexpected exit code still fail collection. The script's exit-code contract is
unchanged for other callers; workflow success does not mean the inventory is clear.

JSON (`model-retirements.json`), Markdown (`model-retirements.md`) and a generated
`region-capability-matrix.md` **preview** share the same observations. The workflow
retains these three files for 30 days and publishes the Markdown in its job
summary even when findings need attention or collection fails. Failed login is
followed by an explicit incomplete report when collection can run; missing artifacts fail
publication rather than passing with an old snapshot. Check source timestamps
and catalog SHA-256 before using an artifact; a successful collection is not a
standing permission to deploy or a guarantee about tomorrow.

Reports are limited to eight catalog regions, 256 emitted observations, 512 KiB
JSON and 256 KiB Markdown. Each Azure CLI read has a 30-second timeout and parsed
responses are size/shape bounded. Omitted observations are counted and force
incomplete status; the documentation preview has a 320 KiB ceiling. Only
model/deployment identifiers, lifecycle/date/upgrade
fields and drift field names are published: no subscription/tenant/account IDs
or names, resource IDs, endpoints, tags, raw CLI errors, credentials or usage
data. Malformed date payloads are labeled, not copied to the artifact.

Public-vs-subscription comparison is explicitly **not supplied** by default.
To compare documented public evidence, use `--public-evidence <path-to-json>`.
The file is a JSON array (at most 256 rows / 128 KiB); each row must contain
exactly `name`, `format`, `version`, `region`, `sku`, `source_url`, `observed_at`,
`date`, and `qualifier`. Match identities to the catalog or actual deployment;
use a public Azure Microsoft Learn HTTPS URL without query/credentials, a
nonfuture offset-qualified source observation time, and an ISO date or timestamp.
`qualifier` must be `exact` or `not-before`; never convert "no earlier than" prose
to a guaranteed deadline. Missing/malformed dates remain unknown. Public
observations retain their original source timestamp, remain advisory even when
they disagree, and never replace subscription SKU/inference dates. The collector
does not fetch those URLs or guess model/region/SKU applicability.

### 7.9 `InsufficientQuota` on a model deployment

```text
models-swedencentral  DeploymentFailed
  InsufficientQuota: This operation require 2 new capacity in quota
  "Microsoft.MAIImage.GlobalStandard", which is bigger than the current available
  capacity 0. The current quota usage is 2 and the quota limit is 2.
```

**In this MAI incident, quota was subscription-wide, not independent in each
region.** This is not a universal rule for every model or publisher.
`az cognitiveservices usage list -l <region>` returned the same counter in every
queried region:

```powershell
foreach ($r in 'eastus2','swedencentral','westus') {
  az cognitiveservices usage list -l $r -o json |
    ConvertFrom-Json | Where-Object { $_.name.value -eq 'AIServices.GlobalStandard.MAI-Image-2.5' } |
    ForEach-Object { "{0,-14} used={1} limit={2}" -f $r, $_.currentValue, $_.limit }
}
```

At the time of this incident, that printed `used=2 limit=2` for all three,
including eastus2, which did not offer that model. The subscription's only
deployment was in westus. This historical example is not a current offering or
quota claim for the retained MAI-Image-2.6 family.

So a catalog can pass every per-region check and still fail: asking for capacity 2 in each
of two regions is fine region-by-region (2 ≤ 2 twice) but it is 4 against a shared limit of
2. Whichever region ARM reaches first wins and the other dies. **This is deterministic —
re-running only changes which region loses.**

Enforcement is not uniform. These are specific observed examples, not a
publisher-wide scope authority:

| Observed model family | Enforced in this incident | Evidence |
| --- | --- | --- |
| MAI image deployments (`AIServices` counters) | subscription-wide | MAI-Image-2.5/-Flash/-Pro deployed in westus, then failed in swedencentral |
| `gpt-image-1.5` (`OpenAI` counter) | per region | Full 9-capacity deployment in eastus2 **and** swedencentral — 18 against a limit of 9, both succeeded |

`check-model-availability.py` uses a conservative publisher-based preflight:
a multi-region overcommit is an **error** for non-OpenAI models and a **warning**
for OpenAI ones. That heuristic is not fresh evidence of a pool's identity.
The azd `preprovision` hook runs
the full check without `--skip-quota`; missing Azure CLI credentials or a CLI subscription
that differs from `AZURE_SUBSCRIPTION_ID` fails before resource creation.

**Triage.** Work out which of three cases you are in before changing anything:

1. **Subscription-wide overcommit** (the case above). Run the preflight — it reports it under
   `Subscription-wide quota (shared across regions)`. Fix by dropping a region from that model
   in `infra/models.json`, or request a quota increase. Never "just re-run".
2. **Capacity genuinely exceeds the limit** in a single region. Lower `capacity` or request an
   increase. Also blocking in the preflight.
3. **Transient.** `currentValue` includes in-flight reservations, so a rolled-back attempt
   keeps its capacity reserved briefly. Only plausible when the *total* fits — otherwise you
   are in case 1 and re-running will not help. Models whose `capacity` equals their `limit`
   have zero headroom and are the ones exposed to this; the preflight warns about each.

Do **not** treat a saturated `currentValue` in one region as proof of scope by
itself. A replica or clamp can hide the allocation boundary (`gpt-image-1.5`
showed `9/9` while 18 units were deployed), and counters move during provision.
Equal regional values do not prove a shared global pool, either.

For a dated, read-only allocation/usage review, use
[capacity evidence collection](./deploy-to-azure.md#read-only-capacity-and-usage-evidence).
That reporter keeps raw counter observations separate from operator-asserted
pool arithmetic, includes quota usage outside matched catalog allocation, and
never interprets missing metrics as permission to downsize or remove a model.

Remember ARM aborts the whole `models-<region>` nested deployment at the first failure, so
one error hides the rest. Re-running the preflight after a failure is the cheapest way to see
the full picture:

```powershell
az account set --subscription <the-right-one>   # the check follows your az context
python scripts/check-model-availability.py
```

### 7.10 Gateway returns `429 No Backends Available` for every request

The body is exactly:

```json
{"statusCode":429,"statusReason":"No Backends Available"}
```

**Do not start by looking at capacity.** This status is emitted by the SimpleL7Proxy
`on-error` fragment, and until the fix described below it was also emitted for failures
that never reached backend selection at all. The classic case is an APIM
**subscription-key rejection**: the key is missing, wrong, or sent under the wrong header
name, APIM aborts in its `authorization` stage, `on-error` runs before any inbound
fragment has built `listBackends`, and the empty list counts as "zero un-throttled
backends". A 401 is then reported as a retryable 429 that blames the model backends.

Tell the two apart by whether *any* request works, including the un-routed health path:

```powershell
# Correct header name. APIM uses Ocp-Apim-Subscription-Key -- api-key is Azure OpenAI's
# header and APIM ignores it, which reproduces this exact 429.
curl -s -D- -o- https://<apim>.azure-api.net/openai/status -H "Ocp-Apim-Subscription-Key: <key>"
```

`/openai/status` returns `{"status":"ok"}` from a `return-response` at the top of the first
inbound fragment. It touches no model backend, so:

| `/openai/status` | Meaning |
| --- | --- |
| `200 {"status":"ok"}` | Inbound policy is healthy. A 429 on a *model* call is a genuine capacity/throttle result. |
| `429 No Backends Available` | The request is failing **before** routing. Check the subscription key and header name first. |

Read `X-Policy-LastError` on the response — it now carries the real
`context.LastError` reason/message (for example `SubscriptionKeyNotFound`) even when the
inbound fragments never ran. A pre-routing failure also no longer sets `S7PREQUEUE` or
`retry-after-ms`, because retrying cannot fix a rejected credential.

If you need the underlying APIM error directly, take a gateway trace:

```powershell
# apiId must be a bare ARM resource id, not a management.azure.com URL.
az rest --method post --url "<apim-arm-id>/gateways/managed/listDebugCredentials?api-version=2023-05-01-preview" `
  --body '{\"credentialsExpireAfter\":\"PT1H\",\"apiId\":\"<apim-arm-id>/apis/openai\",\"purposes\":[\"tracing\"]}'
# send Apim-Debug-Authorization: <token>, read Apim-Trace-Id from the response, then:
az rest --method post --url "<apim-arm-id>/gateways/managed/listTrace?api-version=2023-05-01-preview" `
  --body '{\"traceId\":\"<id>\"}'
```

In the trace, inbound jumping straight to `on-error` with **no `include-fragment` entries**
is the signature of a pre-routing failure.

The proxy's own poller is a good second opinion — it calls `/openai/status` continuously
with the correct header:

```powershell
az containerapp logs show -g <rg> -n ca-proxy-<env> --tail 40 --format text
# [Poller]: ... Path: /openai/status Success: True ... Code: OK   <- proxy -> APIM is healthy
```

### 7.11 Model call returns `400 model_path_mismatch`

```json
{"error":{"code":"model_path_mismatch","message":"The deployment path must match the detected catalog model."}}
```

This is a **client-contract error, not a deploy failure**, and it is the single most
common way a hand-rolled verification call fails against a healthy gateway. A model call
through APIM must satisfy three things at once, and only the first is intuitive:

| # | Requirement | Wrong value produces |
| --- | --- | --- |
| 1 | `Ocp-Apim-Subscription-Key` header | `401 SubscriptionKeyInvalid` (see §7.10) |
| 2 | Path deployment is the **full** name — `gpt-5.6-luna-<subscriptionToken>-eastus2-glbl`, not the catalog id `gpt-5.6-luna` | `400 model_path_mismatch` |
| 3 | `x-LLMModel` header, **equal to the path deployment** | `400 model_path_mismatch` |

Requirement 3 is the one that surprises people: the gateway resolves the backend from the
`x-LLMModel` **request header** (`modelHeaderName` in
`infra/policies/simplel7proxy-endpoints.xml`), *not* from the URL path and *not* from the
request body's `model` field. With no header the detected model is empty, it cannot equal
the path, and the guard rejects the call — so adding `"model": "..."` to the JSON body
looks like the obvious fix and changes nothing.

The guard itself is deliberate: it stops a caller from being billed against one deployment
while the body names another. Canonical call:

```powershell
$dep = "gpt-5.6-luna-<subscriptionToken>-eastus2-glbl"   # az cognitiveservices account deployment list
$h = @{
  'Ocp-Apim-Subscription-Key' = $key
  'Content-Type'              = 'application/json'
  'x-LLMModel'                = $dep              # MUST match $dep in the path
}
$body = '{"messages":[{"role":"user","content":"Reply with exactly: pong"}],"max_completion_tokens":16}'
Invoke-WebRequest -SkipHttpErrorCheck -Method POST -Headers $h -Body $body `
  -Uri "https://<apim>.azure-api.net/openai/deployments/$dep/chat/completions?api-version=2025-04-01-preview"
```

A healthy response is `200` with `choices[0].message.content` = `pong`, `model` =
`gpt-5.6-luna-2026-07-09`, and `content_filter_results` **present with
`"filtered": false`** — that last part is the live proof that the annotate-only RAI policy
is attached (filtering disabled, annotation still returned). Missing
`content_filter_results` entirely means the policy is not applied; see
`scripts/tests/test_rai_policy.py`.

Deployment names are catalog-derived (`<model>-<subscriptionToken>-<region>-<sku>`), so
list them rather than reconstructing them by hand:

```powershell
az cognitiveservices account deployment list -g <rg> -n <foundry-account> --query "[].name" -o tsv
```

### 7.12 `RequireCustomHostnameInEnvironment` on a managed certificate

```text
RequireCustomHostnameInEnvironment: Creating managed certificate requires hostname
'<host>' added as a custom hostname to a container app or route in environment '<env>'
```

The **first** bind of any vanity hostname cannot converge in a single provision, and this
is a property of Container Apps, not a bug in the template. Azure will not issue a managed
certificate for a hostname that is not already a custom hostname in the environment — but
`web.bicep` / `gateway.bicep` declare the certificate and the ingress binding together, and
ARM creates the certificate first because the app depends on `webCert.id`. The resource
that would introduce the hostname is blocked on the hostname already existing.

It fails ~20 minutes in, after the Foundry accounts, gateway, and data tier are built, so
it reads like a late infrastructure fault rather than an ordering precondition.

Fix — register the hostname once, then let Bicep do the rest:

```powershell
az containerapp hostname add -g rg-ai4ia-<env> -n ca-web-<env> --hostname <host>
azd provision
```

`hostname add` creates the hostname with `bindingType: Disabled` and no certificate, which
is exactly the precondition. `azd provision` then issues the certificate and flips it to
`SniEnabled`. Confirm both:

```powershell
az containerapp show -g rg-ai4ia-<env> -n ca-web-<env> `
  --query "properties.configuration.ingress.customDomains[].{name:name,binding:bindingType}"
```

**The GitHub Actions deploy already handles this** — the *Preflight custom-domain bindings*
step registers any unregistered hostname before `azd provision`, so setting the repo
variables and re-running is sufficient. You only do it by hand when provisioning locally.

If `hostname add` itself fails, the problem is DNS, not ordering: that command is where
Azure validates domain control. It needs `CNAME <host>` → the app's
`*.azurecontainerapps.io` FQDN **and** `TXT asuid.<host>` = the app's
`customDomainVerificationId`, both visible to a public resolver. Check against one
directly — a corporate resolver can cache a stale target for the full TTL and show you the
*old* environment long after the record is correct:

```powershell
$ns = (Resolve-DnsName <zone> -Type NS -DnsOnly).NameHost
Resolve-DnsName <host> -Type CNAME -Server (Resolve-DnsName $ns[0] -Type A).IPAddress
```

The full cutover sequence is in
[greenfield standup §6.2](./greenfield-standup.md#62-bind-custom-domains-optional).

### 7.13 "This browser can't play the returned audio format" (Speak / TTS)

The browser reports `MEDIA_ERR_SRC_NOT_SUPPORTED` even though the response carries a
valid `audio/*` `Content-Type`, so every content-type check between Foundry and the
`<audio>` element passes and nothing logs an error.

**Cause.** The APIM outbound policy sets the `TOKENPROCESSOR` response header, which
tells SimpleL7Proxy to stream the body through `JsonStreamProcessor` to extract token
usage. That processor reads the stream with a `StreamReader` and re-emits it with
`WriteLineAsync`, which is **lossy for anything that is not text**: bytes that are not
valid UTF-8 become U+FFFD (`ef bf bd`) and raw `0x0D`/`0x0A` bytes are consumed as line
terminators and rewritten as the platform newline. Applied to an mp3 this produces UTF-8
mojibake of roughly double the original size while the `Content-Type` survives intact.

The policy now gates that header on a text content type (`application/json` or `text/*`),
so binary bodies fall through to the proxy's byte-clean pass-through processor. The API
additionally sniffs the container signature before labelling the response and returns
`502 ... is not valid <fmt> audio` rather than serving a payload the browser can only
reject opaquely.

**Confirm which hop is at fault** by comparing the first bytes from APIM directly against
the same call through the proxy. mp3 must start `ID3` or `ff fx`; `ef bf bd` is the
corruption signature:

```powershell
# through the proxy (the path the API uses)
$dep = "gpt-4o-mini-tts-<env>-<region>-glbl"
$h = @{ 'S7P-KEY' = $proxyKey; 'Content-Type' = 'application/json' }
$b  = @{ input='Hi.'; voice='alloy'; response_format='mp3'; model=$dep } | ConvertTo-Json
Invoke-WebRequest -Method POST -Headers $h -Body $b -OutFile out.bin `
  -Uri "https://<proxy-host>/openai/deployments/$dep/audio/speech?api-version=2025-03-01-preview"
'{0:x2} {1:x2} {2:x2}' -f [IO.File]::ReadAllBytes('out.bin')[0..2]
```

Swap the host for `https://<apim>.azure-api.net` with `Ocp-Apim-Subscription-Key` and an
`x-LLMModel` header to isolate APIM. If APIM is clean and the proxy is not, the
`TOKENPROCESSOR` guard has regressed — see
`test_tokenprocessor_is_only_set_for_text_response_bodies`.

Anything else routed through the proxy that returns a binary body (image or video bytes,
file downloads) fails the same way, so fix the header rather than special-casing audio.

### 7.14 A malformed request returns `429 Requeue Message` with an empty body

The caller sends something Foundry genuinely rejects — an unsupported
`reasoning_effort` value, a bad parameter for the model — and instead of the `400`
explaining what is wrong, the client gets `429`, an empty body, `retry-after-ms:
9999`, and (through the proxy) eventually `No active hosts were able to handle the
request`. The request is not a capacity problem and no amount of retrying will make
it succeed, so the status code sends every layer above it down the wrong path.

**Cause.** APIM's outbound classifier treated *every* `400` as a temporary error.
The intent was narrow: an Azure OpenAI `context_length_exceeded` 400 really does
depend on which backend was chosen (a PTU deployment with a smaller window), and
the retry loop deliberately skips PTU backends once `contextWindowExceeded` is set.
That single legitimate case was implemented by widening the classifier to all 400s.

Three harms compound from the one misclassification:

1. The request is retried twice upstream even though it is deterministic.
2. `isTempError` also gates the throttle block, so a malformed request **parks a
   healthy backend for 10 seconds for every other caller in that region** (marks
   were regional then; see *Throttle scope* below). One client looping on a bad
   parameter degrades the whole deployment.
3. `Return429` replaces the response with `429 Requeue Message` and an empty body,
   destroying the provider's own diagnostic. The proxy then correctly honours the
   requeue headers and retries across backends, multiplying the cost.

This is the same bug class as §7.10 (a `401` laundered into a retryable `429` in
the *authorization* stage); this one is in the *backend-response* stage.

**Fix (already in the policy).** `isRetryableBadRequest` parses the 400 body once
for `error.code == "context_length_exceeded"`; `isTempError` gates its 400 disjunct
on that variable; `contextWindowExceeded` reuses the same decision instead of
re-parsing; and the throttle gate no longer lists a bare `400`. `isPermError`'s
lower bound moved from `> 400` to `>= 400` at the same time — **this coupling is
load-bearing.** A 400 excluded from `isTempError` but not admitted to `isPermError`
would be *neither*, which leaves `RetryRemaining` true and reinstates the exact
retry loop the change removes.

**Confirm the fix is live** by sending a value the model rejects and checking that
the real error survives, then that the backend was not parked:

```powershell
$dep  = "gpt-5.6-sol-<env>-<region>-glbl"
$h    = @{ 'S7P-KEY' = $proxyKey; 'Content-Type' = 'application/json' }
# NOTE: do not send x-LLMModel through the proxy - it derives and adds it itself
# from the path, and a second copy returns 400 model_path_mismatch (see 7.11).
$body = @{ messages=@(@{ role='user'; content='hi' }); reasoning_effort='minimal' } | ConvertTo-Json -Depth 5
try {
  Invoke-WebRequest -Method POST -Headers $h -Body $body `
    -Uri "https://<proxy-host>/openai/deployments/$dep/chat/completions?api-version=2025-04-01-preview"
} catch {
  $_.Exception.Response.StatusCode.value__       # expect 400, NOT 429
  (New-Object IO.StreamReader($_.Exception.Response.GetResponseStream())).ReadToEnd()
}
```

Expect `400` with a body naming the unsupported value. A `429` with an empty body
means the classification has regressed — see
`test_a_malformed_400_is_a_permanent_error`. Immediately re-send a *valid* request
to the same deployment: it must return `200`. If it returns `429` for ~10s, the
throttle gate is still admitting plain 400s.

**Side effect worth knowing:** while this bug was live, the system could not be
probed for which parameter values a model accepts, because each rejection threw the
backend into a throttle that made the *next* probe report a false `429`. Any such
probe needed 11+ seconds of spacing between attempts.

**Throttle scope.** A throttle mark parks one deployment in one region, not every
caller of that regional endpoint. Foundry quotas and rate limits are per
deployment, so marks are keyed by `throttleId` (a hash of endpoint, region label
and deployment) rather than by the regional `affinity` id. `affinity` still serves
request affinity (`x-backend-affinity`). A 429, 5xx, timeout or context-length 400
parks only the deployment that returned it: the request fails over to another of
that model's regions when one exists, and other models in the same region stay
routable. Marks are best effort. All marks for the API share one APIM cache entry:
across concurrent requests the last writer wins, and the entry expires 60 seconds
after its last write, so a longer `Retry-After` is not remembered past that.

### 7.15 A terminal 4xx returns the right status with `Content-Length: 0`

Fixing §7.14's classification exposed the second half of the same problem. Verified
live immediately after that deploy: the malformed request returned

```
HTTP/1.1 400 Bad Request
backendlog: ... 0.080s StatusCode: 400 - Perm Error
content-length: 0
```

Correct status, correct classification, `THROTTLED: (none)`, one attempt, no
`S7PREQUEUE` — and still no way to tell *what* was wrong.

**Cause.** APIM's `<return-response>` **replaces the response wholesale**. The
permanent-error branch set a status and three diagnostic headers but had no
`<set-body>`, so the provider's body was silently discarded. This applied to every
terminal 4xx from Foundry, not just the malformed-parameter case: an unsupported
value, an unknown deployment, a content-filter block, an expired data-plane
credential — all arrived as a bare status. The reason only ever lives in the body,
so the effect was that no client-side error was actionable without reproducing the
call outside the gateway.

**Fix (already in the policy).** The permanent-error `<return-response>` now
re-emits the upstream body and its `Content-Type`, falling back to the previous
synthetic `{statusCode, statusReason}` JSON only when the upstream body is empty or
unreadable. The body is read with `preserveContent: true` — the same read
`isRetryableBadRequest` already performs — so no extra buffering is introduced.
Pinned by `test_a_permanent_error_returns_the_upstream_body`.

**Confirm.** Re-run §7.14's request and check `Content-Length` is non-zero and the
body names the offending value. If the status is right but the body is empty, a
`<set-body>` has been dropped from the permanent-error branch.

### 7.16 Responses-API turns leave a 30-day copy of user content at the provider

Applies to the models the catalog marks `"api": "responses"` (the flagship
reasoning models that `400` on chat completions — see §7.11). Nothing fails; this
is a silent governance gap, so it will not surface as an error.

**Cause.** The Responses API has a `store` parameter that chat completions has no
equivalent of, and it **defaults to `true`**. Every turn therefore leaves the
prompt and the model's output retrievable from `GET /responses/{id}` for 30 days,
outside the app's own store. AI4IA keeps conversation state in Cosmos scoped per
user (`AGENTS.md` rule 4) and this client re-sends full history each turn rather
than chaining with `previous_response_id`, so the retained copy is never read back
— it is purely a second, ungoverned store of user content.

**Fix (already in the client).** `build_responses_request` sends `"store": false`
on every Responses turn, streaming and non-streaming alike. Pinned by
`test_responses_requests_opt_out_of_provider_side_storage`.

**Confirm** against a Foundry account directly (this is a data-plane property, so
it is easiest to see without the gateway in the way):

```powershell
$key  = az cognitiveservices account keys list -n <account> -g <rg> --query key1 -o tsv
$base = "https://<account>.cognitiveservices.azure.com/openai"
$body = '{"model":"<deployment>","input":[{"role":"user","content":"say pong"}],"max_output_tokens":16384,"store":false}'
$r = curl.exe -s -X POST "$base/responses?api-version=2025-04-01-preview" `
  -H "api-key: $key" -H "Content-Type: application/json" --data $body | ConvertFrom-Json
$r.store                                    # expect False
curl.exe -s -o NUL -w "%{http_code}" -X GET "$base/responses/$($r.id)?api-version=2025-04-01-preview" -H "api-key: $key"
```

Expect `store: False` and **404** on the retrieval. A `200` means the turn was
stored: `store` has been dropped from the request body.

**If turn chaining is ever added**, do not flip `store` back to get reasoning
continuity. Request `include: ["reasoning.encrypted_content"]` and pass the
encrypted reasoning items forward — that is the stateless-mode equivalent and
keeps the content in the app's control.

### 7.17 `App Configuration sentinel` fails after a long provision (`AADSTS700024`)

Symptom — **Provision infrastructure** finishes the ARM deployment, then the
postprovision smoke gate reports:

```text
[FAIL] App Configuration sentinel - Entra-authenticated set failed within the 900-second budget after 29 attempt(s)
```

Every other gate passes, and the workflow rolls back to the captured revisions.
The deploy identity's Microsoft Entra sign-in log shows every token request for
**Azure App Configuration** failing with
`AADSTS700024: Client assertion is not within its valid time range`, while
Azure Resource Manager and Cognitive Services tokens are still issued.

Cause — the gate used to write the key with the Azure CLI (`--auth-mode login`).
`azure/login` hands the CLI one GitHub OIDC assertion at login, and the CLI keeps
presenting it whenever it needs a token for a resource it has not cached yet. The
assertion is short-lived. The model-deployment and Content Understanding gates ask
`azd auth token` for their ARM and Cognitive Services tokens, so they kept working;
App Configuration was the only data plane the CLI was asked for. Once a slow
provision pushed that first request past the assertion's lifetime, every retry
failed the same way. In the failed release the first request came about
14.4 minutes after login; the previous release passed after about 5.5 minutes,
which is why the path looked healthy.

Fix — the gate now mints a token with
`azd auth token --scope https://appconfig.azure.com/.default` on every attempt and
sets the key through the data-plane REST API. azd's GitHub federated credential
fetches a new OIDC assertion for each token, so provisioning time no longer
matters, and no workflow, identity, role or secret changed. If the gate still
fails:

1. Read the App Configuration token requests in the sign-in log.
   - `AADSTS700024` again means the token came from the Azure CLI fallback, so
     `azd auth token` failed. Confirm the job still runs
     `azd auth login --federated-credential-provider github` with
     `id-token: write`.
   - Issued tokens mean the write itself failed. Confirm the deploy principal
     still holds **App Configuration Data Owner** on the store, since a new
     assignment can take up to 15 minutes to propagate, and that `Warm:Sentinel`
     is not locked.
2. Rerun the workflow:

   ```powershell
   gh workflow run deploy.yml -f provision=true --ref main
   ```

The gate reports only an attempt count on purpose. It never prints the token, the
`Authorization` header, a response body or exception text, so the sign-in log is
where the cause shows up.

#### The same expiry later in the job: `Preflight the post-deploy canary token` fails

Symptom — provisioning and every postprovision gate pass, including the sentinel,
but **Preflight the post-deploy canary token** fails with its error
`The deploy identity could not obtain an access token for the API audience`,
although nothing about the API app registration changed. Nothing rolls back,
because the preflight runs before any revision changes.

Cause — the same one-time assertion. Both canary token steps asked the Azure CLI
for a token for the API audience, a resource it had not cached. These are the
Azure CLI's token requests for a new resource on the deploy runs, in minutes after
the job's single `azure/login`:

| Minutes after login | Request | Result |
|---|---|---|
| +7.7 | Canary preflight (previous run) | Issued |
| +8.6 | Canary token (previous run) | Issued |
| +8.6 | `az acr login` in the image build | Issued |
| +11.1 | Canary preflight | `AADSTS700024` |
| +14.4 | App Configuration sentinel (the failure above) | `AADSTS700024` |

So the CLI's assertion lasts about 10 minutes. After that, every CLI token for a
resource it has not cached fails. Azure Resource Manager calls keep working only
because that token was cached at login, and it lasts about 60 to 90 minutes.

Fix — two changes in `deploy.yml`:

1. **Refresh the Azure CLI login after provisioning** runs directly after
   **Provision infrastructure**. It is the same pinned `azure/login` step, with the
   same identity and inputs, so it adds no permission. It restarts the 10-minute
   window before the legacy-role check and the image build's `az acr login`. It has
   no `if:`, so it also runs when a manual run skips provisioning, and it never runs
   after a failed step.
2. Both canary token steps ask `azd auth token --scope "${AI4IA_ENTRA_AUDIENCE}/.default"`
   first, and use the Azure CLI only when azd returns no token. That is the scope
   the CLI derives from `--resource`. Only a single line without whitespace counts
   as a token. The error messages, the `::add-mask::` handling and the rollback
   exclusions are unchanged.

The refresh restarts the window; it does not remove it. A new step, hook or script
that needs a token for a resource the CLI has not cached must use `azd auth token`
the same way, as the postprovision helpers and both canary token steps do.

If the preflight still fails, read the API-audience token requests in the deploy
identity's sign-in log:

- `AADSTS700024` means the request came from the Azure CLI fallback, so
  `azd auth token` failed first. Confirm the job still runs
  `azd auth login --federated-credential-provider github` with `id-token: write`.
- Any other failure is the grant itself. The API app registration needs a service
  principal in this tenant, and an app role for the deploy identity if the app
  requires assignment.

Then rerun the workflow as above.

### 7.18 `Provision infrastructure` fails immediately: `error unmarshalling Bicep template parameters`

Symptom — **Provision infrastructure** fails within seconds of
`Initialize bicep provider`, before any resource changes:

```text
ERROR: deployment failed: initializing provisioning manager: resolving bicep parameters file: error unmarshalling Bicep template parameters: invalid character 'v' after object key:value pair
```

The **validate deployment configuration** job passed, and so did
`validate-feature-prereqs.py`, which reads the variable from its own environment
and parses it directly.

Cause — azd substitutes environment values into `infra/main.parameters.json` as
raw text. For each string parameter, azd 1.29.0 marshals the entry to JSON,
replaces each `${NAME}` token with the value unescaped, and parses the result
again (`loadParameters` in azd's `pkg/infra/provisioning/bicep/bicep_provider.go`).
A value containing a double quote ends the JSON string early. Deploy run
36259812510 on 2026-09-26 was the first run with a JSON-valued variable set:
`AI4IA_GROUP_POLICY_JSON` held valid strict version-1 policy JSON, so
`{"value": "${AI4IA_GROUP_POLICY_JSON=}"}` became `{"value":"{"version": 1, ...}"}`.
`AI4IA_CLAUDE_BINDING_JSON` and the secret `AI4IA_PROXY_PROFILE_PROJECTION_JSON`
had the same latent defect. None of the three had ever been set in CI, so it
stayed hidden.

Fix — the parameters file now reads a base64 transport of each JSON-valued
variable, and `main.bicep` decodes it. The API and proxy receive the same final
values as before, and an unset variable still deploys an empty string. See
[JSON-valued variables](../configuration-reference.md#json-valued-variables).

1. Keep the raw JSON in the `AI4IA_GROUP_POLICY_JSON` or
   `AI4IA_CLAUDE_BINDING_JSON` variable, or in the
   `AI4IA_PROXY_PROFILE_PROJECTION_JSON` secret. Do not escape or encode it.
2. Never create an `*_JSON_B64` variable or secret. **Derive azd transports for
   JSON-valued variables** writes the transports before provisioning and masks
   the secret-derived one, and the preprovision hook derives them for a local
   `azd provision`.
3. Rerun the workflow:

   ```powershell
   gh workflow run deploy.yml -f provision=true --ref main
   ```

The prerequisite check names what it refuses:

| Message | Meaning | Fix |
|---|---|---|
| `... does not carry ...` | A transport was set by hand or is stale, usually because the check ran outside the hook | Remove the transport and run through `azd provision`, `azd hooks run preprovision` or the workflow |
| `... is not the canonical UTF-8 base64 transport ...` | The transport was edited, wrapped or re-encoded | Same fix |
| `... substitutes ... directly ...` | A raw `${*_JSON}` token is back in `main.parameters.json` | Read the `*_JSON_B64` transport instead; see `scripts/_json_transport.py` |

## API-only private Cosmos recovery

**Source preparation is not activation.** The default `legacy` phase creates no
private resources, and Cosmos `publicNetworkAccess` is **Disabled in every
phase**. Never deploy a public-network restoration or policy exception to work
around this boundary. The original API without VNet integration cannot reach
that account. A green source PR does not mean this incident is resolved.
One explicit migration authorization can cover candidate, drain/activation and
web cutover **conditionally on the recorded proofs below**; three separate human
round trips are not required. Phase readiness never supplies permission. Set the
approved candidate phase/prefixes before the first approved merge/deploy; an
unset legacy default neither opens Cosmos nor claims restoration.

### Trusted-main preview-first bootstrap

The reviewed migration code must reach `main` before using production OIDC;
feature-branch credentials or a trust-policy exception are not substitutes.
Set the reviewed candidate phase/CIDRs and disable the model canary **before**
the approved merge. A pending-migration push selects **preview only**. An
unconfigured or malformed phase/state fails before execution; it does not
default to deploying the original API.

The existing workflow retains its main-only admission, identity and job grants.
It resolves current targets first, then previews one direct resource-group
module with ARM **Provider** validation, except for the separately approved
activation/web template PATCHes described below. The full-root migration preview is
retired: its nested API/web modules were short-circuited and its unrelated
APIM/model reconciliation exceeded the approved write-set. Do not suppress those
diagnostics or broaden the migration allowlist. Ordinary post-migration root
deployment remains a separate path.

The finite `private_step` input selects `foundation`, `candidate`, `activate` or
`cutover`. Foundation uses `api-private-network.bicep` directly (eight resources).
Candidate uses the shipping `api.bicep`. Activation and web cutover use the
exact raw-state/template PATCH contract, not a full-ARM app update.
Scoped app modes do not redeploy diagnostic settings or the web certificate.
API activation preserves its existing discovery tag: only its staging flag and
maximum replicas change. The normal root remains responsible for later
diagnostic/alert/discovery reconciliation.

Recorded API/web module inputs supply only non-secure parameter candidates.
Their types must match the current compiled module; stable current serving
configuration and the fully expanded preview must also agree outside the
approved differences. A historical deployment record alone proves nothing.
Location identity comes from the explicit subscription's ARM `locations`
metadata (`2022-12-01`), not arbitrary punctuation/whitespace stripping. The
approved canonical name and its unambiguous `displayName` identify the same
Region (for example, `eastus2` and `East US 2`). Packet parameters use the
canonical name; bindings retain the raw snapshot/recorded labels and the exact
ARM location ID separately. The same evidence governs resource Create/Modify
comparisons. Missing, different, unknown or ambiguous regions refuse; only the
two exact DNS resources use global placement. The locationless DNS-zone-group
child does not infer a region from a missing field. Do not replace the scoped ARM
GET with an unscoped CLI default if a convenience command rejects `--subscription`.
The candidate's always-emitted metrics self-reference must change from the exact
legacy API resource ID to the exact private API ID. Validate both ends against
the bound scope before comparing that field; missing, stale or foreign IDs
refuse. Other metric/resource settings remain unchanged.
Current secret names and Key Vault references are metadata, not exported values.
The default-off API mode derives the same-group old/private source and private
target and fixes the existing API UAMI. ARM resolves literal secrets server-side;
Key Vault references remain unchanged references. No CLI `listSecrets`, secret
output, arbitrary source ID, new key or role is introduced. An unprotected or
unrecognized provider secret-value representation fails closed. Offline compile
controls are not live provider masking or resource-coverage evidence.

Candidate creation inherits server-side from the **different** legacy app.
Activation does not reuse that full-ARM path. An October26 attempt passed
what-if but ARM create validation rejected the duplicate existing/target app
declarations; replacing the symbol with the full resource ID then failed
read-only validation on a circular self-secret read. Neither attempt changed
the app. Do not fetch secret values or assume name-only secret retention to
work around this provider boundary. Candidate and ordinary Bicep paths remain
unchanged; activation has the separately approved template-only PATCH below.

Scoped command failures retain a bounded sanitized error class, recognized
ARM code, redacted target and message. The optional stderr capture is
memory-only and capped at16KiB; overflow or unrecognized shapes withhold detail.
Messages reuse the existing rollout credential redactor, redact quoted values
and opaque tokens, and omit URLs. Ordinary image verification still discards
stderr by default. Failures remain failures: no output, deadline, admission,
signature or replay check is bypassed, and no diagnostic code alone establishes
the write outcome. Determine that through the exact deployment/app readback
and bounded activity evidence before considering a new claim.

The two recovery flags deliberately emit lowercase `'true'`/`'false'` literals:
ARM `string(bool)` emitted `"True"` in the candidate preview. The guard remains
strict. WebIQ's no-key Entra branch uses `!hasWebIqKey`, so an inherited API key
retains the existing key-based mode instead of enabling an additional fallback.

### Candidate secret metadata proof

Azure's native what-if projection also masks secret **names** and environment
`secretRef` strings. Count or array position cannot establish their identity.
The candidate uses a source-bound preview followed by a mandatory live gate.
At preview:

1. `scripts/_private_metadata.py` evaluates the actual compiled API resource's
   secret and environment expressions, with bounded syntax, recursion, work and
   collection sizes. It has no network operations. `listSecrets` evaluates only
   to the exact existing application's named value origins; no credential is
   resolved. Unknown syntax/functions, ambiguous selectors, supplied secret values,
   changed value origins or references fail. The derived names, source kinds,
   Key Vault URLs/identities and env reference map must equal the existing
   application's same-version raw ARM metadata. The template, parameters and
   descriptor digests stay bound in the preview.
2. Native what-if must have the same secret count and an unordered match of the
   declared source kinds. Every unmasked field must agree; every masked env ref
   must occur on the exact source-declared env name. Added/removed names, duplicate
   known names, value/ref swaps and unexpected fields fail. This is recorded as
   `secretMetadataProof: "source-bound; native masked"`. Separately proven
   metadata is excluded from the remaining value comparison, never filled from
   the baseline by array index or guessed from a mask.

Immediately after the worker-suppressed candidate's ARM creation, the same
helper verifies **unmasked live** names, stored source kinds, Key Vault identities
and env refs, plus both recovery flags. This gate runs before any operator
readiness/options proof, legacy drain or activation. Platform health probes
remain the declared automatic probes; they are not operator acceptance.
On mismatch or unavailable metadata, deactivate only the exact candidate's
active revisions, confirm inactivity, and stop with the legacy app untouched.
Do not delete anything or replay an uncertain containment operation. A failed
containment is explicitly unknown. The existing execution artifact retains the
post-create result even when the guard returns failure.

No secret values are requested or logged in either part. Ordinary deployment,
user identities, resource permissions and the original secure server-side
inheritance remain unchanged.

The remaining comparison admits only captured representation pairs: `Auto` and
`auto` for the same ingress enum; null optional template fields
`initContainers`, `serviceBinds`, `terminationGracePeriodSeconds`, `volumes` and
`scale.rules` versus omission; null `maxInactiveRevisions` and empty
`identitySettings` versus omission. An empty env `value` may be absent only when
the bound source proves that exact env name has an empty value. Null is not an
empty string, and a populated setting, changed credential mode, different
ingress/registry/identity or other value still fails the original comparison.

### Preview packet handling

Parameter files stay private in the ephemeral runner and are never uploaded.
Preview-only files are removed immediately. An authorized apply retains the exact
compiled template/parameters until the single scoped operation, then removes the
private parameters even on failure. Only sanitized resource/field changes,
scope, hashes and a binding are retained.

Preview cannot run provider registration, hostname mutation, provisioning,
image pushes, attestations, deployment, model/options canaries or rollback.
Each later step requires the separate execution gate, and a successful preview
never opens it. Unreviewable, destructive, out-of-scope or incomplete ARM
changes refuse; no permission or public-network fallback exists.
Rejected previews still retain a bounded report with diagnostic code/level and
validated resource IDs/property paths. Messages, expressions, additional-info
values, before/after payloads and parameters are never copied into that report.
Unknown diagnostic shapes remain failures; a rejected report has no binding,
`executionAuthorized=false`, and a nonzero command outcome.
ARM Create changes may omit `delta`; the native CLI serializer can emit it as
null. Only Create accepts those two representations, and its complete expanded
`after` snapshot still passes every resource/region/identity/secret check.
Modify requires a nonempty valid delta array; other wrong types never become an
empty list. Rejected evidence records only delta presence/type, not its values.
An older rejected report without those fields does not establish its original
delta shape, and a truncated rejection report never proves complete scope.
For the exact **new VNet Create** only, omitted `dhcpOptions` is the documented
[Azure-provided DNS default](https://learn.microsoft.com/azure/virtual-network/virtual-networks-name-resolution-for-vms-and-role-instances#specify-dns-servers).
The existing explicit empty DNS list remains valid. This is not a general
missing-field rule: explicit null/false/scalar/empty-object/malformed DHCP,
nonempty DNS lists and subnet DNS overrides refuse, as do DNS changes to an
existing VNet. IaC does not install a DNS IP. All address/subnet/count/name/
prefix/delegation/endpoint checks remain mandatory.
The report separates these blocker categories and records only fixed comparison
flags and bounded counts/representation metadata. Omitted DNS has no observed
server count; it is not reported as a measured empty list. Old field-only reports
cannot establish unretained subnet values or prove that DNS was the only mismatch.

The original six-resource foundation was subsequently associated with two
default-rule NSGs by corporate subscription-governance automation, not Azure
Policy. Source now retains the same
`vnet-<workload>-<environment>-api-private-api-nsg-<location>` and
`vnet-<workload>-<environment>-api-private-cosmos-nsg-<location>` resources and
their exact respective subnet associations. The two additions explain the
eight-resource source inventory; historical six-resource receipts remain valid
historical evidence, not rewritten descriptions of later governance writes.
Both NSGs declare an empty custom `securityRules` list. The native what-if
`NoChange` snapshots can omit their entire properties object. Only that
absence (or an omitted rules field) can use a fresh raw ARM GET of the exact NSG
at the same API version; the GET must prove explicitly present empty rules,
Succeeded, the exact Region and subnet association. Null, malformed and nonempty
rules refuse rather than falling back. The preview binds the stable GET digest,
including ETag, and the artifact separately records its actual observation time.
Apply re-reads and matches that digest immediately before the write and rechecks
binding freshness; a changed ETag or rule set blocks. This preserves fresh reads
across a matching re-preview without treating new observation times as drift.

The already-applied foundation body also produces five reviewed what-if echoes.
Their narrow admission keeps the original Modify paths and raw change digest
visible, labeled `reviewed_source_identical_echo`; it does not claim NoChange.
Each exact resource/type/Region must have identical remaining before/after
content, and each declared delta must match the captured values:

| Exact foundation resource | Allowed echo |
| --- | --- |
| VNet | `privateEndpointVNetPolicies`: `"Disabled"` to absent |
| Private endpoint | `isIPv6EnabledPrivateEndpoint`: Boolean false to absent |
| DNS VNet link | `resolutionPolicy`: `"Default"` to absent |
| DNS zone group | One `cosmos-sql` config with unchanged exact zone ID; only validated id/type/etag/provisioningState/recordSets response metadata may disappear |
| Container Apps environment | `peerAuthentication.mtls.enabled` and `peerTrafficConfiguration.encryption.enabled` remain false in their exact omitted objects; `dynamicJsonColumns` is false to absent; customerId is the current exact workspace GUID to the exact original unresolved `reference()` or the same GUID |

The customer GUID is read from the exact existing workspace and bound, never
hardcoded or inferred from a reference string. The IPv6 field is not exposed by
the published writable schema: no unsupported property is added to Bicep.
These are owner-reviewed echoes of the identical body already applied, not a
general equivalence between missing and false. Unexpected paths, values,
changes hidden outside delta, NSG modifications and subnet detachments fail.
No rule, mTLS, peer encryption, DNS-resolution or public-access change is implied.

This is an external **workload-profile** environment with a Consumption profile,
not the legacy Consumption-only environment type.
[Microsoft's networking contract](https://learn.microsoft.com/azure/container-apps/firewall-integration)
routes public ingress through the managed resource group's public IP rather
than the user subnet. The
[default NSG rules](https://learn.microsoft.com/azure/virtual-network/network-security-groups-overview#default-security-rules)
already allow AzureLoadBalancer probes before the final inbound deny. Do not
add internet/client inbound rules, an exemption, a new networking component or
an unsupported source restriction to make this source adoption pass. Runtime
DNS and real API acceptance remain separate gates.

For an approved phase, first run the existing workflow on main with
`operation=preview` and the exact `private_step` (the initial pending push previews
foundation only). Review
the `private-preview-<run>-<attempt>` report and its exact source, phase, CIDRs,
resource deltas and current execution blockers. Then dispatch:

```powershell
gh workflow run deploy.yml --ref main -f operation=deploy -f provision=true -f private_step=foundation -f preview_binding="<binding from the reviewed foundation report>"
```

That dispatch runs a **fresh** what-if and requires the same source, phase,
resolved parameters and resource delta within 30 minutes. Changed/expired
bindings fail. Scoped apply rechecks current main, source/parameters, current
configuration, expiry and strict worker/identity/readiness admission, then applies
the exact saved files with `az deployment group create`, never the root or azd
provision. A binding-derived deployment name refuses an observed earlier claim
or an uncertain absence read. Existing workflow serialization and the sole
operator lane are required; this is not a distributed create-only ARM fence.
An uncertain write is never automatically replayed. This binding is
an anti-drift receipt, not a grant: the operator must still have the documented
conditional migration approval. A preview may describe a blocked transition;
execution still requires the current strict worker/identity/readiness checks.

After observed completed private cutover (new backend selected, candidate mode
off, legacy replicas absent and private readiness passing), default `auto`
preserves ordinary releases and their existing verification. Missing or
contradictory completion evidence cannot enable them. During migration provider
checks remain read-only and custom-domain registration is refused. No
`SecurityControl=Ignore` exemption tag is introduced.

### Build once before the candidate

After source/mechanism approval, the explicit `operation=image`, `provision=false`
candidate-phase operation builds only the API. It pushes to the existing ACR,
generates SPDX and runs the existing signed SLSA/SPDX and local-generated-file
parity checks. No resource provisioning, worker/traffic change, model call or
ordinary application deployment can run in this lane. Missing web/proxy evidence
never selects this mode implicitly.

The producer retains `private-api-image.json` with the exact repository/main
commit, run/attempt, API digest and canonical fingerprint of its original
generated SPDX. Supply this unchanged JSON as `api_image_receipt` for candidate
preview and apply. The consumer uses the existing checksum-pinned GitHub CLI and
shared verification policy against published attestations: exact issuer,
workflow, repository, main source/signer commit, producer run/attempt/event,
GitHub-hosted runner, image subject, SLSA and SPDX are required. The SPDX must
be fetched from the approved image registry with `--bundle-from-oci`, not the
CLI's default GitHub attestation lookup. Ordinary same-run verification keeps
its exact local `--bundle` path. The SPDX must
match the separately supplied producer fingerprint; the consumer never derives
its expected fingerprint from its own response. No new token permission, trust
exception, replacement verifier or rebuild is used.

An apply does not build another image. A new head, substituted digest, missing
predicate, different producer or changed original inventory refuses. Ordinary
three-service production verification remains same-run and complete. Keep the
image receipt and both preview/execution artifacts with the operator's review.

### Private-phase API image producer

The separate `operation=private-image` lane is default-off behind
`AI4IA_API_IMAGE_PRODUCER_ENABLED`. It requires an explicit `workflow_dispatch`
from `main`, `AI4IA_API_NETWORK_PHASE=private`, no pending or blocked migration,
`provision=false`, and an `image_source_sha` identical to the workflow's
`GITHUB_SHA`. It remains independently admissible while
`AI4IA_DEPLOYMENT_ENABLED=false`; the candidate-phase `operation=image` gate and
its restrictions are unchanged.

This lane builds only the API artifact in the existing ACR, scans the exact
registry digest for HIGH/CRITICAL vulnerabilities, and uses the existing
`deploy.yml@main` identity/source checks for signed SLSA provenance and SPDX.
It writes a producer receipt only after the signed proof and generated SPDX
fingerprint match. It has no application deploy or traffic-shift step, but it
still executes in the existing deploy job with that job's Azure/registry
identity; it does not establish a registry-only Azure role. It is not a compatible release by itself when the serving web may still call
removed API routes.

The separate `operation=private-pair` lane has its own default-off
`AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED` gate. It uses the same manual-main,
exact-source, private-phase and no-provision admission, and builds only web and
API from the same commit. Both exact digests receive a fresh HIGH/CRITICAL scan,
SPDX inventory and current-run signed SLSA/SPDX verification. The resulting
receipt and retained evidence are not consumed by a deployment path and prove
neither runtime compatibility nor readiness. The lane changes no revisions,
configuration or traffic; it still uses the existing deploy job's Azure/registry
identity. A separate reviewed web/API staging, readback and rollback procedure
is still required before either artifact can be promoted.

### Hosted OIDC read qualification

The default-off `hosted-web-one-read.yml` workflow admits one exact web-app ARM
GET, not a deployment. The reader accepts the runner-selected HTTPS endpoint
only under a single DNS label of `actions.githubusercontent.com`, following
[GitHub's OIDC communication requirements](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#communication-requirements-for-github-hosted-runners).
It rejects userinfo, other ports, fragments, control characters, redirects and
caller-supplied audiences. The issuer, audience, subject, repository, ref, source
SHA, environment, event and token-time checks remain independent and exact.

Assertion failures use fixed `phase` values: `assertion-url`,
`assertion-runtime-token`, `assertion-transport`, `assertion-response` and
`assertion-claims`. The receipt shape remains `phase`, `status`, `sha256`; it
contains no endpoint path, token, claim values or exception text. A failed read
is not an RBAC diagnosis unless it reached that layer, and a successful read
does not establish deployment, DTS or gateway-runtime permissions.

### Required paired rollout order (not an apply path)

The approved design is web first, then the selector-OFF API, then a fresh
selector-ON revision based on the serving selector-OFF revision. This order keeps
the current-main web on the existing canonical API while preserving a named
rollback at each stage. The image producer does not implement this order. The
offline helper constructs C1/C2/C3 request bodies; its only apply consumer is the
separately gated [hosted gateway release lane](#hosted-gateway-release-lane).
Web C1 is a config-only Single-to-Multiple request that
pins the exact serving R0 and contains no template. Its construction does not
qualify an apply mechanism or authorize staging.

For both API and web snapshots, the offline constructor compares writable
template intent through the existing `activation_template_projection`: it
normalizes only `revisionSuffix` and the schema-declared read-only
`resources.ephemeralStorage` in containers/init containers. It emits the C2
template with those fields omitted and preserves/rejects every other difference,
including environment values and secret references. This handles the observed
healthy R0 GET shape; offline tests do not establish that Azure accepts this
PATCH body or prove any live service behavior.

1. Construct the current-main web C1 request from the exact healthy, latest and
   ready Single-mode R0. It changes only `activeRevisionsMode` to Multiple and
   pins that named R0 at 100%; it does not change the template, canonical API
   URL, ingress or auth. No reviewed web apply/readback path is included here.
   Any later web-image C2 staging must preserve the canonical API URL and use a
   separately approved promotion, bounded app-origin smoke and retained R0
   rollback. Do not add a preview hostname, revision label or auth bypass.
2. Build the selector-OFF API candidate as a new C2 revision from the exact
   existing API image/template snapshot. C2 keeps the named R0 at 100% in
   Multiple mode and changes only the digest-pinned API image and unique suffix.
   Zero canonical traffic does **not** isolate startup/background work. The
   coordinator's ~04:20 UTC read-only production observation showed
   `AI4IA_DURABLE_WORKFLOWS_ENABLED=true`,
   `AI4IA_PRIVATE_RECOVERY_CANDIDATE=false`, and document
   understanding/compute enabled; candidate `main.py` starts
   `DurableWorkflowService` and runs document `recover_interrupted()` under
   those settings. Mixed old/new worker code may therefore act on production
   state before promotion. Preserve the current flags; do not flip the recovery
   flag as a shortcut. Before any
   candidate startup or exec, require a separately reviewed background-worker
   and mixed-version safety gate covering those stateful side effects. Until
   that gate exists, stop; no zero-traffic or loopback test is authorized.
   The source replay found mixed-version behavior changes even though the
   persistence and automation record/store files are byte-identical: the newer
   retired-tool check reached by `automation_service.advance` terminally fences
   affected runs as `context_revoked`, and a schedule tick can persist `paused`
   or record delayed occurrences over 300 seconds as `missed`. Turning scheduling
   off is therefore not a harmless drain. Source/schema parity does not prove
   worker compatibility or authorize a scheduling change.
   Likewise, task-hub active/pending counts and connected-worker counts do not
   prove quiescence: they omit sleeping schedules, pending approvals, future
   timers, and document ingestion. Zero HTTP traffic or an idle metadata snapshot
   is not a safe candidate-start condition. A reviewed gate must account for
   these paths; none is established here. Use metadata-only evidence and do not
   read orchestration content to establish worker readiness.
   Once separately cleared, qualification must use the approved native
   exec/loopback path; do not expose a revision label or shift traffic before
   independent approval. Then promote the named selector-OFF revision to 100%,
   capture its readback, and run the bounded app-origin smoke.
3. Only after R1-OFF is the fresh, healthy latest/ready serving revision at
   100%, capture a new app and revision snapshot plus rows from the bounded
   private revision reader. Any future C3 must use that R1-OFF snapshot as its
   baseline: keep R1 at 100%, add a new suffix, enable only the reviewed gateway
   selector, preserve pilot isolation as disabled, and retain the exact R1 image.
   Never construct C3 from a zero-traffic R1 while old R0 is serving, or change
   the same-image invariant. The offline C3 constructor is limited to the exact
   classified contract bytes with SHA-256
   `94c2edf581b40a2677f3f90fad76eb2fc957478e5969c5007132d35040e72cb5` and
   handoff sidecar bytes with SHA-256
   `f73a55378dbe418e92ca4ea3d0bc8e30ef6ae09778f3aebddc3525e5b571ecc4`.
   It verifies both raw-byte hashes before parsing, requires the pinned sidecar
   to report `activationReady=false`, unchanged application and zero model
   requests, and validates the manifest with the qualified
   `shared_gateway_contract.py` Git blob
   `cba0478a09c1aa5546878ad681e13fa82fc985f2`; the exact checked bytes run in
   an isolated module, not a cached import or a second disk read. That strict
   2.2 loader binds the
   manifest caller to the API's literal `AZURE_CLIENT_ID`, requires the fixed
   `managed-identity` credential, and rejects extra schema fields. The
   constructor accepts only C2's unchanged R1-OFF output as its baseline: the
   gateway selector absent or literal `false`, pilot isolation absent or literal
   `false`, and no `AI4IA_SHARED_GATEWAY_DEPLOYMENTS`, manifest variable or
   `shared-gateway-activation-manifest` reference (names are compared
   case-insensitively, and `AI4IA_MODEL_CATALOG_PATH` is refused). It produces one
   R2 request that sets the selector to literal `true` and appends exactly two
   literals: the deployment opt-in list and the byte-identical manifest JSON. Every
   other field and secret reference is preserved, and the request carries no
   `configuration.secrets`, so it neither creates nor reads a Container App secret.
   The opt-in list comes only from `--deployments` (exact ASCII bytes,
   comma-separated names, no whitespace or trailing newline) bound to a separately
   reviewed `--deployments-sha256`; the helper has no built-in model list. The
   resulting literal environment is then checked by the API's own
   `Settings.validate_shared_gateway` and `validate_shared_gateway_catalog`, with
   process environment and `.env` sources disabled and the hash-checked loader
   module bound for that call, so each opted-in deployment must be an eligible
   packaged-catalog chat/Responses deployment that resolves in the manifest. The
   packaged catalog is not hash-pinned: run the helper from the same source commit
   as the R1-OFF image. Whether Azure accepts the ~24.5 KB literal and preserves
   existing secrets for a PATCH without `configuration.secrets` is unverified.
   The offline input is classified only for this exact digest; do not commit,
   print or persist the manifest, sidecar, snapshots or generated payload in the
   shared repository. The `activationReady=false` sidecar is explicitly not
   readiness or activation evidence. A local qualification resolved all 71
   manifest model rows and rejected 213 wrong alternatives; it is not a
   substitute for a fresh app-bound snapshot or a CI/live service proof.
   A fresh R1-OFF environment-name and secret-name readback must still confirm
   this baseline before any C3 request is reviewed; do not infer or perform an
   intermediate settings or secret write.
4. C3 construction does not authorize staging, activation, traffic change or
   model requests. Worker-transition/quiescence, deployed-SDK, exact fresh
   snapshot, readiness, route-operation and streaming gates remain separate.
   Only after each is independently reviewed may a distinct approval authorize
   an API traffic shift. Keep R1-OFF as the immediate API rollback and retain
   the original API R0 and web R0 for full paired rollback. On any failed
   smoke, restore only the explicitly named prior serving revision and verify
   readback; never infer or replay an uncertain PATCH.

`prepare-gateway-cutover.py` writes request JSON only. App/revision snapshots and
the resulting payload may contain sensitive literal environment values; the C3
payload also carries the classified manifest as a literal. Never dump them to
logs or chat, commit them, or persist them in the shared repository. The CLI
rejects input/output paths inside the repository, but does not establish
filesystem ACLs or secure deletion; operators must use restricted ephemeral
storage and remove it safely. Its timestamp and revision rows are
caller-supplied, and its merge-patch model proves neither pagination
completeness, ARM conditionality, nor atomic traffic behavior. A future apply
path must use restricted ephemeral handling, preserve exact template semantics,
rerun the scoped collector, re-read exact app/revision state and the pinned
manifest binding immediately before a single write, emit only an explicit
redacted receipt, and verify the serving revision. Metadata-only proof is
insufficient.
Do not substitute
`az containerapp update --yaml` or `az containerapp secret set`: Azure CLI
2.92.0's YAML update calls `list_secrets(show_values=True)`, and `secret set`
also reads existing secret values before a full `create_or_update`. Neither is
a safe single-secret PATCH. Retain the reviewed scoped ARM request/helper path
and never print or persist secret values. Offline helper output alone is not
live-manifest readback or activation evidence. The `private-image`
and `private-pair` manual dispatches are not successful push-triggered
`foundry-assets` runs; its independent manual-dispatch path remains a separate
writer and must stay separately controlled during a freeze.

The existing `preview-api-private.py::activation_patch_command` is a different
private-recovery path, not a consumer of these C1/C2 gateway requests. It
recollects revisions through `private_revision_rows` before prepare/apply,
re-reads and binds the live app snapshots, and creates a one-attempt execution
receipt before its scoped ARM PATCH. Its request does not carry an ARM ETag
precondition, so those checks and receipts are not an atomic compare-and-swap
guarantee and do not establish C2/C3 manifest binding.

### Hosted gateway release lane

`hosted-gateway-release.yml` is the only apply consumer of the C1/C2/C3
requests. It is default-off: each dispatch needs `admit=true`, an exact
`reviewed_sha` equal to the dispatched `main` commit, the repository variable
`AI4IA_GATEWAY_RELEASE_ENABLED=true`, and exactly one `stage`. Restore the
variable to absent after the release. It runs in the `production` environment
under the `deploy-production` concurrency group with hosted GitHub Actions OIDC
(the existing deployment service principal) and plain HTTPS to ARM. It uses no
Azure CLI and no local credential, and never reads, lists, or writes
`configuration.secrets`. Run the bounded hosted OIDC read first on the same
`main` commit.

Run the stages in this order, stopping at the first failure: `c1-web`,
`c2-web`, `c1-api` (only while the API is still in Single mode), `c2-api`, then
`c3-api`. The stages behave as follows:

- **C1** writes configuration only.
- **C2** creates the exact released image with the selector off. After
  readiness and health it promotes that revision to 100% in the same run, then
  deactivates (never deletes) the previous revision. For `c2-web`, the web
  probes below must pass before promotion, and the previous revision is
  deactivated only after the serving-traffic readback passes.
- **C3** builds a fresh selector-on revision from the serving C2 revision with
  exactly the four `gpt-5.4-mini` opt-in deployments. It promotes the new
  revision only after the smoke below passes. The C2 revision stays active as
  the immediate rollback.
- **C4 (source-only, promotion blocked)** requires the exact retained C3 revision
  `ca-api-private-slurmfactory--c3-d6f03ff-82642864`, the released API image,
  selector `true`, the byte-exact four-mini allowlist and the existing manifest.
  R1 `ca-api-private-slurmfactory--c2-019c61c-53282221` must remain active,
  gateway-off and untrafficked. C4 widens only the deployment CSV: the sorted
  22-row Stage A set comprises four rows each for `gpt-5.4-mini`, `gpt-5.4`,
  `gpt-5-mini` and `model-router`, and three each for `gpt-5.2` and
  `gpt-5.4-nano` (no Sweden DataZone row for those last two). The manifest
  (`94c2edf581b40a2677f3f90fad76eb2fc957478e5969c5007132d35040e72cb5`,
  24,569 bytes) and sidecar
  (`f73a55378dbe418e92ca4ea3d0bc8e30ef6ae09778f3aebddc3525e5b571ecc4`,
  120,445 bytes) are unchanged; every inventory row must resolve through that
  pinned manifest. The exact CSV digest is derived by the source and retained
  in the receipt.

  At 0% traffic, each included row must pass one `ModelGatewayClient.complete()`
  and one normal `ModelGatewayClient.stream()` call. All these catalog rows use
  the ordinary streaming UI (`app/web/src/lib/api.ts` sends `stream: true`;
  `routers/_chat_streaming.py` calls `gateway.stream`). This is why the full
  set requires 44 calls, not because every possible provider supports streaming.
  Each call uses a fixed synthetic prompt, a bounded output limit, one
  application request per mode and at most two per deployment. The exec deadline
  scales with the selected set. Any failure stops the sequence without retry,
  fallback or automatic narrowing. Optional `--c4-exclude-deployments` is an
  explicitly reviewed, sorted, unique CSV drawn only from the 18 additions;
  it never removes a C3 row. Reported exclusions are not qualified routes.

  Native response `model` is compared in memory with the same response surfaced
  by the normal app client, including model-router; only booleans are retained.
  This proves app passthrough, not which backend served it. `x-S7P-ID` is retained
  only as a presence boolean, never route identity. **No trusted per-request
  backend deployment/account/region evidence is available.** Receipts explicitly
  say `backend_identity: "unavailable"` and usage remains null/unverified.
  Configured bindings, provider headers and aggregate metric counts cannot prove
  absence of regional substitution or balanced route swaps. Consequently C4
  unconditionally refuses promotion, even after 44 successful calls, then
  deactivates only its unpromoted candidate under the fresh-state guard.
  C3 stays at 100%; R1 is retained. There is no flag or receipt override.

  **C4 time budgets:** the component estimates (600s create polling + 900s
  readiness + 1660s full probe + 600s cleanup polling = 3760s) are not a hard
  elapsed bound: transport inactivity timeouts, inventory, DTS checks and
  readbacks add time. The Linux runner therefore arms an independent 75-minute
  process work deadline before credentials/preflight, with a separate 15-minute
  guarded-cleanup reserve after a known failure. The apply step has 100 minutes;
  checkout/setup/install/upload have 5/5/15/5-minute caps, totaling at most 130
  minutes, inside C4's 150-minute job. Other stages keep their 60-minute job.
  Unsupported deadline facilities refuse before credentials or writes.

  The wrapper's C4 default/minimum execution budget is 10800 seconds (180
  minutes), beginning when the exact `release` job starts, not when the workflow
  is bound. Queue/approval waiting has a separate 24-hour bound. Shorter or
  nonfinite budgets, or missing job-status evidence, refuse; there is no
  automatic cancellation or redispatch. Other stages retain the 3600-second
  default. A deadline during a write/poll is **uncertain**, never replayed or
  followed by speculative cleanup. Reserved time permits a guarded cleanup
  attempt, not guaranteed physical deactivation: transport/auth/state uncertainty
  or a cleanup deadline can leave the untrafficked candidate for operator review.
  These limits do not renew credentials or grant additional authority.

  The distinct **`rollback-c4-api`** recovery accepts only a serving C4 with its
  pinned identity/configuration and the exact still-active, healthy C3 with its
  image, selector, allowlist and manifest pins. It compares protected templates
  before the write, allowing only C4's reviewed opt-in delta and suffix. The
  serving C4 need not be healthy: an unhealthy C4 still needs emergency rollback.
  It writes one traffic PATCH to C3 100%,
  verifies traffic and C3 health again, and never replays an uncertain write.
  It does not deactivate C3, R1 or the rolled-back C4. Legacy `rollback-api`
  continues to accept gateway-off release targets only; it cannot select C3.
  **`deactivate-api`** can then deactivate only a pinned, untrafficked C4 candidate
  whose name binds the same reviewed source SHA prefix, while exact qualified
  C3 serves 100%. It refuses every C2/C3 candidate, C4 candidates from another
  source, R1, the serving revision and protected-template drift. The prefix is
  not an authenticated creation receipt: recovery is deliberately limited to
  the reviewed source and exact candidate configuration, not arbitrary old work.
  If main has moved, a separate reviewed recovery decision is required.
  Deactivation never deletes a revision. A fresh `c4-api` dispatch uses a new
  candidate suffix and repeats every guard and probe; it does not replay the old
  candidate's work. Promotion requires a separately reviewed adequate
  same-request route-evidence design; no metrics-only acceptance is implemented.

  These are operator commands for a separately approved run, **not an
  authorization to dispatch**. Pin the wrapper to the exact reviewed main
  commit and verify its bytes before using it. `$ReviewedSha` must be the full
  40-character commit matching the dispatched main head; never substitute an
  unreviewed newer head. The existing wrapper holds only the release gate and
  clears it after the bound run:

  ```powershell
  $ReviewedSha = "<full-reviewed-main-sha>"
  python scripts\dispatch_gated_workflow.py --workflow hosted-gateway-release.yml --reviewed-sha $ReviewedSha --stage c4-api --rollback-revision ca-api-private-slurmfactory--c3-d6f03ff-82642864 --timeout 10800
  # Separately reviewed recovery, only if a qualified C4 is actually serving:
  python scripts\dispatch_gated_workflow.py --workflow hosted-gateway-release.yml --reviewed-sha $ReviewedSha --stage rollback-c4-api --rollback-revision ca-api-private-slurmfactory--c3-d6f03ff-82642864
  # Same reviewed source only; after readback of C3 100%, name its untrafficked C4:
  python scripts\dispatch_gated_workflow.py --workflow hosted-gateway-release.yml --reviewed-sha $ReviewedSha --stage deactivate-api --rollback-revision "<untrafficked-c4-candidate>"
  ```

  `stream-probe-api` remains restricted to the original four-mini C3 serving
  shape; C4's separate candidate smoke covers its own complete/stream set.

The `production` secrets `AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST` and
`AI4IA_SHARED_GATEWAY_BINDING_SIDECAR_GZIP_B64` are passed only to `c3-api` and
`c4-api`.
Both are size- and SHA-256-checked, and the sidecar is decompressed with a
bound. The receipt records only their hashes. Payloads are built by the
reviewed C1/C2/C3/C4 helper, including the API catalog's shared-gateway validation.

The shared-host repin needs one more `production` secret,
`AI4IA_C2_SHARED_READINESS_GZIP_B64`: c2's canonical readiness artifact,
gzipped and then base64-encoded. It must be passed only to the repin stage,
which decodes it in memory and admits it through
`scripts/c2_shared_readiness.py`. The redacted receipt records only these
values:

- the artifact's SHA-256 and byte length;
- the manifest and sidecar SHA-256 values the stage consumed;
- `qualifiedScopeSha256` and `activationReady`.

The secret is not set by this source change. Setting it, and overwriting the
two secrets above with the R-pin manifest and sidecar derived for the final
placement, are coordinator actions that require Ian's explicit approval. Those
R-pin digests do not exist yet: see the
[placement pin](c2-shared-readiness-v1.md#placement-pin). Agents and the
lane never write secrets.

To restore the dedicated C3 inputs, put the original bytes back into
`AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST` and
`AI4IA_SHARED_GATEWAY_BINDING_SIDECAR_GZIP_B64`:

- manifest
  `94c2edf581b40a2677f3f90fad76eb2fc957478e5969c5007132d35040e72cb5`
  (24,569 bytes);
- sidecar
  `f73a55378dbe418e92ca4ea3d0bc8e30ef6ae09778f3aebddc3525e5b571ecc4`
  (120,445 uncompressed bytes).

Their pins stay in `prepare-gateway-cutover.py`. Confirm both digests before
dispatching any C3/C4 stage. Traffic rollback does not depend on these secrets:
shifting traffic back to `--c3-d6f03ff-82642864` reuses that revision's
existing template and makes no secret read.

The R0 app/revision guard and candidate/restore `template_matches` checks share
one comparison-only compatibility rule. They tolerate absent/null/empty dictionary
entries while retaining list positions. Only at `scale.cooldownPeriod` and
`scale.pollingInterval`, null or absent versus an exact integer default (300 and
30 seconds, respectively) is `provider_default`; equal integral int/float pairs
are `numeric_repr`. Strings, booleans, non-default null pairs and differences
at other paths receive no such exception.
Receipts include a content-free `template_diff` (at most 32 entries, depth 16,
with `truncated`), using only schema-allowlisted path keys and numeric indices;
unknown keys render as `?`. Each entry records only a path and difference kind.
Type, missing and provider-representation entries also include allowlisted
`left_type`/`right_type` labels, never values.
Compatible differences record an `r0-template-normalized` step even on success;
`template_equal_canonical` continues to describe empties-only canonicalization,
so a provider-default exception can pass compatibility while that fact is false.
The shared projection, emitted C2/C3 templates, `guarded_patch` and same-shape
app pre/post invariance comparisons remain strict and are not canonicalized.

An unpromoted candidate can be left behind as an inactive, untrafficked revision
that is still the app's latest, latest-ready and app-template revision. Revisions
cannot be deleted, so C2 and C3 pin R0 to the revision named by the single
100%-weight traffic rule rather than to the latest revision. Any other traffic
shape falls back to the latest revision, which the builder then refuses as
before. C1 keeps the strict latest-equals-R0 rule. When the latest revision differs
from that R0, the lane reads it once. It accepts the latest only when all of
these hold:

- its name is this lane's own C2/C3 candidate form for the same app
  (`<app>--c2|c3-<7 hex>-<1..8 digits>`);
- it is inactive and not referenced by any traffic rule;
- latest-ready is either it or R0.

Otherwise the run refuses `r0-latest` with zero writes. The lane records a
`r0-serving-not-latest` step with both names and the boolean checks. The builder
then requires the app template to be compatible with the stale revision's own
template. That template may differ from R0's only in `containers[0].image` for a
`--c2-` candidate, or only in the three C3 environment entries for a `--c3-`
candidate. The payload is still built from R0's revision template. Refusal facts
add the content-free `latest_is_r0`, `latest_lane_candidate`, `latest_inactive`,
`latest_untrafficked` and `stale_diff_ok` checks.

Each release reuses the fixed apps, identities and secrets. Its only Azure
artifact is at most one candidate revision; it creates no app, secret,
APIM object or environment change outside the declared candidate template. The
receipt's `lane_revisions` lists that candidate and any admitted stale latest,
with `role`, `creation_attempted` and the final `active` flag. That flag comes from
a single read-only reread, taken only if the create PATCH was attempted.
`creation_attempted` is recorded before the ARM response, so it does not prove
the revision exists (for example after a 403 or an uncertain write). Only a
successful reread, shown by a boolean `active`, confirms existence. A failed
reread leaves `active` null and adds `observed: false`.

Dispatch the lane and the one-read workflow only through
`python scripts/dispatch_gated_workflow.py --workflow hosted-gateway-release.yml
--reviewed-sha <sha> --stage <stage>` (or `--workflow hosted-web-one-read.yml`).
It refuses if any allowlisted gate variable is already set or a run is still queued or in
progress, leaving others' gates untouched. It then sets its own gate, dispatches
once, and binds to the exact new run ID: a `workflow_dispatch` event at the
reviewed SHA that was not seen before. Several new runs fail closed. The wrapper
holds the gate until that run is terminal, because every job re-reads it. In
`finally`, including on Ctrl+C or SIGTERM, it deletes its gate (retrying an
interrupted delete). It then rereads the variables and verifies that every gate
is absent, failing loudly if not. It never touches `AI4IA_DEPLOYMENT_ENABLED`.
Every `gh` call has a bounded timeout (`--gh-timeout`, default 60 seconds, at
most 300). A timeout or OS error becomes a fixed refusal and triggers bounded
cleanup. Calls and cleanup can overrun the bind/run deadlines; failed cleanup
can leave the gate set. If the reread cannot verify absence, the wrapper reports
that failure and requires manual attention. Deleting the gate after a
timeout, error or interrupt does not prove that the dispatched run stopped. The
wrapper logs and reports the bound run ID so you can inspect it. It does not
cancel runs or add retries or credentials.

The separate `hosted-gateway-permissions-read.yml` workflow uses the same wrapper
with no stage input and its own default-absent
`AI4IA_GATEWAY_PERMISSIONS_READ_ENABLED` gate. It reuses the existing production
deployment identity and reviewed hosted OIDC/TLS transport, with no SDK install,
new trust, local sign-in or credential file. Exactly four fixed
`Microsoft.Authorization/permissions` GETs (`2022-04-01`, the default
`--read-kind shared-permissions`) target the gateway
resource group, shared ACR, DocEx caller VNet and DocEx model account listed in
`scripts/hosted_gateway_permissions.py`. There are no scope/URL inputs, resource
body reads, inference or writes. A paginated response is explicitly incomplete:
no next link is followed. Denied, malformed or unavailable scopes stay unknown,
not empty permission sets. Receipts contain only scope IDs, status, reported
permission action patterns and response hashes. Reported permissions do not
prove effective write access or override deny assignments, conditions, policy
or linked-scope requirements. Dispatch only while the existing production
owner is idle: GitHub concurrency serializes running jobs, but a queued read
can replace another pending job in that group. The owned child has a bounded
180-second execution window; termination and collection add bounded overhead.
This check neither grants roles nor authorizes a subsequent deployment.

Alternatively, `--read-kind web-state` selects exactly one fixed GET of
`ca-web-slurmfactory` instead of the four permission reads. It emits only the
existing response hash plus revision mode, latest/latest-ready names and
explicitly present traffic rule names, weights and latest flags. Missing traffic
fields stay missing; malformed state is a refusal. No environment values,
images, secret fields or hostnames are emitted. This independently reconciles
post-run traffic without running another release stage. It cannot establish
revision activity, health or per-user entitlement state. The original
`hosted-web-one-read.yml` three-field receipt contract is unchanged.

The lane depends on these controls and limitations:

- **Worker gate.** Before every create or promote, a metadata-only read of the
  Durable Task Scheduler metrics for hub `ai4ia` must show that orchestrator
  and activity active and pending items are all exactly 0. That observation
  must be at most five minutes old. Empty, missing, null, or stale data refuses
  the write; it never counts as zero. The newest reported timestamp must have
  all four values; an older complete zero cannot hide a newer partial sample.
  This gate also applies to traffic restoration and manual rollback. A zero
  result does not prove that timers, schedules, or document recovery have drained.
- **No compare-and-swap.** ARM Container Apps PATCH has no ETag precondition
  here. The lane re-reads app and revision state immediately before each
  single write and refuses on any drift. Serialization comes from the
  production concurrency group. These controls are not atomic.
- **Uncertain writes.** A transport error or 5xx makes the write outcome
  uncertain. The lane never replays it and never rolls back automatically. It
  records an observed reconciliation of revision names, weights, and active
  flags, and stops for operator disposition.
- **Rollback scope.** A candidate that fails readiness, the web probes, the
  smoke, or the final pre-promotion worker gate or state reread is deactivated
  without receiving traffic, provided the fresh-state guard still sees the
  previous revision serving; otherwise the receipt records `cleanup-refused`
  and the candidate is left for reconciliation. If the post-promotion
  readback fails, `c2-api` stops and reconciles without restoring the
  pre-release API R0, whose retired-video containment is unqualified.
  `c2-web` may move traffic back to its previous revision only if it is still
  active, healthy, and template-unchanged, and after the worker gate passes
  again. C3 may restore the previous
  revision only after it is rechecked as healthy, active, gateway-off, and on
  the released image, and after the worker gate passes again. The
  `rollback-api` stage applies those same checks to its named target.
- **Web probes.** Inside the not-yet-promoted web revision's `web` container,
  through the same exec channel, the lane makes exactly two content-free GETs:
  that revision's own `/build-id` (the `{buildId}` body must equal the
  `webBuildId` of the `app/web` sources that built the pinned image), and its
  configured `API_BASE_URL` `/health/ready` (must be 200 with
  `{"status":"ok","stage":"session_store"}`). Each has a 10-second timeout and
  a 4 KiB body cap, follows no redirects, and sends no cookies or credentials.
  Chat-pilot UI mode refuses. The receipt keeps only statuses, the build ID,
  a hash of the API host, and a boolean. These probes prove the web server
  responds and can reach a ready API; they do not prove authenticated chat.
- **Exec transport.** Both the web probes and the C3 smoke follow the Azure CLI
  reference client's exec framing. The lane sends one masked TEXT terminal
  resize (`\x00\x04` + `{"Width": 200, "Height": 50}`) after the upgrade, then
  waits up to 20 seconds (inside the 60/240-second deadline) for the first
  console output. It sends ASCII stdin as TEXT `\x00\x00` frames with 20 ms
  between lines, whether or not output arrived. Proxy INFO frames are counted;
  proxy ERROR, close, or an unexpected forwarded stream refuses
  `smoke-transport`, and a marker before stdin refuses `smoke-output`. Every
  probe/smoke result, and the `detail` of every `smoke-*` refusal, carries an
  `exec` block of counts only: frames by opcode and channel, stdout/stderr byte
  totals, the numeric close code, first-output and marker latency buckets,
  `marker_seen`, `resize_sent`, `stdin_frames_sent` and
  `first_output_before_stdin`. It never includes payload text.
- **C3 smoke.** The smoke runs inside the not-yet-promoted revision's `api`
  container through the documented Container Apps exec channel, using the
  revision's own settings, user-assigned managed identity, manifest, and shared
  gateway route. Before any model call it requires the four canary deployments'
  catalog APIs and SKU sets to match the pinned map. It makes exactly one call
  using each deployment's pinned catalog API (all four are `chat`). All four must return 200,
  must have been routed through the shared gateway, and must have reached only
  the manifest's base host. Because the canary has no end user, it disables
  per-user quota and group policy for that process only.
- **What the smoke proves.** The receipt keeps only statuses and booleans, never
  prompts or completions. The lane does not change gateway-side capture. A
  passing smoke qualifies shared-gateway chat routing for those four minis only.
  It does **not** qualify Responses routing, full-app behavior, or end-user policy
  enforcement. Responses qualification is separate and deferred to a stage that
  activates a Responses-configured model; the catalog API is a dispatch selection,
  not a claim about all provider-supported operations.

The lane never changes schedules, recovery or worker flags, roles, the network,
or secrets. A 403 is a stop, never a reason to broaden a grant.

### C3 dedicated-to-shared proxy transition (source only)

This transition covers only the four existing C3 `gpt-5.4-mini` chat deployments,
not wave 2, GPT-6.2, C4, Claude, media, voice or the legacy fleet proxy.
`scripts/regenerate-c3-shared-proxy.py` derives private inputs for
`ca-pegw-eus2-s7p` from the original manifest and uncompressed binding sidecar:

```powershell
python scripts\regenerate-c3-shared-proxy.py `
  --manifest "$private\original-manifest.json" `
  --sidecar "$private\original-binding-sidecar.json" `
  --output-directory "$private\shared-c3"
```

Use restricted ephemeral storage outside the repository. The operator must
supply `$private`; the helper does not establish restrictive ACLs or secure
erasure. It reads no cloud resources or secrets. Both original raw hashes must
match the existing C3 pins before parsing. It changes only `gateway.baseUrl`,
`gateway.allowedHosts` and the sidecar's top-level `baseUrl`, adding historical
input hash/scope metadata to the sidecar. The shared host and its private DNS
zone come only from the reviewed `PLACEMENT` pin in
`scripts/c2_shared_readiness.py`; the path remains `/ai4ia-prod/v1`.
Audience and caller identity remain unchanged. The pin currently names the
readback-confirmed `thankfulbay` placement (see below); if it is unset, the helper refuses
(`placement-not-pinned`).
The qualified 2.2.0 loader checks the derived manifest offline; its disabled
capabilities and every model/operation/SKU binding remain unchanged.
Output is canonical ASCII JSON plus a deterministic gzip/base64 sidecar transport,
with only output SHA-256 hashes printed. Existing output directories refuse.
Retained sidecar evidence describes the original gateway, **not shared-path
readiness**, and `activationReady=false` remains false.

No new digest is admitted by this source change. The original manifest and
sidecar pins remain valid for the dedicated rollback; no synthetic digest,
wildcard host or arbitrary second pin is accepted. The
`C3_DERIVED_SHARED_*` digests in `prepare-gateway-cutover.py` are unset until
regeneration is re-run for the confirmed placement and reviewed. When set, they
are informational, never classification or release pins, and regression tests
require the constructor, release loaders and stream probe to refuse them. An
earlier derivation for an abandoned external environment (manifest
`8dac7be4…`, sidecar `f9b9b541…`) is superseded and never admitted. Original bytes must first be
available inside an approved protected release lane, then the resulting exact
manifest/sidecar/transport hashes need review. Generated inputs still refuse in
the current constructor/release lane. Its `c3-api` requires serving R1-OFF, its
stream probe requires the pinned original C3 at 100%, and it does not implement
stepped shifts or a gateway-on C3 rollback. A separately reviewed shared-path
staging/probe/promotion/rollback lane is therefore mandatory; do not repurpose C4
or weaken v2.3/catalog guards to bypass those constraints. The current stream
probe records a bounded SHA-256 of `x-S7P-ID` for correlation only, never backend
identity or untrusted raw header text.

#### c2 shared-host readiness gate

Before any repin stage may enable the shared host, it must admit c2's readiness
artifact. The schema, validator CLI and frozen-scope derivation are in
[the readiness runbook](c2-shared-readiness-v1.md). `admit_shared_readiness`
in `prepare-gateway-cutover.py` does the admission and refuses unless all of
these hold:

- the artifact's SHA-256 equals `C3_SHARED_READINESS_SHA256`. That pin is
  absent in source today, so admission refuses with `readiness-not-pinned`;
- every binding was derived from the manifest and sidecar bytes the stage
  actually consumed;
- every check passed within the freshness window.

Pinning the artifact in source forces this order, all within 24 hours:

1. c2 run;
2. pin commit;
3. review;
4. merge;
5. dispatch.

A stale artifact needs a new c2 run and a new pin commit. It is never refreshed
in place.

The stage's own read-only AI4IA preflight still runs at `t0`. It does two
things that c2's artifact does not cover:

- it re-checks that the DTS drain is fresh;
- it runs the caller-origin probe, which is not part of c2's artifact: a fixed,
  DNS-only resolution of the exact shared FQDN by exec into the worker-free 0%
  canary revision (never a serving C3 replica). Every address must be private
  and equal the pinned environment address; the receipt records only
  `resolvedPrivate`, the FQDN hash and the address count. See
  [the readiness runbook](c2-shared-readiness-v1.md#caller-origin-resolution).

The expected gateway host, private DNS zone and environment address come from
the single reviewed `PLACEMENT` pin, which the artifact cannot supply or
override. The shared candidate proxy runs in the new dedicated internal
Container Apps environment `cae-pegw-eus2-shared` in `vnet-pegw-eus2` (subnet
`10.250.3.64/26`). Its private DNS zone
`thankfulbay-dd5d4573.eastus2.azurecontainerapps.io` (wildcard A
`10.250.3.113`) is linked to the gateway VNet and to AI4IA's caller VNet
(`10.241.0.0/25`); the host is
`ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io`.
c2's Slice 2 readback (2026-12-02) **confirmed** this pin: the host, the zone
with its wildcard A record, and the zone's AI4IA and gateway VNet links (both
`Completed`). Candidate ingress is deny-all until AI4IA activation.
Confirmation admits nothing: `RPIN`, the derived digests and the readiness pin
stay unset until the protected-lane derivation and a c2 readiness artifact are
reviewed, so no R admission passes. An unset placement refuses
`placement-not-pinned`. `callerDnsLink` must link exactly the pinned zone to
the pinned caller VNet ARM ID and is never sufficient alone; the origin probe
stays required and refuses any resolved address other than `10.250.3.113`
(`origin-address-mismatch`).

Candidate ingress starts closed. AI4IA is admitted only at its own activation,
which captures c2's positive admission and cross-app negative evidence; nothing
here opens it earlier or assumes pre-activation reachability.

#### Repin durable-worker gate

A 0%-traffic API revision is not passive. The API template sets
`minReplicas: 1` (`infra/modules/api.bicep:1245`), so Container Apps starts a
replica, and with it the FastAPI lifespan, **when a revision is created**,
whatever its traffic weight. Unless `AI4IA_PRIVATE_RECOVERY_CANDIDATE` is true
(`app/api/src/ai4ia_api/config.py:119`), that startup in
`app/api/src/ai4ia_api/main.py`:

- runs directory capture (`main.py:336-337`);
- runs the stale-`analyzing` document recovery sweep and purge through
  `recover_interrupted` (`main.py:355-363`);
- starts `DurableWorkflowService` (`main.py:462-479`). Its `start()`
  (`workflows/durable.py:258`) starts the DTS worker (`durable.py:292-297`) and
  registers the automation and scheduler orchestrations (`durable.py:305`).

A started worker can claim existing runs. For example,
`workflows/automation_service.py` `advance` runs a step through the revision's
own gateway factory. A due schedule slot is admitted within
`MISSED_GRACE_SECONDS` (300, `workflows/automation_common.py:26`) and recorded
as missed after that.

`test_candidate_never_registers_dts_run_or_schedule_work` in
`app/api/tests/test_private_recovery.py:67` builds the real app factory with the
candidate flag and proves that none of the three startup paths runs:

- the DTS worker never starts;
- no automation or schedule work is registered;
- document recovery and purge never run.

It also proves that HTTP is refused (`main.py:549`). The WebSocket refusal is
tested at `test_private_recovery.py:124`.

The legacy repin design uses two revisions that share one digest-pinned image
and the R-pin manifest. The thin variant admits only the worker-free canary;
it cannot build or authorize the promotable twin:

1. **Canary revision.** Created at 0% from the R1-OFF baseline with the R-pin
   manifest, the Stage A deployments, the qualified scopes and
   `AI4IA_PRIVATE_RECOVERY_CANDIDATE=true`. That row already exists in the C3
   template, so this is a value change, not a new configuration surface. It
   starts no worker, answers only `GET /health/live`, `GET /health/ready` and
   `GET /api/decisions/options`, and cannot take traffic. The caller-origin
   probe and one shared-lane smoke call run through exec in that replica.
2. **Promotable revision.** The same template with only the candidate value
   changed from `true` to `false`. Traffic would move in steps. At every step,
   the stream-probe `base` must equal the SHA-256 of the pinned placement's
   base URL (recomputed when the placement is pinned) and the shared-route
   metric must be non-zero.

**Mixed-worker window.** The promotable revision (candidate value `false`)
starts its workers at creation, not at promotion. The window in which two image
versions can run workers concurrently therefore begins when that revision is
created at 0% and ends only when C3, or the new revision after a rollback, is
deactivated. Traffic weight does not bound it.

**No controllable fence exists.** The smallest quiescence that would close the
window needs one of these, and none is available:

- a global DTS-start or scheduler pause. No such switch exists;
  `schedule_service.pause` (`workflows/schedule_service.py:154`) pauses one
  owner's schedule;
- a held C3 drain. Pausing C3's workers needs a C3 template or flag change, which
  the lane never makes, because C3 is the rollback target;
- a continuous signal. A DTS active/pending count of zero is a one-time sample,
  not a fence: a new run, approval resume or schedule slot can start immediately
  after it.

### Strict gateway-only thin consumer

`AI4IA_SHARED_GATEWAY_STRICT=true` requires
`AI4IA_SHARED_GATEWAY_ENABLED=true` and
`AI4IA_SHARED_GATEWAY_CONSUMER_MODE=thin`. It is default-off. False preserves
transitional thin behavior, including legacy routing for unselected models.
True exposes only the manifest's issued chat, stateless Responses and embedding
models; unselected models are absent, and saved physical/unissued targets fail
with a non-retryable error before token acquisition or network IO.

Strict mode is required to claim **no model bypass** and before deleting
`ca-proxy-slurmfactory`. It ignores retained `AI4IA_MODEL_GATEWAY_URL`, proxy
keys/auth settings and separate realtime/Voice Live/Claude gateway URLs/keys;
none can carry model traffic. The legacy model gateway URL/key are not required.
It refuses startup if realtime (including GA staging), Speech Voice Live,
Claude admission/federation/gateway mode, photo avatars, document compute or
inline document compute is enabled. Disable those flags explicitly first.
All provider-native operations (images/edits, TTS, transcription, OCR, Decision,
MAI and Claude) are unavailable, even with an issued chat target; video remains
retired. Tools, summarization, memory and document retrieval can use only issued
compatible chat/embedding models; features missing their required models are
unavailable, never redirected to legacy targets.

This source flag does not authorize activation, proxy deletion, resource cleanup
or a workflow dispatch. Require separately reviewed live shared-gateway traffic
evidence and dependency/retained-resource approval before deletion. Existing
hosted canary/release pins remain unchanged and do not stage strict mode
automatically. Rollback requires a separately approved configuration change;
the app never retries or falls back to the legacy proxy.

### Stage R hosted canaries

Stage R is split into two hosted stages in `scripts/hosted_gateway_release.py`,
both offered by `hosted-gateway-release.yml` with the exact C3 rollback revision
and a `repin_api_image` input. This breaks the bootstrap cycle (c2 can qualify
only an existing AI4IA origin, and admission needs c2's qualification) without
weakening a gate, reusing serving C3 or fabricating evidence:

1. **R0 `repin-create-pending-api`** creates the worker-free canary
   (`AI4IA_PRIVATE_RECOVERY_CANDIDATE=true`) at 0% with qualification recorded
   as pending. It reads no readiness artifact, sends no smoke call and moves no
   traffic. The receipt records `qualification: qualification-pending`,
   `activationReady: null`, `smoke: null` and `canary_template_sha256`.
2. **c2-owned qualification, outside AI4IA.** c2 runs positive
   `sharedIdentityAdmission` and negative `crossAppIsolation` from that canary,
   then authors the v1 readiness artifact. No AI4IA code emits the artifact.
3. **R1 `repin-qualify-api`** admits the pinned artifact, recognizes the exact
   pending canary by name (`AI4IA_REPIN_CANDIDATE_REVISION`) and R0's digest
   (`AI4IA_REPIN_CANARY_TEMPLATE_SHA256`), runs one smoke call and stops. It
   never creates or re-creates a revision.

| Gate | R0 `repin-create-pending-api` | R1 `repin-qualify-api` |
|---|---|---|
| Placement, R-pin, derived manifest/sidecar SHA-256 and byte lengths | Required before any credential | Required before any credential |
| c2 readiness pin and byte length | Not required; any readiness input refuses `repin-readiness` | Required before any credential (`readiness-not-pinned`) |
| Reviewed image pin `REPIN_API_IMAGE` | Required; input must equal it (`repin-image`) | Required; recognition uses it |
| Thin consumer (source-selected, default legacy) | Requires pinned thin manifest length/SHA-256, issued name, canary image, source SHA and producer receipt SHA-256 | Same pins; recognition binds the literal `thin` marker and manifest digest |
| Baseline (C3 100% gateway-on, R1 gateway-off) | Required (`repin-baseline`) | Required (`repin-baseline`) |
| Owner decision `REPIN_OWNER_DECISION` | Recorded, not required; relaxed only after the create-payload proof (`repin-candidate-flag`, `repin-canary-delta`) | Recorded, not required; relaxed only after exact canary recognition (`repin-candidate`, `canary-drift`) |
| Promotable (`AI4IA_PRIVATE_RECOVERY_CANDIDATE=false`) revision | Never built | Never built |
| DTS hub `ai4ia` sample (active=0, pending=0, at most 5 minutes) | Required; point-in-time, not a fence | Re-sampled; point-in-time, not a fence |
| Readiness admission (`c2_shared_readiness`, activationReady, scope digest) | None | Full (`qualify_repin`; refusal code or `repin-admission`) |
| Candidate | Creates one canary with one create PATCH, bound before the PATCH to its resource ID, revision name, digest-pinned image and template digest (`repin-image` for a tag-only or non-pinned image); exact readback before any exec (`candidate-binding-resource`, `-revision`, `-image`, `-template`) | Exact pending canary only, recognized by the same bound resource ID, name and pinned image, never C3/R1 (`repin-candidate`); digest mismatch refuses `canary-drift`; no create |
| Caller-origin exec probe | Required, `getaddrinfo` only, after the exact binding readback (needs only the placement pin) | Re-run |
| Smoke | None | One client send with production Settings unchanged, one `x-S7P-ID` hash; refuses `smoke-blocked-production-controls` before any send while hard quota or group policy is on |
| Traffic | 0%; C3 keeps 100%. Before the create PATCH, its traffic must be exactly C3 at 100% (`repin-traffic`) | 0%; C3 keeps 100% |
| Budget and cleanup | C4 budget; caught refusal/deadline deactivates the canary | Same |
| Canary binding (audit only) | Records `candidate` and `canary_template_sha256` for the readiness-pin commit | Records `candidate`, `canary_template` `{expected, actual}` and `admission.evidenceRefs`; the one-artifact-one-canary rule below is procedural, not a code gate |

**One readiness artifact qualifies exactly one R0 canary.** The v1 artifact
does not name the canary c2 qualified, so this rule is procedural:

- If that canary is deactivated for any reason (R1 cleanup or
  `deactivate-api`), a new R0 requires fresh c2 qualification of the new canary
  and a new reviewed readiness pin.
- Never reuse an artifact across canaries, even while it is still fresh.
- The readiness-pin commit must record the canary revision it qualifies and
  R0's `canary_template_sha256` for that canary.

The R1 receipt records `candidate`, `canary_template` (`expected` from R0's
receipt and `actual` from the recognized revision, also on a `canary-drift`
refusal) and `admission.evidenceRefs` (each check's `evidenceRef` from the
admitted artifact), so the link is auditable. These are recorded only; R1 adds
no gate on the `evidenceRef` format beyond the existing validator. **Follow-up,
not implemented:** a v2 readiness schema field that binds the artifact to the
canary revision and template digest in code.

With the shipped unset pins, R0 refuses first with `rpin-not-pinned` and R1
with `readiness-not-pinned`. The gates run in this order:

1. Before any credential, both stages refuse `placement-not-pinned` or
   `rpin-not-pinned` while the placement pin, the R-pin, the derived shared
   manifest/sidecar pins or their byte lengths are unset, and
   `repin-image-not-pinned` while the reviewed API image pin `REPIN_API_IMAGE`
   is unset. R1 also refuses `readiness-not-pinned` while
   the c2 readiness pin or its byte length is unset. `AI4IA_REPIN_API_IMAGE`
   must equal the image pin exactly (`repin-image`); a well-formed but
   different digest refuses. The Stage R builder repeats these checks, and
   candidate recognition (`repin_candidate`) requires the same pinned image.
   The thin R1 smoke supports catalog-selected Chat Completions and stateless
   Responses without aliasing models. The
   [OpenAI Responses reference](https://developers.openai.com/api/reference/resources/responses/methods/create)
   specifies a `max_output_tokens` minimum of 16. The smoke keeps its 128-token
   cap through a default-absent, reduction-only Responses ceiling; absent,
   non-integer, nonpositive and over-ceiling request limits refuse. Nested
   ceilings cannot widen, and ordinary Responses keeps its 16,384-token floor.
   This context grants no no-replay capability, fresh-session claim or policy
   bypass. For `gpt-6.1-sol`, the
   [provider's supported efforts](https://developers.openai.com/api/docs/models/gpt-6.1-sol)
   and catalog start at `low`, not `none`. The smoke sends the first catalog
   effort and refuses missing/empty options or an out-of-contract effort.
   Its final request hook binds `/responses`, the issued name, exact cap,
   stateless nonstreaming body and a single send. HTTP 200 from the manifest
   host through the shared client passes only for `completed` or
   `incomplete` with exactly `incomplete_details.reason=max_output_tokens`.
   Empty text is permitted: this is bounded route/authentication evidence,
   not answer-quality, backend-identity or thin-R1 qualification proof.

   The thin variant is a separate, reviewed source selection, not an operator
   environment override. Its manifest, issued smoke name, image, producer source
   SHA and receipt pins ship unset. It admits only the existing registry's
   `ai4ia/canary/api@sha256:<digest>` and the exact producer receipt fields
   `image`, `sourceSha`, `runId`, `runAttempt` and `productionProof: false`;
   the receipt is not production provenance. R0 and R1 receive the exact
   pinned bytes in `AI4IA_REPIN_THIN_MANIFEST` and
   `AI4IA_REPIN_THIN_IMAGE_RECEIPT` and validate them before any write.
   The workflow's `reviewed_sha` binds the operator/script commit; the receipt's
   `sourceSha` binds `REPIN_THIN_IMAGE_SOURCE_SHA` and may differ.
   The legacy manifest and sidecar remain readiness evidence only;
   the thin candidate carries the thin manifest and literal consumer marker,
   with the legacy deployment and scope selectors absent. Neither canary image
   nor receipt authorizes a promotable revision or traffic.
2. With every pin set, both make ARM GETs of the app, C3 and R1 and refuse
   `repin-baseline` unless C3 serves 100% gateway-on and R1 is gateway-off.
3. Both copy the source constant `REPIN_OWNER_DECISION` into the receipt's
   `owner_decision`, with `required_at: promotable-revision-creation` and
   `enforced: false`. They do not require it, because qualification runs only
   on the worker-free canary: a revision with
   `AI4IA_PRIVATE_RECOVERY_CANDIDATE=true` never registers DTS runs or
   schedule work (`test_candidate_never_registers_dts_run_or_schedule_work` in
   `app/api/tests/test_private_recovery.py`). The relaxation is earned per
   stage, not inferred from the stage name: R0 records `owner-gate-relaxed`
   only after the create-payload proof in step 5, and R1 only after exact
   canary recognition in step 6. The decision is still enforced, as
   **`owner-decision-pending`** (gate `promotable-revision-creation`), before
   any Stage R payload is built for a promotable revision (candidate not
   `True`), through any stage or helper. The separate `thin-prod-create-api`
   stage requires this decision and its own unset trust roots. It passes only when the record has
   status `accepted-by-owner`, decision `accept-durable-worker-risk`, and
   non-empty `acceptor` and `acceptedAt`. The shipped record is
   `pending-owner-decision` with all three fields empty. Only a reviewed source
   change by the owner can fill them; there is no input, variable, flag or
   default that implies acceptance.
4. Both then sample the DTS hub `ai4ia`
   through the existing worker gate (active=0, pending=0, complete, at most 5
   minutes old). The receipt marks that sample `point-in-time` with
   `fence: false`.
5. **R0** loads the manifest and sidecar secret inputs and refuses
   `repin-manifest` or `repin-sidecar` unless each matches its pinned SHA-256
   and byte length; a readiness input refuses `repin-readiness`. It builds the
   Stage R payload with `qualification=pending` from the serving C3 template
   with `AI4IA_PRIVATE_RECOVERY_CANDIDATE=true`, and refuses `repin-admission`
   unless the builder's receipt is pending with `activationReady` null and
   `recoveryCandidate` true. Before any write, a hard check on the payload
   itself refuses `repin-candidate-flag` unless its single container carries
   `AI4IA_PRIVATE_RECOVERY_CANDIDATE` exactly once as the literal `"true"`
   (not `"True"`, `"1"`, a padded value, a `secretRef`, or a missing entry),
   and `repin-canary-delta` unless the payload template otherwise equals the
   serving C3 baseline's writable projection, apart from the revision suffix,
   the image and the four Stage R env entries (plus the consumer marker only
   for thin). Still before any write, it binds
   the create request (`create_binding` in the receipt) to the exact revision
   resource ID `<app>/revisions/<name>`, the intended revision name, an
   immutable `@sha256:` image equal to `REPIN_API_IMAGE` and carried by the
   payload's single container, and the writable-template SHA-256 computed from
   the payload. A tag-only, non-pinned or not-carried image refuses
   `repin-image`. It re-checks the DTS sample's freshness and sends
   **one** create PATCH for `--repin-<sha7>-<run>` at 0%, then refuses
   `candidate-template` unless the ready candidate and the app read back the
   exact desired template. The candidate's ARM readback must then match every
   bound field before any exec: the resource ID (compared case-insensitively,
   as ARM IDs are), the revision name, the image and the template digest
   (exactly). A missing or different value refuses with a distinct code,
   `candidate-binding-resource`, `candidate-binding-revision`,
   `candidate-binding-image` or `candidate-binding-template`, and the canary is
   deactivated. The receipt records `create_binding` `{expected, actual}`. It
   then refuses `traffic-drift` unless C3 still serves 100%. The just-created
   revision is pinned by this create-time evidence; it need not preexist.
6. **R1** also loads the readiness input and refuses `repin-readiness` unless
   it matches its pin and length. `qualify_repin` validates it with
   `c2_shared_readiness`; any failing check refuses with that check's code, and
   a verdict other than `activationReady` true refuses `repin-admission`. The
   derived sidecar keeps `activationReady=false`, which the C3 contract loader
   requires: the verdict is computed separately. R1 then refuses
   `repin-candidate` unless the named revision is a reviewed worker-free repin
   canary, active, ready and untrafficked while C3 serves 100%, and its readback
   matches the same bound values R0 used: resource ID `<app>/revisions/<name>`
   and the pinned image. It refuses `canary-drift` unless its writable-template
   digest equals R0's `canary_template_sha256`. The receipt records
   `canary_binding` `{expected, actual}`. For thin, the manifest, caller and
   issued target are revalidated before the probe, smoke or any cleanup write.
7. The caller-origin exec probe (R0 after create, R1 again before the smoke)
   resolves the pinned host with `getaddrinfo(AF_UNSPEC)`, so IPv4 and IPv6
   answers are both enumerated, deduplicated and never silently dropped. More
   than 16 distinct answers returns phase `overflow`, which refuses
   `origin-probe-overflow`; a malformed row or unknown family refuses as
   incomplete. Every answer must be private and exactly the pinned address
   (`verify_origin_probe`); otherwise it refuses with that check's code. The
   probe needs only the placement pin, so it is sound at R0.
8. **R1 only:** exactly one non-streaming shared-lane smoke call
   (`REPIN_SMOKE_DEPLOYMENT` for legacy, `REPIN_THIN_SMOKE_NAME` for thin;
   retries 0) runs through exec. It passes only with
   phase complete, one client send, HTTP 200, the shared route, `base` equal to
   the SHA-256 of the pinned host, a complete body and a usable correlation.
   The response must carry exactly one `x-S7P-ID` value: 1–128 printable ASCII
   characters with no comma. It is recorded only as
   `sha256(value.encode("ascii"))` in lowercase hex, the release probe's
   contract. An absent, repeated, comma-joined or non-ASCII header fails the
   smoke. One client send is not a claim about provider attempts: the proxy and
   APIM may retry on their own. Usage stays unknown. The smoke runs the
   production `ModelGatewayClient` with production `Settings` unchanged. Hard
   quota and group policy need an authenticated owner and policy binding that
   the release caller does not have (`hard_quota/dispatch.py` raises without an
   owner; `policy/dispatch.py` requires reauthentication), so if either
   `hard_quota_enabled` or `group_policy_enabled` is not false, the program
   stops with phase `controls` before any send, and R1 refuses
   `smoke-blocked-production-controls` and deactivates the canary. It never
   bypasses those controls. Both default to false in production.
9. A final re-read requires no other write, an unchanged app projection, C3 at
   100% and the canary still ready with the same template. R0 records
   `candidate-pending-qualification`; R1 records `qualification: qualified`
   and `candidate-staged-awaiting-traffic-authorization`. Both record
   `serving` = C3 and `traffic_shift: not-authorized`, and stop.

Any refusal after the R0 create PATCH, or after R1's canary recognition,
deactivates the canary (`deactivate-unpromoted`, C3 still serving) before the
original refusal is reported. Both stages run under the same runner budget as
`c4-api`: a 75-minute work deadline plus a 15-minute reserve for guarded
cleanup, with matching workflow job and step timeouts. If the deadline fires
during the probe or the smoke, the stage enters that cleanup and deactivates
the canary. Without a budget it refuses `c4-budget-unavailable` before any
write. This cleanup covers a caught refusal or work deadline only. It does not
cover loss of the runner or an uncertain create: an uncertain write is never
replayed or cleaned up speculatively; stop and reconcile, then use
`deactivate-api` on the pending canary. **Traffic never moves in either
stage.** Shifting any weight to the canary, and creating the promotable
revision, remain separate steps that need their own reviewed source and
explicit authorization. The release identity's exec permission on the API app
is unverified: without it the stage fails closed with `origin-probe`; it never
adds a role.

**Canary exec is a planned method, not an approval.** Exec on the canary is
the planned way to prove app origin, and only when all of these hold:

- It runs the real production gateway client.
- It runs only in the explicitly pinned R0 canary (0% traffic, workers
  disabled), recognized by name and template digest.
- It uses scoped permissions and adds no role.
- It never runs against production C3.

This is not approval to run live exec or inference. Current source does not
yet meet every condition:

- The caller-origin probe is a standalone `getaddrinfo` resolver program, not
  the production gateway client. This is intentional: R0 makes no inference
  call.
- The R1 smoke uses the production `ModelGatewayClient` and unchanged
  production `Settings`, with only a per-send counting hook. There is no
  reviewed owner or admission context for the release caller, so the smoke can
  run only while hard quota and group policy are both off; otherwise R1 refuses
  `smoke-blocked-production-controls`.
- Both the probe and the smoke exec into the canary replica, and the release
  identity's exec permission is unverified.

**Consequences, pending owner decision.** Qualification is worker-free: the R0
canary sets `AI4IA_PRIVATE_RECOVERY_CANDIDATE=true`, and such a revision never
registers DTS runs or schedule work
(`test_candidate_never_registers_dts_run_or_schedule_work`). The mixed-worker
risk begins only when the promotable (candidate=false) revision is created, and
the owner decision is required there. If that revision is created without a
fence, these are the concrete consequences:

- **Duplicate or competing work.** Both images' DTS workers poll the same task
  hub. An in-flight orchestration or activity may resume on either image. A step
  can call a model or tool through the other image's gateway configuration, and
  a behavior difference between images can fail or alter that run.
- **Schedule slots.** If workers are unavailable for more than 300 seconds
  around a cutover or rollback, a due slot is recorded as missed, not
  backfilled.
- **Documents.** The new revision's recovery sweep can re-analyze a document
  that C3 is still processing once it is older than the stale threshold
  (`stale_seconds = max(3600, poll + 600)`), which duplicates Content
  Understanding work and cost.
- **Unknown drain.** A zero DTS count does not prove that sleeping timers,
  pending approvals or schedule slots are drained.

No acceptance of these risks is recorded. They remain **pending owner
decision**. Every path that would build a promotable revision refuses
`owner-decision-pending` until a reviewed source change records it. R0 and R1
do not, because they build and use only the worker-free canary. The DTS sample narrows the starting point only: it is
not a fence, and it does not close the mixed-worker window above.

**Readiness input still required from c2.** All repin pins stay unset until a
protected-lane derivation for the confirmed thankfulbay placement exists and
has been reviewed. The earlier external-host derivation (manifest `8dac7be4…`,
sidecar `f9b9b541…`, scope hash `8a491933…`, stream-probe base `a5c82e48…`) is
refused and is never an acceptance value.

The handoff is split by owner:

- The AI4IA protected lane retains and stages the exact derived manifest and
  sidecar bytes. It gives c2 only their SHA-256 digests, byte lengths and
  `qualifiedScopeSha256`, never the bytes. The sidecar stays
  `activationReady=false` at apply; Stage R computes its admission verdict
  separately from validated readiness evidence.
- c2-owned: a readiness artifact (`ai4ia-c2-shared-host-readiness/v1`) whose
  `bindings` equal those pins, including `qualifiedScopeSha256`. That hash
  covers the canonical `{models, operations, scopes}` set derived from the exact
  manifest bytes, so a scope enters only when the manifest declares its
  operations;
- c2-owned: passing `sharedIdentityAdmission` and `crossAppIsolation` test runs
  from the R0 pending canary. Candidate ingress stays deny-all until c2's own
  reviewed change admits that origin; AI4IA does not open it.

The reviewed values become `RPIN`, the readiness pin and the derived pins.
`callerOriginResolution` (private, exactly the pinned address) is not part of
the artifact: the stage's own exec probe must prove it.

**Deferred scopes.** Only `tool_loop`, `summarization`, `memory_planner` and
`document_processing` are qualifiable today; `embeddings` qualifies only if the
derived manifest declares `/embeddings`. `images`, `document_ocr`, `decision`,
`mai_chat`, `speech`, `image_edits` and `transcription` are deferred: the
readiness parser refuses them (`scope-unsupported`) until c2 confirms a mapping
for their provider-native operations and offline plus live evidence qualifies
them.

**Legacy API image for the repin.** Use the existing private-image producer from the
exact `main` SHA that contains the merged code:

1. Record the current values of `AI4IA_DEPLOYMENT_ENABLED`,
   `AI4IA_API_IMAGE_PRODUCER_ENABLED` and
   `AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED`.
2. Set `AI4IA_API_IMAGE_PRODUCER_ENABLED=true`. Leave the other two unchanged.
3. Dispatch `deploy.yml` from `main` with `operation=private-image`,
   `image_source_sha` equal to that run's `GITHUB_SHA` and `provision=false`.
4. Accept only a producer receipt whose signed SLSA/SPDX verification
   (`scripts/verify-image-provenance.py`) passed for the exact registry digest.
5. Restore `AI4IA_API_IMAGE_PRODUCER_ENABLED` to its recorded value.

See [Private-phase API image producer](#private-phase-api-image-producer). The
digest is pinned by a reviewed change; it does not authorize the repin.
The thin canary instead requires its separately pinned canary image and
`canary-image.json` receipt; neither is production provenance or promotion
authority.

#### Guarded thin production source (not activated)

`scripts/thin_production_readiness.py` implements the exact outer
`ai4ia-thin-production-readiness/v1` envelope, seven closed evidence schemas,
binding checks and promotion/rollback decision seams.
`scripts/thin_r1_readiness.py` implements the distinct raw thin-R1 schema.
This is **PROPOSED, pending gateway-owner and coordinator
co-review**, not a working release path. The source proposal reviewed for this
preparation has SHA-256
`e9892822e5a077fb5b221133b650b0557a8ecb89af15c710f840478dab5d846a`;
the associated evidence/projection/executor proposal has SHA-256
`7ce6de03f27751c449992b0ecbcc20125a865dde42342ae3abf5fa37a6ddf1c3`.
Neither proposal is issued evidence or permission for live operations.

The envelope is UTF-8 canonical JSON using
`json.dumps(sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)`
plus one LF, with exact keys, duplicate rejection, a 64 KiB limit and bounded
depth. Evidence addresses are exactly `"sha256:" + sha256`; `sha256` itself is
unprefixed. All seven checks are required, fresh within 24 hours with at most
five minutes' future skew, and carry distinct evidence addresses. The outer
R1 and build proof references identify underlying receipts, not the separate
assembled `r1Qualified` and `productionProvenance` check objects.
`productionImage.verifiedEvidenceBytes` permits the existing image verifier's
64 MiB verification-result bound; check envelopes remain at most 64 KiB.
The workflow identity uses the existing verifier's
`https://github.com/<repository>/.github/workflows/deploy.yml@refs/heads/main`
form. A boolean `productionProof`, including true, is never verification.

All five new source pins are unset: `THIN_PRODUCTION_BINDINGS`,
`THIN_PRODUCTION_READINESS_SHA256`, `THIN_PRODUCTION_VERIFIER_SHA256`,
`THIN_PRODUCTION_PROJECTION_SHA256`, and `THIN_PRODUCTION_EXECUTOR_SHA256`.
The bindings pin must contain every exact reviewed producer, issued thin
manifest identity/length/digest/model/operation, R1 identity, production
image/source/run/proof reference, target revision/template, gateway state and
previous C3 rollback/full-traffic preimage. Missing pins refuse
`thin-prod-not-pinned`; no artifact can supply its own pins.

Even with all pins set, shipping defaults unconditionally refuse
`thin-prod-evidence-verifier-unavailable`, `thin-prod-projection-unavailable`,
and `thin-prod-executor-unavailable` at the decision seams. The four manual-only
`thin-prod-create-api`, `thin-prod-qualify-api`, `thin-prod-promote-api` and
`thin-prod-rollback-api` stages use `scripts/thin_production_release.py` behind
the same unset roots. They additionally require an independently authenticated
stage approval/artifact/facts provider; its shipping value is absent and refuses
`thin-prod-stage-approval-unavailable`. No new credentials, permission grants,
secret inputs, signing stack, transport or label writes are added.
Synthetic tests exercise the actual existing ARM helper orchestration and
exact-revision exec selection, as well as the decision order, zero/unexpected traffic,
worker/DTS/background safety, image/configuration/revision drift, full rollback
binding and guarded inverse decision; they prove no live execution capability.
Named structural refusals are `thin-prod-encoding`, `thin-prod-schema`,
`thin-prod-binding`, `thin-prod-freshness`, `thin-prod-evidence`,
`thin-prod-pins`, `thin-prod-manifest`, `thin-prod-drift`,
`thin-prod-traffic`, `thin-prod-workers`, `thin-prod-rollback`, and
`thin-prod-concurrent-writer`.

Creation requires the separate pending promotable-worker owner decision,
independent production provenance and explicit exposure/worker approval **before**
its exact template PATCH. The exact immutable image, issued manifest and source
template bind the new revision at zero traffic; only that untrafficked candidate
may be contained after a known failure. C3 stays active and pinned. Qualification
uses the existing exact-revision ARM exec helper and the same bounded smoke,
but requires the production revision's already-pinned `candidate=false` setting.
Its thin model name comes from the hash-pinned production bindings' issued
manifest, so it does not need or change the legacy R0/R1 `REPIN_CONSUMER_MODE`,
which stays `legacy` by default.
R0/R1 still require `candidate=true`; neither mode flips the setting or weakens
the HTTP 503 guard. The smoke records **transport/path qualification only**.
It is not the independent application-origin/ingress positive evidence.
Full readiness and the exact template/app-state hashes are required for promotion.
The traffic-only write is single-use, immediately rechecked, and followed by
fresh full-state/health validation. A mismatch or uncertain write stops without
replay or automatic traffic overwrite. Separately approved rollback restores
only the pinned C3 traffic map, even if the new revision is unhealthy, after
checking the exact full-state inverse. No atomic ARM CAS is claimed.
Additional fixed refusals are `thin-prod-stage-binding`,
`thin-prod-executor-reused`, `thin-prod-promotion-readback`,
`thin-prod-projection-shape`, `thin-prod-secret-state`,
`thin-r1-schema`, `thin-r1-binding` and `thin-r1-evidence`.

Thin R1 additionally calls `scripts/thin_r1_readiness.py` for the distinct
`ai4ia-thin-r1-readiness/v1`. Its exact outer object binds the canary,
manifest, producer, generation time and three content-addressed receipts
(legacy prerequisites, worker safety and transport smoke). The seven assembled
check envelopes belong to production readiness, not this raw R1 artifact.
Its three trust pins remain unset and the real referenced-receipt verifier
is absent, so it refuses `thin-r1-readiness-unavailable`:
**thin R1 cannot report qualified**, even
with the retained legacy inputs and a successful legacy sidecar check.
R0 zero-traffic creation, the legacy R1 behavior and the sidecar-bound v1 parser
are unchanged. `r1Qualified` remains unavailable despite the implemented
bounded Responses transport/path smoke.

Before enabling, joint review must implement the independently authenticated
producers/verifiers for those seven schemas and the raw R1 references, approve
exhaustive effective-template/app/gateway field classification and wire the
authenticated stage approvals/artifact resolution and single-writer evidence.
The exact-revision transport and guarded executor source are implemented, but
cannot establish those missing facts. The provenance
verifier must reuse the existing signed SLSA/SPDX/image-scan policy, not accept
an assembler assertion. Positive tests must prove the exact production
revision's app-origin call. Negative tests need a correlated unauthorized
denial and credible independent proof of no backend invocation; timeout,
invalid authentication and missing logs cannot pass.

The updated outer `r1.manifestSha256` must equal `manifest.sha256`.
`productionRevision.appStateSha256` separately pins the full effective
application state, including pre-promotion traffic.
`rollback.trafficStateSha256` independently pins the traffic projection of
that same snapshot, not a derivation of the app-state digest.
Both require real byte recomputation and traffic consistency from the
reviewed projection policy. The proposed
`binding.revisionTemplateSha256` maps to outer
`productionRevision.templateSha256`, and `binding.appStateSha256` maps to
`productionRevision.appStateSha256`. The latest proposal uses the same strict
Python JSON canonicalization for versioned projections; no RFC 8785 dependency
or alternate encoding is used. `scripts/thin_state_projection.py` implements
versioned template, full app-state and independent full-traffic projections,
excluding only explicitly enumerated volatile metadata. It preserves array
order, absence versus null and numeric spelling. The source-owned exhaustive
field inventory and nonsecret-env/per-secret relevance policy remain unset;
unknown fields or unresolved literal secrets refuse rather than being dropped
or hashed. No secret contents are read or hashed.
Readable/pinnable metadata without secret-value reads includes secret names and
Key Vault-reference metadata, nonsecret environment values (including the current
literal manifest), immutable image references, revision configuration and
ingress/traffic. The seven app-scoped literal secret values (model gateway,
realtime, realtime GA, Speech Voice Live, Code Interpreter, official MCP and
WebIQ) have no versioned references and remain unresolved. Before excluding any,
joint review needs a per-secret data-flow proof covering routing, admission,
workers and rollback; otherwise a separately approved versioned-reference
change is required. Never fetch or hash those literal values.

The coordinator's read-only exposure observation found external ingress on port
8080, HTTPS only, no IP rules, Multiple revision mode and no platform-auth
configuration. Entra validation is in the application, not the ingress:
a tenant principal with the API-audience token can reach a 0%-weight revision's
FQDN. Zero traffic weight is not isolation. The pre-existing legacy 0% revision
was observed with candidate blocking off; deactivation requires separate approval.
Thin R0/R1 retain `AI4IA_PRIVATE_RECOVERY_CANDIDATE=true`, so HTTP blocking remains
load-bearing. The minimum proposed staging/proof approach keeps candidate
blocking for qualification with bounded exec-only smokes and gateway correlation.
The exact final production revision still needs its own 0% qualification; any
later template change, including removing candidate blocking, invalidates that
proof. A short-lived candidate-false staging window would have C3's public Entra
posture, not isolation, and needs explicit exposure approval plus fresh proof for
that exact final template. Gateway-owned cross-app denial must be correlated with
independent backend-noninvocation evidence. These choices and any stronger
network isolation remain unresolved, not implemented authorization.

Candidate HTTP blocking
and Entra stay intact; no short-lived test assertion, header bypass, label,
ingress change or secret migration is implemented. An inverse traffic change
also changes app state: its fresh pre/post projections and unknown-write
handling still need the separately reviewed executor, not the fake snapshot.

Execution still needs separate approved source pins; independent production
image publication/verification; safe staging at 0% of the exact final
production revision/image/configuration; an Azure-returned unambiguous
revision endpoint; fresh ingress/DNS/transport/roles/APIM/loaded-admission
evidence; separately approved bounded positive and negative tests; worker
safety; re-read complete traffic/rollback state; and a separately approved
promotion or rollback dispatch through the reviewed executor. Label access is
independent of weighted traffic and is not authorized here. The current C3
path remains the pinned rollback until qualification and approved promotion;
never transfer a canary's readiness to another image or revision.

The measured user route for context only is
`ai4ia.nomad-analytics.com` -> `ca-web-slurmfactory`, whose API origins point
to `https://ca-api-private-slurmfactory.purplemeadow-f874216c.eastus2.azurecontainerapps.io`.
The retained rollback is
`ca-api-private-slurmfactory--c3-d6f03ff-82642864` at 100%.
These historical route observations are not new pins, current readiness,
user-facing acceptance or permission to expose the gateway.

**Executable rollback.** Rollback never reuses or modifies C3. While the
candidate is untrafficked, C3 keeps serving 100% on the dedicated proxy:

- `deactivate-api` with `AI4IA_ROLLBACK_REVISION` set to the
  `--repin-<sha7>-<run>` candidate deactivates it while C3 serves 100%. It
  admits only an untrafficked worker-free candidate from the same reviewed
  source, pins and image.

This is the only rollback either repin stage supports, and it covers the R0
pending canary as well as the R1 qualified one. Each receipt records it as the
primary rollback, records the C2 `rollback-api` alternative to
`--c2-019c61c-53282221`, and marks rollback from a promoted revision
`held-until-promotion`.

**Promoted-revision rollback is held.** The promotable twin
(`AI4IA_PRIVATE_RECOVERY_CANDIDATE=false`) does not exist yet and has no
reviewed recognition. `rollback-c4-api` accepts only C4 sources; it never
treats the worker-free canary, or any other repin revision, as a promoted
source. A traffic rollback from a promoted repin revision to
`ca-api-private-slurmfactory--c3-d6f03ff-82642864` (gateway-on, dedicated
proxy, C3 manifest) needs its own reviewed source with exact recognition of
the promotable shape and offline coverage. It ships with the promotion step,
not before. The C2 alternative (`rollback-api` to
`ca-api-private-slurmfactory--c2-019c61c-53282221`) is gateway-off: model
traffic returns to the pre-C3 path and the shared-gateway selector is off.

Before creating each revision, before each traffic step and before rollback, the
stage's own read-only preflight requires a fresh, complete DTS active/pending
count of zero at `t0`. During the canary, any DTS active/pending count above zero
is a stop condition. Never flip worker, recovery or scheduling feature flags as a
shortcut. Stop and reconcile on an unknown write outcome; never replay. The
dedicated proxy stays running and is never deleted.

##### Bootstrap and qualification

The former ordering cycle (admission needs c2 evidence that c2 can capture only
from an existing AI4IA origin) is broken by the R0 → c2 → R1 split above, not
by relaxing anything:

- R0 needs no input that only c2's artifact provides, and refuses one if
  supplied. Its canary carries no traffic and is recorded as
  `qualification-pending`; it is never a promoted or serving revision.
- c2 qualifies that exact canary and authors the v1 artifact. Its reviewed
  digest and byte length become the readiness pin by a reviewed source change
  that records the qualified canary revision and R0's `canary_template_sha256`.
  The artifact never qualifies another canary.
- R1 requires the full readiness admission against the same canary, refuses
  any template drift from R0's receipt, and never re-creates it.

Serving C3 is never the test origin and never changes, and no readiness
artifact is hand-edited, back-dated or fabricated. If c2's qualification
fails, run `deactivate-api` on the pending canary; C3 keeps serving. A later
R0 then needs fresh c2 qualification and a new readiness pin.

##### Exec permission for the caller-origin probe

The probe uses the lane's existing exec transport: `POST getAuthToken`, then a
replica WebSocket. The release identity's permission comes from its documented
roles, subscription Contributor and Role Based Access Control Administrator
([greenfield standup](greenfield-standup.md#2-create-the-deployment-identity-and-oidc-trust)). That is documentation, not a
live-verified grant. If exec is refused, the stage fails closed with
`origin-probe`; it never adds a role. The transport runs `/bin/sh` and feeds a
fixed Python program through the pinned runner, so the program is fixed but the
transport is not argv-only.

##### Indirect egress (separate from worker safety)

Tool, MCP and plugin calls that reach model endpoints through their own clients
are not covered by the shared-gateway scopes. They are **not migrated** by the
repin and remain unknown. This is a coverage gap, not a worker-safety control.
#### `c3s-api` refusal-only preflight (not a migration)

`scripts/hosted_gateway_release.py` adds a `c3s-api` stage that **cannot start
or promote a candidate**. It is not offered by `hosted-gateway-release.yml`. It
requires the C3 rollback target and performs ARM GETs only. Those reads check
the baseline: Multiple mode, exactly `--c3-d6f03ff-82642864` at 100% and
gateway-on, and R1 `--c2-019c61c-53282221` gateway-off and untrafficked. It
then records the C3 recovery inputs and refuses an unparseable value. It
records the parsed `AI4IA_CU_MAX_POLL_SECONDS` exactly as configured,
including any fraction, and `stale_seconds = max(3600, int(poll) + 600)`,
which matches `library/ingest.py`.

These values are **not** the verified runtime setting. `Settings` also
reads `.env`, and the mapping from serving image to source is unverified.
An absent template entry is recorded as the source default of 300
(`source-default-unverified`). A present entry is a template observation
(`template-observation-unverified`). Both carry `runtime_verified: false`.

The stage then **always** refuses with `quiet-window-unavailable` at the
pre-create gate. There is no bypass, flag or manual override.

It retrieves no GitHub or stored secret and outputs no secret or manifest
value. It does inspect and hash the classified, nonconfidential operational
manifest literal that the C3 revision ARM GET returns, through
`gateway_on_release`. It derives no shared manifest or sidecar. It runs no exec,
acquires no exec token, adds no grant, sends no model call and performs no ARM
write. C3, R1/C2 and `deploy.yml` are untouched.

Both quiet-window gates (pre-create and pre-promote) are **unavailable**. They
require these fresh, production-wide signals:

- documents in `analyzing` equal 0;
- automation runs in any non-terminal state equal 0. Per
  `app/api/src/ai4ia_api/workflows/automation_models.py`, those states are
  `pending`, `acceptance_unknown`, `running`, `awaiting_approval`,
  `reauthentication_required` and `accounting_pending`;
- no active owner handle and no outstanding or unknown effect, including on
  terminal runs. `workflows/automation_service.py` keeps `handle.active` true
  after a terminal state while effects are dispatched or unknown, or usage is
  undelivered. `workflows/run_controller.py` can record terminal
  `outcome_unknown` while a dispatch is still unresolved. Cancellation can race
  in-flight work (see `docs/workflow-automation.md`);
- no document created or updated in the last 15 minutes.

The exact production-wide predicate is not established. Even complete counts
would not prove that a new schedule or admission cannot race a gate: an upload
schedules enrichment (`app/api/src/ai4ia_api/routers/library.py`), and a due
scheduler tick can claim a slot and launch a run
(`app/api/src/ai4ia_api/workflows/schedule_service.py`). No production-wide
admission fence has been established. No
authorized source has been established that proves these signals and their
freshness without exposing records, and production-replica exec is vetoed:

- `/api/admin/*` requires a signed-in admin user.
- `/health/*` exposes no counts.
- Zero DTS metrics do not prove drain.
- A production-replica exec counts program was rejected. A separately admitted
  replica count on 2026-11-15 returned incomplete, and its one-use permission
  was consumed.
- `/api/library/summary` covers only the caller's accessible documents and
  includes recent records by default.
- `/api/workflows/automation/runs` is per-owner, returns records and truncates
  to 20.
- `/api/admin/metrics/operations` reports terminal document events, not current
  `analyzing` or run state, and treats missing telemetry as partial.

An admin or manual attestation is **unproven**. Recovery context:

- `app/api/src/ai4ia_api/library/ingest.py` marks stale `analyzing` documents
  failed and purges their retrieval chunks at startup.
- `app/api/src/ai4ia_api/main.py` gates that sweep.
- `app/api/src/ai4ia_api/library/cosmos_repo.py` refreshes `updatedAt` on every
  patch.

That recovery context and same-image scale-out describe design, not runtime
proof. Mixed-worker safety and indirect tool, MCP or plugin egress remain
unknown.

Coverage would be partial: C3's four `gpt-5.4-mini` chat routes only.

- The durable/automation runner, `agents/streaming`, automatic memory
  planning, embeddings (including memory's `GatewayEmbedder`), images, Decision
  and other chat deployments stay on the legacy model-proxy path. This is source
  evidence, not observed traffic.
- Workflow MCP handlers call configured remote endpoints; their downstream
  egress, including any model destination, is unknown.
- Realtime/voice and Code Interpreter use their separate APIM paths.
- Claude is separate and out of scope.
- Content Understanding and Search are direct control/data-plane calls, not the
  legacy model proxy.

The safe next step is a separately reviewed, authorized counts/freshness source,
or another approved design. Only after that can a candidate-creating lane and
`rollback-c3s-api` be reviewed. The new revision would carry its manifest as a
per-revision literal env value. The lane never sends `configuration.secrets`, so
C3's template and manifest stay unchanged by construction.

After separate execution approval, the canary sequence is:

1. Gateway owner c2 proves the shared caller allowlist, header/status parity and
   negative cross-app/path isolation tests. **Only then** add the APIM caller
   overlap, retaining the dedicated caller.
2. Capture exact C3 and C2 rollback templates, manifests and active/healthy
   revision evidence. Before creating a 0%-traffic API revision, clear the
   established mixed-worker/recovery safety review: production startup runs DTS
   workers and document recovery even at 0%. Preserve worker/recovery/scheduling
   flags; never flip them as a shortcut. Fresh, complete zero DTS metrics remain
   required before creation, promotion and rollback, but do not prove sleeping
   schedules, approvals, timers or document recovery are drained. If that broader
   gate is unresolved, stop before startup or exec.
3. Under the reviewed new lane, keep the exact dedicated C3 serving at 100% and
   create the shared-path revision at 0%, preserving its image and protected
   template. Run a new, separately reviewed candidate-targeted four-route probe in
   that revision via approved exec, not a public revision label. The existing
   `stream-probe-api` stays dedicated-only and refuses a 0% candidate; do not
   relax its 100%-traffic binding. The new probe must bind C3 at exactly 100%, the
   untrafficked candidate and an unchanged projection before and after exec, and
   its passed receipt gates any shift. Correlate hashed `x-S7P-ID` with
   gateway-side evidence; prove egress reachability, not merely advertisement.
4. Shift traffic in separately reviewed steps with fresh worker/state gates,
   health and four-route evidence at each step. Unknown write outcomes stop for
   reconciliation, never replay. Preserve both active rollback targets:
   `--c3-d6f03ff-82642864` keeps the selector on and the original dedicated
   manifest/path; `--c2-019c61c-53282221` turns the selector off and uses its
   unchanged legacy gateway behavior, not the shared C3 path. Existing
   `rollback-api` supports only the latter. Gateway-on C3 restoration needs the
   new reviewed lane and intact original binding evidence.
5. Remove the dedicated APIM caller **last**, only after the rollback window is
   explicitly closed. A later dedicated C3 rollback must restore that overlap
   before sending traffic. Keep the dedicated proxy running; never delete it or
   remove the legacy proxy as part of this four-route transition.

### Release freeze sequence

This is an operator procedure, not an automated control. No freeze is active
because of this documentation or the producer code. Before declaring a freeze:

1. Record the exact `main` SHA, the current values of
   `AI4IA_DEPLOYMENT_ENABLED`, `AI4IA_API_IMAGE_PRODUCER_ENABLED`, and
   `AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED`, and all queued/running `deploy` and
   `foundry-assets` workflow runs. Set all three variables to literal `false`;
   either private producer can otherwise start while general deployment is
   disabled.
2. Do not assume changing variables stops a job already admitted. Wait for every
   active release, provision, image push, and downstream workflow to finish and
   retain its run/artifact receipt. Do not cancel an in-flight `azd provision`;
   a cancellation can leave an active ARM deployment. Prevent new merges/pushes,
   manual deploy/image dispatches, re-runs, and retry attempts while frozen.
3. For the frozen merge/push, verify the exact `deploy.yml` run reports
   `deployment_enabled=false` and the `deploy` job is `skipped`. Then inspect the
   exact `foundry-assets.yml` `workflow_run` consumer and confirm it skipped
   reconciliation because that exact deploy job was skipped. Check separately
   for already queued/running or manually dispatched Foundry-assets runs.
4. The `foundry-assets` manual-dispatch path is independent of the deploy-job
   flag. A flag-only freeze therefore is not complete: keep that dispatch
   unavailable by an independently reviewed repository-level operator hold and
   verify no such run is active. The workflow currently has no shared
   `AI4IA_DEPLOYMENT_ENABLED` gate for manual dispatch.
5. Resume only after the release owner authorizes it, all freeze receipts are
   reconciled, and the exact prior values are reviewed. Restore recorded values
   deliberately; do not infer them from current defaults or automatically
   enable either producer.

The deployment flag protects the ordinary job, not runs that have already
passed admission. A false value also does not disable the independent
`foundry-assets` manual dispatch. The status checks above are evidence for a
particular freeze window, not a distributed lock or protection against a
concurrent repository setting change.

### Topology and protected state

ACA's default Azure network reaches internet endpoints only; the environment
network type is immutable. Its environment private endpoint is an **ingress**
feature, not outbound Cosmos access. Use a side-by-side **external** Consumption
workload-profile environment for the API only. Keep the original web/proxy/API
resources and environment, existing API UAMI and all current Cosmos database,
partition, TTL, backup, identity and role-assignment contracts. There is no
customer-data migration or new Cosmos grant.

| Scope | Permitted recovery delta |
| --- | --- |
| New API network | One standalone RFC1918 VNet, /26 delegated API subnet and separate /27 PE subnet; the AI4IA recovery module does not manage gateway peering or DNS, NAT, firewall, VM or inbound ACA PE |
| New API environment/app | External Consumption environment; same API UAMI, configuration/secret references and signed ACR image. Candidate 0.5 vCPU / 1 GiB, min1/max1; active min1/max3 |
| Cosmos | Existing account stays Entra-only and public-network Disabled; one approved `Sql` PE, `privatelink.documents.azure.com` zone, VNet link and zone group |
| Existing web/proxy/APIM | Same environment, public domains, authentication and gateway path. Preserve actual web/proxy serving image digests during infrastructure reconciliation |
| Final traffic selection | Only web `API_BASE_URL` and direct voice `API_PUBLIC_URL` move together to the new API FQDN; no alert resource is reconciled by the scoped migration |
| Retained legacy API | Explicitly drain/deactivate only at the separately approved activation boundary; no deletion, resource replacement or parallel worker processing |

### Shared-gateway connectivity ownership

The shared-gateway B/C peerings and caller DNS link are separately owned by
`c2/ai4ia-connectivity.bicep`, under its `ai4ia-production-gateway` child. They
are not resources of `infra/modules/api-private-network.bicep`. The AI4IA
recovery module and release preflight must preserve this boundary: do not
duplicate, replace, delete, or reconcile those resources, and never run
complete-mode cleanup against the c2-owned connectivity scope. Before a staged
gateway route is considered reachable, use read-only evidence to verify the
existing peerings are `Connected` and the caller DNS link targets the intended
private environment. Missing or ambiguous evidence blocks readiness; it is not
authorization for AI4IA to create or repair shared connectivity.

The October 24 proposed source environment is
`cae-ai4ia-slurmfactory-api-private`, app `ca-api-private-slurmfactory`,
VNet `vnet-ai4ia-slurmfactory-api-private`: `10.241.0.0/25`, API
`10.241.0.0/26`, PE `10.241.0.64/27`. These were nonoverlapping in the bounded
subscription inventory, **not** an IPAM allocation or organization-wide proof.
Reconfirm policy, provider registration, environment/vCPU/network quotas, region
availability and a scoped what-if before requesting execution approval. Do not
register providers or provision as a validation shortcut.

The website URL, Entra registration/audience/API scope and browser origin remain
unchanged. API CORS and realtime allowed origins still derive from the original
web environment/custom domain. The new API ingress FQDN affects same-origin
server proxy traffic and direct browser voice WebSockets; reload runtime config
and reconnect voice only after approved cutover. Do not add a new audience,
wildcard CORS, API key in the browser, or an inbound private endpoint.

### Finite phases and acceptance

Set the phase and reviewed prefixes using the normal approved deployment
configuration path in [the configuration reference](../configuration-reference.md#api-only-private-cosmos-recovery).
Do not run the following transitions merely because the source exists:

1. **Candidate approval.** Obtain explicit approval for exact resources/CIDRs,
   incremental what-if and cost. Set `AI4IA_DEPLOY_VERIFY_CANARY=false`: this
   recovery has no model-call budget. The separate acceptance check uses the
   existing deploy identity's API token with
   `--skip-canary --decision-options`, requiring one authenticated bounded GET
   with a nonempty catalog-backed result. A missing token, 403/503, empty or
   malformed result fails, not skips. This replaces only the model/session
   canary: exact-image rollout, health, web/proxy and domain checks still run,
   followed by private network/runtime/phase/worker readback. No role or secret
   is added. Within `candidate`, separately preview/review/apply the eight-resource
   foundation. Then observe that environment's own Consumption quota; the old
   environment's headroom cannot stand in for it. Prepare the current signed API
   image, then preview/review/apply the single API resource with that exact digest.
   Web/voice stay on the original API. No old production image, functional
   placeholder, `--all`, mutable-tag or local-rebuild shortcut is accepted.
2. **Candidate proof.** Check approved Sql PE, DNS zone group and VNet link.
   Actual `/health/ready` resolves the canonical Cosmos account to private VNet
   addresses within the existing deadline, then performs the unchanged
   canonical-store check. Existing deletion/startup prerequisites still fail
   closed. The wired options check proves the existing deploy identity's authenticated
   API access, not a human browser session. Also check authenticated
   `/api/decisions/options` as a legitimate current owner without pressing Run.
   Retain exact signed release and stable serving
   revision/image evidence. Anonymous readiness is not that owner acceptance.
3. **Activation approval.** Explicitly drain/deactivate legacy API revisions
   using the existing approved operator path. Allow in-flight cleanup to finish;
   min0 alone is insufficient. `activate` refuses if any legacy revision is
   active **or any replica remains**, then applies the exact template-only
   activation PATCH with its already-observed serving digest and normal workers. Web/voice still target
   the old API. Keep the resulting outage window supervised and short.
   Obtain terminal raw ARM inventory before deactivation and require exactly the
   owner-approved active revision. Deactivate only that revision, then obtain a
   new complete inventory with every retained row inactive and at integer zero
   replicas. Never delete, truncate or skip historical revisions to fit a guard.
4. **Activated proof and cutover approval.** Observe stable healthy activated
   API, unchanged identity/account and current-owner options again. Only then
   authorize `private`, which switches web backend and voice endpoint together.
   Retain same-origin health/options and new voice configuration readback, with
   no voice/model session. Update the existing `AI4IA_UPTIME_API_URL` repository
   variable to the new API FQDN; Pages and uptime share this explicit target, so
   retained old `api` tags cannot silently select the wrong app.
   After completed cutover, a separately authorized routine release may restore
   the ordinary model canary configuration; the recovery itself grants no calls.

Candidate code allows only health GETs and authenticated Decision-options GETs;
it refuses other HTTP routes/methods and all WebSockets. Startup document
recovery, directory capture and DTS workers are suppressed. Memory warmup and
automation/deletion layout validation remain read-only; readiness is not
disabled. An options GET does not execute a model or gain broader permissions.
The active stage and candidate may both answer readiness, so the preflight
separately reads the actual candidate-mode flag before allowing final cutover.
The scoped creation path requires the prepared current-source immutable image;
a retained inert placeholder is never functional acceptance.

`check-api-private-network.py` performs scoped metadata reads only. Its normal
CLI writes no cloud state; the explicit `--azd-env` preprovision hook stores only
validated nonsecret target/image values in local azd state. It refuses incomplete
inventory, unapproved/mismatched PE/DNS, different identity/account, unsettled
images, active/terminating legacy workers or public DNS. The private VNet must
keep exactly its reviewed prefix. It must also have no peerings unless the
release-mode `deployment_operation` validation selects an authorized
registry-only `private-image` or `private-pair` operation for a completed,
unblocked cutover; those peerings must be well-formed and point to another VNet.
Provisioning, deployment, `--azd-env` hooks and every other operation still
refuse a peered VNet. This tolerance is read-only and does not validate gateway
peering health. It bounds reads to
64 calls, a 120-second admission budget and 45 seconds/512 KiB per CLI result;
each call's timeout also respects the remaining overall deadline. Legacy
inventory uses the raw `2024-10-02-preview` revisions endpoint with `pageSize=20`,
including inactive rows. Continuation must keep HTTPS `management.azure.com`,
the exact app path, API version and page size; only one bounded opaque
`skipToken` may be added. Unknown/duplicate query keys, repeated cursors and
duplicate revision names fail. Completion requires a terminal page without a
next link and totals strictly below 32 pages, 640 rows and 120 seconds.
Each row retains its own activity, replica count, running and provisioning
states. Inactive rows need Boolean false and integer zero, not null, a string,
or an inferred zero. Only active/missing/nonzero rows receive replica-list
checks (at most four); those checks cannot overwrite unknown or contradictory
inactive metadata. The page/row counts and stable row digest are bound into
preview and execution receipts and compared again immediately before apply.
Exhaustion or incomplete coverage is unknown, never drained.

### Exact activation and web template PATCHes

Activation's preview is a bounded comparison of fresh raw
`2024-10-02-preview` app state and the derived after-template, **not** native
ARM what-if or a full-resource deployment. The exact body is
`{"properties":{"template": ...}}`. It cannot contain configuration, identity,
secrets, ingress, tags or location. YAML update is prohibited because its
client path reads secret values.

The copied template changes only max replicas1->3 (matching the retained
legacy production profile) and `AI4IA_PRIVATE_RECOVERY_CANDIDATE` true->false.
Private readiness stays true. The image, every nonsecret environment value,
every secretRef and the probes are unchanged. The provider's read-only
ephemeral storage field is excluded; the revisionSuffix is deterministically
derived from the reviewed binding. An existing suffix, rerun attempt or prior
dispatch receipt refuses another send. That receipt is written before PATCH
and retained even on failure; unknown outcomes never authorize replay.

Immediately before sending, the raw configuration, metadata, identity, ingress
and template must still match the preview, and complete legacy inventory must
remain inactive/integer-zero. After sending, bounded read-only observation must
find that exact ready revision, with matching image/template and byte-identical
canonical protected-configuration and metadata digests. Readiness must pass.
An operator then runs `python scripts/preview-api-private.py verify-activation`
with `AI4IA_PRIVATE_ACTIVATION_RECEIPT` naming the verified execution receipt
and the existing `AI4IA_DEPLOY_CANARY_TOKEN` held only in that process. It
rechecks state, private readiness and authenticated Decision options. Never
put the owner token in workflow inputs or broaden the deployment actor's model
policy to make this check pass. Delivery/readiness and owner acceptance are
separate receipt states; no web/voice cutover is permitted before owner
acceptance succeeds.

Failed postchecks leave the app as-is for operator disposition. Only a proven
unhealthy new revision may be deactivated under the approved containment scope;
no automated rollback, legacy reactivation or repeated PATCH is implied.
Web cutover has its own `private-web-cutover-patch-v1` binding and `cutover-`
revision suffix, with the same raw-state, dispatch-receipt and replay controls.
It changes only `API_BASE_URL` and the existing `API_PUBLIC_URL` row to the
verified private API origin. An absent voice URL is not added and no voice
enable flag changes. Image, other environment rows, probes, resources, scale
and volumes remain byte-equal in the raw post-state, excluding the deterministic
suffix. The same read-only ephemeral-storage field is omitted from the request,
then checked against its original value on readback.

Immediately before web PATCH, the private API must still be activated and
return private readiness200, and legacy must remain drained. Afterward the
exact new web revision must be ready with unchanged protected configuration
and metadata, and the public web must return200. The owner verifier supports
`verify-cutover` for an authenticated Decision-options GET **through the web**,
not directly to the API. It requires the retained web domain in the raw ingress
configuration. Browser sign-in-shell and chat-page acceptance remain separate.
Neither PATCH applies to candidate creation or ordinary deployments.

The raw web GET reports `configuration.secrets: null` when no secrets are
configured. `configuration_intent` treats this exact null as the empty list;
nonempty and malformed values remain distinct and checked. This does not
authorize writing configuration or secrets: neither appears in the PATCH body.

It preserves the current private API and web/proxy image digests across
reconciliation, while normal production image signing/promotion stays intact.
An existing API-image receipt may survive a script-only source correction only
when its producer commit is an ancestor of the current clean main checkout and
the complete Git changed-path list contains no API, Dockerfile, image-workflow,
lockfile or build-context input. Both predicates still verify against the
original producer commit/run/image and original SPDX fingerprint. Successful
reuse records `imageReuse: "ancestor, no image inputs changed"` and the complete
changed-path list; an unproven ancestor, protected input change or signature
mismatch refuses reuse and requires a separately approved rebuild/fresh candidate.
`AZURE_API_APP_NAME` explicitly selects the deployment/capture/rollback target.
`AZURE_API_URL` remains the serving backend; `AZURE_API_TARGET_URL` is the
candidate/active target used during recovery.

These machine checks **do not** prove owner approval, signed provenance of an
earlier candidate run, current-owner options acceptance, quota or absence of
unrelated changes in a what-if. Those are retained release-gate evidence before
each approved transition, not a Boolean claiming acceptance. Use incremental
ARM deployment only; stop on any resource deletion/recreation, role/auth/data
change, unexpected VNet peer/subnet, or web/proxy environment move.
Scoped migration does not run the ordinary root's postprovision data-plane hooks.
No runner needs private Cosmos access. Actual Cosmos
acceptance runs through the new API, not a hosted runner or a developer's DNS.

### Cost, rollback and retained incident boundary

The parent's October 24 primary Azure Retail observations estimate
PE $0.01/hour + standard LB $0.025/hour + two standard IPv4 addresses
$0.005/hour each + DNS $0.50/month: **$33.35/month** at 730 hours, before
traffic, DNS queries, logs and compute. A supervised 30-minute 0.5-vCPU/1-GiB
candidate adds approximately **$0.027** active compute before requests/egress.
No free grant/discount is assumed. Active compute replaces the original API only
after its explicit deactivation; retained web/proxy/environment costs continue.
This is neither a cost cap nor an invoice. There is no Dedicated profile fee,
NAT, private resolver or extra service private endpoint in this design.

The scoped report binds the before-application revision/image/scale as a
configuration reference, not a claim that the broken legacy API is healthy.
Keep it with the operator's pre-step runtime evidence. Ordinary capture and
automatic rollback steps do not run in the scoped lane. A failed candidate leaves the original
outage and retained candidate resources for diagnosis; never delete data or reopen
Cosmos to make it green. After activation, recover to a previously proved
compatible revision in the **private** environment, keeping legacy workers
inactive. Returning web to the old firewall-blocked API is **not** healthy
restoration. Do not blindly replay an uncertain write, oscillate phase settings,
or turn both worker populations on. Removal of retained old resources requires
a later exact-resource cleanup approval.

Public references:
[ACA networking](https://learn.microsoft.com/azure/container-apps/networking),
[workload-profile subnet delegation](https://learn.microsoft.com/azure/container-apps/custom-virtual-networks),
[Cosmos Sql private endpoints and DNS](https://learn.microsoft.com/azure/cosmos-db/how-to-configure-private-endpoints).
The /26 is for workload-profile Consumption and is delegated; the legacy
Consumption-only /23 rule is different and must not be used interchangeably.

## Switching the search index tenancy model

`AI4IA_SEARCH_INDEX_PER_USER` (default `true`) chooses between an index per user
(`<AI4IA_SEARCH_INDEX_NAME>-u<sha256(user_id)[:32]>`) and one shared index
filtered by `user_id`. The `user_id` filter is applied on every query in **both**
modes, so isolation never depends on index routing alone.

**Flipping this value strands existing chunks.** Nothing is deleted, but reads go
to the other index, so every already-ingested document silently stops being
retrievable. Chat still answers — it just answers without the library. Plan the
switch as a migration, not a config change.

The chunk index is derived state: Cosmos holds the manifests and Blob holds the
raw bytes, `parsed.md`, and the `chunks.jsonl` sidecar, so it is always
rebuildable. The reindex endpoint rebuilds a document's chunks into whichever
index the store now resolves, re-embedding the stored chunk text rather than
re-running the analyzer.

**The reindex endpoint is per authenticated user.** `POST
/api/library/documents/reindex` rebuilds only the *caller's own* ready
documents, because the library is per-user and there is no admin cross-tenant
surface. There is deliberately no "rebuild everyone" call: it would have to
enumerate and act on every user's data, which nothing in this app is allowed to
do. So on a multi-user deployment the migration is a *communication* step rather
than one command — each user's library rebuilds on their first reindex, and
until then their documents are simply not retrievable. If that is unacceptable
for your user count, switch tenancy in a maintenance window and tell users to
run it, or add a deliberate admin backfill with its own review.

Sequence:

1. Set the value and deploy.
2. Rebuild each existing document so its chunks land in the new index. Run per
   user, against that user's own library:

   ```bash
   # Per caller, against their own library. Rebuilds every ready document.
   curl -X POST https://<api-host>/api/library/documents/reindex \
     -H "Authorization: Bearer <token>"
   ```

   This re-embeds from the stored `chunks.jsonl`/`parsed.md`; it does **not**
   re-run Content Understanding or Mistral, so the migration costs embeddings
   rather than a second analysis pass. The response reports per-document
   outcomes, so one unrebuildable document does not strand the sweep. Newly
   uploaded documents need nothing.
3. Optionally delete the now-orphaned index. The old one keeps costing storage
   and counts against the tier's index limit until it is removed:

   ```bash
   az rest --method delete --url \
     "https://<service>.search.windows.net/indexes/<old-index>?api-version=2024-07-01" \
     --resource https://search.azure.com
   ```

### The index limit is a ceiling on users

With per-user indexes the tier's **index** limit becomes a limit on **users**:

| Tier | Max indexes | Max users in this mode |
|---|---|---|
| basic | 15 | 15 |
| standard (S1) | 50 | 50 |
| S2 / S3 | 200 | 200 |
| S3 HD | 1000 per partition | designed for this pattern |

The user who would be number 51 on S1 cannot upload at all — index creation is on
the ingest path. Azure reports it as a generic 400 that never mentions tenancy,
so the store raises `SearchIndexQuotaError` naming both remedies: raise the tier,
or set `AI4IA_SEARCH_INDEX_PER_USER=false`.

Microsoft's own guidance is that a shared index with a tenant filter is the
cheaper pattern at small and medium scale, and that dedicated indexes suit
enterprise tiers or tenants past a size threshold. This deployment chose
per-user deliberately, with the ceiling accepted.

## Changing the Azure AI Search tier

`AI4IA_SEARCH_SKU` (default `standard`, i.e. S1) and `AI4IA_SEARCH_SEMANTIC_PLAN`
(default `standard`) are deployment parameters, but they behave **differently** on
an existing service and the difference matters.

| Change | On a new service | On an existing service |
|---|---|---|
| `searchSemanticPlan` (`free` -> `standard`) | Applied at create | Applied in place — it is a mutable property |
| `searchSku` (`basic` -> `standard`) | Applied at create | Applied in place, but **only through the management API/CLI/portal**, not by `azd provision` |

Azure supports moving an existing service between Basic and Standard (S1/S2/S3),
upgrades and downgrades, since July 2025. The capability landed in the
`2025-02-01-preview` Update Service API; the Bicep resource here is pinned to
`2023-11-01`, so do not assume a provision run performs the tier change. Drive it
explicitly and then align the parameter.

The `az search service update` command performs the in-place upgrade — no index
data is lost, and no reindex is required. Moving `basic` -> `standard` (S1):

```bash
# Semantic plan: fast, no downtime.
az search service update -n <service> -g <resource-group> --semantic-search standard

# Tier: a long-running operation. Took ~10 minutes end to end.
az search service update -n <service> -g <resource-group> --sku standard
```

During the tier change `provisioningState` reports `Provisioning` and `status`
reports `provisioning`; both return to `Succeeded`/`running` when it completes.
**The index survives the upgrade** — no reindex is required. Confirm when the
upgrade completes:

```bash
az search service show -n <service> -g <resource-group> \
  --query "{sku:sku.name,semantic:semanticSearch,state:provisioningState}"
```

Then set `AI4IA_SEARCH_SKU` / `AI4IA_SEARCH_SEMANTIC_PLAN` to match so IaC and
reality agree; leaving them behind means the next greenfield standup silently
provisions a different tier than production runs.

Do **not** delete and recreate the service to force a tier change. The service
name is derived from `uniqueSuffix`, so a recreate reuses the name but starts
empty. The chunk index is derived state and is rebuildable from the Cosmos
manifests plus the blob artifacts, so it is recoverable — but retrieval returns
nothing until the rebuild completes, which is a user-visible outage that the
in-place upgrade above avoids entirely.

Cost, from the Azure retail price API (East US; verify current prices before capacity decisions):

| | Basic | Standard S1 |
|---|---|---|
| Service | ~$0.10/hour (~$73/month) | ~$0.34/hour (~$248/month) |

The `standard` semantic plan is billed per query (~$1 per 1,000 semantic queries)
rather than as a monthly unit, and replaces the `free` plan's hard cap of 1,000
semantic queries/month. The retrieval breaker in `ai_search_chunks.py` is retained
on the paid plan because throttling and service errors present the same way as an
exhausted quota.

## APIM plane (single Basic v2 service)

The model/realtime/MCP plane is the `apim-mcp-<workload>-<environmentName>-<uniqueSuffix>` Basic v2 service (capacity 1), and it is the **only** APIM service in the environment. `apimcore.bicep` owns its identity and single diagnostic setting; `mcpgateway.bicep` owns the MCP children and `gateway.bicep` adds model/realtime children through the shared contract. When `speech_voice_live` is enabled, that same service also carries its WebSocket API (`/speech/voice-live/realtime`) and distinct subscription (`ai4ia-api-speech-voice-live`) alongside the Azure OpenAI `/openai/realtime` API and subscription. MCP uses an MCP-only product/subscription, so its key cannot call model/realtime APIs; each enabled voice provider also has a distinct key. Configure APIs, policies, keys, and Foundry RBAC before caller revisions update.

MCP, HTTP/SSE, Azure OpenAI Realtime, and any enabled Speech Voice Live objects
share the service's blast radius and resilience posture. Any change that touches
APIM still gets a **zero-delete what-if review** before it is applied.

The superseded PR-only `apim-v2-*` design was never deployed. A what-if must contain
no `apim-v2-*` creation. If resource inventory unexpectedly finds such a service, stop
and handle it through a separate explicitly approved cleanup.

<a id="speech-voice-live-posture-off"></a>
<a id="speech-voice-live-posture"></a>

### Speech Voice Live posture

The template remains default-off (`speechVoiceLiveEnabled=false`). When enabled,
set `AI4IA_SPEECH_VOICE_LIVE_ENABLED=true` and
`AI4IA_VOICE_PROVIDER_ALLOWLIST=azure_openai,speech_voice_live`. After any
change, run the authenticated canary for both providers and verify
`outcome=success`. Current enablement details live in
[`feature-enablement.md`](./feature-enablement.md#speech-voice-live-second-voice-provider);
do not infer enablement from retained APIM objects.

The canary target must be the `wss://` form of `AZURE_API_URL` with
`/api/voice/live`, never the web/Next.js hostname. Follow
[`feature-enablement.md`](./feature-enablement.md#speech-voice-live-second-voice-provider)
for the standing APIM review rules and the signed-in microphone regression check.
If the provider is disabled later, ARM incremental mode can retain its Speech
objects; inventory alone is not evidence of enablement.

### Deleted APIM name reuse

The retired Consumption APIM is gone from Azure and IaC; the shared Basic v2
`apim-mcp-*` service is the only APIM plane. Migration history is in
[`CHANGELOG.md`](../../CHANGELOG.md).

**If the name must be reused,** an APIM delete leaves the service soft-deleted and
holding its globally-unique name for 48 hours. Purge it first:

```bash
az apim deletedservice list -o table
az apim deletedservice purge --location <region> --service-name <name>
```

This does not apply to a normal redeploy of the surviving `apim-mcp-*` service.
