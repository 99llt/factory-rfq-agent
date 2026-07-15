param(
    [Parameter(Mandatory = $true)]
    [string]$Path
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
Add-Type -AssemblyName System.Runtime.WindowsRuntime

function Await-WinRTResult {
    param(
        [Parameter(Mandatory = $true)]$Operation,
        [Parameter(Mandatory = $true)][Type]$ResultType
    )
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() |
        Where-Object {
            $_.Name -eq "AsTask" -and
            $_.IsGenericMethod -and
            $_.GetParameters().Count -eq 1 -and
            $_.GetGenericArguments().Count -eq 1
        } |
        Select-Object -First 1
    $task = $method.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait()
    return $task.Result
}

function Await-WinRTAction {
    param([Parameter(Mandatory = $true)]$Operation)
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() |
        Where-Object {
            $_.Name -eq "AsTask" -and
            -not $_.IsGenericMethod -and
            $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.FullName -eq "Windows.Foundation.IAsyncAction"
        } |
        Select-Object -First 1
    $task = $method.Invoke($null, @($Operation))
    $task.Wait()
}

function Read-OcrBitmap {
    param(
        [Parameter(Mandatory = $true)]$SoftwareBitmap,
        [Parameter(Mandatory = $true)][int]$PageNumber,
        [Parameter(Mandatory = $true)]$Engine
    )
    $result = Await-WinRTResult `
        ($Engine.RecognizeAsync($SoftwareBitmap)) `
        ([Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime])
    return [PSCustomObject]@{
        page = $PageNumber
        text = (($result.Lines | ForEach-Object { $_.Text }) -join "`n")
    }
}

function Decode-Stream {
    param([Parameter(Mandatory = $true)]$Stream)
    $decoder = Await-WinRTResult `
        ([Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]::CreateAsync($Stream)) `
        ([Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime])
    return Await-WinRTResult `
        ($decoder.GetSoftwareBitmapAsync()) `
        ([Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime])
}

$resolvedPath = [System.IO.Path]::GetFullPath($Path)
if (-not [System.IO.File]::Exists($resolvedPath)) {
    throw "OCR input does not exist."
}
$file = Await-WinRTResult `
    ([Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]::GetFileFromPathAsync($resolvedPath)) `
    ([Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime])
$engine = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    throw "No Windows OCR language is available."
}

$pages = @()
$extension = [System.IO.Path]::GetExtension($resolvedPath).ToLowerInvariant()
if ($extension -eq ".pdf") {
    $document = Await-WinRTResult `
        ([Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]::LoadFromFileAsync($file)) `
        ([Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime])
    if ($document.PageCount -gt 20) {
        throw "PDF page limit exceeded."
    }
    for ($index = 0; $index -lt $document.PageCount; $index++) {
        $pdfPage = $document.GetPage($index)
        $rendered = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]::new()
        try {
            Await-WinRTAction ($pdfPage.RenderToStreamAsync($rendered))
            $rendered.Seek(0)
            $bitmap = Decode-Stream $rendered
            try {
                $pages += Read-OcrBitmap $bitmap ($index + 1) $engine
            }
            finally {
                $bitmap.Dispose()
            }
        }
        finally {
            $rendered.Dispose()
            $pdfPage.Dispose()
        }
    }
}
else {
    $stream = Await-WinRTResult `
        ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) `
        ([Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime])
    try {
        $bitmap = Decode-Stream $stream
        try {
            $pages += Read-OcrBitmap $bitmap 1 $engine
        }
        finally {
            $bitmap.Dispose()
        }
    }
    finally {
        $stream.Dispose()
    }
}

$json = [PSCustomObject]@{
    engine = "windows-media-ocr"
    language = $engine.RecognizerLanguage.LanguageTag
    pages = $pages
} | ConvertTo-Json -Depth 4 -Compress
$bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
[System.Convert]::ToBase64String($bytes)
