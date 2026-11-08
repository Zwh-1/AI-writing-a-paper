# LangChain 十七项优化实施与验收记录

日期：2026-11-08。对应《LangChain十七项优化统一实施方案 V2.0》。代码已接入工作区，未提交、未部署。

**交付结论：十七项均已有代码落点；程序验证、真实服务、人工质量与发布分开登记。不能称55项全部验收通过。** 可选优化默认关闭；可靠性与权限修复持续生效。

## 已实现的行为

- 排名沿召回/重排进入素材包，保留命中片段、Unicode区间、原文版本和实际发送收据。
- 请求由同一prepared构造；阶段容量、实际端点、费用、参数、重试等待和终态接入原账本。发送后未知不自动重放。
- 聊天/写作调查共用6次响应、24次工具上限；可纠正参数错误作为配对观察保存，恢复复用已完成响应。
- 按问题阅读和补读、阅读范围/遗漏、任务相关记忆、required容量阻断和较早历史分页已接入。
- 最终wire计量包含工具、Schema、图像和输出预留；本地tokenizer须校验，观察到低估后禁用。
- 安全边界保存检查点后让出；任务deadline冻结，lease/代次、传输活动和业务进度分别判断。
- 配对实验可登记/执行/盲评/追加修订，冻结来源及非实验配置，共用费用上限；报告缺测保留null。
- 配对写作不自动加入范围外事实、代码观察或图表；规则、任务意图及冻结论文上下文作为两组共同输入。
- 作者最终文本可用author_final_text计算Unicode编辑距离；author_edit_seconds为明确人工填报。实际输入gold召回只据wire阅读收据计算。
- 诊断界面提供策略、时限、追踪、阅读收据、实验顺序/重复次数/预登记门槛及人工评价入口。

## 使用方式

在“接口与设置 → 运行诊断 → 检索、阅读与质量评价”开启新任务策略。总时限也在此配置。已有任务保持冻结策略。
先登记样本和门槛，再执行实验；写作实验要求明确共同预算。source_refs为空表示空来源范围；gold需定位原文unit及Unicode左闭右开区间。登记/读取报告不调用模型。
真实质量通过前保持可选。quality_verified是登记门槛计算结果，不能由一次单元测试或token下降替代真实人工证据。

## 原始验证证据

保留XML按测试身份去重、以最后结果为准：**543通过，0失败，0跳过**。本轮模型传输、gold和人工评价均为合成夹具；没有付费模型调用。

| 原始结果 | 通过 | 失败 | 跳过 |
| --- | ---: | ---: | ---: |
| [​langchain-v2-regression.xml](../test-results/langchain-v2-regression.xml) | 177 | 0 | 0 |
| [​langchain-v2-integration.xml](../test-results/langchain-v2-integration.xml) | 10 | 0 | 0 |
| [​langchain-v2-final-core.xml](../test-results/langchain-v2-final-core.xml) | 43 | 3 | 0 |
| [​langchain-v2-impact.xml](../test-results/langchain-v2-impact.xml) | 283 | 4 | 0 |
| [​langchain-v2-core.xml](../test-results/langchain-v2-core.xml) | 194 | 0 | 0 |
| [​langchain-v2-lifecycle.xml](../test-results/langchain-v2-lifecycle.xml) | 62 | 0 | 0 |
| [​langchain-v2-final-integration.xml](../test-results/langchain-v2-final-integration.xml) | 45 | 0 | 0 |
| [​langchain-v2-final.xml](../test-results/langchain-v2-final.xml) | 103 | 1 | 0 |
| [​langchain-v2-final-fixes.xml](../test-results/langchain-v2-final-fixes.xml) | 2 | 0 | 0 |
| [​langchain-v2-release.xml](../test-results/langchain-v2-release.xml) | 27 | 0 | 0 |
| [​langchain-v2-snapshot-integration.xml](../test-results/langchain-v2-snapshot-integration.xml) | 30 | 0 | 0 |

