[CmdletBinding()]
param(
    [string]$PythonLauncher = "py.exe",
    [string]$InnoCompiler = "ISCC.exe",
    [string]$Version = "0.1.0"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $ProjectRoot
try {
    $Launcher = Get-Command $PythonLauncher -ErrorAction SilentlyContinue
    if (-not $Launcher) { throw "Python Launcher was not found. Install 64-bit Python 3.12." }
    & $Launcher.Source -3.12 -c "import sys; assert sys.version_info[:2] == (3, 12), sys.version"
    if ($LASTEXITCODE -ne 0) { throw "A working Python 3.12 installation is required for release builds." }
    & $Launcher.Source -3.12 -c "import PyInstaller; print(PyInstaller.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller is missing. Install packaging requirements from requirements-build.txt." }

    & $Launcher.Source -3.12 -m PyInstaller --noconfirm --clean packaging/geotag_studio.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
    & $Launcher.Source -3.12 packaging/verify_distribution.py dist/GeoTagStudio
    if ($LASTEXITCODE -ne 0) { throw "Distribution payload verification failed." }

    $Compiler = Get-Command $InnoCompiler -ErrorAction SilentlyContinue
    if (-not $Compiler) {
        foreach ($Candidate in @(
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
        )) {
            if (Test-Path -LiteralPath $Candidate -PathType Leaf) {
                $InnoCompiler = $Candidate
                break
            }
        }
        $Compiler = Get-Command $InnoCompiler -ErrorAction SilentlyContinue
    }
    if (-not $Compiler) { throw "Inno Setup ISCC.exe was not found. Install Inno Setup 6 before creating the installer." }
    & $Compiler.Source "/DAppVersion=$Version" "/DAppDistDir=$ProjectRoot\dist\GeoTagStudio" installer/GeoTagStudio.iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }
    $Installer = Join-Path $ProjectRoot "dist\GeoTagStudio-Setup.exe"
    if (-not (Test-Path -LiteralPath $Installer -PathType Leaf)) { throw "Installer was not generated at $Installer" }
    Write-Host "Created $Installer"
    Write-Warning "Run packaging/smoke_test_installed.ps1 on a clean Windows machine with no Python installed, then complete the UI acceptance checklist in README.md."
}
finally {
    Pop-Location
}
