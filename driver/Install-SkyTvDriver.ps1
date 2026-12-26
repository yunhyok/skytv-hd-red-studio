#Requires -Version 5.1
<#
.SYNOPSIS
    SKYTV HD RED (Conexant CX23885 / VEN_14F1&DEV_8852&SUBSYS_052B19B8)
    Windows 11 64-bit BDA/AVStream Driver Installer & Diagnostics
#>
param(
    [ValidateSet('Install', 'Diagnose', 'Backup', 'Uninstall')]
    [string]$Action = 'Install',
    [string]$BackupDir = '',
    # Internal: the elevated copy of this script writes its messages here so the
    # non-elevated caller (application / installer) can show them.
    [string]$ResultFile = ''
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# Started from a PowerShell 7 session (directly or through another program), Windows PowerShell
# inherits a PSModulePath that lists PowerShell 7's module folders first. Its own modules are
# then shadowed and commands such as Get-FileHash or Get-CimInstance stop working.
if ($PSVersionTable.PSVersion.Major -le 5) {
    $ownModules = Join-Path $PSHOME 'Modules'
    $modulePaths = @($env:PSModulePath -split ';' | Where-Object { $_ -and ($_ -notmatch '\\PowerShell\\(\d+\\)?Modules\\?$') })
    if ($modulePaths -notcontains $ownModules) { $modulePaths += $ownModules }
    $env:PSModulePath = ($modulePaths -join ';')
}

# Full SHA-256 of the unmodified manufacturer package. The INF must keep its CRLF line
# endings: the signed catalog (skytvhdred.cat) lists the hash of exactly these bytes.
# The catalog is signed by the manufacturer (SKYDigital Inc., cross-signed in 2010), not by
# Microsoft's WHQL publisher, so Windows asks the user to confirm the publisher on install.
$ExpectedHashes = @{
    'skyhdred.inf'         = 'BF0D5C2CEFCC9CBA767D3C180A7C99922742F69736584F129E15F874C5C14725'
    'amd64\skytvhdred.cat' = '906FFF0C790994DA60C11E994715CF03B46A40B7CFEC7842BBF8C09254628FCB'
    'amd64\skytvhdred.rom' = '09A39C139D8E47EBFA2E7F64472E7165DFF66359277CA02BCFDCD79F515764EF'
    'amd64\skytvhdred.sys' = '089CD6C23C673FB9BBB1AC279FF5B9FF6ED18F7E25BF2F107FF4E90A2D939073'
}

$DriverDir = Join-Path $PSScriptRoot 'win11_x64'
$InfPath   = Join-Path $DriverDir 'skyhdred.inf'
$CatPath   = Join-Path $DriverDir 'amd64\skytvhdred.cat'
$HwIdMatch = 'VEN_14F1&DEV_8852&SUBSYS_052B19B8'

$script:Messages = New-Object System.Collections.Generic.List[string]

function Write-Step {
    param([string]$Text, [string]$Color = 'Gray')
    $script:Messages.Add($Text)
    Write-Host $Text -ForegroundColor $Color
}

function Save-ResultFile {
    if ($ResultFile) {
        try {
            [System.IO.File]::WriteAllLines($ResultFile, $script:Messages, (New-Object System.Text.UTF8Encoding($false)))
        } catch { }
    }
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p  = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-HvciStatus {
    try {
        $dg = Get-CimInstance -ClassName Win32_DeviceGuard -Namespace root\Microsoft\Windows\DeviceGuard -ErrorAction Stop
        $hvciRunning = ($dg.SecurityServicesRunning -contains 2)
        return @{ Supported = $true; HvciEnabled = $hvciRunning }
    } catch {
        $reg = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity' -ErrorAction SilentlyContinue
        return @{ Supported = $false; HvciEnabled = ($null -ne $reg -and $reg.Enabled -eq 1) }
    }
}

function Get-Sha256Hex {
    # .NET directly: Get-FileHash is a script function that depends on module auto-loading
    param([string]$Path)
    $algo = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        return ([System.BitConverter]::ToString($algo.ComputeHash($stream))).Replace('-', '').ToUpperInvariant()
    } finally {
        $stream.Dispose()
        $algo.Dispose()
    }
}

function Test-DriverPackageIntegrity {
    foreach ($rel in $ExpectedHashes.Keys) {
        $full = Join-Path $DriverDir $rel
        if (-not (Test-Path -LiteralPath $full)) {
            throw "필수 드라이버 파일이 누락되었습니다: $full"
        }
        $sha = Get-Sha256Hex $full
        if ($sha -ne $ExpectedHashes[$rel]) {
            throw "파일 무결성(SHA-256) 불일치: $rel (예상 $($ExpectedHashes[$rel].Substring(0, 16))..., 실제 $($sha.Substring(0, 16))...)"
        }
    }
    $sig = Get-AuthenticodeSignature -LiteralPath $CatPath
    if ($sig.Status -ne 'Valid') {
        throw "드라이버 카탈로그 디지털 서명이 유효하지 않습니다: $($sig.Status)"
    }
    return $sig.SignerCertificate.Subject
}

function Get-SkyTvOemInfNames {
    # pnputil prints one block per driver package: the published name (oemNN.inf) first, then
    # the original name. Match ONLY this package's original INF name; matching the provider
    # would also remove the drivers of other SKYDIGITAL products.
    $names = @()
    $currentOem = ''
    foreach ($line in (& pnputil.exe /enum-drivers)) {
        if ($line -match '(oem\d+\.inf)') { $currentOem = $Matches[1]; continue }
        if ($line -match '(^|[\s:\\])skyhdred\.inf\s*$') {
            if ($currentOem -and ($names -notcontains $currentOem)) { $names += $currentOem }
        }
    }
    return ,$names
}

if ($Action -eq 'Diagnose') {
    $subj = Test-DriverPackageIntegrity
    $hvci = Get-HvciStatus
    $dev  = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match $HwIdMatch } | Select-Object -First 1
    $result = [ordered]@{
        OsVersion        = [System.Environment]::OSVersion.VersionString
        Is64Bit          = [System.Environment]::Is64BitOperatingSystem
        PackageValid     = $true
        CatalogSigner    = $subj
        HvciEnabled      = [bool]$hvci.HvciEnabled
        HardwarePresent  = ($null -ne $dev)
        DeviceStatus     = if ($dev) { [string]$dev.Status } else { 'NotFound' }
        DeviceName       = if ($dev) { [string]$dev.FriendlyName } else { '' }
        InstanceId       = if ($dev) { [string]$dev.InstanceId } else { '' }
    }
    $result | ConvertTo-Json -Compress
    exit 0
}

