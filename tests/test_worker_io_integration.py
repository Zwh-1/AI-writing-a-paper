"""Runner failures must release actual child processes and pipe threads."""
import subprocess
import sys
import threading
import time

import pytest

from test_workbench import client, project
from test_writing_agent import env
from test_deepagent_runtime import setup
from app import db, tasks, graphrag_adapter
from app.deepagent_runtime import runner


def test_graphrag_initial_send_failure_reaps_child(client, monkeypatch):
    task = tasks.enqueue(project(client), 'knowledge_index', {})
    launched = []
    original = subprocess.Popen

    def launch(command, **kwargs):
        process = original([sys.executable, '-I', '-c', 'import time;time.sleep(30)'], **kwargs)
        process.stdin.close()
        launched.append(process)
        return process

    monkeypatch.setattr(graphrag_adapter.subprocess, 'Popen', launch)
    monkeypatch.setattr(graphrag_adapter, 'capabilities', lambda: {'installed': True})
    try:
        with pytest.raises(ValueError, match='closed'):
            graphrag_adapter.worker(task, {'operation': 'query'}, [])
        assert launched and launched[0].poll() is not None
        assert launched[0].stdout.closed
    finally:
        for process in launched:
            if process.poll() is None:
                process.kill(); process.wait(timeout=3)
            process.stdout.close()


def test_research_callback_failure_releases_backpressured_reader(env, monkeypatch):
    task, adapter, _ = setup(env, monkeypatch)
    original = subprocess.Popen
    launched = []

    def launch(command, **kwargs):
        code = ('import sys,time;sys.stdin.buffer.readline();'
                'sys.stdout.buffer.write(b\'{"id":1,"type":"hello"}\\n\'*20);'
                'sys.stdout.buffer.flush();time.sleep(30)')
        process = original([sys.executable, '-I', '-X', 'utf8', '-c', code], **kwargs)
        launched.append(process)
        return process

    def dispatch(*args):
        # Give the producer time to fill its bounded handoff queue.
        time.sleep(.2)
        raise ValueError('synthetic callback failure')

    monkeypatch.setattr(runner.subprocess, 'Popen', launch)
    monkeypatch.setattr(runner, 'dispatch', dispatch)
    monkeypatch.setattr(runner.health, 'status', lambda: {'installed': True, 'dependency_integrity_verified': True})
    before = set(threading.enumerate())
    with pytest.raises(ValueError, match='callback failure'):
        runner.run(task, adapter)
    assert all(process.poll() is not None and process.stdin.closed and process.stdout.closed for process in launched)
    assert not [thread for thread in threading.enumerate() if thread not in before]
    assert db.one('SELECT status FROM deepagent_runs WHERE task_id=?', (task['id'],))['status'] == 'failed'
