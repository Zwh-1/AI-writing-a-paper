param([switch]$NoModels,[switch]$NoStart)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=$PSScriptRoot
$taskUv=Get-Command uv.exe -ErrorAction SilentlyContinue
if (-not $taskUv) { throw '需要 uv.exe 才能准备独立的 Surya 环境。请安装 uv 后重试。' }
$taskPython=Join-Path $taskRoot '.runtime\surya-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    $taskBase=Join-Path $taskRoot '.runtime\python\python.exe'
    & $taskUv.Source venv --python $taskBase (Join-Path $taskRoot '.runtime\surya-venv')
    if ($LASTEXITCODE -ne 0) { throw 'Surya 独立环境创建失败。' }
}
& $taskUv.Source pip install --python $taskPython 'torch==2.8.0' --index-url https://download.pytorch.org/whl/cpu --link-mode=copy
if ($LASTEXITCODE -ne 0) { throw 'PyTorch CPU 依赖安装失败，请检查网络后重试。' }
& $taskUv.Source pip install --python $taskPython -r (Join-Path $taskRoot 'deployment\requirements.surya.txt') --link-mode=copy
if ($LASTEXITCODE -ne 0) { throw 'Surya 依赖安装失败，请检查网络后重试。' }
if (-not $NoModels) {
    & $taskPython -I -X utf8 (Join-Path $taskRoot 'services\surya_runtime.py') prepare-models
    if ($LASTEXITCODE -ne 0) { throw 'Surya 模型未准备完成；重新运行会继续下载，日志中的错误可用于排查。' }
    & $taskPython -I -X utf8 (Join-Path $taskRoot 'services\surya_runtime.py') probe
    if ($LASTEXITCODE -ne 0) { throw 'Surya 依赖或模型检查失败。' }
    if (-not $NoStart) { & (Join-Path $taskRoot '启动Surya解析.ps1') }
}
