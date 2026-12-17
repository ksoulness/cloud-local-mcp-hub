#Requires -Version 5.1
<#
.SYNOPSIS
  Mode 2 (Local PC Direct Server + Tailnet) launcher for Windows.

.DESCRIPTION
  Runs gembridge-guard on 127.0.0.1:8789 (or an explicit Tailscale IP) and exposes it
  via Tailscale Serve (Tailnet-private HTTPS) or Tailscale Funnel (public HTTPS for cloud AI connectors).
  Optionally starts the local outbound puller daemon pointing to http://127.0.0.1:8789.

.PARAMETER Mode
  - serve  : Tailnet-private HTTPS only (`https://<machine>.<tailnet>.ts.net`), reachable by your Tailnet devices.
  - funnel : Public HTTPS via Tailscale Funnel (no VPS required; required for cloud AI OAuth/MCP connectors).
  - tailnet-ip : Bind guard directly to this machine's 100.x.y.z Tailnet IP (for a tiny VPS reverse proxy over Tailnet).
#>
param(
    [ValidateSet("serve", "funnel", "tailnet-ip")]
    [string]$Mode = "serve",
    [string]$EnvDir = "$HOME\.cloud-local-hub",
    [int]$GuardPort = 8789,
    [string]$PythonExe = "python",
    [switch]$StartPuller
)

$ErrorActionPreference = "Stop"

$guardEnvFile = Join-Path $EnvDir "guard.env"
$syncEnvFile  = Join-Path $EnvDir "sync.env"

if (-not (Test-Path $guardEnvFile)) {
    Write-Error "Missing $guardEnvFile. Run: clhub init-tokens --out-dir `"$EnvDir`" first."
}

# Load guard.env into current process environment without printing values
Get-Content $guardEnvFile | ForEach-Object {
    $line = $_.Trim()
    if (-not $line -or $line.StartsWith("#") -or ($line -notmatch "=")) { return }
    $parts = $line.Split("=", 2)
    $k = $parts[0].Trim()
    $v = $parts[1].Trim().Trim("'").Trim('"')
    [Environment]::SetEnvironmentVariable($k, $v, "Process")
}

$bindHost = "127.0.0.1"
$allowTailnet = "0"

if ($Mode -eq "tailnet-ip") {
    $tsIp = (& tailscale ip -4 | Select-Object -First 1).Trim()
    if (-not $tsIp) { throw "Could not resolve local Tailscale IPv4 via 'tailscale ip -4'." }
    $bindHost = $tsIp
    $allowTailnet = "1"
    Write-Host "[Mode 2B] Binding guard strictly to Tailnet IP ${bindHost}:${GuardPort}"
} else {
    Write-Host "[Mode 2A] Binding guard strictly to loopback 127.0.0.1:${GuardPort}"
    if ($Mode -eq "serve") {
        & tailscale serve --bg "http://127.0.0.1:${GuardPort}"
        Write-Host "[Tailscale] Enabled Tailnet-private HTTPS via 'tailscale serve'."
    } else {
        & tailscale funnel --bg "http://127.0.0.1:${GuardPort}"
        Write-Host "[Tailscale] Enabled public HTTPS ingress via 'tailscale funnel'."
    }
}

[Environment]::SetEnvironmentVariable("GUARD_BIND_HOST", $bindHost, "Process")
[Environment]::SetEnvironmentVariable("GUARD_BIND_PORT", "$GuardPort", "Process")
[Environment]::SetEnvironmentVariable("GUARD_ALLOW_TAILNET_BIND", $allowTailnet, "Process")

if ($StartPuller) {
    if (-not (Test-Path $syncEnvFile)) {
        Write-Error "Missing $syncEnvFile."
    }
    Start-Process -FilePath $PythonExe -ArgumentList @("-m", "cloud_local_hub.puller", "--env-file", $syncEnvFile, "--daemon") -WindowStyle Hidden
    Write-Host "[Puller] Started background puller daemon."
}

Write-Host "[Guard] Starting cloud_local_hub.guard on ${bindHost}:${GuardPort}..."
& $PythonExe -m cloud_local_hub.guard
