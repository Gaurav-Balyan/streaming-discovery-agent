# Phase 8c: Microsoft Entra ID for Agent A -> Agent B (ADR-005, plan: phase8-design.md section 8c).
#
#   discovery-agent   the API (Agent B). App ID URI api://discovery-agent, app role Discovery.Call (for applications),
#                     v2 access tokens, and "assignment required": only clients GRANTED the role get a token for it.
#   concierge-agent   the caller (Agent A, at home). A client secret (1 year), granted Discovery.Call.
#
# Every change is shown first and runs only after you type y. Re-running is safe: existing apps are reused.
# At the end it prints the settings for Agent A's .env and for Agent B in Azure. The secret is printed once only.
#
#   cd "D:\Gaurav Balyan\AI Agents\Streamwise\streaming-discovery-agent"
#   az login
#   .\azure\setup-entra.ps1
$ErrorActionPreference = "Stop"

function Confirm-Step($what, $commandText) {
    Write-Host ""
    Write-Host "== $what" -ForegroundColor Cyan
    Write-Host "   $commandText" -ForegroundColor DarkGray
    $answer = Read-Host "   Run this? (y/N)"
    if ($answer -ne "y") { Write-Host "Stopped: nothing more was changed." -ForegroundColor Yellow; exit 1 }
}

if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    Write-Host "The Azure CLI (az) is not installed: https://learn.microsoft.com/cli/azure/install-azure-cli-windows" -ForegroundColor Red
    exit 1
}
$account = az account show --query "{tenant:tenantId, name:name, user:user.name}" -o json | ConvertFrom-Json
if (-not $account) { Write-Host "Not signed in: run  az login" -ForegroundColor Red; exit 1 }
Write-Host "Tenant $($account.tenant)  subscription '$($account.name)'  signed in as $($account.user)"
$tenant = $account.tenant

$roleValue = "Discovery.Call"
$roleId = "6f3c1a52-8b4e-4d6a-9a2f-2c7e5d1b9e10"      # a fixed id for the app role, so re-runs find the same role

# ---- 1. The API: discovery-agent
$apiId = az ad app list --display-name "discovery-agent" --query "[0].appId" -o tsv
if (-not $apiId) {
    $roles = @(@{
        allowedMemberTypes = @("Application"); description = "Call the Streaming Discovery Agent (Agent B) over A2A."
        displayName = "Discovery.Call"; id = $roleId; isEnabled = $true; value = $roleValue
    })
    $rolesFile = New-TemporaryFile
    ConvertTo-Json -InputObject $roles -Depth 5 | Set-Content -Path $rolesFile -Encoding ascii
    Confirm-Step "Create the app registration 'discovery-agent' (the API) with app role $roleValue" `
        "az ad app create --display-name discovery-agent --sign-in-audience AzureADMyOrg --app-roles @$rolesFile"
    $apiId = az ad app create --display-name "discovery-agent" --sign-in-audience AzureADMyOrg --app-roles "@$rolesFile" --query appId -o tsv
    Remove-Item $rolesFile
} else {
    Write-Host "discovery-agent exists already: $apiId (reused)"
}
$api = az ad app show --id $apiId -o json | ConvertFrom-Json
$roleId = ($api.appRoles | Where-Object { $_.value -eq $roleValue }).id
if (-not $roleId) { Write-Host "discovery-agent has no app role ${roleValue}: add it in the portal, then re-run." -ForegroundColor Red; exit 1 }

# The App ID URI: api://discovery-agent if the tenant allows it, else Entra's standard api://<app id>.
# Set through Microsoft Graph (az ad app update cannot set api.requestedAccessTokenVersion).
function Set-ApiApp($uri) {
    $file = New-TemporaryFile
    @{ identifierUris = @($uri); api = @{ requestedAccessTokenVersion = 2 } } | ConvertTo-Json -Depth 5 |
        Set-Content -Path $file -Encoding ascii
    az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$($api.id)" `
        --headers "Content-Type=application/json" --body "@$file" | Out-Null
    $ok = ($LASTEXITCODE -eq 0)
    Remove-Item $file
    return $ok
}
$appIdUri = @($api.identifierUris)[0]
if (-not $appIdUri -or $api.api.requestedAccessTokenVersion -ne 2) {
    Confirm-Step "Give discovery-agent an App ID URI (api://discovery-agent, else api://$apiId) and v2 access tokens" `
        "az rest --method PATCH --url https://graph.microsoft.com/v1.0/applications/$($api.id) --body {identifierUris, api.requestedAccessTokenVersion=2}"
    if (-not (Set-ApiApp "api://discovery-agent")) {
        Write-Host "   api://discovery-agent was not accepted: using api://$apiId instead." -ForegroundColor Yellow
        if (-not (Set-ApiApp "api://$apiId")) { Write-Host "Could not set the App ID URI." -ForegroundColor Red; exit 1 }
    }
    $api = az ad app show --id $apiId -o json | ConvertFrom-Json
    $appIdUri = @($api.identifierUris)[0]
    if ($api.api.requestedAccessTokenVersion -ne 2) { Write-Host "v2 tokens were not set." -ForegroundColor Red; exit 1 }
}
Write-Host "discovery-agent App ID URI: $appIdUri"

$apiSp = az ad sp list --filter "appId eq '$apiId'" --query "[0].id" -o tsv
if (-not $apiSp) {
    Confirm-Step "Create discovery-agent's service principal (needed to grant its role)" "az ad sp create --id $apiId"
    $apiSp = az ad sp create --id $apiId --query id -o tsv
}
$required = az ad sp show --id $apiSp --query appRoleAssignmentRequired -o tsv
if ($required -ne "true") {
    Confirm-Step "Require assignment: only clients granted $roleValue can get a token for discovery-agent" `
        "az ad sp update --id $apiSp --set appRoleAssignmentRequired=true"
    az ad sp update --id $apiSp --set appRoleAssignmentRequired=true
}

