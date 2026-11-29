"""Demand-driven diagram selection for chapter visual plans.

The kind of figure is decided by the question a section has to answer, by an
explicit request in the writing instruction, and by the project facts that
were actually read. Chapter numbers never decide the diagram type: the third
chapter is not "the module figure chapter", nor is the fourth chapter "the
layered architecture chapter". A section may need several different kinds,
and two different sections may legitimately need the same kind.

Every node, edge and label below is taken from registered source material
(database/page/route/test rows plus ``domain_facts`` extracted from source).
When the facts a kind needs are absent, the kind is reported as a gap instead
of being faked with generic nodes. This keeps "generate what this section
actually needs" compatible with "do not invent evidence".
"""
import re

from .additional_visuals import LABELS as EXTRA_LABELS

BUILTIN_LABELS = {'flowchart': '流程图', 'use_case': '用例图', 'er': 'ER 图'}
DIAGRAM_KINDS = {**BUILTIN_LABELS, **EXTRA_LABELS}
DIAGRAM_KINDS.pop('three_line_table', None)

# Ordered catalogue. ``signals`` describe the argument a section is making;
# they are NOT chapter numbers. ``needs`` is documentation for the matching
# function below, which is the authoritative material gate.
CATALOG = (
    {'kind': 'use_case', 'label': '用例图', 'group': 'requirements',
     'purpose': '外部角色与功能用例之间的关联',
     'signals': r'角色|参与者|用例|权限|谁能|谁可以|actor|use[ _-]?case',
     'aliases': ('用例关系图', '用例图', 'use case diagram'),
     'needs': '真实角色声明 + 功能入口'},
    {'kind': 'flowchart', 'label': '流程图', 'group': 'frontend',
     'purpose': '操作、判断分支与返回步骤',
     'signals': r'流程|步骤|分支|校验|判断|异常处理|处理过程|流转|workflow',
     'aliases': ('业务流程图', '程序流程图', '流程图'),
     'needs': '源码中登记的判断/回退分支'},
    {'kind': 'sequence', 'label': '时序图', 'group': 'api',
     'purpose': '参与方之间消息的方向与登记顺序',
     'signals': r'时序|顺序图|序列图|消息顺序|请求响应|调用顺序|生命线|交互顺序|sequence',
     'aliases': ('时序交互图', '顺序图', '序列图', '时序图'),
     'needs': '真实调用点或合约方法'},
    {'kind': 'data_flow', 'label': '数据流图', 'group': 'api',
     'purpose': '数据起点、处理步骤与存储终点',
     'signals': r'数据流|数据流向|数据传递|数据来源|处理步骤|输入输出|数据链路|data[ _-]?flow',
     'aliases': ('数据流程图', '数据流图'),
     'needs': '真实读写语句或路由 + 数据表'},
    {'kind': 'er', 'label': 'ER 图', 'group': 'database',
     'purpose': '实体、属性与已声明外键引用',
     'signals': r'实体关系|ER\s*图|外键|数据模型|实体联系|表间关系',
     'aliases': ('实体联系图', '实体关系图', 'ER 图', 'ER图'),
     'needs': '已声明外键的物理表'},
    {'kind': 'architecture', 'label': '架构图', 'group': 'frontend',
     'purpose': '层次划分、组件归属与层间关系',
     'signals': r'架构|分层|层次|总体设计|系统结构|技术架构|层次结构',
     'aliases': ('总体架构图', '系统架构图', '分层架构图', '架构图'),
     'needs': '至少两类真实材料（页面/路由/表）'},
    {'kind': 'module', 'label': '功能模块图', 'group': 'requirements',
     'purpose': '功能分解与模块层级',
     'signals': r'功能模块|模块划分|功能分解|模块组成|模块层级|功能结构|模块结构',
     'aliases': ('功能模块图', '模块结构图', '功能结构图', '模块图'),
     'needs': '真实页面与实现模块'},
    {'kind': 'class_diagram', 'label': '类图', 'group': 'database',
     'purpose': '类、属性、操作与关系类型',
     'signals': r'类图|类结构|对象模型|继承关系|依赖关系|聚合|组合类|UML\s*类',
     'aliases': ('类结构图', 'UML类图', 'UML 类图', '类图'),
     'needs': '源码中登记的类或接口定义'},
    {'kind': 'contract_interaction', 'label': '合约交互图', 'group': 'api',
     'purpose': '链上链下参与方与合约方法调用',
     'signals': r'合约|链上|链下|钱包|智能合约|solidity|mint\b|调用合约|issuer|发行方|签发',
     'aliases': ('链上链下交互图', '合约调用图', '合约交互图'),
     'needs': '源码中登记的合约方法'},
    {'kind': 'circuit', 'label': '电路设计图', 'group': 'database',
     'purpose': '输入信号、约束模块与输出信号',
     'signals': r'电路|零知识|zk\b|zkp|circom|约束电路|证明生成|signal|witness',
     'aliases': ('零知识电路图', '约束电路图', '电路设计图', '电路图'),
     'needs': '源码中登记的电路模板与信号'},
    {'kind': 'structure', 'label': '结构示意图', 'group': 'frontend',
     'purpose': '组成、连接、分类或拓扑关系',
     'signals': r'组成|结构|拓扑|分类关系|构成|连接关系|关系结构',
     'aliases': ('组成结构图', '关系结构图', '结构示意图', '拓扑图', '结构图'),
     'needs': '任意已登记材料'},
)
BY_KIND = {row['kind']: row for row in CATALOG}
ORDER = [row['kind'] for row in CATALOG]
# When a generic goal needs material-driven variety, prefer structural kinds
# first so a chapter does not end up with five near-identical flow diagrams.
DIVERSITY_ORDER = ('architecture', 'class_diagram', 'module', 'sequence',
                   'data_flow', 'contract_interaction', 'circuit',
                   'use_case', 'flowchart', 'structure')

