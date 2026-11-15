param([int]$Port=8769)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskRuntime=Join-Path $taskRoot '.runtime'
$taskPython=Join-Path $taskRuntime 'surya-venv\Scripts\python.exe'
$taskRunner=Join-Path $taskRoot 'services\surya_runtime.py'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Surya 尚未安装，请先运行“准备Surya解析.ps1”。' }
$taskHealth=$null
try { $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3 -NoProxy } catch { }
if ($taskHealth) {
    if ($taskHealth.engine -ne 'surya-cli') { throw "端口 $Port 被其他服务占用。" }
    if (-not $taskHealth.ready) { throw 'Surya 服务尚未就绪，请先运行“准备Surya解析.ps1”检查依赖及模型。' }
    Write-Output "Surya 已就绪：http://127.0.0.1:$Port"
    return
}
$taskOut=Join-Path $taskRuntime "surya-$Port.out.log"
$taskErr=Join-Path $taskRuntime "surya-$Port.error.log"
$taskProcess=Start-Process -FilePath $taskPython -ArgumentList @('-I','-X','utf8',('"'+$taskRunner+'"'),'serve','--port',[string]$Port) -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $taskOut -RedirectStandardError $taskErr
@{pid=$taskProcess.Id;runner=$taskRunner;port=$Port;started_at=(Get-Date).ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskRuntime "surya-$Port.process.json") -Encoding utf8NoBOM
for ($taskAttempt=0;$taskAttempt -lt 60;$taskAttempt++) {
    if ($taskProcess.HasExited) {
        throw ('Surya 启动失败：'+(Get-Content -LiteralPath $taskErr -Tail 12 -ErrorAction SilentlyContinue | Out-String))
    }
    try {
        $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 1 -NoProxy
        if ($taskHealth.ready -and $taskHealth.engine -eq 'surya-cli') {
            Write-Output "Surya 已就绪：http://127.0.0.1:$Port"
            return
        }
    } catch { }
    Start-Sleep -Milliseconds 500
}
throw ('Surya 尚未就绪，请检查 '+$taskErr+'；若模型不完整，请重新运行 准备Surya解析.ps1。')
