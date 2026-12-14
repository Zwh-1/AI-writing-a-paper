param([int]$Port=8765,[string]$DataDirectory='',[switch]$NoBrowser,[switch]$SkipSeed)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskRuntime=Join-Path $taskRoot '.runtime'
$taskClock=[Diagnostics.Stopwatch]::StartNew()
$taskSeeded=$false
. (Join-Path $taskRoot 'scripts/startup-runtime.ps1')
New-Item -ItemType Directory -Path $taskRuntime -Force | Out-Null
$taskData=if ($DataDirectory) { [IO.Path]::GetFullPath($DataDirectory) } else { Join-Path $taskRoot 'data' }
$taskRunner=Join-Path $taskRoot 'runner.py'
$taskSessionPath=Join-Path $taskRuntime ('session-'+$Port+'.json')
$taskProcessState=Join-Path $taskRuntime ('processes-'+$Port+'.json')
$taskPythonPaths=@((Join-Path $taskRoot '.runtime/python/python.exe'),$env:PAPER_PYTHON,'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe')
$taskReady=$false
try { $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 1 -NoProxy;$taskReady=$taskHealth.status -eq 'ok' } catch { }
if ($taskReady) {
    # Repair missing companions even when a busy workbench cannot reload yet.
    try { Start-StartupServices -Root $taskRoot -Port $Port -DataDirectory $taskData } catch { Write-Warning ('伴随服务启动失败：'+$_.Exception.Message) }
    $taskSession=Read-StartupJson $taskSessionPath
    if (-not $taskSession -or -not $taskSession.data_directory -or [IO.Path]::GetFullPath($taskSession.data_directory) -ne $taskData) { throw 'The running instance uses another or unverified data directory. Stop it first or use another -Port.' }
    $taskRegistered=Read-StartupJson $taskProcessState
    if ($taskRegistered -and $taskRegistered.runner -eq $taskRunner -and $taskRegistered.server_pid -eq $taskSession.pid) {
        $taskServerStart=if ($taskRegistered.server_started_at) { $taskRegistered.server_started_at } else { $taskRegistered.started_at }
        $taskWorkerStart=if ($taskRegistered.worker_started_at) { $taskRegistered.worker_started_at } else { $taskRegistered.started_at }
        $taskServerProcess=Get-StartupProcess -ProcessId $taskRegistered.server_pid -Executables $taskPythonPaths -StartedAt $taskServerStart
        $taskWorkerProcess=Get-StartupProcess -ProcessId $taskRegistered.worker_pid -Executables $taskPythonPaths -StartedAt $taskWorkerStart
        if ($taskServerProcess -and $taskWorkerProcess) {
            $taskState=Get-StartupRuntimeState -Port $Port -Runtime $taskRuntime -DataDirectory $taskData
            if ((Test-StartupRuntimeCurrent $taskState) -and (Test-StartupFrontendCurrent -Root $taskRoot -Fingerprint $taskState.source.source_fingerprint)) {
                if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/#token=$([uri]::EscapeDataString($taskSession.bootstrap_token))" }
                Write-Output "Paper Workbench is ready: http://127.0.0.1:$Port/"
                try { Start-StartupServices -Root $taskRoot -Port $Port -DataDirectory $taskData } catch { Write-Warning ('伴随服务启动失败：'+$_.Exception.Message) }
                Write-StartupReceipt -Runtime $taskRuntime -Port $Port -Mode 'reuse' -Clock $taskClock -BrowserRequested (-not $NoBrowser)
                return
            }
        }
    }
}
$taskIdentity=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes(($taskRoot+'|'+$Port).ToUpperInvariant())))
$taskLaunchMutex=[Threading.Mutex]::new($false,('Local\PaperWorkbenchLaunch-'+$taskIdentity))
$taskLaunchOwned=$false
try {
    try { $taskLaunchOwned=$taskLaunchMutex.WaitOne([TimeSpan]::FromSeconds(90)) } catch [Threading.AbandonedMutexException] { $taskLaunchOwned=$true }
    if (-not $taskLaunchOwned) { throw 'Another startup is still preparing this workbench.' }
    $taskPython=$null
    foreach ($taskCandidate in $taskPythonPaths) {
        if ($taskCandidate -and (Test-Path -LiteralPath $taskCandidate)) {
            $taskCheck=& $taskCandidate -c 'import sys;print(int(sys.version_info >= (3,12)))'
            if ($LASTEXITCODE -eq 0 -and $taskCheck -eq '1') { $taskPython=$taskCandidate;break }
        }
    }
    if (-not $taskPython) { throw 'Python 3.12+ was not found. Set PAPER_PYTHON to the installed interpreter.' }
    $env:PYTHONUTF8='1';$env:PAPER_PORT=[string]$Port
    if ($DataDirectory) { $env:PAPER_DATA_DIR=$taskData } else { Remove-Item Env:PAPER_DATA_DIR -ErrorAction SilentlyContinue }
    $taskReady=$false
    try { $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 2 -NoProxy;$taskReady=$taskHealth.status -eq 'ok' } catch { }
    if (-not $taskReady) {
        if (Test-Path -LiteralPath (Join-Path $taskRoot 'frontend/vite.config.ts')) {
            $taskProbe=& $taskPython -X utf8 (Join-Path $taskRoot 'scripts/build_runtime_manifest.py') --root $taskRoot --frontend --output (Join-Path $taskRuntime 'startup-source.json')
            if ($LASTEXITCODE -ne 0) { throw 'Cannot compute the current frontend source identity.' }
            $taskSource=$taskProbe | ConvertFrom-Json
            $null=Sync-StartupFrontend -Root $taskRoot -Python $taskPython -Fingerprint $taskSource.source_fingerprint
        }
        if (-not $SkipSeed -and (-not [IO.File]::Exists((Join-Path $taskData 'workbench.sqlite3')) -or ([IO.FileInfo]::new((Join-Path $taskData 'workbench.sqlite3'))).Length -eq 0)) {
            & $taskPython -X utf8 $taskRunner seed
            if ($LASTEXITCODE -ne 0) { throw 'Project initialization failed.' }
            $taskSeeded=$true
        }
        $taskServer=Start-Process -FilePath $taskPython -ArgumentList @('-X','utf8',('"'+$taskRunner+'"'),'server') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRuntime ('server-'+$Port+'.out.log')) -RedirectStandardError (Join-Path $taskRuntime ('server-'+$Port+'.error.log'))
        $taskWorker=Start-Process -FilePath $taskPython -ArgumentList @('-X','utf8',('"'+$taskRunner+'"'),'worker') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRuntime ('worker-'+$Port+'.out.log')) -RedirectStandardError (Join-Path $taskRuntime ('worker-'+$Port+'.error.log'))
        @{server_pid=$taskServer.Id;worker_pid=$taskWorker.Id;runner=$taskRunner;data_directory=$taskData;started_at=(Get-Date).ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath $taskProcessState -Encoding utf8NoBOM
        for ($taskAttempt=0;$taskAttempt -lt 40;$taskAttempt++) {
            try { $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 1 -NoProxy;if ($taskHealth.status -eq 'ok') { $taskReady=$true;break } } catch { }
            Start-Sleep -Milliseconds 250
        }
    }
    if (-not $taskReady) { throw "Server did not become ready. Inspect .runtime/server-$Port.error.log." }
    $taskState=Get-StartupRuntimeState -Port $Port -Runtime $taskRuntime -DataDirectory $taskData
    $taskRegistered=Read-StartupJson $taskProcessState
    $taskSession=Read-StartupJson $taskSessionPath
    if (-not $taskRegistered -or $taskRegistered.runner -ne $taskRunner -or $taskRegistered.server_pid -ne $taskSession.pid) { throw 'The running processes are not owned by this workbench launcher.' }
    $taskNeedsVersionUpdate=$taskState.server.source_fingerprint -ne $taskState.source.source_fingerprint -or @($taskState.readiness.issues | Where-Object { $_ -ne 'worker_unavailable' }).Count -gt 0 -or -not (Test-StartupFrontendCurrent -Root $taskRoot -Fingerprint $taskState.source.source_fingerprint)
    if ($taskNeedsVersionUpdate) { Assert-StartupUpdateIdle $taskState }
    $taskWorkerStart=if ($taskRegistered.worker_started_at) { $taskRegistered.worker_started_at } else { $taskRegistered.started_at }
    $taskWorkerProcess=Get-StartupProcess -ProcessId $taskRegistered.worker_pid -Executables $taskPythonPaths -StartedAt $taskWorkerStart
    if (-not $taskWorkerProcess) {
        $taskRecoveredWorker=Start-Process -FilePath $taskPython -ArgumentList @('-X','utf8',('"'+$taskRunner+'"'),'worker') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRuntime ('worker-'+$Port+'.out.log')) -RedirectStandardError (Join-Path $taskRuntime ('worker-'+$Port+'.error.log'))
        $taskRegistered.worker_pid=$taskRecoveredWorker.Id
        $taskRegistered | Add-Member -NotePropertyName worker_started_at -NotePropertyValue (Get-Date).ToString('o') -Force
        $taskRegistered | ConvertTo-Json | Set-Content -LiteralPath $taskProcessState -Encoding utf8NoBOM
    }
    $taskState=Wait-StartupWorker -Port $Port -Runtime $taskRuntime -DataDirectory $taskData
    $taskFrontendChanged=$false
    if (-not (Test-StartupRuntimeCurrent $taskState) -or -not (Test-StartupFrontendCurrent -Root $taskRoot -Fingerprint $taskState.source.source_fingerprint)) {
        Assert-StartupUpdateIdle $taskState
        $taskFrontendChanged=Sync-StartupFrontend -Root $taskRoot -Python $taskPython -Fingerprint $taskState.source.source_fingerprint
        Write-Output '检测到运行版本滞后，正在预检并安全更新服务与工作进程。'
        & (Join-Path $taskRoot 'scripts/重载工作台.ps1') -Port $Port -DataDirectory $taskData | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'Runtime synchronization failed; existing task checkpoints were preserved.' }
        $taskState=Get-StartupRuntimeState -Port $Port -Runtime $taskRuntime -DataDirectory $taskData
    }
    if (-not (Test-StartupRuntimeCurrent $taskState) -or -not (Test-StartupFrontendCurrent -Root $taskRoot -Fingerprint $taskState.source.source_fingerprint)) { throw '启动期间源码仍有变化，尚未加载一致版本；请在保存修改后重新启动。' }
    $taskSession=Read-StartupJson $taskSessionPath
    Write-Output "Paper Workbench is ready: http://127.0.0.1:$Port/"
    if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/#token=$([uri]::EscapeDataString($taskSession.bootstrap_token))" }
    try { Start-StartupServices -Root $taskRoot -Port $Port -DataDirectory $taskData } catch { Write-Warning ('伴随服务启动失败：'+$_.Exception.Message) }
    Write-StartupReceipt -Runtime $taskRuntime -Port $Port -Mode 'start-or-recover' -Clock $taskClock -BrowserRequested (-not $NoBrowser) -Seeded $taskSeeded
} catch {
    @{error=$_.Exception.Message;recorded_at=(Get-Date).ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskRuntime ('startup-error-'+$Port+'.json')) -Encoding utf8NoBOM
    throw
} finally {
    if ($taskLaunchOwned) { $taskLaunchMutex.ReleaseMutex() }
    $taskLaunchMutex.Dispose()
}
