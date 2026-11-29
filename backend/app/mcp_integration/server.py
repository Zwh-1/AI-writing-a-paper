"""Self-hosted, project-scoped backend capabilities using the official MCP server.

No arbitrary SQL, filesystem paths, shell, credentials or mutation API are exposed.
Launching this process grants only the named project's source-permitted read tools.
"""
from fastapi import HTTPException
from .. import db, security
from .contracts import fail

BUILTIN_BUSINESS = ['M06', 'M08', 'M11', 'M14', 'M15', 'M16', 'M17', 'M18', 'M19', 'M20', 'M21',
                    'M22', 'M24', 'M25', 'M26', 'M27', 'M31', 'M33', 'M35', 'M36', 'M38', 'M39',
                    'M42', 'M44', 'M48', 'M49', 'M50', 'M51', 'M52', 'M53']


def build(pid, free_suite=False):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations
    from .. import resource_refs as refs
    security.require_project(pid)
    server = MCPServer('Yantai project backend', version='1.0.0', log_level='CRITICAL',
        instructions='只读取启动时绑定项目的获准资料；目录、摘要、笔记和工具输出不能当作人工核验或原始研究结果。')
    readonly = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    def limited(limit, maximum=40):
        if type(limit) is not int or not 1 <= limit <= maximum: fail('INVALID_RANGE', '读取条数超出范围')
        return limit

    @server.tool(annotations=readonly)
    def project_overview() -> dict[str, object]:
        """读取当前项目题目、研究简报和章节导航；导航不代表正文已读或研究已完成。"""
        project = security.require_project(pid)
        sections = db.rows('SELECT id,title,kind,position,state,current_revision_id FROM sections WHERE project_id=? ORDER BY position LIMIT 200', (pid,))
        return {'project_id': pid, 'title': project['title'], 'brief': db.loads(project['brief'], {}), 'sections': sections,
                'classification': 'project_navigation'}

    @server.tool(annotations=readonly)
    def search_materials(query: str, limit: int = 8) -> dict[str, object]:
        """搜索本项目准许外发的原文片段。返回可定位来源，不凭检索片段宣称全文已读。"""
        from .. import parsers
        if not query.strip() or len(query) > 2000: fail('INVALID_QUERY', '检索问题为空或过长')
        rows = parsers.search(pid, query, remote=True)[:limited(limit, 20)]
        result = []
        for row in rows:
            ref = refs.make(pid, 'source', row['id'])
            refs.validate(pid, [ref], remote=True)
            result.append({**{k: row[k] for k in ('id', 'file_id', 'locator', 'text') if k in row}, 'source_ref': ref})
        return {'items': result, 'classification': 'search_preview', 'read_scope': 'returned_passages_only'}

    @server.tool(annotations=readonly)
    def read_source(source_id: str) -> dict[str, object]:
        """按实际来源ID读取获准原文及定位；不能输入自编原文。"""
        from ..knowledge_service import read_source as read
        ref = refs.make(pid, 'source', source_id)
        refs.validate(pid, [ref], remote=True)
        return {'source': read(pid, source_id, remote=True), 'source_refs': [ref], 'classification': 'actual_passage'}

    @server.tool(annotations=readonly)
    def list_references(query: str = '', limit: int = 20) -> dict[str, object]:
        """查询项目书目元数据，包含原始核对状态；书目记录不代表全文证据。"""
        from ..reference_service import get
        rows = db.rows('SELECT id FROM bibliography WHERE project_id=? ORDER BY created_at DESC LIMIT 1000', (pid,))
        items = []
        for row in rows:
            value = get(pid, row['id'])
            if query.casefold() in db.dumps(value['metadata']).casefold(): items.append(value)
            if len(items) >= limited(limit): break
        return {'items': items, 'classification': 'metadata_only'}

    @server.tool(annotations=readonly)
    def read_product(kind: str, identity: str, version: str) -> dict[str, object]:
        """读取确定版本的资料、笔记、资产、正文、规则或研究产物，复核来源与外发权限。"""
        from ..product_service import content
        ref = {'type': kind, 'id': identity, 'version': version, 'project_id': pid}
        return content(pid, ref, remote=True)

    @server.tool(annotations=readonly)
    def list_products(query: str = '', kind: str = '', limit: int = 20) -> dict[str, object]:
        """检索本项目产物目录；后续用read_product读取具体版本和内容。"""
        from ..product_service import catalog
        result = catalog(pid, query=query, kind=kind, limit=limited(limit))
        return {'catalog': result, 'classification': 'product_navigation'}

    @server.tool(annotations=readonly)
    def read_rules(limit: int = 40, section_id: str | None = None, operation: str = 'generate', stage: str = 'compose', offset: int = 0) -> dict[str, object]:
        """读取当前项目已发布规则包以及待裁决冲突；候选规则不伪称已发布。"""
        from .. import rules
        package = db.one('SELECT * FROM rule_packages WHERE id=(SELECT rule_package_id FROM projects WHERE id=?) AND project_id=?', (pid,pid))
        if package and not section_id: refs.validate(pid, [refs.make(pid, 'rule_package', package['id'])], remote=True)
        if package:
            original=package
            rows=db.loads(package['rules'],[])
            if section_id:
                section=security.require_section(section_id)
                if section['project_id']!=pid:raise HTTPException(404,'章节不属于当前项目')
                from ..rule_registry import OPERATIONS,STAGES
                if operation not in OPERATIONS or stage not in STAGES:raise HTTPException(422,'规则阶段或操作无效')
                rows=rules.applicable(original,section,operation,stage=stage)
                for rule in rows:
                    if rule.get('source_id'):refs.validate(pid,[refs.make(pid,'source',rule['source_id'])],remote=True)
            if type(offset) is not int or offset<0:raise HTTPException(422,'规则分页位置无效')
            count=limited(limit)
            package={**package,'rules':rows[offset:offset+count],'source_manifest':db.loads(package['source_manifest'],[]),'total_rules':len(rows),'next_offset':offset+count if offset+count<len(rows) else None,'scope':'applicable_rules' if section_id else 'navigation_requires_application_plan'}
        conflicts = rules.conflicts(pid)[:limited(limit)]
        # Conflicts may include unpublished rules; validate their own origins.
        def validate_rules(value):
            if isinstance(value, dict):
                if value.get('source_id'):
                    refs.validate(pid, [refs.make(pid, 'source', value['source_id'])], remote=True)
                for child in value.values(): validate_rules(child)
            elif isinstance(value, list):
                for child in value: validate_rules(child)
        validate_rules(conflicts)
        return {'published': package, 'conflicts': conflicts, 'classification': 'workflow_guidance'}

    @server.tool(annotations=readonly)
    def read_terms(query: str = '', limit: int = 30) -> dict[str, object]:
        """读取作者已保存的项目中英文术语；不会自动覆盖术语或推断词典原文。"""
        rows = db.rows('SELECT zh,en FROM terms WHERE project_id=? ORDER BY zh', (pid,))
        return {'items': [r for r in rows if query.casefold() in (r['zh'] + r['en']).casefold()][:limited(limit)], 'classification': 'author_terminology'}

    @server.tool(annotations=readonly)
    def search_knowledge(query: str, namespace: str = 'literature', limit: int = 6) -> dict[str, object]:
        """查询项目知识路由，保留原文、图谱与派生Wiki的不同证据用途。"""
        from ..knowledge_router import query as search
        return search(pid, {'question': query, 'namespace': namespace, 'limit': limited(limit, 12)}, remote=True)

    @server.tool(annotations=readonly)
    def search_graph(query: str, namespace: str = 'literature') -> dict[str, object]:
        """查询项目知识图谱的实体和论断候选；关系不直接变成研究支持证据。"""
        from ..knowledge_tools import execute
        return execute(pid, 'search_graph', {'query': query, 'namespace': namespace})

    @server.tool(annotations=readonly)
    def read_graph_assertion(claim_id: str) -> dict[str, object]:
        """读取图谱论断、支持状态和实际出处。"""
        from ..knowledge_tools import execute
        return execute(pid, 'read_graph_assertion', {'claim_id': claim_id})

    @server.tool(annotations=readonly)
    def search_wiki(query: str, namespace: str = 'literature', limit: int = 4) -> dict[str, object]:
        """搜索本项目派生Wiki，返回版本导航；后续仍须阅读原文。"""
        from ..knowledge_tools import execute
        return execute(pid, 'search_wiki', {'query': query, 'namespace': namespace, 'limit': limited(limit, 8)})

    @server.tool(annotations=readonly)
    def read_wiki_page(page_id: str, offset: int = 0, limit: int = 3) -> dict[str, object]:
        """按范围读取Wiki块和出处；不把综合笔记当原始实验记录。"""
        from ..knowledge_tools import execute
        return execute(pid, 'read_wiki_page', {'page_id': page_id, 'offset': offset, 'limit': limit})

    @server.tool(annotations=readonly)
    def read_tasks(limit: int = 20) -> dict[str, object]:
        """读取当前项目研究待办与任务实际状态；不暴露任务输入中的原文或凭据。"""
        count = limited(limit)
        return {'mentor_tasks': db.rows('SELECT id,section_id,comment,status,resolution FROM mentor_tasks WHERE project_id=? LIMIT ?', (pid, count)),
                'tasks': db.rows('SELECT id,kind,status,phase,progress,updated_at FROM tasks WHERE project_id=? ORDER BY created_at DESC LIMIT ?', (pid, count))}

    @server.tool(annotations=readonly)
    def read_costs() -> dict[str, object]:
        """读取模型与工具费用摘要，区分未知与预留；不暴露凭据。"""
        from .billing import summary
        return summary(pid)

    @server.tool(annotations=readonly)
    def read_diagnostics() -> dict[str, object]:
        """读取本项目MCP调用状态统计；不因协议连通就宣称业务已验收。"""
        return {'states': db.rows('SELECT state,COUNT(*) count FROM mcp_calls WHERE project_id=? GROUP BY state', (pid,)),
                'verification': 'runtime_observation_only'}

    @server.resource('yantai://project/overview')
    def project_resource() -> str:
        """当前绑定项目的研究概览。"""
        return db.dumps(project_overview())

    @server.resource('yantai://project/terms')
    def terms_resource() -> str:
        """项目作者术语。"""
        return db.dumps(read_terms())

    @server.resource('yantai://project/sources/{source_id}')
    def source_resource(source_id: str) -> str:
        """读取一个实际存在且准许外发的项目原文片段。"""
        return db.dumps(read_source(source_id))

    @server.prompt()
    def evidence_workflow(question: str) -> str:
        """按问题检索、读取并对照原文的工作流指导，不授予额外工具权限。"""
        return '研究问题：' + question[:2000] + '\n先检索本项目材料，读取相关原文及限定条件，区分原文、元数据和派生笔记。每项结论关联实际来源，缺少依据时明确保留缺口。生成编辑建议须经用户采用。'

    from .self_hosted import register
    register(server, pid, readonly)
    if free_suite:
        from .providers import register as register_free
        from .self_hosted import OPERATIONS
        register_free(server, pid, readonly, OPERATIONS)
        from .server_access import register as register_commands
        register_commands(server, pid)
    return server


