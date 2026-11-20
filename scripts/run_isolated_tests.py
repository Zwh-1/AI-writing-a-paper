"""Run tests against fresh storage, with external sockets blocked."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from isolated_runtime import prepare
folder=prepare()
import pytest
raise SystemExit(pytest.main([*sys.argv[1:],'-q','-o','cache_dir='+str(folder/'cache'),'--basetemp='+str(folder/'tmp')]))
