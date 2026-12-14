"""Per-file progress for bounded autopilot coordinators; completion is not approval."""
from threading import Lock
from . import tasks


class MaterialsProgress:
    def __init__(self, task, files, limit):
        self.task=task
        self.total=len(files)
        self.limit=limit
        self.completed=set()
        self.active={}
        self.lock=Lock()

    def update(self, file, phase, percent=0, done=False):
        with self.lock:
            identity=file['id']
            if done:
                self.completed.add(identity);self.active.pop(identity,None)
            else:
                previous=self.active.get(identity,{})
                self.active[identity]={'file_id':identity,'name':file['name'],'phase':phase,
                    'progress':max(previous.get('progress',0),min(100,max(0,int(percent))))}
            state={'limit':self.limit,'total':self.total,'checked':len(self.completed),'active':list(self.active.values())}
            label=f'AI托管：资料并发 {len(self.active)}/{self.limit} · 已检查 {len(self.completed)}/{self.total} · {file["name"]} · {phase}'
            tasks.event(self.task['id'],label,10+int(10*len(self.completed)/max(1,self.total)),{'material_workers':state})


class PreparationProgress:
    """Publish local progress at bounded intervals, including cancellation checks."""
    def __init__(self, task, label, total, progress):
        import time
        self.task, self.label, self.total, self.progress = task, label, total, progress
        self.last = time.monotonic()
        tasks.event(task['id'], f'AI托管：{label} 0/{total}', progress)

    def update(self, count):
        import time
        now = time.monotonic()
        if count == self.total or now - self.last >= 2:
            tasks.event(self.task['id'], f'AI托管：{self.label} {count}/{self.total}', self.progress,
                        {'local_preparation': {'stage': self.label, 'checked': count, 'total': self.total}})
            self.last = now
