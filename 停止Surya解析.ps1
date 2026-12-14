param([int]$Port=0)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskRuntime=Join-Path $taskRoot '.runtime'
$taskPortFile=Join-Path $taskRuntime 'surya.port'
$taskPorts=@()
if ($Port -gt 0) { $taskPorts+=$Port }
if (Test-Path -LiteralPath $taskPortFile) {
    $taskSavedPort=0
    if ([int]::TryParse(((Get-Content -LiteralPath $taskPortFile -Raw) -replace '\s',''),[ref]$taskSavedPort) -and $taskSavedPort -gt 0) { $taskPorts+=$taskSavedPort }
}
# 端口会自动挑选，所以这里按实际运行记录定位，而不是写死默认端口。
foreach ($taskRecord in @(Get-ChildItem -LiteralPath $taskRuntime -Filter 'surya-*.process.json' -ErrorAction SilentlyContinue)) {
    if ($taskRecord.Name -match '^surya-(\d+)\.process\.json$') { $taskPorts+=[int]$Matches[1] }
}
$taskPorts=@($taskPorts | Where-Object { $_ -gt 0 } | Select-Object -Unique)
if (-not $taskPorts.Count) { $taskPorts=@(8769) }
foreach ($taskPort in $taskPorts) {
    $taskState=Join-Path $taskRuntime "surya-$taskPort.process.json"
    if (-not (Test-Path -LiteralPath $taskState)) { continue }
    $taskSaved=Get-Content -LiteralPath $taskState -Raw | ConvertFrom-Json
    $taskProcess=Get-CimInstance Win32_Process -Filter ("ProcessId = "+[int]$taskSaved.pid) -ErrorAction SilentlyContinue
    if ($taskProcess -and $taskProcess.CommandLine -and $taskSaved.runner -eq (Join-Path $taskRoot 'services\surya_runtime.py') -and $taskProcess.CommandLine.Contains($taskSaved.runner)) {
        # Leave active recognition intact; stopping the workbench need not interrupt OCR.
        $taskJobs=Join-Path $taskRuntime 'surya-jobs'
        $taskActive=@(Get-ChildItem -LiteralPath $taskJobs -Filter job.json -Recurse -ErrorAction SilentlyContinue | Where-Object { (Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json).status -in @('queued','processing') })
        if ($taskActive.Count) { Write-Warning 'Surya 仍有识别任务，保留服务运行。';continue }
        # Windows venv python.exe can launch the base interpreter as a child.
        $taskChildren=@(Get-CimInstance Win32_Process -Filter ("ParentProcessId = "+[int]$taskSaved.pid) -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($taskSaved.runner) })
        Stop-Process -Id $taskSaved.pid -ErrorAction SilentlyContinue
        foreach ($taskChild in $taskChildren) {
            $taskLive=Get-CimInstance Win32_Process -Filter ("ProcessId = "+[int]$taskChild.ProcessId) -ErrorAction SilentlyContinue
            if ($taskLive -and $taskLive.CreationDate -eq $taskChild.CreationDate -and $taskLive.CommandLine -eq $taskChild.CommandLine) {
                Stop-Process -Id $taskChild.ProcessId -ErrorAction SilentlyContinue
            }
        }
        Remove-Item -LiteralPath $taskState -ErrorAction SilentlyContinue
        Write-Output "Surya 已停止（端口 $taskPort），模型和识别结果保留。"
    }
}
