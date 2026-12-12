<#
.SYNOPSIS
  Tear down named AI4IA resource groups (dry-run by default).

.DESCRIPTION
  Deletes the target resource group(s) and purges the approved soft-deleted AI4IA
  Key Vaults so the stack can be rebuilt from IaC. SAFE BY DEFAULT: lists what would
  be deleted unless -Force is supplied. Never touches NetworkWatcherRG,
  Default-ActivityLogAlerts, or DefaultResourceGroup-* (hard-coded protect list).

  GATEWAY-OWNED RESOURCES ARE NEVER DELETED. Before anything is deleted, every
  existing target group is checked against infra/resource-ownership.json
  (gatewayOwnedResources resource groups/names, gatewayTypePrefixes and the types of
  gateway-owned declarations) AND a live read-only `az resource list` of the group.
  If any target group holds a gateway-owned resource (for example a
  Microsoft.CognitiveServices account or Microsoft.ApiManagement service), the whole
  run is refused, the refused groups and matching resources are listed, and nothing
  is deleted or purged. A failed or unparseable live listing also refuses (fail
  closed). Soft-deleted Cognitive Services accounts are never purged here: that is
  a gateway-owned, coordinator-approved manual operation.

  -ResourceGroups and -KeyVaultNames are REQUIRED and have no defaults. A
  destructive script must never carry a built-in target: a default resource group
  is wrong the moment the stack moves to another subscription or tenant, and a
  broad purge filter is what turns "clean up my stack" into "purge every
  soft-deleted Key Vault in this subscription".

  -AcknowledgeDataLoss is REQUIRED alongside -Force. -Force only ever meant "yes,
  really delete the infrastructure", and infrastructure is the part this repo can
  rebuild. The data is not: uploaded documents and generated media have no restore
  path, and the Key Vault holding per-user MCP credentials is purged, not just
  deleted. Separating the two acknowledgements keeps the irreversible one from
  riding along with the routine one. Capture what you need first:

    ./scripts/capture-data-recovery-state.ps1 -Subscription <id> -ResourceGroup <rg>

.EXAMPLE
  ./scripts/teardown.ps1 -Subscription <id> -ResourceGroups rg-ai4ia-<env> -KeyVaultNames <vault-name>
  ./scripts/teardown.ps1 -Subscription <id> -ResourceGroups rg-ai4ia-<env> -KeyVaultNames <vault-name> -Force -AcknowledgeDataLoss
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = "High")]
param(
    [Parameter(Mandatory)] [ValidateNotNullOrEmpty()] [string] $Subscription,
    [Parameter(Mandatory)] [ValidateNotNullOrEmpty()] [string[]] $ResourceGroups,
    [Parameter(Mandatory)] [ValidateNotNullOrEmpty()]
    [ValidateScript({
        if ([string]::IsNullOrWhiteSpace($_) -or $_.IndexOfAny([char[]] '*?') -ge 0) {
            throw 'Purge names must be exact non-wildcard resource names.'
        }
        return $true
    })]
    [string[]] $KeyVaultNames,
    # Retained only to refuse old command lines with a clear message.
    [string[]] $CognitiveAccountNames,
    [switch] $Force,
    [switch] $AcknowledgeDataLoss
)

$ErrorActionPreference = "Stop"
# Force suppresses confirmation prompts, not WhatIf or the explicit data-loss gate.
if ($Force -and -not $PSBoundParameters.ContainsKey('Confirm')) {
    $ConfirmPreference = 'None'
}
. (Join-Path $PSScriptRoot 'azure-cli.ps1')
$Protected = @("NetworkWatcherRG", "Default-ActivityLogAlerts")

# Checked before anything is enumerated, so the refusal costs nothing and cannot
# be reached halfway through a delete loop.
if ($Force -and -not $AcknowledgeDataLoss) {
    Write-Host ""
    Write-Host "Refusing to run: -Force was supplied without -AcknowledgeDataLoss." -ForegroundColor Red
    Write-Host ""
    Write-Host "This deletes data that no IaC in this repo can rebuild:" -ForegroundColor Yellow
    Write-Host "  - Blob: uploaded documents and generated images/videos. No restore path." -ForegroundColor Yellow
    Write-Host "  - Key Vault: per-user MCP credentials. Purged, not soft-deleted. Unrecoverable." -ForegroundColor Yellow
    Write-Host "  - Cosmos: restorable only if you captured the restorable instance id and a" -ForegroundColor Yellow
    Write-Host "    timestamp BEFORE deletion. Restore targets a new account." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "Capture the recovery state first:" -ForegroundColor Cyan
    Write-Host "  ./scripts/capture-data-recovery-state.ps1 -Subscription $Subscription -ResourceGroup $($ResourceGroups[0])" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Then re-run this command with -AcknowledgeDataLoss added." -ForegroundColor Cyan
    exit 2
}

if ($PSBoundParameters.ContainsKey('CognitiveAccountNames')) {
    Write-Host "Refusing to run: purging soft-deleted Cognitive Services accounts is gateway-owned." -ForegroundColor Red
    Write-Host "The gateway owns the Foundry account lifecycle; request any purge from the gateway" -ForegroundColor Yellow
    Write-Host "coordinator as a manual, coordinator-approved operation. Re-run without -CognitiveAccountNames." -ForegroundColor Yellow
    exit 3
}

