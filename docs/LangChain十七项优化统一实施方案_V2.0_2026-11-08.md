# 砚台·论文工作台：LangChain 十七项优化统一实施方案 V2.0

日期：2026-11-08，Asia/Shanghai。适用范围：当前 `paper-workbench` 源码、现有论文项目与便携版交付。

本文整合[八项优化详细实现方案 V1.0](D:/桌面/论文/paper-workbench/docs/LangChain八项优化详细实现方案_V1.0_2026-11-08.md)与[八项方案外专项审查](D:/桌面/论文/paper-workbench/docs/LangChain课件二次深读与八项方案外专项审查_2026-11-08.md)，作为后续开发的统一设计基准。保留 R01—R08、N01—N09 编号，合并公共契约、执行链、存储、兼容、任务与验收；不再分别按两份旧文档的批次执行。

**当前状态：十七项均已有工作区代码落点，程序检查和剩余条件见[实施与验收记录](LangChain十七项优化实施与验收记录_2026-11-08.md)。真实论文质量、部分环境组合和最终发布验收仍未关闭，不能称为全部验收通过。** 以下保留原设计与开发门槛；其中“待实施”“文档整合时未执行”为设计建立时的历史状态，以实施记录中的实际代码、原始结果和未通过条件为准。N01—N07的旧问题复现不作为修复证据；本轮未调用付费模型或迁移用户数据库。

## 1. 范围、基线与执行原则

### 1.1 十七项范围与交付行为

| 编号 | 统一范围 | 完成后的可观察行为 | 主要实施章节 |
| --- | --- | --- | --- |
| R01 | 写作检索排名衔接 | 相关性不会被预览关键词排序覆盖，入选理由可回查 | §6 |
| R02 | 实际命中片段重排 | 召回、重排、读取之间保留片段身份和原文位置 | §6 |
| R03 | 长资料阅读与补读 | 显示具体已读/未读范围，按问题补读 | §7 |
| R04 | 真实论文质量评价 | 相同冻结输入下比较引用、遗漏、作者修改、费用和时间 | §11 |
| R05 | 阶段响应类型化 | 结构、来源和修改范围分别校验，失败有明确状态 | §7 |
| R06 | 任务记忆与较早历史 | 优先选相关决定，可定位读取超过当前装载窗口的消息 | §8 |
| R07 | 最终请求容量计量 | 实际发送内容、工具、Schema 和输出预留均被核对 | §9 |
| R08 | 本地关联追踪 | 从任务回查检索、读取、请求、候选和人工评价 | §10 |
| N01 | 自动端点池与原生传输 | 池化不改变工具/消息语义，不扩大阶段限制 | §5.1 |
| N02 | 共同重试决策与等待 | 退避在实际发送前生效，尝试次数不因嵌套重置 | §5.3 |
| N03 | 流式终态保存 | incomplete 等已收到的终态、用量和响应证据被保留 | §5.4 |
| N04 | 活动监测与卡顿判定 | 健康长流不被误杀，真正无进展仍能受控恢复 | §5.5 |
| N05 | 请求参数与能力契约 | 参数在普通、Agent、流式、端点池中含义一致 | §5.2 |
| N06 | 工具失败观察与纠错 | 已知可纠正错误进入下一轮，恢复不反复执行原错误 | §7.4 |
| N07 | 本地模型资产校验 | 模型文件变更不能继续沿用旧的已验证身份 | §6.1 |
| N08 | 工具目录按需选择 | 必需工具保留，不相关的大目录不占满主请求 | §7.3 |
| N09 | 工作单元调度与总时限 | 长任务可在检查点让出，短任务获得执行机会，总时限可核对 | §5.6 |

### 1.2 已有基础与事实边界

审查基点为 Git HEAD `e4be59d`，工作区包含未提交的 MCP、API 等改动。实施前保存当前差异和涉及文件 SHA-256，不能只用提交号代表实际源码。当前源码迁移登记 `CURRENT=20`，文件登记至 `024_mcp_integration.sql`；SQL 文件名前缀与 `user_version` 不是同一个编号。未查询运行中用户数据库，不推定其版本。

继续复用：LangGraph 编排、混合检索与本地重排、来源版本/权限守卫、原文阅读、作者记忆、候选人工采用、任务 lease/代次隔离、请求账本、尝试预算、费用预留、检查点、MCP 目录/执行/审批、Docker 隔离和受控并行。

本设计不把已有模块重复列为缺失。尤其不能据旧报告声称没有 MCP、没有原生工具消息配对、没有幂等、没有超时清理或没有未知请求防重放。

### 1.3 必须共同遵守的约束

1. 来源事实以现有原文、知识单元、证据和版本库为准；追踪、阅读收据和模型摘要不能成为第二份可编辑事实库。
2. `preview`、检索命中、已读取、语义支持、人工确认分别表示不同状态；不能自动互相升级。
3. 发送前和结果接入当前会话/正文前均重新检查项目归属、版本、外发权限、lease 与取消；旧 trace 和缓存不绕过当前权限。
4. 已发送但结果未知的调用不自动重放、换模型或重计划。部分正文和明确 incomplete 不自动采用为完整正文。
5. 所有模型调用、结构修复、工具纠错、端点切换共用既有对应范围的次数和费用；MCP 费用按现有账本纳入。不得新增一套独立计费权威。
6. 阶段限制只能保持或收紧；最终容量按实际端点和实际 wire body 检查。强制规则、required 记忆不能为腾容量被静默丢弃。
7. 观测信息可降级为 incomplete；恢复依赖的业务收据必须可靠保存。追踪写入失败不能把已执行请求变成“未发送”。
8. 新行为由服务端冻结策略决定；客户端只能选择允许的配置，不能提交伪造来源、能力、记忆、技能或执行快照。
9. 不在模型发送时隐式下载模型/tokenizer；资源准备和校验是独立操作。
10. 正文仍经现有候选与人工采用流程。工具纠错不会授予外部写入或正文修改权限。

## 2. 统一架构与执行顺序

### 2.1 从任务到候选的共同链路

```mermaid
flowchart TD
    A[服务端冻结输入与策略] --> B[N09 领取有界工作单元]
    B --> C[R06 相关记忆与历史]
    B --> D[N07 已校验本地模型]
    D --> E[R02 片段召回与重排]
    E --> F[R01 跨通道保留排名]
    F --> G[R03 原文阅读与补读]
    C --> G
    G --> H[N08 工具选择与 R05 响应契约]
    H --> I[N01 实际端点与 N05 参数解析]
    I --> J[R07 最终请求计量及既有费用预检]
    J --> K[N02 有界发送与重试决策]
    K --> L[N03 响应累加与终态保存]
    L --> M[R05 类型与领域校验]
    M --> N[N06 工具结果与受限纠错]
    N --> G
    M --> O[已有候选保存与人工采用]
    O --> P[R04 配对与人工评价]
    L --> Q[N04 活动监测]
    A -.关联.-> T[R08 本地追踪]
    G -.关联.-> T
    K -.关联.-> T
    O -.关联.-> T
    P -.关联.-> T
```

模型不一定每轮都调用工具；图中 N06 返回 G 仅表示允许的补读/纠错回路，不表示无限循环。

### 2.2 单次实际发送的固定顺序

1. 检查任务代次、取消、任务/工作单元 deadline，以及是否存在未解决的未知请求；未知请求按既有账本阻断。
2. 从冻结输入装配语义请求：消息、实际阅读内容、记忆、技能、工具目录、阶段响应 Schema、必要预留。
3. 确定候选实际端点，解析凭据范围和能力记录；合成端点限制与阶段限制。未发送的候选端点准备不等于一次实际 HTTP 尝试。
4. 构造唯一的 `PreparedAttemptV1`，生成实际协议请求和 wire hash；普通、图像、Agent、流式共用同一语义入口。
5. 执行最终 token/物理字节检查、来源/规则/技能/历史版本检查及实际端点计价预检。预检失败不标为已发送。
6. 由现有 attempt 入口取得共同次数额度；在既有账本内按实际端点更新本次预留，再标记 send_started。具体改造保留现有 attempt 装饰器的嵌套去重，禁止内外各扣一次。
7. 通过现有 HTTP 客户端发送。before_http 核对实际序列化 body 的 hash、端点身份与 prepared 结果一致；如发生变化，重新预检或拒绝，不能使用旧计量放行新 body。
8. 收到的元数据、delta、终态和 usage 先进入可靠保存路径，再做解析、类型校验、领域核验与候选保存。
9. 明确拒绝或确认连接前失败才考虑下一尝试。执行 N02 决策与等待；换端点后返回第 3 步，不能只替换 URL 后复用旧能力、计量和费用。
10. 无需重试时提交检查点；工作单元完成或需要等待时按 N09 保留游标并让出。

原始响应保存失败时，不得把调用改写成免费失败。账本保留已发送/待核证据，恢复时先核对远端结果。

### 2.3 模块归属

| 职责 | 现有实现落点 | 本次统一调整 |
| --- | --- | --- |
| 路由与传输 | [model_routing.py](D:/桌面/论文/paper-workbench/backend/app/model_routing.py)、[provider.py](D:/桌面/论文/paper-workbench/backend/app/provider.py)、[provider_stream.py](D:/桌面/论文/paper-workbench/backend/app/provider_stream.py)、[provider_adapter.py](D:/桌面/论文/paper-workbench/backend/app/writing_agent/provider_adapter.py) | 端点选择与业务请求构造分开，共用 prepared body 和结果 envelope |
| 请求执行与费用 | [request_execution.py](D:/桌面/论文/paper-workbench/backend/app/request_execution.py)、[tasks.py](D:/桌面/论文/paper-workbench/backend/app/tasks.py)、[budget_usage.py](D:/桌面/论文/paper-workbench/backend/app/budget_usage.py) | 共同重试等待、最终预检、终态和实际 attempt 关联 |
| 工具与补读 | [writing_tool_runtime.py](D:/桌面/论文/paper-workbench/backend/app/writing_tool_runtime.py)、[tools.py](D:/桌面/论文/paper-workbench/backend/app/writing_agent/tools.py)、[MCP bridge](D:/桌面/论文/paper-workbench/backend/app/mcp_integration/bridge.py) | 一个动作引擎；目录选择、错误观察、读取和 MCP 共用额度 |
| 检索与阅读 | [retrieval.py](D:/桌面/论文/paper-workbench/backend/app/retrieval.py)、[writing_retrieval.py](D:/桌面/论文/paper-workbench/backend/app/writing_retrieval.py)、[document_reading.py](D:/桌面/论文/paper-workbench/backend/app/document_reading.py) | 片段身份、排名衔接和具体阅读范围 |
| 调度与恢复 | tasks、[task_transitions.py](D:/桌面/论文/paper-workbench/backend/app/task_transitions.py)、[worker_supervisor.py](D:/桌面/论文/paper-workbench/backend/app/worker_supervisor.py) | 活动分类、deadline、检查点让出；保持代次隔离 |
| 记忆、评价、追踪 | [project_memory.py](D:/桌面/论文/paper-workbench/backend/app/project_memory.py)、[context_experiments.py](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/context_experiments.py)、[telemetry.py](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/telemetry.py) | 复用原事实记录，增加选择、评价及关联视图 |

