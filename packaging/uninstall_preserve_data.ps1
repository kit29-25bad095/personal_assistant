<#
.SYNOPSIS
    Safe uninstaller for Personal J.A.R.V.I.S. preserving user data by default.
.DESCRIPTION
    Removes application binaries from -InstallDir and optional opt-in Windows Run registration.
    NEVER deletes %LOCALAPPDATA%\PersonalJARVIS user databases, memories, schedules, or audits unless
    both -RemoveUserData and explicit interactive confirmation are provided.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir,
    [string]$UserDataDir = $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "PersonalJARVIS" } else { Join-Path $HOME "AppData\Local\PersonalJARVIS" }),
    [switch]$RemoveUserData,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

# Remove HKCU Run entry if present (safe no-op if absent)
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Test-Path $RunKey) {
    Remove-ItemProperty -Path $RunKey -Name "PersonalJARVIS" -ErrorAction SilentlyContinue
}

if (Test-Path -LiteralPath $InstallDir) {
    Remove-Item -LiteralPath $InstallDir -Recurse -Force
    Write-Host "[Uninstall] Removed application installation directory: $InstallDir"
} else {
    Write-Host "[Uninstall] Install directory not found (already removed): $InstallDir"
}

if ($RemoveUserData) {
    if (-not $Force) {
        $Reply = Read-Host "Type DELETE_USER_DATA to permanently erase memories, databases, and logs in '$UserDataDir'"
        if ($Reply -ne "DELETE_USER_DATA") {
            Write-Host "[Uninstall] User data preserved in: $UserDataDir"
            exit 0
        }
    }
    if (Test-Path -LiteralPath $UserDataDir) {
        Remove-Item -LiteralPath $UserDataDir -Recurse -Force
        Write-Host "[Uninstall] User data removed: $UserDataDir"
    }
} else {
    Write-Host "[Uninstall] User data preserved intact in: $UserDataDir"
}
