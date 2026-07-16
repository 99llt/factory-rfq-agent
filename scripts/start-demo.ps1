param(
    [Alias("BackendPort")]
    [int]$DemoApiPort = 8010,
    [int]$OwnerApiPort = 8000,
    [int]$FrontendPort = 3010,
    [string]$PublicApiUrl = "",
    [switch]$SkipInstall,
    [switch]$SkipMigrations,
    [switch]$PlanOnly,
    [ValidateRange(5, 180)]
    [int]$StartupTimeoutSeconds = 45
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvironmentFile = Join-Path $Root ".env.trial"
$RuntimeDirectory = Join-Path $Root ".runtime"
$StateFile = Join-Path $RuntimeDirectory "demo-processes.json"
$OtherStateFile = Join-Path $RuntimeDirectory "trial-processes.json"
. (Join-Path $PSScriptRoot "process-supervision.ps1")

if (@($DemoApiPort, $OwnerApiPort, $FrontendPort | Select-Object -Unique).Count -ne 3) {
    throw "Demo API, owner API, and frontend ports must be different."
}

$ProcessSpecs = @(
    [ordered]@{
        role = "owner_api"
        tool = "python"
        arguments = @("-m", "uvicorn", "factory_rfq.api.app:app", "--host", "127.0.0.1", "--port", "$OwnerApiPort")
        port = $OwnerApiPort
        command = "python -m uvicorn factory_rfq.api.app:app --host 127.0.0.1 --port $OwnerApiPort"
        window_style = "Hidden"
        output_log = "validation-owner-api.out.log"
        error_log = "validation-owner-api.err.log"
    }
    [ordered]@{
        role = "trial_worker"
        tool = "python"
        arguments = @("-m", "factory_rfq.trial.worker_cli", "--poll-seconds", "1")
        port = $null
        command = "python -m factory_rfq.trial.worker_cli --poll-seconds 1"
        window_style = "Hidden"
        output_log = "validation-worker.out.log"
        error_log = "validation-worker.err.log"
    }
    [ordered]@{
        role = "demo_api"
        tool = "python"
        arguments = @("-m", "uvicorn", "factory_rfq.demo.app:app", "--host", "0.0.0.0", "--port", "$DemoApiPort")
        port = $DemoApiPort
        command = "python -m uvicorn factory_rfq.demo.app:app --host 0.0.0.0 --port $DemoApiPort"
        window_style = "Hidden"
        output_log = "validation-demo-api.out.log"
        error_log = "validation-demo-api.err.log"
    }
    [ordered]@{
        role = "frontend"
        tool = "node"
        arguments = @("vinext", "dev", "--hostname", "0.0.0.0", "--port", "$FrontendPort")
        port = $FrontendPort
        command = "node vinext dev --hostname 0.0.0.0 --port $FrontendPort"
        window_style = "Hidden"
        output_log = "validation-frontend.out.log"
        error_log = "validation-frontend.err.log"
    }
)

$Plan = [ordered]@{
    mode = "local_validation"
    owner_url = "http://127.0.0.1:$FrontendPort/"
    demo_url = "http://127.0.0.1:$FrontendPort/demo"
    owner_api_url = "http://127.0.0.1:$OwnerApiPort"
    demo_api_url = "http://127.0.0.1:$DemoApiPort"
    state_file = $StateFile
    processes = @($ProcessSpecs | ForEach-Object {
        [ordered]@{
            role = $_.role
            port = $_.port
            command = $_.command
            window_style = $_.window_style
        }
    })
}
if ($PlanOnly) {
    $Plan | ConvertTo-Json -Depth 4
    exit 0
}

function Import-LocalEnvironment {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Missing .env.trial. Copy .env.trial.example to .env.trial and set the owner password/session key."
    }
    Get-Content -LiteralPath $Path | ForEach-Object {
        $Line = $_.Trim()
        if ($Line -and -not $Line.StartsWith("#")) {
            $Parts = $Line.Split("=", 2)
            if ($Parts.Count -eq 2) {
                [Environment]::SetEnvironmentVariable($Parts[0].Trim(), $Parts[1], "Process")
            }
        }
    }
}

function Resolve-CommandPath {
    param([Parameter(Mandatory = $true)]$Command)
    if (
        @($Command.PSObject.Properties.Name) -contains "Source" -and
        $Command.Source
    ) {
        return $Command.Source
    }
    if (@($Command.PSObject.Properties.Name) -contains "FullName" -and $Command.FullName) {
        return $Command.FullName
    }
    throw "Cannot resolve the executable path for $Command."
}