拟新增 Python 文件集中为 `ai_contracts/{request,retrieval,reading,responses,outcomes}.py`、`provider_request.py`、`provider_capabilities.py`、`retry_policy.py`、`token_measurement.py`、`reading_context.py`、`assistant_actions.py`、`tool_selection.py`、`task_scheduling.py`、`quality_experiments.py`、`ai_runtime/trace.py`。这些是内部模块，不新建独立进程或另一套数据库。

## 3. 版本、冻结与兼容

### 3.1 服务端快照

在 [ai_runtime/policy.py](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/policy.py) 注册 `ai.runtime.v2`，使用统一的 `paper.optimization.v2`。首期建议默认值如下；业务预检仍可采用更严格限制。

```json
{
  "version": "paper.optimization.v2",
  "transport": {"contract": "provider.request.v1", "parameters": "generation.options.v1"},
  "retry": {"policy": "shared.retry.v1", "max_attempts_primary": 5, "max_attempts_backup": 5},
  "stream": {"contract": "stream.outcome.v1"},
  "retrieval": {"strategy": "channel_order_v2", "candidate_per_channel": 30, "rrf_k": 60},
  "rerank": {"strategy": "matched_chunks_v1", "max_chunks_per_unit": 3},
  "reading": {"strategy": "question_scoped_v1", "max_rounds": 6, "max_tool_calls": 24},
  "tools": {"selection": "task_catalog_v1", "repair_feedback_limit": 1},
  "output": {"registry": "stage.responses.v1"},
  "memory": {"strategy": "task_relevant_v1", "history_page_limit": 50},
  "tokens": {"policy": "wire.measure.v1", "unknown_model": "legacy_bytes"},
  "assets": {"verification": "disk.assets.v1"},
  "execution": {"scheduler": "checkpoint_fair_v1", "deadline_policy": "task.deadline.v1"},
  "trace": {"schema": "local.task.trace.v1"}
}
```

服务端验证字段集合、类型、有限数值、范围；bool 不作为整数。5 是现有路线次数上限的默认封顶，实际配置更低时沿用更低值；备用路线沿现有独立 allowance，不能额外再增加第三份额度。6/24 是动作引擎共同上限，不是每个模块各获得一次上限。

完整快照另含：来源目录和版本、记忆目录和版本、技能、MCP catalog/binding、允许工具集合、任务级绝对 deadline、阶段限制、预算范围和允许响应策略。能力及 tokenizer 实际身份在候选端点解析时绑定并留档，后续变化必须显式处理，不能静默套用新检测结论。

channel_order 首版从现有通道次序冻结，不在此硬编码改变业务优先级。工具字节预算、单元时限、任务时限按入口 policy 解析为具体数值或显式 null，并写入任务，禁止恢复时重新读取可变默认值。

### 3.2 旧任务和修复的边界

| 对象 | 处理规则 |
| --- | --- |
| 旧检索/记忆/阅读算法 | 缺少 v2 快照时沿旧策略，不补写新默认值；展示标记 legacy |
| 旧已完成请求/候选 | 保留原 hash、Schema、参数、模型和证据；不因代码升级重复生成 |
| 旧 sent/outcome_unknown | 继续阻断自动重发，升级不能清除此状态 |
| 旧待发送检查点 | 不以新工具目录/Schema 重解释旧 frame；如无法保留其语义，明确阻断该阶段，保留结果并建立显式的新任务 |
| 活动监测、终态证据和权限保护修复 | 可对可观察的新事件增加可靠性保护，不伪造旧 usage/终态，不把故障行为作为必须保留的兼容语义 |
| 关闭优化 | 只影响后续新任务的可选策略，不恢复已确认的传输错误，不修改旧候选和费用 |
| 图节点/边或检查点结构变化 | 增加相应图/checkpoint 版本；只加展示字段不无故更换图身份 |

新旧协议均保留读取器，数据库只前向迁移。策略停止使用不等于删除旧恢复实现；所需旧实现或资产不可用时明确报告，不能偷偷使用新算法继续。

## 4. 公共数据契约与身份

### 4.1 请求、能力与结果

| 契约 | 必需字段 | 校验与保存 |
| --- | --- | --- |
| `RequestIntentV1` | project/task/stage、request_kind=text/vision/agent、语义输入 hash、冻结策略、阶段限制、工具选择/响应 Schema 引用 | 映射已有 request_intents；不能用此语义 hash 替代实际 wire hash |
| `GenerationOptionsV1` | requested/effective/unsupported 参数、每项来源、限制解析结果 | 模型和协议能力驱动；不静默丢弃显式参数 |
| `PreparedAttemptV1` | 实际端点/协议/模型、credential_hash、wire body/blob/hash、capability_ref、measurement_ref、stage_limits、request_kind | 不含明文密钥；发送前校验实际 body 一致，换端点重建 |
| `ProviderCapabilityV1` | endpoint/model/protocol/credential_scope、能力名、supported/unsupported/unknown、证据及时间、fingerprint | “模型列表中存在”不等于支持工具、Schema 或某个推理参数 |
| `RetryDecisionV1` | 错误阶段、已知执行状态、同端点/轮换/停止、not_before、剩余额度、原因 | 明确失败与 unknown 分离，等待只有共同执行层执行 |
| `StreamOutcomeV1` | terminal_status、最后事件、remote_id、partial_text_ref、raw_usage、response_evidence、result_known、replay_allowed | known incomplete 不可自动重放；缺 usage 保留 null |
| `ToolOutcomeV1` | call_id、name、argument_hash、outcome、result/error_ref、side_effect_state、observed_evidence_ids | outcome=ok/recoverable_error/blocked/outcome_unknown/awaiting_user；只读纠错也受总额度 |
| `TaskExecutionPolicyV1` | task_class、task_deadline_at、work_unit_seconds、attempt_deadline、idle_policy、next_eligible_at | 服务端冻结；lease、传输活动和语义进度分别存储 |

### 4.2 检索、阅读、记忆与计量

| 契约 | 必需字段 | 语义边界 |
| --- | --- | --- |
| `SearchHitV2 / RankingTraceV1` | source_ref、channel、channel_rank、upstream ranks、matched_chunks、selected_by、strategy_version | 原始分数不跨模型直接相加；preview 不参与末端再排序 |
| `MatchedChunkV1` | unit/chunk ID、start_cp/end_cp、文本 hash、parse_id、原文件 hash、通道、排名/分数 | 偏移为单元内 Unicode code point，左闭右开；OCR/表格/原生流分开 |
| `ReadingReceiptV1` | receipt/question ID、source_ref/parse/unit_hash、requested_scope、provided_passages、omitted、完整性、语义状态、origin | 实际提供范围与整文覆盖分开，未建完整目录时整文覆盖为 unknown |
| `MemorySelectionV1` | 冻结目录、selected/deferred IDs 及版本、理由、priority、冲突组、容量 | 记忆不因入选而变成研究事实；冲突组不可拆分 |
| `WireMeasurementV1` | method、tokenizer identity、wire_hash、text_estimate、协议/工具/图像预留、margin、output reserve、input_budget_value、exact、fallback_reason | 估计与接口用量分列，未知模型保守回退 |
| `ModelAssetReceiptV1` | manifest hash、实际文件 hash/大小/mtime、验证时间/版本、安装版本、loaded instance identity | manifest_present/artifacts_present/verified_on_disk/loaded 分开 |
| `ReceiptEnvelopeV1` | id、schema_version、project/task/stage、epoch、input_hash、result_blob/hash、created_at | 用于检索/阅读/计量/目录等索引，正文仍在不可变对象存储 |

阅读收据 `provided_passages` 每项包含 passage ID、单元 ID、偏移、文本 hash 与受控 blob 引用。`omitted` 必须指出单元/范围和 budget/excluded/stale/unavailable 等原因；完整性字段采用 true/false/null，null 的含义是未知，不能用 false 混淆未建立目录。

`semantic_context_status` 为 unassessed/needs_more_context/reviewed_for_question，`semantic_support` 初始未核验；读取完成不能自动设为支持。`reading_origin` 关联用户选材、检索命中、补读及实际工具调用。

### 4.3 哈希与缓存规则

统一 canonical JSON：稳定对象键序，保留有语义的数组顺序，拒绝 NaN/Infinity；原文和引句不为哈希擅自归一化。schema_version、策略、模型/资产、tokenizer、原文版本、工具完整定义、有效参数和消息顺序进入相关身份；时间戳、耗时和展示名称不进入语义输入 hash。

区分 semantic_input_hash、frame_hash、wire_hash、candidate_hash。新 wire 构造契约进入缓存键；旧缓存按原契约读取，不能把同一用户问题当作同一实际请求。工具选择必须包含完整 schema/catalog hash，不能只保存工具名。

数值缓存允许按模型与文本 hash 复用；业务命中、原文和工具结果返回前仍检查当前权限/版本。片段定位缓存不保存可绕过权限读取的原文副本。读取和返回期间的版本变化按冲突处理，不按新文本解释旧偏移。

## 5. 模型调用、流式执行和调度

### 5.1 N01：统一直连、池化和 Agent 传输

**依据与触发：** [provider.generate](D:/桌面/论文/paper-workbench/backend/app/provider.py:324) 可转入 Agent 专用传输，[_pool_generate_once](D:/桌面/论文/paper-workbench/backend/app/provider.py:356) 自动池路径却按端点重建普通文本 body。未固定 provider_endpoint_id 且启用自动池时，frame 可成为普通 user JSON，顶层 tools 丢失。离线同一请求直连上限为 512、池化变为端点 8192。手动、固定端点、GPT 路线不一定触发。

**实现：** 在 provider_request.py 建立 `prepare(intent, endpoint, capability)` 与 `read_result(...)`。端点池只选端点、凭据、健康状态及策略；普通文本、图像、Agent messages/items/tools 由同一分发器构造。Agent 的 Chat ToolMessage 和 Responses function_call_output/output items 原样遵守当前协议，不转成普通描述字符串。

配置合成采用字段规则：地址/模型/协议/凭据来自实际端点；输出、上下文和 timeout 取兼容的更严格限制；request_kind 来自业务意图；推理和响应策略通过 N05 能力解析。协议不兼容时在发送前拒绝或采用已允许的兼容策略，不能盲复制参数。

在实际端点 request_scope 内调用共同传输，继续经过 single_model_attempt、before_http、来源/费用检查和取消。结果统一为正文/工具调用/envelope/usage/evidence/实际身份，不因 pool 改变形状。保留现有 provider_snapshot、actual_provider_config 和 credential_hash 归因。

**完成条件：** Chat/Responses × 普通/Agent/图像 × 手动/自动池/固定端点/GPT 的可用组合均有明确通过或发送前拒绝；顶层工具、消息顺序、call_id、输出上限和结果 envelope 一致。实际预检仍可因费用不足阻断，不能把恢复阶段限制误称为取消预算保护。

### 5.2 N05：统一请求参数与 R05 能力注册

