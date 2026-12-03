# 中台守护循环：中台自己退出/崩溃也不关标签，日志留在窗口里
# ------------------------------------------------------------
# 之前中台直接跑在标签里，进程一退（不论是崩了还是被重启），
# cmd /c 结束、标签跟着关掉，用户就看不到刚才的日志了。
# 现在由这个循环守着：退出来就把退出码和时间打出来，等一下再拉起来，
# 窗口一直在，历史日志也还留在上面的滚动区里。
#
# 2026-11-03 重新决策（之前出过两个守护循环互相打架、每 3 秒刷一屏）：
# 1) 本脚本自己上命名互斥量 pymss_hub_supervisor，第二个直接退出，绝不并行两份；
# 2) 中台退出码 0 且 8 秒内就退出、但 /health 是好的 —— 说明「已经有一个中台在跑」，
#    这是正常情况，等 30 秒再看，不再 3 秒一次地刷「不重复启动」；
# 3) 真的反复崩（连续几次都是短命进程）就指数退避 3→6→12→24→48→60 秒，别把 CPU 烧在重启上。

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Here

# 解释器：绿色版用包里的 runtime\python.exe（目标机不装 Python 也能跑）；
# 源码版依次找环境变量、PATH、常见安装目录——不再写死某个用户的安装路径。
$Bundled = Join-Path $Here 'runtime\python.exe'
if (Test-Path -LiteralPath $Bundled) {
    $Python = $Bundled
} elseif ($env:PYMSS_PYTHON -and (Test-Path -LiteralPath $env:PYMSS_PYTHON)) {
    $Python = $env:PYMSS_PYTHON
} else {
    $Python = 'python'
    $onPath = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($onPath) {
        $Python = $onPath.Source
    } else {
        $candidates = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
            'C:\Python312\python.exe',
            'C:\Python311\python.exe'
        )
        foreach ($candidate in $candidates) {
            if ($candidate -and (Test-Path -LiteralPath $candidate)) { $Python = $candidate; break }
        }
    }
}

# 控制台统一 UTF-8：不然 Python 输出的中文到 PowerShell 里会变乱码
chcp 65001 > $null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$Host.UI.RawUI.WindowTitle = '大肥鱼直播中台8897'

# 单实例：已经有一个守护循环在跑就退出，避免两个窗口各起一个中台互相抢端口
$mutex = New-Object System.Threading.Mutex($false, 'pymss_hub_supervisor')
if (-not $mutex.WaitOne(0)) {
    $stamp = Get-Date -Format 'HH:mm:ss'
    Write-Host "[$stamp] 已经有一个中台守护循环在跑，本窗口不重复启动（10 秒后退出）" -ForegroundColor Yellow
    Start-Sleep -Seconds 10
    exit 0
}

function Test-HubHealth {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 -Uri 'http://127.0.0.1:8897/health'
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

$quick = 0
while ($true) {
    $stamp = Get-Date -Format 'HH:mm:ss'
    # 已经有一个健康的中台在监听，就别再拉一个（拉起来也是秒退，白刷日志）
    if (Test-HubHealth) {
        Write-Host "[$stamp] 中台在线，30 秒后再看" -ForegroundColor DarkGray
        Start-Sleep -Seconds 30
        continue
    }
    Write-Host "[$stamp] 启动中台…" -ForegroundColor Cyan
    $started = Get-Date
    & $Python -X utf8 hub.py
    $code = if ($null -ne $LASTEXITCODE) { $LASTEXITCODE } else { '未知' }
    $ran = ((Get-Date) - $started).TotalSeconds
    $stamp = Get-Date -Format 'HH:mm:ss'

    if ($ran -gt 60) { $quick = 0 }

    # 很快退出、退出码 0、但健康检查是好的：说明端口被另一个健康中台占着，这是正常情况
    if ($code -eq 0 -and $ran -lt 8 -and (Test-HubHealth)) {
        Write-Host "[$stamp] 已有健康中台在跑（本次退出码 0），30 秒后再看，不重复拉起" -ForegroundColor DarkGray
        Start-Sleep -Seconds 30
        continue
    }

    $wait = [Math]::Min(60, 3 * [Math]::Pow(2, [Math]::Min($quick, 4)))
    $wait = [int]$wait
    if ($quick -gt 0) {
        Write-Host "[$stamp] 中台退出（退出码 $code，只活了 $([int]$ran) 秒），$wait 秒后重试（连续第 $($quick+1) 次）" -ForegroundColor Yellow
    } else {
        Write-Host "[$stamp] 中台退出（退出码 $code），$wait 秒后重起；上面的日志保留" -ForegroundColor Yellow
    }
    $quick++
    Start-Sleep -Seconds $wait
}
