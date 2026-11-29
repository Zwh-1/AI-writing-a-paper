"""Offline transport receipts with the same identity links as the real sender."""
from types import SimpleNamespace
from app import db,context_runtime,memory_retrieval


def sent_memory_run(task,run_id,memory_id):
    stamp=db.now();intent=db.uid();attempt=db.uid()
    db.execute('INSERT INTO request_intents VALUES(?,?,?,?,?,?,?,?,?,?)',(intent,task['project_id'],task['id'],run_id,task['attempt'],'test','synthetic-request','send_started',stamp,stamp))
    db.execute('INSERT INTO request_intent_runs VALUES(?,?)',(intent,run_id))
    db.execute('INSERT INTO provider_attempts(id,intent_id,ordinal,state,created_at,updated_at) VALUES(?,?,1,?,?,?)',(attempt,intent,'send_started',stamp,stamp))
    read=memory_retrieval.read(task['project_id'],memory_id,task=task,remote=True)
    user=db.dumps({'messages':[{'role':'tool','content':db.dumps(read)}]})
    system,manifest=context_runtime.enrich(task,'synthetic server replay',user,{})
    prepared=SimpleNamespace(body={'messages':[{'role':'system','content':system},{'role':'user','content':user}]},path='/v1/chat/completions',wire_hash='synthetic-wire-'+attempt)
    bundle=context_runtime.seal(task,prepared,manifest,attempt)
    context_runtime.sent(task,bundle['bundle_id'],run_id=run_id)
    return bundle