**依据：** [profiles.py](D:/桌面/论文/paper-workbench/backend/app/writing_agent/profiles.py:25) 接受 medium，[apply_request_options](D:/桌面/论文/paper-workbench/backend/app/provider.py:200) 忽略 medium；普通 Responses 没有 reasoning，而 Agent Responses 会发送。确认的是内部契约差异，不是保证每个模型支持某个枚举。

**实现：** 参数与响应方式共用 provider_capabilities.py，避免 R05 与 N05 各建注册表。支持状态绑定实际端点、模型、协议、凭据范围和证据版本。用 GenerationOptions 统一解析已经开放的输出上限、上下文限制、超时、thinking、reasoning、streaming、json/schema/tool 模式。

请求明确给出的参数不支持时返回 `MODEL_OPTION_UNSUPPORTED`，或按事先冻结的降级策略记录 requested/effective 差异；不默默忽略。thinking 与 reasoning 的关联按实际能力表处理，不再各文件硬编码不同枚举。temperature/top_p/seed 首版不强制增加；若以后开放，必须进入相同能力、hash 与实验冻结流程。

**完成条件：** 参数矩阵中每个组合要么实际 wire 与 effective 一致，要么发送前明确拒绝。模型切换不能继承未验证能力；GET 配置和能力查询不自动发模型探测请求。

### 5.3 N02：一个决策器、一个等待执行者

**依据：** [非流式池](D:/桌面/论文/paper-workbench/backend/app/provider.py:469) 依赖可选 on_retry，任务入口未传；[流式池](D:/桌面/论文/paper-workbench/backend/app/provider_stream.py:113) 内部无等待。外层 task 等待可能来不及生效，池内先耗尽共同次数。现有 retry_delay 没有实现注释中的 jitter，Retry-After 还被截短。

**实现：** retry_policy.py 只返回 RetryDecision，共同 request_execution 层执行等待；on_retry 只通知进度。去除池内与 task 外层互相叠加的等待责任，保持现有路线 allowance 和未知防重放。

| 错误/证据 | 决策 |
| --- | --- |
| 确认连接前失败 | 在剩余额度/时限内重试或轮换；每次发送重新预检 |
| 明确 429 | 解析数字或 HTTP 日期 Retry-After；不得早于该时间重发 |
| 明确认证/模型/配置拒绝 | 不反复打同一配置，仅按已授权兼容或备用路线处理 |
| 带部分结果或明确 incomplete | 保存结果，不进入普通自动重试 |
| 发送后断流、未知执行 | outcome_unknown，保留预留，停止自动重放 |
| lease/取消/权限/期限失效 | 停止，不解释成端点故障来换路由 |

未给最早重发时间时，首期使用端点已有 base/cap 指数退避加 full jitter，随机源可注入；有服务商 Retry-After 时该时间是下界，不能被 cap 截短。等待超过剩余期限则到期处理；等待较长则保存 next_eligible_at 并让出。短等待每不超过 0.5 秒检查取消/停止。

每次重试重查断路器；已打开的端点停止当前内循环。更换端点仍继承共同 allowance、意图和预算范围，不因进入新包装器补充次数。调用上限、重试额度、Agent 轮数是不同计数，不互相替代。

**完成条件：** 虚拟时钟检查实际发送时间、HTTP 日期、长等待、jitter、取消、断路器、端点轮换及额度耗尽；输出后断流发送次数仍为 1。不能用“计算过 delay”代替“发送确实等待”。

### 5.4 N03：共同流式累加器和终态保存

**依据：** 非流式 [read_generation](D:/桌面/论文/paper-workbench/backend/app/provider.py:483) 为 incomplete 保留 response_result；两套流式解析直接 unknown，遗漏嵌套 response 中已收到的 usage/ID。当前 delta 已持久化，不能称为全部正文丢失。

**实现：** provider_stream 收敛到一个解析/累加器，记录 received event、remote_id、增量正文、raw_usage、终态、错误和响应证据。累计输出长度使用增量计数，避免每片段重新累加所有历史长度。终态先保存完整事件和可验证字段，再分类：

| 观察 | 业务/账本处理 |
| --- | --- |
| completed + 正文 | 形成响应，继续 R05；usage 缺失仍保留未知 |
| incomplete + partial | 构造带实际 partial/usage/evidence 的 response_result；映射 completed_invalid |
| failed/error | 保存收到的终态字段；根据执行证据分类，不一律认定免费拒绝 |
| 只有 delta、无终态断流 | 保存片段，outcome_unknown，不自动重发 |
| 非 SSE 回退 | 通过相同结果归一层保存，不假造流式完成事件 |

同步调整 tasks 异常分支：不能仅因存在 stream_chunks 就覆盖已收到的明确终态。明确 partial 与未知执行都不可自动采用/重放，但是否已有可验证 usage 必须保留。账单结算仍遵循原价格与费用证据，收到 usage 不等于服务商金额已确认。

**完成条件：** completed/incomplete/failed/error、缺 usage、重复事件、无正文 reasoning、无终态、非法 JSON、非 SSE 回退均被覆盖；同一终态在流式/非流式保存一致字段，缺失用量不填 0。

### 5.5 N04：活动、空闲超时与 lease 分开

**依据：** [watchdog](D:/桌面/论文/paper-workbench/backend/app/tasks.py:1750) 只看 phase/progress/新请求；delta 回调写 stream_chunks 不改变 marker。持续流仍可能超过默认 900 秒阈值。HTTPX 读超时不是整个流的总时长。

**实现：** 分别维护 lease heartbeat、last_transport_activity_at、last_semantic_progress_at。合法 SSE 数据/心跳可更新传输活动，不能伪装为语义完成；输出、工具进展与检查点更新语义进度。活动信息按时间节流持久化，建议最多每秒一次，终态立即保存，避免逐 token 更新任务主表。

watchdog 按状态检查：请求中使用 transport idle 和 attempt_deadline；等待重试读取 next_eligible_at；工具进程使用工具时限；其他阶段看业务进度。传输仍活跃不能无限延长 task_deadline。

先标记局部超时并请求受控停止；执行线程无法停止才由 supervisor 重启。发送后终止本地读取仍可能远端执行，保持 unknown 语义。多任务存在时，监测必须绑定实际 task/epoch/attempt，不能把某个任务的流活动用于续命另一任务。

**完成条件：** 持续长流不被误杀，静默连接会超时，持续心跳超过总时限仍停止，正常退避不会触发卡顿重启，真正卡死仍可恢复。

### 5.6 N09：检查点工作单元与任务时限

**边界：** [run_one/run_forever](D:/桌面/论文/paper-workbench/backend/app/tasks.py:1629) 后台按创建时间串行等待 dispatch；同步 API 另有执行入口。已有受控并行、恢复和 heartbeat，但未形成跨模型/工具/等待的共同任务 deadline 与公平让出契约。

**首期设计：** 保留单后台 worker，先按已有章节、批次、工具动作检查点拆成有界工作单元。新增 task_scheduling.py，在单元完成后返回 `WorkUnitResult=continue|yield|wait|done|blocked`；不能在远端请求中途为“抢占”自动重发。

服务端将任务分为 interactive/background。就绪选择先过滤 next_eligible_at；两类都非空时采用“最多连续 3 个交互单元，再给 1 个后台单元”，后台等待超过冻结阈值时优先服务最老项，同类按创建时间和稳定 ID。首期工作单元目标 30 秒，在安全检查点检查；单个不可中断模型调用可超过该目标，因此这是单元边界公平性，不承诺正在发送的长请求可立即被抢占。

仅改 SQL 优先级而仍让整篇 dispatch 一次执行到底不构成 N09 完成。先覆盖整篇写作、资料整理、知识构建等长入口，未迁移入口登记 legacy 排队影响。

| 时限 | 首期解析与保存 |
| --- | --- |
| task_deadline_at | 由明确任务时限生成绝对 UTC；未配置为 null，表示没有总时限，不能宣称已受总期限保护 |
| attempt_deadline | 任务剩余时限与实际端点/阶段时限取更严格值；不能把 HTTPX 空闲 timeout 当总期限 |
| work_unit_seconds | 初始建议 30，安全边界让出；时间到达后阻止启动下一动作 |
| transport_idle | 按入口/实际协议 policy 冻结，默认保留现有保守限制并解决 N04 误判 |

同一任务每次重新领取继续增加现有执行代次；任务累计 deadline、轮数、工具计数和预算不重置。yield/wait 在持久化游标后以现有任务队列状态加 sidecar 信息表达，不先扩张所有业务状态枚举。领取与让出采用 task_transitions 代次检查；出现旧执行者晚到结果只留证据，不能覆盖后继者。

需要更强交互保障时，再评估额外执行通道；前提是项目/章节/会话/外部写入资源锁、总预留与数据库事务隔离均验证通过。不能只加线程数。DB 写事务和 provider attempt scope 内现有顺序退化规则继续适用。

**完成条件：** 长任务在安全单元间可恢复让出，短任务排队 P50/P95 可测，后台不饥饿；deadline 跨重启不重置；超时后的未知请求及已完成候选不重复生成。

## 6. 本地模型、命中片段与排名

### 6.1 N07：本地模型资产的实际校验

**依据：** [model_install.py](D:/桌面/论文/paper-workbench/backend/app/model_install.py:13) 下载已做 Git/LFS 哈希校验，但 status 的 ready 只检查清单/文件存在，fingerprint 来自清单。临时文件变化后 ready 和 fingerprint 不变；现有模型缓存信任该身份。

**实现：** 首次加载前完整检查实际大小和 SHA-256，建立 ModelAssetReceipt。状态页展示最近验证收据，文件大小/mtime/安装版本变化使收据失效；手动重新校验必须完整读取，即使元数据未变。校验失败不自动删除用户资源或下载。

安装采用新目录准备、完整验证、原子切换，禁止原地覆盖加载中的文件。分开磁盘 active version 和进程 loaded instance；向量命名空间、query/rerank 数值缓存绑定经过验证的资产身份。备份恢复后首次加载重新校验。tokenizer 复用同一资产校验机制，见 R07。

**完成条件：** 文件被改但存在、缺文件、清单损坏、校验取消、校验/替换竞争、新旧实例并存和恢复均有用例；实际内容不匹配时不能返回同一个 verified 身份。首期使用临时小文件验证。

### 6.2 R02：片段级 Dense、重排与父单元读取

在 retrieval 新增 `unit_dense_hits()`，保留 unit_dense_scores 的旧二元组/缓存状态投影。矩阵行绑定 unit_id、chunk_id、text_hash、start_cp/end_cp，版本增加 `unit.chunk.hits.v1`；数值缓存不保存绕权原文。

1. Dense 返回每个单元前 3 个最佳片段，按分数、位置、片段 ID 稳定排序；每个命中带 MatchedChunkV1。
2. BM25 无片段身份时可构造可验证词项窗口，标记 lexical_window；不得覆盖已有 Dense 定位。
3. 按融合顺序选取受限候选池，每单元最多 3 个片段，记录池外未入围项；本地重排预算进入冻结策略。
4. 用实际命中片段打分，单元采用 max(chunk_score)，同分按融合排名和稳定来源键。不同模型原始分数不混算。
5. 零字面命中不能自动取第一段；无有效定位且全文不能容纳时标记 not_reranked_no_valid_excerpt。
6. 本批有候选不能取得可比较重排分数时，首期整批保留融合顺序，保留已算分数作观察；不将 RRF 和 Cross-Encoder 数值混排。
7. ranking_locator 保留实际参与打分及胜出片段，父单元读取仍经 knowledge_units.read，并按问题补邻段、条件、表头、脚注。

