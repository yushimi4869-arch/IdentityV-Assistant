<#
    IDV-LOGIN 一键清理 / 重启工具
    - 检测 IDV-LOGIN 的进程、443/53 端口占用、NRPT 规则、lockfile
    - 弹窗确认后清理，并校验端口释放
    - 可选：清理后重新启动 IDV-LOGIN
    仅用于第五人格渠道服登录工具「D:\IDV-auto\IDV」；不会碰 IDV-auto 的进程。
#>
param([switch]$DryRun, [switch]$NoConfirm)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$LogPath      = Join-Path $env:ProgramData 'idv-login-reset.log'
$ProgDataDir  = 'C:\ProgramData\idv-login'
$LockFile     = Join-Path $ProgDataDir 'lockfile'
$BatPath      = 'D:\IDV-auto\IDV\点我启动工具.bat'
$NrpKeywords  = @('mgbsdk.matrix.netease.com', 'service.mkey.163.com', 'sdk-os.mpsdk.easebar.com')

function Write-Log([string]$msg) {
    try { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $msg" | Out-File -Append -FilePath $LogPath -Encoding utf8 } catch { }
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# ---------- 检测 ----------
function Get-IdvFocus {
    $hits = @()
    $seen = @{}

    foreach ($c in (Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)) {
        if ($c.LocalPort -eq 443 -and $c.OwningProcess -gt 4 -and ($c.LocalAddress -eq '127.0.0.1' -or $c.LocalAddress -eq '0.0.0.0')) {
            $key = [int]$c.OwningProcess
            if (-not $seen.ContainsKey($key)) { $seen[$key] = '127.0.0.1:443 监听' }
        }
    }
    foreach ($u in (Get-NetUDPEndpoint -ErrorAction SilentlyContinue)) {
        if ($u.LocalPort -eq 53 -and $u.OwningProcess -gt 4) {
            $key = [int]$u.OwningProcess
            if ($seen.ContainsKey($key)) { $seen[$key] = $seen[$key] + ' / UDP 53 监听' }
            else { $seen[$key] = 'UDP 53 监听' }
        }
    }
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue)) {
        $exe = $p.ExecutablePath
        $cmd = $p.CommandLine
        if ($exe -and $exe -like '*autogames\IDV-auto*') { continue }
        $isIdv = $false
        if ($exe -and $exe -like '*\autogames\IDV\python-embed\*') { $isIdv = $true }
        if ($cmd -and $cmd -match 'autogames\\IDV\\src\\main\.pyc') { $isIdv = $true }
        if ($isIdv) {
            $key = [int]$p.ProcessId
            if ($seen.ContainsKey($key)) { if ($seen[$key] -notlike '*进程*') { $seen[$key] = $seen[$key] + ' / 进程' } }
            else { $seen[$key] = '进程' }
        }
    }

    Write-Log ("seen keys after ports: " + (($seen.Keys) -join ','))
    foreach ($key in $seen.Keys) {
        $ci = Get-CimInstance Win32_Process -Filter "ProcessId=$key" -ErrorAction SilentlyContinue
        $name = ''
        if ($ci) { $name = $ci.Name }
        if (-not $name) {
            $proc = Get-Process -Id $key -ErrorAction SilentlyContinue
            if ($proc) { $name = $proc.ProcessName }
        }
        $cmdLine = ''
        if ($ci) { $cmdLine = $ci.CommandLine }
        if ($cmdLine -and $cmdLine.Length -gt 120) { $cmdLine = $cmdLine.Substring(0, 120) + '...' }
        $hits += [pscustomobject]@{
            ProcessId = $key
            Name      = $name
            Reason    = $seen[$key]
            Command   = $cmdLine
        }
    }
    Write-Log ("hits: " + $hits.Count)
    return $hits
}

function Get-IdvNrpt {
    $rules = @()
    foreach ($r in (Get-DnsClientNrptRule -ErrorAction SilentlyContinue)) {
        $ns = ($r.Namespace -join ',')
        $matched = $false
        foreach ($k in $NrpKeywords) { if ($ns -like "*$k*") { $matched = $true } }
        if ($matched) { $rules += $r }
    }
    return $rules
}

function Get-PortState {
    $tcp = @()
    foreach ($c in (Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)) {
        if ($c.LocalPort -eq 443 -and ($c.LocalAddress -eq '127.0.0.1' -or $c.LocalAddress -eq '0.0.0.0')) { $tcp += $c }
    }
    $udp = @()
    foreach ($u in (Get-NetUDPEndpoint -ErrorAction SilentlyContinue)) {
        if ($u.LocalPort -eq 53) { $udp += $u }
    }
    return @{ Tcp443 = $tcp; Udp53 = $udp }
}