function Add-RequiredCorsOrigins {
    param([Parameter(Mandatory = $true)][string[]]$Origins)
    $Configured = @($env:FACTORY_CORS_ORIGINS -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $env:FACTORY_CORS_ORIGINS = (@($Configured + $Origins) | Select-Object -Unique) -join ","
}

function Normalize-ProcessPathCasing {
    $PathKeys = @(
        [Environment]::GetEnvironmentVariables().Keys |
            Where-Object { $_.ToString().Equals("path", [StringComparison]::OrdinalIgnoreCase) }
    )
    if ($PathKeys.Count -le 1) { return }
    $PathValue = $env:Path
    foreach ($PathKey in $PathKeys) {
        [Environment]::SetEnvironmentVariable([string]$PathKey, $null, "Process")
    }
    [Environment]::SetEnvironmentVariable("Path", $PathValue, "Process")
}

function Remove-LocalDemoApiOverride {
    foreach ($Name in @("NEXT_PUBLIC_FACTORY_DEMO_API_URL", "FACTORY_DEMO_BROWSER_API_URL")) {
        $Value = [Environment]::GetEnvironmentVariable($Name, "Process")
        if ($Value -match '^http://(?:127\.0\.0\.1|localhost)(?::\d+)?/?$') {
            [Environment]::SetEnvironmentVariable($Name, $null, "Process")
        }
    }
}

function Wait-ForValidationRuntime {
    param(
        [Parameter(Mandatory = $true)][hashtable]$ProcessesByRole,
        [Parameter(Mandatory = $true)][int]$TimeoutSeconds
    )

    $Pending = [ordered]@{
        owner_api = "http://127.0.0.1:$OwnerApiPort/health"
        demo_api = "http://127.0.0.1:$DemoApiPort/health"
        frontend = "http://127.0.0.1:$FrontendPort/"
    }
    $Deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ($Pending.Count -gt 0 -and [DateTime]::UtcNow -lt $Deadline) {
        foreach ($Role in @($Pending.Keys)) {
            $Process = $ProcessesByRole[$Role]
            $Process.Refresh()
            if ($Process.HasExited) {
                throw "$Role exited during startup. See .runtime validation logs."
            }
            try {
                $Response = Invoke-WebRequest -Uri $Pending[$Role] -UseBasicParsing -TimeoutSec 2
                if ([int]$Response.StatusCode -ge 200 -and [int]$Response.StatusCode -lt 500) {
                    $Pending.Remove($Role)
                }
            }
            catch {
                # A service can refuse connections while its runtime is still loading.
            }
        }
        if ($Pending.Count -gt 0) { Start-Sleep -Milliseconds 400 }
    }

    $Worker = $ProcessesByRole["trial_worker"]
    $Worker.Refresh()
    if ($Worker.HasExited) { throw "trial_worker exited during startup. See .runtime validation logs." }
    if ($Pending.Count -gt 0) {
        throw "Local validation startup timed out waiting for: $(@($Pending.Keys) -join ', ')."
    }
    Start-Sleep -Milliseconds 750
    foreach ($Role in $ProcessesByRole.Keys) {
        $Process = $ProcessesByRole[$Role]
        $Process.Refresh()
        if ($Process.HasExited) {
            throw "$Role exited immediately after health checks. See .runtime validation logs."
        }
    }
}

Import-LocalEnvironment -Path $EnvironmentFile
Normalize-ProcessPathCasing
if (-not $env:FACTORY_OWNER_PASSWORD -or -not $env:FACTORY_OWNER_SESSION_KEY) {
    throw "FACTORY_OWNER_PASSWORD and FACTORY_OWNER_SESSION_KEY are required."
}

$PythonCommand = Get-Command "python" -ErrorAction SilentlyContinue
$NodeCommand = Get-Command "node" -ErrorAction SilentlyContinue
if (-not $NodeCommand) {
    $NodeCommand = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "OpenAI\Codex\runtimes") -Filter "node.exe" -Recurse -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
}
if (-not $PythonCommand) { throw "Python 3.11 or newer is required." }
if (-not $NodeCommand) { throw "Node.js 22 or newer is required." }

$PythonPath = Resolve-CommandPath -Command $PythonCommand
$NodePath = Resolve-CommandPath -Command $NodeCommand
$NodeVersion = (& $NodePath --version).Trim()
$NodeMajor = [int]($NodeVersion.TrimStart("v").Split(".")[0])
if ($NodeMajor -lt 22) { throw "Node.js 22 or newer is required; found $NodeVersion." }

