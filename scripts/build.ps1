param([switch]$InstallDependencies,[string]$PythonPath='')
$taskVersion=$PSVersionTable.PSVersion.ToString()
$taskEdition=$PSVersionTable.PSEdition
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$ErrorActionPreference='Stop'
$taskRoot=Split-Path -Parent $PSScriptRoot
if (-not $PythonPath) { $PythonPath=Join-Path $taskRoot '.runtime\python\python.exe' }
if (-not (Test-Path -LiteralPath $PythonPath)) { throw 'Pass -PythonPath pointing to Python 3.12+ to build a content-bound runtime identity.' }
if ($InstallDependencies) {
    if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) { throw 'Pass -PythonPath pointing to a Python 3.12+ interpreter with pip. The packaged runtime does not need pip.' }
    $taskVersionCheck=& $PythonPath -c 'import sys;print(int(sys.version_info >= (3,12)))'
    if ($LASTEXITCODE -ne 0 -or $taskVersionCheck -ne '1') { throw 'Python 3.12+ is required.' }
    & $PythonPath -m pip install --target (Join-Path $taskRoot '.runtime\python-deps') -r (Join-Path $taskRoot 'requirements.lock.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    & npm ci --prefix (Join-Path $taskRoot 'frontend') --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
}
& $PythonPath -X utf8 (Join-Path $taskRoot 'scripts\build_runtime_manifest.py') --frontend
if ($LASTEXITCODE -ne 0) { throw 'Frontend build identity generation failed.' }
# Publish assets before HTML and retain old chunks referenced by open tabs.
$taskStage = Join-Path $taskRoot ('.runtime\frontend-builds\' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $taskStage -Force | Out-Null
$taskFrontend = Join-Path $taskRoot 'frontend'
& node (Join-Path $taskRoot 'scripts\prepare-studio-assets.mjs')
if ($LASTEXITCODE -ne 0) { throw 'Frontend asset preparation failed.' }
& node (Join-Path $taskFrontend 'node_modules\typescript\bin\tsc') --noEmit --project (Join-Path $taskFrontend 'tsconfig.json')
if ($LASTEXITCODE -ne 0) { throw 'Frontend type check failed.' }
& node (Join-Path $taskFrontend 'node_modules\vite\bin\vite.js') build $taskFrontend --outDir $taskStage
if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed; existing frontend is unchanged.' }
$taskDestination = [System.IO.Path]::GetFullPath((Join-Path $taskRoot 'frontend\dist'))
$taskExpected = [System.IO.Path]::GetFullPath((Join-Path $taskRoot 'frontend')) + [System.IO.Path]::DirectorySeparatorChar
if (-not $taskDestination.StartsWith($taskExpected, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Frontend destination is outside the project.' }
New-Item -ItemType Directory -Path $taskDestination -Force | Out-Null
Get-ChildItem -LiteralPath $taskStage -Force | Where-Object { $_.Name -ne 'index.html' } | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $taskDestination -Recurse -Force }
$taskEntry = Join-Path $taskDestination 'index.html'
$taskPendingEntry = Join-Path $taskDestination ('index-' + [guid]::NewGuid().ToString('N') + '.pending')
Copy-Item -LiteralPath (Join-Path $taskStage 'index.html') -Destination $taskPendingEntry
try { [System.IO.File]::Move($taskPendingEntry, $taskEntry, $true) }
catch [System.IO.IOException] { [System.IO.File]::WriteAllText($taskEntry, [System.IO.File]::ReadAllText($taskPendingEntry)); Remove-Item -LiteralPath $taskPendingEntry }
catch [System.UnauthorizedAccessException] { [System.IO.File]::WriteAllText($taskEntry, [System.IO.File]::ReadAllText($taskPendingEntry)); Remove-Item -LiteralPath $taskPendingEntry }
& $PythonPath -X utf8 (Join-Path $taskRoot 'scripts\build_runtime_manifest.py')
if ($LASTEXITCODE -ne 0) { throw 'Runtime build identity generation failed.' }
Write-Output 'Build completed. Run the launcher to open the workbench.'
