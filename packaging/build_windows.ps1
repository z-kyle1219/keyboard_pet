param(
    [ValidateSet("portable", "installer")]
    [string]$Package = "portable"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    uv sync --locked
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
    uv run --with pyinstaller python -m PyInstaller --noconfirm --clean packaging/keyboard-pet.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    if ($Package -eq "installer") {
        $compiler = Get-Command iscc -ErrorAction SilentlyContinue
        $candidate = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
        if (-not $compiler -and (Test-Path $candidate)) { $compiler = @{ Source = $candidate } }
        $candidate = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
        if (-not $compiler -and (Test-Path $candidate)) { $compiler = @{ Source = $candidate } }
        if (-not $compiler) {
            throw "Inno Setup 6 is required. Install it and ensure iscc is on PATH."
        }
        & $compiler.Source packaging/keyboard-pet.iss
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}
