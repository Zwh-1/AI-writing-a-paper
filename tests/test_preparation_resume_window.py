from datetime import datetime,timedelta
import pytest
from fastapi import HTTPException
from test_workbench import client
from test_paper_writing import manuscript,launch
from app import db,paper_writing as paper


@pytest.mark.parametrize('status',['preparing','timed_out'])
def test_explicit_next_attempt_gets_new_preparation_window_preserving_history(manuscript,status):
    row=launch(manuscript).json()
    previous={'section_id':manuscript['sections'][2]['id'],'status':status,
              'started_at':(datetime.fromisoformat(db.now())-timedelta(days=1)).isoformat(),
              'elapsed_seconds':4000}
    output={'preparation':previous,'paper_sections':[],'total_sections':5,'complete':False}
    db.execute('UPDATE tasks SET attempt=2,result=? WHERE id=?',(db.dumps(output),row['id']))
    task=db.one('SELECT * FROM tasks WHERE id=?',(row['id'],))
    value=paper.begin_preparation(task,previous['section_id'])
    assert value['status']=='preparing' and value['attempt']==2 and value['elapsed_seconds']==0
    assert paper.preparation_timeout_cap(task)>0
    saved=db.loads(db.one('SELECT result FROM tasks WHERE id=?',(row['id'],))['result'])
    assert saved['preparation_attempts']==[{**previous,'attempt':1}]
    assert not db.rows('SELECT * FROM generation_runs')


def test_same_attempt_still_times_out(manuscript):
    row=launch(manuscript).json();task=db.one('SELECT * FROM tasks WHERE id=?',(row['id'],))
    value=paper.begin_preparation(task,manuscript['sections'][2]['id'])
    value['started_at']=(datetime.fromisoformat(db.now())-timedelta(seconds=3601)).isoformat()
    db.execute('UPDATE tasks SET result=? WHERE id=?',(db.dumps({'preparation':value}),row['id']))
    with pytest.raises(HTTPException) as error:paper.begin_preparation(task,value['section_id'])
    assert error.value.detail['code']=='PAPER_PREPARATION_DEADLINE_EXCEEDED'
