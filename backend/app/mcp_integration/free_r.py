"""Opt-in free R execution in a pinned, disconnected container."""
from pathlib import Path
import subprocess
import tempfile
import time
from .. import db, controlled_execution, product_execution
from ..config import DATA
from .contracts import fail, digest
from .free_sources import attachment


def execute(task, args, config):
    image = config.get('r_image'); cli = controlled_execution.docker_cli()
    if not isinstance(image, str) or not image.startswith('sha256:') or not cli:
        fail('R_RUNTIME_REQUIRED', 'R代码须配置免费Docker及已安装R镜像的固定sha256，不在宿主执行R', 409)
    code = args['code_or_recipe_ref']['code']
    if not 1 <= len(code.encode()) <= 64000: fail('CODE_LIMIT', 'R代码须为1至64000字节')
    inputs, refs = product_execution.prepare(task['project_id'], {'product_refs': args.get('input_refs', [])}, True)
    with tempfile.TemporaryDirectory(prefix='mcp-r-', dir=DATA/'tmp') as folder:
        root = Path(folder); source = root/'input'; output = root/'output'; source.mkdir(); output.mkdir(); output.chmod(0o777)
        (source/'main.R').write_text(code, encoding='utf-8')
        for item in inputs: (source/item['name']).write_bytes(item['raw'])
        container = 'mcp-r-' + db.uid()
        command = [cli, 'run', '--name', container, '--rm', '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                   '--pids-limit=96', '--memory=768m', '--cpus=1', '--user=65534:65534', '--tmpfs=/tmp:rw,noexec,nosuid,size=64m',
                   '--mount', f'type=bind,source={source},target=/input,readonly', '--mount', f'type=bind,source={output},target=/output',
                   '--workdir=/output', image, 'Rscript', '--vanilla', '/input/main.R']
        stdout = root/'stdout'; stderr = root/'stderr'; limited = False
        flags = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
        with stdout.open('wb') as out, stderr.open('wb') as err:
            process = subprocess.Popen(command, stdout=out, stderr=err, **flags)
            deadline = time.monotonic() + min(args.get('timeout', 30), 90)
            try:
                while process.poll() is None:
                    cancelled = db.one('SELECT cancel_requested FROM tasks WHERE id=?', (task['id'],))
                    size = sum(p.stat().st_size for p in output.rglob('*') if p.is_file() and not p.is_symlink())
                    if time.monotonic() > deadline or stdout.stat().st_size + stderr.stat().st_size > 1024 * 1024 or size > 30 * 1024 * 1024 or cancelled and cancelled['cancel_requested']:
                        limited = True; break
                    time.sleep(.05)
            finally:
                if process.poll() is None:
                    try: subprocess.run([cli, 'rm', '-f', container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, **flags)
                    finally: process.kill(); process.wait(timeout=5)
        from ..resource_refs import validate
        validate(task['project_id'], refs, remote=True)
        files = []
        for path in sorted(output.iterdir()):
            if len(files) >= 12: break
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in ('.csv', '.json', '.txt', '.png', '.pdf', '.svg'):
                if path.stat().st_size > 5 * 1024 * 1024: fail('RESULT_TOO_LARGE', 'R输出文件超过5MiB', 409)
                files.append(attachment(path.name, path.read_bytes()))
        return {'remote_job_id': 'local-r:' + digest(args), 'stdout': stdout.read_bytes()[:20000].decode('utf-8', errors='replace'),
                'stderr': stderr.read_bytes()[:20000].decode('utf-8', errors='replace'), 'exit_code': process.returncode,
                'environment': {'engine': 'Rscript', 'image': image, 'network': 'none', 'host_execution': False,
                    'timed_out_or_output_limited': limited, 'source_refs': refs, 'input_hashes': [x['sha256'] for x in inputs]}, 'files': files}