$protectedTargets = @($ResourceGroups | Where-Object {
    $Protected -contains $_ -or $_ -like 'DefaultResourceGroup-*'
})
if ($protectedTargets.Count -gt 0) {
    throw "Refusing teardown containing protected resource group(s): $($protectedTargets -join ', ')"
}

# Offline ownership policy, read before any Azure call. A missing or unreadable
# policy throws: without it the gateway guard cannot be evaluated.
$ownershipPath = [System.IO.Path]::Combine($PSScriptRoot, '..', 'infra', 'resource-ownership.json')
$ownership = Get-Content -LiteralPath $ownershipPath -Raw -Encoding utf8 | ConvertFrom-Json
$gatewayTypePrefixes = @($ownership.gatewayTypePrefixes | Where-Object { $_ })
$gatewayTypes = @($ownership.declarations | Where-Object { $_.owner -eq 'gateway' } | ForEach-Object { $_.type } | Sort-Object -Unique)
$gatewayResources = @($ownership.gatewayOwnedResources | Where-Object { $_ })
if ($gatewayTypePrefixes.Count -eq 0 -or $gatewayResources.Count -eq 0) {
    throw "Ownership policy $ownershipPath has no gateway-owned types/resources; refusing to evaluate teardown."
}

function Test-GatewayOwnedType {
    param([string] $Type)
    foreach ($prefix in $gatewayTypePrefixes) {
        if ($Type.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return [bool]($gatewayTypes | Where-Object { $_ -ieq $Type })
}

Assert-AzureSubscription -Subscription $Subscription
Write-Host "Subscription: $Subscription" -ForegroundColor Cyan

$deleteTargets = [System.Collections.Generic.List[string]]::new()
$refused = [ordered]@{}
foreach ($rg in $ResourceGroups) {
    $exists = Invoke-AzureCli -Arguments @('group', 'exists', '--name', $rg) | ConvertFrom-Json
    if (-not $exists) { Write-Host "  $rg : not found (skip)" -ForegroundColor DarkGray; continue }

    $reasons = [System.Collections.Generic.List[string]]::new()
    foreach ($declared in $gatewayResources) {
        if ($declared.resourceGroup -ieq $rg) {
            $reasons.Add("ownership policy: $($declared.name) ($($declared.type))")
        }
    }

    Write-Host "== Resources in $rg ==" -ForegroundColor Cyan
    $resources = $null
    try {
        $listing = Invoke-AzureCli -Arguments @(
            'resource', 'list', '--resource-group', $rg,
            '--query', '[].{name:name, type:type}', '--output', 'json'
        )
        $listingText = ($listing -join "`n").Trim()
        if (-not $listingText.StartsWith('[')) {
            throw "unexpected resource listing output"
        }
        # Windows PowerShell 5.1 emits a JSON array as one object; enumerate it so
        # each resource is checked on its own under both 5.1 and pwsh 7.
        $resources = @($listingText | ConvertFrom-Json | ForEach-Object { $_ })
    } catch {
        $reasons.Add("live resource listing failed (fail closed): $($_.Exception.Message)")
    }
    if ($null -ne $resources) {
        foreach ($resource in $resources) {
            Write-Host "  $($resource.name)  [$($resource.type)]"
            $nameDeclared = [bool]($gatewayResources | Where-Object { $_.name -ieq $resource.name -and $_.type -ieq $resource.type })
            if ((Test-GatewayOwnedType -Type ([string]$resource.type)) -or $nameDeclared) {
                $reasons.Add("live: $($resource.name) ($($resource.type))")
            }
        }
    }

    if ($reasons.Count -gt 0) {
        $refused[$rg] = $reasons
    } else {
        $deleteTargets.Add($rg)
    }
}

if ($refused.Count -gt 0) {
    Write-Host ""
    Write-Host "Refusing teardown: target resource group(s) hold gateway-owned resources." -ForegroundColor Red
    Write-Host "The gateway owns these resources; AI4IA never deletes them. Nothing was deleted or purged." -ForegroundColor Yellow
    foreach ($entry in $refused.GetEnumerator()) {
        Write-Host "  REFUSED $($entry.Key):" -ForegroundColor Red
        foreach ($reason in $entry.Value) { Write-Host "    - $reason" -ForegroundColor Red }
    }
    exit 4
}

foreach ($rg in $deleteTargets) {
    if ($Force -and $PSCmdlet.ShouldProcess($rg, "Delete resource group")) {
        Write-Host "  deleting $rg ..." -ForegroundColor Yellow
        Invoke-AzureCli -Arguments @('group', 'delete', '--name', $rg, '--yes') | Out-Null
        Write-Host "  deleted $rg" -ForegroundColor Green
    } else {
        Write-Host "  $rg not deleted (dry run or confirmation declined)." -ForegroundColor Yellow
    }
}

if ($Force) {
    Write-Host "== Purging approved soft-deleted AI4IA Key Vault names ==" -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot 'purge-soft-deleted.ps1') `
        -Subscription $Subscription `
        -KeyVaultNames $KeyVaultNames `
        -Force -WhatIf:$WhatIfPreference -Confirm:($ConfirmPreference -ne 'None')
} else {
    Write-Host "Dry run complete. Nothing deleted. Add -Force to execute." -ForegroundColor Yellow
}
