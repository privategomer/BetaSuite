param([Parameter(Mandatory)][string]$TransferDirectory)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

npm --prefix ui ci
if ($LASTEXITCODE -ne 0) { throw 'packaging: npm ci failed' }
Push-Location ui/src-tauri
try {
    rustup toolchain install
    if ($LASTEXITCODE -ne 0) { throw 'packaging: rustup failed' }
} finally { Pop-Location }
$env:CARGO_TARGET_DIR = Join-Path $PWD 'build/installer-target'
function Write-InstallerError($Stage, $Lines) {
    $detail = (($Lines | Select-Object -Last 30) -join "`n").Replace('%', '%25').Replace("`r", '%0D').Replace("`n", '%0A')
    Write-Host "::error title=${Stage}::$detail"
}
function Build-NSIS($Stage) {
    python tools/release/native_packages.py --bundle nsis
    if ($LASTEXITCODE -ne 0) {
        $log = 'build/native-packages/build.log'
        if (Test-Path $log) { Write-InstallerError $Stage (Get-Content -Tail 30 $log) }
        throw $Stage
    }
}
function Test-PythonContract($Pattern) {
    $output = @(python -m unittest discover -s tests -p $Pattern 2>&1)
    $exitCode = $LASTEXITCODE
    $output | ForEach-Object { Write-Host $_ }
    if ($exitCode -ne 0) {
        Write-InstallerError "Python contract failed ($Pattern)" $output
        throw "Python contract failed ($Pattern)"
    }
}
Build-NSIS 'Target NSIS build failed'
$transfer = New-Item -ItemType Directory $TransferDirectory
$packages = @(Get-ChildItem build/installer-target/x86_64-pc-windows-msvc/release/bundle/nsis -Filter *.exe -File)
if ($packages.Count -ne 1) { throw "packaging: expected one NSIS installer, found $($packages.Count)" }
$archive = @(Get-ChildItem build/native-packages/downloads -Filter '*-win64-gpl-*.zip' -File)
if ($archive.Count -ne 1) { throw 'packaging: expected one pinned Windows FFmpeg archive' }
python tools/release/release_artifacts.py stage nsis $packages[0].FullName (Join-Path $transfer.FullName 'release') --ffmpeg-archive $archive[0].FullName
if ($LASTEXITCODE -ne 0) { throw 'packaging: could not stage the final NSIS bytes' }
if ((Get-AuthenticodeSignature $packages[0].FullName).Status -ne 'NotSigned') {
    throw 'packaging: expected an unsigned NSIS candidate'
}
Copy-Item VERSION, tools/release/installer_smoke.py, tools/release/installer_smoke_windows.ps1, tools/release/installer_ci_windows_smoke.ps1 $transfer.FullName
Copy-Item tools/release/upgrade/native_fixture.py, tools/release/upgrade/native_windows.ps1, tools/release/upgrade/uninstall_windows.ps1 $transfer.FullName
Test-PythonContract test_upgrade_recovery.py
Test-PythonContract test_native_packages.py
Test-PythonContract test_uninstall_data.py
$previousDir = New-Item -ItemType Directory (Join-Path $transfer.FullName 'previous')
Remove-Item -LiteralPath $packages[0].FullName
$versionFile = (Resolve-Path VERSION).Path
$versionBytes = [IO.File]::ReadAllBytes($versionFile)
try {
    Set-Content -Path VERSION -Value '0.0.1' -Encoding ascii
    Build-NSIS 'Previous NSIS fixture build failed'
    Copy-Item build/installer-target/x86_64-pc-windows-msvc/release/bundle/nsis/*.exe $previousDir.FullName
} finally {
    [IO.File]::WriteAllBytes($versionFile, $versionBytes)
}
