"""Visual completion receipts bind real document nodes, bytes and source scope."""
from . import db,security,documents,paper_plans as plans
from .writing_agent.common import digest,fail


def check(pid,revision,visual_id,body):
    plan=plans.validate_current(pid,revision)
    visual=next((v for v in plan['content']['visuals'] if v['id']==visual_id),None)
    if not visual:fail('PLAN_VISUAL_UNKNOWN','图表需求不属于当前方案',404)
    if body.get('reviewed') is not True:fail('PLAN_VISUAL_REVIEW_REQUIRED','请实际核对图表内容、图文关系及可读性后记录检查')
    task=next(t for t in plan['content']['tasks'] if t['id']==visual['anchor_task_id'])
    node=next(n for n in plan['content']['nodes'] if n['id']==task['node_id'])
    section=security.require_section(node['section_id']);rev=documents.current(section)
    if not rev:fail('PLAN_BODY_MISSING','图表需要先插入对应正文')
    doc=db.loads(rev['document'],{});found=[n for n in documents.nodes(doc) if n.get('attrs',{}).get('nodeId')==body.get('node_id')]
    if len(found)!=1 or found[0]['type'] not in ('figure','table'):fail('PLAN_VISUAL_NODE_INVALID','请选择当前正文中的真实图或表')
    actual=found[0]
    if visual['kind']=='table' and actual['type']!='table' or visual['kind']!='table' and actual['type']!='figure':
        fail('PLAN_VISUAL_TYPE_INVALID','正文图表类型与需求不一致')
    from .paper_plan_runtime import requirement_status
    requirements={r['id']:r for r in plan['content']['requirements']}
    for rid in visual['requirement_ids']:
        if not requirement_status(pid,plan,requirements[rid])['ready']:fail('PLAN_VISUAL_EVIDENCE_MISSING','图表所需原始依据尚未满足',requirement_id=rid)
    sha=None;aid=actual.get('attrs',{}).get('artifactId')
    if actual['type']=='figure':
        artifact=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(aid,pid))
        if not artifact or not artifact['sha256']:fail('PLAN_VISUAL_ASSET_MISSING','图表未绑定实际文件')
        if visual['artifact_id'] and aid!=visual['artifact_id']:fail('PLAN_VISUAL_ASSET_MISMATCH','正文使用的资产与已采用方案不一致')
        sha=artifact['sha256'];path=security.safe_object(sha)
        if digest(path.read_bytes())!=sha:fail('PLAN_VISUAL_BYTES_CHANGED','图表文件内容与登记哈希不一致',409)
        metadata=db.loads(artifact['metadata'],{})
        if visual['kind']=='screenshot' and not (metadata.get('actual_capture') or metadata.get('capture_receipt') or artifact['kind']=='screenshot' and metadata.get('verification_origin')=='imported'):
            fail('PLAN_SCREENSHOT_NOT_CAPTURED','运行截图需要实际采集或明确导入记录，示意图不能代替')
        raw=path.read_bytes()
        if raw.lstrip().startswith((b'<svg',b'<?xml')):
            import xml.etree.ElementTree as ET
            try:
                root=ET.fromstring(raw)
                if root.tag.split('}')[-1]!='svg':raise ValueError('不是SVG')
            except (ET.ParseError,ValueError):fail('PLAN_VISUAL_FILE_INVALID','图表文件不能解析')
        else:
            from PIL import Image
            try:
                with Image.open(path) as image:image.verify()
            except Exception:fail('PLAN_VISUAL_FILE_INVALID','图片文件不能解析')
    result={'visual_id':visual_id,'section_id':section['id'],'node_id':body['node_id'],'node_hash':digest(actual),
            'artifact_id':aid,'sha256':sha,'review_origin':'author_visual_review','completion_checks':visual['completion_checks'],
            'scope':'人工核对内容、图文对应和可读性；不授予额外研究事实支持','checked_at':db.now()}
    db.execute('INSERT INTO paper_plan_preparation VALUES(?,?,?,?,?,?) ON CONFLICT(plan_revision,preparation_id) DO UPDATE SET state=excluded.state,result=excluded.result,updated_at=excluded.updated_at',
        (pid,revision,'visual:'+visual_id,'available',db.dumps(result),db.now()))
    return result


def status(pid,plan,visual,frozen):
    row=db.one('SELECT * FROM paper_plan_preparation WHERE project_id=? AND plan_revision=? AND preparation_id=?',(pid,plan['id'],'visual:'+visual['id']))
    if not row or row['state']!='available':return {'code':'PLAN_VISUAL_UNCHECKED','visual_id':visual['id'],'message':'必需图表尚未完成内容和视觉核对'}
    report=db.loads(row['result'],{});revision=frozen['revisions'].get(report['section_id'])
    doc=db.loads((revision or {}).get('document'),{})
    actual=next((n for n in documents.nodes(doc) if n.get('attrs',{}).get('nodeId')==report['node_id']),None)
    if not actual or digest(actual)!=report['node_hash']:return {'code':'PLAN_VISUAL_CHANGED','visual_id':visual['id'],'message':'图表节点已变化或未出现在当前正文'}
    if report.get('artifact_id'):
        artifact=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(report['artifact_id'],pid))
        if not artifact or artifact['sha256']!=report['sha256']:return {'code':'PLAN_VISUAL_CHANGED','visual_id':visual['id'],'message':'图表文件版本变化，请重新核对'}
    return None