# ---------- 弹窗 ----------
function Show-Panel {
    param(
        [string]$Title,
        [string]$Message,
        [string[]]$Buttons
    )
    $script:dlgResult = $null

    $form = New-Object System.Windows.Forms.Form
    $form.Text = $Title
    $form.Size = New-Object System.Drawing.Size(620, 470)
    $form.StartPosition = 'CenterScreen'
    $form.TopMost = $true
    $form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.BackColor = [System.Drawing.Color]::FromArgb(250, 248, 244)

    $box = New-Object System.Windows.Forms.TextBox
    $box.Multiline = $true
    $box.ReadOnly = $true
    $box.ScrollBars = 'Vertical'
    $box.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
    $box.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10)
    $box.BackColor = [System.Drawing.Color]::White
    $box.Location = New-Object System.Drawing.Point(20, 18)
    $box.Size = New-Object System.Drawing.Size(570, 330)
    $box.Text = $Message
    $form.Controls.Add($box)

    $count = $Buttons.Count
    for ($i = 0; $i -lt $count; $i++) {
        $text = $Buttons[$i]
        $btn = New-Object System.Windows.Forms.Button
        $btn.Text = $text
        $btn.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10)
        $btn.Size = New-Object System.Drawing.Size(170, 44)
        $btn.FlatStyle = [System.Windows.Forms.FlatStyle]::System
        $btn.Location = New-Object System.Drawing.Point((570 - (($count - $i) * 180) + 10), 375)
        $btn.Add_Click({
            $script:dlgResult = $this.Text
            $script:dlgForm.Close()
        })
        $form.Controls.Add($btn)
    }

    $script:dlgForm = $form
    [void]$form.ShowDialog()
    $form.Dispose()
    return $script:dlgResult
}

# ---------- 主流程 ----------
$isAdmin = Test-Admin

$focus = Get-IdvFocus
$nrpt = Get-IdvNrpt
$port = Get-PortState
$lockExists = Test-Path -LiteralPath $LockFile
$proxyEnable = (Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue).ProxyEnable
$excluding = @()

$lines = New-Object System.Collections.ArrayList
[void]$lines.Add('【检测结果】')
if ($focus.Count -gt 0) {
    [void]$lines.Add("· 发现 IDV-LOGIN 相关进程 $($focus.Count) 个：")
    foreach ($f in $focus) { [void]$lines.Add("    PID $($f.ProcessId)  $($f.Name)  【$($f.Reason)】") }
} else {
    [void]$lines.Add('· 没有发现正在运行的 IDV-LOGIN 进程')
}
if ($nrpt.Count -gt 0) { [void]$lines.Add("· NRPT DNS 规则：$($nrpt.Count) 条（游戏域名被劫持到本地 DNS）") }
else { [void]$lines.Add('· NRPT DNS 规则：无') }
if ($lockExists) { [void]$lines.Add('· lockfile：存在（可能有残留实例锁）') } else { [void]$lines.Add('· lockfile：不存在') }

# 443 被非 IDV 进程占用时单独提示
$foreign = @()
foreach ($c in $port.Tcp443) {
    $owner = [int]$c.OwningProcess
    $known = $false
    foreach ($f in $focus) { if ($f.ProcessId -eq $owner) { $known = $true } }
    if (-not $known -and $owner -gt 4) {
        $pname = (Get-Process -Id $owner -ErrorAction SilentlyContinue).ProcessName
        $foreign += "127.0.0.1:443 被 $pname (PID $owner) 占用（不是 IDV-LOGIN）"
    }
}
foreach ($f2 in $foreign) { [void]$lines.Add("· $f2") }

[void]$lines.Add('')
[void]$lines.Add('【将执行】')
[void]$lines.Add('1) 结束上面列出的 IDV-LOGIN 进程（强制）')
[void]$lines.Add('2) 删除网易相关 NRPT 规则，恢复游戏正常 DNS')
[void]$lines.Add('3) 把 lockfile 归档为 .bak（避免下次启动误判占用）')
[void]$lines.Add('4) 校验 127.0.0.1:443 与 UDP 53 是否已释放')
[void]$lines.Add('')
if ($isAdmin) { [void]$lines.Add('当前权限：管理员（可完成全部清理）') }
else { [void]$lines.Add('当前权限：普通用户（会先请求管理员权限）') }
[void]$lines.Add('系统代理：' + $(if ($proxyEnable -eq 1) { '开启' } else { '关闭' }))

