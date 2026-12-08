param([Parameter(Mandatory)][string]$TransferDirectory)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Set-Location $TransferDirectory
$metadata = Get-Content release/provenance.json -Raw | ConvertFrom-Json
$package = Get-Item (Join-Path release $metadata.asset.name)
$expected = $metadata.asset.sha256
$actual = (Get-FileHash -Algorithm SHA256 $package.FullName).Hash
if ($actual -ne $expected) { throw 'packaging: NSIS SHA-256 differs from the build' }
$version = (Get-Content VERSION -Raw).Trim()
Write-Host "packaging: $($package.Name), SHA-256 $actual, expected version $version"
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BetaSuite'
if (Test-Path $key) { throw 'packaging: BetaSuite was already registered before install' }
$install = Start-Process -FilePath $package.FullName -ArgumentList '/S' -PassThru
if (-not $install.WaitForExit(240000)) {
    throw 'packaging: NSIS did not finish in four minutes'
}
if ($install.ExitCode -ne 0) { throw "packaging: NSIS exit $($install.ExitCode)" }
$entry = Get-ItemProperty $key
if ($entry.DisplayVersion -ne $version) {
    throw "packaging: NSIS registered version $($entry.DisplayVersion), expected $version"
}
$directory = $entry.InstallLocation.Trim('"')
$binary = Join-Path $directory 'betasuite.exe'
$signatures = foreach ($file in @($package.FullName, $binary)) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file
    if ($signature.Status -ne 'NotSigned') { throw "packaging: expected unsigned file: $file" }
    @{
        name = Split-Path -Leaf $file
        sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()
        authenticode = $signature.Status.ToString()
    }
}
ConvertTo-Json -InputObject @($signatures) | Set-Content -Encoding utf8 release/windows-signatures.json
$signatures | ForEach-Object { Write-Host "packaging: $($_.name) $($_.authenticode) SHA-256 $($_.sha256)" }
if (-not (Test-Path (Join-Path $directory 'uninstall.exe') -PathType Leaf)) {
    throw 'packaging: NSIS did not register an uninstaller'
}
$machine = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture
if ($machine -ne 'X64') { throw "packaging: expected x64 Windows, got $machine" }
try {
    .\uninstall_windows.ps1 $package.FullName
    python installer_smoke.py $binary (Join-Path $directory 'engine') $version --upgrade-kind nsis --windows-uninstall 2>&1 |
        Tee-Object -Variable output | ForEach-Object { Write-Host $_ }
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) { throw "Installed app fixture exited $exitCode`n$($output | Select-Object -Last 24 | Out-String)" }
} catch {
    $log = Join-Path $env:LOCALAPPDATA 'BetaSuite-uninstall/removal.log'
    $output = @($_.Exception.Message)
    if (Test-Path $log) { $output += Get-Content -Tail 12 $log }
    $detail = ($output -join "`n").Replace('%', '%25').Replace("`r", '%0D').Replace("`n", '%0A')
    Write-Host "::error title=Windows NSIS removal fixture::$detail"
    throw
}
$previous = @(Get-ChildItem previous -Filter *.exe -File)
if ($previous.Count -ne 1) { throw 'expected one prior NSIS fixture' }
try {
    .\native_windows.ps1 $package.FullName $previous[0].FullName
} catch {
    $log = Join-Path $env:LOCALAPPDATA 'BetaSuite/state/upgrade/recovery.log'
    $output = @($_.Exception.Message)
    if (Test-Path $log) { $output += Get-Content -Tail 20 $log }
    $detail = ($output -join "`n").Replace('%', '%25').Replace("`r", '%0D').Replace("`n", '%0A')
    Write-Host "::error title=Native Windows upgrade fixture::$detail"
    throw
}
