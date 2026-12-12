# Run from a clean Windows client account with original Defender settings.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$meta = Get-Content (Join-Path $PSScriptRoot 'provenance.json') -Raw | ConvertFrom-Json
$path = Join-Path $PSScriptRoot $meta.asset.name
$hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne $meta.asset.sha256) { throw 'The USB installer SHA-256 differs from the manifest' }
$signatures = @(Get-Content (Join-Path $PSScriptRoot 'windows-signatures.json') -Raw | ConvertFrom-Json)
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BetaSuite'
if (Test-Path $key) { throw 'Use a clean Windows client account without an installed BetaSuite' }
if (Test-Path (Join-Path $env:LOCALAPPDATA 'BetaSuite')) { throw 'Use a clean account without a BetaSuite profile' }
$dir = Join-Path $env:TEMP ("BetaSuite-candidate-" + [guid]::NewGuid())
$null = New-Item -Path $dir -ItemType Directory
$installer = Join-Path $dir $meta.asset.name
Copy-Item -LiteralPath $path -Destination $installer
if ((Get-FileHash -LiteralPath $installer).Hash -ne $hash) { throw 'Local installer copy differs from USB' }
# Reproduce the Internet zone of a browser download on a local NTFS copy.
Set-Content -LiteralPath $installer -Stream Zone.Identifier -Value "[ZoneTransfer]`r`nZoneId=3"
Start-Transcript -LiteralPath (Join-Path $dir 'walkthrough.log')
try {
    Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber
    Get-MpComputerStatus | Select-Object AMProductVersion, AntivirusSignatureVersion, AntivirusEnabled, RealTimeProtectionEnabled
    $status = (Get-AuthenticodeSignature -LiteralPath $installer).Status
    Write-Host "Installer SHA-256 $hash; Authenticode $status"
    if ($status -ne 'NotSigned') { throw 'Expected an unsigned candidate' }
    Write-Host "Open this marked installer from Explorer: $installer"
    $prompt = Read-Host 'Record the exact SmartScreen or Defender outcome and whether installation completed'
    Write-Host "Installer outcome: $prompt"
    if (Test-Path $key) {
        $location = (Get-ItemProperty $key).InstallLocation.Trim('"')
        $shell = Join-Path $location 'betasuite.exe'
        $expectedShell = @($signatures | Where-Object { $_.name -eq 'betasuite.exe' })
        $shellHash = (Get-FileHash -LiteralPath $shell -Algorithm SHA256).Hash.ToLowerInvariant()
        $shellStatus = (Get-AuthenticodeSignature -LiteralPath $shell).Status
        Write-Host "Shell SHA-256 $shellHash; Authenticode $shellStatus"
        if ($expectedShell.Count -ne 1 -or $shellHash -ne $expectedShell[0].sha256 -or $shellStatus -ne 'NotSigned') {
            throw 'Installed shell differs from the smoke-tested candidate'
        }
        $setup = Read-Host 'After first run, record CPU/GPU choice, playback/render, shutdown and Defender outcomes'
        Write-Host "First run outcome: $setup"
        $runtime = Join-Path $env:LOCALAPPDATA 'BetaSuite/data/runtime'
        Get-ChildItem -LiteralPath $runtime -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -in ('uv.exe', 'python.exe') } |
            ForEach-Object {
                $digest = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
                $auth = (Get-AuthenticodeSignature -LiteralPath $_.FullName).Status
                Write-Host "$($_.Name) SHA-256 $digest; Authenticode $auth"
            }
    }
} finally {
    Stop-Transcript
    Write-Host "Keep the acceptance transcript private: $dir\walkthrough.log"
}
