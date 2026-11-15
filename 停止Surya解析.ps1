param([int]$Port=8769)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskState=Join-Path $PSScriptRoot ".runtime\surya-$Port.process.json"
if (-not (Test-Path -LiteralPath $taskState)) { return }
$taskSaved=Get-Content -LiteralPath $taskState -Raw | ConvertFrom-Json
$taskProcess=Get-CimInstance Win32_Process -Filter ("ProcessId = "+[int]$taskSaved.pid) -ErrorAction SilentlyContinue
if ($taskProcess -and $taskProcess.CommandLine -and $taskSaved.runner -eq (Join-Path $PSScriptRoot 'services\surya_runtime.py') -and $taskProcess.CommandLine.Contains($taskSaved.runner)) {
    # Leave active recognition intact; stopping the workbench need not interrupt OCR.
    $taskJobs=Join-Path $PSScriptRoot '.runtime\surya-jobs'
    $taskActive=@(Get-ChildItem -LiteralPath $taskJobs -Filter job.json -Recurse -ErrorAction SilentlyContinue | Where-Object { (Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json).status -in @('queued','processing') })
    if ($taskActive.Count) { Write-Warning 'Surya 仍有识别任务，保留服务运行。';return }
    # Windows venv python.exe can launch the base interpreter as a child.
    $taskChildren=@(Get-CimInstance Win32_Process -Filter ("ParentProcessId = "+[int]$taskSaved.pid) -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($taskSaved.runner) })
    Stop-Process -Id $taskSaved.pid -ErrorAction SilentlyContinue
    foreach ($taskChild in $taskChildren) {
        $taskLive=Get-CimInstance Win32_Process -Filter ("ProcessId = "+[int]$taskChild.ProcessId) -ErrorAction SilentlyContinue
        if ($taskLive -and $taskLive.CreationDate -eq $taskChild.CreationDate -and $taskLive.CommandLine -eq $taskChild.CommandLine) {
            Stop-Process -Id $taskChild.ProcessId -ErrorAction SilentlyContinue
        }
    }
    Write-Output 'Surya 已停止，模型和识别结果保留。'
}