早期失败结果保留供复核；最终去重统计以较晚的针对性复测覆盖相同测试。不能把每次重跑的通过数累加。
原始命令均显式pwsh.exe且首先验证PowerShell Core >7.6.0；PAPER_DATA_DIR在导入前指定隔离目录。没有迁移用户论文库。

```powershell
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$env:PAPER_DATA_DIR = Join-Path $PWD '.runtime/optimization-test-bootstrap'
& .runtime/python/python.exe -I -X utf8 runner.py test tests/test_langchain_optimization.py tests/test_langchain_optimization_integration.py tests/test_langchain_v2_end_to_end.py --tb=short
& .runtime/python/python.exe -I -X utf8 scripts/export_api_contract.py
& .runtime/python/python.exe -I -X utf8 scripts/langchain_implementation_report.py
```

前端：frontend目录执行npm.cmd run build，包含tsc --noEmit及Vite构建。契约导出须直接执行脚本；runner没有run子命令。

## 41项任务登记

| ID | 交付任务 | 代码/证据 | 状态 |
| --- | --- | --- | --- |
| B00 | 保存工作区差异、hash、运行身份、迁移登记、旧证据有效性 | ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql；test_langchain_optimization / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| B01 | 公共类型、canonical/hash、偏移和错误分类 | ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql；test_langchain_optimization / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| B02 | v2 快照、旧读取器、继承和策略范围 | ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql；test_langchain_optimization / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| B03 | 分配迁移，基础收据/attempt detail/sidecar/实验表 | ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql；test_langchain_optimization / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| B04 | 最小 trace 关联和 blob 生命周期入口 | ai_contracts/、optimization.py、context_receipts.py、025_langchain_optimization.sql；test_langchain_optimization / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| B05 | 样本协议、冻结 gold、优化前观察及阈值登记 | quality_experiments.py；test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| P01 | 能力注册、统一参数解析和不兼容策略（N05） | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| P02 | 统一 prepared body、直连/池化/Agent（N01） | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| P03 | 所有传输接共同发送前检查和既有保守计量 | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| P04 | RetryDecision、共同等待、断路器协调（N02） | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| P05 | 共同流式累加器与终态保存（N03） | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| E01 | 持久化 deadline、next_eligible 与 fenced helper | task_scheduling.py、tasks.py、knowledge_compiler.py、material_summary.py、ai_runtime/trace.py；test_langchain_v2_end_to_end / test_langchain_optimization_integration / test_runtime_diagnostics | 已接入；程序样例通过，适用边界见AC表 |
| P06 | 活动分类与 watchdog 修复（N04） | provider_request.py、provider_capabilities.py、request_execution.py、retry_policy.py、provider_stream.py；test_provider_attempt_budget / test_official_api_policy_transports / test_langchain_v2_end_to_end | 已接入；程序样例通过，适用边界见AC表 |
| L01 | 加载前模型/tokenizer 校验与版本收据（N07） | model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py；test_rag_reranking / test_writing_retrieval / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| L02 | 片段级 Dense 与旧投影、缓存身份（R02） | model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py；test_rag_reranking / test_writing_retrieval / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| L03 | 实际命中片段重排、聚合和整批降级（R02） | model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py；test_rag_reranking / test_writing_retrieval / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| L04 | 各通道排名、去重、覆盖和 RRF（R01） | model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py；test_rag_reranking / test_writing_retrieval / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| L05 | 检索→bundle→Retriever→写作输入联调 | model_install.py、retrieval.py、knowledge_service.py、writing_retrieval.py；test_rag_reranking / test_writing_retrieval / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| O01 | 四类响应模型和注册（R05 契约） | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| O02 | 原响应保存、类型/领域校验、受限结构修复 | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| A01 | 公共阅读收据与按问题取材（R03） | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| A02 | 工具必需集、选择和按需发现（N08） | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| A03 | 共同动作引擎、失败观察、checkpoint（R03/N06） | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| A04 | 助手/MCP/写作入口接入和阅读提示 | ai_contracts/responses.py、reading_context.py、assistant_actions.py、writing_tool_runtime.py、tool_selection.py；test_langchain_v2_end_to_end / test_writing_tool_runtime / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| M01 | 记忆优先级、冲突/替代版本（R06） | project_memory.py、conversation_history.py、ProjectMemory.tsx、ChatNotes.tsx；test_project_memory_context / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| M02 | 任务相关选择及延期原因 | project_memory.py、conversation_history.py、ProjectMemory.tsx、ChatNotes.tsx；test_project_memory_context / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| M03 | 较早消息 API/动作、history guard 和界面 | project_memory.py、conversation_history.py、ProjectMemory.tsx、ChatNotes.tsx；test_project_memory_context / test_langchain_optimization | 已接入；程序样例通过，适用边界见AC表 |
| T01 | tokenizer/协议开销注册和测量对象（R07） | token_measurement.py、source_payload.py、summary_billing.py、request_execution.py；test_langchain_optimization / test_writing_context_packing / test_ai_cache_usage | 已接入；程序样例通过，适用边界见AC表 |
| T02 | prepared body 最终计量与费用联调 | token_measurement.py、source_payload.py、summary_billing.py、request_execution.py；test_langchain_optimization / test_writing_context_packing / test_ai_cache_usage | 已接入；程序样例通过，适用边界见AC表 |
| T03 | 迁移所有容量入口、上报偏差与回退 | token_measurement.py、source_payload.py、summary_billing.py、request_execution.py；test_langchain_optimization / test_writing_context_packing / test_ai_cache_usage | 已接入；程序样例通过，适用边界见AC表 |
| E02 | 长写作/整理/构建工作单元与游标（N09） | task_scheduling.py、tasks.py、knowledge_compiler.py、material_summary.py、ai_runtime/trace.py；test_langchain_v2_end_to_end / test_langchain_optimization_integration / test_runtime_diagnostics | 已接入；程序样例通过，适用边界见AC表 |
| E03 | 就绪过滤、公平选择、资源边界与指标 | task_scheduling.py、tasks.py、knowledge_compiler.py、material_summary.py、ai_runtime/trace.py；test_langchain_v2_end_to_end / test_langchain_optimization_integration / test_runtime_diagnostics | 已接入；程序样例通过，适用边界见AC表 |
| U01 | 完整 trace 查询、范围/用量/错误诊断（R08） | task_scheduling.py、tasks.py、knowledge_compiler.py、material_summary.py、ai_runtime/trace.py；test_langchain_v2_end_to_end / test_langchain_optimization_integration / test_runtime_diagnostics | 已接入；程序样例通过，适用边界见AC表 |
| Q01 | 实验 draft/run、guard、共同预算、幂等（R04） | quality_experiments.py、ai_runtime/api.py、OptimizationControls.tsx；test_langchain_v2_end_to_end / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| Q02 | 指标、盲评、候选 hash、失败/不可比报告 | quality_experiments.py、ai_runtime/api.py、OptimizationControls.tsx；test_langchain_v2_end_to_end / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| D01 | 完整备份/导入/归档/删除/对象可达性 | knowledge_transfer.py、context_maintenance.py、exports.py、sync_bundle.py、API契约及前端；test_knowledge_operations / test_api_migration / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| D02 | API 注册/契约、前端类型/构建与兼容 | knowledge_transfer.py、context_maintenance.py、exports.py、sync_bundle.py、API契约及前端；test_knowledge_operations / test_api_migration / test_langchain_optimization_integration | 已接入；程序样例通过，适用边界见AC表 |
| D03 | 影响面回归、隔离端到端、升级失败样本 | 本记录所有XML及API/前端构建 | 程序回归通过；部分环境/组合待验收 |
| D04 | 真实试点、人工逐项评价、默认策略决策 | 登记/执行/盲评功能可用；真实样本和人工评价缺失 | 待真实执行与人工评价 |
| D05 | 运行身份、worker、前端、最终便携包 | runtime_identity.py、scripts/package.py及包体证据 | 本地构建检查；新机器发布验收待完成 |
| D06 | 十七项交付记录、未通过项和适用边界 | 本记录与langchain-v2-evidence.json | 已如实登记；整体验收未关闭 |