$NodeBin = Split-Path -Parent $NodePath
$NpmPath = Join-Path $NodeBin "npm.cmd"
$VinextCli = Join-Path $Root "frontend\node_modules\vinext\dist\cli.js"
$env:PYTHONPATH = Join-Path $Root "backend\src"
$env:NEXT_PUBLIC_FACTORY_API_URL = "http://127.0.0.1:$OwnerApiPort"
Add-RequiredCorsOrigins -Origins @(
    "http://127.0.0.1:$FrontendPort",
    "http://localhost:$FrontendPort"
)
if ($PublicApiUrl) {
    $NormalizedPublicApiUrl = $PublicApiUrl.TrimEnd("/")
    $env:NEXT_PUBLIC_FACTORY_DEMO_API_URL = $NormalizedPublicApiUrl
    $env:FACTORY_DEMO_BROWSER_API_URL = $NormalizedPublicApiUrl
}
else {
    Remove-LocalDemoApiOverride
}
$env:FACTORY_DEMO_DATA_DIR = Join-Path $Root "data\demo"

if (-not $SkipInstall) {
    & $PythonPath -m pip install -e "$Root\backend[dev]"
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
        & $PythonPath -m alembic -c backend\alembic.ini upgrade head
        if ($LASTEXITCODE -ne 0) { throw "Database migration failed." }
    }
    finally { Pop-Location }
}

if (-not (Test-Path -LiteralPath $VinextCli)) {
    throw "Frontend dependencies are missing. Run without -SkipInstall once."
}
New-Item -ItemType Directory -Force -Path $RuntimeDirectory | Out-Null
foreach ($ExistingState in @($StateFile, $OtherStateFile)) {
    if (Test-Path -LiteralPath $ExistingState) {
        throw "A local runtime state file already exists at '$ExistingState'. Stop that runtime before starting validation."
    }
}
foreach ($Spec in $ProcessSpecs | Where-Object { $null -ne $_.port }) {
    if (Test-LocalTcpPortInUse -Port $Spec.port) {
        throw "Port $($Spec.port) for $($Spec.role) is already in use. Stop the old local runtime first."
    }
}

$Started = @()
$ProcessesByRole = @{}
try {
    foreach ($Spec in $ProcessSpecs) {
        $Executable = if ($Spec.tool -eq "python") { $PythonPath } else { $NodePath }
        $Arguments = @($Spec.arguments)
        if ($Spec.role -eq "frontend") {
            $QuotedCli = '"' + $VinextCli.Replace('"', '\"') + '"'
            $Arguments[0] = $QuotedCli
        }
        $WorkingDirectory = if ($Spec.role -eq "frontend") { Join-Path $Root "frontend" } else { $Root }
        $Process = Start-Process -FilePath $Executable -ArgumentList $Arguments `
            -WorkingDirectory $WorkingDirectory `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $RuntimeDirectory $Spec.output_log) `
            -RedirectStandardError (Join-Path $RuntimeDirectory $Spec.error_log) `
            -PassThru
        $Started += [pscustomobject]@{ spec = $Spec; process = $Process; executable = $Executable }
        $ProcessesByRole[$Spec.role] = $Process
    }

    $State = [ordered]@{
        schema_version = 2
        mode = "local_validation"
        created_at_utc = [DateTime]::UtcNow.ToString("o")
        root = $Root
        processes = @($Started | ForEach-Object {
            New-ManagedProcessRecord -Role $_.spec.role -Process $_.process -Executable $_.executable
        })
        endpoints = [ordered]@{
            owner = $Plan.owner_url
            demo = $Plan.demo_url
            owner_api = $Plan.owner_api_url
            demo_api = $Plan.demo_api_url
        }
    }
    $State | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $StateFile -Encoding UTF8
    Wait-ForValidationRuntime -ProcessesByRole $ProcessesByRole -TimeoutSeconds $StartupTimeoutSeconds
}
catch {
    foreach ($StartedProcess in $Started) {
        $Process = $StartedProcess.process
        $Process.Refresh()
        if (-not $Process.HasExited) {
            Stop-Process -Id $Process.Id -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
    throw
}

Write-Host "Factory RFQ local validation started."
Write-Host "Owner console: $($Plan.owner_url)"
Write-Host "Customer demo: $($Plan.demo_url)"
Write-Host "Owner API docs: $($Plan.owner_api_url)/docs"
Write-Host "LAN demo: http://<this-computer-ip>:$FrontendPort/demo"
if ($PublicApiUrl) { Write-Host "Public demo API: $($Plan.demo_api_url) -> $PublicApiUrl" }
Write-Host "Stop: powershell -ExecutionPolicy Bypass -File scripts\stop-demo.ps1"
