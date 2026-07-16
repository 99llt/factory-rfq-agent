Set-StrictMode -Version Latest

function Test-LocalTcpPortInUse {
    param(
        [Parameter(Mandatory = $true)]
        [ValidateRange(1, 65535)]
        [int]$Port,
        [ValidateRange(50, 5000)]
        [int]$TimeoutMilliseconds = 300
    )

    $Client = [System.Net.Sockets.TcpClient]::new()
    try {
        $Connection = $Client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $Connection.AsyncWaitHandle.WaitOne($TimeoutMilliseconds)) { return $false }
        $Client.EndConnect($Connection)
        return $true
    }
    catch {
        return $false
    }
    finally {
        $Client.Dispose()
    }
}

function Get-ManagedProcessIdsFromStateFile {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) { return @() }
    try {
        $State = Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json
    }
    catch {
        throw "Cannot read process state file '$Path': $($_.Exception.Message)"
    }

    $HasSchemaVersion = @($State.PSObject.Properties.Name) -contains "schema_version"
    if ($HasSchemaVersion -and $State.schema_version -eq 2 -and $State.processes) {
        return @($State.processes | ForEach-Object { [int]$_.id })
    }

    return @($State.PSObject.Properties | ForEach-Object {
        if ($_.Value -is [ValueType] -and $_.Value) { [int]$_.Value }
    })
}

function New-ManagedProcessRecord {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process,
        [Parameter(Mandatory = $true)][string]$Executable
    )

    $Process.Refresh()
    return [ordered]@{
        role = $Role
        id = $Process.Id
        started_at_utc = $Process.StartTime.ToUniversalTime().ToString("o")
        executable = [System.IO.Path]::GetFullPath($Executable)
    }
}

function Test-ManagedProcessIdentity {
    param(
        [Parameter(Mandatory = $true)]$Record,
        [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process
    )

    if (-not $Record.started_at_utc -or -not $Record.executable) { return $false }
    try {
        $ExpectedStart = [DateTimeOffset]::Parse([string]$Record.started_at_utc).UtcDateTime
        $ActualStart = $Process.StartTime.ToUniversalTime()
        $StartDifference = [Math]::Abs(($ActualStart - $ExpectedStart).TotalSeconds)
        $ExpectedExecutable = [System.IO.Path]::GetFullPath([string]$Record.executable)
        $ActualExecutable = [System.IO.Path]::GetFullPath($Process.Path)
    }
    catch {
        return $false
    }

    return $StartDifference -le 1 -and
        $ExpectedExecutable.Equals($ActualExecutable, [StringComparison]::OrdinalIgnoreCase)
}

function Stop-ManagedProcessRecord {
    param(
        [Parameter(Mandatory = $true)]$Record,
        [int[]]$ProtectedProcessIds = @()
    )

    $ProcessId = [int]$Record.id
    if ($ProtectedProcessIds -contains $ProcessId) {
        Write-Host "Leaving shared process $ProcessId ($($Record.role)) running; another state file owns it."
        return "protected"
    }

    $Process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $Process) { return "absent" }
    if (-not (Test-ManagedProcessIdentity -Record $Record -Process $Process)) {
        Write-Warning "Process $ProcessId ($($Record.role)) has an identity mismatch and was not stopped."
        return "identity_mismatch"
    }

    Stop-Process -Id $ProcessId -ErrorAction Stop
    return "stopped"
}

function Convert-LegacyProcessState {
    param([Parameter(Mandatory = $true)]$State)

    $Records = @()
    foreach ($Property in $State.PSObject.Properties) {
        if ($Property.Value -is [ValueType] -and $Property.Value) {
            $Records += [ordered]@{
                role = [string]$Property.Name
                id = [int]$Property.Value
                started_at_utc = $null
                executable = $null
            }
        }
    }
    return $Records
}