首版保留当前 240 字/180 字步长索引，不强制重建全库。句段边界、标题路径、表格窗口属于后续新索引版本，必须新旧并存后切换。来源版本改变即停止按旧偏移读取；模型不可用或非有限分数按上述融合降级。

### 6.3 R01：写作汇总保持上游排名

修改 writing_retrieval、[knowledge_service.py](D:/桌面/论文/paper-workbench/backend/app/knowledge_service.py)、[retrievers.py](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/retrievers.py)，增加 ranking metadata，原有 items 字段兼容。

1. 每通道独立有序：文献保留 knowledge_service.search 最终顺序，指导资料保留其搜索顺序，项目证据/产物按现有完整搜索文本排序。编号后不按 240 字预览重新排序。
2. 候选池默认每通道最多 30，最终 limit=1—30，受现有接口上限；显式 source_refs 仍是范围过滤，不变成置顶或额外授权。
3. 去重键为来源类型/ID/版本及必要 rule ID；同对象多通道保留各排名，文本相似不能代替来源相同。
4. 数量允许时每个非空通道先取 1 条；不足时按冻结 channel_order。剩余槽位使用 `sum(1/(60+channel_rank))`，同分按通道次序和稳定来源键。
5. 读取前撤权项移除并从同一冻结候选池补位；不扩到任务原本未允许的来源。
6. prepare/read、原生工具、WorkspaceRetriever、素材 bundle 共用该结果，保留 ranking_trace_ref 和实际入选键。

已发布强制规则继续由完整规则包加载，不能以“检索没选中”跳过；按模型分数选材不改变规则优先级。缺排名可明确降级并记录 RANKING_METADATA_INCOMPLETE，来源冲突不可当作普通缺字段放行。

**R01/R02 联合完成条件：** 同义表达、尾部命中、预览关键词堆砌、多通道重复、零字面重合、多片段/表格/脚注、emoji 偏移、缓存冷热、资产替换、撤权补位和旧接口恢复均可回查“召回→重排→入选→实际读取→写作输入”；最终评价用写作输入 gold 留存，不只看搜索页。

## 7. 阶段响应、工具目录和长资料动作引擎

### 7.1 R05：先定义响应，再实现动作编排

首批在 ai_contracts/responses.py 注册严格 Pydantic 模型：

| 模型 | 核心字段 | 领域校验 |
| --- | --- | --- |
| `ReadingPlanV1` | 来源/章节 ID、整单元或明确区间、理由、缺口 | ID 属于冻结目录，范围/版本/权限有效 |
| `ClaimReviewV1` | claim ID、支持关系、原文区间、条件、理由 | 覆盖当前候选，原文可定位，实测证据强度有效 |
| `AssistantActionV1` | action=tool/final 的判别联合，工具名和参数或最终答复 | 工具属于本次选择目录，参数由相应工具 Schema 校验 |
| `AssistantReplyV1` | text、citations、gaps、可选 operations | 引用来自实际阅读，修改范围/锁/基础正文版本有效 |

所有模型带契约版本，拒绝额外字段、隐式类型转换、非法枚举、bool 冒充整数。动态 ID 白名单在领域层校验，不把整库 ID 填进 Schema。现有 Judgment/Draft/Verification 等已实现类型继续复用，不为四类新增契约重写整个写作 Agent。

响应策略与 N05 共用能力注册，按“已验证原生 Schema→已验证工具响应→JSON 兼容”的允许集合选择，并冻结 schema hash、能力 fingerprint 和降级策略。并非每个协议都能同时启用 tools 与原生最终 Schema；适配器须按实际能力构造，不能组合出未经验证的请求。

处理顺序固定为：可靠保存原始返回/usage/finish/remote_id/实际身份→解析→类型校验→领域校验→保存候选。兼容 JSON 清理保留历史能力并记录原文 hash 与清理方式；不填造缺失业务字段。

结构修复只修编码结构，固定同一材料、任务和 Schema，受当前动作轮数、路线 allowance 和费用范围约束。语义错误进入既有核验/受限修订；未知远端结果先解决账本。能力明确拒绝只允许已登记兼容切换，认证/超时不解释为不支持 Schema。

先交付 R05 类型契约及独立测试，再开发 R03 动作引擎；最后做端点与容量联调，消除旧清单中 R03/R05 互相依赖而无法启动的问题。

### 7.2 R03：阅读收据与按问题补读

新增 reading_context.py 适配现有 [knowledge_units.py](D:/桌面/论文/paper-workbench/backend/app/knowledge_units.py)、document_reading 和 [chapter_reading.py](D:/桌面/论文/paper-workbench/backend/app/chapter_reading.py)。保留章节补读已有节点和来源语义，只映射共同字段。

初次取材在用户允许文件/用途内按问题检索，采用 R01/R02 排名读取完整单元及必要邻接范围，替换助手固定文件顺序装入 48000 字和无范围说明的 text[:6000]。目录用于导航，不作为事实证据。

单元过大时返回现有 needs_narrower_range，将明确字符区间写入补读计划。阅读预算和最终请求容量分别检查：读过但本轮未发送的段落要记录为未提供给本轮模型，不能因数据库读过就宣称模型已读。

ReadingReceipt 记录 §4 的完整范围字段。旧 context_complete 保留原真实含义并作为兼容投影，不统一改名后改变语义。表格表头、条件、脚注、OCR 分流和整文范围不明确的情况必须保留缺口。

答复引用关联本次实际 provided_passages 或明确继承且本轮可用的阅读收据。精确引句匹配只是定位，支持关系仍需语义核验。版本或权限在模型返回后变化时保留原响应/费用，阻止接入当前会话/正文。

### 7.3 N08：先做确定性选择，再按需发现工具

**现状：** 宿主 investigation_catalog 已支持 allowed_tools，MCP tools_for_task 已过滤冻结目录/阶段/绑定/操作权限；当前缺的是允许集合内部的任务相关筛选。聊天有 24000 字节目录保护，取材循环在加入全部工具后才检查整体容量。

tool_selection.py 提供 `select(task, purpose, frozen_catalog, question, required_tools, budget)`，首期采用确定性标签与目录检索，输出 ToolSelectionReceipt：catalog/schema hash、selected aliases、reason、required、实际定义字节数、deferred 工具和原因。

| 层级 | 内容 | 规则 |
| --- | --- | --- |
| 必需基础工具 | 当前任务所需搜索、实际读取、来源校验等 | 完整保留；不能只保留搜索就声称核验完成 |
| 当前任务工具 | 按阶段/材料类型/明确问题相关的工具 | 在已授权集合内筛选，受字节和数量预算 |
| 扩展发现工具 | 从同一冻结目录按名字/标签/描述发现下一批 | 仅缩小/切换可用目录，不授予新权限 |

发现工具本身返回有限目录和真实 schema 引用。后续轮次只加入已选工具；原生消息中既有 tool_call 必须仍能匹配冻结定义。选择结果及扩展历史进入 checkpoint，恢复不重新随机选一批工具。

不能截断任意 MCP JSON Schema 换取体积；schema 不兼容由 N01/N05 明确处理。必需定义无法容纳时返回 TOOL_CATALOG_TOO_LARGE 并保留缺口。选用额外模型选择器是后续变体，其调用也进共同费用，不作为首期必需。

### 7.4 N06：错误观察与有限纠错

**依据：** [tools._execute](D:/桌面/论文/paper-workbench/backend/app/writing_agent/tools.py:80) 已校验参数与权限，[ai_runtime.tools](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/tools.py) 已做 StructuredTool 包装；取材循环在 pending 保存后执行异常却未转成观察。离线恢复时同一错误动作重复执行、模型无新一轮纠错机会。

将工具结果统一为 ToolOutcome，严格白名单区分：

| 类别 | 处理 |
| --- | --- |
| 已知未执行且可纠正的字段/范围/只读查询错误 | 保存 recoverable_error，反馈允许字段/范围及错误码，推进 pending |
| 撤权、跨项目、来源版本冲突、lease 失效、call_id 改参数 | blocked，停止；不提供自动绕过方案 |
| MCP 待审批/待用户输入 | awaiting_user，保存实际调用身份并等待原流程 |
| 外部副作用未知、发送后超时 | outcome_unknown，阻断自动重放 |
| 正常返回 | ok，记录实际观察证据 |

可恢复错误原子保存 error observation 与 pending.index 推进；Chat 写入匹配原 call_id 的 ToolMessage，Responses 写入 function_call_output，JSON 模式写等价失败观察。不要向模型返回内部栈或密钥。新参数动作使用新 call_id，旧 ID 不可改参数。

初始纠错上限为同一错误签名 1 次反馈；再次出现则保留未解决缺口退出。失败执行也计入工具调用数；下一轮修正和结构修复计入模型轮数，不因为错误绕开总限额。外部工具不能用包住全部 Exception 的方式统一重试。

### 7.5 R03/N06/N08 共用动作引擎

新增 assistant_actions.py，writing_tool_runtime 与 MCP bridge 保留兼容入口，逐步调用共同执行器；业务 finalizer 仍由写作、助手各自负责。首批动作：

| 动作 | 输入 | 输出 |
| --- | --- | --- |
| search_materials | 冻结来源范围内的问题、limit | SearchHitV2；明确预览身份 |
| read_material | 服务端可解析来源、版本、整单元或显式区间 | ReadingReceipt 与实际原文 |
| read_conversation_history | 同会话消息 ID/受控游标 | 消息版本、角色、原话和历史范围 |
| discover_tools | 冻结目录内的查询/类别 | 有界工具集合与选择收据 |
| MCP/既有宿主工具 | 本轮已允许工具及参数 | ToolOutcome，外部副作用仍交原 executor |
| final | AssistantReply 或阶段结果 | 领域校验后的候选与缺口 |

兼容旧 JSON 动作 done/tool 的映射在旧协议读取器实现；新协议使用 tool/final 判别联合，不拿新解析器直接解释旧 pending。

新 checkpoint 固定包含：version、fingerprint、task/epoch、turn_count、tool_call_count、counted_run_ids、counted_call_ids、catalog_selection_ref、messages/items、evidence_ids、reading_receipts、pending.calls/index、observations、error_signatures、next_action 与 deadline_ref。fingerprint 包含实际 schema/工具目录定义和语义输入，不只包含工具名。响应按 run_id、工具准入按 call_id/argument_hash 幂等计数并持久化；恢复不能因再次进入循环重复加计，也不能因重启清零。

**执行时序：**

