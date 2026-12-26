# Informational: what does Windows do when the driver package is added while its publisher is
# NOT in the TrustedPublisher store (the situation on a user's PC)? Reports whether pnputil
# finishes by itself or waits for the "Windows Security" prompt. Never fails the build.
# Runs last because an unanswered prompt may keep the device-install service busy. ASCII only.
$ErrorActionPreference = 'Continue'
$title = 'Driver install prompt'
$inf = (Resolve-Path (Join-Path $PSScriptRoot '..\driver\win11_x64\skyhdred.inf')).Path
$before = @(Get-Process | Where-Object { $_.MainWindowTitle } | ForEach-Object { $_.Id })

$p = Start-Process -FilePath pnputil.exe -ArgumentList @('/add-driver', "`"$inf`"") -PassThru -WindowStyle Hidden -RedirectStandardOutput "$env:RUNNER_TEMP\probe.out"
$null = $p.Handle
if ($p.WaitForExit(30000)) {
    $out = ((Get-Content "$env:RUNNER_TEMP\probe.out" -Raw) -replace '\s+', ' ').Trim()
    Write-Host "::notice title=$title::untrusted publisher: pnputil /add-driver finished by itself, exit $($p.ExitCode): $out"
    if ($p.ExitCode -eq 0) {
        foreach ($line in (& pnputil.exe /enum-drivers)) {
            if ($line -match '(oem\d+\.inf)') { $oem = $Matches[1]; continue }
            if ($line -match 'skyhdred\.inf\s*$' -and $oem) { & pnputil.exe /delete-driver $oem /force | Out-Null }
        }
    }
    exit 0
}
$new = Get-Process | Where-Object { $_.MainWindowTitle -and ($before -notcontains $_.Id) } | ForEach-Object { "$($_.ProcessName): '$($_.MainWindowTitle)'" }
Write-Host "::notice title=$title::untrusted publisher: pnputil /add-driver was still waiting after 30 s. New windows: $($new -join ' | ')"
try { $p.Kill() } catch { }
Get-Process | Where-Object { $_.MainWindowTitle -and ($before -notcontains $_.Id) -and $_.ProcessName -match 'rundll32|drvinst|newdev' } | Stop-Process -Force -ErrorAction SilentlyContinue
exit 0