## 55项验收范围

“程序样例通过”指当前自动化证据支持主要行为，不表示已穷尽所有真实端点、文件版面与设备组合。下列部分验证项保留剩余条件，不能自动升级为整项通过。

| AC | 范围 | 本轮证据与剩余条件 |
| --- | --- | --- |
| AC01 | 冻结/兼容 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC02 | 旧结果/缓存 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC03 | 全局守卫 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC04 | N01 | 部分验证：本地协议/路由夹具通过；全部真实端点和图像组合未逐一联网验证。 |
| AC05 | N01/R05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC06 | N01/R07 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC07 | N05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC08 | N05/R05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC09 | N02 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC10 | N02 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC11 | N02/N03 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC12 | N03 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC13 | N03 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC14 | N04 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC15 | N04/N09 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC16 | N09 | 部分验证：让出、重领和公平选择已测；持续负载下的真实排队 P50/P95 尚无运行样本。 |
| AC17 | N07 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC18 | N07 | 部分验证：磁盘变更、校验取消边界有实现；真实大型模型替换及并存加载需设备环境验证。 |
| AC19 | R02 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC20 | R02 | 部分验证：多片段与偏移回归通过；论文真实表格/脚注的语义覆盖未作人工确认。 |
| AC21 | R02 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC22 | R02 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC23 | R01 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC24 | R01 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC25 | R05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC26 | R05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC27 | R05 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC28 | R03 | 部分验证：按问题定位、冻结目录和补读夹具通过；真实长论文重要遗漏需人工评价。 |
| AC29 | R03 | 部分验证：超长/显式区间和完整性区分已实现；OCR/表格具体版面仍沿原解析器，需真实样本验收。 |
| AC30 | R03 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC31 | R03/N06 | 部分验证：聊天、写作与内置工具共用 6/24 及恢复已测；真实 MCP/外部审批组合沿专项验收。 |
| AC32 | N06 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC33 | N06/N01 | 部分验证：空/重复 ID 拒绝、参数错误及恢复已测；大批次到限和真实供应商配对行为仍需端到端样本。 |
| AC34 | N06/MCP | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC35 | N08 | 部分验证：必需工具、目录预算和选择 hash 已测；10/50/100 的真实工具组合负载仍待记录。 |
| AC36 | N08 | 部分验证：发现目录持久化和恢复逻辑已接入；动态撤权跨重启的完整组合仍需扩展样本。 |
| AC37 | R06 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC38 | R06 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC39 | R06 | 部分验证：超过500条的稳定分页、Unicode及版本守卫已测；新机器完整恢复后的界面定位未实测。 |
| AC40 | R06 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC41 | R07 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC42 | R07/N07 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC43 | R07/N01 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC44 | R08 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC45 | R08 | 部分验证：分页、跨项目、撤权及缺失状态有测试；所有并行观测写入故障点未逐一注入。 |
| AC46 | R04 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC47 | R04 | 部分验证：两组共同账本预算、幂等和失败保留已测；真实MCP收费和共享账单结算无本轮证据。 |
| AC48 | R04 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC49 | R04 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC50 | R04 | 部分验证：待真实论文 gold、人工逐项评价、实际模型及费用，不以合成夹具代替。 |
| AC51 | 生命周期 | 部分验证：完整包、归档、备份及blob回归通过；含优化证据的fork导入明确拒绝，支持isolated恢复和原身份导入。 |
| AC52 | 迁移 | 程序样例通过；参考上表对应模块测试及保留XML。 |
| AC53 | API/UI | 部分验证：API v1/v2、导出和前端构建通过；Browser内部模块缺失，交互/视觉验收未完成。 |
| AC54 | 发布 | 部分验证：运行身份及包体校验见构建证据；全新机器的最终包启动/恢复尚未验收。 |
| AC55 | 完整链路 | 部分验证：模拟HTTP完整写作、可恢复工具错误及合成评价分别通过；尚无一次真实模型与人工评价的完整链路。 |

