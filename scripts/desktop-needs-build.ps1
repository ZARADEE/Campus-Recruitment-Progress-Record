param([Parameter(Mandatory=$true)][string]$ProjectRoot)
$bossExecutable = Join-Path $ProjectRoot 'src-tauri\target\release\campus-job-tracker.exe'
if (-not (Test-Path -LiteralPath $bossExecutable)) { Write-Output '1'; exit }
$bossBuildTime = (Get-Item -LiteralPath $bossExecutable).LastWriteTimeUtc
$bossSourcePaths = @('index.html', 'package.json', 'package-lock.json', 'src', 'scripts\boss_recent_contacts.py', 'src-tauri\src', 'src-tauri\Cargo.toml', 'src-tauri\tauri.conf.json')
foreach ($bossRelativePath in $bossSourcePaths) {
    $bossSource = Join-Path $ProjectRoot $bossRelativePath
    if (Test-Path -LiteralPath $bossSource) {
        if ((Get-Item -LiteralPath $bossSource).PSIsContainer) {
            if (Get-ChildItem -LiteralPath $bossSource -File -Recurse | Where-Object { $_.LastWriteTimeUtc -gt $bossBuildTime } | Select-Object -First 1) { Write-Output '1'; exit }
        } elseif ((Get-Item -LiteralPath $bossSource).LastWriteTimeUtc -gt $bossBuildTime) { Write-Output '1'; exit }
    }
}
Write-Output '0'
