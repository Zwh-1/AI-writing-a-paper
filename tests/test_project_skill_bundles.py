"""Project skills retain provenance and use the existing frozen skill runtime."""
import io
import json
import re
import zipfile
from pathlib import Path, PurePosixPath
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from app import db, security, tasks, skill_runtime, material_summary, research_cards, provider, rule_skill_summaries
from app import project_skill_bundles as bundles
from app.ai_runtime.policy import frozen


def reading(pid,original,overview='案例分析导读'):
    fid=original['id'];fingerprint=material_summary.source(fid)[2]
    text=db.one('SELECT text FROM pages WHERE file_id=?',(fid,))['text']
    cards,gaps=research_cards.extract({'research_cards':[{'kind':'method','page':1,'quote':'采用案例分析方法。',
        'conditions':['仅适用于单用户。'],'dimensions':{'method':'案例分析'}}]},[{'page':1,'text':text}])
    assert cards and not gaps
    data={'overview':overview,'key_points':[{'text':'保留单用户条件。','pages':[1]}],
        'source_review':{'method':material_summary.REVIEW_METHOD,'source_hash':fingerprint},
        'research_cards':research_cards.envelope(cards,fingerprint,file_id=fid)}
    signature=material_summary.digest([material_summary.REVIEW_METHOD,fingerprint,data])
    db.execute('INSERT OR REPLACE INTO material_summaries VALUES(?,?,?,?,?,?,?)',
        (fid,fingerprint,signature,db.dumps(data),'fixture',None,db.now()))


def rule(pid,original,statement,state='machine_verified'):
    src=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],));rid=db.uid()
    db.execute('INSERT INTO rules(id,project_id,source_id,scope,statement,modality,state,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (rid,pid,src['id'],'abstract',statement,'recommended',state,db.now()))
    conditions={'field':'operation','op':'in','value':['revise'],'scope_note':'仅中文摘要'}
    db.execute('INSERT INTO rule_conditions VALUES(?,?)',(rid,db.dumps(conditions)))
    return {**db.one('SELECT * FROM rules WHERE id=?',(rid,)),'conditions':conditions}


def publish(pid,rows,version=1):
    identity=db.uid()
    db.execute('INSERT INTO rule_packages VALUES(?,?,?,?,?,?)',(identity,pid,version,db.dumps(rows),'[]',db.now()))
    db.execute('UPDATE projects SET rule_package_id=? WHERE id=?',(identity,pid))


def records(bundle,prefix):
    result=[]
    for path,text in sorted(bundle['resources'].items()):
        if path.startswith(prefix) and path.endswith('.json'):
            for item in json.loads(text)['items']:
                if 'complete_record_parts' in item:
                    item=json.loads(''.join(bundle['resources'][p] for p in item['complete_record_parts']))
                result.append(item)
    return result


def test_project_skills_are_opt_in_and_project_scoped(client):
    pid=project(client,'当前项目');other=project(client,'别的项目')
    assert not bundles.catalogue(pid)
    bundles.enable(pid)
    snapshot=skill_runtime.snapshot(pid)
    assert set(bundles.IDS)<={e['id'] for e in snapshot['catalogue']}
    assert not set(bundles.IDS)&{e['id'] for e in skill_runtime.snapshot(other)['catalogue']}
    assert pid in skill_runtime.load(snapshot,bundles.IDS[0])['text']
    assert client.put(f'/api/v1/projects/{pid}/skills/policy',json={'selected_ids':list(bundles.IDS)}).status_code==200
    assert not db.rows('SELECT * FROM generation_runs')


def test_generated_skill_only_lists_next_navigation_resources(client):
    pid=project(client);file(client,pid,'可检索原件。');bundles.enable(pid)
    snapshot=skill_runtime.snapshot(pid)
    instruction=skill_runtime.load(snapshot,bundles.IDS[1])
    assert {r['path'] for r in instruction['resources']}=={'references/index.md','references/manifest.json'}
    index=skill_runtime.load(snapshot,bundles.IDS[1],'references/index.md')
    assert {r['path'] for r in index['resources']}=={'references/papers/001/index.md'}
    paper=skill_runtime.load(snapshot,bundles.IDS[1],index['resources'][0]['path'])
    assert {r['path'] for r in paper['resources']}=={'references/papers/001/overview-001.json'}
    assert len(instruction['resources'])<len(next(e for e in snapshot['catalogue'] if e['id']==bundles.IDS[1])['resources'])


def test_rules_preserve_published_conditions_and_separate_reference_candidates(client):
    pid=project(client);original=file(client,pid,'摘要应说明方法。课堂练习须按示例。',role='rules')
    effective=rule(pid,original,'仅中文摘要推荐说明方法。');publish(pid,[effective])
    reference=rule(pid,original,'课堂练习条件参考。','reference_only')
    rule(pid,original,'未核OCR不得升为有效。','candidate')
    rule(pid,original,'未复核参考仍留宿主。','reference_only')
    db.set_setting(f'ai_autopilot:{pid}:rule:'+reference['id'],{'decision_method':'scoped-source-review-v1','reason':'保留课堂范围','purpose':'course_guidance'})
    db.execute('UPDATE rules SET statement=? WHERE id=?',('尚未发布的新内容。',effective['id']))
    result=bundles.build(pid)[0];values=records(result,'references/effective/')
    assert len(values)==1 and values[0]['statement']==effective['statement']
    assert values[0]['conditions']==effective['conditions'] and values[0]['modality']=='recommended'
    assert values[0]['page']==1 and values[0]['file_id']==original['id']
    notes=records(result,'references/reference/')
    assert len(notes)==1 and notes[0]['state']=='reference_only' and notes[0]['purpose']=='course_guidance'
    assert '未核OCR' not in ''.join(result['resources'].values())
    assert result['manifest']['visible_state_counts']['candidate']==1
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(original['id'],))
    withdrawn=bundles.build(pid)[0]
    assert withdrawn['manifest']['included_effective_count']==0 and withdrawn['manifest']['reviewed_reference_count']==0


