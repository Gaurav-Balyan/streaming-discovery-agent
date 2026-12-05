# Phase 8d: Agent B in Azure Container Apps (plan: phase8-design.md section 8d).
#
#   resource group     rg-streamwise            (Central India)
#   environment        cae-streamwise           Consumption plan; no Log Analytics (logs: az containerapp logs show)
#   container app      discovery-agent          image from ghcr.io (private, read-only GitHub token)
#                      external HTTPS ingress -> port 8010; min 0 / max 1 replica; 0.5 vCPU / 1 GiB
#                      secrets: Groq key, RapidAPI key; tokens from Microsoft Entra ID (8c)
#   budget             streamwise-monthly       $3 a month, e-mail at $1 (33 %) and $3 (100 %)
#
# Every change is shown first and runs only after you type y. Re-running is safe: what exists is reused, and the
# app is UPDATED to the given image (a new revision). Secrets are typed into hidden prompts, never printed.
#
#   cd "D:\Gaurav Balyan\AI Agents\Streamwise\streaming-discovery-agent"
#   .\azure\deploy-agent-b.ps1 -ImageTag 78ae08c
param([Parameter(Mandatory = $true)][string]$ImageTag)
$ErrorActionPreference = "Stop"

$subscription = "b2327aff-5a46-4b0c-a22f-5c36954d89eb"
$tenant       = "22009295-5fa7-402b-83f9-4c05d839f329"
$apiAppId     = "7db4108a-9beb-4270-a376-facc4b8dc454"     # discovery-agent (8c)
$callerAppId  = "b2295e5c-f0e8-4852-aef9-9411ed09c5bb"     # concierge-agent (8c)
$rg = "rg-streamwise"; $location = "centralindia"; $envName = "cae-streamwise"; $app = "discovery-agent"
$image = "ghcr.io/gaurav-balyan/streaming-discovery-agent:$ImageTag"
$groqModel = "openai/gpt-oss-120b"

function Confirm-Step($what, $commandText) {
    Write-Host ""
    Write-Host "== $what" -ForegroundColor Cyan
    Write-Host "   $commandText" -ForegroundColor DarkGray
    if ((Read-Host "   Run this? (y/N)") -ne "y") { Write-Host "Stopped: nothing more was changed." -ForegroundColor Yellow; exit 1 }
}
function Read-Secret($prompt) {
    $s = Read-Host $prompt -AsSecureString
    return [System.Net.NetworkCredential]::new("", $s).Password
}
function Check($what) { if ($LASTEXITCODE -ne 0) { Write-Host "Failed: $what" -ForegroundColor Red; exit 1 } }

# ---- 0. Where we are
$current = az account show --query id -o tsv
if ($current -ne $subscription) {
    Confirm-Step "Switch the Azure CLI to subscription Pay-As-You-Go" "az account set --subscription $subscription"
    az account set --subscription $subscription; Check "az account set"
}
$me = az account show --query user.name -o tsv
Write-Host "Subscription Pay-As-You-Go ($subscription), signed in as $me; image $image"

if (-not (az extension list --query "[?name=='containerapp'].name" -o tsv)) {
    Confirm-Step "Install the Azure CLI extension for Container Apps" "az extension add --name containerapp"
    az extension add --name containerapp --only-show-errors; Check "extension add"
}
if ((az provider show -n Microsoft.App --query registrationState -o tsv) -ne "Registered") {
    Confirm-Step "Enable Container Apps in this subscription (resource provider Microsoft.App; free)" "az provider register -n Microsoft.App --wait"
    az provider register -n Microsoft.App --wait; Check "provider register"
}