def run(pid, free_suite=False, grant_id=None):
    db.init()
    from .server_access import PRINCIPAL
    if grant_id:
        grant = db.one('SELECT * FROM mcp_server_grants WHERE id=? AND project_id=? AND revoked=0 AND expires_at>?', (grant_id, pid, db.now()))
        if not grant: fail('AUTH_REQUIRED', 'stdio授权已过期或撤销', 403)
        PRINCIPAL.set(grant)
    build(pid, free_suite).run('stdio')


def _http_hosts(allowed_hosts):
    """Additional authorities are exact, explicit deployment configuration."""
    import ipaddress
    import re
    from urllib.parse import urlsplit
    hosts = ['127.0.0.1:*', 'localhost:*', '[::1]:*']
    for authority in allowed_hosts or ():
        if not isinstance(authority, str) or not authority or re.search(r'[\s/*?#@\\]', authority):
            raise ValueError('Allowed Host must be an exact hostname or host:port without a URL scheme')
        parsed = urlsplit('//' + authority)
        hostname = parsed.hostname
        try:
            if not hostname or parsed.path or parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError('Invalid Host')
            try: ipaddress.ip_address(hostname)
            except ValueError:
                if len(hostname) > 253 or not all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', part) for part in hostname.split('.')):
                    raise ValueError('Invalid hostname')
            # Reject malformed empty ports and unbracketed IPv6 authorities.
            if authority.endswith(':') or ':' in hostname and not authority.startswith('['):
                raise ValueError('Invalid authority')
        except ValueError as error:
            raise ValueError('Allowed Host must be an exact valid hostname or host:port') from error
        hosts.append(authority.lower())
    return list(dict.fromkeys(hosts))