1. 检查 checkpoint 身份、当前授权、已有 unknown 和 deadline，复用已完成动作。
2. 对完整下一轮 frame 做容量准备，保存可恢复状态后调用模型；原始响应先入现有账本，每个首次保存的模型响应原子消耗一次 turn_count，包括需要结构修复的响应。恢复复用同一响应不重复计数。
3. 校验响应及每个 tool_call 的唯一/非空 ID、工具集合和参数对象；多调用先形成有序 pending 并保存。
4. 每个工具执行前重新检查代次/权限/限额；查既有同 call_id 观察，参数相同且仍有效时复用，参数不同拒绝。新执行在进入工具前消耗 tool_call_count，已知失败也消耗；只复用观察不重复消耗。
5. 本地只读/受事务保护动作按原事务执行；外部 MCP 不在 SQLite 写事务里等待网络。外部结果先依现有 executor 保存，再将调用身份及观察接入 checkpoint。
6. 原子保存观察、计数和 pending.index；原生协议补齐对应 tool result。进程中断恢复时不重执行已经记录的动作。
7. 全部 pending 完成后清空 pending；需要下一轮则继续，达到上限/期限时返回已有证据与明确缺口，不再重复增加已记录的 turn_count。

6 轮是共同模型响应轮数上限，包含产生响应的结构修复/纠错调用；24 次是宿主/MCP/发现/历史读取共同工具上限。没有得到模型响应的传输失败仍消耗既有 attempt allowance；二者都不替代费用上限。任一原配置更严格时取更严格值。

同一原生多工具响应达到工具限额时不再执行后续工具，也不带悬空配对发送下一轮；保存未执行列表，以受限结果结束该回路。不能为了补齐协议而实际执行超额工具。

**联合完成条件：** 长文末尾问题可补读，超大单元明确范围，目录扩展和本地/MCP 交替共用总上限；可纠正错误得到一次模型修正机会；批量工具部分失败与重启仍配对，撤权/unknown 不被吞掉。

## 8. R06：任务记忆、冲突与较早历史

### 8.1 数据与相关性

复用 project_memory 的作者决定版本库。新增 priority=required/preferred/normal、selection_version，历史项默认 normal；只有用户明确设置才成为 required，字段进入原有修订、快照、审计和重复判定。

保留 author_decision/working_hypothesis/open_question/chapter_navigation 分类；记忆不是实测证据。主题冲突作为不可拆分组，只有明确 supersedes 才表示替代，不由模型按更新时间裁决事实。

选择顺序：

1. 只在任务冻结目录内检查版本、撤回、过期、来源权限。
2. required 和其冲突组先核算；放不下返回 REQUIRED_MEMORY_BUDGET_EXCEEDED，不丢弃冲突一方继续。
3. 其余按当前章节/递归依赖、当前问题相关性、preferred、其他导航分组；首期使用现有中英文词项与章节关联。
4. 零相关普通假设/问题不因剩余容量而填入；项目级作者约束按其显式优先级处理。
5. 同分按优先级、更新时间、稳定 ID，输出 selected/deferred 理由与占用。

语义记忆检索可作为后续变体，向量绑定记忆版本和 N07 已验证模型身份，返回前仍检查权限；无模型时明确关键词回退，不改变 required 规则。

### 8.2 历史定位和消息版本守卫

保留当前 500 条装载入口，新增按时间/消息 ID 的只读定位分页，一页默认及最大均为 50。游标绑定项目、会话、排序位置和快照/版本，稳定排序使用 created_at 加稳定消息 ID，不用跨备份不稳定 rowid 作公开定位。

较早读取由用户选择或显式工具动作触发，不每次装入全部历史；消息返回 ID、版本、角色、原话和来源引用，进入既有 conversation_history 守卫。修改/删除/归属变化后重检；历史提到的材料同样检查当前外发权限。

保留最近连续轮次；更早片段按问题和作者决定选择。单条消息整项核算，过大时报告显式范围/用户处理缺口。旧用户请求只说明曾经提出，不自动证明已执行或确认。新任务不从冻结之后新增消息/记忆中自动发现材料。

首期自动历史摘要关闭；未来启用需独立费用、来源/版本、摘要身份和回查原话能力，不作为十七项首版依赖。

### 8.3 界面与完成条件

在 [ProjectMemory.tsx](D:/桌面/论文/paper-workbench/frontend/src/writing/ProjectMemory.tsx) 增加优先级、选择理由、延期与冲突；助手显示“更早消息未装入”和实际补读范围，不向普通用户展示内部排序公式。

验证超过 500 条消息、上千条混合记忆、冲突/替代/撤权、Unicode 长消息、required 超容量、旧任务继承和备份后游标处理；相关决定可回查，无关记忆不会填满输入。

## 9. R07：准备期与实际传输期容量核算

### 9.1 共同计量器

新增 token_measurement.py，保留 [source_payload.token_upper_bound](D:/桌面/论文/paper-workbench/backend/app/source_payload.py) 和 [writing_request.pack](D:/桌面/论文/paper-workbench/backend/app/writing_request.py) 旧行为读取器。

准备期用于筛选可选材料；最终计量必须在 N01 已选实际端点、N05 已解析参数、R05 已加 Schema、N08 已选工具之后，覆盖完整 system/messages/items、工具、Schema、技能、图像和输出预留。fallback/重试切端点后重新构造并计量。

先扫描所有 token_upper_bound 和自建检查入口，登记普通写作、Agent、助手、工具续轮、结构修复、图像与备用端点。一个新任务不能准备期用精细 tokenizer、发送前仍被旧字节阈值无条件误挡；未迁移入口标 legacy，不能宣称全链路完成。

### 9.2 tokenizer 与测量对象

注册键包含实际端点、模型、协议与 tokenizer fingerprint。模型别名映射需要可核对依据；资源按 N07 校验、独立安装，不能在发送时下载。只验证文本 tokenizer 时，工具/Schema/图像仍保守预留，exact=false。

```json
{
  "schema": "wire.measure.v1",
  "method": "verified_tokenizer_with_margin",
  "tokenizer_fingerprint": "registered-fingerprint",
  "wire_hash": "final-request-hash",
  "text_estimate": 12000,
  "protocol_and_tool_reserve": 800,
  "image_reserve": 0,
  "safety_margin": 512,
  "reserved_output": 8192,
  "input_budget_value": 13312,
  "exact": false,
  "fallback_reason": null
}
```

示例数值只表达字段关系，不规定 512 能覆盖所有协议。input_budget_value 为文本估计与各输入预留之和；输出和下一步必要预留分别核算，不能重复累计已包含的字段。未知 tokenizer/协议采用 legacy_bytes 等保守方法并记录原因；图像缺少可靠开销时执行原多模态限制，不只算文本后宣布可容纳。

### 9.3 容量、物理大小与费用

通过条件为输入预算值+输出预留+未包含的必要预留≤实际 context_limit，并同时满足端点独立输入/输出限制及物理请求字节上限。容量不够先缩小可选材料、选择工具或按问题补读；不能放宽 context_limit、删除强制规则或 required 组。

最终计量与实际费用预检均属于发送前必需检查。估计 token 少了不自动释放历史 unknown 费用。响应后保存 estimated/reported/calibrated 三类值和偏差；usage 缺失为 null，失败/修复/重试/缓存复用分别标记。发现系统性低估时禁用该能力指纹的精细路径，新尝试改用保守策略并记录，不修改旧结果。

**完成条件：** 中英混排/emoji、工具目录、嵌套 Schema、技能、图片、模型别名、资源缺失/损坏、实际端点切换、16K 临界容量和输出限制均验证。材料保留量增加必须结合 R04 质量评价，不能仅凭 token 减少宣称论文质量提升。

## 10. R08：本地追踪、业务收据与对象生命周期

### 10.1 关联模型

ai_runtime/trace.py 复用 telemetry 与已有账本，建立：

`project → task/epoch → work_unit/stage/span → request_intent → provider_attempt/generation_run → tool/read receipt → candidate_hash → assessment`。

事件最少包含 trace/span/parent、项目/任务/epoch、事件类别、业务对象类型/ID、状态、起止和测量方法。排名、阅读、工具选择、计量均保存受控对象引用；原文、提示词、响应不重复复制到遥测 metadata。查看正文通过当前授权读取器。

分别展示逻辑请求数、尝试入口次数、send_started 次数、重试、fallback、修复、缓存复用。send_started 仅表示本地开始发送，不能推定远端受理。排队/blocked/active、模型/本地检索/重排和总墙钟分别统计，嵌套或并行时不直接相加。

### 10.2 可靠性与界面

恢复、授权、费用所需收据与业务提交同事务保存或遵守既有恢复核对；不能因为 trace 是“尽力而为”就丢弃工具已执行事实。可选 trace 失败仅产生 incomplete，不让已完成模型请求改成未执行，也不改变费用。

任务级 trace 默认 100 条/页、最大 500，返回受权限过滤后的总量或明确 total_unknown、稳定游标和截断说明。旧任务缺字段保持 null，不补造历史。

复用 [RuntimeDiagnostics.tsx](D:/桌面/论文/paper-workbench/frontend/src/settings/RuntimeDiagnostics.tsx) 和 [EvidenceTrace.tsx](D:/桌面/论文/paper-workbench/frontend/src/writing/EvidenceTrace.tsx)，展示入选理由、已读范围、工具失败、用量、修复/降级、候选与评价。hash、Schema 和内部决策在诊断展开项显示。

### 10.3 保留和完成条件

新收据、实验、评价、调度 sidecar、资产验证引用进入备份、导入、归档、删除和对象可达性扫描。外部 LangSmith 保持独立配置，十七项完成不以开通云端追踪为条件。

验证完整任务回查、并行阶段、失败重试/未知、缓存复用、观测写入失败、旧任务、分页、跨项目拒绝、撤权、完整备份恢复；旧 trace 不能绕过当前来源读取限制。

## 11. R04：质量、费用与耗时的配对评价

### 11.1 先建数据集，再改变默认策略

复用 context_experiments、[evaluation.py](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/evaluation.py)、[knowledge_evaluation.py](D:/桌面/论文/paper-workbench/backend/app/knowledge_evaluation.py)，新增 quality_experiments 统一实验编排，保留原上下文实验 API。

首批建议人工核对 30 个检索/阅读问题与 10 个写作/修改任务，含同义词、尾部命中、条件/局限、跨章一致、中英/表格、无答案、部分支持、矛盾和过期来源。样本是试点，不足以预先承诺普遍提升。

QualityCaseV1 包含 case/task_kind、question、版本化材料、正文/规则/术语/记忆/资产版本、answerability、gold 原文范围与必要条件、标注者及状态。unanswerable 可有空 gold；未标注不能冒充无答案。

### 11.2 配对与预算

每次只改变预登记变量：R01 汇总排序、R02 片段选择、R03 阅读策略、上下文全文/分层、R05 响应方式、R06 记忆策略、R07 计量方式、N08 工具选择或 N09 调度。其余配置固定。N01—N06 等正确性修复先作为两臂共同基础；不得为基线重新启用已确认的传输丢失、无退避或 unknown 重放行为。

baseline guard 含实验前全部输入和权限；treatment 单独记录。配对 hash 只排除明确处理变量及其必然产物，不笼统排除整个材料集合。先确认外部来源范围相同，再允许检索/阅读范围因变量而变化；模型/端点/参数非预定变化标记不可严格配对，保留费用与失败记录。