## 迁移、恢复与回退

当前工作区迁移登记CURRENT=23；本方案新增025_langchain_optimization.sql对应逻辑21。后续MCP迁移按已有登记保留，冻结包版本见包体验证JSON。没有修改已应用的旧迁移。隔离测试覆盖从MCP基线20升级、故障回滚、重复升级、外键和未来版本拒绝。
完整本地备份包含全库和objects；完整知识包动态收集新表和blob，归档保留恢复所需业务收据。含优化执行证据时，fork导入明确拒绝，防止重写ID后破坏冻结hash；可使用isolated恢复或原身份导入。旧轻量sync_bundle不支持这些新证据，明确提示改用完整备份/知识包。
关闭策略仅影响新任务。数据库不降级，unknown不清零，已完成候选与费用不重算。退回旧程序必须配套旧完整备份。

## 尚未关闭的验收条件

1. D04/AC50：真实论文gold、实际模型/用量/费用、作者修改与逐项人工评价。本轮没有这些真实数据，也未将夹具作为收益报告。
2. 界面交互/视觉：Browser工具报Cannot find module .../browser/26.1103.31037/scripts/browser-service.mjs；当前可用技能版本为26.1027.30824。构建通过不能替代点击和视觉验收。
3. 全新机器和真实服务：最终便携包重启/恢复，真实MCP外部服务、OCR/表格长资料和持续排队负载仍需目标环境证据。

