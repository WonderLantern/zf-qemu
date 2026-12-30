# SPDX-License-Identifier: GPL-2.0-or-later
<#
.SYNOPSIS
    Nikon Zf C3.01 QEMU Windows wrapper over WSL.

.DESCRIPTION
    Run from anywhere: the repository root is $PSScriptRoot, so this file holds
    no host-specific path. Every Python command runs inside WSL with --cd set
    to the translated repository path so `python3 -m zf_qemu` imports this checkout.

    Actions:
      build    offline QEMU build (tools/build.py)
      verify   source gates: unit tests, C contracts, release scan (tools/check.py)
      plan     validate inputs, print the launch command + manifest; no VM started
      run      QEMU only (python3 -m zf_qemu run); Ctrl+C stops the VM
      web      QEMU + WebUI (python3 -m zf_qemu web); open http://127.0.0.1:<port>/
      demo     offline WebUI demo: synthetic frames and synthetic DCIM capture (no firmware or QEMU)
      help     this text

.EXAMPLE
    .\zf.ps1 build -Jobs 4
    .\zf.ps1 verify
    .\zf.ps1 plan -Config D:\zf-local\config.json
    .\zf.ps1 web -Port 8766
    .\zf.ps1 demo -Port 8766
    .\zf.ps1 run -Config D:\zf-local\config.json -DryRun
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Position = 0)]
    [ValidateSet('build', 'verify', 'plan', 'run', 'web', 'demo', 'help')]
    [string]$Action = 'help',

    [string]$Config = '',
    [string]$Qemu = '',
    [string]$Distro = '',
    [int]$Jobs = 4,
    [int]$Port = 8766,
    [switch]$DryRun,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs = @()
)

$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:WSL_UTF8 = '1'
$wslDistroArgs = @()
if ($Distro) { $wslDistroArgs = @('-d', $Distro) }

function Show-Usage {
    Write-Host @'
Nikon Zf C3.01 QEMU Windows wrapper (Windows -> WSL)

  .\zf.ps1 build   [-Jobs N]                 offline QEMU build (tools/build.py)
  .\zf.ps1 verify                            unit tests + C contracts + release scan
  .\zf.ps1 plan    [-Config PATH] [-Qemu P]  validate inputs, print the launch plan only
  .\zf.ps1 run     [-Config PATH] [-Qemu P]  QEMU only; Ctrl+C stops the VM
  .\zf.ps1 web     [-Config PATH] [-Port N]  QEMU + WebUI on http://127.0.0.1:<port>/
  .\zf.ps1 demo    [-Port N]                 offline WebUI demo (synthetic frames and DCIM capture; no firmware/QEMU)
  .\zf.ps1 help                              this text

  -Config PATH   local JSON configuration (default: ZF_QEMU_CONFIG, then
                 .local\config.json or config.local.json under the repository)
  -Qemu PATH     override the QEMU executable; Windows or WSL path
  -Distro NAME   WSL distribution (default: the configured default distribution)
  -DryRun        print the WSL command instead of running it
  Extra arguments after the action are appended to the Python command.
'@
}

function ConvertTo-WslPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    if ($Path.StartsWith('/')) { return $Path }
    $value = (& wsl.exe @wslDistroArgs --exec wslpath -a -- $Path | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $value.StartsWith('/')) {
        throw "Could not translate path to a WSL path: $Path"
    }
    return $value
}

function Resolve-ConfigPath {
    if ($Config) { return ConvertTo-WslPath $Config }
    if ($env:ZF_QEMU_CONFIG) { return ConvertTo-WslPath $env:ZF_QEMU_CONFIG }
    foreach ($candidate in @((Join-Path $project '.local\config.json'), (Join-Path $project 'config.local.json'))) {
        if (Test-Path -LiteralPath $candidate) { return ConvertTo-WslPath $candidate }
    }
    throw 'No local configuration: pass -Config PATH or set ZF_QEMU_CONFIG (copy config.example.json to a private location).'
}

function Invoke-Python {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $linuxProject = ConvertTo-WslPath $project
    if ($DryRun) {
        $parts = @('wsl.exe') + $wslDistroArgs
        $parts += @('--cd', $linuxProject, '--exec', 'python3')
        $parts += $Arguments
        $quoted = $parts | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
        Write-Host ($quoted -join ' ')
        return
    }
    & wsl.exe @wslDistroArgs --cd $linuxProject --exec python3 @Arguments
    if ($LASTEXITCODE -ne 0) { throw "WSL python3 failed (exit $LASTEXITCODE)" }
}

if ($Action -eq 'help') {
    Show-Usage
    exit 0
}

$linuxConfig = ''
if ($Action -in @('plan', 'run', 'web')) { $linuxConfig = Resolve-ConfigPath }
$linuxQemu = ''
if ($Qemu) { $linuxQemu = ConvertTo-WslPath $Qemu }

$pythonArgs = @()
switch ($Action) {
    'build'  { $pythonArgs = @('tools/build.py', '--jobs', "$Jobs") }
    'verify' { $pythonArgs = @('tools/check.py') }
    'demo'   { $pythonArgs = @('-m', 'zf_qemu', 'web', '--dry-run', '--port', "$Port") }
    'web'    { $pythonArgs = @('-m', 'zf_qemu', 'web', '--config', $linuxConfig, '--port', "$Port") }
    'plan'   { $pythonArgs = @('-m', 'zf_qemu', 'run', '--config', $linuxConfig, '--check-only') }
    'run'    { $pythonArgs = @('-m', 'zf_qemu', 'run', '--config', $linuxConfig) }
}
if ($linuxQemu) { $pythonArgs += @('--qemu', $linuxQemu) }
if ($ExtraArgs.Count -gt 0) { $pythonArgs += $ExtraArgs }

Invoke-Python -Arguments $pythonArgs
