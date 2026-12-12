# 管理網站的背景執行：以工作排程器在登入 Windows 後自動啟動，不需要系統管理員權限。
# 用法：powershell -ExecutionPolicy Bypass -File deploy\website.ps1 start｜restart｜stop｜status｜remove
param([ValidateSet('start', 'restart', 'stop', 'remove', 'status')][string]$Action = 'status')

$ErrorActionPreference = 'Stop'
$TaskName = 'EMG Cycling Website'
$Root = Split-Path $PSScriptRoot -Parent
$Pythonw = Join-Path $Root '.venv\Scripts\pythonw.exe'
$Log = Join-Path $Root 'logs\website.log'

function Get-WebsitePort {
    $envFile = Join-Path $Root '.env'
    if (Test-Path $envFile) {
        $line = Get-Content $envFile | Where-Object { $_ -match '^\s*WEB_PORT\s*=\s*"?(\d+)' } | Select-Object -Last 1
        if ($line -match '(\d+)') { return [int]$Matches[1] }
    }
    return 5000
}

function Test-Website {
    $client = New-Object Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', (Get-WebsitePort)); return $true } catch { return $false } finally { $client.Dispose() }
}

function Get-WebsiteTask { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

# 停止排程與網站，直到連接埠真的釋放才算完成。
function Stop-Website {
    if (Get-WebsiteTask) {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        Stop-ScheduledTask -TaskName $TaskName
    }
    for ($i = 0; $i -lt 20 -and (Test-Website); $i++) { Start-Sleep -Milliseconds 500 }
}

# 每次啟動都重新登記，專案資料夾搬移後再執行一次即可更新路徑。
function Start-Website {
    if (-not (Test-Path $Pythonw)) { throw '找不到 .venv，請先在專案資料夾執行 uv sync。' }
    if (-not (Test-Path (Join-Path $Root '.env'))) { throw '找不到 .env，請先依部署說明完成設定。' }
    Stop-Website
    if (Test-Website) { throw "連接埠 $(Get-WebsitePort) 已被使用。請先關閉 start-website.bat 的視窗或其他程式。" }

    $user = "$env:USERDOMAIN\$env:USERNAME"
    $taskAction = New-ScheduledTaskAction -Execute $Pythonw -Argument '"deploy\run_website.pyw"' -WorkingDirectory $Root
    # 每分鐘檢查一次：已在執行就略過，沒有執行就啟動；只在使用者登入後執行。
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 1)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Principal $principal `
        -Settings $settings -Description '在背景執行 EMG Cycling 網站，登入 Windows 後自動啟動。' -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName

    Write-Host '網站啟動中，請稍候...'
    for ($i = 0; $i -lt 60 -and -not (Test-Website); $i++) { Start-Sleep -Seconds 1 }
    Show-Status
}

function Show-Status {
    $task = Get-WebsiteTask
    $auto = if (-not $task) { '未設定' } elseif ($task.State -eq 'Disabled') { '已停用' } else { '已啟用' }
    Write-Host ''
    Write-Host "  自動啟動：$auto"
    if (Test-Website) { Write-Host "  網站狀態：執行中  http://127.0.0.1:$(Get-WebsitePort)" -ForegroundColor Green }
    else { Write-Host '  網站狀態：未執行' -ForegroundColor Yellow }
    # 資料庫由 Docker Desktop 提供，它也必須跟著登入自動啟動。
    $run = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction SilentlyContinue
    if (-not $run.'Docker Desktop') {
        Write-Host '  提醒：請在 Docker Desktop 的 Settings > General 開啟「Start Docker Desktop when you sign in」，資料庫才會自動啟動。' -ForegroundColor Yellow
    }
    Write-Host "  執行紀錄：$Log"
    Write-Host ''
}

switch ($Action) {
    { $_ -in 'start', 'restart' } { Start-Website }
    'stop' { Stop-Website; Show-Status }
    'remove' { Stop-Website; if (Get-WebsiteTask) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }; Show-Status }
    'status' { Show-Status }
}