_ALIASES = sorted(
    [(alias, kind) for kind, row in BY_KIND.items() for alias in row['aliases']],
    key=lambda pair: -len(pair[0]))


def demand_text(section, instruction='', materials=None):
    """The section's own question, not its chapter number."""
    parts = [section.get('title', ''), section.get('goal', ''),
             instruction or '', (materials or {}).get('demand_hint', '')]
    return ' '.join(str(part or '') for part in parts)


def explicit_kinds(text):
    """Diagram kinds the section names verbatim (longest alias wins).

    A matched alias is consumed from the text so a longer name does not also
    trigger a shorter one embedded inside it: "数据流程图" must not be read
    as both a data-flow diagram and a plain flowchart.
    """
    remaining = text
    found = []
    for alias, kind in _ALIASES:
        if alias in remaining:
            if kind not in found:
                found.append(kind)
            remaining = remaining.replace(alias, ' ' * len(alias))
    return [kind for kind in ORDER if kind in found]


def semantic_kinds(text):
    """Diagram kinds implied by what the section has to explain."""
    return [kind for kind in ORDER
            if re.search(BY_KIND[kind]['signals'], text, re.I)
            and kind != 'structure']


def _facts(materials, category):
    return [row for row in materials.get('domain_facts', [])
            if row.get('category') == category]


def material_status(kind, materials):
    """Return (available, missing_reason) for one diagram kind."""
    pages = materials.get('frontend_pages', [])
    routes = materials.get('api_routes', [])
    tables = materials.get('database_tables', [])
    tests = materials.get('test_cases', [])
    runs = materials.get('execution_records', [])
    calls = [call for page in pages for call in page.get('api_calls', [])]
    facts = {category: _facts(materials, category)
             for category in ('role', 'branch', 'class', 'data_flow', 'contract', 'circuit')}
    groups = sum(bool(group) for group in (pages, routes, tables))
    if kind == 'use_case':
        ok = bool(facts['role']) and bool(pages or routes)
        return ok, '' if ok else '缺少真实角色声明或功能入口，不能编造参与者'
    if kind == 'flowchart':
        ok = bool(facts['branch'])
        return ok, '' if ok else '缺少源码中登记的判断/回退分支，不补造成功路径'
    if kind == 'sequence':
        ok = bool(facts['contract']) or (bool(calls) and bool(routes or pages))
        return ok, '' if ok else '缺少已登记的调用点或合约方法'
    if kind == 'data_flow':
        ok = bool(facts['data_flow']) or (bool(routes) and bool(tables))
        return ok, '' if ok else '缺少读写语句或路由与数据表的对应依据'
    if kind == 'er':
        ok = any(table.get('foreign_keys') for table in tables)
        return ok, '' if ok else '当前材料中没有已声明外键，不能按字段名猜关系'
    if kind == 'architecture':
        ok = groups >= 2
        return ok, '' if ok else '层次划分需要至少两类真实材料'
    if kind == 'module':
        ok = bool(pages)
        return ok, '' if ok else '缺少真实页面与实现模块'
    if kind == 'class_diagram':
        ok = len(facts['class']) >= 1
        return ok, '' if ok else '缺少源码中登记的类或接口定义'
    if kind == 'contract_interaction':
        ok = bool(facts['contract'])
        return ok, '' if ok else '缺少源码中登记的合约方法，不能虚构合约'
    if kind == 'circuit':
        ok = bool(facts['circuit'])
        return ok, '' if ok else '缺少源码中登记的电路模板与信号'
    if kind == 'structure':
        ok = bool(pages or routes or tables or tests or runs or facts['contract'])
        return ok, '' if ok else '本章没有可用的已登记材料'
    return False, '未知图种'


