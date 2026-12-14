"""Sample long writer waits/holds locally without SQL parameters or model data."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import sys
import threading
import time
import traceback

_GUARD=threading.Lock()
_ACTIVE={}
_STARTED=False


def _watch():
    while True:
        time.sleep(5)
        now=time.monotonic()
        with _GUARD:
            pending=[dict(value) for value in _ACTIVE.values() if now-value['since']>=5]
        if not pending:
            continue
        frames=sys._current_frames()
        for item in pending:
            item['seconds']=round(now-item.pop('since'),3)
            frame=frames.get(item['thread_id'])
            item['stack']=[{'file':f.filename,'line':f.lineno,'function':f.name}
                           for f in traceback.extract_stack(frame)] if frame else []
        from . import db
        folder=Path(db.DB_PATH).parent/'logs'/'sqlite-contention'
        try:
            folder.mkdir(parents=True,exist_ok=True)
            target=folder/(str(os.getpid())+'.json')
            temp=target.with_suffix('.tmp')
            temp.write_text(json.dumps({'pid':os.getpid(),'observed_at':db.now(),'writers':pending},ensure_ascii=False,indent=2),encoding='utf-8')
            os.replace(temp,target)
        except OSError:
            pass


@contextmanager
def writer():
    global _STARTED
    tid=threading.get_ident()
    with _GUARD:
        _ACTIVE[tid]={'thread_id':tid,'state':'waiting','since':time.monotonic()}
        if not _STARTED:
            threading.Thread(target=_watch,name='sqlite-writer-observer',daemon=True).start()
            _STARTED=True
    def acquired():
        with _GUARD:
            _ACTIVE[tid]={'thread_id':tid,'state':'holding','since':time.monotonic()}
    try:
        yield acquired
    finally:
        with _GUARD:
            _ACTIVE.pop(tid,None)
