# Real install / run / uninstall test of the Inno Setup installer on a CI machine.
#   -Mode AllUsers    : administrative install (Program Files, HKLM 64-bit) with the driver component
#   -Mode CurrentUser : per-user install (LocalAppData\Programs, HKCU) without the driver
# ASCII only (PS 5.1 safe).
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][ValidateSet('AllUsers', 'CurrentUser')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Media = '',
    [string]$OutDir = 'ci_out'
)
$ErrorActionPreference = 'Stop'
$AppName = 'SKYTV HD RED Studio'
$ExeName = 'SkyTvHdRedStudio.exe'
$UninstSub = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F4C7B2E-5D91-4A3E-B8C2-7190E4A5D312}_is1'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
$Installer = (Resolve-Path $Installer).Path

function Fail([string]$msg) {
    $m = $msg.Replace('%', '%25').Replace("`r", '').Replace("`n", '%0A')
    Write-Host "::error title=Install test ($Mode)::$m"
    exit 1
}
function Note([string]$msg) { Write-Host "::notice title=Install test ($Mode)::$msg" }
function Run-Wait([string]$file, [string[]]$argList, [int]$timeoutSec = 600) {
    $p = Start-Process -FilePath $file -ArgumentList $argList -PassThru
    $null = $p.Handle   # without this ExitCode stays empty after the process has ended
    if (-not $p.WaitForExit($timeoutSec * 1000)) {
        try { $p.Kill() } catch { }
        return -999
    }
    return $p.ExitCode
}
function Driver-Listed { return [bool]((& pnputil.exe /enum-drivers) -match 'skyhdred\.inf') }
function Open-Windows {
    return (Get-Process | Where-Object { $_.MainWindowTitle } | ForEach-Object { "$($_.ProcessName): $($_.MainWindowTitle)" }) -join ' | '
}

if ($Mode -eq 'AllUsers') {
    $scope = '/ALLUSERS'; $type = 'full'; $hive = 'HKLM:'
    $appDir = Join-Path $env:ProgramFiles $AppName
} else {
    $scope = '/CURRENTUSER'; $type = 'app_only'; $hive = 'HKCU:'
    $appDir = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
}
$exe = Join-Path $appDir $ExeName
$regPath = "$hive\$UninstSub"
$log = Join-Path $OutDir "install_$Mode.log"

# ---- driver publisher ------------------------------------------------------------------------
# The catalog is signed by the manufacturer, not by Microsoft's WHQL publisher, so Windows shows
# a "Windows Security" prompt on install. Nobody can click it here: trust the publisher first,
# which is what a user does by choosing [Install] on that prompt.
$publisher = $null
if ($Mode -eq 'AllUsers') {
    $cat = Join-Path $PSScriptRoot '..\driver\win11_x64\amd64\skytvhdred.cat'
    $sig = Get-AuthenticodeSignature -LiteralPath $cat
    $publisher = $sig.SignerCertificate
    if ($sig.Status -ne 'Valid' -or -not $publisher) { Fail "driver catalog signature status: $($sig.Status)" }
    Note "driver catalog signer: $($publisher.Subject) (issued by $($publisher.Issuer); valid $($publisher.NotBefore.ToString('yyyy-MM-dd')) to $($publisher.NotAfter.ToString('yyyy-MM-dd'))); status $($sig.Status). Added to TrustedPublisher for this test."
    $store = New-Object System.Security.Cryptography.X509Certificates.X509Store('TrustedPublisher', 'LocalMachine')
    $store.Open('ReadWrite'); $store.Add($publisher); $store.Close()
}

# ---- install -------------------------------------------------------------------------------
$code = Run-Wait $Installer @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', $scope, "/TYPE=$type", "/LOG=`"$log`"")
if ($code -ne 0) {
    $tail = if (Test-Path $log) { (Get-Content $log -Tail 8) -join "`n" } else { '(no log)' }
    $what = if ($code -eq -999) { 'Setup did not finish within 10 minutes' } else { "Setup exit code $code" }
    Fail "$what. Open windows: $(Open-Windows)`n$tail"
}
if (-not (Test-Path -LiteralPath $exe)) { Fail "not installed where expected: $exe" }
$reg = Get-ItemProperty -LiteralPath $regPath -ErrorAction SilentlyContinue
if (-not $reg) { Fail "uninstall entry missing: $regPath" }
if ($reg.DisplayVersion -ne $Version) { Fail "DisplayVersion '$($reg.DisplayVersion)' != '$Version'" }
if ($Mode -eq 'AllUsers' -and (Test-Path "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\{8F4C7B2E-5D91-4A3E-B8C2-7190E4A5D312}_is1")) {
    Fail 'uninstall entry was written to the 32-bit registry view'
}
$fileVer = (Get-Item -LiteralPath $Installer).VersionInfo.FileVersion
Note "installed to '$appDir', DisplayName='$($reg.DisplayName)', DisplayVersion=$($reg.DisplayVersion), setup FileVersion=$fileVer"

