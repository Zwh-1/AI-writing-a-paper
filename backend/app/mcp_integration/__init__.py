"""Project-owned MCP host and optional self-hosted backend server."""
import os
import sys
from pathlib import Path

# Embedded Python does not execute the target directory's pywin32.pth. Use only
# pinned package paths, without running arbitrary .pth files or changing PATH.
_DLL_HANDLES = []
if os.name == 'nt':
    from ..config import ROOT
    for relative in ('win32', 'win32/lib', 'pywin32_system32'):
        path = ROOT / '.runtime/python-deps' / relative
        if path.is_dir():
            if str(path) not in sys.path: sys.path.append(str(path))
            if hasattr(os, 'add_dll_directory'): _DLL_HANDLES.append(os.add_dll_directory(str(path)))
