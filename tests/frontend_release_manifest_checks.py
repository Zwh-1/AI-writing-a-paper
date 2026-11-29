"""Standalone release checks: no application data, services or model calls."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
spec = importlib.util.spec_from_file_location("frontend_release_manifest", ROOT / "scripts/build_runtime_manifest.py")
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)

class FrontendReleaseManifestChecks(unittest.TestCase):
    def setUp(self):
        parent = Path(os.environ.get("PAPER_FRONTEND_TEST_DIR", ROOT / ".runtime/frontend-release-tests")).resolve()
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="manifest-", dir=parent)).resolve()
        assert self.root.is_relative_to(parent)
        (self.root / "frontend/src").mkdir(parents=True)
        (self.root / "frontend/package.json").write_text('{"version":"1.1.4"}', encoding="utf-8")
        (self.root / "frontend/src/main.tsx").write_text('export const title="研究写作";', encoding="utf-8")
        # Test roots are retained for inspection; no real workspace data is loaded.
    def test_source_identity_is_bound_to_frontend_bytes(self):
        first = manifest.write_manifest(self.root, frontend=True)
        (self.root / "frontend/src/main.tsx").write_text('export const title="正文编辑";', encoding="utf-8")
        second = manifest.write_manifest(self.root, frontend=True)
        self.assertNotEqual(first["source_fingerprint"], second["source_fingerprint"])
        self.assertEqual(second["version"], "1.1.4")
        self.assertFalse((self.root / "data").exists())
    @unittest.skipUnless(os.name == "nt", "Windows file-sharing compatibility")
    def test_locked_replace_falls_back_to_permitted_write(self):
        failure = PermissionError("sharing restriction")
        failure.winerror = 5
        with mock.patch.object(manifest.os, "replace", side_effect=failure):
            result = manifest.write_manifest(self.root, frontend=True)
        saved = json.loads((self.root / "frontend/public/build-info.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, result)
        self.assertFalse((self.root / "frontend/public/build-info.json.tmp").exists())
    def test_non_sharing_permission_error_is_not_suppressed(self):
        failure = PermissionError("permission denied")
        failure.winerror = 13
        with mock.patch.object(manifest.os, "replace", side_effect=failure):
            with self.assertRaises(PermissionError):
                manifest.write_manifest(self.root)
    def test_manifest_never_overwrites_package_configuration(self):
        target = self.root / "frontend/package.json"
        original = target.read_bytes()
        with self.assertRaises(ValueError):
            manifest.write_manifest(self.root, target)
        self.assertEqual(target.read_bytes(), original)

if __name__ == "__main__":
    unittest.main(verbosity=2)
