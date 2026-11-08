"""Generate the local V2 delivery record from retained pytest and build evidence."""
from pathlib import Path
import json,hashlib,re,sys,xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.runtime_identity import build_manifest

PLAN=ROOT/'docs/LangChain十七项优化统一实施方案_V2.0_2026-11-08.md'
OUT=ROOT/'docs/LangChain十七项优化实施与验收记录_2026-11-08.md'
RESULTS=ROOT/'test-results'

GROUPS={
    '基础契约与策略':('B00 B01 B02 B03 B04','ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql','test_langchain_optimization / test_langchain_optimization_integration'),
    '预登记协议':('B05','quality_experiments.py','test_langchain_optimization_integration'),
    '调用、重试与终态':('P01 P02 P03 P04 P05 P06','provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py','test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end'),
    '检索和资产':('L01 L02 L03 L04 L05','model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py','test_rag_reranking / test_writing_retrieval / test_langchain_optimization'),
    '阶段响应与共同动作':('O01 O02 A01 A02 A03 A04','ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py','test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization'),
    '记忆和历史':('M01 M02 M03','project_memory.py、conversation_history.py、ProjectMemory.tsx、ChatNotes.tsx','test_project_memory_context / test_langchain_optimization'),
    '容量与计费':('T01 T02 T03','token_measurement.py、source_payload.py、summary_billing.py、request_execution.py','test_langchain_optimization / test_writing_context_packing / test_ai_cache_usage'),
    '调度与关联追踪':('E01 E02 E03 U01','task_scheduling.py、tasks.py、knowledge_compiler.py、material_summary.py、ai_runtime/trace.py','test_langchain_v2_end_to_end / test_langchain_optimization_integration / test_runtime_diagnostics'),
    '配对评价':('Q01 Q02','quality_experiments.py、ai_runtime/api.py、OptimizationControls.tsx','test_langchain_v2_end_to_end / test_langchain_optimization_integration'),
    '生命周期与接口':('D01 D02','knowledge_transfer.py、context_maintenance.py、exports.py、sync_bundle.py、API契约及前端','test_knowledge_operations / test_api_migration / test_langchain_optimization_integration'),
}

PARTIAL={
    'AC04':'本地协议/路由夹具通过；全部真实端点和图像组合未逐一联网验证。',
    'AC16':'让出、重领和公平选择已测；持续负载下的真实排队 P50/P95 尚无运行样本。',
    'AC18':'磁盘变更、校验取消边界有实现；真实大型模型替换及并存加载需设备环境验证。',
    'AC20':'多片段与偏移回归通过；论文真实表格/脚注的语义覆盖未作人工确认。',
    'AC28':'按问题定位、冻结目录和补读夹具通过；真实长论文重要遗漏需人工评价。',
    'AC29':'超长/显式区间和完整性区分已实现；OCR/表格具体版面仍沿原解析器，需真实样本验收。',
    'AC31':'聊天、写作与内置工具共用 6/24 及恢复已测；真实 MCP/外部审批组合沿专项验收。',
    'AC33':'空/重复 ID 拒绝、参数错误及恢复已测；大批次到限和真实供应商配对行为仍需端到端样本。',
    'AC35':'必需工具、目录预算和选择 hash 已测；10/50/100 的真实工具组合负载仍待记录。',
    'AC36':'发现目录持久化和恢复逻辑已接入；动态撤权跨重启的完整组合仍需扩展样本。',
    'AC39':'超过500条的稳定分页、Unicode及版本守卫已测；新机器完整恢复后的界面定位未实测。',
    'AC45':'分页、跨项目、撤权及缺失状态有测试；所有并行观测写入故障点未逐一注入。',
    'AC47':'两组共同账本预算、幂等和失败保留已测；真实MCP收费和共享账单结算无本轮证据。',
    'AC50':'待真实论文 gold、人工逐项评价、实际模型及费用，不以合成夹具代替。',
    'AC51':'完整包、归档、备份及blob回归通过；含优化证据的fork导入明确拒绝，支持isolated恢复和原身份导入。',
    'AC53':'API v1/v2、导出和前端构建通过；Browser内部模块缺失，交互/视觉验收未完成。',
    'AC54':'运行身份及包体校验见构建证据；全新机器的最终包启动/恢复尚未验收。',
    'AC55':'模拟HTTP完整写作、可恢复工具错误及合成评价分别通过；尚无一次真实模型与人工评价的完整链路。',
}


