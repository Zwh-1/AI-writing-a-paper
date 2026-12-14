if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }

function Read-StartupJson([string]$Path) {
    try { return [IO.File]::ReadAllText($Path) | ConvertFrom-Json -ErrorAction Stop } catch { return $null }
}

function Get-StartupProcess([int]$ProcessId,[string[]]$Executables,[string]$StartedAt) {
    if ($ProcessId -le 0 -or -not $StartedAt) { return $null }
    try {
        $taskProcess=[Diagnostics.Process]::GetProcessById($ProcessId)
        $taskPath=$taskProcess.MainModule.FileName
        $taskAllowed=@($Executables | Where-Object { $_ } | ForEach-Object { [IO.Path]::GetFullPath($_) })
        if ([IO.Path]::GetFullPath($taskPath) -notin $taskAllowed) { return $null }
        $taskExpected=[DateTimeOffset]::Parse($StartedAt).UtcDateTime
        if ([Math]::Abs(($taskProcess.StartTime.ToUniversalTime()-$taskExpected).TotalSeconds) -gt 30) { return $null }
        return $taskProcess
    } catch { return $null }
}

function Write-StartupReceipt([string]$Runtime,[int]$Port,[string]$Mode,[Diagnostics.Stopwatch]$Clock,[bool]$BrowserRequested,[bool]$Seeded=$false) {
    @{schema='workbench.startup.v1';mode=$Mode;elapsed_ms=$Clock.ElapsedMilliseconds;browser_requested=$BrowserRequested;seed_executed=$Seeded;optional_services_deferred=$true;services_status_file=(Join-Path $Runtime ('startup-services-'+$Port+'.status.json'));recorded_at=(Get-Date).ToString('o')} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Runtime ('startup-'+$Port+'.json')) -Encoding utf8NoBOM
}

function Start-StartupServices([string]$Root,[int]$Port,[string]$DataDirectory) {
    $taskRuntime=Join-Path $Root '.runtime'
    $taskShell=[Environment]::ProcessPath
    $taskState=Read-StartupJson (Join-Path $taskRuntime ('startup-services-'+$Port+'.json'))
    if ($taskState -and (Get-StartupProcess -ProcessId $taskState.pid -Executables @($taskShell) -StartedAt $taskState.started_at)) { return }
    $taskId=[Guid]::NewGuid().ToString('N').Substring(0,8)
    $taskArguments=@('-NoLogo','-NoProfile','-NonInteractive','-WindowStyle','Hidden','-ExecutionPolicy','Bypass','-File',('"'+(Join-Path $Root 'scripts/startup-services.ps1')+'"'),'-Port',[string]$Port,'-DataDirectory',('"'+$DataDirectory+'"'),'-RunId',$taskId)
    $taskChild=Start-Process -FilePath $taskShell -ArgumentList $taskArguments -WorkingDirectory $Root -WindowStyle Hidden -PassThru
    @{pid=$taskChild.Id;started_at=(Get-Date).ToString('o');port=$Port;run_id=$taskId} | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $taskRuntime ('startup-services-'+$Port+'.json')) -Encoding utf8NoBOM
}

function Get-StartupRuntimeState([int]$Port,[string]$Runtime,[string]$DataDirectory) {
    $taskSession=Read-StartupJson (Join-Path $Runtime ('session-'+$Port+'.json'))
    if (-not $taskSession -or -not $taskSession.data_directory -or [IO.Path]::GetFullPath($taskSession.data_directory) -ne [IO.Path]::GetFullPath($DataDirectory)) { throw 'The running instance uses another or unverified data directory. Stop it first or use another -Port.' }
    $taskAuth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/session" -Method Post -ContentType 'application/json' -Body (@{token=$taskSession.bootstrap_token}|ConvertTo-Json -Compress) -SessionVariable taskHttp -TimeoutSec 5 -NoProxy
    $taskState=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/runtime/status" -WebSession $taskHttp -TimeoutSec 10 -NoProxy
    if (-not $taskState.source.source_fingerprint -or -not $taskState.server.source_fingerprint -or $taskState.server.pid -ne $taskSession.pid) { throw 'Cannot verify this workbench runtime identity.' }
    return $taskState
}

function Test-StartupRuntimeCurrent($State) {
    if (-not $State -or $State.server.source_fingerprint -ne $State.source.source_fingerprint) { return $false }
    if (-not $State.readiness.worker_ready -or @($State.readiness.issues).Count -gt 0) { return $false }
    $taskHealthy=@($State.workers | Where-Object { $_.status -eq 'healthy' })
    if ($taskHealthy.Count -eq 0) { return $false }
    return @($taskHealthy | Where-Object { $_.source_fingerprint -ne $State.source.source_fingerprint }).Count -eq 0
}

