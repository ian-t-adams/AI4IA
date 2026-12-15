<#
.SYNOPSIS
  Purge explicitly approved soft-deleted AI4IA Key Vaults.

.DESCRIPTION
  `az group delete` leaves Key Vaults in a soft-deleted state, which blocks
  recreating same-named vaults. This purges them. Destructive and irreversible -
  purged data cannot be recovered.

  -KeyVaultNames is REQUIRED and accepts only exact vault names. The soft-delete
  list it reads (`az keyvault list-deleted`) is SUBSCRIPTION-wide, not scoped to a
  resource group. Wildcards are rejected so this script cannot accidentally
  approve vaults owned by other stacks.

  Soft-deleted Cognitive Services (Foundry) accounts are NOT purged here. The
  gateway owns the Foundry account lifecycle, so purging them is a gateway-owned,
  coordinator-approved manual operation (see infra/resource-ownership.json
  gatewayOwnedOperations). Supplying -CognitiveAccountNames is refused before any
  Azure call.

.EXAMPLE
  ./scripts/purge-soft-deleted.ps1 -Subscription <id> -KeyVaultNames <vault-name> -WhatIf
  ./scripts/purge-soft-deleted.ps1 -Subscription <id> -KeyVaultNames <vault-name> -Force
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = "High")]
param(
    [Parameter(Mandatory)] [ValidateNotNullOrEmpty()] [string] $Subscription,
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
    [switch] $Force
)

$ErrorActionPreference = "Stop"
if ($PSBoundParameters.ContainsKey('CognitiveAccountNames')) {
    Write-Host "Refusing to run: purging soft-deleted Cognitive Services accounts is gateway-owned." -ForegroundColor Red
    Write-Host "The gateway owns the Foundry account lifecycle. Request the purge from the gateway" -ForegroundColor Yellow
    Write-Host "coordinator as a manual, coordinator-approved operation; AI4IA never purges them." -ForegroundColor Yellow
    Write-Host "Re-run without -CognitiveAccountNames to purge only approved AI4IA Key Vaults." -ForegroundColor Yellow
    exit 3
}
if ($Force -and -not $PSBoundParameters.ContainsKey('Confirm')) {
    $ConfirmPreference = 'None'
}
. (Join-Path $PSScriptRoot 'azure-cli.ps1')
Assert-AzureSubscription -Subscription $Subscription

Write-Host "== Soft-deleted Key Vaults ==" -ForegroundColor Cyan
$kv = Invoke-AzureCli -Arguments @('keyvault', 'list-deleted', '--output', 'json') | ConvertFrom-Json
foreach ($v in $kv) {
    if ($KeyVaultNames -notcontains $v.name) { continue }
    if ($PSCmdlet.ShouldProcess("$($v.name) ($($v.properties.location))", "Purge Key Vault")) {
        Write-Host "  purging $($v.name) ..." -ForegroundColor Yellow
        Invoke-AzureCli -Arguments @(
            'keyvault', 'purge', '--name', $v.name, '--location', $v.properties.location
        ) | Out-Null
    }
}

Write-Host "Purge pass complete." -ForegroundColor Green