# ---- 2. The caller: concierge-agent
$callerId = az ad app list --display-name "concierge-agent" --query "[0].appId" -o tsv
if (-not $callerId) {
    Confirm-Step "Create the app registration 'concierge-agent' (Agent A's service identity)" `
        "az ad app create --display-name concierge-agent --sign-in-audience AzureADMyOrg"
    $callerId = az ad app create --display-name "concierge-agent" --sign-in-audience AzureADMyOrg --query appId -o tsv
} else {
    Write-Host "concierge-agent exists already: $callerId (reused)"
}
$callerSp = az ad sp list --filter "appId eq '$callerId'" --query "[0].id" -o tsv
if (-not $callerSp) {
    Confirm-Step "Create concierge-agent's service principal" "az ad sp create --id $callerId"
    $callerSp = az ad sp create --id $callerId --query id -o tsv
}

# ---- 3. Grant concierge-agent the role Discovery.Call (application permission; this is the admin consent)
$assignments = (az rest --method GET --url "https://graph.microsoft.com/v1.0/servicePrincipals/$callerSp/appRoleAssignments" -o json | ConvertFrom-Json).value
$granted = @($assignments | Where-Object { $_.appRoleId -eq $roleId -and $_.resourceId -eq $apiSp }).Count
if ($granted -eq 0) {
    $bodyFile = New-TemporaryFile
    @{ principalId = $callerSp; resourceId = $apiSp; appRoleId = $roleId } | ConvertTo-Json | Set-Content -Path $bodyFile -Encoding ascii
    Confirm-Step "Grant concierge-agent the role $roleValue on discovery-agent" `
        "az rest --method POST --url https://graph.microsoft.com/v1.0/servicePrincipals/$callerSp/appRoleAssignments --body @<file>"
    az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$callerSp/appRoleAssignments" `
        --headers "Content-Type=application/json" --body "@$bodyFile" | Out-Null
    Remove-Item $bodyFile
} else {
    Write-Host "concierge-agent already holds $roleValue"
}

# ---- 4. A client secret for concierge-agent (shown ONCE)
$secret = $null
$answer = Read-Host "`nCreate a NEW client secret for concierge-agent (1 year)? Needed once; an old one keeps working until it expires. (y/N)"
if ($answer -eq "y") {
    $cred = az ad app credential reset --id $callerId --append --display-name "phase8 $(Get-Date -Format yyyy-MM-dd)" --years 1 -o json | ConvertFrom-Json
    $secret = $cred.password
    $ends = (az ad app credential list --id $callerId -o json | ConvertFrom-Json | Sort-Object endDateTime | Select-Object -Last 1).endDateTime
}

# ---- 5. What goes where
$issuer = "https://login.microsoftonline.com/$tenant/v2.0"
Write-Host ""
Write-Host "==================== Agent A's .env at home (Watch Concierge) ====================" -ForegroundColor Green
Write-Host "DISCOVERY_TOKEN_ISSUER=$issuer"
Write-Host "DISCOVERY_TOKEN_SCOPE=$appIdUri/.default"
Write-Host "DISCOVERY_CLIENT_ID=$callerId"
if ($secret) {
    Write-Host "DISCOVERY_CLIENT_SECRET=$secret"
    Write-Host "(the secret is shown only now; it ends ${ends}: renew before then)" -ForegroundColor Yellow
} else {
    Write-Host "DISCOVERY_CLIENT_SECRET=<the concierge-agent secret>"
}
Write-Host ""
Write-Host "==================== Agent B in Azure (step 8d sets these) ====================" -ForegroundColor Green
Write-Host "OIDC_ISSUER=$issuer"
Write-Host "DISCOVERY_AUDIENCE=$apiId,$appIdUri"
Write-Host "ACCESS_FILE=config/access.azure.json"
Write-Host "CONCIERGE_AGENT_CLIENT_ID=$callerId"
Write-Host ""
Write-Host "Not secret, safe to paste: tenant $tenant, discovery-agent $apiId, concierge-agent $callerId"