def select(section, materials, instruction='', limit=None):
    """Choose diagram kinds from demand, then from what the materials afford.

    Explicit requests win, then semantic signals, then material affordance.
    Chapter kind is deliberately never consulted. ``er`` is excluded here
    because the existing foreign-key builder in chapter_visual_plans owns it;
    explicit ER requests are still checked by ``findings``.
    """
    text = demand_text(section, instruction, materials)
    explicit = explicit_kinds(text)
    semantic = [kind for kind in semantic_kinds(text) if kind not in explicit]
    # Rotate the diversity pool by the demand text itself, so two sections
    # with different questions do not always receive the same filler kinds.
    rotation = sum(ord(char) for char in text) % len(DIVERSITY_ORDER)
    rotated = DIVERSITY_ORDER[rotation:] + DIVERSITY_ORDER[:rotation]
    affordance = [kind for kind in rotated
                  if kind not in explicit and kind not in semantic
                  and kind not in ('structure', 'er')
                  and material_status(kind, materials)[0]]
    primary=explicit+semantic
    related={'contract_interaction':('sequence','flowchart'),
             'use_case':('module','flowchart'),'architecture':('module','data_flow')}
    focused=bool(explicit and re.search(r'只画|只绘制|只生成|仅画|仅绘制|仅生成',text))
    supporting=[] if focused else [other for kind in primary for other in related.get(kind,())
                                   if other not in primary and material_status(other,materials)[0]]
    relevant=primary+supporting if primary else affordance
    ordered = [kind for kind in relevant if kind != 'er']
    usable, gaps = [], []
    for kind in ordered:
        ok, missing = material_status(kind, materials)
        if ok and kind not in usable:
            usable.append(kind)
        elif not ok:
            gaps.append({'diagram_kind': kind, 'reason': missing})
        if limit is not None and len(usable) >= max(limit,len([kind for kind in explicit if kind!='er'])):
            break
    owned_er='er' in (explicit+semantic) and material_status('er',materials)[0]
    if 'er' in explicit and not material_status('er',materials)[0]:gaps.append({'diagram_kind':'er','reason':material_status('er',materials)[1]})
    if not usable and not owned_er and material_status('structure', materials)[0]:
        usable.append('structure')
    return {'text': text, 'explicit': explicit, 'semantic': semantic,
            'affordance': affordance, 'kinds': usable, 'gaps': gaps}


def _clip(value, limit=56):
    return re.sub(r'\s+', ' ', str(value or '')).strip()[:limit]


def _page_label(page):
    labels = page.get('labels') or []
    return _clip(labels[0] if labels else page.get('route', ''), 40)


def _rows(materials, *lanes):
    result = []
    for lane in lanes:
        result.extend(materials.get(lane, []) or [])
    return result


def _evidence(rows):
    return list(dict.fromkeys(eid for row in rows for eid in row.get('evidence_ids', [])))


def _spec(kind, title, nodes_key, nodes, edges, **extra):
    spec = {'kind': kind, 'title': _clip(title, 60), nodes_key: nodes,
            'edges' if kind != 'sequence' else 'messages': edges}
    spec.update(extra)
    return spec


# ---------------------------------------------------------------------------
# Per-kind builders. Each returns (group, spec, rows, task, terms, extra_ids)
# or None when the real elements are insufficient.
# ---------------------------------------------------------------------------

