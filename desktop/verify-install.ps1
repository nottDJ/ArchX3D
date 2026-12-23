#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Verifies the ArchX3D installer's lifecycle on this machine: upgrade (or
    fresh install), first launch, uninstall, reinstall.

.DESCRIPTION
    The installer is per-machine, so every step needs administrator rights;
    that is why this is a script for a person to run and not part of the
    automated checks. It installs silently, starts the installed app, asks its
    backend what version it is and which projects it can see, and writes a
    report. Nothing is taken on trust: each line of the report is something
    this script looked at.

    Your projects are in %LOCALAPPDATA%\ArchX3D\projects and are never
    touched. Their count is taken before and after every step, and a change
    is reported as a failure.

    Run from an elevated PowerShell:

        powershell -ExecutionPolicy Bypass -File .\desktop\verify-install.ps1

.PARAMETER Installer
    The installer to verify. Default: the newest one in the build output.

.PARAMETER SkipUninstall
    Stop after the install and first launch; leave the new version installed.
#>
[CmdletBinding()]
param(
    [string]$Installer,
    [switch]$SkipUninstall
)

$ErrorActionPreference = "Stop"
$DesktopDir = $PSScriptRoot
$Report = Join-Path $DesktopDir "verify-install-report.txt"
$UninstallKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\ArchX3D"
$ProjectsDir = Join-Path $env:LOCALAPPDATA "ArchX3D\projects"
$results = New-Object System.Collections.Generic.List[string]
$failed = 0

function Note($text) { $script:results.Add($text); Write-Host $text }
function Check($name, [bool]$ok, $detail = "") {
    if (-not $ok) { $script:failed++ }
    $mark = if ($ok) { "PASS" } else { "FAIL" }
    $line = "[{0}] {1}" -f $mark, $name
    if ($detail) { $line += "  ($detail)" }
    $script:results.Add($line)
    Write-Host $line -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}
