# Runbook: Teardown & Rebuild

> **Destructive.** Validate a parallel environment and capture recovery evidence
> before deletion. Stop if a target group contains gateway-owned resources or
> its ownership cannot be verified. This procedure is not a release rollback.

## Context

Every command below takes the target explicitly — no script in this repo carries a
default subscription, resource group, or purge filter, because a baked-in target is
silently *wrong* after a move to a new subscription or tenant. Resolve the values for
the environment you are tearing down first:

```powershell
az login
azd env select <env>                        # the azd env for the target stack
$sub = azd env get-value AZURE_SUBSCRIPTION_ID
$rg  = azd env get-value AZURE_RESOURCE_GROUP
```

- Live stack RG: `rg-ai4ia-<env>` (from `AZURE_ENV_NAME`)
- **Protected (never delete):** `NetworkWatcherRG`, `Default-ActivityLogAlerts`,
  `DefaultResourceGroup-*`

## Targeted Lean Azure retained-resource cleanup (one-time, conditional)

ARM incremental deployments do not delete resources removed from Bicep or
hidden behind a newly disabled condition. After the Lean Azure migration is
merged and reprovisioned, an environment may still carry a retained Event Hubs
namespace and its direct RBAC, the retired `Microsoft.Monitor/accounts`
workspace, and the portal-created API Center `swagger-petstore` sample. An
authorized operator must remove whichever of those still exist. This is
intentionally not a deploy hook: changing a feature flag must never delete live
Azure.

> **Check first; act only if present.** Run the discovery step below before
> removing anything. An environment first provisioned after the Lean Azure
> migration will show empty results, meaning there is nothing to clean up.
> Only a **successful** inventory query can establish absence. Authentication,
> permission, network, or parsing failures are not evidence that a resource is gone.

Resolve and inspect the three exact IDs from the target environment's inventory
or Azure resource metadata. Do not infer the API Center sample's existence merely
by appending its name to the service id. The helper requires **all three targets**
and checks them before deleting anything; it is not a partial-cleanup tool.
If only some remain, have the owner review those exact resources separately
rather than inventing missing target ids.

```powershell
$eventHubsId = '<verified exact Event Hubs namespace resource id>'
$monitorWorkspaceId = '<verified exact Monitor workspace resource id>'
$sampleApiId = '<verified exact API Center swagger-petstore resource id>'
```

Preview the exact-resource migration; this mode makes no Azure CLI calls:

```powershell
./scripts/cleanup-lean-azure-retained.ps1 `
  -EventHubsNamespaceResourceId $eventHubsId `
  -MonitorWorkspaceResourceId $monitorWorkspaceId `
  -ApiCenterSampleApiResourceId $sampleApiId
```

After verifying every printed ID, execute explicitly:

```powershell
./scripts/cleanup-lean-azure-retained.ps1 `
  -EventHubsNamespaceResourceId $eventHubsId `
  -MonitorWorkspaceResourceId $monitorWorkspaceId `
  -ApiCenterSampleApiResourceId $sampleApiId `
  -Execute -AcknowledgeRetainedResourceDeletion
```

The script requires all targets to share one subscription/resource group,
verifies all three before deleting anything, removes only direct role assignments
at the exact Event Hubs namespace scope, then deletes those three resources.
Confirm absence with successful read-only inventory queries and refresh
`scripts/status-snapshot.ps1`. Use the normal release workflow if infrastructure
reconciliation is needed; a standalone provision can restore placeholder
application images.

## 0. Pre-flight (read-only)

Two captures, and they cover different things. `inventory.ps1` records the
**infrastructure** so `azd provision` can rebuild it.
`capture-data-recovery-state.ps1` records the **data facts that stop existing when
the resource group does** — the Cosmos restorable-instance id and restore window,
a blob manifest, and Key Vault secret names.

```powershell
./scripts/inventory.ps1 -Subscription $sub -ResourceGroup $rg
./scripts/capture-data-recovery-state.ps1 -Subscription $sub -ResourceGroup $rg
```

Archive both outside the target resource group so the rebuild is auditable and
reversible.

Read the capture summary rather than filing it. Two of its outputs decide whether
step 2 is safe:

- **`Blob: SIZE UNKNOWN`** means the probe could not read a container, not that
  the container is empty. Listing blobs needs data-plane rights (Storage Blob
  Data Reader); subscription Owner alone is not enough. Re-run with those rights
  before treating "no blobs" as true.
- **`secret names NOT captured`** means you will not know which users to tell that
  their MCP credentials were purged.

## 1. Validate IaC without pretending subscription-wide quota is duplicable

The full `infra/models.json` catalog cannot be stood up twice in the same
subscription when subscription-wide MAI quota is already consumed. A parallel
resource group does not create a new quota boundary. Choose one truthful path:

1. **Full-fidelity validation:** use a separate subscription with provider
   registration and sufficient quota for the complete catalog.
2. **Reduced-profile validation:** in the current subscription, use a reviewed
   temporary catalog/profile containing only models with independently available
   capacity. Record every omitted model/capability, run the same schema/policy/
   Bicep gates, and treat the result as infrastructure-path validation only.

Do not claim a reduced profile proves full model availability, and do not scale
down or delete the live catalog merely to manufacture parallel quota.

```powershell
# Full-fidelity example in a separate validation subscription:
az account set --subscription <separate-validation-subscription>
azd env new ai4ia-validate
azd env set AZURE_RESOURCE_GROUP rg-ai4ia-validate
azd provision
```

For the reduced path, create the reviewed catalog/profile on a branch, regenerate
its derived catalog, and retain the diff plus omitted-capability
list with the teardown evidence. Restore the canonical catalog before any real
environment deployment. In either path, fix IaC until the claims appropriate to
that profile are green.

## 2. Tear down the live stack

> **Stop.** This step is irreversible for data, not just for infrastructure. It
> deletes canonical Cosmos state and uploaded blobs, and **purges** the Key Vault
> holding per-user MCP credentials. Read [Rollback](#rollback) below and run the
> step 0 capture first.

```powershell
# Supply exact soft-deleted AI4IA Key Vault names approved for purge.
$vaultNames = @('<exact-key-vault-name>')