def _build_use_case(materials):
    roles = _facts(materials, 'role')
    pages = materials.get('frontend_pages', [])[:6]
    routes = materials.get('api_routes', [])[:6]
    if not roles:
        return None
    actors = [{'id': 'a%d' % i, 'label': _clip(row['name'], 24), 'shape': 'actor'}
              for i, row in enumerate(roles[:4])]
    cases = []
    for i, page in enumerate(pages):
        value = _page_label(page)
        if value:
            cases.append({'id': 'u%d' % i, 'label': value, 'shape': 'use_case'})
    for i, route in enumerate(routes):
        if len(cases) >= 12:
            break
        value = _clip(route.get('method', '') + ' ' + route.get('route', ''), 40)
        if value:
            cases.append({'id': 'r%d' % i, 'label': value, 'shape': 'use_case'})
    if not cases:
        return None
    edges = []
    for actor in actors:
        for case in cases[:3]:
            edges.append({'source': actor['id'], 'target': case['id'],
                          'relation': 'association', 'label': ''})
    spec = _spec('use_case', '角色与功能用例关联', 'nodes', actors + cases, edges)
    rows = _rows(materials, 'frontend_pages', 'api_routes')
    extra = _evidence(roles)
    return ('requirements', spec, rows,
            '按真实角色名称与功能入口说明关联；角色与用例的对应关系以已登记声明为据，不推断未声明的操作结果或权限继承。',
            [a['label'] for a in actors] + [c['label'] for c in cases], extra)


def _build_flowchart(materials):
    branches = _facts(materials, 'branch')[:8]
    if not branches:
        return None
    nodes = [{'id': 'start', 'label': '开始', 'shape': 'start'}]
    edges = []
    previous = 'start'
    for i, fact in enumerate(branches):
        key = 'n%d' % i
        detail = fact.get('detail', {}) or {}
        shape = 'decision' if detail.get('kind') == 'decision' else 'process'
        nodes.append({'id': key, 'label': _clip(detail.get('label') or fact['name'], 60),
                      'shape': shape})
        edges.append({'source': previous, 'target': key, 'label': ''})
        previous = key
    nodes.append({'id': 'end', 'label': '结束', 'shape': 'end'})
    edges.append({'source': previous, 'target': 'end', 'label': ''})
    spec = _spec('flowchart', '已登记判断与处理步骤', 'nodes', nodes, edges)
    rows = branches
    return ('frontend', spec, rows,
            '按源码中登记的 require、revert、if 等片段说明判断与处理节点；节点是静态登记，不据此补造未登记的分支走向、异常恢复或运行成功。',
            [node['label'] for node in nodes if node['id'] not in ('start', 'end')],
            _evidence(branches))


def _build_sequence(materials):
    contracts = _facts(materials, 'contract')[:4]
    pages = materials.get('frontend_pages', [])[:2]
    routes = materials.get('api_routes', [])[:2]
    tables = materials.get('database_tables', [])[:2]
    participants = []
    def add_part(pid, label, kind):
        if len(participants) >= 8:
            return
        participants.append({'id': pid, 'label': _clip(label, 40), 'kind': kind})
    for i, page in enumerate(pages):
        comps = page.get('components') or []
        add_part('p%d' % i, comps[0]['name'] if comps else _page_label(page), 'component')
    for i, route in enumerate(routes):
        add_part('r%d' % i, route.get('method', '') + ' ' + route.get('route', ''), 'component')
    for i, fact in enumerate(contracts):
        add_part('c%d' % i, fact.get('detail', {}).get('contract') or fact['name'], 'contract')
    for i, table in enumerate(tables):
        add_part('t%d' % i, table['name'], 'database')
    if len(participants) < 2:
        return None
    messages = []
    ids = [p['id'] for p in participants]
    # Only registered call points become messages; no invented success path.
    for i, page in enumerate(pages):
        for call in (page.get('api_calls') or [])[:2]:
            if len(ids) > 1:
                messages.append({'source': ids[0], 'target': ids[1],
                                 'label': _clip(call.get('symbol', ''), 60), 'kind': 'sync'})
    for i, fact in enumerate(contracts):
        if 'c%d' % i in ids and len(ids) > 1:
            messages.append({'source': ids[0], 'target': 'c%d' % i,
                             'label': _clip(fact.get('detail', {}).get('method') or fact['name'], 60),
                             'kind': 'sync'})
            for call in (fact.get('detail', {}).get('calls') or [])[:1]:
                messages.append({'source': 'c%d' % i, 'target': ids[-1],
                                 'label': _clip(call, 60), 'kind': 'sync'})
    if not messages:
        return None
    spec = {'kind': 'sequence', 'title': _clip('参与方与已登记调用点', 60),
            'participants': participants, 'messages': messages[:20]}
    rows = _rows(materials, 'frontend_pages', 'api_routes', 'database_tables')
    return ('api', spec, rows,
            '按源码中已登记的调用点、合约方法与数据表说明消息方向；不补造未登记的返回成功、耗时、异常处理或运行先后结论。',
            [p['label'] for p in participants] + [m['label'] for m in spec['messages']],
            _evidence(contracts))