$message = ($lines -join [Environment]::NewLine)

Write-Log "detect: focus=$($focus.Count) nrpt=$($nrpt.Count) lock=$lockExists admin=$isAdmin"

if ($DryRun) {
    Write-Log '--- DRYRUN ---'
    Write-Log $message
    Write-Output $message
    exit 0
}

if (-not $isAdmin) {
    Write-Log 'elevating...'
    Start-Process -FilePath 'powershell.exe' -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ("`"$PSCommandPath`"") -Verb RunAs
    exit 0
}

$choice = '开始清理'
if (-not $NoConfirm) {
    $choice = Show-Panel -Title 'IDV-LOGIN 占用清理' -Message $message -Buttons @('开始清理', '取消')
}
if ($choice -ne '开始清理') {
    Write-Log 'user cancelled'
    exit 0
}

# ---- 执行清理 ----
$report = New-Object System.Collections.ArrayList
[void]$report.Add('【清理结果】')

foreach ($f in $focus) {
    try {
        Stop-Process -Id $f.ProcessId -Force -ErrorAction Stop
        [void]$report.Add("· 已结束 PID $($f.ProcessId) $($f.Name)")
        Write-Log "killed $($f.ProcessId)"
    } catch {
        [void]$report.Add("· 结束 PID $($f.ProcessId) 失败：$($_.Exception.Message)")
        Write-Log "kill fail $($f.ProcessId): $($_.Exception.Message)"
    }
}
Start-Sleep -Seconds 4

$removed = 0
foreach ($r in $nrpt) {
    try { Remove-DnsClientNrptRule -Name $r.Name -Force -ErrorAction Stop; $removed++ } catch { Write-Log "nrpt fail $($r.Name)" }
}
if ($removed -gt 0) { [void]$report.Add("· 已删除 NRPT 规则 $removed 条") }
else { [void]$report.Add('· 无需删除 NRPT 规则') }

$lockState = '不存在'
if (Test-Path -LiteralPath $LockFile) {
    $bak = "$LockFile.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    try { Move-Item -LiteralPath $LockFile -Destination $bak -Force -ErrorAction Stop; $lockState = "已归档为 $(Split-Path -Leaf $bak)" }
    catch { $lockState = "归档失败（$($_.Exception.Message)）" }
}
[void]$report.Add("· lockfile：$lockState")

Start-Sleep -Seconds 1
$port2 = Get-PortState
$leftTcp = @()
foreach ($c in $port2.Tcp443) {
    $pname = (Get-Process -Id ([int]$c.OwningProcess) -ErrorAction SilentlyContinue).ProcessName
    $leftTcp += "127.0.0.1:443 仍被 $pname 占用"
}
$leftUdp = @()
foreach ($u in $port2.Udp53) {
    $pname = (Get-Process -Id ([int]$u.OwningProcess) -ErrorAction SilentlyContinue).ProcessName
    $leftUdp += "UDP 53 仍被 $pname 占用"
}
if ($leftTcp.Count -eq 0) { [void]$report.Add('· 443 端口：已释放 ✔') } else { foreach ($x in $leftTcp) { [void]$report.Add("· $x ✘") } }
if ($leftUdp.Count -eq 0) { [void]$report.Add('· UDP 53：已释放 ✔') } else { foreach ($x in $leftUdp) { [void]$report.Add("· $x ✘") } }

[void]$report.Add('')
[void]$report.Add('清理完成。现在可以回到第五人格助手，点「启动游戏」重试；')
[void]$report.Add('也可以直接由本工具重新启动 IDV-LOGIN。')

$reportText = ($report -join [Environment]::NewLine)
Write-Log '--- cleanup done ---'

$btn2 = '完成'
if (-not $NoConfirm) {
    $btn2 = Show-Panel -Title '清理完成' -Message $reportText -Buttons @('启动 IDV-LOGIN', '完成')
}

if ($btn2 -eq '启动 IDV-LOGIN') {
    if (Test-Path -LiteralPath $BatPath) {
        Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', ("`"$BatPath`"") -WindowStyle Minimized
        Write-Log 'restarted idv-login'
        Start-Sleep -Seconds 1
        [System.Windows.Forms.MessageBox]::Show("已启动 IDV-LOGIN。`r`n登录完成后它会按配置自动退出，再回助手点「启动游戏」即可。", '已启动', 'OK', 'Information') | Out-Null
    } else {
        [System.Windows.Forms.MessageBox]::Show("找不到启动脚本：`r`n$BatPath", '启动失败', 'OK', 'Warning') | Out-Null
    }
}
exit 0