## 本地启动与包体证据

隔离启动脚本为scripts/langchain_release_smoke.py，使用专用数据目录、新API和实际worker，仅运行两组零预算本地检索，不读取真实论文库或发送模型请求。证据存在时列于下表；包内文档是打包时快照，解包后的最后验证见源码目录本记录与JSON。

| 证据 | 结果 |
| --- | --- |
| [langchain-v2-initial-package-smoke.json](../test-results/langchain-v2-initial-package-smoke.json) | 通过；本地任务 2，模型发送 0；前端/服务身份 本次未检查 |
| [langchain-v2-package-smoke.json](../test-results/langchain-v2-package-smoke.json) | 通过；本地任务 2，模型发送 0；前端/服务身份 一致 |
| [langchain-v2-snapshot-smoke.json](../test-results/langchain-v2-snapshot-smoke.json) | 通过；本地任务 2，模型发送 0；前端/服务身份 一致 |
| [langchain-v2-source-smoke.json](../test-results/langchain-v2-source-smoke.json) | 通过；本地任务 2，模型发送 0；前端/服务身份 一致 |
| [langchain-v2-package.json](../test-results/langchain-v2-package.json) | 包体hash校验 True，字节 204523491 |
| [langchain-v2-snapshot.json](../test-results/langchain-v2-snapshot.json) | 冻结源码 9e53765615a95c5746690a0cdcfece90ee4afc7aa58e9d159f99c5392fb0a045 |

交付包基于冻结快照构建。冻结期间工作区另有MCP修改，因此当前工作区身份与包体身份分别记录；包体前端、API及worker的一致性以最终解包smoke证据为准。较早的smoke保留为历史记录。
包内文档为打包时快照；最后一次解包验证及包体SHA-256见本目录实施记录和test-results/langchain-v2-package.json。

## 工作区身份

基线：.runtime/langchain-v2-implementation-baseline/baseline.json及tracked-before.patch。工作区含原有MCP/打包修改，本轮保留这些改动。
- source_fingerprint：`0d02109fd5373c9695a7d78265c5c2d2f46a901988251bcfdc7c3e582c24d9c3`
- api_contract_hash：`a6bf85f9ffa61d2123ba77be7a518f86678ec0fb4bb299465219ecbcdd57d148`
- frontend_fingerprint：`46de405cee4bc8d6ef8c381e9563f2b03c0896cb16160d476e258658fa7c3281`
详细文件和迁移hash见[test-results/langchain-v2-evidence.json](../test-results/langchain-v2-evidence.json)。文档没有保存密钥或用户论文内容。
