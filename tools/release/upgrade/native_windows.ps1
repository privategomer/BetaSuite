param(
    [Parameter(Mandatory = $true)][string]$Target,
    [Parameter(Mandatory = $true)][string]$Previous
)
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BetaSuite'
$fixture = Join-Path $PSScriptRoot 'native_fixture.py'

function Invoke-Installer([string]$Path, [bool]$ShouldSucceed) {
    $process = Start-Process -FilePath $Path -ArgumentList '/S' -PassThru
    if (-not $process.WaitForExit(240000)) {
        throw 'NSIS did not finish in four minutes'
    }
    if (($process.ExitCode -eq 0) -ne $ShouldSucceed) {
        throw "Unexpected NSIS exit $($process.ExitCode) from $Path"
    }
}

$expected = (Get-Content (Join-Path $PSScriptRoot 'VERSION') -Raw).Trim()
if (Test-Path $key) {
    $entry = Get-ItemProperty $key
    $uninstall = Join-Path $entry.InstallLocation.Trim('"') 'uninstall.exe'
    $process = Start-Process -FilePath $uninstall -ArgumentList '/S' -Wait -PassThru
    if ($process.ExitCode -ne 0 -or (Test-Path $key)) {
        throw 'Could not remove the clean-install fixture'
    }
}

Invoke-Installer $Previous $true
$entry = Get-ItemProperty $key
if ($entry.DisplayVersion -ne '0.0.1') {
    throw 'Wrong previous installer version'
}
$installation = $entry.InstallLocation.Trim('"')
$engine = Join-Path $installation 'engine'
$pythonRoot = python -c 'import sys; sys.stdout.write(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the synthetic managed Python' }
$managedRoot = Join-Path $env:LOCALAPPDATA 'BetaSuite/data/runtime/python'
$null = New-Item -ItemType Directory -Force $managedRoot
$managed = Join-Path $managedRoot 'fixture'
Copy-Item -LiteralPath $pythonRoot -Destination $managed -Recurse
$python = Join-Path $managed 'python.exe'
$helper = Join-Path $engine 'upgrade.pyz'
& $python $fixture seed $engine
if ($LASTEXITCODE -ne 0) { throw 'Could not seed the scratch profile' }
$checksum = (Get-FileHash -Algorithm SHA256 $Previous).Hash
& $python -I $helper stage nsis --artifact $Previous --sha256 $checksum
if ($LASTEXITCODE -ne 0) { throw 'Could not stage the synthetic previous package' }

$binary = Join-Path $installation 'betasuite.exe'
$held = [IO.File]::Open($binary, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::None)
try {
    Invoke-Installer $Target $false
    if ((Get-ItemProperty $key).DisplayVersion -ne '0.0.1') {
        throw 'The installer recorded an upgrade while the executable was held'
    }
} finally {
    $held.Dispose()
}

Invoke-Installer $Target $true
if ((Get-ItemProperty $key).DisplayVersion -ne $expected) { throw 'Upgrade version mismatch' }
$bundle = & $python $fixture installed $engine
if ($LASTEXITCODE -ne 0) { throw 'Installed transaction verification failed' }
& $python $fixture damage $engine
if ($LASTEXITCODE -ne 0) { throw 'Could not simulate interrupted activation' }
$offline = Join-Path $bundle 'recovery-python/python.exe'
$recovery = Join-Path $bundle 'recover.cmd'
Remove-Item -LiteralPath $managed -Recurse -Force
& $recovery /quiet
if ($LASTEXITCODE -eq 0) { throw 'Restoration completed before the previous installer ran' }
$record = Join-Path (Split-Path $bundle -Parent) 'transaction.json'
if ((Get-Content $record -Raw | ConvertFrom-Json).phase -ne 'restoring') {
    throw 'The recovery helper failed before requesting native rollback'
}
Invoke-Installer (Join-Path $bundle 'previous.exe') $true
if ((Get-ItemProperty $key).DisplayVersion -ne '0.0.1') { throw 'Previous version was not reinstalled' }
1..2 | ForEach-Object {
    & $recovery /quiet
    if ($LASTEXITCODE -ne 0) { throw 'Offline restoration failed' }
}
& $offline -B $fixture restored $engine
if ($LASTEXITCODE -ne 0) { throw 'Restored profile did not match the original' }

# Matching pins leave the managed runtime in place, outside the recovery snapshot.
# The interpreter removed before rollback must stay absent for the cleanup fallback.
if ((Test-Path -LiteralPath $managed) -or -not (Test-Path -LiteralPath $offline -PathType Leaf)) {
    throw 'Rollback did not leave only the retained recovery interpreter available'
}
$uninstall = Join-Path $installation 'uninstall.exe'
$settings = Join-Path $env:LOCALAPPDATA 'BetaSuite/config/betaconfig_local.py'
$retry = Join-Path $env:LOCALAPPDATA 'BetaSuite-uninstall/cleanup-python/python.exe'
$held = [IO.File]::Open($settings, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
try {
    $process = Start-Process -FilePath $uninstall -ArgumentList "/S /REMOVEAPPDATA _?=$installation" -Wait -PassThru
    if ($process.ExitCode -eq 0 -or -not (Test-Path $key) -or -not (Test-Path $retry) -or (Test-Path $offline)) {
        throw 'A locked settings file did not retain a retry interpreter after runtime removal'
    }
} finally {
    $held.Dispose()
}
$process = Start-Process -FilePath $uninstall -ArgumentList "/S /REMOVEAPPDATA _?=$installation" -Wait -PassThru
$profileData = Join-Path $env:LOCALAPPDATA 'BetaSuite/data'
if ($process.ExitCode -ne 0 -or (Test-Path $key) -or
    (Test-Path (Join-Path $profileData 'catalog.sqlite')) -or (Test-Path $settings) -or (Test-Path $retry)) {
    throw 'The staged interpreter did not complete uninstall data cleanup on retry'
}
Write-Host 'uninstall: recovery Python started app data cleanup and an independent copy completed it on retry'
