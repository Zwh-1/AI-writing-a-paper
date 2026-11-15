"""Local Surya must have usable models and preserve diagnostic failures."""
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from services import surya_runtime as runtime


def service(tmp_path, monkeypatch):
    monkeypatch.setenv('SURYA_DATA_ROOT', str(tmp_path / 'jobs'))
    monkeypatch.setenv('MODEL_CACHE_DIR', str(tmp_path / 'models'))
    monkeypatch.setenv('SURYA_REQUIRE_MODELS', '1')
    source = Path(__file__).resolve().parents[1] / 'services/surya_service.py'
    spec = importlib.util.spec_from_file_location('test_local_surya_service', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.shutil, 'which', lambda name: 'C:/Surya/' + name + '.exe')
    return module


def test_health_does_not_claim_readiness_for_missing_or_partial_models(tmp_path, monkeypatch):
    module = service(tmp_path, monkeypatch)
    with TestClient(module.app) as client:
        assert not client.get('/health').json()['ready']
        for name in runtime.CHECKPOINTS:
            folder = tmp_path / 'models' / name
            folder.mkdir(parents=True)
            (folder / 'manifest.json').write_text(json.dumps({'files': ['model.safetensors']}))
            (folder / 'model.safetensors.part').write_bytes(b'partial')
        assert not client.get('/health').json()['ready']
        for name in runtime.CHECKPOINTS:
            folder = tmp_path / 'models' / name
            (folder / 'model.safetensors').write_bytes(b'fixture weights')
        value = client.get('/health').json()
        assert value['ready'] and value['models_ready']
        monkeypatch.setattr(module.shutil, 'which', lambda name: None)
        assert not client.get('/health').json()['ready']


def test_cli_failure_is_persisted_with_logs_instead_of_stuck_processing(tmp_path, monkeypatch):
    module = service(tmp_path, monkeypatch)
    identity = 'a' * 32
    target = module.folder(identity)
    target.mkdir()
    (target / 'document.pdf').write_bytes(b'%PDF-fixture')
    monkeypatch.setattr(module.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=b'load model', stderr=b'incompatible transformer import'))
    module.process(identity)
    state = json.loads((target / 'job.json').read_text())
    assert state['status'] == 'failed' and 'incompatible transformer import' in state['error']
    assert (target / 'surya_layout.stderr.log').read_text() == 'incompatible transformer import'


def test_model_download_resumes_exact_range_and_never_publishes_partial_file(tmp_path, monkeypatch):
    target = tmp_path / 'model.safetensors'
    target.with_suffix('.safetensors.part').write_bytes(b'begin')
    class Response(io.BytesIO):
        status = 206
        headers = {'Content-Range': 'bytes 5-7/8', 'Content-Length': '3'}
    def open_request(request, timeout):
        assert request.get_header('Range') == 'bytes=5-'
        return Response(b'end')
    monkeypatch.setattr(runtime.urllib.request, 'urlopen', open_request)
    runtime.download('https://models.example/model.safetensors', target)
    assert target.read_bytes() == b'beginend'
    assert not target.with_suffix('.safetensors.part').exists()


def test_segmented_model_download_keeps_the_existing_prefix(tmp_path, monkeypatch):
    partial = tmp_path / 'model.part'
    partial.write_bytes(b'begin')
    class Response(io.BytesIO):
        status = 206
        headers = {'Content-Range': 'bytes 5-7/8', 'Content-Length': '3'}
    def open_request(request, timeout):
        assert request.get_header('Range') == 'bytes=5-7'
        return Response(b'end')
    monkeypatch.setattr(runtime.urllib.request, 'urlopen', open_request)
    runtime.download_ranges('https://models.example/model.safetensors', partial, 5, 8)
    assert partial.read_bytes() == b'beginend'
    assert not partial.with_name('model.part.5').exists()