# ---- 1. Resource group and environment
if ((az group exists -n $rg) -ne "true") {
    Confirm-Step "Create resource group $rg in $location" "az group create -n $rg -l $location"
    az group create -n $rg -l $location -o none; Check "group create"
}
if (-not (az containerapp env list -g $rg --query "[?name=='$envName'].name" -o tsv)) {
    Confirm-Step "Create the Container Apps environment $envName (Consumption; no Log Analytics, so no log charges)" `
        "az containerapp env create -n $envName -g $rg -l $location --logs-destination none"
    az containerapp env create -n $envName -g $rg -l $location --logs-destination none -o none; Check "env create"
}
$domain = az containerapp env show -n $envName -g $rg --query properties.defaultDomain -o tsv
$publicUrl = "https://$app.$domain"
Write-Host "Agent B's address will be: $publicUrl"

# ---- 2. Settings (not secret) and secrets (hidden prompts)
$envVars = @(
    "OIDC_ISSUER=https://login.microsoftonline.com/$tenant/v2.0",
    "DISCOVERY_AUDIENCE=$apiAppId,api://discovery-agent",
    "ACCESS_FILE=config/access.azure.json",
    "CONCIERGE_AGENT_CLIENT_ID=$callerAppId",
    "DISCOVERY_PUBLIC_URL=$publicUrl",
    "GROQ_MODEL=$groqModel",
    "OPENAI_AGENTS_DISABLE_TRACING=1",
    "GROQ_API_KEY=secretref:groq-api-key",
    "RAPIDAPI_KEY=secretref:rapidapi-key"
)
# Phase 8e: if Application Insights exists (setup-monitoring.ps1), Agent B sends its traces there.
$ErrorActionPreference = "Continue"
$appiConn = $null
if (az extension list --query "[?name=='application-insights'].name" -o tsv) {
    $appiConn = az monitor app-insights component show --app appi-streamwise -g $rg --query connectionString -o tsv 2>$null
}
$ErrorActionPreference = "Stop"
if ($appiConn) {
    $envVars += @("TRACING=azure", "APPLICATIONINSIGHTS_CONNECTION_STRING=secretref:appinsights-conn")
    Write-Host "Application Insights appi-streamwise found: Agent B will send traces there (TRACING=azure)."
}
$exists = [bool](az containerapp list -g $rg --query "[?name=='$app'].name" -o tsv)
$keep = if ($exists) { " (Enter = keep the current one)" } else { "" }
$groq  = Read-Secret "Groq API key$keep"
$rapid = Read-Secret "RapidAPI key$keep"
$ghcr  = Read-Secret "GitHub token with read:packages ONLY, for Azure to pull the image$keep"
foreach ($v in @($groq, $rapid, $ghcr)) {
    if ($v -match '^\s|\s$|^["'']|["'']$') { Write-Host "A value starts or ends with a space or a quote: type it bare." -ForegroundColor Red; exit 1 }
}
if (-not $exists -and (-not $groq -or -not $rapid -or -not $ghcr)) { Write-Host "All three are needed for the first deploy." -ForegroundColor Red; exit 1 }

# ---- 3. The container app
if (-not $exists) {
    Confirm-Step "Create the container app $app (min 0 / max 1 replica, 0.5 vCPU / 1 GiB, external HTTPS ingress -> 8010)" `
        "az containerapp create -n $app -g $rg --environment $envName --image $image --registry-server ghcr.io --registry-username gaurav-balyan --registry-password *** --ingress external --target-port 8010 --min-replicas 0 --max-replicas 1 --cpu 0.5 --memory 1.0Gi --secrets groq-api-key=*** rapidapi-key=*** --env-vars $($envVars -join ' ')"
    az containerapp create -n $app -g $rg --environment $envName --image $image `
        --registry-server ghcr.io --registry-username gaurav-balyan --registry-password $ghcr `
        --ingress external --target-port 8010 --min-replicas 0 --max-replicas 1 --cpu 0.5 --memory 1.0Gi `
        --secrets (@("groq-api-key=$groq", "rapidapi-key=$rapid") + $(if ($appiConn) { @("appinsights-conn=$appiConn") } else { @() })) `
        --env-vars $envVars -o none
    Check "containerapp create"
} else {
    if ($groq -or $rapid) {
        $pairs = @(); if ($groq) { $pairs += "groq-api-key=$groq" }; if ($rapid) { $pairs += "rapidapi-key=$rapid" }
        Confirm-Step "Replace the app's secrets you typed" "az containerapp secret set -n $app -g $rg --secrets <names>=***"
        az containerapp secret set -n $app -g $rg --secrets $pairs -o none; Check "secret set"
    }
    if ($appiConn) {
        Confirm-Step "Store the Application Insights connection string as the app's secret appinsights-conn" `
            "az containerapp secret set -n $app -g $rg --secrets appinsights-conn=***"
        az containerapp secret set -n $app -g $rg --secrets "appinsights-conn=$appiConn" -o none; Check "secret set appinsights"
    }
    if ($ghcr) {
        Confirm-Step "Replace the registry token" "az containerapp registry set -n $app -g $rg --server ghcr.io --username gaurav-balyan --password ***"
        az containerapp registry set -n $app -g $rg --server ghcr.io --username gaurav-balyan --password $ghcr -o none; Check "registry set"
    }
    Confirm-Step "Update $app to $image with these settings (a new revision)" `
        "az containerapp update -n $app -g $rg --image $image --min-replicas 0 --max-replicas 1 --set-env-vars $($envVars -join ' ')"
    az containerapp update -n $app -g $rg --image $image --min-replicas 0 --max-replicas 1 --set-env-vars $envVars -o none
    Check "containerapp update"
}
$groq = $null; $rapid = $null; $ghcr = $null

# ---- 4. A budget with e-mail alerts
$budgetUrl = "https://management.azure.com/subscriptions/$subscription/providers/Microsoft.Consumption/budgets/streamwise-monthly?api-version=2023-05-01"
$ErrorActionPreference = "Continue"                 # a missing budget answers on stderr: not an error here
az rest --method GET --url $budgetUrl -o none 2>$null
$budgetMissing = ($LASTEXITCODE -ne 0)
$ErrorActionPreference = "Stop"
if ($budgetMissing) {
    $start = "{0:yyyy-MM}-01T00:00:00Z" -f (Get-Date)
    $body = @{ properties = @{ category = "Cost"; amount = 3; timeGrain = "Monthly"; timePeriod = @{ startDate = $start }
        notifications = @{
            at1dollar = @{ enabled = $true; operator = "GreaterThan"; threshold = 33; thresholdType = "Actual"; contactEmails = @($me) }
            at3dollars = @{ enabled = $true; operator = "GreaterThan"; threshold = 100; thresholdType = "Actual"; contactEmails = @($me) } } } }
    $file = New-TemporaryFile
    $body | ConvertTo-Json -Depth 6 | Set-Content -Path $file -Encoding ascii
    Confirm-Step "Create a monthly budget of `$3 with e-mails to $me at `$1 and `$3 (budgets are free)" "az rest --method PUT --url $budgetUrl --body @<file>"
    az rest --method PUT --url $budgetUrl --headers "Content-Type=application/json" --body "@$file" -o none
    Remove-Item $file
    if ($LASTEXITCODE -ne 0) { Write-Host "The budget could not be created: add it in the portal (Cost Management > Budgets)." -ForegroundColor Yellow }
} else {
    Write-Host "Budget streamwise-monthly exists already."
}

# ---- 5. Does it answer? (the first request starts it from zero: a cold start)
Write-Host ""
Write-Host "Checking $publicUrl/healthz (a cold start can take a little while)..."
$started = Get-Date
for ($i = 0; $i -lt 24; $i++) {
    try {
        Invoke-WebRequest "$publicUrl/healthz" -UseBasicParsing -TimeoutSec 20 | Out-Null
        Write-Host ("Agent B answers at $publicUrl after {0:N0} s." -f ((Get-Date) - $started).TotalSeconds) -ForegroundColor Green
        Write-Host "Agent Card: $publicUrl/.well-known/agent-card.json"
        Write-Host "Logs:       az containerapp logs show -n $app -g $rg --follow"
        exit 0
    } catch { Start-Sleep -Seconds 5 }
}
Write-Host "No answer yet. Look at the logs:  az containerapp logs show -n $app -g $rg --type system" -ForegroundColor Yellow
