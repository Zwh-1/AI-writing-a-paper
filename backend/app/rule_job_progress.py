"""Incremental work-item counters; refresh only rows touched by a rule batch."""
from collections import defaultdict
from . import db


class RuleJobProgress:
    def __init__(self,pid,task_id,keys_by_source,chunks,terminal):
        self.pid=pid;self.terminal=terminal;self.sources=keys_by_source
        self.rows={row['item_key']:row for row in db.rows(
            'SELECT w.* FROM rule_work_items w JOIN rule_job_items j ON j.project_id=w.project_id AND j.item_key=w.item_key WHERE j.task_id=?',(task_id,))}
        self.item_source={key:sid for sid,keys in keys_by_source.items() for key in keys}
        self.batches=[{row['item_key'] for row in chunk} for chunk in chunks]
        self.item_batches=defaultdict(set)
        for index,keys in enumerate(self.batches):
            for key in keys:self.item_batches[key].add(index)
        self.completed={key for key,row in self.rows.items() if row['state'] in terminal}
        self.complete_sources={sid for sid,keys in self.sources.items() if set(keys)<=self.completed}
        self.complete_batches={index for index,keys in enumerate(self.batches) if keys<=self.completed}
        self.added=sum(db.loads(self.rows[key]['result'],{}).get('added',0) for key in self.completed)

    def refresh(self,keys):
        keys=list(dict.fromkeys(keys))
        if not keys:return
        for start in range(0,len(keys),400):
            selected=keys[start:start+400]
            for row in db.rows('SELECT * FROM rule_work_items WHERE project_id=? AND item_key IN ('+','.join('?' for _ in selected)+')',(self.pid,*selected)):
                key=row['item_key'];previous=self.rows.get(key)
                if key in self.completed:self.added-=db.loads(previous['result'],{}).get('added',0)
                self.rows[key]=row
                self.completed.discard(key)
                if row['state'] in self.terminal:
                    self.completed.add(key);self.added+=db.loads(row['result'],{}).get('added',0)
                sid=self.item_source[key]
                self.complete_sources.discard(sid)
                if set(self.sources[sid])<=self.completed:self.complete_sources.add(sid)
                for index in self.item_batches[key]:
                    self.complete_batches.discard(index)
                    if self.batches[index]<=self.completed:self.complete_batches.add(index)

    def snapshot(self):
        return {'added':self.added,'processed_source_units':len(self.complete_sources),
                'completed_batches':len(self.complete_batches),
                'unresolved_items':[{'source_id':row['source_id'],'state':row['state'],'error':row['error']}
                    for row in self.rows.values() if row['state'] not in self.terminal and row['state']!='queued']}
