#requires -Version 5.1
$ErrorActionPreference = "Stop"

$AppName = "VinaLab"
$InstallRoot = Join-Path $env:LOCALAPPDATA $AppName
$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$VersionFile = Join-Path $SourceDir "VERSION"
$Version = "1.2.0"
if (Test-Path $VersionFile) {
    $Version = (Get-Content -Raw -Path $VersionFile).Trim()
}
$ExeSource = Join-Path $SourceDir "VinaLab.exe"
$ExeTarget = Join-Path $InstallRoot "VinaLab.exe"
$ShortcutPath = Join-Path ([Environment]::GetFolderPath("Desktop")) "VinaLab.lnk"
$LegacyRuntime = Join-Path $InstallRoot "VinaLab_runtime"

if (-not (Test-Path $ExeSource)) {
    throw "VinaLab.exe não encontrado ao lado deste instalador."
}

New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
Copy-Item -Force -Path $ExeSource -Destination $ExeTarget

$ProtonationSource = Join-Path $SourceDir "tools\protonation"
if (Test-Path -LiteralPath (Join-Path $ProtonationSource "vinagui-protonation.exe") -PathType Leaf) {
    $ToolsTarget = Join-Path $InstallRoot "tools"
    New-Item -ItemType Directory -Force -Path $ToolsTarget | Out-Null
    Copy-Item -LiteralPath $ProtonationSource -Destination $ToolsTarget -Recurse -Force
}

if (Test-Path $LegacyRuntime) {
    Remove-Item -LiteralPath $LegacyRuntime -Recurse -Force
}

$Shell = New-Object -ComObject WScript.Shell
$Shortcut = $Shell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $ExeTarget
$Shortcut.WorkingDirectory = $InstallRoot
$Shortcut.Description = "VinaLab Light $Version"
$Shortcut.Save()

Write-Host "VinaLab Light $Version instalado em $InstallRoot"
Write-Host "Atalho criado em $ShortcutPath"
