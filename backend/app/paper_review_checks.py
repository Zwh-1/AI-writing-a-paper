"""Deterministic checks of the actual candidate documents, never a truth verdict."""
import re
from collections import Counter
from decimal import Decimal
from . import documents
from .writing_agent.common import digest


PLACEHOLDER = re.compile(r'待补(?:证据|充|材料|数据)?|\bTODO\b|\bTBD\b', re.I)
# Chapters whose argument must rest on literature and on explained diagrams.
# A conclusion summarises rather than argues, so it is exempt from both.
ARGUMENT_KINDS = {'introduction', 'literature', 'requirements', 'system_design',
                  'implementation', 'results'}
VISUAL_KINDS = {'introduction', 'literature', 'requirements', 'system_design',
                'implementation', 'results'}
CAPTION_IDENTIFIER = re.compile(r'[A-Za-z][A-Za-z0-9_]{3,}')
# Use the export guard's exact marker vocabulary so substantive evidence
# limits remain valid in both candidate review and the delivered document.
from .delivery_guard import FORBIDDEN as DELIVERY_ARTIFACT


def hard_blockers(report):
    """Derived buckets may be absent/stale; original blocker findings survive."""
    values=[*(report.get('buckets') or {}).get('hard_blocker', []),
            *[row for row in report.get('findings', []) if row.get('severity') == 'blocker']]
    seen=set(); result=[]
    for row in values:
        identity=row.get('id') or digest(row)
        if identity not in seen:
            seen.add(identity);result.append(row)
    return result


def word_count(text):
    text = re.sub(r'\[(?:cite|figref):[^\]]*\]', '', text)
    return len(re.findall(r'[\u3400-\u9fff]|[A-Za-z0-9]+(?:[.\-\u2019\x27][A-Za-z0-9]+)*', text))


def numbers(text):
    text = re.sub(r'\[cite:[^\]]*\]', '', text)
    return Counter(str(Decimal(n).normalize()) for n in re.findall(r'(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?![A-Za-z0-9]|\.\d)', text))


