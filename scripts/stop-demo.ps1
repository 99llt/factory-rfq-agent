$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $Root ".runtime\demo-processes.json"

if (-not (Test-Path -LiteralPath $PidFile)) {
    Write-Host "Customer demo is not running."
    exit 0
}

$Processes = Get-Content -Raw -LiteralPath $PidFile | ConvertFrom-Json
@($Processes.api, $Processes.frontend, $Processes.api_tunnel) | ForEach-Object {
    if ($_ -and (Get-Process -Id $_ -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $_
    }
}
Remove-Item -LiteralPath $PidFile
Write-Host "Customer demo stopped."
