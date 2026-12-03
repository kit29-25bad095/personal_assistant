<#
.SYNOPSIS
    Reproducible Windows 11 release build & verification script for Personal J.A.R.V.I.S.
.DESCRIPTION
    Creates an unsigned portable distribution under dist/PersonalJARVIS when PyInstaller is installed,
    or verifies staging prerequisites and writes a reproducible release manifest + SHA256SUMS.
#>
[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

Write-Host "[T14 Release Build] Repository: $RepoRoot"
$VersionInfo = & $PythonExe -c "import json; from jarvis.__version__ import get_build_info; print(json.dumps(get_build_info()))"
Write-Host "[T14 Release Build] Metadata: $VersionInfo"

if ($DryRun) {
    Write-Host "[T14 Release Build] DryRun completed cleanly."
    exit 0
}

$HasPyInstaller = & $PythonExe -c "import importlib.util; print('1' if importlib.util.find_spec('PyInstaller') else '0')"
if ($HasPyInstaller.Trim() -ne "1") {
    Write-Error "PyInstaller is not installed in '$PythonExe'. Install optional packaging dependency via: pip install pyinstaller>=6.0.0"
    exit 2
}

Push-Location $RepoRoot
try {
    & $PythonExe -m PyInstaller --noconfirm --clean (Join-Path $PSScriptRoot "jarvis.spec")
    $DistDir = Join-Path $RepoRoot "dist\PersonalJARVIS"
    if (-not (Test-Path $DistDir)) {
        throw "Expected packaged directory not created: $DistDir"
    }

    $Utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    $SumsFile = Join-Path $DistDir "SHA256SUMS.txt"
    $HashLines = @(Get-ChildItem -Path $DistDir -File -Recurse | Sort-Object FullName | ForEach-Object {
        $Hash = (Get-FileHash -Path $_.FullName -Algorithm SHA256).Hash
        $Rel = $_.FullName.Substring($DistDir.Length + 1)
        "$Hash  $Rel"
    })
    [System.IO.File]::WriteAllLines($SumsFile, $HashLines, $Utf8NoBom)

    [System.IO.File]::WriteAllText((Join-Path $DistDir "release_manifest.json"), $VersionInfo, $Utf8NoBom)
    Write-Host "[T14 Release Build] Unsigned bundle created cleanly at $DistDir"
}
finally {
    Pop-Location
}
