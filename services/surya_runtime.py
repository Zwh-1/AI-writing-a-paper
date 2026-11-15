"""Prepare and run the optional local Surya service in its own environment."""
import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CHECKPOINTS = ('layout/2025_09_23', 'text_recognition/2025_09_23', 'text_detection/2025_05_07')
USER_AGENT = 'Mozilla/5.0 PaperWorkbench-Surya/1.1.1'


def download_ranges(url, temporary, offset, total):
    """Bounded range requests keep large model downloads resumable."""
    size = 32 * 1024 * 1024
    ranges = [(start, min(start + size, total) - 1) for start in range(offset, total, size)]
    def segment(bounds):
        start, end = bounds
        chunk = temporary.with_name(temporary.name + f'.{start}')
        for attempt in range(3):
            saved = chunk.stat().st_size if chunk.exists() else 0
            if saved == end - start + 1:
                return chunk
            try:
                request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Range': f'bytes={start + saved}-{end}'})
                with urllib.request.urlopen(request, timeout=45) as response:
                    if response.status != 206 or not response.headers.get('Content-Range', '').startswith(f'bytes {start + saved}-{end}/'):
                        raise ValueError('Model host did not honor the requested byte range')
                    with chunk.open('ab') as output:
                        while data := response.read(1024 * 1024):
                            output.write(data)
                    if chunk.stat().st_size != end - start + 1:
                        raise ValueError('Incomplete model range')
                print(f'{temporary.parent.name}: downloaded through {(end + 1) // (1024 * 1024)} / {total // (1024 * 1024)} MiB', flush=True)
                return chunk
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(2)
    with ThreadPoolExecutor(max_workers=6) as pool:
        chunks = list(pool.map(segment, ranges))
    if temporary.exists() and temporary.stat().st_size != offset:
        raise ValueError('Model partial file changed during download')
    with temporary.open('ab') as output:
        for chunk in chunks:
            with chunk.open('rb') as source:
                shutil.copyfileobj(source, output, length=1024 * 1024)
    if temporary.stat().st_size != total:
        raise ValueError('Incomplete assembled model')
    for chunk in chunks:
        chunk.unlink()


def configure():
    defaults = {
        'SURYA_DATA_ROOT': str(PROJECT / '.runtime/surya-jobs'),
        'MODEL_CACHE_DIR': str(PROJECT / '.runtime/surya-models'),
        'TORCH_DEVICE': 'cpu', 'LAYOUT_BATCH_SIZE': '1', 'RECOGNITION_BATCH_SIZE': '1',
        'DETECTOR_BATCH_SIZE': '1', 'DETECTOR_POSTPROCESSING_CPU_WORKERS': '1',
        'OMP_NUM_THREADS': '4', 'MKL_NUM_THREADS': '4', 'PYTHONIOENCODING': 'utf-8',
        'SURYA_REQUIRE_MODELS': '1',
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)
    scripts = str(Path(sys.executable).parent)
    os.environ['PATH'] = scripts + os.pathsep + os.environ.get('PATH', '')
    sys.path.insert(0, str(PROJECT))


def download(url, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.part')
    for attempt in range(3):
        try:
            offset = temporary.stat().st_size if temporary.exists() else 0
            request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, **({'Range': f'bytes={offset}-'} if offset else {})})
            with urllib.request.urlopen(request, timeout=45) as response:
                resumed = offset and response.status == 206
                if resumed and not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                    raise ValueError('Unexpected model download range')
                received = offset if resumed else 0
                length = response.headers.get('Content-Length')
                expected = received + int(length) if length else None
                if expected and expected > 128 * 1024 * 1024:
                    response.close()
                    if not resumed:
                        temporary.write_bytes(b'')
                    download_ranges(url, temporary, received, expected)
                    os.replace(temporary, target)
                    return
                report = received
                with temporary.open('ab' if resumed else 'wb') as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
                        received += len(chunk)
                        if received - report >= 128 * 1024 * 1024:
                            print(f'{target.parent.name}/{target.name}: {received // (1024 * 1024)} MiB', flush=True)
                            report = received
                if expected is not None and received != expected:
                    raise ValueError('Incomplete model download')
            os.replace(temporary, target)
            return
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2)


def prepare_models():
    cache = Path(os.environ['MODEL_CACHE_DIR'])
    base = os.environ.get('S3_BASE_URL', 'https://models.datalab.to').rstrip('/')
    for checkpoint in CHECKPOINTS:
        directory = cache / checkpoint
        url = f'{base}/{checkpoint}'
        request = urllib.request.Request(url + '/manifest.json', headers={'User-Agent': USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            manifest = json.load(response)
        names = manifest['files']
        if any(Path(name).name != name or name in ('.', '..') for name in names):
            raise ValueError('Invalid model manifest filename')
        directory.mkdir(parents=True, exist_ok=True)
        missing = [name for name in names if not (directory / name).is_file() or not (directory / name).stat().st_size]
        print(f'Preparing {checkpoint}: {len(missing)} files remaining', flush=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(download, url + '/' + name, directory / name) for name in missing]
            for future in futures:
                future.result()
        (directory / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    print('Surya model files are ready.', flush=True)


def probe():
    # Import the actual CLI modules, so an incompatible torch/transformers stack
    # cannot be reported as ready merely because launcher files exist.
    from surya.scripts.detect_layout import detect_layout_cli
    from surya.scripts.ocr_text import ocr_text_cli
    from surya.settings import settings
    from surya.common.s3 import check_manifest
    models = {name: check_manifest(Path(settings.MODEL_CACHE_DIR) / name) for name in CHECKPOINTS}
    value = {'ready': all(models.values()), 'models': models, 'device': settings.TORCH_DEVICE_MODEL,
             'layout_available': callable(detect_layout_cli), 'ocr_available': callable(ocr_text_cli)}
    print(json.dumps(value), flush=True)
    return value['ready']


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('action', choices=('prepare-models', 'probe', 'serve'))
    cli.add_argument('--port', type=int, default=8769)
    options = cli.parse_args()
    configure()
    if options.action == 'prepare-models':
        prepare_models()
    elif options.action == 'probe':
        raise SystemExit(0 if probe() else 1)
    else:
        if not probe():
            raise SystemExit('Surya models are missing. Run 准备Surya解析.ps1 first.')
        import uvicorn
        uvicorn.run('services.surya_service:app', host='127.0.0.1', port=options.port, log_level='warning', access_log=False)
