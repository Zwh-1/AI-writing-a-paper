from pathlib import Path
import json, os, shutil, subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
PWSH = os.environ.get('PAPER_TEST_PWSH') or shutil.which('pwsh.exe')
SHORTCUT = ROOT.parent / '启动砚台论文工作台.ps1'
pytestmark = pytest.mark.skipif(os.name != 'nt' or not PWSH or not SHORTCUT.is_file(), reason='Windows PowerShell and desktop launcher required')
CHECK = "if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }"


def build_fixture(root, fail_signature='10013'):
    project = root / 'paper-workbench'
    (project / 'scripts').mkdir(parents=True)
    (project / '.runtime').mkdir()
    (project / 'data').mkdir()
    shutil.copy2(SHORTCUT, root / SHORTCUT.name)
    (project / 'scripts/startup-runtime.ps1').write_text(CHECK + r'''
function Read-StartupJson([string]$Path) { try { return [IO.File]::ReadAllText($Path) | ConvertFrom-Json } catch { return $null } }
function Resolve-WorkbenchPort([int]$Requested) { return $Requested }
function Get-StartupRuntimeState([int]$Port,[string]$Runtime,[string]$DataDirectory) {
  return [pscustomobject]@{source=[pscustomobject]@{source_fingerprint='fixture'};server=[pscustomobject]@{source_fingerprint='fixture'};drain=[pscustomobject]@{active_tasks=0;queued_tasks=0;inflight_requests=0};readiness=[pscustomobject]@{worker_ready=$true;issues=@()}}
}
function Test-StartupRuntimeCurrent($State) { return $true }
function Test-StartupFrontendCurrent([string]$Root,[string]$Fingerprint) { return $true }
function Start-StartupServices([string]$Root,[int]$Port,[string]$DataDirectory) { }
''',encoding='utf-8')
    (project / '启动论文工作台.ps1').write_text(f'''param([int]$Port=8765,[string]$DataDirectory='', [switch]$NoBrowser)
if ($Port -eq 8765) {{ [Console]::Error.WriteLine('ERROR: [winerror {fail_signature}] denied bind'); exit 1 }}
@{{pid=$PID;data_directory=(Join-Path $PSScriptRoot 'data');bootstrap_token='fixture-token'}} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot ('.runtime/session-'+$Port+'.json'))
exit 0
''',encoding='utf-8')
    return project


def test_shortcut_retries_only_confirmed_windows_port_bind_denial(tmp_path):
    project=build_fixture(tmp_path)
    result=subprocess.run([PWSH,'-NoLogo','-NoProfile','-NonInteractive','-File',str(tmp_path/SHORTCUT.name),'-NoBrowser'],cwd=tmp_path,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    assert result.returncode==0,result.stderr
    receipt=json.loads((project/'.runtime/shortcut-launch-8766.json').read_text(encoding='utf-8-sig'))
    assert receipt['status']=='ready' and receipt['port']==8766
    assert '备用端口 8766 重试' in (project/'.runtime/shortcut-launch-8766.log').read_text(encoding='utf-8-sig')


def test_shortcut_does_not_retry_non_port_startup_failures(tmp_path):
    project=build_fixture(tmp_path,'APP_FAILURE')
    result=subprocess.run([PWSH,'-NoLogo','-NoProfile','-NonInteractive','-File',str(tmp_path/SHORTCUT.name),'-NoBrowser'],cwd=tmp_path,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    assert result.returncode!=0
    assert not (project/'.runtime/session-8766.json').exists()