# Dry run first (lists resources, checks gateway ownership, deletes nothing):
./scripts/teardown.ps1 -Subscription $sub -ResourceGroups $rg -KeyVaultNames $vaultNames

# Execute:
./scripts/teardown.ps1 -Subscription $sub -ResourceGroups $rg -KeyVaultNames $vaultNames -Force -AcknowledgeDataLoss
```

`-Force` alone is refused (exit 2). `-Force` only ever acknowledged deleting the
**infrastructure**, which this repo can rebuild; `-AcknowledgeDataLoss`
acknowledges the part it cannot. Keeping them separate stops the irreversible
acknowledgement from riding along with the routine one.

Without `-Force`, teardown never deletes, even with `-Confirm:$false`.
`-WhatIf` still suppresses deletion and nested purges when `-Force` is present;
`-Force` suppresses confirmation prompts, not preview mode. Any protected group
in the target list rejects the whole operation before Azure access, including
every `DefaultResourceGroup-*` name.

This deletes the resource group and purges only the exact soft-deleted Key Vault
names supplied. The soft-delete list is **subscription-wide**, so wildcard and
empty selectors are rejected.

**Gateway-owned resources are never deleted or purged by AI4IA.** Before deleting
anything, teardown checks every existing target group against
`infra/resource-ownership.json` (`gatewayOwnedResources` resource groups and
names, `gatewayTypePrefixes`, and the types of gateway-owned declarations) and a
live read-only `az resource list` of the group. If any group holds a gateway-owned
resource, such as a `Microsoft.CognitiveServices/accounts` or
`Microsoft.ApiManagement/service` resource, the whole run is refused (exit 4),
the refused groups are printed with the matching resource names and types, and
nothing is deleted or purged. A failed or unparseable live listing refuses the
group too (fail closed). `rg-ai4ia-slurmfactory` currently holds the gateway-owned
`mf-aiforia` accounts, so teardown refuses it by design.

Purging soft-deleted Cognitive Services (Foundry) accounts is a gateway-owned
lifecycle operation: manual and coordinator-approved until a gateway procedure
exists. `teardown.ps1` and `purge-soft-deleted.ps1` refuse `-CognitiveAccountNames`
(exit 3) before any Azure call; request the purge from the gateway coordinator.

## 3. Rebuild as a greenfield environment

Deleting the resource group returns the environment to greenfield state. Rebuild
through [greenfield standup §6](./greenfield-standup.md#6-provision-in-two-phases)
and its data-plane/validation steps; do not substitute a local `azd up`. The
Gateway owns and sets Content Understanding defaults (receipt-backed manual REST
until a gateway module exists); AI4IA's GitHub release workflow only verifies
them with GET, and handles immutable images, post-deploy canary, and rollback
capture that a standalone provision cannot complete safely.

Then verify external DNS records for custom domains and run the runbook's smoke
tests. DNS records are managed outside this repo; the Azure-side binding is
covered in the
[greenfield standup guide](./greenfield-standup.md#62-bind-custom-domains-optional).

## Rollback
There is no in-place rollback after step 2. The inventory snapshot from step 0 plus
`infra/models.json` rebuild the **infrastructure** through the greenfield
workflow.

> **They do not rebuild your data.** Neither input contains a single session,
> message, memory, usage row, user agent/workflow, uploaded document or secret.
> Read this before step 2, not after it:
>
> - **Cosmos (sessions, messages, usage, memory, agents, workflows, document
>   manifests)** has continuous backup with point-in-time restore, and the
>   procedure is tested — see
>   [`deployment.md`](./deployment.md#5-data-recovery-posture).
>   Restore targets a **new account** and is addressed by the restorable-instance
>   id, not the account name, so the step 0 capture records that id, the location
>   and the window. After deletion those are no longer queryable.
> - **Blob (uploaded source documents, generated images/videos)** has no restore
>   path here. The step 0 capture lists what is there; export anything you need to
>   keep, outside the target resource group, before step 2.
> - **Key Vault (per-user BYO MCP credentials)** is soft-deleted, and step 2
>   **purges** it. Purged secrets are unrecoverable; users must re-enter them.
> - **Derived stores** (document chunks, the AI Search index, parsed artifacts)
>   are intentionally rebuildable and need no backup.
>
> Treat "rebuild the environment, keep the data" and "dispose of the environment"
> as two different operations. Only the second one is what this runbook does.