def test_literature_preserves_number_conditions_and_unchecked_status(client):
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    reading(pid,original)
    book=db.uid();db.execute('INSERT INTO bibliography VALUES(?,?,?,?,?,?,?)',
        (book,pid,db.dumps({'catalog_number':17,'title':'原始题名','category':'凭证'}),original['id'],'unverified',1,db.now()))
    bundle=bundles.build(pid)[1]
    overview=records(bundle,'references/papers/001/overview')[0]
    card=records(bundle,'references/papers/001/card-')[0]
    assert overview['reference_id']==book and overview['catalog_number']==17 and overview['verification']=='unverified'
    assert card['conditions']==['仅适用于单用户。'] and card['semantic_support']=='not_checked'
    assert card['human_review']=='pending' and card['page']==1 and overview['summary_current'] is True
    assert overview['original_object']==str(security.safe_object(original['sha256']))
    assert bundle['manifest']['cards']==1


def test_local_only_derived_and_other_project_data_are_not_exported(client):
    pid=project(client);other=project(client)
    parent=file(client,pid,'秘密父来源。');child=file(client,pid,'派生秘密。')
    security.link_derivation(child['id'],parent['id'],'fixture')
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(parent['id'],))
    file(client,other,'跨项目秘密。');file(client,pid,'课堂范文。',role='example')
    rule(pid,parent,'秘密规则。');publish(pid,db.rows('SELECT * FROM rules WHERE project_id=?',(pid,)))
    result=bundles.build(pid)
    assert result[0]['manifest']['included_effective_count']==0 and result[1]['manifest']['files']==0
    assert not any(word in ''.join(b['resources'].values()) for b in result for word in ('秘密','课堂范文'))


@pytest.mark.parametrize('change',['permission','page','text','usage','parent_permission'])
def test_source_withdrawal_invalidates_frozen_skill_resources(client,change):
    pid=project(client);original=file(client,pid,'可见来源。')
    parent=file(client,pid,'父来源。')
    security.link_derivation(original['id'],parent['id'],'fixture')
    bundles.enable(pid);snapshot=skill_runtime.snapshot(pid)
    if change=='permission':db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    elif change=='page':db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(original['id'],))
    elif change=='text':db.execute("UPDATE pages SET notes='转录变化' WHERE file_id=?",(original['id'],))
    elif change=='usage':db.execute('INSERT INTO file_source_profiles VALUES(?,?,?,?)',(original['id'],'course_guidance','类型改正',db.now()))
    else:db.execute("UPDATE files SET egress='local_only' WHERE id=?",(parent['id'],))
    with pytest.raises(HTTPException) as error:
        skill_runtime.load(snapshot,bundles.IDS[1],'references/index.md')
    assert error.value.status_code==409


