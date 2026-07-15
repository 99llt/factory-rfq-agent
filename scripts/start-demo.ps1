param(
    [int]$BackendPort = 8010,
    [int]$FrontendPort = 3010,
    [string]$PublicApiUrl = "",
    [switch]$SkipInstall,
    [switch]$SkipMigrations
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvironmentFile = Join-Path $Root ".env.trial"
$RuntimeDirectory = Join-Path $Root ".runtime"
$PidFile = Join-Path $RuntimeDirectory "demo-processes.json"

if (Test-Path -LiteralPath $EnvironmentFile) {
    Get-Content -LiteralPath $EnvironmentFile | ForEach-Object {
        $Line = $_.Trim()
        if ($Line -and -not $Line.StartsWith("#")) {
            $Parts = $Line.Split("=", 2)
            if ($Parts.Count -eq 2) {
                [Environment]::SetEnvironmentVariable($Parts[0].Trim(), $Parts[1], "Process")
            }
        }
    }
}

$Python = Get-Command "python" -ErrorAction SilentlyContinue
$Node = Get-Command "node" -ErrorAction SilentlyContinue
if (-not $Node) {
    $BundledNode = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "OpenAI\Codex\runtimes") -Filter "node.exe" -Recurse -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($BundledNode) { $Node = $BundledNode }
}
if (-not $Python) { throw "Python 3.11 or newer is required." }
if (-not $Node) { throw "Node.js 22 or newer is required." }

$NodePath = if ($Node.Source) { $Node.Source } else { $Node.FullName }
$NodeBin = Split-Path -Parent $NodePath
$NpmPath = Join-Path $NodeBin "npm.cmd"
$VinextCli = Join-Path $Root "frontend\node_modules\vinext\dist\cli.js"
$env:PYTHONPATH = Join-Path $Root "backend\src"
if ($PublicApiUrl) {
    $env:NEXT_PUBLIC_FACTORY_DEMO_API_URL = $PublicApiUrl.TrimEnd("/")
}
elseif ($env:NEXT_PUBLIC_FACTORY_DEMO_API_URL -match '^http://(?:127\.0\.0\.1|localhost)(?::\d+)?/?$') {
    Remove-Item Env:NEXT_PUBLIC_FACTORY_DEMO_API_URL
}
$env:FACTORY_DEMO_DATA_DIR = Join-Path $Root "data\demo"

if (-not $SkipInstall) {
    & $Python.Source -m pip install -e "$Root\backend[dev]"
    if ($LASTEXITCODE -ne 0) { throw "Backend dependency installation failed." }
    if (-not (Test-Path -LiteralPath $NpmPath)) { throw "npm is required to install frontend dependencies." }
    Push-Location (Join-Path $Root "frontend")
    try {
        & $NpmPath install
        if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
    }
    finally { Pop-Location }
}

if (-not $SkipMigrations) {
    Push-Location $Root
    try {
        & $Python.Source -m alembic -c backend\alembic.ini upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Database migration failed." }
    }
    finally { Pop-Location }
}

if (-not (Test-Path -LiteralPath $VinextCli)) {
    throw "Frontend dependencies are missing. Run without -SkipInstall once."
}
New-Item -ItemType Directory -Force -Path $RuntimeDirectory | Out-Null
if (Test-Path -LiteralPath $PidFile) {
    throw "Demo PID file already exists. Run scripts\stop-demo.ps1 first."
}

$Api = $null
$Frontend = $null
try {
    $Api = Start-Process -FilePath $Python.Source -ArgumentList @(
        "-m", "uvicorn", "factory_rfq.demo.app:app", "--host", "0.0.0.0", "--port", "$BackendPort"
    ) -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RuntimeDirectory "demo-api.out.log") -RedirectStandardError (Join-Path $RuntimeDirectory "demo-api.err.log") -PassThru
    $Frontend = Start-Process -FilePath $NodePath -ArgumentList @(
        $VinextCli, "dev", "--hostname", "0.0.0.0", "--port", "$FrontendPort"
    ) -WorkingDirectory (Join-Path $Root "frontend") -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RuntimeDirectory "demo-frontend.out.log") -RedirectStandardError (Join-Path $RuntimeDirectory "demo-frontend.err.log") -PassThru
}
catch {
    @($Api, $Frontend) | ForEach-Object {
        if ($_ -and -not $_.HasExited) { Stop-Process -Id $_.Id }
    }
    throw
}

@{ api = $Api.Id; frontend = $Frontend.Id } | ConvertTo-Json | Set-Content -LiteralPath $PidFile -Encoding UTF8

Write-Host "Customer demo started."
Write-Host "Demo: http://127.0.0.1:$FrontendPort/demo"
Write-Host "LAN:  http://<this-computer-ip>:$FrontendPort/demo"
if ($PublicApiUrl) { Write-Host "API:  $PublicApiUrl" }
Write-Host "Stop: powershell -ExecutionPolicy Bypass -File scripts\stop-demo.ps1"
