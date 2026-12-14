param([int]$Port=8765,[string]$DataDirectory='',[string]$RunId='manual')
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
$taskLog=Join-Path $taskRoot ('.runtime/startup-services-'+$Port+'-'+$RunId+'.log')
& {
if (-not $DataDirectory) { $DataDirectory=Join-Path $taskRoot 'data' }
$taskIdentity=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($taskRoot+'|'+$Port)))
$taskMutex=[Threading.Mutex]::new($false,('LocalPaperWorkbenchServices-'+$taskIdentity))
$taskOwned=$false
try {
    try { $taskOwned=$taskMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $taskOwned=$true }
    if (-not $taskOwned) { return }
    $taskPython=Join-Path $taskRoot '.runtime/python/python.exe'
    if (-not (Test-Path -LiteralPath $taskPython)) { $taskPython=$env:PAPER_PYTHON }
    if (-not $taskPython -or -not (Test-Path -LiteralPath $taskPython)) { throw '未找到用于启动伴随服务的 Python 运行时。' }
    & $taskPython -I -X utf8 (Join-Path $taskRoot 'scripts/startup_local_services.py') --data $DataDirectory --port $Port --run-id $RunId --pwsh ([Environment]::ProcessPath)
    if ($LASTEXITCODE -ne 0) { throw '伴随服务启动检查未完成，请查看本次启动日志。' }
} finally {
    if ($taskOwned) { $taskMutex.ReleaseMutex() }
    $taskMutex.Dispose()
}

} *> $taskLog