function InstalledVersion {
    $entry = Get-ItemProperty $UninstallKey -ErrorAction SilentlyContinue
    if ($entry) { return $entry.DisplayVersion }
    return $null
}
function InstallDir {
    $entry = Get-ItemProperty $UninstallKey -ErrorAction SilentlyContinue
    if ($entry -and $entry.InstallLocation) { return $entry.InstallLocation.Trim('"') }
    return (Join-Path $env:ProgramFiles "ArchX3D")
}
function ProjectCount {
    if (-not (Test-Path $ProjectsDir)) { return 0 }
    return @(Get-ChildItem $ProjectsDir -Directory | Where-Object {
        Test-Path (Join-Path $_.FullName "manifest.json") }).Count
}
function StartMenuShortcut {
    $roots = @("$env:ProgramData\Microsoft\Windows\Start Menu\Programs",
               "$env:APPDATA\Microsoft\Windows\Start Menu\Programs")
    foreach ($root in $roots) {
        $hit = Get-ChildItem $root -Recurse -Filter "ArchX3D*.lnk" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}
function StopApp {
    Get-Process archx3d-desktop -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Seconds 4
}

# Start the installed app, find the port its backend took, and ask it questions.
function LaunchAndAsk($expectedVersion, $projectsBefore) {
    $exe = Join-Path (InstallDir) "archx3d-desktop.exe"
    Check "installed program exists" (Test-Path $exe) $exe
    if (-not (Test-Path $exe)) { return }

    $app = Start-Process $exe -PassThru
    $backend = $null
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline -and -not $backend) {
        Start-Sleep -Milliseconds 500
        $backend = Get-CimInstance Win32_Process -Filter "Name='archx3d-backend.exe'" |
            Where-Object { $_.ExecutablePath -like "$(InstallDir)*" } | Select-Object -First 1
    }
    Check "backend started by the installed app" ($null -ne $backend)
    if (-not $backend) { StopApp; return }

    $port = $null
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline -and -not $port) {
        Start-Sleep -Milliseconds 500
        $port = (Get-NetTCPConnection -State Listen -OwningProcess $backend.ProcessId `
            -ErrorAction SilentlyContinue | Select-Object -First 1).LocalPort
    }
    Check "backend is listening on a local port" ($null -ne $port) "port $port"
    if ($port) {
        try {
            $health = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 20
            Check "backend reports version $expectedVersion" ($health.version -eq $expectedVersion) $health.version
            $caps = Invoke-RestMethod "http://127.0.0.1:$port/api/capabilities" -TimeoutSec 20
            Check "Blender was found" ([bool]$caps.blender.available) $caps.blender.path
            Check "projects are kept in the user's app-data folder" `
                ($caps.storage.projects -like "$env:LOCALAPPDATA*") $caps.storage.projects
            $list = Invoke-RestMethod "http://127.0.0.1:$port/api/projects" -TimeoutSec 20
            $seen = @($list.projects).Count
            Check "every earlier project is listed by the app" ($seen -ge $projectsBefore) `
                "$seen listed, $projectsBefore on disk before"
        } catch {
            Check "backend answered" $false $_.Exception.Message
        }
    }
    # No console windows: the pipeline's children are started windowless.
    $consoles = @(Get-Process | Where-Object {
        $_.MainWindowHandle -ne 0 -and $_.ProcessName -in @("archx3d-backend", "blender", "conhost") })
    Check "no console window belongs to the app" ($consoles.Count -eq 0)

    StopApp
    $left = @(Get-Process archx3d-backend, blender -ErrorAction SilentlyContinue)
    Check "nothing left running after the app is closed" ($left.Count -eq 0) `
        (($left | ForEach-Object ProcessName) -join ", ")
}

# ---------------------------------------------------------------------------
if (-not $Installer) {
    $Installer = (Get-ChildItem (Join-Path $DesktopDir "src-tauri\target\release\bundle\nsis\*.exe") |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
}
if (-not $Installer -or -not (Test-Path $Installer)) { throw "No installer found. Run desktop\build.ps1 first." }
$target = if ((Split-Path $Installer -Leaf) -match "_(\d+\.\d+\.\d+)_") { $matches[1] } else { "?" }

Note "ArchX3D installer verification - $(Get-Date -Format s)"
Note "Installer: $Installer ($([math]::Round((Get-Item $Installer).Length / 1MB, 1)) MB)"
Note "SHA-256:   $((Get-FileHash $Installer -Algorithm SHA256).Hash)"
$before = InstalledVersion
$projects = ProjectCount
Note "Installed before: $(if ($before) { $before } else { 'nothing (fresh install)' })"
Note "Projects on disk before: $projects"
Note ""

StopApp

Note "--- 1. $(if ($before) { "Upgrade $before -> $target" } else { "Fresh install of $target" })"
$p = Start-Process $Installer -ArgumentList "/S" -Wait -PassThru
Check "installer finished" ($p.ExitCode -eq 0) "exit code $($p.ExitCode)"
Check "Windows lists version $target" ((InstalledVersion) -eq $target) (InstalledVersion)
Check "Start menu entry exists" ($null -ne (StartMenuShortcut)) (StartMenuShortcut)
Check "projects untouched by installing" ((ProjectCount) -eq $projects) "$(ProjectCount) now"

Note ""
Note "--- 2. First launch of the installed app"
LaunchAndAsk $target $projects

if (-not $SkipUninstall) {
    Note ""
    Note "--- 3. Uninstall"
    $uninstaller = Join-Path (InstallDir) "uninstall.exe"
    $dir = InstallDir
    Check "uninstaller exists" (Test-Path $uninstaller)
    if (Test-Path $uninstaller) {
        $p = Start-Process $uninstaller -ArgumentList "/S" -Wait -PassThru
        Start-Sleep -Seconds 6
        Check "uninstaller finished" ($p.ExitCode -eq 0) "exit code $($p.ExitCode)"
        Check "program removed" (-not (Test-Path (Join-Path $dir "archx3d-desktop.exe")))
        Check "no longer listed by Windows" ($null -eq (InstalledVersion))
        Check "Start menu entry removed" ($null -eq (StartMenuShortcut))
        Check "projects survive uninstalling" ((ProjectCount) -eq $projects) "$(ProjectCount) now"
    }

    Note ""
    Note "--- 4. Install again"
    $p = Start-Process $Installer -ArgumentList "/S" -Wait -PassThru
    Check "installer finished" ($p.ExitCode -eq 0) "exit code $($p.ExitCode)"
    Check "Windows lists version $target" ((InstalledVersion) -eq $target) (InstalledVersion)
    LaunchAndAsk $target $projects
}

Note ""
Note $(if ($failed -eq 0) { "RESULT: every check passed." } else { "RESULT: $failed check(s) FAILED." })
$results | Set-Content -Path $Report -Encoding utf8
Write-Host ""
Write-Host "Report written to $Report"
exit $failed
