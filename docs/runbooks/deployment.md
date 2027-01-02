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
reconciliation, including mixed app/docs changes, `infra/`, `foundry/`,
`azure.yaml`, workflow changes and release scripts. Renames
include both old and new paths; deletions participate too.

| Release scope | Root provision before | Root provision now |
| --- | --- | --- |
| Push: only `app/**` (web, API, or both) | Yes | No |
| Push: `app/**` plus any non-app path | Yes | Yes |
| Push: `infra/**` or `foundry/**` | Yes | Yes |
| Push: release workflow/scripts or `azure.yaml` | Yes | Yes |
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
`main` ruleset requires the `Analyze (python)` and
`Analyze (javascript-typescript)` CodeQL contexts; there is no C# source or
`Analyze (csharp)` context. Keep required approving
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
push to main (app/infra/azure.yaml)             manual dispatch on main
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

A runtime-only APIM policy failure is not covered by rollback, which restores
container revisions only: a broken policy requires a fix commit and a fresh
provision.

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

The deploy workflow runs the catalog and prerequisite checks
before provisioning. Run the same checks before merging changes to those inputs:

```powershell
python scripts/gen-model-catalog.py --check
python scripts/gen-mcp-catalog.py --check
python scripts/gen-voice-provider-catalog.py --check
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

An empty custom-domain value tells Bicep to set `customDomains: []`; it does not
mean "leave the current binding unchanged." The workflow's custom-domain
preflight fails before capture/provision when a live binding exists but its
variable is missing. DNS remains external to Azure.

Read the current custom-domain bindings for your environment with:

```powershell
az containerapp hostname list -g rg-ai4ia-<env> -n ca-web-<env>
```

First-time bindings belong in the
[greenfield two-phase sequence](./greenfield-standup.md#62-bind-custom-domains-optional).
The workflow registers a new hostname before provision; a local provision needs
the documented `az containerapp hostname add` step.

### 2.3 Validate gateway direction

Model traffic goes only to the shared apps gateway named by the packaged
`apps_gateway.json`; the hosted SimpleL7Proxy and its APIM `openai` API are
removed from source. After a release, confirm the API revision runs with
`AI4IA_APPS_GATEWAY_ENABLED=true` and that `AZURE_APIM_GATEWAY_URL` is used only
for the toolbox MCP API. Do not add an application model-write retry loop: the
gateway owns retries.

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

App Configuration and its postprovision sentinel writer are removed from source;
the API and web have no readers. Deployment is incremental, so removing these
declarations does **not** delete the live `appcs-ai4ia-slurmfactory-vypvgrncoed2o`
store, its diagnostics or its grants. Live deletion remains a separate, held step
requiring gateway and user approval, not part of this source-only cleanup.

This local path rebuilds and has no automatic post-deploy rollback. Prefer the
workflow when the goal is a production release with recorded digest evidence.
Validate potentially destructive infrastructure changes in an isolated
environment first. Full-catalog validation requires a separate subscription when
subscription-wide model quota is consumed; otherwise use the explicitly reduced
profile and claims in the [teardown runbook](./teardown.md#1-validate-iac-without-pretending-subscription-wide-quota-is-duplicable).

## 4. APIM policy changes and gateway canaries

The app APIM carries only the toolbox MCP API (`ai4ia-toolbox-mcp`), not
inference. Model-gateway policies, fragments and their generator are retired with
the hosted proxy; model routing policy belongs to the shared gateway owner.

ARM what-if validates resources, not APIM's policy-expression compiler; review
an MCP policy change against an isolated environment first. Restoring a Container App revision does not change APIM: a policy regression
needs a fix commit and a fresh `azd provision`.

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
undeclared deployment still fail. The hard gate requires complete inventory of every declared account within the exact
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

**Not served (refused under apps-lane strict mode).** This troubleshooting entry described the retired hosted SimpleL7Proxy or
realtime path. Model errors now come from the shared apps gateway; see
[strict gateway-only thin consumer](#strict-gateway-only-thin-consumer).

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
explicit Mistral analyzer names remain unchanged.
The gateway alone owns and sets primary-account Content Understanding defaults
through receipt-backed manual REST until a gateway module exists. AI4IA's
postprovision hook only verifies the exact completion/embedding mappings and
analyzer readiness with GET. Missing/wrong defaults fail immediately with the
affected key names: ask the gateway to set them. Only transient/auth GET errors
retry within the 15-minute budget; AI4IA never repairs defaults.
The subsequent December 6, 2026 source cleanup removes `o3-deep-research` and
Microsoft-Decision-1 after their gateway-owned deployments were deleted.
Neither is desired inventory or runtime-selectable; Decision remains unavailable
because the external Microsoft-Decision-1.1 declaration is not an AI4IA-owned
catalog binding. This removal creates no deployment or capacity.
Speech Voice Live's independent managed `gpt-5.1` is not a deployment row in
this removal set. Claude remains disabled by default.

The same source change repins only `gpt-4o-mini-tts` from `2025-03-20` to
GA `2025-12-15`, keeping eastus2/GlobalStandard, baseline 10,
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
| `AI4IA_MODEL_RETIREMENT_CAPACITY_PROFILE` | Explicit `baseline` or `production`, matching the environment; production requires the reviewed catalog policy but report mode remains inventory/offerings-only, never quota collection or activation |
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
| Exact existing `rg-<workload>-<environment>` | Built-in **[Reader](https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/general#reader)**, `acdd72a7-3385-48ef-bd42-f606fba81ae7`, for group/account/deployment metadata |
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

#### Retirement-reader role-mismatch remediation

Use this path only when a fresh plan refuses with `Assignment role reference
mismatch.` for the resource-group grant (`group_reader`), because a deterministic
assignment already exists under the expected name with a different role. Sources
before the built-in Reader correction could create the grant with built-in
Contributor (`b24988ac-6180-42a0-ab88-20f7382dd24c`). This is documentation of an
operator procedure, not an automated step. It needs **specific Azure RBAC
approval** for the exact assignment ID, and must not run alongside other
identity/RBAC maintenance.

The fix is **delete, then create under the same assignment name**. Updating in
place does not work, for two reasons:

- ARM does not allow an existing role assignment's `roleDefinitionId` to change.
  A PUT with a different role on an existing assignment name is refused, so the
  role cannot be corrected in place.
- The setup script creates each assignment with `If-None-Match: *` and has no
  replace/update fallback. Re-running it while the old assignment exists
  collides on the same deterministic name and refuses.

The assignment name is derived from the workload/environment key and the
dedicated identity, so the recreated Reader grant keeps the same ID the reviewed
plan expects.

1. **Capture the preimage.** Read the exact assignment ID from the refused plan's
   `group_reader` intent, then save the current assignment to private storage
   outside the repository. It contains principal and scope IDs; do not commit or
   paste it into chat.

   ```powershell
   $assignment = '<exact-group_reader-assignment-id-from-the-plan>'
   az rest --method GET --url "https://management.azure.com${assignment}?api-version=2022-04-01" --output json > '<private-path>\group_reader-preimage.json'
   if ($LASTEXITCODE -ne 0) { throw 'Preimage read failed; do not delete.' }
   ```

   Confirm that the preimage's `principalId`, `scope` and assignment name match
   the plan, and that only `roleDefinitionId` differs.

2. **Delete only that assignment.** The identity loses resource-group metadata
   access until step 3 finishes, so a scheduled report in that window may report
   unknown coverage.

   ```powershell
   az rest --method DELETE --url "https://management.azure.com${assignment}?api-version=2022-04-01"
   if ($LASTEXITCODE -ne 0) { throw 'Delete outcome unknown; re-read before acting.' }
   ```

3. **Recreate it as Reader through the normal setup path.** Obtain a fresh plan.
   It should now classify `group_reader` as a missing step with built-in Reader
   `acdd72a7-3385-48ef-bd42-f606fba81ae7`. Review and approve that new digest,
   then run the same `--what-if` and `--apply` commands shown above. Do not
   hand-write a Reader PUT when the reviewed plan can create it.

4. **Verify.** Run the read-only plan or `--verify-configuration` again, and
   confirm that the assignment at that exact ID now references Reader.

**Rollback** is a re-PUT of the saved preimage to the same assignment ID. Send
only its writable `roleDefinitionId`, `principalId` and `principalType`
properties (plus `condition`/`conditionVersion` if present); ARM computes the
read-only fields. A rollback restores the previous, over-privileged Contributor
grant, so it also needs explicit approval and should be temporary. If step 3 has
already created the Reader assignment, delete that exact assignment first, for
the same reason the role cannot change in place.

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

### Dedicated least-privilege identities for Pages and the canary image producer

Two CI jobs that previously logged in with the shared deployment identity
(`vars.AZURE_CLIENT_ID` / `secrets.AZURE_CLIENT_ID`, OIDC subject
`repo:ian-t-adams/AI4IA:ref:refs/heads/main`, no environment) now use their own
dedicated identities instead (H1 re-scope, approved 2026-12-14):

| Repository variable | Identity | Scope | Used by |
| --- | --- | --- | --- |
| `AI4IA_READ_CLIENT_ID` | `id-ai4ia-read` | Reader on `rg-ai4ia-slurmfactory` only | `.github/workflows/pages-publish.yml` (`build` job, called by `pages.yml`) |
| `AI4IA_CANARY_CLIENT_ID` | `id-ai4ia-canary` | AcrPush + Reader on the AI4IA registry only | `.github/workflows/canary-image.yml` (`publish` job) |

Both jobs keep the same no-environment OIDC subject as before; only the
`client-id` passed to `azure/login` changes. A guard step immediately before
login fails closed, following the same pattern as
`model-retirements.yml`'s `REPORT_CLIENT_ID`/`DEPLOY_CLIENT_ID` comparison, if
the new variable is empty, not a GUID, or equal (case-insensitively) to the
deployment identity (`AZURE_CLIENT_ID`). `canary-image.yml` is not a reusable
workflow, so it reads `vars.*` directly. `pages-publish.yml` is reusable and
is called by `pages.yml`, so the pre-existing masking contract in
`scripts/tests/test_public_status.py` applies: the callee must never read
`vars.*` directly — every value it needs, including non-sensitive repository
variables, is declared in its own `workflow_call.secrets` interface and
forwarded by the caller as `${{ vars.<KEY> }}`. `pages-publish.yml` therefore
declares both `AI4IA_READ_CLIENT_ID` (required) and `AZURE_CLIENT_ID`
(optional, used only for the reuse guard) as workflow_call secrets; `pages.yml`
forwards both from the matching repository variables.
Creating the two identities and granting their roles is out of scope for the
workflow changes themselves; only an operator with Azure RBAC authority can
provision `id-ai4ia-read` and `id-ai4ia-canary` and set the two repository
variables, after which the existing jobs pick them up automatically.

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

**Not served (refused under apps-lane strict mode).** This troubleshooting entry described the retired hosted SimpleL7Proxy or
realtime path. Model errors now come from the shared apps gateway; see
[strict gateway-only thin consumer](#strict-gateway-only-thin-consumer).

### 7.11 Model call returns `400 model_path_mismatch`

**Not served (refused under apps-lane strict mode).** This troubleshooting entry described the retired hosted SimpleL7Proxy or
realtime path. Model errors now come from the shared apps gateway; see
[strict gateway-only thin consumer](#strict-gateway-only-thin-consumer).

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

**Not served (refused under apps-lane strict mode).** This troubleshooting entry described the retired hosted SimpleL7Proxy or
realtime path. Model errors now come from the shared apps gateway; see
[strict gateway-only thin consumer](#strict-gateway-only-thin-consumer).

### 7.15 A terminal 4xx returns the right status with `Content-Length: 0`

**Not served (refused under apps-lane strict mode).** This troubleshooting entry described the retired hosted SimpleL7Proxy or
realtime path. Model errors now come from the shared apps gateway; see
[strict gateway-only thin consumer](#strict-gateway-only-thin-consumer).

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

**Historical incident; the sentinel gate is retired.** Its Azure CLI token request
failed after a long provision because `azure/login` supplied a single short-lived
OIDC assertion. The former fix used a fresh azd token per attempt. The store,
sentinel writer and token helper are now removed from source; do not restore or
repair them. The retained store and grants require separate approved live cleanup.

#### The same expiry later in the job: `Preflight the post-deploy canary token` fails

Historical symptom — provisioning and every then-active postprovision gate passed,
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
| +14.4 | App Configuration sentinel (now retired) | `AADSTS700024` |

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

### Document Blob private-path repair

The private-Cosmos migration originally left document Blob public access
`Enabled` in source and provisioned no Blob endpoint. Production storage is
public-network `Disabled`: RBAC alone cannot provide a network route. Keep
shared-key access disabled; do not restore public access or request a policy
exception. The private root now declares document storage public access
`Disabled` in phase `private` only; other phases retain their previous setting.
`api-private-network.bicep` reuses `blob-private-network.bicep` whenever document
storage is provisioned in a non-legacy phase.

The direct **`private_step=blob`** packet repairs an already-private account after
completed private cutover, including after the legacy API has been retired.
It reads the serving private API's exact document account binding and refuses
public/shared-key-enabled storage.

**Apps-lane pinned-Multiple posture.** The apps gateway release lane keeps the
web and private API in `Multiple` revision mode, each with exactly one revision
at weight 100. In `check-api-private-network.py`, `blob_app_read_only`
admits `blob`, read-only `blob-verify` and the separate `media-blob` job
independently of registry-only producers. Admission and the packet context
accept this pinned posture as well as `Single` mode. In `Multiple` mode
the traffic must be exactly one row,
`{revisionName, weight: 100}`, naming a revision. That revision must be active,
`Healthy` and `Provisioned` with an exact ACR digest, and it must not change
between reads. The account binding comes from that serving revision,
never from a newer staged app template. Split, partial, multi-row, unnamed,
labelled, unhealthy, inactive or moving revisions refuse. The blob path emits no
preserved web/API recovery images and captures no app template or rollback
target. Do not change revision modes or traffic to run it. This exception does
not relax `Single` mode for ordinary provisioning or app recovery.

The document packet uses the existing non-delegated `cosmos`
endpoint subnet, without writing the VNet, subnets, NSGs, managed environment,
storage account, app configuration, identity, traffic, gateway or models.
The expected what-if is **four Create resources only**: the `blob` private
endpoint `pe-<workload>-<environment>-api-private-blob`,
`privatelink.blob.core.windows.net`, its non-registering private-VNet link,
and the endpoint's `default` DNS zone group. Modify/Delete or extra writes
refuse. Existing resources must be proven source-identical before a no-op is
accepted. The standard fresh binding, main-only OIDC, admission and frozen
incremental-packet apply guards remain in force.

After this source is reviewed and merged, with the existing phase `private` and
model canary disabled, preview and then separately apply the reviewed binding:

```powershell
gh workflow run deploy.yml --ref main -f operation=preview -f provision=true -f private_step=blob
gh workflow run deploy.yml --ref main -f operation=deploy -f provision=true -f private_step=blob -f preview_binding="<fresh reviewed blob preview binding>"
```

`provision=true` selects the exact direct-module ARM apply, **not** root azd
provisioning. Do not select `foundation` (candidate-only), rerun cutover, change
the phase, or reconcile the root merely to repair Blob.

**Admission while deployment is disabled.** `AI4IA_DEPLOYMENT_ENABLED` stays
`false`; do not change it for this repair. The validation job emits
`blob_packet_admitted=true`, and the `deploy` job runs, only for a
`workflow_dispatch` on `refs/heads/main` with `operation` `preview` or `deploy`,
`private_step=blob`, `provision=true` and phase `private` (identity and private
network variables present). This admission never enables push-triggered runs,
`auto`, `image`, any other `private_step` or `provision=false`. Image producers,
apps and web releases, `blob-verify` and `media-blob` have separate gates. The job's
"Confine the disabled-deployment Blob packet admission" step refuses any other
observed release mode. On this path the root `azd provision`, `azd deploy`,
image build/push, canary and Foundry handoff steps stay off because they require
the `ordinary` or image execution modes. The Foundry assets workflow reacts only
to push-triggered deploy runs, so it skips this dispatch.

Expect one endpoint NIC
and IP within the existing endpoint subnet, plus Blob DNS resolution changes
within the linked API VNet. Private DNS affects Blob names resolved in that VNet;
it creates a record for this document account, not the separate media account.
No application image change is required. After a separately authorized apply,
verify the connection is Approved and the account's normal Blob hostname resolves
privately **from the API environment**, then repeat an authenticated library
upload/read. A source build or what-if alone does not establish restored service.

#### Repeatable post-apply idempotency check (`private_step=blob-verify`)

The blob preview above admits only the four **Create** rows, so once the packet
has been applied (#779 applied it at 15:24Z on 2026-12-12) it can no longer be repeated (run
49004388065 refused with "Blob resource properties are missing."). Use the
separate read-only lane instead, for example to prove that the deploy identity's
resource-group-scoped rights on `rg-<workload>-<environment>` still suffice
after a subscription-scope role is removed:

```powershell
gh workflow run deploy.yml --ref main -f operation=preview -f provision=false -f private_step=blob-verify
```

The validation job emits `blob_verify_admitted=true` (and `deployment_enabled`,
`private_image_producer_enabled`, `blob_packet_admitted` all `false`) only for a
`workflow_dispatch` on `refs/heads/main` with `operation=preview`,
`private_step=blob-verify`, `provision=false`, phase `private` and the identity
and private-network variables present. It does so whatever
`AI4IA_DEPLOYMENT_ENABLED` says; any other `blob-verify` combination fails
closed, and every other admission is unchanged. Only the dedicated
`blob-verify` job runs: checkout, pinned Bicep 0.45.15, the deploy identity's
OIDC `azure/login`, then `scripts/verify-blob-private-network.py`. That job runs no
`azd`, sets no `execution`/`image_execution`, issues and accepts no preview
binding, and never calls `deployment group create`.

The verifier repeats the read-only release admission (`check-api-private-network.py`,
which must observe a completed private cutover), builds the frozen
`blob-private-network.bicep` packet with exactly the parameters the `blob`
preview builds, and runs `az deployment group what-if --validation-level Provider`
at resource-group scope. It **passes** only when each of the four packet
resources is `NoChange`, or `Modify` whose every delta row is on this allowlist
of server-defaulted/response-only paths. Each rule also pins the live value, so
a real change to that property still fails:

| Packet resource | Allowlisted delta | Required live (`before`) value |
| --- | --- | --- |
| `privateDnsZones/virtualNetworkLinks` | `properties.resolutionPolicy`, `Delete` | `"Default"` |
| `privateEndpoints` (`-blob`) | `properties.isIPv6EnabledPrivateEndpoint`, `Delete` | `false` |
| `privateEndpoints/privateDnsZoneGroups/default` | `properties.privateDnsZoneConfigs` `Array` -> `[n]` `Modify` -> only `etag`, `id`, `type`, `properties.provisioningState`, each `Delete` | response-only strings |

Evidence: a read-only what-if of the applied packet on `rg-ai4ia-slurmfactory`
(2026-12-12) returned exactly these three `Modify` rows plus the zone as
`NoChange` (its snapshot carries no `properties`), with all other rows
`Ignore`. The desired-state snapshots must also match the frozen packet body,
accepting only the owning-resource-group echo beside the VNet/subnet references
(as the `blob` preview does).

The job **fails** with a distinct category:

- `drift`: any packet `Create` or `Delete`, a non-allowlisted `Modify`, a changed
  desired-state body, or a non-`Ignore` row outside the packet.
- `incomplete`: a packet resource missing or `Ignore`d, `Deploy`/`Unsupported`/unknown
  rows, ARM diagnostics, a failed or malformed what-if, or no completed cutover.
- `permission`: an `AuthorizationFailed`/`LinkedAuthorizationFailed`/`Forbidden`
  denial on any admission read or on the what-if itself.

`Ignore` rows for other resources in the group are expected and only counted.
The content-free `blob-verify-<run>-<attempt>` artifact (`report.json`) records
the category, reason, each packet resource's role and `changeType`, the
allowlisted paths it used and the allowlist itself; no subscription, resource
names, account or provider values. The step summary shows the same table.

Document-account consumers are the API's document library (ingest, retrieval,
downloads/exports and cleanup), inline attachment originals/deletion, and
document-processing artifacts. They use the API managed identity in the private
API environment. The browser/web server calls API routes and does not receive
Blob URLs; Content Understanding receives binary bytes, not a Blob URL. The
image/avatar store uses a separate account and is outside this repair; its
separate path is [Media Blob private path (standalone)](#media-blob-private-path-standalone).
Recheck these bindings before applying if deployments have changed; stop if another
consumer cannot use this VNet's private path.

### Media Blob private path (standalone)

The private API uses the generated-media account's `images` container for
image artifacts and the video proof ledger. On 2026-12-25 one caller-filtered
`PutBlob` returned `403 AuthorizationFailure` during the refused proof. Public
networking was disabled, the account had no private endpoint, and the serving
API identity already had Blob Data Contributor. A missing network route is the
likely cause, not a recovered proof refusal code or proof of write permission.
Keep public networking, shared keys and anonymous Blob access disabled.

[`infra/modules/media-blob-private-endpoint.bicep`](../../infra/modules/media-blob-private-endpoint.bicep)
is selected only by the dedicated `media-blob` job in `deploy.yml`, never by
the document packet or the root. It references the existing `privatelink.blob`
zone and non-delegated `cosmos` endpoint subnet, reuses the existing VNet link,
and derives the account name exactly as `data.bicep` does. Compare the target
independently with the serving revision. The only parameters are `location`,
`tags`, `workload` and `environmentName`; copy the document endpoint's exact
tags, without a `SecurityControl` or other exemption.

Do **not** deploy `data.bicep`, the root or any `azd provision` for this. In
phase `private` the root now declares the media account `publicNetworkAccess:
Disabled` (`mediaStoragePrivate`, as `documentStoragePrivate` does), so a root
reconcile can no longer re-enable it. A reconcile would still rewrite
`networkAcls` and could drop the Defender for Storage resource-access rule that
policy deployed, and the subscription's storage Modify policy forces `Disabled`
on any write that is not. That drift is why this repair stays out of the root.

**Evidence (read-only, 2026-12-25; not authorization).**

- The private API environment sits in the `api` subnet of the private VNet,
  whose DNS is Azure-provided (no custom resolver). The zone has one link (this
  VNet, registration off) and one A record, for the document account.
- The existing document endpoint is `Approved` in the `cosmos` endpoint subnet:
  a /27 with 24 of 27 assignable addresses free. There are no resource locks.
- The management-group deny policy lists only classic network/storage types; no
  private endpoint, private DNS or storage type in this packet is denied. No
  failed activity-log operation in the group over seven days.
- The reviewer's Provider what-if returned two `Create` and 44 `Ignore` rows.
  This is not evidence that the production deploy identity has applied anything.
- The existing production GitHub OIDC identity has unconditional Contributor at
  the app resource group. This covers the deployment, endpoint and DNS group
  writes, subnet and zone joins, and the Storage private endpoint approval
  action. The serving API identity is different: it has one unconditional
  Storage Blob Data Contributor assignment at the media account. No new role,
  subscription-wide grant, provider registration or variable change is expected.
  Stop on a denied operation; do not expand permissions or switch identities.

**Exact limited approval scope.** One incremental resource-group deployment of
this module into `rg-<workload>-<environment>` whose what-if is exactly:

| Resource | Change |
| --- | --- |
| `Microsoft.Network/privateEndpoints/pe-<workload>-<environment>-api-private-media-blob` | Create |
| its `privateDnsZoneGroups/default` | Create |

Only unrelated in-group `Ignore` rows may accompany these two exact creates.
`FullResourcePayloads` can repeat inventory metadata on an `Ignore`. A non-null
`after` must match `before` exactly, including JSON types, identify the same
resource ID, group, type and name, and contain only recognized metadata, never
`properties`. Neither target can be ignored. The digest includes every row,
so even a different matching pair invalidates the previous binding.
Missing, duplicate, changed, unsupported or diagnostic rows stop the release.
Approval must cover endpoint charges and the managed effects: one NIC and
subnet address, the account-side private endpoint connection and one media DNS
A record. Media resolution may briefly fail between endpoint and group creation.
Do not write the storage definition, ACLs, Defender rule, containers, roles,
zone, link, VNet, subnets, NSGs, document endpoint, apps, traffic or gateway.
This release neither activates video nor authorizes any model request.

**Release sequence, once authorized.** Obtain explicit authorization to publish this
change, pass the required CI and merge through a protected PR. The merge does
not run this job. Keep `AI4IA_API_NETWORK_PHASE=private`,
`AI4IA_DEPLOYMENT_ENABLED=false` and `AI4IA_DEPLOY_VERIFY_CANARY=false`.
Use only the production environment on current `main`, manual first attempt,
one operator and the existing `deploy-production` concurrency group. Leave all
unrelated inputs empty. Here `provision=true` selects **only this direct ARM
packet**, never `azd provision`, image production or an app rollout.

1. Before any apply, reconfirm the exact serving API revision, `images` binding,
   managed identity and assignment, account security settings and zero endpoint
   connections. Check the document endpoint, A record IP and TTL, sole
   non-registering VNet link, Azure-provided DNS, subnet capacity, locks,
   policy and unchanged API/web traffic and rollback revisions. With separate
   owner approval, capture **DNS only** from that serving workload: the document
   hostname resolves privately, media does not yet resolve to a private endpoint,
   and one unrelated hostname provides a control.
2. With preview approval dispatch `operation=preview`, `private_step=media-blob`,
   `provision=true`, `image_source_sha=<exact current main SHA>` and **no**
   `preview_binding`. Review the `private-preview-<run>-<attempt>` report from
   that deployment identity's `Provider`, `Incremental`, `FullResourcePayloads`
   what-if. Require exactly the two creates above, no blockers, the same SHA and a fresh
   binding. The report contains roles, field names, counts and digests, not raw
   provider bodies or parameters. A binding prevents drift; it is not approval.
   For an independent `currentConfiguration` comparison, match the runner's
   Azure CLI and extension set. The optional Container Apps extension can add
   configuration fields. Never drop fields or substitute a digest to force a match.
3. Only with explicit approval for that exact result, dispatch `operation=deploy`
   with the same step, provision switch and SHA plus the reviewed `preview_binding`
   within 30 minutes. The job repeats admission and what-if, compares the frozen
   files, checks current main, expiry and absence of a binding-derived deployment
   claim, then invokes one incremental resource-group create. Keep the
   `private-execution-<run>-<attempt>` receipt. On timeout, cancellation,
   `outcome_unknown`, missing evidence or any ambiguous claim, stop and reconcile
   ARM state read-only. Never replay. Serialization is not an ARM create-only fence.

**Read-only acceptance.** The job does not execute inside the workload or
contact Blob data endpoints. A successful ARM deployment is not runtime proof.

1. Verify both resources `Succeeded`, one `Approved` connection, and one NIC
   IP in the expected subnet. Confirm exactly one new media A record equal to
   that IP, the same document IP/TTL, link and endpoint, and unchanged account
   settings, roles, API/web revisions, fallbacks and traffic.
2. With separate diagnostic approval, repeat only the three DNS checks from
   the same serving API workload. Require the media host to resolve to the
   new private IP, the document host to its original IP and the control to be
   unaffected. Stop on any mismatch or uncertainty.
3. Only then, with owner approval, use that API workload's existing managed
   identity for **one** bounded HTTPS
   [Get Container Properties](https://learn.microsoft.com/rest/api/storageservices/get-container-properties)
   `HEAD` on its normal media Blob hostname, path `/images?restype=container`.
   No retries, redirects, list, Blob read, upload or write. Keep only status
   and pass/fail, never headers, tokens, URLs or container metadata. Stop on
   any result other than 200, including timeout or unknown outcome.

These controls establish private routing, TLS and authenticated **container
read** readiness only. They do not prove ledger writes, dispatch or playback.
The first write requires a separately approved provider-free proof with a fresh
reference. Never reuse the prior proof or its authorization.

**Rollback requires separate approval.** Remove only the media endpoint's
`default` zone group, then the media endpoint. Verify the media record and
connection are gone, the account is still private, the document IP/TTL and
link are unchanged, and no other resource or data was removed. Never delete
the shared zone, VNet, storage account, containers, blobs or role assignments.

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

Registry-only producers (`private-image` and `private-pair`) read the serving
web and private API revisions without capturing them as recovery
evidence. Each app can be in Single mode (settled latest-ready revision) or in
Multiple mode with all traffic pinned to exactly one named revision at weight
100. That revision must still be active, Healthy, Provisioned and stable when
read again. Other active revisions without traffic rows do not invalidate
this read. This does not relax recovery's Single-mode requirements or
`apps-stage`'s separate requirement for a retired lane.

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
receipt can be consumed by the web-only lane below, not by `apps-rollout`.
It proves neither runtime compatibility nor readiness. The producer changes
no revisions, configuration or traffic; it uses the existing deploy job's
Azure/registry identity.

### Signed avatar profiles

These are optional app-only profiles, not provisioning or gateway changes.
Keep them absent for ordinary rollouts. Do not project one with a video window,
proof stage, custom key or an unrelated configuration edit; a later video window
may keep only the unchanged admin text profile
([signed video qualification](#signed-video-qualification)). The gateway
owner must first confirm the [REST and private Speech WebSocket contracts](feature-enablement.md#custom-photo-avatars)
on the **original** avatar home, including private DNS and authorization.
The two eligibility GETs alone cannot prove live use, creation, or preview
delivery. Do not rerun a spent check or use credential-bearing links as evidence.

1. Verify the existing Entra, Cosmos and private `avatars` container, the
   matching image account, usage, restrictions, and current web custom domain.
   Supply one approved existing claim, never a user identifier or new role.
   Check that the intended caller can use the managed Speech model and existing
   policy; the profile does not relax any other domain. Use-only needs no
   provider write. Text creation requires separate Limited Access and cost
   approval, the gateway's exact PUT, attestation, and explicit approval of
   the temporary preview-copy exception. Neither profile enables deletion.
2. Use `private-image` and `private-pair` from the same current main SHA,
   `provision=false`, private phase, ordinary deployment off. Keep the original
   API and pair receipts separate. Retire a previous rollback only after
   explicit approval and idle evidence. Do not infer idle from traffic weight.
3. For the API use `media_profile=avatar-use-v1` or `avatar-text-v1` with
   the [apps release lane](#steady-apps-gateway-release-lane). The masked
   `AI4IA_APPS_MEDIA_APPROVAL` contains exactly `profile`, `receiptSha256`
   (release-script digest of the verified API receipt), `claim` (`roles`,
   `groups` or `admins`), `value` (exact existing selector; for `admins` the
   literal setting name `AI4IA_ADMIN_SUBJECTS`), `voiceOrigin` (issued
   `wss://<service>.azure-api.net`), `model` (exactly `gpt-realtime`),
   `liveMaxSeconds` (integer 1–3,600), `previewCopy` (Boolean, false for use,
   true only for text). Keep actual selectors and endpoints out of source,
   artifacts and workflow inputs. An existing `avatars` domain must match;
   an absent one gets only this default-deny mapping. The script refuses a
   candidate holding any `AI4IA_APPS_VIDEO_*`, `AI4IA_APPS_MEDIA_*` or
   `AI4IA_APPS_GATEWAY_CONFIG_PATH` row, so video jobs stay off and the
   standalone video header observation remains admissible. The receipt's
   `media` object records only `profile`, `model`, `liveMaxSeconds`,
   `previewCopy`, `addedEnv`, `changedEnv` and `previewBinding`. The
   `admins` selector requires the serving template's plain
   `AI4IA_ADMIN_SUBJECTS` list of canonical object IDs and a canonical
   `AI4IA_ENTRA_TENANT_ID`; neither value is copied into the receipt, and no
   directory role or group is created.