def _build_data_flow(materials):
    flows = _facts(materials, 'data_flow')[:6]
    pages = materials.get('frontend_pages', [])[:2]
    routes = materials.get('api_routes', [])[:3]
    tables = materials.get('database_tables', [])[:3]
    nodes = []
    for i, page in enumerate(pages):
        value = _page_label(page)
        if value:
            nodes.append({'id': 'e%d' % i, 'label': value, 'shape': 'entity'})
    for i, route in enumerate(routes):
        nodes.append({'id': 'p%d' % i,
                      'label': _clip(route.get('method', '') + ' ' + route.get('route', ''), 40),
                      'shape': 'process'})
    for i, table in enumerate(tables):
        nodes.append({'id': 's%d' % i, 'label': _clip(table['name'], 40), 'shape': 'storage'})
    if len(nodes) < 2:
        return None
    edges = []
    for i in range(len(nodes) - 1):
        edges.append({'source': nodes[i]['id'], 'target': nodes[i + 1]['id'],
                      'label': _clip(nodes[i]['label'], 60),
                      'processing': _clip(flows[i]['detail'].get('processing', ''), 120) if i < len(flows) else ''})
    spec = _spec('data_flow', '数据流向与存储', 'nodes', nodes, edges)
    rows = _rows(materials, 'frontend_pages', 'api_routes', 'database_tables')
    return ('api', spec, rows,
            '按已登记页面、路由与数据表说明数据起点、处理位置与存储终点；处理步骤取自源码片段，不推断未声明的转换或校验结果。',
            [node['label'] for node in nodes] + [edge['label'] for edge in edges],
            _evidence(flows))


def _build_architecture(materials):
    pages = materials.get('frontend_pages', [])[:3]
    routes = materials.get('api_routes', [])[:3]
    tables = materials.get('database_tables', [])[:3]
    layers = []
    if pages:
        layers.append({'id': 'layer0', 'label': '前端页面层', 'components': [
            {'id': 'p%d' % i, 'label': _page_label(page)} for i, page in enumerate(pages)]})
    if routes:
        layers.append({'id': 'layer1', 'label': '服务端接口层', 'components': [
            {'id': 'r%d' % i, 'label': _clip(route.get('method', '') + ' ' + route.get('route', ''), 40)}
            for i, route in enumerate(routes)]})
    if tables:
        layers.append({'id': 'layer2', 'label': '数据存储层', 'components': [
            {'id': 't%d' % i, 'label': _clip(table['name'], 40)} for i, table in enumerate(tables)]})
    if len(layers) < 2:
        return None
    edges = []
    for i in range(len(layers) - 1):
        for left, right in zip(layers[i]['components'][:2], layers[i + 1]['components'][:2]):
            edges.append({'source': left['id'], 'target': right['id'], 'label': '层间交互'})
    spec = {'kind': 'architecture', 'title': _clip('系统层次与组件归属', 60),
            'layers': layers, 'edges': edges}
    rows = _rows(materials, 'frontend_pages', 'api_routes', 'database_tables')
    return ('frontend', spec, rows,
            '按真实页面、路由与数据表说明层次划分及组件归属；只表达静态层次，不声称具体调用链、部署方式或性能结论。',
            [component['label'] for layer in layers for component in layer['components']], [])


def _build_module(materials):
    pages = [page for page in materials.get('frontend_pages', []) if _page_label(page)]
    if not pages:
        return None
    nodes = [{'id': 'root', 'label': '已登记功能入口'}]
    edges = []
    for i, page in enumerate(pages):
        key = 'm%d' % i
        nodes.append({'id': key, 'label': _page_label(page)})
        edges.append({'source': 'root', 'target': key, 'label': ''})
        comps = page.get('components') or []
        for j,component in enumerate(comps):
            child = 'c%d_%d' % (i,j)
            nodes.append({'id': child, 'label': _clip(component['name'], 80)})
            edges.append({'source': key, 'target': child, 'label': '实现模块'})
    spec = _spec('module', '功能入口与模块层级', 'nodes', nodes, edges)
    return ('requirements', spec, _rows(materials, 'frontend_pages'),
            '按真实页面名称与导入模块说明功能分解；模块层级是静态依赖关系，不据此推断角色权限、执行顺序或系统响应。',
            [node['label'] for node in nodes], [])


