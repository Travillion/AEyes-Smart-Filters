[CmdletBinding()]
param(
    [switch]$Preflight,
    [string]$Movie,
    [string]$ScratchParent = $env:LOCALAPPDATA,
    [switch]$Smoke
)
$ErrorActionPreference = 'Stop'
$python = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$arguments = @('-I', '-B', (Join-Path $PSScriptRoot 'qualify_project.py'))
if ($ScratchParent) {
    $arguments += @('--scratch-parent', (Resolve-Path -LiteralPath $ScratchParent).ProviderPath)
}
if ($Preflight) { $arguments += '--preflight' }
if ($Smoke) { $arguments += '--smoke' }
if ($Movie) { $arguments += @('--movie', $Movie) }
& $python @arguments
exit $LASTEXITCODE
