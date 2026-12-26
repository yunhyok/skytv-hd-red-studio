#Requires -Version 5.1
<#
.SYNOPSIS
    SKYTV HD RED (Conexant CX23885 / VEN_14F1&DEV_8852&SUBSYS_052B19B8)
    Windows 11 64-bit BDA/AVStream Driver Installer & Diagnostics
#>
param(
    [ValidateSet('Install', 'Diagnose', 'Backup', 'Uninstall')]
    [string]$Action = 'Install',
    [string]$BackupDir = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ExpectedHashes = @{
    'skyhdred.inf'         = 'BF0D5C2CEFCC9CBA'
    'amd64\skytvhdred.cat' = '906FFF0C790994DA'
    'amd64\skytvhdred.rom' = '09A39C139D8E47EB'
    'amd64\skytvhdred.sys' = '089CD6C23C673FB9'
}

$DriverDir = Join-Path $PSScriptRoot 'win11_x64'
$InfPath   = Join-Path $DriverDir 'skyhdred.inf'
$CatPath   = Join-Path $DriverDir 'amd64\skytvhdred.cat'
$HwIdMatch = 'VEN_14F1&DEV_8852&SUBSYS_052B19B8'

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

function Test-DriverPackageIntegrity {
    foreach ($rel in $ExpectedHashes.Keys) {
        $full = Join-Path $DriverDir $rel
        if (-not (Test-Path $full)) {
            throw "필수 드라이버 파일이 누락되었습니다: $full"
        }
        $sha = (Get-FileHash -Path $full -Algorithm SHA256).Hash.Substring(0, 16).ToUpperInvariant()
        if ($sha -ne $ExpectedHashes[$rel]) {
            throw "파일 무결성(SHA-256) 불일치: $rel (예상 $($ExpectedHashes[$rel]), 실제 $sha)"
        }
    }
    $sig = Get-AuthenticodeSignature -FilePath $CatPath
    if ($sig.Status -ne 'Valid') {
        throw "WHQL 카탈로그 디지털 서명이 유효하지 않습니다: $($sig.Status)"
    }
    return $sig.SignerCertificate.Subject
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
    Copy-Item -Path $InfPath -Destination (Join-Path $BackupDir 'skyhdred.inf') -Force
    Copy-Item -Path (Join-Path $DriverDir 'amd64\*') -Destination (Join-Path $BackupDir 'amd64') -Force
    Write-Output "드라이버 백업 완료: $BackupDir"
    exit 0
}

if (-not (Test-IsAdmin)) {
    Write-Host "관리자 권한으로 재실행합니다..." -ForegroundColor Yellow
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action $Action"
    Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait
    exit $LASTEXITCODE
}

if ($Action -eq 'Install') {
    if (-not [System.Environment]::Is64BitOperatingSystem) {
        throw "이 드라이버 패키지는 Windows 64-bit 전용입니다."
    }
    Write-Host "[1/4] WHQL 서명 및 드라이버 파일 무결성 검증 중..." -ForegroundColor Cyan
    $signer = Test-DriverPackageIntegrity
    Write-Host "  서명 확인 완료: $signer" -ForegroundColor Green

    Write-Host "[2/4] Windows 11 메모리 무결성(HVCI) 호환성 확인 중..." -ForegroundColor Cyan
    $hvci = Get-HvciStatus
    if ($hvci.HvciEnabled) {
        Write-Warning "Windows 보안 -> 코어 격리 -> '메모리 무결성(HVCI)'이 켜져 있습니다."
        Write-Warning "2010년 AVStream 커널 드라이버(skytvhdred.sys)가 코드 39로 차단될 경우, Windows 보안 > 장치 보안 > 코어 격리에서 메모리 무결성을 끄고 재부팅하십시오."
    } else {
        Write-Host "  메모리 무결성(HVCI) 비활성 상태 확인 (정상 로드 가능)" -ForegroundColor Green
    }

    Write-Host "[3/4] pnputil을 통해 Windows DriverStore에 드라이버 등록 및 설치 중..." -ForegroundColor Cyan
    & pnputil.exe /add-driver "$InfPath" /install
    $pnpExit = $LASTEXITCODE
    if ($pnpExit -ne 0 -and $pnpExit -ne 259 -and $pnpExit -ne 3010) {
        throw "pnputil 설치 실패 (종료 코드: $pnpExit)"
    }
    & pnputil.exe /scan-devices | Out-Null

    Write-Host "[4/4] SKYTV HD RED 하드웨어 바인딩 상태 확인 중..." -ForegroundColor Cyan
    $dev = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match $HwIdMatch } | Select-Object -First 1
    if ($dev) {
        Write-Host "  장착된 카드 상태: $($dev.FriendlyName) [$($dev.Status)]" -ForegroundColor Green
    } else {
        Write-Host "  DriverStore 사전 등록 완료. SKYTV HD RED 카드를 장착하면 자동 인식됩니다." -ForegroundColor Yellow
    }
    exit 0
}

if ($Action -eq 'Uninstall') {
    $oems = & pnputil.exe /enum-drivers
    $currentOem = ''
    $targetOems = @()
    foreach ($line in $oems) {
        if ($line -match '(oem\d+\.inf)') { $currentOem = $Matches[1] }
        if ($line -match 'skyhdred\.inf' -or $line -match 'SKYDIGITAL') {
            if ($currentOem -and ($targetOems -notcontains $currentOem)) {
                $targetOems += $currentOem
            }
        }
    }
    foreach ($oem in $targetOems) {
        Write-Host "제거 중: $oem" -ForegroundColor Yellow
        & pnputil.exe /delete-driver $oem /uninstall /force
    }
    exit 0
}