def _build_class_diagram(materials):
    classes = _facts(materials, 'class')[:6]
    if not classes:
        return None
    entries = [{'id': 'k%d' % i, 'label': _clip(fact['name'], 80),
                'attributes': [_clip(x, 100) for x in (fact.get('detail', {}).get('attributes') or [])],
                'operations': [_clip(x, 100) for x in (fact.get('detail', {}).get('operations') or [])]}
               for i, fact in enumerate(classes)]
    spec = {'kind': 'class_diagram', 'title': _clip('类与成员登记', 60),
            'classes': entries, 'edges': []}
    rows = classes
    return ('database', spec, rows,
            '按源码中登记的类名、属性与操作说明静态类型结构；未登记的继承、依赖与聚合关系不补画，图不证明运行行为。',
            [entry['label'] for entry in entries], _evidence(classes))


def _build_contract_interaction(materials):
    contracts = _facts(materials, 'contract')[:5]
    if not contracts:
        return None
    pages = materials.get('frontend_pages', [])[:1]
    routes = materials.get('api_routes', [])[:1]
    caller = None
    if routes:
        caller = _clip(routes[0].get('method', '') + ' ' + routes[0].get('route', ''), 40)
    elif pages:
        comps = pages[0].get('components') or []
        caller = _clip(comps[0]['name'] if comps else _page_label(pages[0]), 40)
    nodes = []
    if caller:
        nodes.append({'id': 'caller', 'label': caller, 'shape': 'process', 'location': 'off_chain'})
    for i, fact in enumerate(contracts):
        detail = fact.get('detail', {}) or {}
        nodes.append({'id': 'x%d' % i,
                      'label': _clip(detail.get('method') and detail.get('contract', '') + '.' + detail['method'] or fact['name'], 40),
                      'shape': 'process', 'location': detail.get('location', 'on_chain')})
    if len(nodes) < 2:
        return None
    edges = []
    if caller:
        for i in range(len(contracts)):
            edges.append({'source': 'caller', 'target': 'x%d' % i,
                          'label': _clip((contracts[i].get('detail', {}).get('method') or ''), 60)})
    for i, fact in enumerate(contracts):
        for call in (fact.get('detail', {}).get('calls') or [])[:1]:
            edges.append({'source': 'x%d' % i, 'target': 'x%d' % min(i + 1, len(contracts) - 1),
                          'label': _clip(call, 60)})
    edges = [edge for edge in edges if edge['source'] != edge['target']]
    if not edges:
        edges = [{'source': nodes[0]['id'], 'target': nodes[1]['id'], 'label': ''}]
    spec = _spec('contract_interaction', '链上链下调用登记', 'nodes', nodes, edges)
    rows = _rows(materials, 'frontend_pages', 'api_routes', 'database_tables')
    return ('api', spec, rows,
            '按源码中登记的合约方法、调用目标与文件路径区分链上链下参与方；只画已登记调用方向，不虚构钱包、预言机或未部署合约，也不证明交易成功。',
            [node['label'] for node in nodes] + [edge['label'] for edge in edges],
            _evidence(contracts))


def _build_circuit(materials):
    circuits = _facts(materials, 'circuit')[:3]
    if not circuits:
        return None
    nodes = []
    edges = []
    for i, fact in enumerate(circuits):
        detail = fact.get('detail', {}) or {}
        template = detail.get('template') or fact['name']
        center = 'k%d' % i
        nodes.append({'id': center, 'label': _clip(template, 40), 'shape': 'process'})
        for j, signal in enumerate((detail.get('inputs') or [])):
            key = 'i%d_%d' % (i, j)
            nodes.append({'id': key, 'label': _clip(signal, 80), 'shape': 'entity'})
            edges.append({'source': key, 'target': center, 'label': ''})
        for j, signal in enumerate((detail.get('outputs') or [])):
            key = 'o%d_%d' % (i, j)
            nodes.append({'id': key, 'label': _clip(signal, 80), 'shape': 'entity'})
            edges.append({'source': center, 'target': key, 'label': ''})
        for j, component in enumerate((detail.get('components') or [])):
            key = 'm%d_%d' % (i, j)
            nodes.append({'id': key, 'label': _clip(component, 80), 'shape': 'process'})
            edges.append({'source': center, 'target': key, 'label': ''})
    if len(nodes) < 2 or len(nodes) > 20:
        return None
    spec = _spec('circuit', '约束电路信号组织', 'nodes', nodes, edges[:30])
    rows = circuits
    return ('database', spec, rows,
            '按源码中登记的模板名、输入输出信号与内部组件说明约束组织；这是设计结构登记，不冒充电路已运行或证明已生成。',
            [node['label'] for node in nodes], _evidence(circuits))


