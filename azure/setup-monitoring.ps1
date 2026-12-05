# Phase 8e: Application Insights for both agents (plan: phase8-design.md section 8e).
#
#   log-streamwise    Log Analytics workspace, Central India, 30 days kept, DAILY CAP 0.1 GB (the first 5 GB a
#                     month are free: the cap keeps us far below that, so this cannot cost money)
#   appi-streamwise   Application Insights on that workspace: traces from Agent B (Azure) and Agent A (home)
#
# Every change is shown first and runs only after you type y. Re-running is safe. At the end it prints the
# connection string for Agent A's .env at home. It only lets a program SEND telemetry (it reads nothing), but keep
# it out of git like any key. Agent B gets it as a Container Apps secret from deploy-agent-b.ps1.
#
#   cd "D:\Gaurav Balyan\AI Agents\Streamwise\streaming-discovery-agent"
#   .\azure\setup-monitoring.ps1
$ErrorActionPreference = "Stop"
$subscription = "b2327aff-5a46-4b0c-a22f-5c36954d89eb"
$rg = "rg-streamwise"; $location = "centralindia"; $workspace = "log-streamwise"; $appi = "appi-streamwise"

function Confirm-Step($what, $commandText) {
    Write-Host ""
    Write-Host "== $what" -ForegroundColor Cyan
    Write-Host "   $commandText" -ForegroundColor DarkGray
    if ((Read-Host "   Run this? (y/N)") -ne "y") { Write-Host "Stopped: nothing more was changed." -ForegroundColor Yellow; exit 1 }
}
function Check($what) { if ($LASTEXITCODE -ne 0) { Write-Host "Failed: $what" -ForegroundColor Red; exit 1 } }

if ((az account show --query id -o tsv) -ne $subscription) {
    Confirm-Step "Switch the Azure CLI to subscription Pay-As-You-Go" "az account set --subscription $subscription"
    az account set --subscription $subscription; Check "account set"
}
foreach ($p in @("Microsoft.OperationalInsights", "Microsoft.Insights")) {
    if ((az provider show -n $p --query registrationState -o tsv) -ne "Registered") {
        Confirm-Step "Enable $p in this subscription (free)" "az provider register -n $p --wait"
        az provider register -n $p --wait; Check "provider register $p"
    }
}
if (-not (az extension list --query "[?name=='application-insights'].name" -o tsv)) {
    Confirm-Step "Install the Azure CLI extension for Application Insights" "az extension add --name application-insights"
    az extension add --name application-insights --only-show-errors; Check "extension add"
}

$wsId = az monitor log-analytics workspace list -g $rg --query "[?name=='$workspace'].id" -o tsv
if (-not $wsId) {
    Confirm-Step "Create Log Analytics workspace $workspace (30 days, daily cap 0.1 GB)" `
        "az monitor log-analytics workspace create -g $rg -n $workspace -l $location --retention-time 30 --quota 0.1"
    az monitor log-analytics workspace create -g $rg -n $workspace -l $location --retention-time 30 --quota 0.1 -o none
    Check "workspace create"
    $wsId = az monitor log-analytics workspace show -g $rg -n $workspace --query id -o tsv
} else {
    $quota = az monitor log-analytics workspace show -g $rg -n $workspace --query workspaceCapping.dailyQuotaGb -o tsv
    Write-Host "Workspace $workspace exists (daily cap $quota GB)."
    if ($quota -ne "0.1") {
        Confirm-Step "Set the daily cap of $workspace to 0.1 GB" "az monitor log-analytics workspace update -g $rg -n $workspace --quota 0.1"
        az monitor log-analytics workspace update -g $rg -n $workspace --quota 0.1 -o none; Check "workspace update"
    }
}

$ErrorActionPreference = "Continue"                 # "not found" arrives on stderr: not an error here
$exists = az monitor app-insights component show --app $appi -g $rg --query name -o tsv 2>$null
$ErrorActionPreference = "Stop"
if (-not $exists) {
    Confirm-Step "Create Application Insights $appi on $workspace" `
        "az monitor app-insights component create --app $appi -g $rg -l $location --workspace <$workspace id> --kind web --application-type web"
    az monitor app-insights component create --app $appi -g $rg -l $location --workspace $wsId --kind web --application-type web -o none
    Check "app-insights create"
} else {
    Write-Host "Application Insights $appi exists."
}
$conn = az monitor app-insights component show --app $appi -g $rg --query connectionString -o tsv

Write-Host ""
Write-Host "==================== Agent A's .env at home (Watch Concierge) ====================" -ForegroundColor Green
Write-Host "TRACING=azure"
Write-Host "APPLICATIONINSIGHTS_CONNECTION_STRING=$conn"
Write-Host ""
Write-Host "Agent B: run .\azure\deploy-agent-b.ps1 -ImageTag <new commit>: it adds this as a secret and sets TRACING=azure."
Write-Host "View traces: Azure portal > $appi > Transaction search (or Application map)."