if ($Action -eq 'Backup') {
    if (-not $BackupDir) {
        $BackupDir = Join-Path ([Environment]::GetFolderPath('Desktop')) 'SKYTV_HD_RED_Driver_Backup'
    }
    New-Item -ItemType Directory -Path (Join-Path $BackupDir 'amd64') -Force | Out-Null
    Copy-Item -LiteralPath $InfPath -Destination (Join-Path $BackupDir 'skyhdred.inf') -Force
    Copy-Item -Path (Join-Path $DriverDir 'amd64\*') -Destination (Join-Path $BackupDir 'amd64') -Force
    Write-Output "드라이버 백업 완료: $BackupDir"
    exit 0
}

if (-not (Test-IsAdmin)) {
    Write-Host "관리자 권한으로 재실행합니다..." -ForegroundColor Yellow
    $relay = Join-Path ([System.IO.Path]::GetTempPath()) ("skytv_driver_" + [guid]::NewGuid().ToString('N') + ".log")
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action $Action -ResultFile `"$relay`""
    try {
        # -PassThru is required: Start-Process does not set $LASTEXITCODE, so without it this
        # script reported success (exit 0) even when the elevated installation had failed.
        $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait -PassThru
    } catch {
        Write-Output "관리자 권한 상승이 취소되었거나 실패했습니다: $($_.Exception.Message)"
        exit 1223  # ERROR_CANCELLED
    }
    if (Test-Path -LiteralPath $relay) {
        Get-Content -LiteralPath $relay -Encoding UTF8 | ForEach-Object { Write-Output $_ }
        Remove-Item -LiteralPath $relay -Force -ErrorAction SilentlyContinue
    }
    exit $proc.ExitCode
}