def review(output, plan=(), references=None, figure_policy=None, citation_plan=None):
    items = output.get('paper_sections', [])
    by_id = {s['section_id']: s for s in items}
    goals = {s['id']: s for s in plan}
    books = None if references is None else {r['id'] for r in references}
    findings, metrics, occurrences = [], [], {}
    from .local_diagnostic_projection import current
    projected_findings,local_receipts=current(output)
    finding_ids = set()
    placeholder_count = 0
    targets = {(s['section_id'], n.get('attrs', {}).get('nodeId'))
               for s in items for n in documents.nodes(s['document']) if n['type'] in ('figure', 'table')}

    def add(code, message, sids, *, node_id=None, excerpt='', severity='warning', action=''):
        identity = digest([code, sids, node_id, excerpt])[:24]
        if identity in finding_ids:
            return
        finding_ids.add(identity)
        findings.append({'id': identity, 'code': code, 'severity': severity, 'message': message,
                         'section_ids': sids, 'node_id': node_id, 'excerpt': excerpt[:300],
                         'suggested_action': action, 'method': 'local_document_check'})

    for sid in goals.keys() - by_id.keys():
        add('missing_section', '整篇候选缺少提纲中的章节', [sid], severity='error')
    for item in items:
        sid = item['section_id']
        doc = item['document']
        nodes = list(documents.nodes(doc))
        text = documents.plain(doc)
        goal = goals.get(sid, {})
        from .manuscript_counts import measure
        count_rule=goal.get('counting_rule')
        if not count_rule and goal.get('min_words') is not None:
            from .manuscript_counts import DEFAULT_RULE as internal_rule
            count_rule={**internal_rule,'scope':{k:v for k,v in internal_rule['scope'].items() if k not in ('included_kinds','exclude_node_types')}}
        measured = measure(doc, goal.get('kind','body'), count_rule, item.get('revision_id')) if count_rule else None
        count = measured['actual_count'] if measured else word_count(text)
        target = goal.get('target_words', 0)
        minimum = goal.get('min_words')
        maximum = goal.get('max_words')
        citations = [n for n in nodes if n['type'] == 'citation']
        visuals = [n for n in nodes if n['type'] in ('figure', 'table')]
        citation_parents = {c.get('attrs', {}).get('nodeId'): p for p in nodes if p['type'] in ('paragraph', 'heading')
                            for c in documents.nodes(p) if c['type'] == 'citation'}
        proposals = {p.get('node_id'): p for p in item.get('citation_proposals', [])}
        for finding in projected_findings.get(sid,[]):
            critical=finding.get('kind') in {'result_evidence_level','claim_mapping_invalid','citation_mapping_invalid','citation_source_invalid','claim_span_invalid','citation_evidence_gap'}
            add('writing_'+str(finding.get('kind','quality')),finding.get('message','写作质量仍待核对'),[sid],
                node_id=finding.get('node_id'),excerpt=finding.get('text',''),severity='error' if critical else 'warning',
                action=finding.get('repair_query','按定位问题补读并局部修订'))
        metric = {'section_id': sid, 'title': item['title'], 'words': count,
                  'target_words': target, 'min_words': minimum, 'max_words': maximum,
                  'citations': len(citations), 'visuals': len(visuals)}
        if measured:
            metric.update(budget_revision_id=goal.get('budget_revision_id'), count_breakdown=measured,
                          school_requirement_status=count_rule.get('school_requirement_status','pending'))
        if measured and not measured['included']:
            metric.update(in_range=None, delta=None)
        elif minimum is not None and maximum is not None:
            metric['in_range'] = minimum <= count <= maximum
            metric['delta'] = count - target
            if count < minimum:
                add('section_below_budget_min', f'本节约{count}字，低于预算下限{minimum}字', [sid],
                    action='先检查是否遗漏必要论点；材料不足时记录缺口，不用重复内容凑字数。')
            elif count > maximum:
                add('section_above_budget_max', f'本节约{count}字，超过预算上限{maximum}字', [sid],
                    action='定位重复或超出本章职责的段落，提出局部压缩或预算转移建议，不直接截断正文。')
        metrics.append(metric)
        if item.get('degraded'):
            add('degraded_output', '本节模型未按JSON契约返回，已按纯文本保留：没有引用、来源与事实标注', [sid],
                severity='error', action='重新生成本节，或人工补齐依据后再采用；不要直接当作有据正文提交。')
        if not text.strip():
            add('empty_section', '章节没有有效正文', [sid], severity='error')
        elif target and count < target * .4:
            add('short_section', f'本节约{count}字，明显低于目标{target}字', [sid],
                action='据已有依据补足问题、方法、解释和局限，材料不足时明确列出缺口，避免凑字数。')
        # A section whose blocks are only headings (or headings plus a caption)
        # still passes documents.plain(), yet renders as a chapter with no body.
        blocks = [b for b in doc.get('content', []) if isinstance(b, dict)]
        heading_positions = [i for i, b in enumerate(blocks) if b.get('type') == 'heading']
        for position, index in enumerate(heading_positions):
            end = heading_positions[position + 1] if position + 1 < len(heading_positions) else len(blocks)
            has_body = any(b.get('type') == 'paragraph' and documents.plain(b).strip()
                          for b in blocks[index + 1:end])
            if not has_body:
                add('heading_only_section', '小节只有标题、没有实质正文，导出后会表现为章节缺失', [sid],
                    excerpt=documents.plain(blocks[index])[:120], severity='error',
                    action='补写该小节的正文；缺口只记入 missing_materials，正文不得用占位标记代替。')
        if item.get('missing_materials'):
            add('missing_materials', '本节有尚缺资料或未完成的阅读范围', [sid],
                excerpt='；'.join(item['missing_materials']), action='核对缺口；不能据尚未读取的范围推断结果。')
        for node in nodes:
            attrs = node.get('attrs', {})
            nid = attrs.get('nodeId')
            kind = node['type']
            if kind in ('paragraph', 'heading'):
                passage = documents.plain(node)
                marks = len(PLACEHOLDER.findall(passage))
                placeholder_count += marks
                if marks:
                    add('placeholder', f'本段包含{marks}处待补标记', [sid], node_id=nid, excerpt=passage,
                        severity='error',
                        action='补齐真实依据并把缺口记入 missing_materials；正文不得保留待补标记。')
                if DELIVERY_ARTIFACT.search(passage):
                    add('delivery_artifact', '正文含草稿占位、自曝式元话语或泄漏的域代码，不能直接交付',
                        [sid], node_id=nid, excerpt=passage, severity='error',
                        action='移除草稿占位和明文域代码；阅读进度记入结构化字段，实质研究范围、证据限制与缺少执行记录的说明须保留在正文。域代码由导出程序生成。')
                normalized = re.sub(r'\s+', '', passage)
                if len(normalized) >= 35:
                    occurrences.setdefault(normalized, []).append((sid, nid))
                if re.search(r'\[(?:cite|figref):[^\]]*\]', ''.join(n.get('text', '') for n in documents.nodes(node) if n['type'] == 'text')):
                    add('literal_reference', '引用标记被写成了普通文字，无法参与索引和导出', [sid], node_id=nid,
                        excerpt=passage, severity='error', action='使用实际提供的文献ID或图表ID建立结构化引用。')
            if kind == 'citation':
                if books is not None and attrs.get('citationId') not in books:
                    add('unknown_citation', '引用文献不属于本次论文文献表', [sid], node_id=nid, severity='error')
                linked = proposals.get(nid, {})
                if not any(linked.get(k) for k in ('source_ids', 'knowledge_unit_ids', 'document_reading_ids')):
                    parent = citation_parents.get(nid, {})
                    if not any(parent.get('attrs', {}).get(k) for k in ('sourceIds', 'knowledgeUnitIds', 'documentReadingIds')):
                        add('citation_without_reading', '引用没有关联已读原文，需核对支持范围', [sid], node_id=nid,
                            action='读取对应原文并关联引用依据；文献元数据不能替代原文。')
            if kind == 'crossReference':
                target_sid = attrs.get('targetSectionId') or sid
                if (target_sid, attrs.get('targetId')) not in targets:
                    add('broken_visual_reference', '图表交叉引用的目标已不存在', [sid], node_id=nid,
                        severity='error', action='保留原图表节点或重新关联实际存在的图表，禁止手写编号。')
            if kind in ('figure', 'table') and not attrs.get('caption', '').strip():
                add('missing_caption', '图表缺少题名，无法形成完整目录', [sid], node_id=nid,
                    action='依据实际图表内容补齐题名。')
            if kind in ('figure', 'table') and CAPTION_IDENTIFIER.search(attrs.get('caption') or ''):
                add('caption_identifier', '题名含英文表名或代码标识符，不符合名词性题名要求', [sid],
                    node_id=nid, excerpt=(attrs.get('caption') or '')[:80],
                    action='题名改为纯中文名词短语，表名与字段名放在正文说明。')
            if kind == 'table':
                # A table node that references content nobody resolved renders as
                # an empty table and is silently dropped, losing the whole table.
                cells = [documents.plain(cell) for row in node.get('content', [])
                         for cell in row.get('content', []) if isinstance(cell, dict)]
                if cells and not any(value.strip() for value in cells):
                    add('empty_table', '表格内容为空，导出时会被当作空表丢弃', [sid], node_id=nid,
                        severity='error' if attrs.get('artifactId') else 'warning',
                        action='补齐表格数据并绑定来源；不要用只有表头的表占位。')
        if item['kind'] == 'abstract_en':
            translation = item.get('manifest', {}).get('paper_translation', {})
            source = by_id.get(translation.get('source_section_id'))
            if not source or translation.get('source_text_hash') != digest(source['text']):
                add('stale_translation', '英文摘要与当前中文摘要候选版本不对应', [sid], severity='error',
                    action='重新翻译本次完整中文摘要，保留数字、条件和待补标记。')
            elif numbers(text) != numbers(source['text']):
                add('abstract_numbers', '中英文摘要的数字出现差异，需要逐项核对', [source['section_id'], sid],
                    action='对照当前中文摘要重新翻译，不能新增或省略数字；此检查不判断数值真实。')
        # A chapter can pass plain-text and word-count checks while carrying no
        # citation at all, or while its figures never made it into the document.
        # Both used to surface only at export, after the chapter was adopted.
        if citation_plan:
            required={c['id'] for c in citation_plan['claims'] if c['section_id']==sid and c['evidence_type']=='literature' and c['required'] and c['status']!='omit'}
            mapped={(n.get('attrs',{}).get('claimMapping') or {}).get('plan_claim_id') for n in citations}
            if required-mapped:
                add('citation_claim_gap',f'本章有 {len(required-mapped)} 条必需论点尚未对应原文', [sid],action='请对照引用计划逐项核查。')
        elif item['kind'] in ARGUMENT_KINDS:
            if books and count >= 500 and not citations:
                add('section_without_citation', '本章没有引用任何文献，论证缺少来源支撑', [sid],
                    severity='error',
                    action='依据本章reference_plan中的书目补引；只引与论点对应的文献，不堆砌。')
        if item['kind'] in VISUAL_KINDS and figure_policy and not any(n['type'] == 'figure' for n in nodes):
            add('section_without_visual', '本章没有任何插图，图种计划未能落地', [sid],
                severity='error',
                action='按本节论证需求补图：先确定要说明的关系，再用真实材料画出节点与连接。')
    for item in items:
        for finding in (item.get('brief_check') or {}).get('findings', []):
            add(finding.get('code', 'brief_check'), finding.get('message', ''), [item['section_id']],
                excerpt=finding.get('excerpt', ''), action=finding.get('suggested_action', ''),
                severity='warning')
    cited = {n.get('attrs', {}).get('citationId') for item in items
             for n in documents.nodes(item['document']) if n['type'] == 'citation'}
    cited.discard(None)
    coverage = None
    if books:
        used = cited & books
        coverage = {'cited': len(used), 'total': len(books),
                    'ratio': round(len(used) / len(books), 4)}
        # Registered-but-never-cited books used to pass silently and the
        # reference list then shrank to the handful that happened to be cited.
        if not citation_plan and coverage['ratio'] < .6:
            add('bibliography_coverage_low',
                '全书仅引用 %d/%d 篇书目，文献表会随字数缩水' % (coverage['cited'], coverage['total']),
                [item['section_id'] for item in items], severity='error',
                action='按各章reference_plan分配的书目补引，逐篇对应论点后再导出。')
    repeated = []
    for passage, locations in occurrences.items():
        sids = sorted({sid for sid, _ in locations})
        if len(sids) > 1:
            repeated.append({'text': passage, 'sections': [by_id[sid]['title'] for sid in sids], 'section_ids': sids})
            add('repeated_paragraph', '多个章节出现相同长段落', sids, excerpt=passage,
                action='按章节任务消除重复，保留必要的定义与引用；需要复述时解释其新作用。')
    return {'local_diagnostic_receipts':local_receipts,'placeholder_count': placeholder_count, 'repeated_paragraphs': repeated,
            'missing_materials': [{'section_id': s['section_id'], 'title': s['title'], 'items': s['missing_materials']}
                                  for s in items if s.get('missing_materials')],
            'findings': findings, 'counts': dict(Counter(f['severity'] for f in findings)),
            'section_metrics': metrics, 'verification': 'unverified_draft',
            'bibliography_coverage': coverage,
            'note': '本地检查覆盖章节完整性、待补内容、字数、重复、引用结构、图表目标和摘要版本；事实真实性、引用支持和论证成立仍需审阅。'}
