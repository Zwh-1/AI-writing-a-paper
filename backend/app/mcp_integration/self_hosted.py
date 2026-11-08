"""Local business providers backed by owning services, without external accounts."""
from .. import db, security, resource_refs
from .contracts import digest, fail

OPERATIONS = {'M14': 'read_bibliography_passages', 'M15': 'lookup_project_terminology',
              'M17': 'query_project_graph', 'M18': 'query_project_wiki', 'M26': 'query_project_memory',
              'M50': 'project_tool_ledger', 'M51': 'project_tool_diagnostics', 'M52': 'project_product_catalog'}


def register(server, pid, readonly):
    def scope(value):
        if value not in ('project', pid): fail('SCOPE_DENIED', '内置服务只提供当前项目范围', 403)

    @server.tool(annotations=readonly)
    def read_bibliography_passages(question: str, reference_refs: list[dict], topics: list[str] = [], read_budget: dict = {}) -> dict[str, object]:
        """M14：读取选定本地书目已关联原件的真实段落；缺原件时保留缺口。"""
        from ..reference_service import get
        from ..knowledge_service import read_source
        from ..source_access import require_file
        if len(reference_refs) > 20: fail('INVALID_RANGE', '一次最多阅读20项本地书目')
        limit = read_budget.get('max_passages', 8)
        if type(limit) is not int or not 1 <= limit <= 20: fail('INVALID_RANGE', '段落读取上限为1至20')
        passages, missing, refs = [], [], []
        for ref in reference_refs:
            if ref.get('type') != 'reference': fail('INVALID_REFERENCE', '必须选择真实书目引用')
            resource_refs.validate(pid, [ref], remote=True)
            reference = get(pid, ref['id'])
            if not reference['file_id']:
                missing.append('书目缺少原件：' + ref['id']); continue
            require_file(pid, reference['file_id'], remote=True)
            rows = db.rows('SELECT id FROM sources WHERE file_id=? ORDER BY rowid LIMIT ?', (reference['file_id'], limit - len(passages)))
            for row in rows:
                source = resource_refs.make(pid, 'source', row['id'])
                resource_refs.validate(pid, [source], remote=True)
                passages.append({'reference_ref': ref, 'source_ref': source, 'passage': read_source(pid, row['id'], remote=True)})
                refs.append(source)
            if len(passages) >= limit:
                missing.append('已达到段落读取额度；其余原文未读'); break
        return {'passages': passages, 'findings': [], 'unresolved': missing, 'source_refs': refs,
                'classification': 'actual_passage', 'read_scope': 'returned_passages_only'}

    @server.tool(annotations=readonly)
    def lookup_project_terminology(term: str, discipline: str = '', language_pair: str = '', project_glossary_ref: dict = {}) -> dict[str, object]:
        """M15：查本项目作者词表，返回实际版本；不冒充外部权威词典。"""
        rows = db.rows('SELECT zh,en FROM terms WHERE project_id=? ORDER BY zh', (pid,))
        entries = [r for r in rows if term.casefold() in (r['zh'] + r['en']).casefold()][:40]
        return {'entries': entries, 'source_version': digest(rows), 'conflicts': [], 'source': 'project_author_glossary', 'classification': 'author_terminology'}

    @server.tool(annotations=readonly)
    def query_project_graph(entity_query: str, namespace: str, predicate_allowlist: list[str] = [], depth: int = 1) -> dict[str, object]:
        """M17：按现有图谱查询实体与实际关系，保留派生资料的支持状态。"""
        from ..knowledge_graph import search
        if not 1 <= depth <= 3: fail('INVALID_RANGE', '图谱深度为1至3')
        value = search(pid, entity_query, namespace, depth, 30, 20, True)
        relations = value.get('assertions', [])
        if predicate_allowlist:
            relations = [r for r in relations if r.get('proposition', {}).get('predicate') in predicate_allowlist]
        return {'entities': value.get('nodes', []), 'relations': relations, 'provider_id': 'project:' + pid,
                'classification': 'derived_graph_not_primary_evidence'}

    @server.tool(annotations=readonly)
    def query_project_wiki(page_scope: str, query: str = '', version: str = '', merge_base: str = '') -> dict[str, object]:
        """M18：按当前项目或具体页面读取本地Wiki；版本不匹配时拒绝。"""
        from .. import knowledge_wiki as wiki
        if merge_base: fail('UNSUPPORTED_MERGE', '内置只读查询不执行远端Wiki合并')
        if page_scope in ('project', pid):
            pages = wiki.search(pid, query, 'literature', 8, True).get('items', [])
            if version: fail('VERSION_REQUIRED', '版本读取必须选择具体页面')
        else:
            page = wiki.get_page(pid, page_scope, remote=True)
            if version and page['version']['id'] != version: fail('REVISION_CONFLICT', 'Wiki版本已变化', 409)
            pages = [page]
        return {'pages': pages, 'conflicts': [], 'classification': 'derived_wiki_not_primary_evidence'}

    @server.tool(annotations=readonly)
    def query_project_memory(query: str, conversation_scope: list[str], memory_kind: str = '', budget: dict = {}) -> dict[str, object]:
        """M26：查询有当前来源许可的作者记忆，保留未解决的作者决定冲突。"""
        from .. import project_memory as memory
        if not memory.policy(pid)['enabled']: fail('MEMORY_DISABLED', '项目记忆已关闭', 403)
        for identity in conversation_scope:
            from ..research_records import get
            get(pid, identity, 'conversation')
        value = memory.view(pid, limit=100)
        visible = []
        for row in value['entries']:
            if memory.state(pid, row, remote=True) != 'current': continue
            if memory_kind and row['data'].get('memory_kind') != memory_kind: continue
            if query.casefold() not in db.dumps(row['data']).casefold(): continue
            if conversation_scope and row['data'].get('conversation_id') not in conversation_scope: continue
            ref = resource_refs.make(pid, 'note', row['id'])
            resource_refs.validate(pid, [ref], remote=True)
            visible.append({**row, 'source_ref': ref})
        visible_ids = {row['id'] for row in visible}
        conflicts = [{**c, 'memory_ids': [identity for identity in c['memory_ids'] if identity in visible_ids]} for c in value['conflicts'] if visible_ids.intersection(c['memory_ids'])]
        return {'episodes': [r for r in visible if r['data']['memory_kind'] != 'author_decision'],
                'decisions': [r for r in visible if r['data']['memory_kind'] == 'author_decision'], 'conflicts': conflicts,
                'classification': 'author_memory_not_research_evidence'}

    @server.tool(annotations=readonly)
    def project_tool_ledger(account_scope: str, call_refs: list[str] = [], attempt_refs: list[str] = [], pricing_refs: list[dict] = [], receipt_refs: list[dict] = [], limit: int = 100, offset: int = 0) -> dict[str, object]:
        """M50：本项目工具账本及未结算预留；不虚构提供方账单。"""
        from .billing import summary
        from . import registry
        from ..expense_evidence import budget_currency
        scope(account_scope)
        for identity in call_refs: registry.owned('mcp_calls', pid, identity)
        for identity in attempt_refs:
            if not db.one('SELECT id FROM mcp_call_attempts WHERE project_id=? AND id=?', (pid, identity)): fail('NOT_FOUND', '调用尝试不存在', 404)
        if not 1 <= limit <= 200: fail('INVALID_PAGE', '每页1至200条')
        ledger = summary(pid, limit, offset); entries = ledger['entries']
        if call_refs: entries = [row for row in entries if row['call_id'] in call_refs]
        return {'entries': entries, 'currency': budget_currency(pid), 'basis': {'kind': 'local_ledger', 'provider_invoice_verified': False,
                'totals': ledger['totals'], 'totals_scope': ledger['totals_scope'], 'total_entries': ledger['total_entries'], 'offset': offset, 'next_offset': ledger['next_offset']},
                'unknown': [row for row in entries if row['state'] == 'unknown']}

    @server.tool(annotations=readonly)
    def project_tool_diagnostics(project_scope: str, task_scope: list[str] = [], call_scope: list[str] = [], time_range: dict = {}, metric_selection: list[str] = []) -> dict[str, object]:
        """M51：本项目调用与尝试状态、时间、错误码，不输出参数与远端原件。"""
        scope(project_scope)
        rows = db.rows('SELECT id,task_id,state,error_code,created_at,updated_at FROM mcp_calls WHERE project_id=? ORDER BY created_at DESC LIMIT 200', (pid,))
        if task_scope: rows = [r for r in rows if r['task_id'] in task_scope]
        if call_scope: rows = [r for r in rows if r['id'] in call_scope]
        for key in time_range:
            if key not in ('start', 'end'): fail('INVALID_RANGE', '时间范围只接受start/end')
        if time_range.get('start'): rows = [r for r in rows if r['created_at'] >= time_range['start']]
        if time_range.get('end'): rows = [r for r in rows if r['created_at'] <= time_range['end']]
        counts = {}
        for row in rows: counts[row['state']] = counts.get(row['state'], 0) + 1
        return {'states': [{'state': k, 'count': v} for k, v in counts.items()],
                'timings': [{k: r[k] for k in ('id', 'created_at', 'updated_at')} for r in rows],
                'failures': [{'id': r['id'], 'code': r['error_code']} for r in rows if r['error_code']], 'redacted': True}

    @server.tool(annotations=readonly)
    def project_product_catalog(external_catalog_scope: str, query: str = '', artifact_refs: list[dict] = [], reuse_target: str = '') -> dict[str, object]:
        """M52：将本项目产物目录作为MCP资料目录；不修改或自动采用论文。"""
        from ..product_service import catalog, content
        scope(external_catalog_scope)
        if len(artifact_refs) > 20: fail('INVALID_RANGE', '一次最多读取20个产物')
        items = [content(pid, ref, remote=True) for ref in artifact_refs] if artifact_refs else catalog(pid, query=query, limit=30)['items']
        return {'items': items, 'versions': [r for r in artifact_refs], 'derivations': [], 'classification': 'project_products'}
