param(
    [string]$AdbPath = '',
    [string]$Serial = '',
    [string]$ResumeDirectory = '',
    [switch]$ListOnly
)
$ErrorActionPreference = 'Stop'
$bossProjectRoot = Split-Path $PSScriptRoot -Parent
$bossDatabase = Join-Path $bossProjectRoot 'data\career.sqlite'
if (-not (Test-Path -LiteralPath $bossDatabase)) {
    throw 'Open the desktop app once to initialise data/career.sqlite.'
}
$bossPython = Get-Command python -ErrorAction SilentlyContinue
$bossPrefix = @()
if (-not $bossPython) {
    $bossPython = Get-Command py -ErrorAction SilentlyContinue
    $bossPrefix = @('-3')
}
if (-not $bossPython) { throw 'Install Python 3 and add it to PATH.' }
$bossArguments = @((Join-Path $PSScriptRoot 'boss_recent_contacts.py'), '--database', $bossDatabase)
if ($AdbPath) { $bossArguments += @('--adb', $AdbPath) }
if ($Serial) { $bossArguments += @('--serial', $Serial) }
if ($ResumeDirectory) { $bossArguments += @('--resume', '--output', $ResumeDirectory) }
if ($ListOnly) { $bossArguments += '--list-only' }
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -LiteralPath $bossProjectRoot
& $bossPython.Source @bossPrefix @bossArguments
exit $LASTEXITCODE
