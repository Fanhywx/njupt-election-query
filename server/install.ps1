try { chcp.com 65001 > $null } catch {}
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$taskName = 'NJUPT-Electric-Balance'
$port = 8787

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Output '需要管理员权限，正在请求提升...'
    $argLine = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', '"' + $PSCommandPath + '"')
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argLine
    exit
}

$python = 'C:\Python314\python.exe'
if (-not (Test-Path $python)) {
    $found = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($found) { $python = $found.Source }
}
if (-not $python -or -not (Test-Path $python)) {
    throw '未找到 Python 3，请先安装 Python 3 并重新运行。'
}

Write-Output "Python: $python"
Write-Output '--- 先自检学校接口 ---'
$check = & $python "$root\server.py" --config "$root\config.json" --check 2>&1
$checkText = ($check | Out-String).Trim()
if ($LASTEXITCODE -ne 0) {
    Write-Output $checkText
    throw '自检失败，未修改正在运行的服务。请检查 config.json 中的学校 Cookie/房间。'
}
Write-Output $checkText

Write-Output '--- 停止旧任务与监听 8787 的中继 ---'
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
foreach ($listener in $listeners) {
    if ($listener.OwningProcess -gt 0) {
        Stop-Process -Id $listener.OwningProcess -Force -ErrorAction SilentlyContinue
    }
}
Start-Sleep -Seconds 2

Write-Output '--- 注册并启动开机任务（SYSTEM） ---'
$action = New-ScheduledTaskAction -Execute $python -Argument ('"' + "$root\server.py" + '" --config "' + "$root\config.json" + '"') -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $taskPrincipal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
Start-Sleep -Seconds 14

Write-Output '--- 本机健康检查 ---'
try {
    $health = (Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$port/health" -TimeoutSec 10).Content
    Write-Output $health
} catch {
    throw ('中继启动失败：' + $_.Exception.Message + '。请检查端口 8787、Python 路径和 config.json。')
}

Get-ScheduledTask -TaskName $taskName | Select-Object TaskName, State | Format-Table -Auto
Get-ScheduledTaskInfo -TaskName $taskName | Select-Object LastRunTime, LastTaskResult | Format-List
Write-Output '安装完成。中继只管理自己的任务，不会修改 FRP 客户端。'
