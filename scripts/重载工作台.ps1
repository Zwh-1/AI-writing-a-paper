param([int]$Port=8765,[string]$DataDirectory='',[switch]$AllowQueued,[switch]$CheckpointLocalParsers)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
$taskReloadIdentity=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes(($taskRoot+'|'+$Port).ToUpperInvariant())))
$taskReloadMutex=[Threading.Mutex]::new($false,('Local\PaperWorkbenchLaunch-'+$taskReloadIdentity))
$taskReloadOwned=$false
try {
    try { $taskReloadOwned=$taskReloadMutex.WaitOne([TimeSpan]::FromSeconds(90)) } catch [Threading.AbandonedMutexException] { $taskReloadOwned=$true }
    if (-not $taskReloadOwned) { throw 'Another runtime update is still in progress; no processes were stopped.' }
$taskPython=Join-Path $taskRoot '.runtime\python\python.exe'
$taskGuard=Join-Path $PSScriptRoot 'runtime_reload_guard.py'
$taskRunner=Join-Path $taskRoot 'runner.py'
$taskSession=Get-Content -LiteralPath (Join-Path $taskRoot ('.runtime\session-'+$Port+'.json')) -Raw | ConvertFrom-Json
if (-not $DataDirectory) { $DataDirectory=$taskSession.data_directory }
$taskData=[System.IO.Path]::GetFullPath($DataDirectory)
$taskReceipt=Join-Path $taskRoot ('.runtime\safe-reload-'+$Port+'-'+(Get-Date -Format 'yyyyMMdd-HHmmssfff')+'.json')
$taskQueueArgs=@()
if ($AllowQueued) { $taskQueueArgs+=@('--allow-queued') }
if ($CheckpointLocalParsers) { $taskQueueArgs+=@('--checkpoint-local-parsers') }
$taskSnapshotText=& $taskPython -X utf8 $taskGuard snapshot @taskQueueArgs --port $Port --data $taskData --receipt $taskReceipt
if ($LASTEXITCODE -ne 0) { throw '更新预检未通过，未停止任何进程。' }
$taskSnapshot=$taskSnapshotText | ConvertFrom-Json
$taskRegistered=Get-Content -LiteralPath (Join-Path $taskRoot ('.runtime\processes-'+$Port+'.json')) -Raw | ConvertFrom-Json
$taskServer=Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = '+$taskSnapshot.server_pid)
$taskWorker=Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = '+$taskRegistered.worker_pid)
foreach ($taskProcess in @($taskServer,$taskWorker)) {
    if (-not $taskProcess -or -not $taskProcess.CommandLine -or -not $taskProcess.CommandLine.Contains($taskRunner)) { throw '进程身份与本项目启动器不一致，未停止进程。' }
}
$taskChildren=@(Get-CimInstance -ClassName Win32_Process -Filter ('ParentProcessId = '+$taskWorker.ProcessId) | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($taskRunner) })
$taskStopped=$false
try {
    & $taskPython -X utf8 $taskGuard drain --port $Port --data $taskData --receipt $taskReceipt | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '排空复核未通过，未停止任何进程。' }
    Stop-Process -Id $taskWorker.ProcessId -Force
    $taskStopped=$true
    foreach ($taskChild in $taskChildren) { Stop-Process -Id $taskChild.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($taskOldIdentity in @($taskWorker.ProcessId)+@($taskChildren | ForEach-Object ProcessId)) {
        $taskHeartbeat=Join-Path $taskData ('tmp\runtime-workers\'+$taskOldIdentity+'.json')
        if (Test-Path -LiteralPath $taskHeartbeat) { Remove-Item -LiteralPath $taskHeartbeat }
    }
    if ($CheckpointLocalParsers) {
        & $taskPython -X utf8 $taskGuard checkpoint-parsers --port $Port --data $taskData --receipt $taskReceipt | Out-Null
        if ($LASTEXITCODE -ne 0) { throw '解析检查点保存失败，已保留排空状态；未停止服务端。' }
    }
    Stop-Process -Id $taskServer.ProcessId -Force
    $env:PAPER_PORT=[string]$Port
    $env:PAPER_DATA_DIR=$taskData
    $env:PYTHONUTF8='1'
    $taskNewServer=Start-Process -FilePath $taskPython -ArgumentList @('-X','utf8',('"'+$taskRunner+'"'),'server') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRoot ('.runtime\server-'+$Port+'.out.log')) -RedirectStandardError (Join-Path $taskRoot ('.runtime\server-'+$Port+'.error.log'))
    $taskNewWorker=Start-Process -FilePath $taskPython -ArgumentList @('-X','utf8',('"'+$taskRunner+'"'),'worker') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRoot ('.runtime\worker-'+$Port+'.out.log')) -RedirectStandardError (Join-Path $taskRoot ('.runtime\worker-'+$Port+'.error.log'))
    @{server_pid=$taskNewServer.Id;worker_pid=$taskNewWorker.Id;runner=$taskRunner;data_directory=$taskData;started_at=(Get-Date).ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskRoot ('.runtime\processes-'+$Port+'.json')) -Encoding utf8NoBOM
    $taskReady=$false
    for ($taskAttempt=0; $taskAttempt -lt 40; $taskAttempt++) {
        try {
            $taskHealth=Invoke-RestMethod -Uri ('http://127.0.0.1:'+$Port+'/api/v1/health') -TimeoutSec 1 -NoProxy
            if ($taskHealth.status -eq 'ok') { $taskReady=$true;break }
        } catch { }
        Start-Sleep -Milliseconds 250
    }
    if (-not $taskReady) { throw '新服务未就绪；已保留排空状态与更新回执。' }
    # The child publishes readiness independently of the HTTP server.
    Start-Sleep -Milliseconds 800
    $taskVerifiedText=& $taskPython -X utf8 $taskGuard verify --port $Port --data $taskData --receipt $taskReceipt
    if ($LASTEXITCODE -ne 0) { throw '更新后的版本或台账复核未通过；未解除排空。' }
    & $taskPython -X utf8 $taskGuard restore-drain --port $Port --data $taskData --receipt $taskReceipt | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '恢复原排空设置失败，请依据回执检查。' }
    $taskVerifiedText
} finally {
    if (-not $taskStopped) {
        & $taskPython -X utf8 $taskGuard restore-drain --port $Port --data $taskData --receipt $taskReceipt | Out-Null
    }
}

} finally {
    if ($taskReloadOwned) { $taskReloadMutex.ReleaseMutex() }
    $taskReloadMutex.Dispose()
}