4. Use `apps-preview`, exact `image_source_sha`, `api_image_receipt`,
   `provision=false` and default `private_step`. Review the revision and
   redacted delta; repeat as `apps-rollout` with exactly the resulting
   `media.previewBinding` in `preview_binding` within 30 minutes. Read it
   from `execution.json` in the retained
   `apps-gateway-release-<run>-<attempt>` artifact; the job log prints it
   redacted. The release reads `preview_binding` only from the runner's
   dispatch event file, never from job or step environment, arguments or
   output. A media preview refuses a binding, and so does every API or web
   operation without a media profile. Clear
   temporary approval metadata after use. The relay accepts one owned avatar
   on Speech only. It never enables the legacy realtime route or changes
   ordinary voice time limits.
5. If `VOICE_LIVE_ENABLED` and a matching `API_PUBLIC_URL` already work,
   use the ordinary signed web image release. Otherwise use
   `media_profile=avatar-web-v1` with `web-preview` and `web-rollout` and the
   exact pair receipt. Bind the latter to the web preview's own fresh
   `media.previewBinding`, read from `execution.json` in its retained
   `web-release-<run>-<attempt>` artifact (the job log prints it redacted,
   and the release reads `preview_binding` only from the dispatch event file).
   The only addition is `AVATAR_LIVE_API_PUBLIC_URL`
   equal to the existing app API origin. The browser still requires the
   matching API avatar-only signal and owner gallery; the upstream origin,
   credential and policy are never sent to it.
