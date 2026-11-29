"""Free deterministic calculation, assets and optional installed toolchains."""
from services.pdfium_runtime import PDFIUM_LOCK
import ast
import base64
import hashlib
import html
import io
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile
import zipfile
from .. import db, security, resource_refs
from .contracts import fail, digest
from .free_sources import attachment, original


def arithmetic(expression):
    """Evaluate a bounded arithmetic AST; never eval provider or model code."""
    if len(expression) > 4000: fail('EXPRESSION_LIMIT', '计算表达式过长')
    count = 0
    def visit(node):
        nonlocal count
        count += 1
        if count > 150: fail('EXPRESSION_LIMIT', '计算表达式过于复杂')
        if isinstance(node, ast.Constant) and type(node.value) in (int, float): value = node.value
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod)):
            a, b = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e12): fail('EXPRESSION_LIMIT', '指数超出免费计算范围')
            value = {ast.Add: lambda: a+b, ast.Sub: lambda: a-b, ast.Mult: lambda: a*b, ast.Div: lambda: a/b, ast.Pow: lambda: a**b, ast.Mod: lambda: a % b}[type(node.op)]()
        else: fail('EXPRESSION_DENIED', '仅接受数值、括号与四则/幂运算，不执行代码')
        if not isinstance(value, (int, float)) or abs(value) > 1e100 or not math.isfinite(value): fail('EXPRESSION_LIMIT', '计算结果超出有限范围')
        return value
    try: return visit(ast.parse(expression, mode='eval').body)
    except (SyntaxError, ArithmeticError, RecursionError): fail('EXPRESSION_INVALID', '计算表达式无效')