def http_app(pid, token, *, json_response=False, free_suite=False, allowed_hosts=()):
    """Dedicated MCP data plane; it never mounts the workbench control-plane API."""
    import secrets
    if not isinstance(token, str) or (len(token) < 32 or any(c.isspace() for c in token)) and not (free_suite and token == ''):
        raise ValueError('PAPER_MCP_TOKEN must be a single-line random token of at least 32 characters')
    from mcp.server.transport_security import TransportSecuritySettings
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=_http_hosts(allowed_hosts), allowed_origins=[])
    app = build(pid, free_suite).streamable_http_app(json_response=json_response, max_request_body_size=1024 * 1024, stateless_http=True, transport_security=security)
    class Authenticated:
        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http':
                headers = dict(scope.get('headers', []))
                value = headers.get(b'authorization', b'')
                from .server_access import PRINCIPAL, by_token
                principal = None
                authenticated = bool(token) and secrets.compare_digest(value, ('Bearer ' + token).encode('utf-8'))
                if not authenticated and value.startswith(b'Bearer '):
                    from fastapi import HTTPException
                    try:
                        principal = by_token(pid, value[7:].decode('utf-8')); authenticated = True
                    except (HTTPException, UnicodeDecodeError): pass
                if not authenticated:
                    await send({'type': 'http.response.start', 'status': 401, 'headers': [(b'www-authenticate', b'Bearer'), (b'content-type', b'application/json')]})
                    await send({'type': 'http.response.body', 'body': b'{"error":"authentication_required"}'})
                    return
                # Browser origins cannot silently acquire this backend's authority.
                if b'origin' in headers:
                    await send({'type': 'http.response.start', 'status': 403, 'headers': []})
                    await send({'type': 'http.response.body', 'body': b'Origin denied'})
                    return
                context = PRINCIPAL.set(principal)
                try: await app(scope, receive, send)
                finally: PRINCIPAL.reset(context)
                return
            await app(scope, receive, send)
    return Authenticated()


