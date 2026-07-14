param(
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 3000,
    [switch]$SkipInstall,
    [switch]$SkipMigrations
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvironmentFile = Join-Path $Root ".env.trial"
$RuntimeDirectory = Join-Path $Root ".runtime"
$PidFile = Join-Path $RuntimeDirectory "trial-processes.json"

if (-not (Test-Path -LiteralPath $EnvironmentFile)) {
    throw "Missing .env.trial. Copy .env.trial.example to .env.trial and set the owner password/session key."
}

Get-Content -LiteralPath $EnvironmentFile | ForEach-Object {
    $Line = $_.Trim()
    if ($Line -and -not $Line.StartsWith("#")) {
        $Parts = $Line.Split("=", 2)
        if ($Parts.Count -eq 2) {
            [Environment]::SetEnvironmentVariable($Parts[0].Trim(), $Parts[1], "Process")
        }
    }
}

if (-not $env:FACTORY_OWNER_PASSWORD -or -not $env:FACTORY_OWNER_SESSION_KEY) {
    throw "FACTORY_OWNER_PASSWORD and FACTORY_OWNER_SESSION_KEY are required."
}

$Python = Get-Command "python" -ErrorAction SilentlyContinue
$Node = Get-Command "node" -ErrorAction SilentlyContinue
$Npm = Get-Command "npm.cmd" -ErrorAction SilentlyContinue
if (-not $Python) {
    throw "Python 3.11 or newer is required and must be available on PATH."
}
if (-not $Node -or -not $Npm) {
    throw "Node.js 22 or newer is required and node/npm must be available on PATH."
}
$NodeMajor = [int]((& $Node.Source --version).TrimStart("v").Split(".")[0])
if ($NodeMajor -lt 22) {
    throw "Node.js 22 or newer is required; found $(& $Node.Source --version)."
}

$env:PYTHONPATH = Join-Path $Root "backend\src"
$env:NEXT_PUBLIC_FACTORY_API_URL = "http://127.0.0.1:$BackendPort"
$env:FACTORY_CORS_ORIGINS = "http://127.0.0.1:$FrontendPort,http://localhost:$FrontendPort"

if (-not $SkipInstall) {
    & $Python.Source -m pip install -e "$Root\backend[dev]"
    if ($LASTEXITCODE -ne 0) { throw "Backend dependency installation failed." }
    Push-Location (Join-Path $Root "frontend")
    try {
        & $Npm.Source install
        if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
    }
    finally {
        Pop-Location
    }
}

if (-not $SkipMigrations) {
    Push-Location $Root
    try {
        & $Python.Source -m alembic -c backend\alembic.ini upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Existing database migrations failed." }
    }
    finally {
        Pop-Location
    }
}

New-Item -ItemType Directory -Force -Path $RuntimeDirectory | Out-Null
if (Test-Path -LiteralPath $PidFile) {
    throw "A trial PID file already exists. Run scripts\stop-trial.ps1 first, or remove a stale .runtime\trial-processes.json."
}

$Api = $null
$Worker = $null
$Frontend = $null
try {
    $Api = Start-Process -FilePath $Python.Source -ArgumentList @(
        "-m", "uvicorn", "factory_rfq.api.app:app", "--host", "127.0.0.1", "--port", "$BackendPort"
    ) -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RuntimeDirectory "api.out.log") -RedirectStandardError (Join-Path $RuntimeDirectory "api.err.log") -PassThru
    $Worker = Start-Process -FilePath $Python.Source -ArgumentList @(
        "-m", "factory_rfq.trial.worker_cli", "--poll-seconds", "1"
    ) -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RuntimeDirectory "worker.out.log") -RedirectStandardError (Join-Path $RuntimeDirectory "worker.err.log") -PassThru
    $Frontend = Start-Process -FilePath $Npm.Source -ArgumentList @(
        "run", "dev", "--", "--port", "$FrontendPort"
    ) -WorkingDirectory (Join-Path $Root "frontend") -WindowStyle Hidden -RedirectStandardOutput (Join-Path $RuntimeDirectory "frontend.out.log") -RedirectStandardError (Join-Path $RuntimeDirectory "frontend.err.log") -PassThru
}
catch {
    @($Api, $Worker, $Frontend) | ForEach-Object {
        if ($_ -and -not $_.HasExited) { Stop-Process -Id $_.Id }
    }
    throw
}

@{
    api = $Api.Id
    worker = $Worker.Id
    frontend = $Frontend.Id
} | ConvertTo-Json | Set-Content -LiteralPath $PidFile -Encoding UTF8

Write-Host "Factory RFQ trial started."
Write-Host "Console: http://127.0.0.1:$FrontendPort"
Write-Host "API docs: http://127.0.0.1:$BackendPort/docs"
Write-Host "Stop: powershell -ExecutionPolicy Bypass -File scripts\stop-trial.ps1"
