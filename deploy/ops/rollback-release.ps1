#Requires -Version 5.1
<#
.SYNOPSIS
Tier 2 zero-DB-loss automated code rollback on Windows ECS (~20-45s maintenance restart).

Restores `server/` (strictly preserving `.env` and `.venv`) and `web-dist/` from a verified
pre-release backup directory. NEVER rolls back PostgreSQL (all migrations obey Expand-Contract).
#>
param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [string]$BackupDir = '',
    [string]$ScheduledTaskName = 'CareerPilot',
    [int]$HealthPort = 443,
    [switch]$DryRun,
    [switch]$SkipServiceRestart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $InstallDir -PathType Container)) {
    throw "InstallDir not found: $InstallDir"
}

$metaPath = Join-Path $InstallDir 'RELEASE_META.json'
if ([string]::IsNullOrWhiteSpace($BackupDir) -and (Test-Path -LiteralPath $metaPath -PathType Leaf)) {
    $meta = Get-Content -LiteralPath $metaPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $BackupDir = [string]$meta.previous_backup_dir
}

if ([string]::IsNullOrWhiteSpace($BackupDir) -or -not (Test-Path -LiteralPath $BackupDir -PathType Container)) {
    throw "BackupDir not found or unspecified: '$BackupDir'"
}

$bakServer = Join-Path $BackupDir 'server'
$bakWeb = Join-Path $BackupDir 'web-dist'
if (-not (Test-Path -LiteralPath $bakServer -PathType Container)) {
    throw "Backup server directory missing: $bakServer"
}
if (-not (Test-Path -LiteralPath (Join-Path $bakWeb 'index.html') -PathType Leaf)) {
    throw "Backup web-dist/index.html missing: $bakWeb"
}

if ($DryRun) {
    Write-Output "ROLLBACK_DRY_RUN=OK"
    Write-Output "INSTALL_DIR=$InstallDir"
    Write-Output "BACKUP_DIR=$BackupDir"
    Write-Output "PRESERVE=.env,.venv,DATABASE_UNTOUCHED"
    exit 0
}

$stopScript = Join-Path $InstallDir 'deploy-windows\stop.ps1'
if (-not $SkipServiceRestart -and (Test-Path -LiteralPath $stopScript -PathType Leaf)) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $stopScript
    if ($LASTEXITCODE -ne 0) {
        throw "stop.ps1 failed with exit code $LASTEXITCODE"
    }
}

$dstServer = Join-Path $InstallDir 'server'
New-Item -ItemType Directory -Force -Path $dstServer | Out-Null
foreach ($item in Get-ChildItem -LiteralPath $dstServer -Force) {
    if ($item.Name -in @('.env', '.venv', 'logs')) { continue }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}
foreach ($item in Get-ChildItem -LiteralPath $bakServer -Force) {
    if ($item.Name -in @('.env', '.venv', 'logs')) { continue }
    Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $dstServer $item.Name) -Recurse -Force
}

$dstWeb = Join-Path $InstallDir 'web-dist'
if (Test-Path -LiteralPath $dstWeb) {
    Remove-Item -LiteralPath $dstWeb -Recurse -Force
}
Copy-Item -LiteralPath $bakWeb -Destination $dstWeb -Recurse -Force

if (-not $SkipServiceRestart) {
    & schtasks.exe /run /tn $ScheduledTaskName | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to restart scheduled task $ScheduledTaskName (exit=$LASTEXITCODE)"
    }
    $ok = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 2
        try {
            $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$HealthPort/healthz" -TimeoutSec 3
            if ($resp.StatusCode -eq 200) {
                $ok = $true
                break
            }
        } catch { }
    }
    if (-not $ok) {
        throw "Health check failed after rollback on port $HealthPort"
    }
}

Write-Output "ROLLBACK_OK=TRUE"
Write-Output "RESTORED_FROM=$BackupDir"
