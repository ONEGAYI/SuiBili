# One-line Windows installer for agy-bili (Google Antigravity plugin)
# Usage: irm https://raw.githubusercontent.com/HFZL4444/agy-bili/main/install.ps1 | iex

$ErrorActionPreference = "Stop"

$repoUrl = "https://github.com/HFZL4444/agy-bili.git"
$installDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\agy-bili"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "git is required. Install Git for Windows first: https://git-scm.com/download/win"
}

function Find-Python310Plus {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.12", "-3.11", "-3.13", "-3.10", "-3")) {
            try {
                $exe = (& py $v -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null).Trim()
                if ($exe -and (Test-Path $exe)) { return $exe }
            } catch {}
        }
    }
    foreach ($cmd in @("python", "python3")) {
        $c = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($c) {
            try {
                $ok = (& $c.Source -c "import sys; print('OK' if sys.version_info >= (3, 10) else '')" 2>$null).Trim()
                if ($ok -eq "OK") { return $c.Source }
            } catch {}
        }
    }
    throw "Python 3.10+ is required but was not found on PATH."
}

$pyExe = Find-Python310Plus
Write-Host "Using Python: $pyExe" -ForegroundColor Cyan

$tmpClone = Join-Path ([System.IO.Path]::GetTempPath()) ("agy-bili-install-" + [guid]::NewGuid().ToString("N"))
try {
    Write-Host "Cloning agy-bili..." -ForegroundColor Cyan
    & git clone --depth 1 $repoUrl $tmpClone
    if ($LASTEXITCODE -ne 0) { throw "git clone failed." }
    & $pyExe (Join-Path $tmpClone "scripts\install.py") install --python $pyExe --target $installDir
    if ($LASTEXITCODE -ne 0) { throw "agy-bili installation failed." }
} finally {
    if (Test-Path $tmpClone) {
        Remove-Item -Recurse -Force $tmpClone -ErrorAction SilentlyContinue
    }
}

Write-Host "`nDone! Sign in once to unlock full subtitles & latest comments:" -ForegroundColor Green
Write-Host "  $installDir\.venv\Scripts\agy-bili.exe login" -ForegroundColor Yellow
