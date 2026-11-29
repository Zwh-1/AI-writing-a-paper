"""Draft preparation retains fresh scan coverage while ignoring asset paths early."""
from pathlib import Path
from test_workbench import client  # noqa: F401
from test_writing_agent import env  # noqa: F401
from app import writing_live


def test_source_scan_filters_assets_and_keeps_nested_new_sources(env,monkeypatch):
    root=env['root'];assets=root/'many-assets';assets.mkdir()
    for i in range(500):(assets/f'image-{i}.png').write_bytes(b'asset')
    (assets/'new.ts').write_text('export const newCode = true;','utf-8')
    (assets/'AGENTS.md').write_text('project instructions','utf-8')
    (assets/'.env.ts').write_text('excluded scope','utf-8')
    result=writing_live.repository_status(env['pid'])
    assert {'many-assets/new.ts','many-assets/AGENTS.md'}<=set(result['changed_files'])
    assert not any('.png' in name or '.env' in name for name in result['changed_files'])
    (assets/'new.ts').unlink();(assets/'AGENTS.md').unlink()
    assert not writing_live.repository_status(env['pid'])['changed']