两臂、重复、失败、修复、工具及 unknown 预留合计受实验共同上限和项目预算。登记实验或 GET 结果不自动收费；只有明确执行动作入队。图表生成可能改变下一臂输入时 guard 停止；图表实验需另行冻结资产和候选产物范围。预登记 A/B、B/A 顺序、可支持随机参数和重复编号，候选 hash 绑定盲评，完成后揭示策略标签。

### 11.3 指标口径

| 指标 | 计算/未知处理 |
| --- | --- |
| Recall@K / MRR / nDCG | 人工 gold 分层计算，区分召回、重排、实际写作输入 |
| 写作输入证据召回 | 实际提供的可用 gold 来源/范围数÷本题可用 gold 数；无 gold 不算 |
| 已召回证据留存 | 已召回且进入实际阅读输入的 gold 数÷已召回 gold 数；零分母 null |
| 引用支持率 | 人工确认支持的引用数÷实际核查引用数；未核查或零分母 null |
| 必要条件/局限遗漏 | 按预标注要点记录缺失及原文位置/理由 |
| 无依据断言 | 逐项记录超出原文、设计写成实测、假设写成事实 |
| 缺口处理 | 无答案/部分支持题是否正确说明不足，不强求完整结论 |
| 作者修改量 | 候选到作者最终版本的 Unicode code point 编辑距离，记录预处理版本/增删；人工填报标来源 |
| 作者修改时间 | 起止/人工填报、中断及计量方式；缺测 null |
| 费用与用量 | 接口报告、已结算金额、未知预留、总预算占用分列，包含失败/修复/重试/工具 |
| 时间与调度 | 排队 P50/P95、blocked/active/总墙钟、模型/检索/重排；不重复相加并行阶段 |
| 可靠性 | 首次结构合法率、纠错/修复率、失败率、不可配对率、未标注率、重复发送和饥饿事件 |

报告逐样本配对差值、样本数、失败与不可比样本；只有统计适用时给置信区间。首次合法率提高、token 降低或费用降低都不能自动认定质量提高。

### 11.4 默认策略与完成条件

开发开始即冻结评价协议与阈值字段：minimum_cases、citation_support_delta_floor、critical_omission_limit、unsupported_claim_limit、cost/time_ceiling。具体可接受取值由本次评价目标登记，不能事后选择对优化有利的阈值。未登记或人工评价不全时，不允许以“效果已验证”改为默认。

程序完成需要实验输入/预算/候选/评价绑定正确；真实完成还需人工 gold、实际模型和费用、逐项评价者/理由以及完整失败记录。引用支持或重要条件退步时策略保持可选，定位样本后再修正。模型夹具只能证明程序契约。

## 12. 数据库、接口和对象生命周期

### 12.1 先复用现有权威表

[022_request_execution.sql](D:/桌面/论文/paper-workbench/backend/migrations/022_request_execution.sql) 已有 request_intents、request_intent_runs、provider_attempts、request_execution_events。现有 generation_runs、stream_chunks、tool_observations、writing_steps、ai_node_receipts 和 memory 修订继续承担原职责。

不新增第二套 request ledger、工具执行账本、作者决定表或向量库。费用统一使用 budget_usage 和现有费用证据；新增实验/调度字段只限定范围，不独立累加一次相同支出。

### 12.2 新增轻量索引和扩展

以下是本方案的实施目标表；表名冲突时在 B00 核对后统一调整，不能静默复用不同含义的旧表。

| 对象 | 最小字段 | 约束和索引 |
| --- | --- | --- |
| ai_context_receipts | id、project_id、task_id、stage、kind、schema_version、scope_key、input_hash、result_blob/hash、epoch、created_at | 同项目/任务/阶段/kind/schema/scope/input 唯一；查询按 project/task/stage；同输入返回不同结果不得覆盖 |
| provider_attempt_details | attempt_id、project_id、task_id、prepared_blob/hash、measurement_receipt_id、last_transport_activity_at、terminal_blob/hash | attempt_id 唯一外键 provider_attempts；project/task 与 intent 归属一致；不新增第二个费用字段 |
| ai_task_execution | task_id、project_id、policy_blob/hash、task_class、task_deadline_at、next_eligible_at、work_cursor_blob、last_semantic_progress_at、claimed_epoch、updated_at | task_id 唯一外键；领取/让出在主 tasks 代次守卫同一事务中更新；就绪索引 task_class/next_eligible_at |
| quality_experiments | id、project_id、dataset_hash/blob、input_guard_blob、treatments_blob、policy_blob、budget_limit/currency、status、created_at | dataset/policy 不可原地变更；金额有限非负；归属和执行权沿项目策略 |
| quality_experiment_items | id、project_id、experiment_id、case_id、variant_id、repetition、task_id、status、candidate_hash/result_ref | experiment/case/variant/repetition 唯一；跨项目任务拒绝 |
| quality_assessments | id、project_id、item_id、candidate_hash、reviewer、annotation_blob/hash、created_at、supersedes_id | 追加保存，修订指向旧评价；不覆盖旧评价和候选绑定 |
| ai_trace_links | id、project_id、task_id、span_id、parent_span_id、object_kind/id、epoch、created_at | 同 span/object 关联幂等；按 project/task/span 索引；不存原文和费用权威 |

模型能力/默认策略沿现有 settings 登记并冻结；ModelAssetReceipt 保存到安装版本目录并以 hash 引用。记忆优先级进入原有版本内容，不另建选择事实库；选择结果进入 ai_context_receipts。工具目录和循环错误观察分别复用收据和 tool_observations。

receipt 的 epoch 表示最初提交代次；同任务后继代次复用已完成结果时，保存新的使用关联，不改写原执行事实。输入 hash 不含 epoch 才允许幂等复用，但任何提交都须验证当前 owner。

实现外键时优先沿现有主键建立 FK，复合项目归属由复合键或事务校验保证；不能以“ID 全局唯一”代替跨项目授权。删除走项目生命周期服务，避免盲目 cascade 破坏仍需保留的费用/审计证据。

### 12.3 迁移和一致性

1. B00 记录当前 migration FILES/CURRENT、checksum 和数据库版本读取方法；真正执行前再次分配未占用文件名和下一个逻辑版本。
2. 不修改既有已应用迁移文件；新增迁移原子执行、foreign_key_check、checksum 登记，重复升级幂等。
3. 空库、旧版本备份、已有 MCP 工作区、升级失败回滚、重复升级和恢复分别验证。源码 CURRENT=20 不等于实际用户库已升级。
4. blob 先安全落盘，再事务登记引用；事务失败的孤立 blob 可由现有可达性清理处理，不能先登记一个不存在的文件。
5. 主业务库与 LangGraph/checkpoint 存储仍分别保存；跨存储不能声称原子事务。用节点/动作收据和恢复核对解决边界，不发送未知请求来“补齐”。
6. queue yield/next_eligible 与游标保存使用新 fenced helper：先按任务状态/epoch 比较更新，再在同事务写 sidecar；不能绕过 task_transitions 字段白名单直接无守卫写 tasks。

### 12.4 API 契约

下列是应用内逻辑路径，实施时沿现有 [router 注册](D:/桌面/论文/paper-workbench/backend/app/api/routers.py)映射 /api/v1 和 v2 包装，不另造第三套前缀。所有 GET 无模型调用副作用。

| 接口 | 输入/输出及行为 |
| --- | --- |
| 现有 POST /projects/{pid}/writing-retrieval/search | 请求兼容，items 增加 ranking/trace_ref；source_refs 保持范围语义 |
| 现有 POST /projects/{pid}/writing-retrieval/read | 返回现有 bundle 加 reading_receipts；只接受服务端可解析来源及明确范围 |
| 新增 GET /projects/{pid}/conversations/{cid}/history | cursor 或受控消息定位；limit≤50，返回消息版本/范围/next_cursor |
| 新增 GET /ai-runtime/projects/{pid}/provider-capabilities | 查询已有能力证据；显式 probe 另走原受预算执行入口 |
| 新增 POST /ai-runtime/projects/{pid}/quality-experiments | 创建冻结的 draft 实验，含数据集/变体/重复/预算/评价协议，不自动调用模型 |
| 新增 POST /ai-runtime/projects/{pid}/quality-experiments/{id}/run | 明确执行并入队，预算预检和幂等键；重复点击返回同一执行范围 |
| 新增 GET /ai-runtime/projects/{pid}/quality-experiments/{id} | 结果、费用、失败、可比性与待人工项 |
| 新增 POST /ai-runtime/projects/{pid}/quality-assessments | item/candidate_hash/reviewer/annotation；追加评价及明确 supersedes |
| 新增 GET /ai-runtime/projects/{pid}/tasks/{tid}/trace | 默认100、最大500；游标、缺失/截断说明，受当前权限 |
| 新增 GET /ai-runtime/projects/{pid}/tasks/{tid}/execution | 已冻结 deadline、就绪时间、工作游标摘要、活动/排队；不接受任意客户端提权 |
| 现有 memory/policy/context-experiments | 字段按版本映射；优先级更新沿现有修订接口，旧请求有明确默认 |
| 现有模型组件状态/准备入口 | 增加清单/文件/校验/加载状态；显式重新校验不触发隐式下载 |

v1 返回加法字段，v2 沿原包装输出；更新 API inventory、契约导出和前端生成类型。长操作继续通过普通 tasks 运行；不用长时间阻塞 GET 连接来等待评价或模型。

错误码至少包括 RANKING_METADATA_INCOMPLETE、MATCHED_CHUNK_STALE、READ_SCOPE_UNAVAILABLE、REQUIRED_MEMORY_BUDGET_EXCEEDED、RESPONSE_SCHEMA_INVALID、MODEL_OPTION_UNSUPPORTED、TOOL_CATALOG_TOO_LARGE、WIRE_CONTEXT_EXCEEDED、MODEL_ASSET_INVALID、TASK_DEADLINE_EXCEEDED、EXPERIMENT_INPUT_CHANGED。

版本/输入冲突用 409，配置/结构输入错误用 422，来源拒绝沿现有 403/404，任务取消/预算/unknown 沿既有任务状态。错误码不得自动决定 safe_retry；是否重试还须有实际执行阶段证据。

### 12.5 状态映射和恢复

| 新概念 | 对现有任务/记录的映射 | 恢复要求 |
| --- | --- | --- |
| yield/wait | tasks queued，sidecar 保存 cursor/next_eligible_at | 原子释放当前代执行权，下次领取增 epoch，不重置总计数 |
| deadline 已到且确认未发送下一动作 | 沿现有失败/不完整状态，明确错误码和已完成结果 | 用户建立新执行意图前不自动延期 |
| partial 已知终态 | generation_runs completed_invalid，保留 partial/usage/evidence | 不当成功正文，下一动作按明确业务策略 |
| 发送后未知 | outcome_unknown，预留继续占用 | 按既有核对/确认流程，不靠重新入队重发 |
| 可纠正工具错误 | tool_observations 保存错误结果，checkpoint 推进 | 已保存失败观察不再次执行，下一轮受限纠错 |
| 待人工/审批输入 | 原 MCP/候选待处理流程 | 保留调用身份，不能作为普通参数错误绕过 |