function Test-StartupFrontendCurrent([string]$Root,[string]$Fingerprint) {
    if (-not (Test-Path -LiteralPath (Join-Path $Root 'frontend/vite.config.ts'))) { return $true }
    $taskBuild=Read-StartupJson (Join-Path $Root 'frontend/dist/build-info.json')
    return [bool]($taskBuild -and $taskBuild.source_fingerprint -eq $Fingerprint -and (Test-Path -LiteralPath (Join-Path $Root 'frontend/dist/index.html')))
}

function Assert-StartupUpdateIdle($State) {
    if ($State.drain.active_tasks -gt 0 -or $State.drain.queued_tasks -gt 0 -or $State.drain.inflight_requests -gt 0) { throw '当前仍有执行、排队任务或在途请求；未停止进程。请完成当前执行后重新打开启动器更新版本。' }
}

function Sync-StartupFrontend([string]$Root,[string]$Python,[string]$Fingerprint) {
    if (Test-StartupFrontendCurrent -Root $Root -Fingerprint $Fingerprint) { return $false }
    $taskNode=$null
    foreach ($taskCandidate in @($env:PAPER_NODE,(Join-Path $Root '.runtime/node/bin/node.exe'),'C:/Users/abcta/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe')) {
        if ($taskCandidate -and (Test-Path -LiteralPath $taskCandidate)) { $taskNode=$taskCandidate;break }
    }
    if (-not $taskNode) { $taskCommand=Get-Command node.exe -ErrorAction SilentlyContinue;if ($taskCommand) { $taskNode=$taskCommand.Source } }
    if (-not $taskNode) { throw '前端版本需要更新，但未找到Node.js；未启动不一致的版本。' }
    $taskFrontend=Join-Path $Root 'frontend'
    foreach ($taskDependency in @('node_modules/typescript/bin/tsc','node_modules/vite/bin/vite.js')) {
        if (-not (Test-Path -LiteralPath (Join-Path $taskFrontend $taskDependency))) { throw '前端构建依赖缺失；请先安装项目依赖，再启动当前版本。' }
    }
    Write-Host '检测到页面构建落后，正在同步当前源码版本。'
    $taskPriorPython=$env:PAPER_PYTHON;$env:PAPER_PYTHON=$Python
    Push-Location $taskFrontend
    try {
        & $taskNode 'node_modules/typescript/bin/tsc' --noEmit | Out-Host
        if ($LASTEXITCODE -ne 0) { throw '前端类型检查未通过；未重载服务。' }
        & $taskNode (Join-Path $Root 'scripts/prepare-studio-assets.mjs') | Out-Host
        if ($LASTEXITCODE -ne 0) { throw '前端资源准备失败；未重载服务。' }
        & $taskNode 'node_modules/vite/bin/vite.js' build --logLevel warn | Out-Host
        if ($LASTEXITCODE -ne 0) { throw '前端构建或源码一致性检查失败；未重载服务。' }
    } finally {
        Pop-Location
        if ($null -ne $taskPriorPython) { $env:PAPER_PYTHON=$taskPriorPython } else { Remove-Item Env:PAPER_PYTHON -ErrorAction SilentlyContinue }
    }
    return $true
}

function Wait-StartupWorker([int]$Port,[string]$Runtime,[string]$DataDirectory) {
    $taskUntil=[DateTime]::UtcNow.AddSeconds(20)
    do {
        $taskState=Get-StartupRuntimeState -Port $Port -Runtime $Runtime -DataDirectory $DataDirectory
        if ($taskState.readiness.worker_ready) { return $taskState }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $taskUntil)
    throw '执行器尚未就绪；请检查工作进程日志。'
}

# 端口探测：Windows 的 Hyper-V/WinNAT 会动态保留一段 TCP 端口（netsh int ipv4 show excludedportrange），
# 落在保留段内的端口即使无人监听也会以 WinError 10013 拒绝绑定。启动前探测可用端口，避免整机重启后端口被占用导致启动失败。
function Test-WorkbenchPortServing([int]$Port) {
    try { $taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 2 -NoProxy; return [bool]($taskHealth -and $taskHealth.status -eq 'ok') } catch { return $false }
}

function Test-WorkbenchPortBindable([int]$Port) {
    $taskListener=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,$Port)
    try { $taskListener.Start(); return $true } catch { return $false } finally { try { $taskListener.Stop() } catch { } }
}

function Resolve-WorkbenchPort([int]$Requested,[int[]]$Preferred=@(8890,9000,8888)) {
    if (Test-WorkbenchPortServing $Requested) { return $Requested }
    if (Test-WorkbenchPortBindable $Requested) { return $Requested }
    $taskCandidates=@($Preferred | Where-Object { $_ -ne $Requested })
    for ($taskOffset=1;$taskOffset -le 250;$taskOffset++) {
        $taskCandidate=$Requested+$taskOffset
        if ($taskCandidate -le 65535) { $taskCandidates+=$taskCandidate }
    }
    foreach ($taskCandidate in $taskCandidates) {
        if (Test-WorkbenchPortServing $taskCandidate) { return $taskCandidate }
        if (Test-WorkbenchPortBindable $taskCandidate) { return $taskCandidate }
    }
    return 0
}
