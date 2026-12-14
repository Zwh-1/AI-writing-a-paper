"""Launch the browser workflow on a disposable local database and free port."""
import os, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root/'backend'))
if len(sys.argv)==1:
    # Let SQLite handles close on child exit before Windows removes the fixture.
    with tempfile.TemporaryDirectory(prefix='literature-ui-') as folder:
        subprocess.run([sys.executable,__file__,folder],check=True)
    sys.exit(0)
tmp = sys.argv[1]
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    port = sock.getsockname()[1]
    os.environ.update(PAPER_DATA_DIR=tmp, PAPER_SESSION_DIR=tmp, PAPER_PORT=str(port))
    import uvicorn
    from app import db, parsers, provider, model_install
    def refuse(*args, **kwargs):
        raise AssertionError('remote call in local fixture')
    provider.generate = refuse
    model_install.status = lambda *args, **kwargs: {'ready': False}
    db.init()
    pid = db.uid()
    db.execute('INSERT INTO projects(id,title,created_at,updated_at) VALUES(?,?,?,?)', (pid,'文献验收',db.now(),db.now()))
    db.set_setting('knowledge_auto_refresh:'+pid,False)
    f,_ = parsers.register_file(pid,'阅读样本.md','合成样本的原始段落。'.encode(),'research')
    parsers.parse_file(f['id'],native_only=True)
    server = uvicorn.Server(uvicorn.Config('app.main:app', log_level='warning', access_log=False))
    worker = threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
    worker.start()
    try:
        for _ in range(600):
            if server.started: break
            if not worker.is_alive(): raise RuntimeError('server exited')
            time.sleep(.1)
        assert server.started
        subprocess.run(['node',str(root/'tests/literature-library-browser.cjs'),str(port),pid],check=True,timeout=120,cwd=root)
    finally:
        server.should_exit=True
        worker.join(15)