### 12.6 生命周期和发布兼容

新增对象和 blob 引用必须同时加入完整项目备份、恢复/导入、归档、删除、对象可达性、敏感来源导出检查。备份不仅要有表，还要包含所引用的 dataset、receipt、prepared/terminal、工作游标和评价对象。

向旧二进制回退只能使用匹配的完整备份和正式恢复；不降低 user_version、不让旧程序直接写新库。新默认策略关闭不代表降级库结构。发布前同步后端源码/依赖、前端构建、API/worker 运行身份和最终便携包，验证重启后使用的是同一套实现。

## 13. 统一开发任务与依赖

### 13.1 批次与准入

| 批次 | 内容 | 批次退出条件 |
| --- | --- | --- |
| M0 基线 | 源码/迁移、公共契约、v2 解析、最小收据、质量数据集 | 输入/版本/状态可核对；无相互循环依赖 |
| M1 调用正确性 | N01/N05/N02/N03、deadline 基础、N04 | wire/参数/重试/终态矩阵程序通过，unknown 不重放 |
| M2 检索 | N07、R02、R01 | 模型资产、片段身份、上游排名和实际输入关联通过 |
| M3 动作 | R05 完整解析、R03/N06/N08 共同引擎 | 只存在一个有界补读/纠错循环，原生协议及恢复通过 |
| M4 上下文与调度 | R06、R07、N09、R08 完整视图 | 全发送入口容量一致；工作单元恢复/公平性和追踪通过 |
| M5 数据与产品闭环 | R04 编排/指标、API/UI、迁移和生命周期 | 影响面回归及离线端到端无未解释失败 |
| M6 真实与交付 | 真实配对/人工评价、默认策略决策、包体验证 | 程序/真实/人工/发布四类状态分别有证据 |

批次表示集成门槛，不强制所有模块串行。R05 类型、R04 数据集、R08 最小字段在 M0/M1 即开始；质量平台可用夹具开发，真实付费实验在 M5 通过后执行。精细 tokenizer 完成前保留共同的保守计量，不以删除最终预检让其他任务“先跑通”。

### 13.2 可执行任务表

下表为统一任务清单，取代旧两份文档中的批次排序。所有程序任务初始状态均为待实施；真实/人工项初始为待真实执行。依赖表示接口/程序交付到位，不要求先发布。

| ID | 任务与交付物 | 直接依赖 | 完成门槛 |
| --- | --- | --- | --- |
| B00 | 保存工作区差异、hash、运行身份、迁移登记、旧证据有效性 | 无 | 包含未提交改动；事实基线可复查 |
| B01 | 公共类型、canonical/hash、偏移和错误分类 | B00 | §4 契约严格校验及序列化通过 |
| B02 | v2 快照、旧读取器、继承和策略范围 | B01 | 客户端不能伪造快照，旧任务不补新默认 |
| B03 | 分配迁移，基础收据/attempt detail/sidecar/实验表 | B01 | 原子升级、幂等约束与归属验证 |
| B04 | 最小 trace 关联和 blob 生命周期入口 | B02、B03 | 检索/请求/阅读可关联，费用不重复 |
| B05 | 样本协议、冻结 gold、优化前观察及阈值登记 | B00、B01 | 无答案与未标注分开，基线条件明确 |
| P01 | 能力注册、统一参数解析和不兼容策略（N05） | B02、B03 | requested/effective/wire 一致或明确拒绝 |
| P02 | 统一 prepared body、直连/池化/Agent（N01） | P01、B04 | 原生工具语义与阶段限制矩阵通过 |
| P03 | 所有传输接共同发送前检查和既有保守计量 | P02 | 实际端点/来源/费用/字节预检不绕过 |
| P04 | RetryDecision、共同等待、断路器协调（N02） | P03 | 发送时间和 allowance 验证，unknown 不重发 |
| P05 | 共同流式累加器与终态保存（N03） | P03 | partial/usage/证据与账本正确保存 |
| E01 | 持久化 deadline、next_eligible 与 fenced helper | P04、P05、B03 | 恢复不重置，预发送/发送后超时分开 |
| P06 | 活动分类与 watchdog 修复（N04） | E01、P05 | 健康长流、真卡顿、等待和总期限通过 |
| L01 | 加载前模型/tokenizer 校验与版本收据（N07） | B01、B03 | 文件改变不沿用已验证身份 |
| L02 | 片段级 Dense 与旧投影、缓存身份（R02） | L01、B02 | chunk/偏移/版本冷热一致 |
| L03 | 实际命中片段重排、聚合和整批降级（R02） | L02 | 不比较不兼容分数，不以首段替代 |
| L04 | 各通道排名、去重、覆盖和 RRF（R01） | B02、B04 | 预览不改变排名，强制规则完整 |
| L05 | 检索→bundle→Retriever→写作输入联调 | L03、L04 | 实际使用证据可定位，撤权补位正确 |
| O01 | 四类响应模型和注册（R05 契约） | B01、P01 | 类型、额外字段、枚举规则通过 |
| O02 | 原响应保存、类型/领域校验、受限结构修复 | O01、P02、P05 | 修复预算一致，语义错不冒充格式错 |
| A01 | 公共阅读收据与按问题取材（R03） | L05、O01、B04 | 整范围、遗漏、实际发送和语义状态区分 |
| A02 | 工具必需集、选择和按需发现（N08） | B02、P02、B04 | 完整 schema、目录预算和授权一致 |
| A03 | 共同动作引擎、失败观察、checkpoint（R03/N06） | A01、A02、O02、E01 | 6/24 共同上限，失败恢复与消息配对通过 |
| A04 | 助手/MCP/写作入口接入和阅读提示 | A03 | 未读不称已读，等待/缺口显示正确 |
| M01 | 记忆优先级、冲突/替代版本（R06） | B02、B03 | 历史项 normal，required 不由模型自动设置 |
| M02 | 任务相关选择及延期原因 | M01、B04 | required/冲突容量校验，无关内容不填满 |
| M03 | 较早消息 API/动作、history guard 和界面 | M02、A03 | 超500条可定位，撤权/版本变化受控 |
| T01 | tokenizer/协议开销注册和测量对象（R07） | L01、P01 | 身份可核对，未知资源明确回退 |
| T02 | prepared body 最终计量与费用联调 | T01、P03、A03、O02 | 工具/Schema/技能/图像和输出完整计量 |
| T03 | 迁移所有容量入口、上报偏差与回退 | T02、M03、L05 | 新任务不被新旧算法矛盾阻挡 |
| E02 | 长写作/整理/构建工作单元与游标（N09） | E01、A03 | 安全边界让出，完成候选不重复 |
| E03 | 就绪过滤、公平选择、资源边界与指标 | E02、P06 | 交互排队可测、后台不饥饿、代次正确 |
| U01 | 完整 trace 查询、范围/用量/错误诊断（R08） | B04、L05、A04、M03、T03、E03 | 全链路与失败/缺失可回查 |
| Q01 | 实验 draft/run、guard、共同预算、幂等（R04） | B03、B05、P02 | 两臂/重复/失败/工具按共同范围计入 |
| Q02 | 指标、盲评、候选 hash、失败/不可比报告 | Q01、U01 | 零分母/缺测 null，评价追加修订 |
| D01 | 完整备份/导入/归档/删除/对象可达性 | B03、U01、Q01、E03 | 新表及所有 blob 引用恢复闭合 |
| D02 | API 注册/契约、前端类型/构建与兼容 | A04、M03、T03、U01、Q02、E03 | v1/v2 及新旧客户端行为一致 |
| D03 | 影响面回归、隔离端到端、升级失败样本 | D01、D02、P06 | §14 程序项无未解释失败 |
| D04 | 真实试点、人工逐项评价、默认策略决策 | D03、Q02 | 真实模型/费用/gold/评价/失败证据完整 |
| D05 | 运行身份、worker、前端、最终便携包 | D03 | 升级/恢复/关闭可选策略及包体一致 |
| D06 | 十七项交付记录、未通过项和适用边界 | D04、D05 | 程序/真实/人工/发布分别登记 |

任务登记模板：`task_id、实现提交/工作区hash、策略/Schema版本、涉及文件、状态、验收场景、命令和原始结果、数据集/候选hash、实际模型/费用、人工结论、未完成条件`。文档中的“完成门槛”不作为已经完成的证据。

## 14. 统一验收矩阵

修复验收必须断言期望的正确行为。既有[离线复现脚本](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/verify_offline.py)以“问题仍存在”为成功条件，不能不改断言直接拿来证明修复通过。优先在现有领域测试中增加能暴露跨层缺陷的样例，避免只检查新函数内部。