6. Verify the intended owner's saved gallery and controls only with
   authorization. A live start or paid creation requires its own consent.
   To back out, use `web-rollback` first if needed, then `apps-rollback` to
   the sole healthy prior revision without profile or approval inputs.
   Rollback may keep identical avatar settings or turn them off; it refuses
   (`rollback-cannot-enable-avatar`) a target that would enable avatars or
   change their rows, live limit, selector, voice provider or admin
   designation. An ordinary `apps-rollout` without `media_profile` copies the
   serving avatar rows only while they still equal an exact re-projection
   under the current checks: same selector (an `admins` selector needs a
   still-valid designation), live limit, text setting, model, origin and
   deletion off, with the configured `AI4IA_WEB_CUSTOM_DOMAIN`. Otherwise it
   refuses `avatar-carry-unverified`. Its receipt has no `media` object.
   Retiring while a profile serves needs the same validation, otherwise
   `keep-avatar-rollback`. Retirement commits the profile: no avatar-off
   revision remains, so turning avatars off afterwards needs a separately
   reviewed change. The approval and idle evidence in step 2 still apply.
   A new avatar profile still starts from an avatar-off serving revision.
   After separately approved retirement of a rolled-back profile, a new
   release copies the ordinary serving template, not the inactive profile.
   Leave records, private previews and gateway resources untouched.

