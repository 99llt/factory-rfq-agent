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
$EnvironmentFile = Join-Path $Root ".env.demo"
$RuntimeDirectory = Join-Path $Root ".runtime"
$StateFile = Join-Path $RuntimeDirectory "demo-processes.json"
. (Join-Path $PSScriptRoot "process-supervision.ps1")
$BrowserApiUrl = if ($PublicApiUrl) {
    $PublicApiUrl.TrimEnd("/")
}
else {
    "http://<browser-host>:$DemoApiPort"
}

$ServicePorts = @($DemoApiPort, $OwnerApiPort, $FrontendPort)
if (@($ServicePorts | Select-Object -Unique).Count -ne $ServicePorts.Count) {
    throw "Demo API, owner API, and frontend ports must be different."
}

$ProcessSpecs = @(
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
        role = "drawing_worker"
        tool = "python"
        arguments = @("-m", "factory_rfq.drawing.worker_cli", "--poll-seconds", "1")
        port = $null
        command = "python -m factory_rfq.drawing.worker_cli --poll-seconds 1"
        window_style = "Hidden"
        output_log = "validation-drawing-worker.out.log"
        error_log = "validation-drawing-worker.err.log"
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
    demo_url = "http://127.0.0.1:$FrontendPort/demo"
    owner_url = "http://127.0.0.1:$FrontendPort/owner"
    knowledge_url = "http://127.0.0.1:$FrontendPort/knowledge"
    usage_url = "http://127.0.0.1:$FrontendPort/usage"
    demo_api_url = "http://127.0.0.1:$DemoApiPort"
    owner_api_url = "http://127.0.0.1:$OwnerApiPort"
    browser_api_url = $BrowserApiUrl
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
        throw "Missing .env.demo. Copy .env.demo.example to .env.demo and configure the external model API keys."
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

function Assert-ModelProviderReady {
    param(
        [Parameter(Mandatory = $true)][string]$ProviderName,
        [Parameter(Mandatory = $true)][string]$BaseUrl,
        [Parameter(Mandatory = $true)][string]$ApiKey,
        [Parameter(Mandatory = $true)][string]$ModelId
    )

    $ModelsUrl = "$($BaseUrl.TrimEnd('/'))/models"
    try {
        $Response = Invoke-WebRequest -UseBasicParsing -Uri $ModelsUrl -Headers @{
            Authorization = "Bearer $ApiKey"
            Accept = "application/json"
        } -TimeoutSec 15
        $Payload = $Response.Content | ConvertFrom-Json
    }
    catch {
        throw (
            "$ProviderName provider preflight failed at $ModelsUrl. " +
            "The local Worker would appear online but could not call its external model. " +
            "Check network permission, API credentials, and provider availability."
        )
    }
    $AvailableModels = @($Payload.data | ForEach-Object { [string]$_.id })
    if ($ModelId -notin $AvailableModels) {
        throw (
            "$ProviderName model '$ModelId' is not available to the configured account. " +
            "Update .env.demo before starting the local validation runtime."
        )
    }
}

function Wait-ForValidationRuntime {
    param(
        [Parameter(Mandatory = $true)][hashtable]$ProcessesByRole,
        [Parameter(Mandatory = $true)][int]$TimeoutSeconds
    )

    $Pending = [ordered]@{
        demo_api = "http://127.0.0.1:$DemoApiPort/health"
        owner_api = "http://127.0.0.1:$OwnerApiPort/health"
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

    foreach ($WorkerRole in @("trial_worker", "drawing_worker")) {
        $Worker = $ProcessesByRole[$WorkerRole]
        $Worker.Refresh()
        if ($Worker.HasExited) { throw "$WorkerRole exited during startup. See .runtime validation logs." }
    }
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
if (-not $env:FACTORY_DEEPSEEK_API_KEY -or -not $env:FACTORY_DEEPSEEK_MODEL) {
    throw "FACTORY_DEEPSEEK_API_KEY and FACTORY_DEEPSEEK_MODEL are required so text intake cannot silently fall back to local-only handling."
}
if (-not $env:FACTORY_DRAWING_VISION_API_KEY -or -not $env:FACTORY_DRAWING_VISION_MODEL) {
    throw "FACTORY_DRAWING_VISION_API_KEY and FACTORY_DRAWING_VISION_MODEL are required so the standalone demo cannot silently fall back to local-only parsing."
}
if (-not $env:FACTORY_OWNER_PASSWORD -or -not $env:FACTORY_OWNER_SESSION_KEY) {
    throw "FACTORY_OWNER_PASSWORD and FACTORY_OWNER_SESSION_KEY are required for the owner backend."
}
Assert-ModelProviderReady `
    -ProviderName "DeepSeek" `
    -BaseUrl $env:FACTORY_DEEPSEEK_BASE_URL `
    -ApiKey $env:FACTORY_DEEPSEEK_API_KEY `
    -ModelId $env:FACTORY_DEEPSEEK_MODEL
Assert-ModelProviderReady `
    -ProviderName "Drawing vision" `
    -BaseUrl $env:FACTORY_DRAWING_VISION_BASE_URL `
    -ApiKey $env:FACTORY_DRAWING_VISION_API_KEY `
    -ModelId $env:FACTORY_DRAWING_VISION_MODEL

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
$env:FACTORY_DEMO_API_PORT = "$DemoApiPort"
$env:FACTORY_OWNER_API_PORT = "$OwnerApiPort"
$ConfiguredCorsOrigins = @(
    ($env:FACTORY_CORS_ORIGINS -split ",") |
        ForEach-Object { $_.Trim() } |
        Where-Object { $_ }
)
$LocalNetworkCorsOrigins = @(
    [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName()) |
        Where-Object {
            $_.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and
            -not [System.Net.IPAddress]::IsLoopback($_)
        } |
        ForEach-Object { "http://$($_.IPAddressToString):$FrontendPort" }
)
$CorsOrigins = @(
    $ConfiguredCorsOrigins
    "http://127.0.0.1:$FrontendPort"
    "http://localhost:$FrontendPort"
    $LocalNetworkCorsOrigins
)
$env:FACTORY_CORS_ORIGINS = (@($CorsOrigins | Select-Object -Unique) -join ",")
if ($PublicApiUrl) {
    $env:NEXT_PUBLIC_FACTORY_DEMO_API_URL = $BrowserApiUrl
    $env:FACTORY_DEMO_BROWSER_API_URL = $BrowserApiUrl
}
else {
    [Environment]::SetEnvironmentVariable("NEXT_PUBLIC_FACTORY_DEMO_API_URL", $null, "Process")
    [Environment]::SetEnvironmentVariable("FACTORY_DEMO_BROWSER_API_URL", $null, "Process")
}
$env:FACTORY_DEMO_DATA_DIR = Join-Path $Root "data\demo"

if (-not $SkipInstall) {
    & $PythonPath -m pip install -e "$Root\backend[dev,cad]"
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
foreach ($ExistingState in @($StateFile)) {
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
            demo = $Plan.demo_url
            owner = $Plan.owner_url
            knowledge = $Plan.knowledge_url
            usage = $Plan.usage_url
            demo_api = $Plan.demo_api_url
            owner_api = $Plan.owner_api_url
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
Write-Host "Customer demo: $($Plan.demo_url)"
Write-Host "Owner console: $($Plan.owner_url)"
Write-Host "RAG knowledge: $($Plan.knowledge_url)"
Write-Host "Compatibility Token URL: $($Plan.usage_url)"
Write-Host "LAN demo: http://<this-computer-ip>:$FrontendPort/demo"
if ($PublicApiUrl) { Write-Host "Public demo API: $($Plan.demo_api_url) -> $PublicApiUrl" }
Write-Host "Stop: powershell -ExecutionPolicy Bypass -File scripts\stop-demo.ps1"
