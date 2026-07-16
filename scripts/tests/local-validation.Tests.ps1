$ErrorActionPreference = "Stop"

$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$StartScript = Join-Path $RepositoryRoot "scripts\start-demo.ps1"
$StopScript = Join-Path $RepositoryRoot "scripts\stop-demo.ps1"
$StopTrialScript = Join-Path $RepositoryRoot "scripts\stop-trial.ps1"
$SupervisionScript = Join-Path $RepositoryRoot "scripts\process-supervision.ps1"

Describe "Local validation runtime" {
    It "plans one frontend with both APIs and an independent trial worker" {
        $Command = Get-Command -Name $StartScript
        (@($Command.Parameters.Keys) -contains "PlanOnly") | Should Be $true

        $Output = & powershell -NoProfile -ExecutionPolicy Bypass -File $StartScript `
            -PlanOnly `
            -OwnerApiPort 18000 `
            -DemoApiPort 18010 `
            -FrontendPort 13010 2>&1
        $ExitCode = $LASTEXITCODE

        $ExitCode | Should Be 0
        $Plan = ($Output -join [Environment]::NewLine) | ConvertFrom-Json
        $Plan.mode | Should Be "local_validation"
        @($Plan.processes).Count | Should Be 4
        @($Plan.processes.role) | Should Be @("owner_api", "trial_worker", "demo_api", "frontend")
        @($Plan.processes | Where-Object { $_.role -eq "frontend" }).Count | Should Be 1
        $Plan.owner_url | Should Be "http://127.0.0.1:13010/"
        $Plan.demo_url | Should Be "http://127.0.0.1:13010/demo"
        $Plan.owner_api_url | Should Be "http://127.0.0.1:18000"
        $Plan.demo_api_url | Should Be "http://127.0.0.1:18010"

        $OwnerApi = @($Plan.processes | Where-Object { $_.role -eq "owner_api" })[0]
        $OwnerApi.command | Should Be "python -m uvicorn factory_rfq.api.app:app --host 127.0.0.1 --port 18000"
        $Worker = @($Plan.processes | Where-Object { $_.role -eq "trial_worker" })[0]
        $Worker.command | Should Be "python -m factory_rfq.trial.worker_cli --poll-seconds 1"
        $DemoApi = @($Plan.processes | Where-Object { $_.role -eq "demo_api" })[0]
        $DemoApi.command | Should Be "python -m uvicorn factory_rfq.demo.app:app --host 0.0.0.0 --port 18010"
        $Frontend = @($Plan.processes | Where-Object { $_.role -eq "frontend" })[0]
        $Frontend.command | Should Be "node vinext dev --hostname 0.0.0.0 --port 13010"
        @($Plan.processes | Where-Object { $_.window_style -ne "Hidden" }).Count | Should Be 0
    }

    It "never stops a reused PID and stops the exact managed process" {
        $Command = Get-Command -Name $StopScript
        (@($Command.Parameters.Keys) -contains "StateFile") | Should Be $true

        $StateFile = Join-Path $TestDrive "validation-processes.json"
        $OtherStateFile = Join-Path $TestDrive "other-processes.json"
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
                -StateFile $StateFile `
                -OtherStateFile $OtherStateFile 2>&1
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
                -StateFile $StateFile `
                -OtherStateFile $OtherStateFile 2>&1 | Out-Null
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

    It "uses identity-aware state files for both supported stop commands" {
        foreach ($Script in @($StopScript, $StopTrialScript)) {
            $Command = Get-Command -Name $Script
            (@($Command.Parameters.Keys) -contains "StateFile") | Should Be $true
            (@($Command.Parameters.Keys) -contains "OtherStateFile") | Should Be $true
        }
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