def _build_structure(materials):
    candidates = []
    for lane, field in (('frontend_pages', 'labels'), ('api_routes', 'route'),
                        ('database_tables', 'name'), ('test_cases', 'name'),
                        ('execution_records', 'name')):
        for row in materials.get(lane, []):
            if field == 'labels':
                value = _page_label(row)
            else:
                value = row.get(field) or ''
            if value:
                candidates.append((_clip(value, 40), row))
    if not candidates:
        for row in _facts(materials, 'contract'):
            candidates.append((_clip(row['name'], 40), row))
    if not candidates:
        return None
    # One real item still yields a two-node composition diagram; the safety
    # net guarantees a material-backed chapter is never table-only.
    nodes = [{'id': 'root', 'label': '本章材料组成'}]
    edges = []
    rows = []
    for i, (value, row) in enumerate(candidates[:6]):
        key = 'n%d' % i
        nodes.append({'id': key, 'label': value})
        edges.append({'source': 'root', 'target': key, 'label': ''})
        rows.append(row)
    spec = _spec('structure', '本章材料组成', 'nodes', nodes, edges)
    return ('frontend', spec, rows,
            '按真实材料名称说明本章分析对象的组成；只表达静态对应关系，不推断流程、权限或结果。',
            [node['label'] for node in nodes if node['id'] != 'root'], [])


BUILDERS = {
    'use_case': _build_use_case, 'flowchart': _build_flowchart,
    'sequence': _build_sequence, 'data_flow': _build_data_flow,
    'architecture': _build_architecture, 'module': _build_module,
    'class_diagram': _build_class_diagram,
    'contract_interaction': _build_contract_interaction,
    'circuit': _build_circuit, 'structure': _build_structure,
    # ER is produced by the existing foreign-key builder in chapter_visual_plans.
}


def build_specs(section, materials, add, instruction=''):
    """Emit demand-driven diagram plans through the chapter plan ``add`` hook.

    Returns the selection report so callers can record material gaps. ``add``
    is ``add(group, spec, rows, task, terms, *, extra_evidence, demand_driven)``.
    """
    report = select(section, materials, instruction)
    emitted = []
    for kind in report['kinds']:
        builder = BUILDERS.get(kind)
        if builder is None:
            # ER and any future kind owned by the material-level builders are
            # not missing-material gaps; the existing plan already covers them.
            continue
        from .visual_plan_batches import material_views,page_quality,split_view
        from fastapi import HTTPException
        pending=material_views(kind,materials);built=[]
        while pending:
            view=pending.pop(0);value=builder(view)
            if not value:continue
            if kind in ('class_diagram','circuit','module','flowchart','architecture'):
                try:
                    if page_quality(value[1])['text_status']!='pass':
                        raise ValueError('按论文150毫米宽、210毫米可用高度排版时文字低于7磅')
                except (ValueError,HTTPException) as error:
                    smaller=split_view(kind,view)
                    if smaller:pending[:0]=smaller
                    else:
                        gap={'diagram_kind':kind,'reason':str(error)}
                        report['gaps'].append(gap)
                        materials.setdefault('gaps',[]).append({'kind':'visual_layout_unavailable',**gap})
                    continue
            built.append(value)
        if not built:
            if kind not in [gap['diagram_kind'] for gap in report['gaps']]:
                report['gaps'].append({'diagram_kind': kind,'reason':'材料条目不足以形成合法图结构'})
            continue
        for i,(group,spec,rows,task,terms,extra) in enumerate(built):
            if len(built)>1:spec={**spec,'title':spec['title'][:75]+f'（{i+1}/{len(built)}）'}
            add(group,spec,rows,task,terms,extra_evidence=extra,demand_driven=True)
        emitted.append(kind)
    report['emitted'] = emitted
    return report
