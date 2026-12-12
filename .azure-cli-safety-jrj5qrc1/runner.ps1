
function global:az {
    $call = [object[]] $args
    Add-Content -LiteralPath $env:AZ_STUB_LOG -Value (
        ConvertTo-Json -InputObject $call -Compress
    ) -WhatIf:$false -Confirm:$false
    $key = $args -join ' '

    if ($env:AZ_STUB_FAIL_PREFIX -and $key.StartsWith($env:AZ_STUB_FAIL_PREFIX)) {
        [Console]::Error.WriteLine('injected Azure CLI failure')
        $global:LASTEXITCODE = 23
        return
    }

    $global:LASTEXITCODE = 0
    if ($key.StartsWith('account show ')) {
        Write-Output $env:AZ_STUB_ACTIVE_SUBSCRIPTION
        return
    }
    if ($key.StartsWith('group exists ')) {
        Write-Output $env:AZ_STUB_GROUP_EXISTS
        return
    }
    if ($env:AZ_STUB_PURGE_FIXTURE -eq '1' -and
        $key.StartsWith('cognitiveservices account list-deleted ')) {
        Write-Output '[{"name":"foundry-ai4ia-test","location":"eastus","id":"/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg-ai4ia-test/providers/Microsoft.CognitiveServices/accounts/foundry-ai4ia-test"},{"name":"other-stack","location":"eastus","id":"/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/rg-other/providers/Microsoft.CognitiveServices/accounts/other-stack"}]'
        return
    }
    if ($env:AZ_STUB_PURGE_FIXTURE -eq '1' -and $key.StartsWith('keyvault list-deleted ')) {
        $fixtureName = if ($env:AZ_STUB_SAME_NAME_FIXTURE -eq '1') {
            'foundry-ai4ia-test'
        } else {
            'kv-ai4ia-test'
        }
        Write-Output ('[{"name":"' + $fixtureName + '","properties":{"location":"eastus"}},{"name":"other-vault","properties":{"location":"eastus"}}]')
        return
    }
    if ($key.StartsWith('cognitiveservices account list ') -and $args -contains 'tsv') {
        return
    }
    if ($key -match ' list( |$)' -or $key -match ' list-deleted( |$)') {
        Write-Output '[]'
        return
    }
}

$parameterObject = $env:SCRIPT_PARAMETERS | ConvertFrom-Json
$scriptParameters = @{}
foreach ($property in $parameterObject.PSObject.Properties) {
    $scriptParameters[$property.Name] = $property.Value
}
& $env:TARGET_SCRIPT @scriptParameters
if (-not $?) {
    exit 1
}
