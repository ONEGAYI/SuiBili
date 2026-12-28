# Windows PowerShell 5.1. stdin: JSON array of absolute image names; stdout: one JSON array.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
    $null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapTransform,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
    $language = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new("zh-Hans-CN")
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    if ($null -eq $engine) { exit 3 }
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq "AsTask" -and $_.IsGenericMethod -and
        $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
} catch { exit 3 }

function Wait-WinRT($operation, [type]$resultType) {
    $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}

function Read-Page([string]$path, [double]$zoom = 1.75) {
    $stream = $null
    $bitmap = $null
    try {
        $file = Wait-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-WinRT ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        $decoder = Wait-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $w, $h = $decoder.PixelWidth, $decoder.PixelHeight
        if ($w -eq 0 -or $h -eq 0 -or $w -gt 4096 -or $h -gt 4096) { return @{status="failed"} }
        $limit = [Math]::Min(2560, [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension)
        # Mild enlargement helps small slide labels. At 2x WinRT can split
        # medium-sized CJK glyphs into separate radicals.
        $scale = [Math]::Min($zoom, $limit / [Math]::Max($w, $h))
        $transform = [Windows.Graphics.Imaging.BitmapTransform]::new()
        $transform.ScaledWidth = [Math]::Max(1, [int]($scale * $w))
        $transform.ScaledHeight = [Math]::Max(1, [int]($scale * $h))
        $transform.InterpolationMode = "Cubic"
        $decoded = $decoder.GetSoftwareBitmapAsync("Bgra8", "Premultiplied", $transform, "IgnoreExifOrientation", "DoNotColorManage")
        $bitmap = Wait-WinRT $decoded ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $w, $h = $bitmap.PixelWidth, $bitmap.PixelHeight
        $lines = foreach ($line in $result.Lines) {
            if ($line.Words.Count -eq 0) { continue }
            $x0, $y0, $x1, $y1 = [double]$w, [double]$h, 0.0, 0.0
            foreach ($word in $line.Words) {
                $rect = $word.BoundingRect
                $x0 = [Math]::Min($x0, $rect.X)
                $y0 = [Math]::Min($y0, $rect.Y)
                $x1 = [Math]::Max($x1, $rect.X + $rect.Width)
                $y1 = [Math]::Max($y1, $rect.Y + $rect.Height)
            }
            @{ text=$line.Text; box=@(($x0/$w), ($y0/$h), ($x1/$w), ($y1/$h)) }
        }
        return @{lines=@($lines)}
    } catch { return @{status="failed"} }
    finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}

$paths = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$pages = @(foreach ($path in $paths) {
    $page = Read-Page $path
    # Large headings can disappear at the small-text zoom. Do not mix passes
    # or replace the result of an unreadable file with a blank page.
    if ($null -ne $page.lines -and $page.lines.Count -eq 0) {
        $smaller = Read-Page $path 0.9
        if ($smaller.lines.Count -gt 0) { $page = $smaller }
    }
    $page
})
[Console]::Write((ConvertTo-Json -InputObject $pages -Depth 6 -Compress))
