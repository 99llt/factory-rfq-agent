$ErrorActionPreference = "Stop"

$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$StartScript = Join-Path $RepositoryRoot "scripts\start-demo.ps1"
$StopScript = Join-Path $RepositoryRoot "scripts\stop-demo.ps1"
$SupervisionScript = Join-Path $RepositoryRoot "scripts\process-supervision.ps1"

Describe "Local validation runtime" {
    It "keeps the standalone demo as the only local launcher" {
        (Test-Path -LiteralPath (Join-Path $RepositoryRoot "scripts\start-trial.ps1")) | Should Be $false
        (Test-Path -LiteralPath (Join-Path $RepositoryRoot "scripts\stop-trial.ps1")) | Should Be $false

        $StartSource = Get-Content -LiteralPath $StartScript -Raw
        $StartSource | Should Match '\.env\.demo'
        $StartSource | Should Not Match '\.env\.trial'
        $StartSource | Should Match 'backend\[dev,cad\]'
    }

    It "plans the customer demo and owner backend as one validation runtime" {
        $Command = Get-Command -Name $StartScript
        (@($Command.Parameters.Keys) -contains "PlanOnly") | Should Be $true
        (@($Command.Parameters.Keys) -contains "OwnerApiPort") | Should Be $true

        $Output = & powershell -NoProfile -ExecutionPolicy Bypass -File $StartScript `
            -PlanOnly `
            -DemoApiPort 18010 `
            -OwnerApiPort 18000 `
            -FrontendPort 13010 2>&1
        $ExitCode = $LASTEXITCODE

        $ExitCode | Should Be 0
        $Plan = ($Output -join [Environment]::NewLine) | ConvertFrom-Json
        $Plan.mode | Should Be "local_validation"
        @($Plan.processes).Count | Should Be 5
        @($Plan.processes.role) | Should Be @("trial_worker", "drawing_worker", "demo_api", "owner_api", "frontend")
        @($Plan.processes | Where-Object { $_.role -eq "frontend" }).Count | Should Be 1
        $Plan.demo_url | Should Be "http://127.0.0.1:13010/demo"
        $Plan.owner_url | Should Be "http://127.0.0.1:13010/owner"
        $Plan.knowledge_url | Should Be "http://127.0.0.1:13010/knowledge"
        $Plan.demo_api_url | Should Be "http://127.0.0.1:18010"
        $Plan.owner_api_url | Should Be "http://127.0.0.1:18000"
        $Plan.usage_url | Should Be "http://127.0.0.1:13010/usage"
        $Plan.browser_api_url | Should Be "http://<browser-host>:18010"

        $Worker = @($Plan.processes | Where-Object { $_.role -eq "trial_worker" })[0]
        $Worker.command | Should Be "python -m factory_rfq.trial.worker_cli --poll-seconds 1"
        $DrawingWorker = @($Plan.processes | Where-Object { $_.role -eq "drawing_worker" })[0]
        $DrawingWorker.command | Should Be "python -m factory_rfq.drawing.worker_cli --poll-seconds 1"
        $DemoApi = @($Plan.processes | Where-Object { $_.role -eq "demo_api" })[0]
        $DemoApi.command | Should Be "python -m uvicorn factory_rfq.demo.app:app --host 0.0.0.0 --port 18010"
        $OwnerApi = @($Plan.processes | Where-Object { $_.role -eq "owner_api" })[0]
        $OwnerApi.command | Should Be "python -m uvicorn factory_rfq.api.app:app --host 127.0.0.1 --port 18000"
        $Frontend = @($Plan.processes | Where-Object { $_.role -eq "frontend" })[0]
        $Frontend.command | Should Be "node vinext dev --hostname 0.0.0.0 --port 13010"
        @($Plan.processes | Where-Object { $_.window_style -ne "Hidden" }).Count | Should Be 0
    }

    It "never stops a reused PID and stops the exact managed process" {
        $Command = Get-Command -Name $StopScript
        (@($Command.Parameters.Keys) -contains "StateFile") | Should Be $true

        $StateFile = Join-Path $TestDrive "validation-processes.json"
        $PowerShellPath = (Get-Process -Id $PID).Path
        $Sleeper = Start-Process -FilePath $PowerShellPath -ArgumentList @(
            "-NoProfile", "-Command", "Start-Sleep -Seconds 60"
        ) -WindowStyle Hidden -PassThru

        try {
            $Sleeper.Refresh()
            $WrongRecord = [ordered]@{
                schema_version = 2
                processes = @([ordered]@{
                    role = "test_process"
                    id = $Sleeper.Id
                    started_at_utc = $Sleeper.StartTime.ToUniversalTime().AddMinutes(-5).ToString("o")
                    executable = $PowerShellPath
                })
            }
            $WrongRecord | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $StateFile -Encoding UTF8

            $WrongOutput = & powershell -NoProfile -ExecutionPolicy Bypass -File $StopScript `
                -StateFile $StateFile 2>&1
            $LASTEXITCODE | Should Be 0
            $Sleeper.Refresh()
            $Sleeper.HasExited | Should Be $false
            ($WrongOutput -join " ") | Should Match "identity"
            (Test-Path -LiteralPath $StateFile) | Should Be $false

            $ExactRecord = [ordered]@{
                schema_version = 2
                processes = @([ordered]@{
                    role = "test_process"
                    id = $Sleeper.Id
                    started_at_utc = $Sleeper.StartTime.ToUniversalTime().ToString("o")
                    executable = $PowerShellPath
                })
            }
            $ExactRecord | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $StateFile -Encoding UTF8

            & powershell -NoProfile -ExecutionPolicy Bypass -File $StopScript `
                -StateFile $StateFile 2>&1 | Out-Null
            $LASTEXITCODE | Should Be 0
            $Sleeper.WaitForExit(5000) | Should Be $true
            (Test-Path -LiteralPath $StateFile) | Should Be $false
        }
        finally {
            if (-not $Sleeper.HasExited) {
                Stop-Process -Id $Sleeper.Id -Force -ErrorAction SilentlyContinue
            }
            Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue
        }
    }

    It "uses an identity-aware state file for the standalone demo" {
        $Command = Get-Command -Name $StopScript
        (@($Command.Parameters.Keys) -contains "StateFile") | Should Be $true
    }

    It "detects an already occupied local service port" {
        . $SupervisionScript
        $Listener = [System.Net.Sockets.TcpListener]::new(
            [System.Net.IPAddress]::Loopback,
            0
        )
        $Listener.Start()
        try {
            $Port = ([System.Net.IPEndPoint]$Listener.LocalEndpoint).Port
            (Test-LocalTcpPortInUse -Port $Port) | Should Be $true
        }
        finally {
            $Listener.Stop()
        }
        (Test-LocalTcpPortInUse -Port $Port) | Should Be $false
    }
}
