param(
    [string]$StateFile = "",
    [string]$OtherStateFile = ""
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
. (Join-Path $PSScriptRoot "process-supervision.ps1")

if (-not $StateFile) { $StateFile = Join-Path $Root ".runtime\trial-processes.json" }
if (-not $OtherStateFile) { $OtherStateFile = Join-Path $Root ".runtime\demo-processes.json" }

if (-not (Test-Path -LiteralPath $StateFile)) {
    Write-Host "No local trial PID file was found."
    exit 0
}

$State = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json
$HasSchemaVersion = @($State.PSObject.Properties.Name) -contains "schema_version"
$Records = if ($HasSchemaVersion -and $State.schema_version -eq 2 -and $State.processes) {
    @($State.processes)
}
else {
    Convert-LegacyProcessState -State $State
}
$ProtectedProcessIds = @(Get-ManagedProcessIdsFromStateFile -Path $OtherStateFile)
foreach ($Record in $Records) {
    Stop-ManagedProcessRecord -Record $Record -ProtectedProcessIds $ProtectedProcessIds | Out-Null
}
Remove-Item -LiteralPath $StateFile
Write-Host "Factory RFQ trial stopped."
