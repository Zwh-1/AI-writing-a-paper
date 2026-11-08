"""Explicit installation only; portable builds bundle the resulting directory."""
import argparse,hashlib,json,subprocess,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--uv',type=Path);parser.add_argument('--manifest-only',action='store_true');options=parser.parse_args()
    target=ROOT/'.runtime/deepagents-deps';lock=ROOT/'deployment/requirements-deepagents.lock.txt'
    if not options.manifest_only:
        if not options.uv:parser.error('--uv is required for installation')
        subprocess.run([str(options.uv),'pip','install','--python',sys.executable,'--target',str(target),'--require-hashes','--requirement',str(lock)],check=True)
    files={p.relative_to(target).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(target.rglob('*')) if p.is_file() and '__pycache__' not in p.parts and p.suffix not in ('.pyc','.pyo','.pyi','.map','.log','.tmp','.part')}
    (ROOT/'.runtime/deepagents-manifest.json').write_text(json.dumps({'sdk':'0.7.34','lock_hash':hashlib.sha256(lock.read_bytes()).hexdigest(),'files':files},sort_keys=True,indent=2),encoding='utf-8')
    print('Deep Agents isolated environment installed and hashed.')
if __name__=='__main__':main()
