param(
    [Parameter(Mandatory=$true)]
    [string]$TargetDataDir
)

if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') {
    throw 'Requires PowerShell > 7.6.0 Core'
}
$ErrorActionPreference='Stop'
$repo=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$allowedRoot=[IO.Path]::GetFullPath((Join-Path $repo '.runtime\knowledge-rebuilds'))
$target=[IO.Path]::GetFullPath($TargetDataDir)
$prefix=$allowedRoot.TrimEnd([IO.Path]::DirectorySeparatorChar,[IO.Path]::AltDirectorySeparatorChar)+[IO.Path]::DirectorySeparatorChar
if (-not $target.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
    throw "Target must be inside the ignored rebuild workspace: $allowedRoot"
}
$currentData=[IO.Path]::GetFullPath((Join-Path $repo 'data'))
if ($target.Equals($currentData,[StringComparison]::OrdinalIgnoreCase)) {
    throw 'Refusing to initialize the current data directory in place'
}
if (Test-Path -LiteralPath $target) {
    if ((Get-ChildItem -LiteralPath $target -Force | Measure-Object).Count -gt 0) {
        throw "Target is not empty; choose a new directory: $target"
    }
} else {
    New-Item -ItemType Directory -Path $target -Force | Out-Null
}
$python=Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Project Python environment not found: $python" }
$oldData=$env:PAPER_DATA_DIR; $oldPythonPath=$env:PYTHONPATH
try {
    $env:PAPER_DATA_DIR=$target
    $env:PYTHONPATH=(Join-Path $repo 'backend')
    Push-Location $repo
    try {
        & $python (Join-Path $repo 'scripts\initialize_clean_knowledge_data.py')
        if ($LASTEXITCODE -ne 0) { throw "Clean database initialization failed with exit code $LASTEXITCODE" }
    } finally { Pop-Location }
} finally {
    if ($null -eq $oldData) { Remove-Item Env:PAPER_DATA_DIR -ErrorAction SilentlyContinue } else { $env:PAPER_DATA_DIR=$oldData }
    if ($null -eq $oldPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue } else { $env:PYTHONPATH=$oldPythonPath }
}