### Signed web release

`scripts/web_release.py` targets only the production web Container App in
`hosted_gateway_release.py`. Use `deploy.yml` on `main`, a **new manual
dispatch** for each operation, `image_source_sha` equal to the full current
main SHA, `provision=false`, `AI4IA_API_NETWORK_PHASE=private`, and the default
`private_step` (no recovery packet runs). `AI4IA_WEB_RELEASE_ENABLED=true`
is a separate, default-off repository gate for all four web operations.
`AI4IA_DEPLOYMENT_ENABLED` can remain `false`. Use the existing production
OIDC identity, subscription, environment and `AI4IA_WEB_CUSTOM_DOMAIN`;
no new identity, provider route, infrastructure provisioning or secret read.

Every web inventory follows the fixed app's ARM revision list to a terminal
page, including inactive history. Allow at most 16 pages and **fewer than
256 rows** received, counting duplicates. The API remains below 128 rows.
Preview and rollout also require room for the new revision on readback:
255 distinct web revisions block a new rollout even though rollback and
retirement can still inspect them. Deactivation is not deletion. Stop for
operator review on exhaustion; never truncate the inventory.

**First use and permission inspection.** The web app and revision list/detail
GETs require `Microsoft.App/containerApps/read` and
`Microsoft.App/containerApps/revisions/read`. Both template and ingress
traffic PATCHes use `Microsoft.App/containerApps/write`; only retirement
POSTs to the revision's `/deactivate` and needs
`Microsoft.App/containerApps/revisions/deactivate/action`. These are action
requirements at the web app scope, not instructions to grant a role. Preview
and rollout also use the existing ACR login and read access to both image
repositories and their OCI attestations. No listSecrets, exec, delete,
managed-environment write or gateway operation is requested.

Before enabling the lane, use the existing hosted inspection on `main`:
`hosted-gateway-permissions-read.yml`, `admit=true`, `reviewed_sha` equal to
that commit, `read_kind=web-permissions`, temporary
`AI4IA_GATEWAY_PERMISSIONS_READ_ENABLED=true`. The existing
`python scripts/dispatch_gated_workflow.py --workflow hosted-gateway-permissions-read.yml --reviewed-sha <sha> --read-kind web-permissions`
wrapper opens and clears that gate for one dispatch; it changes GitHub state,
not Azure. The Azure read is one `Microsoft.Authorization/permissions/read`
at the fixed web resource. Require `phase=complete` and review `actions`
minus each grant's `notActions`, including wildcard grants, for all four
actions above. A denial, missing coverage or continuation is not proof of
access. Conditions, deny assignments, linked-resource checks and policy may
still block a write. `web-state` is a separate read for pinned traffic, not
proof of revision health or permission.