def test_old_task_keeps_reading_version_and_new_task_updates(client):
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    reading(pid,original,'旧导读');bundles.enable(pid)
    old=tasks.enqueue(pid,'support_check',{});first=frozen(old)['skills']
    reading(pid,original,'新导读')
    new=tasks.enqueue(pid,'support_check',{});second=frozen(new)['skills']
    path='references/papers/001/overview-001.json'
    assert '旧导读' in skill_runtime.load(first,bundles.IDS[1],path)['text']
    assert '新导读' in skill_runtime.load(second,bundles.IDS[1],path)['text']
    assert skill_runtime.load(first,bundles.IDS[1])['version']!=skill_runtime.load(second,bundles.IDS[1])['version']
    system,manifest=skill_runtime.enrich(new,'system','',{'stage':'draft_unit'})
    usage=[x for x in manifest['skills_usage'] if x['skill_id'] in bundles.IDS]
    assert len(usage)==2 and all(x['status']=='loaded' and x['resource_paths']==[] for x in usage)
    assert '新导读' not in system and manifest['skills_input_bytes']<=12000


def test_stale_and_withdrawn_readings_are_gaps_without_paid_refresh(client):
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    reading(pid,original,'不可冒充当前导读')
    db.execute("UPDATE pages SET notes='原文已改变' WHERE file_id=?",(original['id'],))
    overview=records(bundles.build(pid)[1],'references/papers/001/overview')[0]
    assert not overview['summary_current'] and not overview['overview']
    reading(pid,original)
    db.execute("UPDATE pages SET review_state='not_applicable' WHERE file_id=?",(original['id'],))
    bundle=bundles.build(pid)[1]
    assert bundle['manifest']['current_summaries']==0 and bundle['manifest']['cards']==0
    assert not db.rows('SELECT * FROM generation_runs')


def test_export_is_bounded_lossless_linked_and_standard_discoverable(client,tmp_path,monkeypatch):
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    long='保留全部条件与否定。'*3000;reading(pid,original,long)
    root=tmp_path/'export';result=bundles.export(pid,root)
    assert result['external_requests'] is False
    with pytest.raises(ValueError,match='已存在'):bundles.export(pid,root)
    monkeypatch.setattr(skill_runtime,'SKILL_ROOT',root)
    discovered=skill_runtime.discover()
    assert {x['id'] for x in discovered}==set(bundles.IDS)
    for folder in root.iterdir():
        for path in folder.rglob('*'):
            if not path.is_file():continue
            if path.name!='SKILL.md':assert path.stat().st_size<=bundles.RESOURCE_LIMIT
            if path.suffix=='.md':
                for target in re.findall(r'\]\(([^)]+)\)',path.read_text(encoding='utf-8')):
                    assert (path.parent/target).resolve().is_relative_to(folder.resolve())
                    assert (path.parent/target).is_file(),(path,target)
    bundle=bundles.build(pid)[1]
    assert records(bundle,'references/papers/001/overview')[0]['overview']==long
    assert all(len(t.encode())<=bundles.RESOURCE_LIMIT for t in bundle['resources'].values())


def test_export_failure_removes_staging_directory(client,tmp_path,monkeypatch):
    pid=project(client);root=tmp_path/'export';write_text=Path.write_text

    def fail_after_first_skill(path,*args,**kwargs):
        if path.name=='openai.yaml':raise OSError('fixture write failure')
        return write_text(path,*args,**kwargs)

    monkeypatch.setattr(Path,'write_text',fail_after_first_skill)
    with pytest.raises(OSError,match='fixture write failure'):bundles.export(pid,root)
    assert not root.exists()
    assert not list(tmp_path.glob('.export.*'))


