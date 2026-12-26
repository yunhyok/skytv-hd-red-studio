# Runs "<exe> --selftest" and reports each check as a GitHub annotation. ASCII only (PS 5.1 safe).
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [Parameter(Mandatory = $true)][string]$Label,
    [string]$Media = '',
    [string]$OutDir = 'ci_out'
)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$json = Join-Path (Resolve-Path $OutDir).Path "selftest_$Label.json"
if (Test-Path $json) { Remove-Item $json -Force }
if (-not (Test-Path -LiteralPath $Exe)) {
    Write-Host "::error title=Self test ($Label)::executable not found: $Exe"
    exit 1
}
$argList = @('--selftest', "`"$json`"")
if ($Media) { $argList += @('--media', "`"$((Resolve-Path $Media).Path)`"") }
$proc = Start-Process -FilePath $Exe -ArgumentList $argList -PassThru
$null = $proc.Handle   # without this ExitCode stays empty after the process has ended
if (-not $proc.WaitForExit(300000)) {
    try { $proc.Kill() } catch { }
    Write-Host "::error title=Self test ($Label)::did not finish within 5 minutes"
    exit 1
}
$code = $proc.ExitCode
if (-not (Test-Path $json)) {
    Write-Host "::error title=Self test ($Label)::no result file was written (exit code $code)"
    exit 1
}
$raw = Get-Content -LiteralPath $json -Raw -Encoding UTF8
Write-Host $raw
$res = $raw | ConvertFrom-Json
$lines = @()
foreach ($c in $res.checks) {
    $state = if ($c.ok) { 'ok' } else { 'FAILED' }
    $lines += "$($c.name)=$state"
    if (-not $c.ok) {
        $detail = ($c.detail | ConvertTo-Json -Depth 6 -Compress)
        if ($detail.Length -gt 1500) { $detail = $detail.Substring(0, 1500) }
        $detail = $detail.Replace('%', '%25').Replace("`r", '').Replace("`n", '%0A')
        Write-Host "::error title=Self test ($Label): $($c.name)::$detail"
    }
}
$mpv = ($res.checks | Where-Object { $_.name -eq 'libmpv_options' }).detail
$win = ($res.checks | Where-Object { $_.name -eq 'main_window' }).detail
$eng = ($res.checks | Where-Object { $_.name -eq 'engine_start_returns' }).detail
$extra = "version=$($res.version) frozen=$($res.frozen) | $($mpv.mpv_version) | legacy_filter_rejected=$($mpv.legacy_filter_syntax_rejected) | engine_start_returned=$($eng.returned) | window_playback=$($win.window_playback_started) vo=$($win.window_vo)"
$lay = $win.layout
$tray = $win.closed_to_tray
if ($lay) {
    $extra += " | screen=$($lay.screen -join 'x') window=$($lay.window -join 'x') splitter=$($lay.splitter_default -join '+') narrowest_video=$($lay.splitter_narrowest_video -join '+') bar_one_row=$($lay.control_bar_one_row_width) bar_height=$($lay.control_bar_height_default_and_narrow -join '/')"
}
if ($tray) {
    $extra += " | close_to_tray: hidden=$($tray.hidden) player_idle=$($tray.player_idle) visible_again=$($tray.visible_again) tray_available=$($tray.tray_available)"
}
Write-Host "::notice title=Self test ($Label)::$($lines -join ', ') | $extra"
if ($code -ne 0 -or -not $res.ok) { exit 1 }
exit 0