1. Confirm one unlabeled named C2 or web revision at 100% in Multiple mode.
   Require no other active revisions before rollout. For a prior accepted
   release, retire its rollback only after the owner accepts losing it.
   Enable `AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED=true`, dispatch
   `operation=private-pair` with the common SHA and `provision=false`. Retain
   the successful `production-image-evidence-*` artifact and its exact
   `private-api-web-images.json`. For a coordinated release, first deliver
   the backward-compatible API through its own `private-image` and apps lane
   at the same SHA. Do not convert the pair to an API receipt.
2. Enable the web gate. Dispatch `operation=web-preview` with the whole
   receipt JSON as `pair_image_receipt`. Review the plan, serving revision
   and image. Preview and rollout independently verify the original
   producer run/attempt, exact main commit, both registry digests, signed
   SLSA and signed SPDX against both original inventory fingerprints.
   Only web can be promoted and only within its current ACR repository.
   No ancestor reuse. A changed main SHA requires a fresh producer and preview.
3. For an ordinary release, dispatch `operation=web-rollout` with the same
   inputs. One template-only PATCH copies the **serving** template with only the image and deterministic
   `web-<seven SHA characters>-<release run ID>` suffix changed (so the
   preview's run suffix differs). The only exception is the separately
   [preview-bound avatar relay](#signed-avatar-profiles). Provider read-only ephemeral storage is
   omitted on send and checked on readback. The old 100% pin keeps the new
   revision at zero. Require active, Healthy, Provisioned, running replicas,
   latest-ready, unchanged configuration and template fields, and an anonymous
   HTTPS 200 at the revision root. Only then send one traffic-only PATCH to
   100%, verify both revisions and the protected configuration, and require
   an anonymous 200 on the bound custom domain. Keep `previousRevision`
   active as the only rollback. A 200 does not prove signed-in behavior.
4. To swap back, dispatch `operation=web-rollback` with the current main
   SHA, `provision=false`, **no receipt**, and `web_rollback_revision` set to
   `previousRevision` from the reviewed rollout. Only that sole alternative,
   healthy and returning 200, may receive traffic. The swapped-out revision
   stays active; rolling forward requires a new explicit target. No rebuild
   or template edit. Confirm public status and operator acceptance again.
5. After acceptance, `operation=web-retire` (current SHA, `provision=false`,
   no receipt or rollback input) deactivates only other active revisions
   matching the historical C2 or new web suffix patterns. Verify each
   deactivation and the still-healthy serving revision. This ends instant
   rollback; revert on main and produce a fresh pair for a later rollback.
   Restore the temporary gates when finished.

The shared production lock, fresh identical raw app and active-revision
observations, ETag when available, exact resource checks, existing-name
refusal and exclusive per-write `dispatch-*.json` receipts are not a distributed
ARM CAS. Retain the 30-day `web-release-*` artifact: only `execution.json`
records completion. **Do not replay an uncertain dispatch** or promote a
leftover candidate by treating it as a rollback. Inspect the dispatch records,
traffic and exact active revisions first; stop for operator disposition.
Failures never trigger an automatic traffic change or cleanup.

### One-shot video submit header observation

This is **not** generation, a retry or the earlier gateway state proof. Neither
a source merge nor an image signature authorizes execution. Before a separate
approval, identify the exact new signed API digest and producer receipt, an
isolated non-pilot workload using the reviewed apps identity and private
`images` store, the one marker write, and an owner-controlled gateway window.
The gateway owner must independently verify that the exact submit operation
can only observe headers in that window, with generation, job creation and
provider dispatch closed. Agree the cutoff, one invocation, closure and
metadata-only readback first. This does not authorize a new workload,
identity, role, traffic change, fallback retirement or pilot rollback.

Only in that approved workload, the standalone command is
`python -m ai4ia_api.video_jobs.observe_headers --confirm`. The strict
production apps binding must be packaged, with no video or media configuration
rows, including expired ones. The command claims a singleton private Blob
in its own `header-observation` namespace before requesting a gateway token.
It does not read or modify the earlier proof, qualification or paid markers.
It uses the signed submit transport once, with a fresh UUIDv7 key, no attribution
and exactly `{}` (two bytes). There is no model, prompt, job, status or content
request. Only HTTP 200, `application/json`, exactly `{"result":"observed"}`,
`Cache-Control: no-store` and a valid gateway request UUID can yield `observed`
and that UUID. Header categories stay at the gateway. Any other result, lost
output or timeout stops the operation; never reset the marker or repeat the
command. The gateway owner must confirm closure even on failure.

### One-shot video cleanup verification

This is **not** generation, a retry, the earlier gateway state proof or the
header observation above, and it can never satisfy or reuse any of them.
Neither a source merge nor an image signature authorizes execution. The command
exists only in a later signed API image delivered by the normal non-pilot,
image-only `private-image` receipt and apps lane, with any serving
`avatar-text-v1` `admins` profile (60-second live limit) carried unchanged. This
section changes no release, receipt, rollback, retirement, paid window or
ledger. It does not authorize retiring the retained fallback revision. If that
fallback is an active, healthy `gwon-` (or the pinned exception) revision when
such an image is rolled out, `apps-rollback` then sees two candidates and
refuses (`rollback-target-ambiguous`) unless one is named in
[`apps_rollback_revision`](#explicit-apps-rollback-target); settle that
separately before release.

Before a separate future approval, identify the exact signed API digest and
producer receipt, the isolated non-pilot workload with the reviewed apps
identity and private `images` store, the one marker write, and an
owner-controlled gateway window. In that window the gateway owner switches its
non-forwarding policy to its separate cleanup mode: generation, job creation
and provider dispatch are closed and nothing is forwarded. Its earlier header
observation and pilot modes cannot produce the reply this check accepts. Agree
the cutoff, one invocation, closure and metadata-only readback first.

Only in that approved workload, the standalone command is
`python -m ai4ia_api.video_jobs.verify_cleanup --confirm`, with no other
argument, selector, slot, mode, target, payload, header, marker, key, user or
window input. The strict production apps binding must be packaged, with no
video, media or manifest-override row in any letter case, even empty. The
command claims a create-only, single-attempt singleton private Blob in its own
`cleanup-verification` namespace before requesting a gateway token. It never
reads, resets or deletes it, or the earlier proof, qualification, paid or
header observation markers. It rechecks isolation after the token and sends
exactly `{}` (two bytes) once through the signed submit transport with a fresh
UUIDv7 key and no attribution. There is no model, prompt, job, status or
content request. Only HTTP 200, `application/json`, `Cache-Control: no-store`,
exactly `{"result":"verified"}` and one valid gateway request UUID yield
`verified` and that UUID. The body is read only after the status, headers and
framing qualify: no length or transfer coding, one exact `Content-Length: 21`
alone, or one `chunked` coding (any case) alone. A redirect, any other length
or transfer-coding combination, an encoded, repeated or ambiguous header,
`x-gw-error`, the observation's `{"result":"observed"}` or any other reply is
`not_verified`, refused without reading the body where the headers decide it.
Every failure, lost output or timeout still consumes the slot: never reset the
marker or repeat the command. The gateway owner must confirm closure even on
failure. A `verified` result reports only the gateway's cleanup state; it is not
generation, qualification or paid-pilot evidence.

### Signed video qualification

This is a **separate opt-in** to the signed apps API rollout, not an
infrastructure deployment. A nonempty package refuses the provider-free
command; retain the earlier empty-grant evidence without repeating it.
Do not dispatch until the gateway owner confirms that evidence, issues the
five exact routes and trusted delivery contract, and approves the exact IDs in
`apps_video_models.json`, in the order of `apps_video_prices.json`. The
candidate v1 document uses two-space indentation, UTF-8/LF and a final newline.
The release refuses anything except the 275-byte `VIDEO_CANDIDATE_SHA256`
fingerprint in the script. The package grants no operator access by itself. Never
derive issuance from prices, enable the retired video switch, change Defender,
or use a client-supplied URL. The controls neither create gateway quota nor
approve a provider call. See the [full activation and playback contract](../configuration-reference.md).

1. Keep ordinary deployment disabled, the private phase and apps lane on.
   Verify one existing subject from `AI4IA_ADMIN_SUBJECTS` in the configured
   tenant and its current app admin authorization. Separately approve one
   **existing** exact Entra role or group claim, or the release-bound
   `subject` selector below for that exact admin. An admin login alone
   grants no pilot access. Do not create a directory role for this path.
   A missing selected claim, incomplete claim evidence, a required extra
   admin secret, incompatible policy, disabled metering/entitlements or
   inaccessible private `images` storage block the browser pilot. Do not change any of them as part of
   release. Verify the prior revision is safe to retain for rollback. A
   second active revision requires separate idle evidence and retirement
   approval, never automatic retirement.
2. On the final exact main SHA, produce `private-image` and `private-pair`
   separately with `image_source_sha` and `provision=false`. Preserve both
   original receipts. Confirm API and web support the same pilot. For the web
   follow [Signed web release](#signed-web-release). Use only the temporary
   producer and web gates for their respective operations. Before opening
   either require it absent and no competing run, bind the manual run by ID
   and SHA, and in `finally` clear only the gate this operation created and
   verify absence, including after a timeout. Uncertain dispatch is not a
   retry or cancellation. Do not enable ordinary deployment.
3. An operator separately approves a single JSON object via the masked
   production `AI4IA_APPS_MEDIA_APPROVAL` setting. This is private approval
   metadata, **not** an auth credential; no token, real identity or selector
   belongs in a workflow input, source, receipt or log. Its exact keys are:
   `profile` = `video-qualification-v1`; `receiptSha256` = the release script's
   `digest` of the original private API receipt; `grantSha256` = SHA-256 of
   the grant file bytes; `pilotSha256` = SHA-256 of UTF-8
   `ai4ia.video-pilot/v1\n<tenant>\n<subject>` (actual newlines, canonical
   lowercase GUIDs); `authorizationId` = a unique canonical lowercase UUIDv4
   issued by the operator for this specific authorization, never an identity,
   workflow run, receipt, image or automatically generated deployment value;
   `claim` = `roles`, `groups` or `subject`; `value` = the
   exact role value, group GUID or subject digest below; `startsAt` and `expiresAt` = UTC
   `YYYY-MM-DDTHH:MM:SSZ` or `YYYY-MM-DDTHH:MM:SS.sssZ`. Match the gateway's
   absolute cutoff without rounding or extension. Use lowercase hex digests.
   The start may be at most
   30 minutes ahead; the fixed deadline is exclusive, at most 30 minutes after
   start, within the price window. Leave time for signed rollout. The API
   receives only the matching pilot pair, exact model IDs, paid mode,
   release digest and qualification window. It retains the original group
   policy. Keep the existing private container and workload identity. The
   v2 window contains only the authorization digest, not the UUID. Record
   the ID privately with the approval, never rotate it to recover an attempt.
   The marker, gates and paid slots use that digest across deployments;
   changing a receipt cannot restore a spent allowance. Old approval shapes
   refuse. Only a genuinely new, separately approved scope gets a new ID.

   For `subject` only, compute the release locally with the release script's
   `digest` on the eight approval fields **excluding `value`** (including
   `claim: "subject"`, `authorizationId`, receipt, grant, pilot and both exact times). Set
   the required `value` to the lowercase SHA-256 of UTF-8
   `ai4ia.video-subject/v1\n<release>\n<tenant>\n<subject>` using actual
   newlines, no trailing newline, and the same lowercase tenant and object
   GUIDs. Neither the raw object ID nor `pilotSha256` is this proof. Use
   trusted private records, not a pasted access token. The API rechecks the
   selector at startup and against the verified user at dispatch. Role and
   group approvals hash all nine fields. No selector falls back to another.
4. Follow the [apps release lane](#steady-apps-gateway-release-lane) using
   `operation=apps-preview`, `media_profile=video-qualification-v1`, the
   original `api_image_receipt`, exact `image_source_sha`, `provision=false`,
   default `private_step` and no other inputs. Review the current revision,
   release, models, five added names and times. For `operation=apps-rollout`
   repeat those inputs plus the exact `media.previewBinding` in
   `preview_binding` within 30 minutes, read from the retained release
   artifact's `execution.json` because the job log prints it redacted. As for
   avatar profiles, the release reads it only from the dispatch event file.
   Drift refuses; the run-specific
   suffix is the only unbound candidate field. The head is rechecked before
   traffic. Remove the temporary approval after use. No stage/proof, gateway
   mutation, app grant edit or automatic model invocation occurs. Roll out
   the web using its own `web-preview` and `web-rollout`, not the API receipt.
5. Only the operator uses **Video** in the signed-in app. Start via
   `POST /api/video-jobs/qualification/start` (no generation), then use
   `POST /api/video-jobs/qualify` and the private player with
   `POST /api/video-jobs/{handle}/accept-playback` for each model.
   No console, provider-direct call or diagnostic rerun is involved. Each generation needs fresh
   consent. Confirm private playback and matching accounting before advancing.
   A failed or uncertain operation stops; never reset the marker, gate or
   paid ledger. Expiry denies further pilot use without a cleanup job.
   Keep the previous API revision until rollback; neither retirement of
   that fallback nor copying an active window into another build is allowed.
   For regression restore web first if needed, then use `apps-rollback`
   with **no** profile, approval inputs or receipt. This switches traffic
   back without deleting anything. Roll-forward into the pilot is refused.
   After separately approved retirement, the next rollout may copy the
   serving baseline only if the inactive desired pilot matches it except
   for its signed image, suffix and five profile rows.

The window may run over one serving avatar profile: the committed
`avatar-text-v1` with the `admins` selector over `AI4IA_ADMIN_SUBJECTS`
(`use` and `create`), `liveMaxSeconds` 60 and deletion off. The same approval,
binding, single identified operator and five rows apply. In this pairing,
require exactly `fal-minimax-h3-max-turbo` in the preview's `media.models`.
The approved policy and paid list narrow to Turbo, not the full issued package.
After one verified playback, the offer disappears and no second gate opens.
Do not continue to Max. Use `apps-rollback` to restore the prior API.
The serving env must need no legacy cleanup and still equal its
exact re-projection under current checks and `AI4IA_WEB_CUSTOM_DOMAIN`
(Speech only, `gpt-realtime`, approved origin form, matching store). Any other
profile, drift, a missing `AI4IA_APPS_SPEECH_AVATAR_ONLY` beside avatar rows or
a media/manifest override row refuses. Every video window, with or without the
marker, also refuses any `AI4IA_APPS_AVATAR_*`, `AI4IA_APPS_SPEECH_*` or
`AI4IA_SPEECH_APPS_*` setting other than the defined avatar rows, even when
empty. The avatar rows are copied unchanged,
never issued or edited, and `apps-rollback` returns to that avatar-only
revision. The pilot revision fails the standalone header observation's
isolation check, so never use it as that workload.

### Signed member video profile

`media_profile=video-member-v1` opens **Video** to ordinary signed-in members
of the home tenant (see [member access](../configuration-reference.md)).
Members send only their own prompt; each of the five profiles keeps its fixed
default settings, with no option, duration or control. It is
a separate opt-in to the signed apps API rollout. It needs no approval document:
admission refuses a nonempty `MEDIA_APPROVAL`, and the workflow never reads the
approval secret for it. The reviewed source, the gateway's standing app grant
and its rate limits are the controls. Activate only after the gateway owner
confirms its member path is ready; a preview alone changes nothing.

1. Keep ordinary deployment disabled, the private phase and apps lane on. The
   serving API must be the only active revision, video-isolated (no
   `AI4IA_APPS_VIDEO_*`, `AI4IA_APPS_MEDIA_*` or manifest override row), need no
   legacy cleanup, and use a group policy with no `models`, `videoModels` or
   `zones` domain. A serving avatar profile must still re-project exactly under
   `AI4IA_WEB_CUSTOM_DOMAIN`. The packaged grant must be the 275-byte
   `VIDEO_CANDIDATE_SHA256` file and the packaged prices current; after
   `validUntil` the projection refuses until reviewed prices replace them. A
   serving member revision whose prices lapse holds every profile (409
   `profile_held`) and sends nothing until a release carries the new window.
2. On the exact main SHA, produce `private-image` with `image_source_sha` and
   `provision=false` and keep its original receipt. No web release is needed:
   the serving web already reads the capability.
3. Dispatch `operation=apps-preview`, `media_profile=video-member-v1`, the
   original `api_image_receipt`, exact `image_source_sha`, `provision=false`,
   default `private_step` and no other inputs. Review `media.models` (the five
   priced IDs), `media.addedEnv` (exactly the four member rows),
   `media.pricesValidUntil` and an empty `removedEnv`.
4. When the gateway says to activate, repeat with `operation=apps-rollout` and
   the exact `media.previewBinding` from the retained `execution.json` within
   30 minutes; otherwise preview again. The candidate starts at 0% and moves to
   100% only after its health checks. The prior revision stays active.
5. To turn it off, use `apps-rollback` with no profile or receipt; it may keep
   identical member rows or remove them, never enable or change them. Do not
   run `apps-retire` until the profile is confirmed final: retirement removes
   the member-off rollback. Ordinary rollouts and retirement carry the rows only
   while they still equal an exact re-projection, including current prices, so
   after the prices expire refresh them in source or roll back first. After a
   rollback and approved retirement, the next ordinary rollout may restore the
   member-off baseline.

### Steady apps gateway release lane

**As built:** the unlabeled ON revision `gwon-a0034ff-47739120631` (main
`a0034ff`, producer run `47739120631`) serves 100% in Multiple mode. The C3 and
`apps-off` revisions are deactivated and the hosted SimpleL7Proxy and its APIM
`openai` API are removed from source. **Flag-off
(`AI4IA_APPS_GATEWAY_ENABLED=false`) is not a rollback:** the API refuses
startup with the switch off and no legacy model gateway URL configured.

`scripts/apps_gateway_release.py` uses the existing `deploy.yml` production
identity and serialization, but never runs root provisioning, azd packaging,
model calls or the private recovery packets. It is independently default-off
under `AI4IA_APPS_GATEWAY_STAGE_ENABLED`, accepts manual-main operations only,
and every action requires the repository variable
`AI4IA_APPS_GATEWAY_ENABLED=true`. Every action first requires traffic to be
exactly one unlabeled row at weight 100 naming a `gwon-` revision, and admits
only the exact production gateway peering (read-only).

1. Build/sign the current main API through `operation=private-image`,
   `provision=false`, exact `image_source_sha`, with its existing
   `AI4IA_API_IMAGE_PRODUCER_ENABLED` gate. In Multiple mode the producer
   requires one named 100% traffic row, not a single active revision. A
   retained rollback can stay active during production; a labeled staged
   proof cannot. Retain the producer's API-image receipt.
   The deleted legacy `ca-api-<env>` app is admitted as absent only in the
   `private` phase after a completed cutover (no staged candidate, web on the
   private origin); the Cosmos endpoint then comes from the serving private
   revision. Absence in any earlier phase still refuses.
2. `operation=apps-preview` with the receipt in `api_image_receipt` verifies the
   signatures through the unchanged private-image consumer and emits only a
   content-free plan (dry run of rollout).
3. `operation=apps-rollout` with the same receipt requires the serving revision
   active, Healthy and Provisioned and the desired template equal to it. One
   template-only PATCH copies the serving template with the receipt image, a
   deterministic `gwon-<source>-<run>` suffix (54-character app/revision name
   cap), the flag row exactly `true`, read-only ephemeral storage omitted, and
   every row in the script's explicit `LEGACY_ENV` set removed. A remaining
   env `secretRef` to a retired gateway secret refuses; `configuration.secrets`
   is never touched (unreferenced secrets drop at the next Bicep reconcile).
   Multiple-mode pinned traffic gives the new revision 0%. After readiness and
   health readback and a protected-state recheck, one traffic PATCH moves 100%
   (unlabeled) to it. The previous revision stays active as the instant
   rollback target.
4. `operation=apps-rollback` (no receipt) with an empty `apps_rollback_revision`
   requires exactly one other active, Healthy, Provisioned `gwon-` revision,
   otherwise it refuses `rollback-target-ambiguous` or
   `rollback-target-unavailable`. It moves 100% to that revision and confirms
   both stay active. Re-running it rolls forward for ordinary releases, never
   into a video qualification window or an
   [avatar profile](#signed-avatar-profiles). When several revisions are
   eligible, name one: see [explicit apps rollback target](#explicit-apps-rollback-target).
5. `operation=apps-retire` (no receipt) requires a healthy serving revision and
   deactivates every other active gw/gwon/c2/c3 revision of this app, with a
   readback for each; it never touches the serving revision.

**One-revision exception (temporary).** The script names one out-of-band
revision, `ca-api-private-slurmfactory--gwon-a8b1802-adm2` (created on
2026-12-18 with `az containerapp update`; it adds a second admin subject to the
`gwon-a8b1802-50213030753` template). Only that exact name is accepted, and only
as the single 100% serving revision of `apps-rollout`, `apps-rollback` and
`apps-retire`, or as the `apps-rollback` candidate. Each use first rereads the
live revision and refuses unless it is active, Healthy and Provisioned
(`exception-revision-not-healthy`) and running (`exception-revision-not-running`);
its `id` is exactly the app's `/revisions/<name>` resource ID and its own
template `revisionSuffix` is null or absent, as ARM serializes it
(`exception-revision-identity`); its image is the serving lane's
`api-slurmfactory` repository at the pinned digest `sha256:4811b366…`
(`exception-revision-image`); the SHA-256 of its exact `AI4IA_ADMIN_SUBJECTS`
value matches the pinned hash, so the subjects are not written into source
(`exception-revision-admins`); and it either equals the desired template or is
the template that desired was rolled out from with only image and suffix
changed (`exception-revision-template-drift`). It is never created,
staged from (`stage-from-exception-revision`), paired with a proof label or
deactivated: `apps-retire` excludes it while it serves and refuses
`retire-target-out-of-scope` once it does not. Lookalike names stay refused.
Deactivate it by hand after a newer rollout is accepted, then remove the
exception constants and their tests.

**Rollback.** While the prior `gwon-` revision is active, use `apps-rollback`,
naming it in `apps_rollback_revision` when other revisions are also active.
After `apps-retire`, revert the change on main, produce a new private image and
run `apps-rollout`. A prior digest cannot be reused once API inputs change: the
private-image consumer refuses it through `unchanged_api_image_inputs`.

The current raw ACA API does not return an ETag. Fresh identical raw snapshots,
exact resource/operation scope, a deterministic unique revision and an exclusive
dispatch receipt therefore bind the single writes, without pretending to offer
a distributed ARM CAS. Any error after dispatch is uncertain and never
replayed. The 30-day artifact retains only revision/image/source, removed env
names, payload hash, traffic, status and health metadata; raw templates and
credentials stay in process memory. Offline controls exercise every action and
its paired refusals in `scripts/tests/test_apps_gateway_release.py`.

#### Explicit apps rollback target

Use this only when more than one other `gwon-` revision is active, for example
after an ordinary rollout over a retained member-video-off fallback. It changes
traffic only. It creates, edits and deactivates no revision and changes no
gate, permission or media profile. It cannot make a new revision eligible.

1. From the reviewed rollout receipt and a read-only revision listing, take the
   exact full name `ca-api-private-slurmfactory--gwon-<sha7>-<run>`. Only that
   steady form is admitted. A bare suffix, changed case, surrounding spaces,
   `gw-`, `c2`/`c3`, another app or the pinned exception revision refuse
   `rollback-revision`. The other `apps-*` operations refuse a non-empty value
   (`rollback-revision-not-applicable`), and media-profile web runs and
   `media-blob` count it as an extra release input; every other operation
   ignores it, so always pair it with `operation=apps-rollback`.
2. Dispatch `operation=apps-rollback` from current main with `provision=false`,
   no receipt, no media profile and `apps_rollback_revision` set to that name.
   An empty value keeps the single-candidate rule above, including
   `rollback-target-ambiguous`.
3. The choice is made only from the default's candidates. No proof may be
   pending (`staged-proof-pending`). The named revision must not be serving
   (`rollback-target-is-serving`) and must be active, Healthy and Provisioned
   (`rollback-target-unavailable`). Its traffic weight must be zero
   (`rollback-target-receiving-traffic`). The unchanged rules that never enable
   a video qualification window, avatar profile or member video still apply.
   Both anonymous revision health checks must then return `ok`.
4. Immediately before the single traffic PATCH the script rereads the target
   and the whole revision inventory. A target that is no longer active,
   Healthy and Provisioned refuses `rollback-target-unavailable`. A changed
   target weight or template, or any added, removed or changed active
   revision, refuses `rollback-inventory-changed`. It then confirms the
   unchanged app snapshot as every rollback does.
5. After the traffic readback it requires the same active revisions with
   unchanged templates (`rollback-active-set-changed`) and the swapped-out
   revision still active. The receipt adds `explicitRevision`, `candidates`,
   `activeBefore`, `activeAfter` and `health`.

Rolling forward again is another explicit dispatch naming the revision to
serve. A member-video-off revision can never roll forward into a member-on one
(`rollback-cannot-enable-member-video`). `apps-retire` is unchanged and still
deactivates every other active revision. Any error after dispatch is
uncertain: inspect the receipt, live traffic and active revisions, and never
replay.

#### Staged proof: apps-stage, apps-promote, apps-discard

These three operations hold a new revision at 0% traffic so its owner can make
one authenticated proof call, then explicitly keep or drop it. They use the same
gate, admission, producer receipt, protected-state and no-replay checks as
`apps-rollout`. Nothing promotes implicitly.

1. `operation=apps-stage` takes `api_image_receipt` and `proof_owner_oid`, the
   owner's Entra object ID (a lowercase GUID). Run `apps-retire` first: stage
   refuses `stage-requires-retired-lane` unless the serving revision is the
   only active revision. It also refuses `background-worker-enabled` if the
   serving template enables `AI4IA_DURABLE_WORKFLOWS_ENABLED`,
   `AI4IA_WORKFLOW_APPROVALS_ENABLED` or `AI4IA_WORKFLOW_SCHEDULING_ENABLED`.
   A 0% revision still runs replicas, so its lifespan workers would consume
   shared work.
   - One template-only PATCH creates `gwon-<source>-<run>`. The template is the
     rollout template plus `AI4IA_PROOF_OWNER_OID`, which only this revision
     receives.
   - After the revision is ready and healthy, one traffic-only PATCH keeps the
     serving row at 100% and adds a weight-0 row labeled `proof` for the new
     revision. Existing revisions are not changed.
   - The receipt records the revision, image, source commit, label, label FQDN,
     payload hash, `trafficBefore`/`trafficAfter`, and the stage-time
     `baseline` (serving traffic plus every other active revision and its image
     digest) with its `baselineSha256`.
2. While a proof is staged, `apps-rollout`, `apps-rollback`, `apps-retire` and
   another `apps-stage` refuse with `staged-proof-pending`. A labeled 0% row is
   never steady state or a rollback target.
3. `operation=apps-promote` takes `staged_revision`, `staged_image` and
   `staged_baseline`, copied from the stage receipt. It refuses unless:
   - the named revision is the single `proof`-labeled 0% row;
   - it is active, Healthy and Provisioned;
   - its image equals `staged_image`;
   - the live baseline still hashes to `staged_baseline`.

   One traffic PATCH then moves 100%, unlabeled, to the proof revision, which
   removes the label. The stage-time serving revision stays active, so
   `apps-rollback` returns to exactly that revision.
4. `operation=apps-discard` takes the same three inputs, including
   `staged_image`. It requires the exact pinned revision to appear once in the
   revision inventory and direct read, with the same image and proof-owner
   identity. It removes only the single traffic row whose revision, `proof`
   label and zero weight all match the stage receipt.

   If removing that row yields the stage-time `staged_baseline`, discard removes
   the label, re-reads the app state, confirms that traffic, the protected
   state and the template are unchanged and the proof revision has no weight,
   then deactivates only the pinned proof revision and verifies full
   restoration (`baselineDrift: false`, `baselineRestored: true`).
   Otherwise it does not overwrite intervening traffic or revision state:
   it patches only the traffic map with that exact proof row removed, preserves
   every other current row, then performs the same app-state re-read and
   confirmation before deactivating only the pinned proof revision (the
   deactivate request carries no `If-Match`). That re-read is a check before
   deactivation, not an atomic guard: a traffic or revision change between the
   re-read and the deactivate POST is not prevented. Afterwards discard re-reads
   the proof revision (failing with `discard-deactivation-unconfirmed` unless it
   is inactive with the pinned image) and then the app and revision inventory
   (failing with `discard-unrelated-state-changed` if anything else moved),
   rather than claiming success. A refusal before dispatch writes no dispatch
   receipt. Just before its traffic PATCH, discard records an intent receipt
   (`dispatched: true`, `baselineRestored: false`). A refusal or uncertain
   result after that point leaves this intent receipt in place, and it is not
   a success receipt. The failure signal is the refusal itself: a successful
   drift cleanup also records `baselineRestored: false`. The operator then
   inspects that receipt and the live state and does not blindly retry. It refuses if the proof row is missing,
   duplicated, retargeted or nonzero-weight, the image/identity is ambiguous,
   or the revision serves positive traffic. The receipt retains
   `baselineSha256`, records the current `observedBaselineSha256`, and reports
   `baselineDrift: true`, `baselineRestored: false`; this is proof-only cleanup,
   not a rollback. The current traffic/revisions remain the owner's disposition
   target.

   After either discard path, the app's desired template is still the discarded
   proof's. A later `apps-stage` tolerates this; a plain `apps-rollout` refuses
   `desired-template-drift`, as for any other template drift.

Staged inputs are refused (`staged-input-not-applicable`) for any other
operation.

**Owner-only access.** The API's `RevisionHostGuard`
(`app/api/src/ai4ia_api/proof_host.py`) applies to revision and label hosts
(`<app>--<suffix>.<domain>` and `<app>---<label>.<domain>`):

- These hosts allow only the health GETs, `POST /api/sessions` and
  `POST /api/chat`. Every other route returns 404
  (`revision_host_route_disabled`), and WebSockets close with code 1008.
- `get_current_user` admits only the configured `AI4IA_PROOF_OWNER_OID` there.
  A revision without that variable admits nobody on those hosts.
- The main app FQDN and custom domain are unchanged.

**Reachability under `AI4IA_API_NETWORK_PHASE=private`.** The private phase
makes Cosmos and model egress private, not API ingress:

- The environment has `internal: false` and public network access enabled
  (`infra/modules/api-private-network.bicep`).
- The API ingress is external (`infra/modules/api.bicep`).
- The label FQDN `ca-api-private-slurmfactory---proof.<environment default
  domain>` is therefore publicly resolvable over HTTPS. The stage receipt
  records it as `labelFqdn`.

The owner's browser cannot use it:

- The web proxy (`app/web/src/app/api/[...path]/route.ts`) forwards only to the
  fixed `API_BASE_URL`, so targeting the label from the web app would need a new
  web revision.
- The API sends no CORS headers, so the browser cannot call the label directly.

The owner therefore calls the label directly, for example with `curl`, using a
delegated Entra access token for the API audience (`AI4IA_ENTRA_AUDIENCE`). The
token must come from a client the API already accepts. This change adds no
client registration, preauthorization or web route. If no such client can issue
the owner a token, that registration is the minimal remaining requirement, and
it needs separate approval.

#### MAI first proof (historical)

MAI-Thinking-1 (Preview) retired 2027-03-02 with no successor, and AI4IA
dropped MAI chat entirely after the gateway withdrew `mai/chat/completions`;
the model, its catalog rows and `mai/chat/completions` are no longer part of
AI4IA's app catalog. This worked example is retained only as the historical
record of the first staged proof (#765/#766/#767); it is not a repeatable
procedure and must not be used as a template for a model that is still issued.

1. Merge the reviewed PRs in order: #766, then #765. Merge #767 only if wanted;
   its flag stays off.
2. Produce and sign an image with `operation=private-image`, `provision=false`
   and the exact `image_source_sha`, then retain its API-image receipt. Run
   `apps-retire` if a previous revision is still active.
3. Dispatch `operation=apps-stage` with that receipt and `proof_owner_oid`.
   Retain the stage receipt artifact.
4. As the owner, against `https://<labelFqdn>`:
   1. Create a session with `POST /api/sessions`.
   2. Send exactly one `POST /api/chat`:

      ```json
      {"sessionId": "<id>", "content": "<short text prompt>",
       "model": "MAI-Thinking-1", "stream": true,
       "allowTools": false, "allowAutomaticMemory": false,
       "params": {"max_tokens": 256}}
      ```

   The request is text only, streams from the client, calls no tools and denies
   automatic memory. Do not retry.
5. Record metadata only: the revision, image digest, `x-gw-request-id` and
   correlation ID, native usage token counts, latency and HTTP status. Do not
   record the prompt or reply content.
6. On the gateway side, confirm exactly one `POST /mai/chat/completions` with
   model `mai-thinking-1` and `stream: false`, with `MissingCostAccounting`
   (unpriced) status.
7. Then either:
   - **Keep it:** dispatch `operation=apps-promote` with `staged_revision`,
     `staged_image` and `staged_baseline` from the stage receipt. To roll back,
     run `apps-rollback`, which returns 100% to the stage-time revision.
   - **Drop it:** dispatch `operation=apps-discard` with the same three inputs.
     With no drift, the stage-time state is restored. With drift, only the exact
     proof row/revision is removed and the receipt flags that the baseline was
     not restored; disposition of intervening traffic remains a separate
     operator decision.

   Run `apps-retire` only after the promoted revision is accepted.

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

### Strict gateway-only thin consumer

`AI4IA_SHARED_GATEWAY_STRICT=true` requires
`AI4IA_SHARED_GATEWAY_ENABLED=true` and
`AI4IA_SHARED_GATEWAY_CONSUMER_MODE=thin`. It is default-off. False preserves
transitional thin behavior, including legacy routing for unselected models.
The standalone selector exposes only the manifest's issued chat, stateless
Responses and embedding models. The apps lane uses its own operation and
placement allowlists. Unselected models are absent, and saved physical/unissued
targets fail with a non-retryable error before token acquisition or network IO.

Strict mode is what makes **no model bypass** true; the apps gateway selects it.
It ignores retained `AI4IA_MODEL_GATEWAY_URL`, proxy
keys/auth settings and separate realtime/Voice Live/Claude gateway URLs/keys;
none can carry model traffic. The legacy model gateway URL/key are not required.
The standalone selector refuses startup if realtime (including GA staging),
Speech Voice Live, legacy Claude admission/federation/gateway mode, photo avatars,
document compute or inline document compute is enabled. Disable those flags explicitly first.
All provider-native operations (images/edits, TTS, transcription, OCR, Decision,
MAI and Claude) are unavailable on the standalone selector, even with an issued
chat target; video remains retired. The apps lane can serve nonstreaming Claude
Messages only for an explicitly granted model and placement under its
[qualification rules](../configuration-reference.md).
Tools, summarization, memory and document retrieval require issued compatible
models; features missing those models never redirect to legacy targets.

Azure OpenAI realtime, legacy Speech routes and Code Interpreter are **not served
(refused under apps-lane strict mode)**. Apps Speech requires the separately
issued REST and private APIM transports; the [signed avatar profiles](#signed-avatar-profiles)
do not revive the legacy routes. The app never
retries or falls back to a legacy proxy; deleting retained Azure resources still
needs separate approval.

### Release freeze sequence

This is an operator procedure, not an automated control. No freeze is active
because of this documentation or the producer code. Before declaring a freeze:

1. Record the exact `main` SHA, the current values of
   `AI4IA_DEPLOYMENT_ENABLED`, `AI4IA_API_IMAGE_PRODUCER_ENABLED`,
   `AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED`, `AI4IA_APPS_GATEWAY_STAGE_ENABLED`
   and `AI4IA_WEB_RELEASE_ENABLED`, and all queued/running `deploy` and
   `foundry-assets` workflow runs. Set all five variables to literal `false`;
   the private producers and steady release jobs are independent of general
   deployment.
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
keep exactly its reviewed prefix. A completed, unblocked private cutover may
retain only its owner-approved `ai4ia-production-gateway` peer from
`vnet-ai4ia-slurmfactory-api-private` to `vnet-pegw-eus2` in
`rg-planetexpress-gateway-eastus2`, in the same explicit subscription. The peer
must be Connected/FullyInSync with virtual-network access enabled, no forwarded
traffic, gateway transit or remote gateway use, and exact remote prefixes
`10.250.0.0/22` and `192.168.252.0/24`. Unknown, extra, unqualified or changed
peers refuse every operation, including registry-only production.
This is read-only admission of gateway-owned connectivity, not permission to
repair or declare it. It bounds reads to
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

**Not served (refused under apps-lane strict mode).** Voice Live (both
providers) has no apps-gateway route, and its APIM WebSocket APIs and base
URL/key wiring are removed from source. `select_apps_gateway` forces the relay
off, so there is no enablement procedure or canary to run. Retained Azure
objects are not evidence of enablement; see
[`feature-enablement.md`](./feature-enablement.md#speech-voice-live-second-voice-provider).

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
