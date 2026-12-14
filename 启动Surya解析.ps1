param([int]$Port=8769)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskRuntime=Join-Path $taskRoot '.runtime'
$taskPython=Join-Path $taskRuntime 'surya-venv\Scripts\python.exe'
$taskRunner=Join-Path $taskRoot 'services\surya_runtime.py'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Surya 尚未安装，请先运行“准备Surya解析.ps1”。' }
$taskPortFile=Join-Path $taskRuntime 'surya.port'

function Get-TaskSuryaHealth([int]$taskProbePort) {
    try {
        $taskProbe=Invoke-RestMethod -Uri "http://127.0.0.1:$taskProbePort/health" -TimeoutSec 2 -NoProxy
        if ($taskProbe.engine -eq 'surya-cli') { return $taskProbe }
    } catch { }
    return $null
}
function Test-TaskPortFree([int]$taskProbePort) {
    $taskListener=$null
    try {
        $taskListener=[System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback,$taskProbePort)
        $taskListener.Start()
        return $true
    } catch { return $false }
    finally { if ($taskListener) { try { $taskListener.Stop() } catch { } } }
}

# Windows 可能把某些端口排除在监听范围之外（例如 Hyper-V/WSL 保留的 8693-8792），
# 因此不再固定 8769：先复用已记录端口，再按实际可绑定结果自动挑选，并写入 .runtime/surya.port。
$taskSavedPort=0
if (Test-Path -LiteralPath $taskPortFile) {
    [void][int]::TryParse(((Get-Content -LiteralPath $taskPortFile -Raw) -replace '\s',''),[ref]$taskSavedPort)
}
foreach ($taskKnown in @($taskSavedPort,$Port)) {
    if ($taskKnown -le 0) { continue }
    $taskHealth=Get-TaskSuryaHealth $taskKnown
    if (-not $taskHealth) { continue }
    if (-not $taskHealth.ready) { throw ('Surya 服务已在端口 '+$taskKnown+' 运行但尚未就绪，请先运行准备Surya解析.ps1 检查依赖及模型。') }
    Set-Content -LiteralPath $taskPortFile -Value ([string]$taskKnown) -Encoding utf8NoBOM
    Write-Output "Surya 已就绪：http://127.0.0.1:$taskKnown"
    return
}
$taskCandidates=@()
foreach ($taskKnown in @($taskSavedPort,$Port)) { if ($taskKnown -gt 0) { $taskCandidates+=$taskKnown } }
$taskCandidates+=@(8801..8889); $taskCandidates+=@(9001..9099)
$taskChosen=0
foreach ($taskCandidate in ($taskCandidates | Select-Object -Unique)) {
    if (Test-TaskPortFree $taskCandidate) { $taskChosen=$taskCandidate; break }
}
if (-not $taskChosen) {
    foreach ($taskScan in (9100..9399)) { if (Test-TaskPortFree $taskScan) { $taskChosen=$taskScan; break } }
}
if (-not $taskChosen) { throw '本机没有可用于 Surya 的空闲端口，请检查端口占用与保留区间。' }
$Port=$taskChosen

$taskOut=Join-Path $taskRuntime "surya-$Port.out.log"
$taskErr=Join-Path $taskRuntime "surya-$Port.error.log"
$taskProcess=Start-Process -FilePath $taskPython -ArgumentList @('-I','-X','utf8',('"'+$taskRunner+'"'),'serve','--port',[string]$Port) -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $taskOut -RedirectStandardError $taskErr
@{
    pid=$taskProcess.Id
    runner=$taskRunner
    port=$Port
    url="http://127.0.0.1:$Port"
    started_at=(Get-Date).ToString('o')
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskRuntime "surya-$Port.process.json") -Encoding utf8NoBOM
Set-Content -LiteralPath $taskPortFile -Value ([string]$Port) -Encoding utf8NoBOM
for ($taskAttempt=0;$taskAttempt -lt 60;$taskAttempt++) {
    if ($taskProcess.HasExited) {
        throw ('Surya 启动失败（端口 '+$Port+'）：'+(Get-Content -LiteralPath $taskErr -Tail 12 -ErrorAction SilentlyContinue | Out-String))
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
throw ('Surya 尚未就绪（端口 '+$Port+'），请检查 '+$taskErr+'；若模型不完整，请重新运行 准备Surya解析.ps1。')
