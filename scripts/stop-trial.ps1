$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $Root ".runtime\trial-processes.json"

if (-not (Test-Path -LiteralPath $PidFile)) {
    Write-Host "No local trial PID file was found."
    exit 0
}

$Processes = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
@($Processes.api, $Processes.worker, $Processes.frontend) | ForEach-Object {
    if ($_ -and (Get-Process -Id $_ -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $_
    }
}
Remove-Item -LiteralPath $PidFile
Write-Host "Factory RFQ trial stopped."