def test_large_index_keeps_every_link_and_never_exceeds_load_budget():
    resources={};lines=['# 索引','']+[f'- [条目{i}](part-{i}.json)' for i in range(1000)]
    bundles._index(resources,'references/index.md',lines)
    pages=re.findall(r'\]\(([^)]+)\)',resources['references/index.md'])
    restored='\n'.join(resources[str(PurePosixPath('references')/p)] for p in pages)
    assert restored=='\n'.join(lines)
    assert all(len(t.encode())<=bundles.RESOURCE_LIMIT for t in resources.values())


def test_ai_rule_writing_guide_is_package_scoped_linked_and_exported(client, tmp_path, monkeypatch):
    pid=project(client)
    original=file(client,pid,'摘要建议写明研究方法。强制项仅适用于中文摘要。',role='rules')
    recommended=rule(pid,original,'摘要建议写明研究方法。')
    mandatory=rule(pid,original,'强制项仅适用于中文摘要。');mandatory['modality']='mandatory'
    publish(pid,[recommended,mandatory])
    monkeypatch.setattr(provider,'get_key',lambda *args:'test-key')
    cfg=provider.config();cfg.update(model='test-model',context_limit=32000,max_output_tokens=1024)
    monkeypatch.setattr(provider,'config',lambda:cfg)

    def summarize(task,system,user,manifest):
        chunk=db.loads(user);ids=[item['rule_id'] for item in chunk['rules']]
        return {'text':db.dumps({'guidance':[{'text':'按原规则说明摘要内容。','rule_ids':ids}],
            'checks':[{'text':'核对章节范围和规则强弱。','rule_ids':ids}]}),'usage':{},'cost':0}

    monkeypatch.setattr(tasks,'model_call',summarize)
    response=client.post(f'/api/v1/projects/{pid}/skills/rule-summaries')
    assert response.status_code==200,response.text
    queued=response.json();assert queued['request_count']==1 and queued['rule_count']==2
    package_id=rule_skill_summaries.status(pid)['package_id']
    assert tasks.enqueue(pid,'rule_skill_summary',{'package_id':package_id,
        'input_hash':rule_skill_summaries._input(pid)[2]})['id']==queued['task_id']
    duplicate=client.post(f'/api/v1/projects/{pid}/skills/rule-summaries').json()
    assert duplicate['task_id']==queued['task_id'] and duplicate['reused'] is True
    assert tasks.run_one(queued['task_id'])
    task=db.one('SELECT * FROM tasks WHERE id=?',(queued['task_id'],))
    assert task['status']=='succeeded',task['error']
    result=db.loads(task['result'],{})
    status=client.get(f'/api/v1/projects/{pid}/skills/rule-summaries').json()
    assert result['complete'] and status['summary_current']
    assert status['rule_details'][recommended['id']]['statement']==recommended['statement']
    response=client.get(f'/api/v1/projects/{pid}/skills/export')
    assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        names=set(package.namelist())
        assert {'project-thesis-rules/SKILL.md','project-thesis-literature/SKILL.md',
                'project-thesis-rules/references/writing-guide/index.md'}<=names
        assert any(name.startswith('project-thesis-rules/references/writing-guide/abstract-') for name in names)

    built=bundles.build(pid)[0]
    assert built['manifest']['ai_summary_status']=='current'
    guide_records=records(built,'references/writing-guide/')
    assert {recommended['id'],mandatory['id']} <= {identity for item in guide_records for identity in item['rule_ids']}
    assert {modality for item in guide_records for modality in item['modalities'].values()}=={'recommended','mandatory'}
    assert {recommended['id'],mandatory['id']} <= {identity for item in guide_records for identity in item['rule_resources']}
    assert all(path.startswith('references/effective/abstract-') for item in guide_records for path in item['rule_resources'].values())
    assert 'writing-guide/index.md' in built['body']

    target=tmp_path/'skill-export';bundles.export(pid,target,require_rule_summary=True)
    folder=target/'project-thesis-rules'
    assert (folder/'agents/openai.yaml').is_file()
    exported=(folder/'references/index.md').read_text(encoding='utf-8')
    assert 'writing-guide/index.md' in exported
    for markdown in folder.rglob('*.md'):
        for link in re.findall(r'\]\(([^)]+)\)',markdown.read_text(encoding='utf-8')):
            assert (markdown.parent/link).is_file(),(markdown,link)

    original=file(client,pid,'摘要说明研究方法。',role='rules')
    effective=rule(pid,original,'摘要说明研究方法。');publish(pid,[effective],version=2)
    monkeypatch.setattr(provider,'get_key',lambda *args:'test-key')
    cfg=provider.config();cfg.update(model='test-model',context_limit=32000,max_output_tokens=1024)
    monkeypatch.setattr(provider,'config',lambda:cfg)
    monkeypatch.setattr(tasks,'model_call',lambda task,system,user,manifest:{
        'text':db.dumps({'guidance':[{'text':'写作时交代研究方法。','rule_ids':[effective['id']]}],'checks':[]}),
    })
    guide_task=tasks.enqueue(pid,'rule_skill_summary',{
        'package_id':db.one('SELECT rule_package_id FROM projects WHERE id=?',(pid,))['rule_package_id'],
        'input_hash':rule_skill_summaries._input(pid)[2],
    })
    tasks.run_one(guide_task['id'])
    current_export=tmp_path/'current-export';bundles.export(pid,current_export)
    monkeypatch.setattr(skill_runtime,'SKILL_ROOT',current_export)
    catalogue=skill_runtime.discover()
    frozen={'catalogue':catalogue}
    instruction=skill_runtime.load(frozen,bundles.IDS[0])
    guide_index_path=next(item['path'] for item in instruction['resources'] if item['path']=='references/writing-guide/index.md')
    guide_index=skill_runtime.load(frozen,bundles.IDS[0],guide_index_path)
    guide_path=next(item['path'] for item in guide_index['resources'] if item['path'].startswith('references/writing-guide/abstract-'))
    guide=skill_runtime.load(frozen,bundles.IDS[0],guide_path)
    assert any(item['path'].startswith('references/effective/abstract-') for item in guide['resources'])
    publish(pid,[effective],version=3)
    assert not rule_skill_summaries.status(pid)['summary_current']
    assert bundles.build(pid)[0]['manifest']['ai_summary_status']=='literal_fallback'
    assert client.get(f'/api/v1/projects/{pid}/skills/export').status_code==200