# ---- driver component -----------------------------------------------------------------------
$resultFile = Join-Path $appDir 'driver\last_install_result.txt'
if ($Mode -eq 'AllUsers') {
    if (-not (Test-Path -LiteralPath $resultFile)) { Fail 'the driver component was selected but Setup did not run the driver installation' }
    $drvCode = (Get-Content -LiteralPath $resultFile -Raw).Trim()
    $listed = Driver-Listed
    if ($drvCode -ne '0' -or -not $listed) {
        $diag = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $appDir 'driver\Install-SkyTvDriver.ps1') -Action Install 2>&1 | Out-String
        Fail "driver installation exit code '$drvCode', in driver store: $listed`n$diag"
    }
    Note "driver package staged by Setup (exit code 0, pnputil lists skyhdred.inf)"
} elseif (Test-Path -LiteralPath $resultFile) {
    Fail 'driver installation ran although /TYPE=app_only was requested'
}

# ---- the installed program works ------------------------------------------------------------
& (Join-Path $PSScriptRoot 'ci_selftest.ps1') -Exe $exe -Label "installed_$Mode" -Media $Media -OutDir $OutDir
if ($LASTEXITCODE -ne 0) { Fail 'self test of the installed program failed' }

$uninstaller = Join-Path $appDir 'unins000.exe'
if (-not (Test-Path -LiteralPath $uninstaller)) { Fail 'unins000.exe is missing' }

# ---- running copy: single instance + installer/uninstaller refuse to touch it ----------------
if ($Mode -eq 'CurrentUser') {
    $app = Start-Process -FilePath $exe -PassThru
    $null = $app.Handle
    Start-Sleep -Seconds 10
    if ($app.HasExited) { Fail "the program exited by itself right after start (exit code $($app.ExitCode))" }
    $second = Start-Process -FilePath $exe -PassThru
    $null = $second.Handle
    if (-not $second.WaitForExit(30000)) {
        try { $second.Kill() } catch { }
        try { $app.Kill() } catch { }
        Fail 'a second copy kept running next to the first one'
    }
    $code = Run-Wait $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') 120
    $stillThere = Test-Path -LiteralPath $exe
    try { $app.Kill(); $app.WaitForExit(15000) | Out-Null } catch { }
    Start-Sleep -Seconds 2
    if ($code -eq 0 -or -not $stillThere) { Fail "the uninstaller removed the program while it was running (exit code $code)" }
    Note "second copy exited (code $($second.ExitCode)); uninstaller refused while running (exit code $code)"
}

# ---- driver removal through the bundled script ----------------------------------------------
if ($Mode -eq 'AllUsers') {
    $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $appDir 'driver\Install-SkyTvDriver.ps1') -Action Uninstall 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0 -or (Driver-Listed)) { Fail "driver uninstall failed (exit code $LASTEXITCODE)`n$out" }
    Note 'driver package removed again by Install-SkyTvDriver.ps1 -Action Uninstall'
    $store = New-Object System.Security.Cryptography.X509Certificates.X509Store('TrustedPublisher', 'LocalMachine')
    $store.Open('ReadWrite'); $store.Remove($publisher); $store.Close()
}

# ---- uninstall ------------------------------------------------------------------------------
$code = Run-Wait $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') 300
if ($code -ne 0) { Fail "uninstaller exit code $code" }
$deadline = (Get-Date).AddSeconds(60)
while ((Test-Path -LiteralPath $appDir) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
if (Test-Path -LiteralPath $appDir) {
    $left = (Get-ChildItem -LiteralPath $appDir -Recurse -Force | Select-Object -First 20 | ForEach-Object { $_.FullName }) -join "`n"
    Fail "files left behind after uninstall:`n$left"
}
if (Test-Path -LiteralPath $regPath) { Fail 'uninstall entry left behind after uninstall' }
Note 'uninstalled cleanly (program folder and uninstall entry are gone)'
exit 0
