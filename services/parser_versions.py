"""Fingerprints describe executable parser dependencies, independent of document content."""
from pathlib import Path
from functools import lru_cache
import hashlib,json,importlib.metadata

@lru_cache(maxsize=1)
def native_contract():
    root=Path(__file__).resolve().parents[1];files={};packages={}
    for name in ('backend/app/pdf_extraction.py','backend/app/document_structure.py','backend/app/docx_reading.py','backend/app/docx_structure.py','backend/app/document_context.py','backend/app/text_structure.py','services/pdf_layout.py','services/document_tables.py','services/chart_geometry.py','services/parser_versions.py'):
        path=root/name
        if path.is_file():files[name]=hashlib.sha256(path.read_bytes()).hexdigest()
    for name in ('pypdf','pdfplumber','pypdfium2','python-docx'):
        try:packages[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:packages[name]='unavailable'
    value={'schema':'native-literature-regions-v8','source_files':files,'dependencies':packages}
    if not files and (root/'build-info.json').is_file():value['binary_build_id']=json.loads((root/'build-info.json').read_text(encoding='utf8')).get('build_id')
    return {**value,'fingerprint':hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()}
