[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$Sha256,
    [string]$DshHome = (Join-Path $env:APPDATA 'dsh-desktop/harness')
)

$ErrorActionPreference = 'Stop'
$archivePath = (Resolve-Path -LiteralPath $Archive).Path
if ((Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash -ne $Sha256) {
    throw 'Runtime archive SHA-256 mismatch.'
}

$root = Join-Path (Resolve-Path -LiteralPath $DshHome).Path 'psy-memory/workbench-runtime/components'
$target = Join-Path $root 'psy-memory-runtime-0.3.11-win-x64'

function Test-Runtime([string]$Directory) {
    return (Test-Path -LiteralPath (Join-Path $Directory 'python/python.exe') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $Directory 'app/scripts/serve_dsh_demo.py') -PathType Leaf)
}

if (Test-Path -LiteralPath $target) {
    $receipt = Join-Path $target 'installed.sha256'
    if ((Test-Runtime $target) -and (Test-Path -LiteralPath $receipt -PathType Leaf) -and
        ((Get-Content -LiteralPath $receipt -Raw).Trim() -eq $Sha256)) {
        Write-Output "Runtime already installed: $target"
        return
    }
    throw "A different or incomplete component already exists at $target."
}

[IO.Directory]::CreateDirectory($root) | Out-Null
$stage = Join-Path $root ('.install-' + [Guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $archivePath -DestinationPath $stage
if (!(Test-Runtime $stage)) { throw "Missing runtime files in $stage." }
Set-Content -LiteralPath (Join-Path $stage 'installed.sha256') -Value $Sha256 -Encoding ascii
[IO.Directory]::Move($stage, $target)
Write-Output "Runtime installed: $target"