try {
    if ($Action -eq 'Install') {
        if (-not [System.Environment]::Is64BitOperatingSystem) {
            throw "이 드라이버 패키지는 Windows 64-bit 전용입니다."
        }
        Write-Step "[1/4] 제조사 서명 및 드라이버 파일 무결성 검증 중..." Cyan
        $signer = Test-DriverPackageIntegrity
        Write-Step "  서명 확인 완료: $signer" Green

        Write-Step "[2/4] Windows 11 메모리 무결성(HVCI) 호환성 확인 중..." Cyan
        $hvci = Get-HvciStatus
        if ($hvci.HvciEnabled) {
            Write-Step "  경고: Windows 보안 -> 코어 격리 -> '메모리 무결성(HVCI)'이 켜져 있습니다." Yellow
            Write-Step "  2010년 AVStream 커널 드라이버(skytvhdred.sys)가 코드 39로 차단될 경우, Windows 보안 > 장치 보안 > 코어 격리에서 메모리 무결성을 끄고 재부팅하십시오." Yellow
        } else {
            Write-Step "  메모리 무결성(HVCI) 비활성 상태 확인 (정상 로드 가능)" Green
        }

        Write-Step "[3/4] pnputil을 통해 Windows DriverStore에 드라이버 등록 및 설치 중..." Cyan
        Write-Step "  'Windows 보안' 창이 나타나면 게시자(SKYDigital Inc.)를 확인하고 [설치]를 선택하십시오." Yellow
        & pnputil.exe /add-driver "$InfPath" /install | ForEach-Object { Write-Step "  $_" }
        $pnpExit = $LASTEXITCODE
        # 259 = ERROR_NO_MORE_ITEMS (already up to date), 3010 = success, reboot required
        if ($pnpExit -ne 0 -and $pnpExit -ne 259 -and $pnpExit -ne 3010) {
            throw "pnputil 설치 실패 (종료 코드: $pnpExit)"
        }
        & pnputil.exe /scan-devices | Out-Null

        Write-Step "[4/4] SKYTV HD RED 하드웨어 바인딩 상태 확인 중..." Cyan
        $dev = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match $HwIdMatch } | Select-Object -First 1
        if ($dev) {
            Write-Step "  장착된 카드 상태: $($dev.FriendlyName) [$($dev.Status)]" Green
        } else {
            Write-Step "  DriverStore 사전 등록 완료. SKYTV HD RED 카드를 장착하면 자동 인식됩니다." Yellow
        }
        if ($pnpExit -eq 3010) {
            Write-Step "  설치를 마치려면 Windows를 다시 시작해야 합니다." Yellow
        }
        Save-ResultFile
        exit 0
    }

    if ($Action -eq 'Uninstall') {
        $targetOems = Get-SkyTvOemInfNames
        if ($targetOems.Count -eq 0) {
            Write-Step "DriverStore에 등록된 SKYTV HD RED 드라이버(skyhdred.inf)가 없습니다." Yellow
        }
        $failed = 0
        foreach ($oem in $targetOems) {
            Write-Step "제거 중: $oem" Yellow
            & pnputil.exe /delete-driver $oem /uninstall /force | ForEach-Object { Write-Step "  $_" }
            if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 3010) { $failed++ }
        }
        Save-ResultFile
        if ($failed -gt 0) { exit 1 }
        exit 0
    }
} catch {
    Write-Step "오류: $($_.Exception.Message)" Red
    Save-ResultFile
    exit 1
}
