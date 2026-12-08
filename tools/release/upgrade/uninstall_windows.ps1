param(
    [Parameter(Mandatory = $true)][string]$Package
)
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BetaSuite'
$appData = Join-Path $env:LOCALAPPDATA 'BetaSuite'

function Invoke-Native([string]$Path, [string]$Arguments, [bool]$Success) {
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -Wait -PassThru
    if (($process.ExitCode -eq 0) -ne $Success) {
        throw "Unexpected native exit $($process.ExitCode) from $Path with $Arguments"
    }
}

function Get-Uninstaller {
    $entry = Get-ItemProperty $key
    Join-Path $entry.InstallLocation.Trim('"') 'uninstall.exe'
}

foreach ($kind in @('config', 'data', 'cache', 'state', 'library')) {
    if (Test-Path (Join-Path $appData $kind)) { throw 'Early uninstall fixture needs a blank Windows profile' }
}
$uninstaller = Get-Uninstaller
$installation = Split-Path $uninstaller
Invoke-Native $uninstaller "/S /REMOVEAPPDATA _?=$installation" $true
if (Test-Path $key) { throw 'Uninstall before first launch did not finish' }
Write-Host 'uninstall: NSIS removal before the first launch with no profile data passed'
Invoke-Native $Package '/S' $true

$log = Join-Path $appData 'state/logs/uninstall-sentinel.log'
$null = New-Item -ItemType Directory -Force (Split-Path $log)
Set-Content -LiteralPath $log -Value 'keep the partially configured profile'
$uninstaller = Get-Uninstaller
$installation = Split-Path $uninstaller
# Run in place to see the real child exit code for the refusal test.
$arguments = "/S /REMOVEAPPDATA _?=$installation"
Invoke-Native $uninstaller $arguments $false
if (-not (Test-Path $key) -or -not (Test-Path $log)) { throw 'Missing Python lost profile data or installation' }
$broken = Join-Path $appData 'data/runtime/python/broken/python.exe'
$null = New-Item -ItemType Directory -Force (Split-Path $broken)
Set-Content -LiteralPath $broken -Value 'damaged Python fixture'
Invoke-Native $uninstaller $arguments $false
if (-not (Test-Path $key) -or -not (Test-Path $log) -or -not (Test-Path $broken)) {
    throw 'Damaged Python lost profile data or installation'
}
Write-Host 'uninstall: missing and damaged runtime both reported failure and retained data'

Invoke-Native $uninstaller '/S' $true
if ((Test-Path $key) -or -not (Test-Path $log) -or -not (Test-Path $broken)) {
    throw 'Ordinary silent uninstall did not keep app data'
}
Write-Host 'uninstall: plain silent removal retained app data'
Invoke-Native $Package '/S' $true
$uninstaller = Get-Uninstaller
$installation = Split-Path $uninstaller
Invoke-Native $uninstaller "/S /UPDATE /REMOVEAPPDATA _?=$installation" $true
if ((Test-Path $key) -or -not (Test-Path $log) -or -not (Test-Path $broken)) {
    throw 'Update-mode uninstall did not keep app data'
}
Write-Host 'uninstall: update-mode removal ignored the explicit removal switch'
Remove-Item -LiteralPath (Join-Path $appData 'state'), (Join-Path $appData 'data') -Recurse -Force
Invoke-Native $Package '/S' $true
