param([int]$Port=6380,[string]$DataDirectory='',[string]$RedisExecutable='')
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskData=if ($DataDirectory) { [IO.Path]::GetFullPath($DataDirectory) } else { Join-Path $taskRoot 'data' }
$taskCache=Join-Path $taskRoot '.runtime/read-cache'
New-Item -ItemType Directory -Path $taskCache -Force | Out-Null
if (-not $RedisExecutable) {
    $taskCommand=Get-Command redis-server.exe -ErrorAction SilentlyContinue
    if (-not $taskCommand) { throw 'redis-server.exe was not found. Supply -RedisExecutable.' }
    $RedisExecutable=$taskCommand.Source
}
$taskRecord=Join-Path $taskCache 'process.json'
$taskListener=Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($taskListener) {
    $taskOwned=$false
    if (Test-Path -LiteralPath $taskRecord) {
        $taskPrevious=Get-Content -LiteralPath $taskRecord -Raw | ConvertFrom-Json
        $taskLive=Get-CimInstance Win32_Process -Filter ('ProcessId = '+$taskListener[0].OwningProcess) -ErrorAction SilentlyContinue
        $taskOwned=$taskLive -and $taskPrevious.port -eq $Port -and $taskLive.ExecutablePath -eq $RedisExecutable -and $taskLive.CommandLine.Contains('redis.conf') -and $taskLive.ProcessId -eq $taskPrevious.pid
    }
    if (-not $taskOwned) { throw ('Port '+$Port+' is occupied by another process; select another -Port.') }
} else {
    $taskConfig=Join-Path $taskCache 'redis.conf'
    @('bind 127.0.0.1',('port '+$Port),'protected-mode yes','save ""','appendonly no','maxmemory 128mb','maxmemory-policy allkeys-lru','daemonize no') | Set-Content -LiteralPath $taskConfig -Encoding utf8NoBOM
    $taskProcess=Start-Process -FilePath $RedisExecutable -ArgumentList @('redis.conf') -WorkingDirectory $taskCache -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskCache 'redis.out.log') -RedirectStandardError (Join-Path $taskCache 'redis.error.log')
    @{pid=$taskProcess.Id;port=$Port;executable=$RedisExecutable;started_at=(Get-Date).ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath $taskRecord -Encoding utf8NoBOM
    $taskReady=$false
    for ($taskAttempt=0;$taskAttempt -lt 25;$taskAttempt++) {
        if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { $taskReady=$true;break }
        if ($taskProcess.HasExited) { throw ('Redis exited; inspect '+$taskCache) }
        Start-Sleep -Milliseconds 200
    }
    if (-not $taskReady) { throw 'Redis did not become ready.' }
}
New-Item -ItemType Directory -Path $taskData -Force | Out-Null
@{redis_url=('redis://127.0.0.1:'+$Port+'/0');managed_local=$true;port=$Port} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskData 'read-cache.json') -Encoding utf8NoBOM
Write-Host ('Read cache ready at 127.0.0.1:'+$Port+' (128 MB, memory only).')