def numeric_summary(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 100000 or any(type(v) not in (float, int) or not math.isfinite(v) for v in values):
        fail('DATA_REQUIRED', '需要1至100000个真实有限数值')
    return {'n': len(values), 'mean': statistics.fmean(values), 'min': min(values), 'max': max(values), 'median': statistics.median(values),
            'sample_stdev': statistics.stdev(values) if len(values) > 1 else None}


def export_bytes(pid, ref):
    identity = ref.get('id')
    row = db.one('SELECT * FROM exports WHERE project_id=? AND id=?', (pid, identity))
    if not row or row['status'] != 'ready': fail('NOT_FOUND', '就绪导出不存在或不属于当前项目', 404)
    resource_refs.validate(pid, db.loads(row['manifest'], {}).get('source_refs', []), remote=True)
    from ..config import DATA
    # Exports are database-owned filenames, never arbitrary caller paths.
    name = row.get('filename', row.get('path', ''))
    path = (DATA / 'exports' / name).resolve()
    if not path.is_relative_to((DATA / 'exports').resolve()) or not path.is_file(): fail('EXPORT_NOT_READY', '导出文件尚未就绪', 409)
    if path.stat().st_size > 5 * 1024 * 1024: fail('EXPORT_TOO_LARGE', '请使用下载分页或更小的导出文件')
    raw = path.read_bytes()
    if ref.get('sha256') and hashlib.sha256(raw).hexdigest() != ref['sha256']: fail('REVISION_CONFLICT', '导出文件哈希已变化', 409)
    return path.name, raw


def execute(pid, identity, args, config):
    if identity == 'M28':
        if args['operation'] in ('dimensions', 'check_units'):
            from .free_dimensions import execute as check_dimensions
            return check_dimensions(args)
        if args['operation'] != 'evaluate':
            from .free_symbolic import execute as symbolic
            return symbolic(args)
        value = arithmetic(args['expression'])
        return {'steps': [{'expression': args['expression'], 'value': value}], 'conditions': args.get('assumptions', []), 'result': {'value': value},
                'reproduction': {'engine': 'bounded-python-ast', 'expression_hash': digest(args['expression']), 'units': args.get('units', {}), 'dimensional_analysis_performed': False}}
    if identity == 'M29':
        spec = args['diagram_spec']; nodes = spec.get('nodes', [])
        if args['render_format'] != 'svg' or not isinstance(nodes, list) or not 1 <= len(nodes) <= 30: fail('DIAGRAM_SPEC_INVALID', '免费结构图使用SVG及1至30个节点')
        width = 640; height = len(nodes) * 100 + 30
        boxes = []
        for i, node in enumerate(nodes):
            label = node.get('label', node.get('title', ''))
            if not isinstance(label, str) or not 1 <= len(label) <= 120: fail('DIAGRAM_SPEC_INVALID', '节点需要1至120字标签')
            y = 20 + i * 100
            boxes.append(f'<rect x="80" y="{y}" width="480" height="60" rx="8" fill="#edf5f1" stroke="#28664f"/><text x="320" y="{y+35}" text-anchor="middle" font-size="16">{html.escape(label)}</text>')
            if i: boxes.append(f'<path d="M320 {y-40}V{y}" stroke="#28664f" marker-end="url(#arrow)"/>')
        source = f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0 0L6 3L0 6" fill="#28664f"/></marker></defs>'+''.join(boxes)+'</svg>'
        return {'files': [attachment('structure.svg', source.encode())], 'source': db.dumps(spec), 'checks': {'node_count': len(nodes), 'script_free': True}, 'renderer': 'yantai-free-svg-v1'}
    if identity == 'M31':
        from ..research_records import list_records
        scenes = list_records(pid, 'canvas', query=args.get('asset_query', ''), limit=40)
        if args.get('scene_ref', {}).get('id'):
            from ..research_records import get
            scenes = [get(pid, args['scene_ref']['id'], 'canvas')]
        for row in scenes: resource_refs.validate(pid, [resource_refs.make(pid, 'canvas', row['id'])], remote=True)
        return {'scenes': scenes, 'files': [attachment('canvases.json', db.dumps(scenes).encode())], 'editable': True, 'source_version': digest(scenes)}
    if identity == 'M32':
        query = config.get('queries', {}).get(args['approved_query_id'])
        if not query or args['dataset_scope'] != config.get('dataset_scope'): fail('QUERY_NOT_APPROVED', '只允许管理员登记的只读查询模板', 403)
        # Registered data snapshots avoid arbitrary SQL or database filesystem paths.
        ref = query.get('file_ref'); row, raw = original(pid, ref)
        import csv
        reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))); columns = reader.fieldnames or []
        filters = args.get('parameters', {})
        if set(filters) - set(query.get('filter_columns', [])): fail('QUERY_NOT_APPROVED', '参数包含未登记的筛选字段', 403)
        rows = [r for r in reader if all(r.get(k) == str(v) for k, v in filters.items())]
        output = io.StringIO(); writer = csv.DictWriter(output, fieldnames=columns); writer.writeheader(); writer.writerows(rows[:10000])
        return {'files': [attachment('query.csv', output.getvalue().encode('utf-8'))], 'columns': [{'name': c} for c in columns], 'units': query.get('units', {}),
                'query_receipt': {'query_id': args['approved_query_id'], 'source_ref': ref, 'input_hash': row['sha256'], 'matched_rows': len(rows), 'returned_rows': min(10000, len(rows))}, 'captured_at': db.now()}
    if identity == 'M33':
        runs = []; datasets = []
        for rid in args.get('run_ids', []):
            row = db.one('SELECT id,kind,status,result,created_at,updated_at FROM tasks WHERE id=? AND project_id=?', (rid, pid))
            if not row: fail('NOT_FOUND', '实验运行记录不属于项目', 404)
            row['result'] = db.loads(row['result'], {}); runs.append(row)
        for fid in args.get('dataset_ids', []):
            ref = resource_refs.make(pid, 'file', fid); row, _ = original(pid, ref)
            datasets.append({'id': fid, 'name': row['name'], 'sha256': row['sha256'], 'source_ref': ref})
        return {'runs': runs, 'datasets': datasets, 'environment': {'provider': 'local_actual_task_records', 'synthetic_runs_created': False}, 'artifacts': []}
    if identity == 'M34':
        recipe = args['code_or_recipe_ref']
        if recipe.get('operation') == 'numeric_summary':
            result = numeric_summary(recipe.get('values'))
            return {'remote_job_id': 'local:' + digest(args), 'stdout': db.dumps(result), 'stderr': '', 'exit_code': 0, 'environment': {'engine': 'yantai-free-fixed-recipes', 'host_code_execution': False}, 'files': [attachment('result.json', db.dumps(result).encode())]}
        if isinstance(recipe.get('code'), str) and config.get('execution_enabled'):
            # Reuse the existing no-network Docker/remote execution service.  This
            # branch is opt-in and therefore never runs arbitrary code on the host.
            from .. import execution_service
            candidates = db.rows("SELECT t.* FROM tasks t WHERE t.project_id=? AND t.status='running' AND t.kind IN ('mcp_call','mcp_free_operation')", (pid,))
            task = next((row for row in candidates if db.loads(row['payload'], {}).get('arguments') == args or db.one("SELECT id FROM mcp_calls WHERE task_id=? AND state='sending' AND json_extract(request_json,'$.operation.name')='free_m34'", (row['id'],))), None)
            if not task: fail('EXECUTION_TASK_REQUIRED', '任意代码须由统一MCP调用或获准后台任务执行', 409)
            language = args.get('environment', {}).get('language', 'python')
            if language == 'r':
                from .free_r import execute as execute_r
                return execute_r(task, args, config)
            if language != 'python': fail('LANGUAGE_UNSUPPORTED', '隔离执行支持python或r')
            if execution_service.settings(pid)['provider'] != 'local-container': fail('FREE_LOCAL_EXECUTION_REQUIRED', '免费模式的任意Python只使用本机隔离容器；不会复用可能收费的远端执行设置', 409)
            value = execution_service.execute(task, {'code': recipe['code'], 'timeout_seconds': min(args.get('timeout', 30), 90), 'product_refs': args.get('input_refs', [])})
            files = []
            for item in value.get('artifacts', []):
                ref = resource_refs.make(pid, 'asset', item['artifact_id']); row, raw = original(pid, ref)
                files.append(attachment(item['name'], raw, artifact_ref=ref))
            return {'remote_job_id': 'local-execution:' + digest(args), 'stdout': value.get('stdout', '')[:20000], 'stderr': value.get('stderr', '')[:20000],
                    'exit_code': value.get('exit_code'), 'environment': {'engine': value.get('provider', 'local-container'), 'host_execution': False,
                    'network': value.get('network', 'none'), 'input_manifest': value.get('input_manifest', []),
                    'timed_out_or_output_limited': value.get('timed_out_or_output_limited', False)}, 'files': files}
        fail('FREE_RECIPE_REQUIRED', '内置免费引擎只执行固定numeric_summary配方；任意Python/R需启用现有免费隔离执行服务', 409)
    if identity == 'M35':
        root = config.get('repositories', {}).get(args['repo_scope'])
        if not root or not Path(root).is_absolute(): fail('REPOSITORY_NOT_APPROVED', '先登记批准的本地Git仓库', 403)
        commit = args['commit_ref']
        if not commit or commit.startswith('-'): fail('INVALID_COMMIT', '提交引用无效')
        def git(*parts):
            from .free_process import read_command
            return read_command(['git', '-C', root, *parts])
        sha = git('rev-parse', '--verify', commit + '^{commit}').decode().strip()
        paths = args.get('paths') or git('ls-tree', '-r', '--name-only', sha).decode().splitlines()[:20]
        files = []
        for path in paths[:40]:
            if path.startswith(('/', '-')) or '..' in Path(path).parts: fail('PATH_DENIED', 'Git路径越界', 403)
            files.append(attachment(Path(path).name, git('show', sha + ':' + path), remote_id=path, version=sha))
        return {'files': files, 'commit': sha, 'coverage': {'paths': paths[:40], 'working_tree_included': False}}
    if identity == 'M36':
        profile = config.get('runs', {}).get(args['run_id'])
        if not profile: fail('RUN_NOT_REGISTERED', '请登记真实CI运行回执，不能以工作流定义充当执行结果', 409)
        row, raw = original(pid, profile['file_ref']); run = json.loads(raw)
        if run.get('commit') != args['commit_ref'] or run.get('repo_scope') != args['repo_scope']: fail('REVISION_CONFLICT', 'CI回执提交或仓库不匹配', 409)
        return {'run_id': args['run_id'], 'commit': run['commit'], 'status': run['status'], 'logs': run.get('logs', []), 'coverage': run.get('coverage', {}), 'files': [], 'source_sha256': row['sha256']}
    if identity in ('M37', 'M53'):
        from .free_browser import capture
        return capture(pid, identity, args, config)
    if identity == 'M38':
        ref = args['data_snapshot_ref']; row, raw = original(pid, ref)
        import csv
        values = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        columns = args['columns']; summaries = {}; missing = 0
        if args['method'] != 'describe' or args['missing_strategy'] not in ('exclude', 'reject'): fail('METHOD_UNSUPPORTED', '免费复算支持describe与exclude/reject缺失处理')
        for column in columns:
            numbers = []
            for item in values:
                try: value = float(item[column]); assert math.isfinite(value)
                except (ValueError, KeyError, AssertionError):
                    missing += 1
                    if args['missing_strategy'] == 'reject': fail('INVALID_DATA', '存在缺失或非数值数据')
                    continue
                numbers.append(value)
            summaries[column] = numeric_summary(numbers)
        recipe = {'operation': 'describe', 'file_ref': ref, 'file_id': row['id'], 'columns': columns, 'missing_strategy': args['missing_strategy']}
        return {'result': summaries, 'recipe': recipe, 'units': {}, 'files': [attachment('statistics.json', db.dumps(summaries).encode())],
                'verification': {'recomputed': True, 'input_hash': row['sha256'], 'excluded_cells': missing, 'engine': 'python-statistics'}}
    if identity == 'M39':
        from .free_research import project_scope
        project_scope(pid, args['comment_scope'])
        if not db.one('SELECT r.id FROM revisions r JOIN sections s ON s.id=r.section_id WHERE r.id=? AND s.project_id=?', (args['document_version'], pid)):
            fail('REVISION_NOT_FOUND', '意见对照必须选择本项目实际正文版本', 409)
        comments = db.rows('SELECT * FROM mentor_tasks WHERE project_id=? ORDER BY created_at DESC LIMIT 100', (pid,))
        return {'comments': comments, 'document_version': args['document_version'], 'revision_candidates': [], 'scope': 'actual_project_mentor_tasks'}
    if identity == 'M42':
        name, raw = export_bytes(pid, args['frozen_export_ref'])
        if args['engine_profile'] == 'libreoffice':
            executable = shutil.which('soffice') or shutil.which('libreoffice')
            if not executable: fail('ENGINE_NOT_INSTALLED', '请安装免费的LibreOffice并将soffice加入PATH', 409)
            from ..config import DATA
            with tempfile.TemporaryDirectory(prefix='mcp-office-', dir=DATA/'tmp') as folder:
                root = Path(folder); source = root / Path(name).name; source.write_bytes(raw)
                try:
                    result = subprocess.run([executable, '--headless', '--norestore', '--convert-to', 'pdf', '--outdir', str(root), str(source)],
                                            capture_output=True, timeout=90, cwd=root, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                except subprocess.TimeoutExpired: fail('CONVERSION_TIMEOUT', 'LibreOffice转换超时', 409)
                if result.returncode or not (root / (source.stem + '.pdf')).is_file(): fail('CONVERSION_FAILED', 'LibreOffice转换失败', 409)
                pdf = (root / (source.stem + '.pdf')).read_bytes()
                return {'files': [attachment(source.stem + '.pdf', pdf)], 'engine': {'name': 'LibreOffice', 'conversion_performed': True},
                        'layout_findings': [], 'input_hash': hashlib.sha256(raw).hexdigest()}
        if args['engine_profile'] != 'native': fail('ENGINE_NOT_INSTALLED', '免费内置native读取原始导出；转换请配置已安装的LibreOffice驱动', 409)
        findings = []; files = [attachment(name, raw)]; engine = {'name': 'native', 'conversion_performed': False}
        if raw.startswith(b'%PDF'):
            import pypdfium2 as pdfium
            with PDFIUM_LOCK, pdfium.PdfDocument(raw) as doc:
                for i, page in enumerate(doc):
                    if i >= 8: break
                    bitmap = page.render(scale=1); stream = io.BytesIO()
                    try: bitmap.to_pil().save(stream, format='PNG')
                    finally: bitmap.close()
                    files.append(attachment('page-' + str(i+1) + '.png', stream.getvalue()))
                    textpage = page.get_textpage()
                    try:
                        findings.append({'page': i+1, 'width': page.get_width(), 'height': page.get_height(), 'text_characters': len(textpage.get_text_range())})
                    finally: textpage.close()
                    page.close()
                engine.update(renderer='PDFium', rendered_pages=min(8, len(doc)))
        return {'files': files, 'engine': engine, 'layout_findings': findings, 'input_hash': hashlib.sha256(raw).hexdigest()}
    if identity == 'M43':
        return compile_tex(pid, args, config)
    fail('PROVIDER_UNSUPPORTED', '免费计算业务未注册')


def compile_tex(pid, args, config):
    from ..config import DATA
    row, raw = original(pid, args['tex_project_ref'])
    engine = config.get('engine_path') or shutil.which(args['engine'])
    image = config.get('tex_image')
    if args['engine'] not in ('pdflatex', 'xelatex', 'lualatex', 'tectonic') or not image and (not engine or Path(engine).name.lower() not in (args['engine'], args['engine'] + '.exe')):
        fail('TEX_NOT_INSTALLED', '安装免费的TeX引擎，并登记其可执行文件；接口不会改用收费编译服务', 409)
    if args['engine'] != 'tectonic' and not image: fail('TEX_SANDBOX_REQUIRED', '传统TeX工程须配置固定哈希的免费Docker镜像；本机仅执行Tectonic untrusted模式', 409)
    if not image and not Path(engine).is_file(): fail('TEX_NOT_INSTALLED', '登记的免费TeX可执行文件不存在', 409)
    main = args['main_file']
    if not main.endswith('.tex') or Path(main).is_absolute() or '..' in Path(main).parts or '\\' in main: fail('PATH_DENIED', 'main_file须为工程内相对TeX文件', 403)
    with tempfile.TemporaryDirectory(prefix='mcp-tex-', dir=DATA/'tmp') as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 30 * 1024 * 1024: fail('ARCHIVE_LIMIT', 'TeX工程过大')
            for item in archive.infolist():
                path = (root/item.filename).resolve()
                if not path.is_relative_to(root) or item.filename.startswith('/') or item.external_attr >> 16 & 0o170000 == 0o120000: fail('PATH_DENIED', 'TeX工程包含越界路径或链接', 403)
                if not item.is_dir(): path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(archive.read(item))
        if not (root/main).is_file(): fail('MAIN_FILE_MISSING', '指定TeX主文件不存在')
        # Shell escape disabled; openin/openout paranoid. For untrusted TeX use a container profile.
        import os
        options = ['--untrusted', '--only-cached'] if args['engine'] == 'tectonic' else ['-no-shell-escape', '-interaction=nonstopmode', '-halt-on-error']
        command = [engine, *options, main] if not image else None
        container = None
        if image:
            from .. import controlled_execution
            cli = controlled_execution.docker_cli()
            if not cli or not isinstance(image, str) or not image.startswith('sha256:'): fail('TEX_SANDBOX_REQUIRED', '请配置已安装Docker及固定sha256的TeX镜像', 409)
            container = 'mcp-tex-' + db.uid()
            command = [cli, 'run', '--name', container, '--rm', '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                       '--pids-limit=96', '--memory=768m', '--cpus=1', '--user=65534:65534', '--tmpfs=/tmp:rw,noexec,nosuid,size=64m',
                       '--mount', f'type=bind,source={root},target=/work', '--workdir=/work', image, args['engine'], *options, main]
        log_file = root / '.mcp-compiler.log'
        with log_file.open('wb') as stream:
            process = subprocess.Popen(command, cwd=root, env={**os.environ, 'openin_any': 'p', 'openout_any': 'p'}, stdout=stream, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            limited = False; deadline = __import__('time').monotonic() + 45
            try:
                while process.poll() is None:
                    if __import__('time').monotonic() > deadline or log_file.stat().st_size > 1024 * 1024:
                        limited = True; break
                    __import__('time').sleep(.05)
            finally:
                if process.poll() is None:
                    try:
                        if container: subprocess.run([cli, 'rm', '-f', container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    finally: process.kill(); process.wait(timeout=5)
            result_code = process.returncode
        log = log_file.read_bytes()[-16000:].decode('utf-8', errors='replace')
        pdf = root/Path(main).with_suffix('.pdf'); files = [attachment(pdf.name, pdf.read_bytes())] if pdf.is_file() else []
        return {'files': files, 'log': log, 'exit_code': result_code, 'citation_diagnostics': [{'line': s} for s in log.splitlines() if 'undefined' in s or 'Citation' in s],
                'environment': {'engine': args['engine'], 'input_hash': row['sha256'], 'shell_escape': False, 'output_limited': limited}}
