param(
    [Parameter(Mandatory=$true)]
    [string]$DataDirectory,
    [int]$Port=8777,
    [switch]$NoBrowser
)
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') {
    throw 'Requires PowerShell > 7.6.0 Core'
}
$ErrorActionPreference='Stop'
$repo=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$allowed=[IO.Path]::GetFullPath((Join-Path $repo '.runtime\knowledge-rebuilds'))
$target=[IO.Path]::GetFullPath($DataDirectory)
$prefix=$allowed.TrimEnd([IO.Path]::DirectorySeparatorChar,[IO.Path]::AltDirectorySeparatorChar)+[IO.Path]::DirectorySeparatorChar
if (-not $target.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
    throw "Clean-workspace data must remain under $allowed"
}
if (-not (Test-Path -LiteralPath (Join-Path $target 'workbench.sqlite3'))) {
    throw 'No initialized clean database found. Run prepare_clean_knowledge_data.ps1 first.'
}
$startup=Join-Path $repo '启动论文工作台.ps1'
$arguments=@{Port=$Port;DataDirectory=$target;SkipSeed=$true;NoBrowser=[bool]$NoBrowser}
& $startup @arguments
$launchSucceeded=$?
if (-not $launchSucceeded) { throw 'Workbench startup failed.' }
