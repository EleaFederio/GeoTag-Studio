[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$InstallerPath,
    [string]$InstallDirectory = "$env:ProgramFiles\GeoTag Studio"
)

$ErrorActionPreference = "Stop"
$Installer = (Resolve-Path -LiteralPath $InstallerPath).Path
if (-not (Test-Path -LiteralPath $Installer -PathType Leaf)) { throw "Installer does not exist: $Installer" }

Start-Process -FilePath $Installer -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-" -Wait
$App = Join-Path $InstallDirectory "GeoTagStudio.exe"
if (-not (Test-Path -LiteralPath $App -PathType Leaf)) { throw "Installed application was not found at $App" }
$ExifTool = Join-Path $InstallDirectory "_internal\tools\exiftool.exe"
if (-not (Test-Path -LiteralPath $ExifTool -PathType Leaf)) { throw "Bundled ExifTool was not installed." }
$ExifVersion = (& $ExifTool -ver 2>$null | Select-Object -First 1)
if ($LASTEXITCODE -ne 0 -or -not $ExifVersion) { throw "Bundled ExifTool did not run." }

$Process = Start-Process -FilePath $App -WorkingDirectory $InstallDirectory -PassThru
Start-Sleep -Seconds 12
$Process.Refresh()
if ($Process.HasExited) { throw "GeoTag Studio exited during startup (code $($Process.ExitCode))." }
Stop-Process -Id $Process.Id -Force

$Uninstaller = Join-Path $InstallDirectory "unins000.exe"
if (-not (Test-Path -LiteralPath $Uninstaller -PathType Leaf)) { throw "Inno Setup uninstaller was not installed." }
$StartMenuShortcut = Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\GeoTag Studio.lnk"
if (-not (Test-Path -LiteralPath $StartMenuShortcut -PathType Leaf)) { throw "Start Menu shortcut is missing." }
Write-Host "Install/startup smoke check passed. ExifTool $ExifVersion."
Write-Warning "Complete interactive metadata edit, GPS edit, and batch export checks using generated test photos. Do not uninstall until user data preservation has been reviewed."