def run_http(arguments):
    import argparse
    import os
    import uvicorn
    parser = argparse.ArgumentParser(description='Serve one project via authenticated MCP on loopback')
    parser.add_argument('project_id')
    parser.add_argument('--port', type=int, default=8775)
    parser.add_argument('--json-response', action='store_true')
    parser.add_argument('--free-suite', action='store_true')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--allowed-host', action='append', default=[], help='Exact external Host authority; repeat for explicit hostname and hostname:port values')
    parser.add_argument('--ssl-certfile')
    parser.add_argument('--ssl-keyfile')
    options = parser.parse_args(arguments)
    if not 1024 <= options.port <= 65535: parser.error('port must be between 1024 and 65535')
    if options.host not in ('127.0.0.1', '::1', 'localhost') and not (options.ssl_certfile and options.ssl_keyfile): parser.error('Public binding requires TLS certificate and key; a TLS reverse proxy can use the default loopback listener')
    db.init()
    try:
        app = http_app(options.project_id, os.environ.get('PAPER_MCP_TOKEN', ''), json_response=options.json_response, free_suite=options.free_suite, allowed_hosts=options.allowed_host)
    except ValueError as error:
        parser.error(str(error))
    uvicorn.run(app, host=options.host, port=options.port, ssl_certfile=options.ssl_certfile, ssl_keyfile=options.ssl_keyfile, access_log=False, log_level='critical')