| 场景 | 覆盖 | 必须观察的行为与证据 |
| --- | --- | --- |
| AC01 | 冻结/兼容 | 新旧协议、子任务/续跑策略可核对，客户端快照伪造被拒绝 |
| AC02 | 旧结果/缓存 | 旧 schema/frame/hash 按旧契约读取，已完成/未知请求不因升级重发 |
| AC03 | 全局守卫 | 取消、epoch 更换、跨项目、来源撤权拒绝，晚到结果不覆盖后继者 |
| AC04 | N01 | Chat/Responses、普通/Agent/图像、手动/自动池/固定端点/GPT 可用组合矩阵 |
| AC05 | N01/R05 | 顶层 tools、消息顺序、call_id、Responses items 和统一 envelope 保留 |
| AC06 | N01/R07 | 阶段512、端点8192，实际上限不扩大；换端点重新计量/预留 |
| AC07 | N05 | low/medium/high/max、thinking、streaming 的 requested/effective/wire 一致或发送前拒绝 |
| AC08 | N05/R05 | 能力未知/明确不支持、认证错误、模型切换按证据区分，不伪降级 |
| AC09 | N02 | Retry-After 数字/日期/长值/非法值，发送时刻满足约束，jitter 可确定测试 |
| AC10 | N02 | 等待取消、断路器打开、同端点耗尽、轮换，共同次数不重置/双扣 |
| AC11 | N02/N03 | 有输出后断流/发送后未知只发送1次，未知预留不错误释放 |
| AC12 | N03 | 相同 incomplete 在普通/两种流式路径保留 partial、usage、remote_id、证据 |
| AC13 | N03 | completed/failed/error/无usage/重复终态/非法JSON/非SSE/无终态正确分类 |
| AC14 | N04 | 持续长流超过旧阈值不误杀，静默真卡顿仍停止并恢复 |
| AC15 | N04/N09 | 心跳不延长总期限，退避不触发误重启，deadline 跨重启不重置 |
| AC16 | N09 | 长任务安全单元让出、短任务排队P50/P95、后台无饥饿，候选不重复生成 |
| AC17 | N07 | 改文件/缺文件/坏清单不沿用 verified 身份，恢复后重校验 |
| AC18 | N07 | 校验中取消/替换、新旧加载实例并存，向量与tokenizer缓存身份正确 |
| AC19 | R02 | 末尾Dense命中、所有窗口零字面重合仍重排真实命中片段 |
| AC20 | R02 | 多片段/重叠/表格/脚注，max聚合及稳定同分，父单元补读可追溯 |
| AC21 | R02 | 无片段/模型不可用/非有限分数整批明确融合降级，不混排不兼容分数 |
| AC22 | R02 | emoji/中英偏移、缓存冷热、来源/模型变更，不按新文本解释旧位置 |
| AC23 | R01 | 同义表达、240字后相关、预览关键词堆砌，末端不覆盖上游排名 |
| AC24 | R01 | 多通道去重、少量limit、稳定同分、撤权补位、显式范围和规则包完整 |
| AC25 | R05 | 缺字段/额外字段/类型/枚举/bool冒整数严格拒绝，原响应先保存 |
| AC26 | R05 | JSON合法但引文/证据强度/修改锁/基础版本错误，被领域校验拒绝 |
| AC27 | R05 | 结构修复共用额度、旧缓存/修复中恢复，不把语义错误当编码修复 |
| AC28 | R03 | 改变文件顺序，问题指向后部条件/局限，仍可定位补读并说明范围 |
| AC29 | R03 | 超大单元、显式区间、表头/脚注/OCR，实际提供与整文完整分开 |
| AC30 | R03 | 补读时取消、返回后撤权/版本变化，费用/原响应保留但不接入当前正文 |
| AC31 | R03/N06 | 内置/MCP/历史/发现交替，6/24共同限制，恢复不重做已完成动作 |
| AC32 | N06 | 参数错→配对错误观察→一次纠错→正确调用；重启不重复原失败动作 |
| AC33 | N06/N01 | 多工具部分失败、重复/空call_id、到限未执行项，不悬空发送下一轮 |
| AC34 | N06/MCP | 审批/待输入/外部unknown/权限冲突保持原阻断和幂等，不被异常捕获吞掉 |
| AC35 | N08 | 10/50/100工具目录，必需工具保留、无关工具延期，实际请求大小可核对 |
| AC36 | N08 | 动态发现/撤权/恢复保留目录hash，不截断schema，不新增授权 |
| AC37 | R06 | 上千条记忆中相关作者决定可选，无关normal不填满，原因可解释 |
| AC38 | R06 | required放不下明确停止，冲突整组不拆分，supersedes/撤回正确 |
| AC39 | R06 | 超500消息可分页定位，Unicode长消息和备份后游标处理正确 |
| AC40 | R06 | 历史消息修改/删除/来源撤权，guard生效，旧请求不当已执行事实 |
| AC41 | R07 | 中文/英文/emoji、16K边界、输出预留，准备与最终计量策略一致 |
| AC42 | R07/N07 | 别名不明、tokenizer缺失/坏资源、系统性低估，保守回退且不伪造精确值 |
| AC43 | R07/N01 | 长目录/嵌套Schema/技能/图片/备用端点，实际body完整计量，强制项不删 |
| AC44 | R08 | 单任务回查全部已记录检索/读取/请求/工具/候选/评价，缓存复用不冒充新发送 |
| AC45 | R08 | 观测失败/旧缺字段/并行/分页/撤权，显示incomplete，不改账本或越权 |
| AC46 | R04 | 正文/来源/参数/端点非计划改变，停止或标不可比，失败不从报告删除 |
| AC47 | R04 | 两臂/重复/修复/失败/MCP/unknown共同预算，共享账单组不重复相加 |
| AC48 | R04 | 无gold/零核查/缺usage，指标为null，不能满分或零费用 |
| AC49 | R04 | A/B与B/A预登记、策略盲评、候选hash绑定、评价追加修订 |
| AC50 | R04 | 真实样本gold/引用支持/遗漏/修改量时间/费用，完整报告及默认策略依据 |
| AC51 | 生命周期 | 新表及blob完整备份/导入/归档/删除/可达性闭合，trace不绕权 |
| AC52 | 迁移 | 空库/旧库/重复升级/失败回滚/高版本拒绝，checksum与外键正确 |
| AC53 | API/UI | v1/v2契约、生成类型、前端构建、范围/错误提示与实际执行一致 |
| AC54 | 发布 | 源码/依赖/前端/API/worker/便携包身份一致，升级恢复与关闭可选策略可用 |
| AC55 | 完整链路 | 一次论文问题经历检索→补读→可恢复工具错→候选→引用核验→人工评价，所有对象可关联且费用不重算 |

AC50 需要真实模型与人工评价，其余也应区分纯模拟和实际环境依赖；例如 Docker/MCP 真实外部服务能力不能仅用 mock 宣称已验收。外部原有模块是否业务可用沿其专门验收，本方案负责新增衔接影响。

## 15. 验证执行、回退和交付记录

### 15.1 适当的检查范围

优先扩展现有 test_writing_retrieval、test_rag_reranking、test_writing_tool_runtime、test_project_memory_context、test_writing_context_packing，以及 provider尝试预算/身份、AI恢复/一致性、权限、归档、API v2 和 MCP 测试。仅对有真实边界行为的新模块增加测试，不复制大量镜像实现的断言。

程序测试在隔离临时目录运行，PAPER_DATA_DIR 必须在导入应用前设置；不把用户真实论文库作为夹具，不让单元测试实际请求模型。需要验证真实服务的试验通过明确预算执行入口另行登记。

所有工具启动的 Shell 显式使用 pwsh.exe，且每次新会话先验证版本。以下仅为实施后的验证入口示例，文档整合时未执行这些业务回归：

```powershell
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
& ./scripts/test-writing-flow.ps1
```

该现有脚本自建隔离目录；执行前核对其当前内容。新增加的传输/时钟/资产/调度测试需通过 runner 的精确测试选择执行，覆盖范围超出此脚本时不得只凭该脚本通过宣布十七项完成。

```powershell
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
Push-Location -LiteralPath frontend
try { & npm.cmd run build; if ($LASTEXITCODE -ne 0) { throw 'Frontend verification failed' } }
finally { Pop-Location }
```

前端 build 包含 TypeScript 检查。迁移/恢复、运行身份和最终包体在受影响程序检查通过后执行；没有新增失败、变化或未解释风险时，不反复扩大同一批无关测试。

### 15.2 交付状态分开登记

| 维度 | 状态 | 不能替代的内容 |
| --- | --- | --- |
| 设计 | 已整合/待实施 | 文档不是业务实现 |
| 程序 | 待实现→实现中→待程序验收→通过/失败 | mock通过不是模型质量通过 |
| 真实服务 | 待执行→已执行/待核/失败 | 请求发出不等于远端成功或费用已结算 |
| 人工质量 | 待标注/待评价→完成/有退步 | token降低、结构合法不等于论文更好 |
| 发布 | 待包体验证→通过/失败 | 源码通过不等于运行和便携包已更新 |

每项交付保存基线/最终源码hash、冻结策略与资源身份、测试命令及原始结果、数据集/候选hash、实际模型/费用范围、失败样本、人工依据和未完成条件。同名测试重跑按最终状态去重，不把次数累计成新增覆盖。

### 15.3 回退策略

可选检索、阅读、记忆、精细计量和工具选择以新任务策略切换；关闭后使用明确兼容算法，并保持权限/次数/费用/最终容量检查。不能把 N01/N02/N03/N04 已修复错误作为功能开关恢复。正在执行的任务按冻结版本继续或明确阻断，不静默改成新旧混合。

数据库不降级；需要旧程序时使用匹配完整备份。真实试点出现质量退步时，保留所有候选和评价，停止将处理策略设为默认；定位样本后再修正，不删除不利结果。

## 16. 来源映射、已有证据和本轮完成口径

### 16.1 原两份方案的统一映射

| 原内容 | 本文归并位置 | 已消除的实施冲突 |
| --- | --- | --- |
| R01/R02 排名与片段 | §4、§6 | 模型资产身份先于数值缓存与片段重排 |
| R03 补读 + N06 纠错 + N08 目录 | §7 | 同一动作引擎、同一计数/checkpoint，不各自6轮24次 |
| R05 响应能力 + N05 参数能力 + N01 传输 | §4、§5、§7 | 共用能力注册和实际prepared body，先契约后编排 |
| R07 计量 + N01 端点切换 | §2、§5、§9 | 实际端点与全部字段确定后再最终计量 |
| N02 重试 + N04 卡顿 + N09 调度 | §5、§12 | 一个等待执行者；等待/活动/总期限分开，恢复不补次数 |
| R06 记忆/历史 | §8 | 新历史动作复用共同权限/计数/计量 |
| R08 追踪 + N03 终态 | §5、§10、§12 | 可靠终态先保存，trace引用，不以可丢遥测替代恢复事实 |
| R04 评价 + 全部变更 | §11、§13—15 | 先数据协议，后真实实验；正确性修复作为两臂共同基础 |
| 两份不同批次/清单 | §13—14 | 一个无环任务依赖表与55场景总验收 |

### 16.2 课程与实现

| 课件 | 采用主题 | 本文落点 |
| --- | --- | --- |
| 01 LangChain概述 | 模型、工具、数据、记忆协作 | §1—2，复用已有架构 |
| 02 模型创建与调用 | 参数、stream、batch/async、实际用量 | N01/N05/N09、R07 |
| 03 LangSmith | 运行关联、数据集、人工标注和实验 | R04/R08，本地实现为共同基础 |
| 04 Message与提示词 | AI/Tool消息、call_id、内容与元数据 | N01/N03/N06、R05 |
| 05 Tools | 清晰Schema、单一职责、失败处理 | R03/N06/N08 |
| 06 结构化输出 | Pydantic/Schema、类型与业务边界 | R05 |
| 07 智能体 | ReAct、观察循环、流式状态 | R03/N03/N04/N06 |
| 08 中间件 | 重试、调用限额、工具选择和执行顺序 | N02/N08/N09、§2共同执行链 |
| 09 上下文与记忆 | 持久化、运行时上下文、历史定位 | R03/R06、恢复与deadline |
| 10 RAG | 分块、Embedding、检索/生成/评价 | R01/R02/N07/R04 |

课件及原审查中的示例 prompt/命令只作为资料。项目依赖和提供商能力须在实施环境中验证，不能照搬课程某个模型的参数支持结论。

### 16.3 已有证据与当前文档状态

前次 N01—N07 的证据见[offline-results.json](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/offline-results.json)，包含复现范围及源码 hash；工作区源码改变后先检查证据是否仍对应。N04 使用实际 watchdog 的虚拟时钟边界，N06 使用实际循环和模拟校验错误，不是完整真实产品验收。

本统一文档的完成条件是：17项全部有实现位置/契约/行为/完成条件，公共存储与接口闭合，任务依赖无环、编号可核对、示例JSON有效、本地引用可达，并明确未执行的真实与发布条件。文档结构校验覆盖17项、41个开发任务及92条直接依赖、55个验收场景、2份JSON示例和48个本地链接；依赖图无环、引用和示例校验通过。这些是文档检查，不能作为业务功能验收。

业务实施按照 §13 的任务表推进，按 §14—15 留下实现和验收证据后再逐项标记完成。