def generate():
    plan=PLAN.read_text(encoding='utf-8');runs=[];latest={}
    for path in sorted(RESULTS.glob('langchain-v2-*.xml'),key=lambda p:p.stat().st_mtime_ns):
        tree=ET.parse(path);cases=tree.findall('.//testcase');counts={'passed':0,'failed':0,'skipped':0}
        for case in cases:
            status='failed' if case.find('failure') is not None or case.find('error') is not None else 'skipped' if case.find('skipped') is not None else 'passed'
            counts[status]+=1
            identity=case.get('classname','')
            # A frozen checkout nested under .runtime is the same test suite.
            # Its filesystem prefix must not inflate the unique pass count.
            if '.tests.' in identity:identity='tests.'+identity.split('.tests.',1)[1]
            latest[(identity,case.get('name'))]={'status':status,'report':path.name}
        runs.append({'file':path.name,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),**counts})
    summary={name:sum(c['status']==name for c in latest.values()) for name in ('passed','failed','skipped')}
    manifest=build_manifest(ROOT)
    release={path.name:json.loads(path.read_text(encoding='utf-8')) for path in RESULTS.glob('langchain-v2-*-smoke.json')}
    package=RESULTS/'langchain-v2-package.json'
    if package.is_file():release[package.name]=json.loads(package.read_text(encoding='utf-8'))
    snapshot=RESULTS/'langchain-v2-snapshot.json'
    if snapshot.is_file():release[snapshot.name]=json.loads(snapshot.read_text(encoding='utf-8'))
    evidence={'schema':'langchain.implementation.evidence.v1','test_result_rule':'latest execution per normalized classname/name; nested frozen checkout prefix removed; no duplicate counting',
        'tests':summary,'runs':runs,'runtime_build':manifest,'real_model_calls':0,'human_gold_is_synthetic':True,
        'browser_status':'blocked_missing_internal_browser_service_module','release':release,'migration_checksums':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'backend/migrations').glob('*.sql')}}
    RESULTS.mkdir(exist_ok=True);(RESULTS/'langchain-v2-evidence.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    text=['# LangChain 十七项优化实施与验收记录','',
        '日期：2026-11-08。对应《LangChain十七项优化统一实施方案 V2.0》。代码已接入工作区，未提交、未部署。',
        '', '**交付结论：十七项均已有代码落点；程序验证、真实服务、人工质量与发布分开登记。不能称55项全部验收通过。** 可选优化默认关闭；可靠性与权限修复持续生效。',
        '', '## 已实现的行为','',
        '- 排名沿召回/重排进入素材包，保留命中片段、Unicode区间、原文版本和实际发送收据。',
        '- 请求由同一prepared构造；阶段容量、实际端点、费用、参数、重试等待和终态接入原账本。发送后未知不自动重放。',
        '- 聊天/写作调查共用6次响应、24次工具上限；可纠正参数错误作为配对观察保存，恢复复用已完成响应。',
        '- 按问题阅读和补读、阅读范围/遗漏、任务相关记忆、required容量阻断和较早历史分页已接入。',
        '- 最终wire计量包含工具、Schema、图像和输出预留；本地tokenizer须校验，观察到低估后禁用。',
        '- 安全边界保存检查点后让出；任务deadline冻结，lease/代次、传输活动和业务进度分别判断。',
        '- 配对实验可登记/执行/盲评/追加修订，冻结来源及非实验配置，共用费用上限；报告缺测保留null。',
        '- 配对写作不自动加入范围外事实、代码观察或图表；规则、任务意图及冻结论文上下文作为两组共同输入。',
        '- 作者最终文本可用author_final_text计算Unicode编辑距离；author_edit_seconds为明确人工填报。实际输入gold召回只据wire阅读收据计算。',
        '- 诊断界面提供策略、时限、追踪、阅读收据、实验顺序/重复次数/预登记门槛及人工评价入口。',
        '', '## 使用方式','',
        '在“接口与设置 → 运行诊断 → 检索、阅读与质量评价”开启新任务策略。总时限也在此配置。已有任务保持冻结策略。',
        '先登记样本和门槛，再执行实验；写作实验要求明确共同预算。source_refs为空表示空来源范围；gold需定位原文unit及Unicode左闭右开区间。登记/读取报告不调用模型。',
        '真实质量通过前保持可选。quality_verified是登记门槛计算结果，不能由一次单元测试或token下降替代真实人工证据。',
        '', '## 原始验证证据','',
        f'保留XML按测试身份去重、以最后结果为准：**{summary["passed"]}通过，{summary["failed"]}失败，{summary["skipped"]}跳过**。本轮模型传输、gold和人工评价均为合成夹具；没有付费模型调用。',
        '', '| 原始结果 | 通过 | 失败 | 跳过 |','| --- | ---: | ---: | ---: |']
    text.extend(f'| [\u200b{r["file"]}](../test-results/{r["file"]}) | {r["passed"]} | {r["failed"]} | {r["skipped"]} |' for r in runs)
    text+=['','早期失败结果保留供复核；最终去重统计以较晚的针对性复测覆盖相同测试。不能把每次重跑的通过数累加。',
        '原始命令均显式pwsh.exe且首先验证PowerShell Core >7.6.0；PAPER_DATA_DIR在导入前指定隔离目录。没有迁移用户论文库。',
        '', '```powershell',"if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }",
        "$env:PAPER_DATA_DIR = Join-Path $PWD '.runtime/optimization-test-bootstrap'",
        '& .runtime/python/python.exe -I -X utf8 runner.py test tests/test_langchain_optimization.py tests/test_langchain_optimization_integration.py tests/test_langchain_v2_end_to_end.py --tb=short',
        '& .runtime/python/python.exe -I -X utf8 scripts/export_api_contract.py',
        '& .runtime/python/python.exe -I -X utf8 scripts/langchain_implementation_report.py','```','',
        '前端：frontend目录执行npm.cmd run build，包含tsc --noEmit及Vite构建。契约导出须直接执行脚本；runner没有run子命令。',
        '', '## 41项任务登记','', '| ID | 交付任务 | 代码/证据 | 状态 |','| --- | --- | --- | --- |']
    mapping={task:(group,files,tests) for group,(ids,files,tests) in GROUPS.items() for task in ids.split()}
    for line in plan.splitlines():
        match=re.match(r'\| ((?:B|P|E|L|O|A|M|T|U|Q|D)\d\d) \| ([^|]+) \|',line)
        if not match:continue
        identity,title=match.groups()
        if identity in mapping:
            group,files,tests=mapping[identity];details=files+'；'+tests;state='已接入；程序样例通过，适用边界见AC表'
        else:
            details={'D03':'本记录所有XML及API/前端构建','D04':'登记/执行/盲评功能可用；真实样本和人工评价缺失','D05':'runtime_identity.py、scripts/package.py及包体证据','D06':'本记录与langchain-v2-evidence.json'}[identity]
            state={'D03':'程序回归通过；部分环境/组合待验收','D04':'待真实执行与人工评价','D05':'本地构建检查；新机器发布验收待完成','D06':'已如实登记；整体验收未关闭'}[identity]
        text.append(f'| {identity} | {title.strip()} | {details} | {state} |')
    text+=['','## 55项验收范围','',
        '“程序样例通过”指当前自动化证据支持主要行为，不表示已穷尽所有真实端点、文件版面与设备组合。下列部分验证项保留剩余条件，不能自动升级为整项通过。',
        '', '| AC | 范围 | 本轮证据与剩余条件 |','| --- | --- | --- |']
    for line in plan.splitlines():
        match=re.match(r'\| (AC\d\d) \| ([^|]+) \|',line)
        if match:
            identity,scope=match.groups();text.append(f'| {identity} | {scope.strip()} | '+('部分验证：'+PARTIAL[identity] if identity in PARTIAL else '程序样例通过；参考上表对应模块测试及保留XML。')+' |')
    text+=['','## 迁移、恢复与回退','',
        f'当前工作区迁移登记CURRENT={manifest.get("database_schema_version")}；本方案新增025_langchain_optimization.sql对应逻辑21。后续MCP迁移按已有登记保留，冻结包版本见包体验证JSON。没有修改已应用的旧迁移。隔离测试覆盖从MCP基线20升级、故障回滚、重复升级、外键和未来版本拒绝。',
        '完整本地备份包含全库和objects；完整知识包动态收集新表和blob，归档保留恢复所需业务收据。含优化执行证据时，fork导入明确拒绝，防止重写ID后破坏冻结hash；可使用isolated恢复或原身份导入。旧轻量sync_bundle不支持这些新证据，明确提示改用完整备份/知识包。',
        '关闭策略仅影响新任务。数据库不降级，unknown不清零，已完成候选与费用不重算。退回旧程序必须配套旧完整备份。',
        '', '## 尚未关闭的验收条件','',
        '1. D04/AC50：真实论文gold、实际模型/用量/费用、作者修改与逐项人工评价。本轮没有这些真实数据，也未将夹具作为收益报告。',
        '2. 界面交互/视觉：Browser工具报Cannot find module .../browser/26.1103.31037/scripts/browser-service.mjs；当前可用技能版本为26.1027.30824。构建通过不能替代点击和视觉验收。',
        '3. 全新机器和真实服务：最终便携包重启/恢复，真实MCP外部服务、OCR/表格长资料和持续排队负载仍需目标环境证据。',
        '', '## 本地启动与包体证据','',
        '隔离启动脚本为scripts/langchain_release_smoke.py，使用专用数据目录、新API和实际worker，仅运行两组零预算本地检索，不读取真实论文库或发送模型请求。证据存在时列于下表；包内文档是打包时快照，解包后的最后验证见源码目录本记录与JSON。','',
        '| 证据 | 结果 |','| --- | --- |']
    for name,value in release.items():
        if 'passed' in value:
            result=('通过' if value['passed'] else '失败')+'；本地任务 '+str(value['local_tasks_succeeded'])+'，模型发送 '+str(value['model_http_sends'])
            result+='；前端/服务身份 '+('一致' if value.get('frontend_server_identity_match') else '本次未检查')
        elif 'package_bytes' in value:
            result='包体hash校验 '+str(value.get('manifest_hashes_verified'))+'，字节 '+str(value['package_bytes'])
        else:result='冻结源码 '+str(value.get('source_fingerprint',''))
        text.append(f'| [{name}](../test-results/{name}) | {result} |')
    text+=['','交付包基于冻结快照构建。冻结期间工作区另有MCP修改，因此当前工作区身份与包体身份分别记录；包体前端、API及worker的一致性以最终解包smoke证据为准。较早的smoke保留为历史记录。',
        '包内文档为打包时快照；最后一次解包验证及包体SHA-256见本目录实施记录和test-results/langchain-v2-package.json。']
    text+=['','## 工作区身份','',
        '基线：.runtime/langchain-v2-implementation-baseline/baseline.json及tracked-before.patch。工作区含原有MCP/打包修改，本轮保留这些改动。',
        f'- source_fingerprint：`{manifest["source_fingerprint"]}`',
        f'- api_contract_hash：`{manifest["api_contract_hash"]}`',
        f'- frontend_fingerprint：`{manifest["frontend_fingerprint"]}`',
        '详细文件和迁移hash见[test-results/langchain-v2-evidence.json](../test-results/langchain-v2-evidence.json)。文档没有保存密钥或用户论文内容。','']
    OUT.write_text('\n'.join(text),encoding='utf-8')
    print(json.dumps({'report':str(OUT),'tests':summary,'test_reports':len(runs),'source_fingerprint':manifest['source_fingerprint']},ensure_ascii=False))


if __name__=='__main__':generate()
