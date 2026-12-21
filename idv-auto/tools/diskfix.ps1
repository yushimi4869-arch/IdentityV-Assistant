param([string]$Phase = 'quick')
$ErrorActionPreference = 'SilentlyContinue'
function Get-FreeMB { [math]::Round((Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'").FreeSpace / 1MB, 1) }
function Show-Point($msg) { "{0}  free={1} MB" -f $msg, (Get-FreeMB) }

if ($Phase -eq 'quick') {
    Show-Point 'START'
    $targets = @(
        'C:\Users\user\AppData\Local\Temp',
        'C:\Windows\Temp',
        'C:\Users\user\AppData\Local\CrashDumps',
        'C:\ProgramData\Microsoft\Windows\WER',
        'C:\Users\user\AppData\Local\Microsoft\Windows\WER',
        'C:\Windows\LiveKernelReports',
        'C:\Windows\Minidump',
        'C:\Windows\SoftwareDistribution\Download',
        'C:\ProgramData\Microsoft\Windows\DeliveryOptimization',
        'C:\Windows\Prefetch'
    )
    foreach ($t in $targets) {
        if (Test-Path -LiteralPath $t) {
            $before = (Get-ChildItem -LiteralPath $t -Recurse -File -Force | Measure-Object Length -Sum).Sum
            Get-ChildItem -LiteralPath $t -Force | Remove-Item -Recurse -Force
            $after = (Get-ChildItem -LiteralPath $t -Recurse -File -Force | Measure-Object Length -Sum).Sum
            "{0,-62} freed={1,8:N0} MB left={2,8:N0} MB" -f $t, (($before - $after) / 1MB), ($after / 1MB)
        }
    }
    Remove-Item 'C:\Windows\MEMORY.DMP' -Force
    Show-Point 'AFTER_CACHE_CLEAN'
    '--- pagefile / hiberfil / swapfile ---'
    foreach ($f in @('C:\pagefile.sys', 'C:\hiberfil.sys', 'C:\swapfile.sys')) {
        $i = Get-Item -LiteralPath $f -Force
        if ($i) { "{0,-18} {1,10:N0} MB" -f $f, ($i.Length / 1MB) }
    }
    '--- vss shadowstorage ---'
    (vssadmin list shadowstorage 2>&1 | Out-String)
}

if ($Phase -eq 'scan') {
    $out = 'D:\IDV-auto\reports\diskscan.txt'
    $roots = @('C:\Users', 'C:\ProgramData', 'C:\Windows', 'C:\$Recycle.Bin', 'C:\')
    $rows = New-Object System.Collections.ArrayList
    foreach ($r in $roots) {
        if (-not (Test-Path -LiteralPath $r)) { continue }
        $dirs = Get-ChildItem -LiteralPath $r -Directory -Force | Where-Object { $_.FullName -notin @('C:\Windows','C:\Users','C:\ProgramData') }
        if ($r -eq 'C:\') { $dirs = Get-ChildItem -LiteralPath 'C:\' -Directory -Force }
        foreach ($d in $dirs) {
            $s = (Get-ChildItem -LiteralPath $d.FullName -Recurse -File -Force | Measure-Object Length -Sum).Sum
            [void]$rows.Add([pscustomobject]@{ MB = [math]::Round($s / 1MB, 0); Path = $d.FullName })
        }
    }
    $rows | Sort-Object MB -Descending | Select-Object -First 40 | ForEach-Object { "{0,10:N0} MB  {1}" -f $_.MB, $_.Path } | Out-File -FilePath $out -Encoding UTF8
    ''
    '=== files > 800MB modified since 2026-12-15 ==='
    Get-ChildItem 'C:\Users', 'C:\ProgramData', 'C:\Windows' -Recurse -File -Force |
        Where-Object { $_.Length -gt 800MB -and $_.LastWriteTime -gt (Get-Date '2026-12-15') } |
        Sort-Object Length -Descending | Select-Object -First 40 |
        ForEach-Object { "{0,8:N0} MB  {1:yyyy-MM-dd HH:mm}  {2}" -f ($_.Length / 1MB), $_.LastWriteTime, $_.FullName } |
        Out-File -FilePath $out -Append -Encoding UTF8
    'scan done'
}
