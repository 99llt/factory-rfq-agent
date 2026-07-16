param(
    [switch]$WithWindowsOcr,
    [double]$FailBelowRecall = 0.0
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$arguments = @(
    "-m", "factory_rfq.drawing.evaluation_cli",
    "--dataset-root", (Join-Path $root "data\drawing-evaluation"),
    "--cases", (Join-Path $root "data\drawing-evaluation\cases.jsonl"),
    "--fail-below-recall", $FailBelowRecall.ToString([Globalization.CultureInfo]::InvariantCulture)
)
if ($WithWindowsOcr) {
    $arguments += "--with-windows-ocr"
}

Push-Location (Join-Path $root "backend")
try {
    & python @arguments
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
