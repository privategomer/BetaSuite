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

function Invoke-OfflineRollback([string]$Bundle) {
    $command = Join-Path $Bundle 'recover.cmd'
    & $command /quiet
    if ($LASTEXITCODE -eq 0) { throw 'Restoration completed before the previous installer ran' }
    $record = Join-Path (Split-Path $Bundle -Parent) 'transaction.json'
    if ((Get-Content $record -Raw | ConvertFrom-Json).phase -ne 'restoring') {
        throw 'The recovery helper failed before requesting native rollback'
    }
    Invoke-Installer (Join-Path $Bundle 'previous.exe') $true
    if ((Get-ItemProperty $key).DisplayVersion -ne '0.0.1') { throw 'Previous version was not reinstalled' }
    1..2 | ForEach-Object {
        & $command /quiet
        if ($LASTEXITCODE -ne 0) { throw 'Offline restoration failed' }
    }
}

function Assert-Junction([string]$Alias, [string]$TargetPath) {
    python -B -c 'import sys; from pathlib import Path; p, target = map(Path, sys.argv[1:]); assert p.is_junction() and p.resolve(strict=True) == target' $Alias $TargetPath
    if ($LASTEXITCODE -ne 0) { throw "Expected a native junction from $Alias to $TargetPath" }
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
$pinsFile = Join-Path $engine 'assets/setup/runtime.json'
$pins = Get-Content $pinsFile -Raw | ConvertFrom-Json
$version = [version]$pins.python.version
$minor = "$($version.Major).$($version.Minor)"
$junction = Join-Path $managedRoot "cpython-$minor-windows-x86_64-none"
$managed = Join-Path $managedRoot "cpython-$version-windows-x86_64-none"
Copy-Item -LiteralPath $pythonRoot -Destination $managed -Recurse
$python = Join-Path $managed 'python.exe'
$helper = Join-Path $engine 'upgrade.pyz'
& $python $fixture seed $engine
if ($LASTEXITCODE -ne 0) { throw 'Could not seed the scratch profile' }
$checksum = (Get-FileHash -Algorithm SHA256 $Previous).Hash
& $python -I $helper stage nsis --artifact $Previous --sha256 $checksum
if ($LASTEXITCODE -ne 0) { throw 'Could not stage the synthetic previous package' }

$log = Join-Path $env:LOCALAPPDATA 'BetaSuite/state/upgrade/recovery.log'
$logHash = (Get-FileHash -LiteralPath $log).Hash
$outside = Join-Path $env:LOCALAPPDATA 'BetaSuite-external-python-fixture'
Move-Item -LiteralPath $managed -Destination $outside
try {
    $null = New-Item -ItemType Junction -Path $junction -Target $outside
    Assert-Junction $junction $outside
    Invoke-Installer $Target $false
    if ((Get-FileHash -LiteralPath $log).Hash -ne $logHash -or
        (Get-ItemProperty $key).DisplayVersion -ne '0.0.1') {
        throw 'The installer launched Python through an external junction or replaced the old version'
    }
} finally {
    [IO.Directory]::Delete($junction)
    Move-Item -LiteralPath $outside -Destination $managed
}
$null = New-Item -ItemType Junction -Path $junction -Target $managed
Assert-Junction $junction $managed
Write-Host 'upgrade: external interpreter junction refused before running the helper'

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

$venv = Join-Path (Split-Path $managedRoot -Parent) 'venv/fixture-wheel'
$venvWriteTime = (Get-Item -LiteralPath $venv).LastWriteTimeUtc
Invoke-Installer $Target $true
if ((Get-ItemProperty $key).DisplayVersion -ne $expected) { throw 'Upgrade version mismatch' }
$bundle = & $python $fixture installed $engine
if ($LASTEXITCODE -ne 0) { throw 'Installed transaction verification failed' }
if ((Get-Item -LiteralPath $venv).LastWriteTimeUtc -ne $venvWriteTime) { throw 'Matching pins rewrote the venv fixture' }
Assert-Junction $junction $managed
& $python $fixture damage $engine
if ($LASTEXITCODE -ne 0) { throw 'Could not simulate interrupted activation' }
$offline = Join-Path $bundle 'recovery-python/python.exe'
[IO.Directory]::Delete($junction)
Remove-Item -LiteralPath $managed -Recurse -Force
Invoke-OfflineRollback $bundle
& $offline -B $fixture restored $engine
if ($LASTEXITCODE -ne 0) { throw 'Restored profile did not match the original' }

if ((Test-Path -LiteralPath $managed) -or (Get-Item -LiteralPath $venv).LastWriteTimeUtc -ne $venvWriteTime) {
    throw 'Matching-pin rollback wrote to the managed runtime'
}
Write-Host 'upgrade: matching pins preserved the venv and left the Python tree outside the bundle'

# Change the installed fixture pin while reusing the same verified packages.
$priorPatch = "$minor.$($version.Build + 1)"
$pins.python.version = $priorPatch
$pins.python.request = "cpython-$priorPatch"
$pins | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $pinsFile -Encoding utf8NoBOM
$managed = Join-Path $managedRoot "cpython-$priorPatch-windows-x86_64-none"
Copy-Item -LiteralPath $pythonRoot -Destination $managed -Recurse
$python = Join-Path $managed 'python.exe'
$null = New-Item -ItemType Junction -Path $junction -Target $managed
Assert-Junction $junction $managed
Invoke-Installer $Target $true
if ((Get-ItemProperty $key).DisplayVersion -ne $expected) { throw 'Changed-pin upgrade version mismatch' }
$bundle = & $python -B $fixture installed $engine changed-python
if ($LASTEXITCODE -ne 0) { throw 'Changed-pin snapshot verification failed' }
$offline = Join-Path $bundle 'recovery-python/python.exe'
[IO.Directory]::Delete($junction)
Remove-Item -LiteralPath $managed -Recurse -Force
Set-Content -LiteralPath $venv -Value 'interrupted upgrade'
Invoke-OfflineRollback $bundle
& $offline -B $fixture restored $engine changed-python
if ($LASTEXITCODE -ne 0) { throw 'Changed-pin recovery did not restore the original profile' }
Assert-Junction $junction $managed
Write-Host 'upgrade: changed Python pin restored the direct interpreter, junction, and venv offline'

# Exercise uninstall with only the retained recovery interpreter available.
[IO.Directory]::Delete($junction)
Remove-Item -LiteralPath $managed -Recurse -Force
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
