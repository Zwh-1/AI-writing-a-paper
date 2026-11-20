"""Offline disposable runner for CI and local verification."""
import os,runpy,socket,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]


def prepare():
    base=Path(os.environ.get('PAPER_TEST_OUTPUT_DIR',ROOT/'.runtime'/'verification'))
    base.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix='isolated-',dir=base))
    os.environ['PAPER_DATA_DIR']=str(folder)
    os.environ['PAPER_SESSION_DIR']=str(folder/'sessions')
    for name in list(os.environ):
        if name.startswith('PAPER_') and ('API_KEY' in name or name in ('PAPER_BASE_URL','PAPER_CREDENTIAL_KEY_FILE')):
            os.environ.pop(name,None)
    runpy.run_path(str(ROOT/'runner.py'),run_name='isolated_test_runtime')
    from app import db
    db.init()
    connect=socket.socket.connect;connect_ex=socket.socket.connect_ex
    def validate(address):
        if isinstance(address,tuple) and str(address[0]).lower() not in ('127.0.0.1','localhost','::1','0.0.0.0'):
            raise RuntimeError('ISOLATED_TEST_EXTERNAL_NETWORK_BLOCKED: '+str(address[0]))
    def checked(sock,address):validate(address);return connect(sock,address)
    def checked_ex(sock,address):validate(address);return connect_ex(sock,address)
    socket.socket.connect=checked;socket.socket.connect_ex=checked_ex
    return folder
