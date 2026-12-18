<#
.SYNOPSIS
Registers (or uninstalls) a decoupled Windows Scheduled Task to run `cloud_local_hub.puller --daemon`
headlessly via `pythonw.exe`.

.DESCRIPTION
Why Task Scheduler instead of spawning `pythonw.exe` from a terminal / agent session?
Processes started directly inside an IDE, terminal, or AI agent session inherit its job/process tree
and can be silently terminated whenever the host restarts. Running via Task Scheduler decouples the
puller completely, keeps zero console windows (`pythonw.exe`), removes the 72-hour default limit
(`ExecutionTimeLimit = PT0S`), prevents duplicates (`MultipleInstances = IgnoreNew`), and checks
keepalive every 5 minutes in addition to starting at user logon.

.EXAMPLE
.\deploy\windows\install-puller-task.ps1

.EXAMPLE
.\deploy\windows\install-puller-task.ps1 -EnvFile "$HOME\.cloud-local-hub\sync.env" -Interval 30 -CleanLegacyRunKey "CloudLocalHubPuller"

.EXAMPLE
.\deploy\windows\install-puller-task.ps1 -Uninstall
#>

[CmdletBinding()]
param(
    [string]$TaskName = "CloudLocalHubPuller",
    [string]$EnvFile = (Join-Path $HOME ".cloud-local-hub\sync.env"),
    [string]$PythonwPath = "",
    [int]$Interval = 30,
    [string]$CleanLegacyRunKey = "",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[ok] Removed scheduled task '$TaskName'."
    } else {
        Write-Host "[info] Scheduled task '$TaskName' does not exist."
    }
    exit 0
}

$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

if (-not $PythonwPath) {
    $venvPythonw = Join-Path $repoRoot ".venv\Scripts\pythonw.exe"
    if (Test-Path $venvPythonw) {
        $PythonwPath = $venvPythonw
    } else {
        $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
        if ($cmd) {
            $PythonwPath = $cmd.Source
        }
    }
}

if (-not $PythonwPath -or -not (Test-Path $PythonwPath)) {
    throw "Could not locate pythonw.exe. Pass -PythonwPath explicitly or create .venv in '$repoRoot'."
}

$resolvedEnv = [System.IO.Path]::GetFullPath($EnvFile)
if (-not (Test-Path $resolvedEnv)) {
    throw "Env file not found: $resolvedEnv. Run 'clhub setup' first."
}

$safeInterval = [Math]::Max(5, $Interval)
$argString = "-m cloud_local_hub.puller --env-file `"$resolvedEnv`" --daemon --interval $safeInterval"

$action = New-ScheduledTaskAction `
    -Execute $PythonwPath `
    -Argument $argString `
    -WorkingDirectory $repoRoot

$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$triggerKeepalive = New-ScheduledTaskTrigger `
    -Once `
    -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger @($triggerLogon, $triggerKeepalive) `
    -Settings $settings `
    -Principal $principal `
    -Description "Decoupled headless daemon for cloud-local-mcp-hub outbound puller (zero inbound ports)." `
    -Force | Out-Null

if ($CleanLegacyRunKey) {
    $runPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    if (Get-ItemProperty -Path $runPath -Name $CleanLegacyRunKey -ErrorAction SilentlyContinue) {
        Remove-ItemProperty -Path $runPath -Name $CleanLegacyRunKey -ErrorAction SilentlyContinue
        Write-Host "[ok] Removed legacy HKCU Run entry '$CleanLegacyRunKey' to prevent duplicate daemons."
    }
}

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2
$info = Get-ScheduledTaskInfo -TaskName $TaskName
$task = Get-ScheduledTask -TaskName $TaskName

Write-Host "[ok] Scheduled task '$TaskName' registered and started."
Write-Host "     State         : $($task.State)"
Write-Host "     Executable    : $PythonwPath"
Write-Host "     EnvFile       : $resolvedEnv"
Write-Host "     Interval      : ${safeInterval}s"
Write-Host "     LastRunTime   : $($info.LastRunTime)"
Write-Host "     LogFile       : $(Join-Path (Split-Path -Parent $resolvedEnv) 'puller.log')"
