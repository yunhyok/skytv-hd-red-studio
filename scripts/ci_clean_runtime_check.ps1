# Checks that skytv_bda.exe starts on a Windows without the Visual C++ redistributable, using a
# Windows Server Core container (it has no MSVCP140.dll / VCRUNTIME140.dll in System32).
#   positive : the exe with the DLLs that ship next to it  -> must load
#   control  : the exe alone                                -> must fail with STATUS_DLL_NOT_FOUND
# If Docker or the image is not available the check is reported as "not run" and does not fail
# the build. ASCII only (PS 5.1 safe).
param(
    [Parameter(Mandatory = $true)][string]$BinDir,
    [string]$Image = 'mcr.microsoft.com/windows/servercore:ltsc2025'
)
$ErrorActionPreference = 'Continue'
$title = 'Clean runtime check'
function Skip([string]$why) { Write-Host "::warning title=$title::NOT RUN - $why"; exit 0 }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Skip 'docker is not installed on this runner' }
$bin = (Resolve-Path $BinDir).Path
$work = Join-Path $env:RUNNER_TEMP 'clean-runtime'
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path "$work\with", "$work\alone" | Out-Null
Copy-Item "$bin\*" "$work\with\" -Recurse
Copy-Item "$bin\skytv_bda.exe" "$work\alone\"

docker image inspect $Image *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "pulling $Image ..."
    docker pull $Image | Out-Host
    if ($LASTEXITCODE -ne 0) { Skip "could not pull $Image" }
}

$inner = @'
$ErrorActionPreference = 'Continue'
$sys = @('msvcp140.dll','vcruntime140.dll','vcruntime140_1.dll') | Where-Object { Test-Path (Join-Path $env:SystemRoot "System32\$_") }
Write-Output ('SYSTEM32_HAS=' + ($sys -join ','))
foreach ($case in 'with','alone') {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "C:\t\$case\skytv_bda.exe"
    $psi.Arguments = '--enum'
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $task = $p.StandardOutput.ReadToEndAsync()
    if (-not $p.WaitForExit(60000)) { try { $p.Kill() } catch { }; Write-Output ("EXIT_$case=TIMEOUT"); continue }
    Write-Output ("EXIT_$case=" + $p.ExitCode)
    Write-Output ("OUT_$case=" + ($task.Result -replace '\s+', ' '))
}
'@
Set-Content -LiteralPath "$work\check.ps1" -Value $inner -Encoding ASCII

$job = Start-Job -ScriptBlock {
    param($w, $img)
    docker run --rm -v "${w}:C:\t" $img powershell -NoProfile -ExecutionPolicy Bypass -File C:\t\check.ps1 2>&1
} -ArgumentList $work, $Image
if (-not (Wait-Job $job -Timeout 600)) { Stop-Job $job; Skip 'the container did not finish within 10 minutes' }
$out = (Receive-Job $job | Out-String)
Write-Host $out

function Val([string]$key) { if ($out -match "(?m)^$key=(.*)$") { return $Matches[1].Trim() } return $null }
$sys = Val 'SYSTEM32_HAS'
$with = Val 'EXIT_with'
$alone = Val 'EXIT_alone'
if ($null -eq $with -or $null -eq $alone) { Skip "the container produced no result: $($out.Trim())" }
if ($sys) { Skip "the container image has its own VC++ runtime ($sys), so it proves nothing" }

$notFound = @('-1073741515', '3221225781')
if ($notFound -contains $with -or $with -eq 'TIMEOUT') {
    Write-Host "::error title=$title::skytv_bda.exe does not start with the bundled DLLs on a system without the VC++ runtime (exit $with)"
    exit 1
}
if ($with -ne '0') {
    Write-Host "::error title=$title::skytv_bda.exe --enum exited with $with on a system without the VC++ runtime"
    exit 1
}
if ($notFound -notcontains $alone) { Skip "control failed: the exe without the DLLs exited with '$alone' instead of STATUS_DLL_NOT_FOUND, so the image proves nothing" }
Write-Host "::notice title=$title::Server Core container without a VC++ runtime: with the bundled DLLs exit 0, output '$(Val 'OUT_with')'; control (exe alone) exit $alone = STATUS_DLL_NOT_FOUND"
exit 0