def test_partial_or_outdated_ai_rule_guide_never_appears_current(client,monkeypatch,tmp_path):
    pid=project(client);original=file(client,pid,'摘要说明研究方法。',role='rules')
    effective=rule(pid,original,'摘要说明研究方法。');publish(pid,[effective])
    _,details,fingerprint=rule_skill_summaries._input(pid)
    db.set_setting('project_rule_skill_summary:'+pid,{'package_id':details['package_id'],'input_hash':fingerprint,'checkpoint':{'0':{}}})
    assert not rule_skill_summaries.status(pid)['summary_current']
    assert bundles.build(pid)[0]['manifest']['ai_summary_status']=='literal_fallback'
    exported=bundles.export(pid,tmp_path/'stale-export',require_rule_summary=True)
    assert (tmp_path/'stale-export').exists() and exported['skills'][0]['rule_summary_status']=='literal_fallback'


def test_ai_rule_guide_rejects_missing_and_foreign_rule_ids():
    allowed={'rule-a','rule-b'}
    missing={'guidance':[{'text':'只覆盖一条。','rule_ids':['rule-a']}],'checks':[]}
    foreign={'guidance':[{'text':'带入外部规则。','rule_ids':['rule-a','rule-b','foreign']}],'checks':[]}
    for value in (missing,foreign):
        with pytest.raises(ValueError):rule_skill_summaries._validate(db.dumps(value),allowed)


def test_large_rule_resources_and_manifest_stay_within_actual_encoded_budget(client):
    pid=project(client);resources={}
    record={'id':'large','statement':'完整原文'*600,'nested':{'values':['限定条件']*100}}
    pages=bundles._records(resources,'effective/global',[record])
    assert pages and all(len(text.encode())<=bundles.RESOURCE_LIMIT for text in resources.values())
    details={'sources':[],'guide_resources':['references/writing-guide/global-'+str(i)+'.json' for i in range(400)]}
    bundle=bundles._bundle(pid,bundles.IDS[0],resources,details)
    assert all(len(text.encode())<=bundles.RESOURCE_LIMIT for text in bundle['resources'].values())
    assert json.loads(bundle['resources']['references/manifest.json'])['manifest_resources']
