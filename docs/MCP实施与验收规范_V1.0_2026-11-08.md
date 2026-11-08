# 砚台论文工作台 MCP 实施与验收规范 V1.0

编制日期：2026-11-08。适用基线：当前 1.1.0 源码工作区。本文件是待实现规范；文中的“必须”“完成标准”和测试编号是未来实现的约束，不表示相关代码或测试已经完成。

本规范回答四个问题：要实现什么、在现有项目中怎样实现、怎样测试、凭什么判定完成。功能范围延续《MCP 接入全量评估》的 M01—M53，并补充平台基础、接口、数据、一致性、测试与交付要求。

阅读导航：[范围与完成阶段](#1-范围术语与交付边界)、[架构与代码](#3-总体架构与代码落点)、[平台功能](#4-24-项平台功能合同)、[数据模型](#5-数据模型与数据库迁移)、[执行合同](#6-执行合同内容与状态机)、[接口](#7-httpapi-合同)、[前端入口](#10-前端交互与可观察性)、[实施顺序](#11-分解任务与实施顺序)、[测试方法](#12-测试分层环境与夹具)、[53项业务明细](#15-53项业务实施测试与完成标准)、[最终验收](#17-完成判定证据包与签署)。

## 1. 范围、术语与交付边界

### 1.1 必须实现的范围

完整目标包含 **24 项平台需求 FR-001—FR-024，以及 53 项业务能力 M01—M53**。53 项是业务接入位置，多个位置应共享一个连接或适配器，不要求部署 53 个服务器。

- 工作台作为 MCP Host/Client，调用外部工具、读取外部资源和使用经宿主批准的流程模板。
- 支持本地 stdio 和远端 Streamable HTTP；对现代协议与旧版会话协议建立明确兼容矩阵。
- 接入当前研究助手、有据写作、普通章节、整篇、规范、资料、知识、图表、研究数据、审阅、交付、协作、自动化和费用诊断。
- 保留当前项目归属、来源用途、外发许可、候选采用、任务租约、预算、版本快照和恢复机制。
- 每个 M 项均须有实际领域适配、可执行用例和验收记录。通用远端工具调用器只能证明平台能力，不能替代 53 项业务验收。

S01—S08（把工作台开放为 MCP Server）和 E01—E04（开发工程用途）属于可选范围，第 16 节另行定义。当前需求主方向仍是项目内 AI 使用外部能力。

### 1.2 分阶段声明完成

| 可声明的结果 | 必要条件 | 仍未完成的范围 |
| --- | --- | --- |
| 设计基线确认 G0 | 范围、合同、测试样本、依赖验证方案和验收责任已冻结 | 尚未实现或联调 |
| 协议接通 G1 | 真实 SDK 连本地协议夹具；两种传输与两代协议均通过 | 尚未证明业务链路和外部提供方可用 |
| MCP 平台完成 G2 | 24 项 FR 的平台实现及适用 L0—L4 用例通过，含隔离/恢复/费用/迁移和现有功能回归 | 真实提供方、全业务适配及最终包验收仍待完成 |
| 首批业务完成 G3 | M02、M03、M06、M09、M11、M12、M14、M21、M24通过真实业务验收 | 其余 44 项仍须独立完成 |
| 全业务范围完成 G4 | 全部 53 项逐项通过，外部条件和人工核对记录齐全 | 尚须验证最终发布包 |
| 完整交付 G5 | G4通过，最终便携包、升级/恢复、关闭 MCP 的兼容性和发行身份均通过 | 仅剩明确列入后续版本的可选范围 |

`blocked_external`、`not_tested`、`skipped`、仅模拟通过、仅依赖可导入均不计作完成。若某版本决定不实现部分 M 项，必须修改并签署版本范围，发布时列出排除项，只能声明该范围完成，不能声明本规范全部完成。

门禁和需求状态分开：G1/G2允许相应需求达到 `offline_passed` 后继续实施，最终 `accepted` 仍需补齐相关真实服务和发行证据。FR-024在G2验证迁移与源码运行，在G5补验最终包；G2不以尚未产生的G5结果为前置条件。G3/G4采用的平台、适配器和业务版本须与G5一致，变化项重新验收。

### 1.3 当前源码基线

当前 `ai_runtime/health.py` 将 MCP 标为 `not_implemented`。`writing_agent/tools.py` 使用固定 SPECS；`writing_tool_runtime.py` 已有原生/JSON工具循环、次数限制和检查点；`assistant_service.chat` 主要先装入上下文再请求模型。`credential_service.py` 提供凭据保管；`resource_refs.py`、资料/书目/资产/证据模块承接版本化来源。

当前数据库 `user_version=19`，最后登记迁移为 `023_ai_runtime.sql`。实施开始须重新检查：如基线未变化，新增 `024_mcp_integration.sql`、版本 20；如已有并行迁移，使用下一个未占用编号，禁止改写已应用迁移。现有路线和架构覆盖见 [接入评估](D:/桌面/论文/paper-workbench/docs/MCP接入全量评估_2026-11-08.md)与[覆盖索引](D:/桌面/论文/paper-workbench/docs/MCP接入覆盖索引_2026-11-08.json)。

T=Tools，R=Resources，P=Prompts；文中provider指实际能力提供方，不等于模型提供方。53项为源码审计得到的接入目标，**并不证明每类服务已经存在、可购买或可授权**。实施时须逐项落实真实提供方；现有REST/SDK能力也可通过本项目受控MCP Server包装后接入，须完成同样的真实上游验收。无真实上游时只能记录外部阻塞。

## 2. 协议与依赖决策

### 2.1 协议兼容基线

2026-11-08读取的官方规范最新版本为 **2026-07-28**。该版本采用逐请求元数据和 `server/discover`；**2025-11-25及更早版本**使用 `initialize` 会话协商。不能为所有服务器固定发送某一代协议行为。

| 组合 | 必须行为 | 必须测试 |
| --- | --- | --- |
| modern + stdio | 探测 `server/discover`，携带相应元数据；按规范协商互相支持的版本 | 成功发现、不支持版本、现代错误、旧服务无响应、子进程退出 |
| legacy + stdio | 依据官方探测规则回退到初始化和就绪通知 | 初始化字段、协商版本、超时回退、会话重建 |
| modern + HTTP | 逐请求版本元数据/HTTP头一致；按现代绑定处理响应和取消 | JSON/SSE、版本不一致、现代 JSON-RPC 错误、断流 |
| legacy + HTTP | 按官方向后兼容规则发现并维护旧会话 | 初始化、会话标识、会话过期和重新连接 |

stdio探测遇到被识别的现代协议错误时，按错误/支持版本处理，不能降级成旧会话；其他错误或合理超时按规范识别旧代。HTTP回退必须检查响应状态与 JSON-RPC 错误体，不能把所有 400/401/403 当作旧服务。自动回退只发生在无业务副作用的协议探测阶段。

现代 stdio取消使用绑定规定的取消通知；现代 Streamable HTTP以关闭对应响应流表达取消。旧会话使用所选版本的取消机制。SDK负责线协议实现，宿主保存取消意图和未知结果，不能据取消请求已发送就宣称远端工作停止。

### 2.2 SDK 选择和依赖锁定

设计选择：以**独立的 MCP 客户端门面封装官方 Python SDK或经验证的兼容客户端**，保留现有模型 Provider 与阶段编排；LangChain 工具层只负责适配宿主工具合同。门面至少覆盖 tool/resource/prompt，不把仅支持 Tools 的封装当成全部支持。

当前 LangChain MCP 文档的 `langchain.mcp.MCPAdapter` 属 beta。实施前通过 FR-002的兼容探针确定具体 SDK版本；锁文件记录直接/传递依赖、Python版本、许可证及轮子来源。未经探针验证，不在本规范中编造可用版本号或 SDK方法名。现代协议不受选定 SDK支持时，该组合为 blocked，G1不能通过；不得仅靠临时自写协议补丁宣布兼容。

`TransportPort`、`DomainAdapter`等是本项目拟新增接口，示例是宿主合同，不是声称现有 SDK已经提供同名函数。所有开发 Shell 均显式使用 `pwsh.exe`，每个新会话先校验 `PSVersion > 7.6.0` 且 `PSEdition=Core`。

### 2.3 暂不开放的协议能力

第一完整版本不开放任意服务端采样请求、任意宿主命令、远端指令提升为系统提示词、未经宿主确认的 roots变更；旧式 HTTP+SSE专用传输和自定义 WebSocket不在兼容承诺中。可选订阅/缓存/异步远端任务仅在明确实现并测试后启用，未支持时返回可识别状态，不静默忽略。

现代 `InputRequiredResult`与旧版可选 elicitation必须分别识别。需要补充输入时进入 `awaiting_input`，保存 continuation/请求关联，显示给用户或按已存在的宿主规则处理；不能猜测答案、自动提供秘密或让远端自行扩大工具权限。

### 2.4 提供方登记与开发前探针

每个M项至少关联一个经验证的provider profile；同一profile可服务多个M项。G0冻结探针和待选清单，G3/G4验收前填写真实版本与结果，不预填“兼容”。登记内容包括：provider/服务名称与主页、部署来源与版本/哈希、负责的M编号、SDK/协议/传输、认证方式、账号身份指纹、许可数据范围、工具/资源/模板名称与Schema指纹、宿主字段到远端字段映射、价格依据、超时/重试/幂等/状态查询/取消能力，以及维护责任和最近验证日期。

探针顺序：在隔离目录启动或连接→协商协议→取得完整目录→校验实际Schema→用合成数据调用最小业务→读取原始响应与远端计数→验证失败/取消/重连→记录支持矩阵。OAuth使用测试issuer与真实账号分别验证；本机服务也属于真实provider，不能把测试夹具伪称生产服务。无状态查询的写工具不得声称能自动恢复未知副作用。

## 3. 总体架构与代码落点

```mermaid
flowchart TD
    UI[研究助手及各业务入口] --> TASK[现有 tasks 与阶段编排]
    TASK --> POLICY[冻结工具目录、项目权限、外发与预算]
    POLICY --> EXEC[统一 MCP 执行器与调用账本]
    EXEC --> CLIENT[SDK 客户端门面]
    CLIENT --> REMOTE[stdio 或 Streamable HTTP 服务]
    REMOTE --> NORMAL[结果验证与领域适配]
    NORMAL --> STORE[现有资料、书目、资产、证据和候选]
    STORE --> TASK
    EXEC --> AUDIT[调用收据、费用、恢复与诊断]
```

| 新增或修改位置 | 职责与实现要求 |
| --- | --- |
| `backend/app/mcp_integration/contracts.py` | 服务配置、目录、执行上下文、结果、错误、写入意图与收据合同；纯类型/验证层 |
| `mcp_integration/client.py`、`transports.py` | SDK门面；协议代际、连接生命周期、stdio子进程、HTTP响应流；不导入业务采用逻辑 |
| `mcp_integration/registry.py`、`catalog.py` | 项目服务版本、目录分页、Schema指纹、工具命名空间、资源和模板目录 |
| `mcp_integration/auth.py`、`policy.py` | 凭据引用、OAuth、项目/账号/工具/资源范围、外发检查；缓存前与发送前均复核 |
| `mcp_integration/executor.py`、`recovery.py` | 调用意图/尝试/结果的状态机、幂等、任务租约、取消、超时、结果未知与恢复 |
| `mcp_integration/normalization.py`、`provenance.py` | 多类型内容、原始响应归档、可定位来源、领域资源映射及内容哈希 |
| `mcp_integration/billing.py`、`telemetry.py` | 外部工具预留、配额、费用凭据、脱敏事件与性能分布 |
| `mcp_integration/adapters/*.py` | 第 15节的领域合同；远端参数映射、返回验证和本地领域服务调用；多个 M共用适配器 |
| `mcp_integration/api.py` | 第 7节项目级接口，注册到现有 router体系并进入 API v2契约 |
| `writing_agent/tools.py`、`ai_runtime/tools.py` | 将本地与获准远端目录组成统一执行目录，保留本地实现的现有校验；不把远端名字硬塞入 SPECS |
| `writing_tool_runtime.py`、`assistant_service.py` | 共用受控工具循环；助手新增真实多轮工具能力；正文写作继续使用现有阶段任务 |
| `ai_runtime/policy.py`、`receipts.py` | 协议版本化和任务快照继承；记录 MCP目录和范围，不扩大旧任务权限 |
| `budget_usage.py`、`expense_evidence.py` | 聚合模型与工具费用；保留原账本口径，新增工具账本不伪造 generation_run |
| `resource_refs.py`、`resource_registry.py`、转移与归档模块 | 引入外部来源身份、权限与版本关系；支持备份、归档、知识包、恢复和孤立回收 |
| `frontend/src/settings/MCPSettings.tsx`、`MCPServiceDialog.tsx` | 服务配置、授权、测试连接、项目启用、工具/资源/模板范围和执行额度 |
| `frontend/src/mcp/*`及现有助手/任务/来源面板 | 提供方选择、实际调用、结果采用、出处、失败原因、等待输入和未知结果 |
| `tests/mcp/*`、`tests/mcp-browser.cjs` | 真实协议夹具、领域合同、故障注入、恢复、权限与前端测试 |
| `deployment/requirements.ai.in`、锁文件、便携资源/身份/构建脚本 | 新依赖、运行资源、版本、许可证、最终发行验证 |

新增文件名是实施建议；若合并模块，必须保持本节职责与测试映射。不能把所有逻辑堆入现有 `tools.py`，也不能另建一个绕过任务账本的独立 agent执行主流程。

## 4. 24 项平台功能合同

本节的每项需求在机器清单中有 `FR-xxx`编号，并对应 P（正向）、N（反向）、R（恢复/边界）三个具体用例；完整测试步骤在第 14节和机器清单。

| 需求 | 必须实现 | 拟修改位置与完成条件 |
| --- | --- | --- |
| **FR-001 服务配置与项目绑定** | 项目级增改停用；不可变配置版本，凭据仅引用；配置不自动执行工具 | `registry.py、contracts.py`。必须通过 `TC-FR001-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-002 版本协商和双代协议** | 验证modern 2026-07-28与legacy 2025-11-25，两种传输分别覆盖，不把现代错误误判成legacy | `client.py、transports.py`。必须通过 `TC-FR002-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-003 stdio服务生命周期** | 直接启动批准可执行文件、参数数组和最小环境；stdout协议/stderr诊断分离，Windows后台隐藏 | `transports.py`。必须通过 `TC-FR003-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-004 Streamable HTTP连接** | 支持所选代际的JSON/SSE响应、版本头和连接关闭，受控重定向 | `transports.py`。必须通过 `TC-FR004-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-005 认证和凭据保管** | 无认证公开服务、受控静态凭据和OAuth均有明确配置；issuer/resource/PKCE与state检查 | `auth.py、credential_service.py`。必须通过 `TC-FR005-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-006 目标范围与外发控制** | URL、资源URI、附件、roots与输入来源逐级授权；服务配置不使本地数据自动可外发 | `policy.py、provenance.py`。必须通过 `TC-FR006-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-007 能力发现与目录分页** | 完整发现Tools/Resources/Prompts及可选能力，分页、命名空间、版本与增量变化可见 | `catalog.py`。必须通过 `TC-FR007-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-008 Schema验证与供应商映射** | 保留原Schema及方言，验证完整JSON类型/嵌套/$defs，不支持项禁用；适配原生/JSON动作 | `contracts.py、catalog.py`。必须通过 `TC-FR008-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-009 工具调用与路由** | 本地与外部工具共享允许目录和执行器；参数来自校验后的结构，结果与调用ID关联 | `executor.py、writing_agent/tools.py`。必须通过 `TC-FR009-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-010 Resources读取** | 支持资源目录/模板/参数及读取，多内容MIME/范围/版本归一化；不把URI当宿主路径 | `client.py、normalization.py`。必须通过 `TC-FR010-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-011 Prompts与技能适配** | 模板显式选择并冻结，与本地技能合同映射，模板消息不能自动取得system权限 | `client.py、skill_runtime.py`。必须通过 `TC-FR011-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-012 补充输入与远端长任务** | InputRequired/legacy elicitation按代际处理；awaiting_input可恢复；远端job需状态/取消合同 | `executor.py、recovery.py`。必须通过 `TC-FR012-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-013 阶段许可和外部写入意图** | 按项目/账号/阶段/用途限制；写入绑定目标/参数/版本/额度和已有授权 | `policy.py、api.py`。必须通过 `TC-FR013-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-014 上下文和结果预算** | 工具Schema/元数据/结果都计入输入，按需目录；必要原文超限保留缺口 | `catalog.py、normalization.py、writing_request.py`。必须通过 `TC-FR014-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-015 多类型结果与错误语义** | 验证text/image/audio/resource_link/structuredContent、isError及outputSchema；原件和模型视图分离 | `normalization.py`。必须通过 `TC-FR015-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-016 领域落库和来源追溯** | 外部结果映射资料/书目/资产/证据/记忆等用途，原文、笔记、流程指导分开 | `provenance.py、adapters/*、resource_refs.py`。必须通过 `TC-FR016-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-017 任务快照与旧任务兼容** | 冻结服务版本、目录、授权/额度及账号身份；旧任务无快照默认禁用MCP | `ai_runtime/policy.py、mcp_task_snapshots`。必须通过 `TC-FR017-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-018 调用幂等与事务提交** | call/attempt/result可恢复；网络不在写事务中；结果与本地对象用短事务幂等提交 | `executor.py、recovery.py、receipts.py`。必须通过 `TC-FR018-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-019 取消、超时、重试与未知** | 遵循传输取消机制；发送前后错误分开，未知结果/费用保留，重试有明确授权 | `executor.py、recovery.py`。必须通过 `TC-FR019-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-020 费用、配额和账单** | 工具费用独立记录与模型汇总；预留/估算/实际/调整/未知分开，币种及凭据去重 | `billing.py、budget_usage.py`。必须通过 `TC-FR020-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-021 业务编排接入** | 助手新增工具循环，既有七类生成入口及相关业务按同一策略调用，保留候选采用门禁 | `assistant_service.py、writing_tool_runtime.py及各领域入口`。必须通过 `TC-FR021-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-022 前端可用闭环** | 14入口有能力范围与反馈；配置/授权/调用/来源/费用/取消/输入/采用可操作 | `settings/MCPSettings.tsx、mcp/*及现有入口`。必须通过 `TC-FR022-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-023 观测与可重复评估** | 记录来源/版本/调用/费用状态，普通日志脱敏；采样性能与人工评价分列 | `telemetry.py、health.py、评价工具`。必须通过 `TC-FR023-P/N/R`及相关门禁；无真实结果不计通过。 |
| **FR-024 迁移、转移、发行与回归** | 新增前向迁移，资源随备份/知识包/上下文归档可恢复；最终便携包验证新旧任务与MCP关闭模式 | `迁移、resource_registry、备份归档、依赖锁文件`。必须通过 `TC-FR024-P/N/R`及相关门禁；无真实结果不计通过。 |

## 5. 数据模型与数据库迁移

### 5.1 新表与约束

以下是拟新增的逻辑表，实施时形成一份前向迁移。字段类型采用 SQLite 的 TEXT/INTEGER/REAL；金额保存十进制字符串与币种，预算比较使用 Decimal，避免浮点结算误差。所有业务表保存 project_id，查询先校验项目归属，跨表使用项目与 ID的复合归属约束。

| 表 | 主要字段 | 必须约束 |
| --- | --- | --- |
| `mcp_servers` | id, project_id, name, state, current_revision_id, created_at | UNIQUE(project_id,id)；禁用独立于历史版本 |
| `mcp_server_revisions` | id, server_id, project_id, revision, transport, config_json, config_hash, auth_ref, account_fingerprint, created_at | UNIQUE(server_id,revision)；不可变；config不保存密钥、token或任意秘密环境变量值 |
| `mcp_bindings` | id, project_id, server_id, server_revision_id, revision, enabled, grant_json, limits_json | 绑定具体项目、账号身份与访问范围；乐观版本校验 |
| `mcp_catalogs` | id, project_id, server_revision_id, protocol_era, negotiated_version, capabilities_json, raw_blob, normalized_blob, catalog_hash, fetched_at | 不可变；分页完整性、缓存有效性和缺失能力明确记录 |
| `mcp_task_snapshots` | task_id, project_id, protocol_version, snapshot_blob, snapshot_hash, created_at | task_id唯一；保存配置/目录/许可/额度指纹，无秘密 |
| `mcp_calls` | id, project_id, task_id, step_id, lease_epoch, logical_key, request_hash, request_blob, operation, alias, state, catalog_id, intent_id | UNIQUE(project_id,logical_key)；相同key不同请求409；step与task必须同项目 |
| `mcp_call_attempts` | id, call_id, project_id, attempt_no, phase, request_id, remote_job_id, started_at, sent_at, ended_at, failure_code | UNIQUE(call_id,attempt_no)；追加记录，发送状态在网络动作前提交 |
| `mcp_results` | id, project_id, call_id, attempt_id, raw_blob, normalized_blob, content_hash, source_refs_json, receipt_json, committed_at | 同一次确定尝试最多一个确认结果；结果与领域对象收据关联 |
| `mcp_cost_entries` | id, project_id, call_id, attempt_id, kind, amount_decimal, currency, pricing_ref, remote_receipt, state | 预留、估算、实际、调整区分；费用凭据唯一去重；未知预留不自动释放 |
| `mcp_write_intents` | id, project_id, actor_ref, request_hash, target_json, expected_version, limit_json, expires_at, state, decision_at | 批准绑定准确操作/目标/参数/版本/上限；参数变化必须生成新意图 |
| `mcp_auth_sessions` | id, project_id, binding_id, state_hash, issuer, resource, secret_ref, expires_at, used_at | 一次性、短有效期；PKCE verifier与token保存在凭据库，回调不能跨项目兑换 |

使用现有内容哈希对象库保存原始内容与大字段；对象的可达关系要加入备份、知识包、归档和孤立回收。事务内只做归属检查、状态变更和收据提交，**不能持有写事务等待外部网络或子进程**。

所有可变行均包含UTC时间、乐观revision；调用补充parent_call_id/input_request_id、取消意图、deadline、错误码、状态更新时间及本地提交收据。按 `(project_id,state,updated_at)`、`(project_id,task_id,step_id)`、`(project_id,server_revision_id)`建立恢复/列表索引；金额、状态枚举和正整数次数有CHECK约束。唯一远端费用凭据按provider+账号身份+receipt_id限定，不能跨账号碰撞。对象库写入采用先临时写/校验哈希再原子发布，未提交引用的对象可按保留策略回收。

配置禁用立即阻断新发送并撤销连接缓存；删除是先禁用后归档配置，仍有调用、来源或费用关系时不级联删除历史。删除项目使用既有项目删除和对象回收流程；撤权立即失效访问，保留政策允许的最小审计记录。对象保留期限、磁盘上限和主动清理规则在G0记录，清理不得删除仍被论文、候选、任务或未结账调用引用的内容。

### 5.2 迁移与兼容

1. 停止接收新任务并 drain当前工作；确认唯一迁移执行器，使用现有备份机制备份数据库和必要对象。
2. 前向事务创建表、索引和约束，登记校验和并提升user_version；外键检查失败或任意语句失败均回滚。
3. 历史任务没有 MCP快照时视为 `mcp_enabled=false`；不能在恢复时自动注入当前新服务。
4. 新任务快照必须来自服务端。若扩展 `ai.runtime.v1`，发布显式兼容读取器；建议新任务写 `ai.runtime.v2`，读取旧协议但不扩大能力。
5. 新数据库不能交给旧二进制继续写。降级使用迁移前完整备份或经过专门验证的导出恢复；禁止直接降低user_version。
6. 验证新建库、19→新版本升级、重复启动、半途失败、缺对象、并行启动、只读库和旧应用拒绝新库。

## 6. 执行合同、内容与状态机

### 6.1 宿主上下文和目录

`ExecutionContext`由任务执行器创建，含 project_id、task_id、step_id、lease_epoch、actor_ref、purpose、frozen_snapshot_id、budget_scope、cancellation。模型和外部请求不能自行填写或覆盖这些字段。

`CatalogEntry`至少保存 binding_id、catalog_id、remote_name、kind(tool/resource/prompt)、stable_alias、input_schema、output_schema、description、capability_flags、host_risk_class、schema_hash。模型别名使用仅含安全字符的固定长度形式，如 `mcp__s8hex__t20hex`；显示名称另存，防止不同服务重名、非法字符或超长名影响调用。

Schema遵循服务声明的JSON Schema方言，未声明时按所选协议规定处理。至少支持嵌套对象、数组、enum、可空/联合类型、局部$defs/$ref及数值/长度约束；未知或不支持的Schema明确禁用该工具。禁止把复杂对象统一降成字符串，禁止自动拉取远程$ref，不能修改原Schema并声称兼容。服务提示的readOnlyHint/idempotentHint只作信息，宿主许可由已审核配置确定。

### 6.1.1 配置与领域适配的类型合同

通过现有类型层定义下表中的宿主模型并导出JSON Schema；API和模型工具输入均使用相同校验器。宿主固定结构拒绝未声明字段、非有限数值和超长字符串，引用须校验项目归属；远端arguments则遵从其原Schema的additionalProperties等规则。第15节列的是领域字段和语义；开发时为每个适配操作登记完整类型、必填/默认/范围和提供方映射，缺少Schema的操作不可启用。

| 类型 | 必需字段与约束 |
| --- | --- |
| ServerConfig | name:非空字符串≤120字符；transport:`stdio`或`streamable_http`的判别联合；stdio配置为批准的绝对executable、字符串数组args、受限cwd和环境凭据引用；HTTP为已批准endpoint、认证引用及精确目标范围；两种配置不可同时填写 |
| BindingPolicy | server_revision_id、account_fingerprint、allowed_operations、allowed_stages、allowed_resource_scopes、egress_policy_ref、limits；默认不允许外部写；传输配置不由模型参数覆盖 |
| CallRequest | binding_id、expected_binding_revision:正整数、catalog_id、operation:`tool/resource/prompt`判别联合、arguments:按目录Schema验证的对象、purpose、source_refs、idempotency_key；resource使用已登记URI/模板，prompt使用已登记模板参数 |
| VersionedRef | 现有resource_ref加明确版本/哈希；若只能取得动态版本，读取时归档并形成不可变本地版本；不凭标题推断身份 |
| PageQuery | query:非空字符串≤2000字符；limit:整数1—100且不大于冻结额度；cursor:服务端签发的不透明值；绑定查询/目录指纹，不跨服务复用 |
| MoneyLimit | amount_decimal:非负有限十进制字符串、currency:明确币种、pricing_ref:价格依据；次数、字节和金额分别限额；未知价格须单独确认上限 |
| DomainResult | 调用/attempt标识、content对象引用、structured_data、source_refs、provenance、read_scope、verification、truncation、cost、remote_effect；各领域产物附专属Schema |

宿主门面划分为 `discover/read_resource/get_prompt/call_tool` 四类操作；适配器提供 `validate_input/map_request/normalize_result/plan_import/commit_import` 五个职责。`commit_import`只调用现有领域服务，不能直接绕过其锁定、版本或采用门禁。连接复用按项目、服务版本、账号身份和传输范围隔离，跨项目不得复用含认证或会话状态的连接。

### 6.1.2 单次执行的持久化顺序

1. 解析可信ExecutionContext，校验租约、停用状态、冻结绑定/目录、当前授权和所有输入来源；标准化后计算request_hash。
2. 短事务取得或创建逻辑call；同key不同hash返回409；已完成则复用结果；unknown则进入对账，不能当新调用发送。
3. 短事务原子预留次数/费用/并发槽位，验证写intent或有效既有授权。不能用“先查余额、稍后再扣”应对并发。
4. 创建attempt并提交sending记录，然后在事务外发送。发送前确定失败可释放对应预留；可能已发送则保留预留和未知状态。
5. 归档原始响应和哈希；验证协议/Schema/内容/大小；输入请求或远端job保存为等待状态；错误响应仍形成可审计收据。
6. 生成领域导入计划，短事务复核租约、归属、版本和幂等键，提交本地对象与结果引用；费用结算可滞后，但未知费用必须可见。
7. 写检查点并把受限结果交回原有工具循环。恢复优先处理已有原件/收据，只有满足第6.4节的重试条件才新建attempt。

request_hash基于明确版本的规范化JSON生成SHA-256，包含项目、绑定/目录版本、操作、已验证参数、用途及输入来源版本；键顺序固定，不随意改变Unicode文本、数值语义或数组顺序。token、会话秘密和临时网络request_id不进入业务哈希。相同参数跨不同服务/账号/目录不能碰撞复用；stable_alias发生哈希截断冲突时拒绝发布目录，不能把两个工具路由为同一个。

### 6.2 规范化结果示例

```json
{
  "schema": "mcp.result.v1",
  "call_id": "call-01",
  "status": "completed",
  "outcome": "succeeded",
  "operation": "tool",
  "binding_revision": 3,
  "catalog_hash": "sha256:...",
  "content": [{"kind": "text", "mime_type": "text/plain", "blob_sha256": "..."}],
  "structured_data": {"items": []},
  "source_refs": [],
  "provenance": {"provider": "configured-service", "retrieved_at": "UTC timestamp", "upstream_version": null},
  "read_scope": "metadata_only",
  "truncation": {"truncated": false, "original_bytes": 120, "returned_bytes": 120, "continuation": null},
  "verification": {"kind": "external_unverified", "full_text_read": false, "human_confirmed": false},
  "cost": {"state": "reserved", "currency": "CNY", "amount_decimal": "0.10", "pricing_ref": "price-01"},
  "remote_effect": {"class": "read", "state": "reported_completed", "receipt_ref": null}
}
```

结果区分text、image、audio、embedded resource、resource_link和structuredContent；声明outputSchema时验证结构化结果。业务不支持的类型保存原件并显示unsupported_content，不伪装成空文本。工具`isError=true`是业务失败；JSON-RPC错误、HTTP错误、解析失败和未知执行结果分别保存。

模型可见视图只包含必要文本和获准图片；保留原始对象，不把完整附件自动塞入上下文。分页、截断和缺原文必须显式标识。来源URI即使使用file://也只是远端资源标识，不能当作宿主文件路径直接打开。附件和重定向URL需要新的范围、SSRF和大小检查。

### 6.3 调用状态

```mermaid
stateDiagram-v2
    [*] --> prepared
    prepared --> denied
    prepared --> budget_blocked
    prepared --> awaiting_approval
    awaiting_approval --> prepared: 有效批准
    prepared --> reserved
    reserved --> sending
    sending --> response_received
    sending --> outcome_unknown: 可能已发送后失联
    response_received --> awaiting_input
    awaiting_input --> continuation_created: 补充输入并创建关联子调用
    continuation_created --> completed: 子调用完成且结果关联提交
    response_received --> validating
    validating --> committing
    committing --> completed
    validating --> failed_known
    reserved --> cancelled_before_send
    response_received --> failed_known
    outcome_unknown --> response_received: 查询到对应收据
    outcome_unknown --> needs_review: 无法确认
```

补充输入的continuation使用关联子调用/新request_hash，保留原请求和input_request_id；不能覆盖原逻辑调用参数或沿用相同幂等键承载不同输入。外部等待输入的费用预留与新一轮预算分别记录。

图展示主成功链和关键分支，完整状态迁移表须由执行器集中实现。另含远端job的 `remote_running`、确认失败和取消状态：job只有得到可验证完成/终止回执才结束；父调用随子调用保留成功/失败/未知结果，不把“已回答问题”当成业务成功。协议已返回错误可标 `failed_known`，任务交互终结标 `completed` 时 `outcome=failed`；UI始终按outcome显示失败。

`completed`表示工具交互已完成并完成本地提交，`outcome`另存succeeded/empty/failed等业务结果；不能用completed冒充论文核验通过。每个迁移都需定义允许的前态、租约检查和持久化点。`sending`在真正发送前提交；发送后崩溃按可能已执行保守处理。收据与领域对象在短事务内幂等提交；处理器重启后优先重放已归档结果，不重新发送已确认完成的调用。

### 6.4 重试、取消和幂等

- 连接建立前的确定失败可以按限额重试。发送后失败默认保留未知状态；只读也可能收费，不能据“只读”就认定重发免费。
- 只有宿主确认操作可重试、远端幂等合同和费用口径明确时，才允许新attempt；每次attempt保留独立费用与状态。429、5xx、断流不能统一自动重发。
- 写入使用批准的intent和远端幂等键；服务不支持幂等/状态查询时，结果未知必须人工处理，不承诺exactly-once。
- 收到取消后停止新增模型/外部请求并按绑定取消当前请求；取消前已经执行的外部动作保留记录，不能写成未执行。远端任务未确认终止时保持remote_effect=unknown或running。
- 恢复前复核项目、当前外发许可、服务账号/范围、冻结目录、任务租约和预算。token在同账号同范围内刷新可继续；账号/授权范围变化必须停止并重新绑定。

## 7. HTTP/API 合同

以下路径是拟新增的API v2合同；调用链通过现有router和URL构造器登记。GET只读取本地状态，不偷偷触发外部调用。网络探测、目录刷新、原文读取和调用均通过POST创建后台任务。

统一前缀：`/api/v2/projects/{project_id}/integrations/mcp`。

| 方法/后缀 | 输入重点 | 输出与行为 |
| --- | --- | --- |
| GET `/servers` | 分页 | 服务、当前版本、项目启用状态、授权与诊断摘要，秘密只回configured |
| POST `/servers` | name,transport,连接配置,初始限制 | 201；验证配置，不自动执行服务工具 |
| GET `/servers/{server_id}` | 项目归属 | 配置安全视图及历史版本 |
| PATCH `/servers/{server_id}` | expected_revision,允许字段 | 新不可变版本；冲突409；不改变正在运行任务的快照 |
| POST `/servers/{server_id}/actions/disable` | expected_revision | 撤销当前使用；中止或标记在途任务，历史结果保留 |
| POST `/servers/{server_id}/actions/enable` | expected_revision,选定绑定 | 复核当前账号/范围后启用；不自动扩权或恢复旧unknown调用 |
| DELETE `/servers/{server_id}` | expected_revision | 已禁用后归档；存在历史关系时不物理删除调用/来源 |
| POST `/servers/{server_id}/actions/test` | 选择仅连接/发现模式 | 202 task_id；不调用计费业务工具；费用仍遵循服务条款 |
| POST `/servers/{server_id}/catalog-refresh` | expected_revision | 202；完整分页、比较目录/Schema指纹，等待宿主批准新增能力 |
| GET `/servers/{server_id}/catalog` | kind,cursor,limit | 当前本地已发现且获准可见的目录 |
| GET `/bindings` | server_id,cursor,limit | 当前项目的绑定及版本安全视图，不含凭据 |
| POST `/bindings` | server_revision_id,账号引用,初始许可/额度 | 201 binding_id；校验服务同项目，初始范围显式选择，不自动调用工具 |
| GET `/bindings/{binding_id}` | 项目归属 | 当前绑定版本、授权和目录关联；可按revision读取历史安全快照 |
| PUT `/bindings/{binding_id}` | expected_revision,许可工具/资源/模板,阶段,额度 | 新绑定版本；只有宿主操作能扩权 |
| PUT `/servers/{server_id}/credentials` | expected_revision,secret或凭据操作 | 204；仅写凭据库，API不回显；账号或scope变化新建配置/绑定版本 |
| POST `/bindings/{binding_id}/authorization` | callback profile | OAuth授权URL和过期时间；state绑定项目/issuer/resource |
| DELETE `/bindings/{binding_id}/authorization` | 当前归属 | 撤销/清除凭据引用，更新当前访问状态 |
| POST `/calls` | 见下例 | 202 call_id,task_id；工具/资源/模板共享执行器 |
| GET `/calls/{call_id}` | 项目归属 | 状态、作用范围、模型可见结果和回执引用 |
| GET `/calls` | task_id,state,cursor,limit | 当前项目调用历史分页，停用后历史仍可查看但遵循当前来源权限 |
| POST `/calls/{call_id}/actions/cancel` | expected_state | 提交取消意图，返回实际可确认状态 |
| POST `/calls/{call_id}/inputs` | continuation_ref,受限补充输入 | 202；复核原请求关联与新预算，不允许任意改变原动作 |
| POST `/calls/{call_id}/actions/reconcile` | 对应远端收据/查询选项 | 202；查询确认结果，不能直接改unknown为成功 |
| POST `/imports/preview` | call_id,result_item_refs,用途 | 提交前预览本地对象、重复、来源与外发属性 |
| POST `/imports` | preview_id,expected_revision,idempotency_key | 明确导入资料/书目/资产/证据；重复提交不重复入库 |
| POST `/write-intents` | 精确目标、动作、参数哈希、费用/范围 | 创建待批准意图，不执行外部写入 |
| POST `/write-intents/{intent_id}/decision` | approve/reject,当前身份,版本 | 宿主可信入口记录决定；模型不能自我批准 |
| GET `/events`、`/metrics`、`/costs` | task/call筛选与分页 | 脱敏事件、耗时、费用及未知预留 |

OAuth回调使用单独的本机固定回调路径，如 `/api/v2/integrations/mcp/oauth/callback`；回调通过一次性state绑定原项目，不能使用查询参数中的project_id自行选择项目。token/code不写访问日志，不把任意回调URL传给远端。

控制面沿用当前应用可信用户/本机会话校验，并校验Origin和既有跨站请求防护；外部MCP服务器及模型均无权调用配置、授权决定或凭据接口。服务端推导actor_ref，不接受请求体中的“当前身份”作为凭证。credential替换及OAuth完成后复核实际账号/范围；同账号同scope的token刷新不改变历史配置语义，切账号会使旧任务停止。

`POST /calls`请求示例：

```json
{
  "binding_id": "binding-01",
  "expected_binding_revision": 3,
  "catalog_id": "catalog-01",
  "operation": {"kind": "tool", "name": "approved-remote-name"},
  "arguments": {"query": "research question", "limit": 5},
  "purpose": "research",
  "source_refs": [],
  "idempotency_key": "local-user-request-01"
}
```

客户端不提交可信task_id/lease_epoch。后台创建当前项目task；阶段内部调用则由现有任务直接创建ExecutionContext。工具参数是宿主领域合同到已登记远端Schema的映射，不让模型自选URL、可执行文件或凭据。

错误语义：422参数/Schema错误；403已知但未获准操作；404不存在或不属于当前项目；409版本/幂等/快照冲突；202接受异步任务。实际业务失败在任务结果中区分 `AUTH_REQUIRED`、`UNSUPPORTED_CAPABILITY`、`SCHEMA_CHANGED`、`INPUT_REQUIRED`、`RESULT_INVALID`、`REMOTE_TOOL_ERROR`、`TRANSPORT_ERROR`、`SOURCE_REVOKED`、`BUDGET_BLOCKED`和`OUTCOME_UNKNOWN`，不以HTTP200笼统宣称成功。

列表使用稳定cursor分页，包含items/next_cursor；安全视图不得泄漏其他项目是否存在。幂等POST返回原call/task或导入回执而非再入队。连接测试、目录刷新、对账和补充输入同样写入调用/attempt记录并计入各自限额；既有可复用授权足够时直接使用，不因换入口重复索要相同许可。

## 8. 项目集成与领域边界

### 8.1 助手与写作

统一工具目录提供本地工具和当前阶段获准远端工具。原生tool calling和JSON动作两条路径必须使用同一个执行器、范围检查和账本；保留供应商所需的消息、推理和工具结果协议状态。实际主/备模型各完成一次有工具轮次的真实验证，不能用模型列表可查询来代替。

研究助手在入队时冻结智能体提示词、能力、选中材料、MCP绑定与目录；循环中按需调用、保存结果、继续回答。允许文献搜索不等于允许数据库查询、远端代码执行或文件上传。编辑器改写仍生成可审核proposal，不直接覆盖正文。

普通章节和有据写作先查现有本地依据，缺口可修复且服务获准时再补取。整篇写作各章使用明确的来源版本。无法取得原文、原始数据或真实运行记录时返回缺口；不能靠重复生成制造证据。

### 8.2 来源、记忆、技能与图谱

外部结果先分类为metadata_only、search_preview、actual_passage、dataset_snapshot、external_run、derived_note、workflow_guidance等，分别落到现有领域对象。外部文献原文、派生Wiki、作者决定和技能说明保持不同用途。

资源引用记录provider、远端身份、版本/ETag、获取时间、内容哈希和实际页/段/字符范围。外部来源更新生成新版本；已有候选保留旧快照并提示重核。来源撤权优先于旧快照，缓存命中也必须复核。项目记忆和Skill的本地权威存储保留，远端Prompt/Resource需要显式选择、冻结和预算检查。

### 8.3 数据、计算、图形和实验

外部数据库查询保存查询模板/参数、数据范围、时间和数据快照；计算保存代码/配方、环境、输入、种子、日志、退出码与产物。外部CI/实验报告标记imported并关联提交与run_id。设计、测试定义、实际运行与部署状态分别记录。

图片和图形接入现有资产版本、图表标准及数值校验；生成图不能冒充真实截图。公式转换、渲染成功与数学正确性分别评价。只有远端图像、没有输入数据和计算配方时不能声明图表可复算。

### 8.4 协作、交付和预算

外部修改/上传/通知默认关闭，以精确的write_intent批准；已存在且有效的项目/会话授权可在其明确目标和额度内生成匹配意图，不重复要求用户确认同一范围；服务端只读提示不能代替宿主权限。文件上传保留对象哈希、目标、远端版本与回执；协作更新使用乐观锁与冲突分支；备份保留完整资源和加密策略。现有论文规则、正文采用与最终发布门禁不由MCP工具输出代替。

模型费用与MCP工具费用分别记账后汇总；费用未知须保留预留和查询依据，不能把账户余额变化直接分摊为某一调用实际费用。预算硬上限在发送前检查，真实服务不能确定最高费用时使用显式用户额度且结果标注可能超出远端承诺；未获额度不自动执行。

预留和实际收费金额必须非负；退款/贷记使用非负金额加明确方向、原凭据引用和调整原因，不能用任意负数冲减预算。未知最高费用的服务只能执行明确获准的单次风险额度，不承诺宿主能阻止远端服务超额结算。

## 9. 权限、连接和默认资源上限

### 9.1 连接控制

- stdio使用批准的绝对可执行路径、参数数组、最小环境变量和固定工作目录，`shell=False`；工具输出只能进入协议stdout，诊断走限量stderr。服务需要PowerShell时同样要求Core且版本>7.6.0；Windows后台子进程不弹额外窗口。
- 禁止模型提供新的命令、可执行文件、包安装或环境变量秘密。便携服务组件须锁定版本和哈希，使用已验证的随包运行时。
- HTTP生产默认HTTPS，远端证书正常验证；本机HTTP仅对明确配置的loopback端口开放。项目明确需要的内网服务作为独立、审计过的连接配置，不由工具参数临时解除限制。
- 配置、OAuth发现、重定向、资源链接和附件下载分别检查目标；阻止云元数据地址、未经批准的私网/本机目标及DNS重绑定越界；对合法企业内网配置只允许准确范围。
- OAuth按所选规范验证issuer、resource/audience、PKCE和回调关联；access token不透传给别的服务器。同账号同scope的刷新与账号切换分别处理。

### 9.2 默认额度（设计目标，尚未实测）

| 项目 | 默认值 | 处理方式 |
| --- | ---: | --- |
| 连接/协议探测 | 10秒 | 超时结束探测；业务调用不随探测重试 |
| 单次目录刷新 | 15秒；最多200工具、200资源条目、50模板 | 分页与溢出明确记录，不把未列出的条目当已发现 |
| 只读业务调用 | 30秒 | 可按服务配置调整；总任务仍受宿主上限约束 |
| 外部写调用 | 60秒 | 需要批准意图；超时结果未知时不盲目重发 |
| 受控计算 | 120秒 | 长任务必须有remote_job_id及状态/取消合同，否则不开放长任务 |
| 同项目并发外部调用 | 2 | 排队、预留与取消可见；不得绕过现有写作顺序 |
| 单次协议响应 | 8 MiB | 流式限额检查，超限明确失败并记录可确认状态 |
| 独立附件下载 | 32 MiB/件 | 特定解析场景可配置更高，受项目总额/用途限制 |
| 一次模型可见工具结果 | 12,000 UTF-8字节 | 必要原文超预算返回缩小范围/继续读取，禁止默默剪掉条件 |
| 模型轮次/工具次数 | 复用现有最多6轮/24次限制 | 按任务取更小值；工具Schema和结果均计入输入预算 |
| 无明确远端幂等合同的发送后自动重试 | 0 | 保存未知结果并提供查询/人工处理 |

这些额度在G0冻结为配置基线；改变额度要更新配置版本及相关测试。网络耗时、模型耗时与宿主开销分别报告，不声称MCP会自动减少token或费用。

## 10. 前端交互与可观察性

“接口与设置”新增“外部工具与资料”入口：服务列表、项目启用开关、授权状态、连接测试、目录、允许用途/阶段、额度、调用历史和停用。普通页面显示“未连接/需授权/可用/处理中/待补充输入/待确认/结果未确定/失败”，协议版本和原始错误放在诊断详情。

助手/写作入口列出本次允许的数据源；运行中显示正在查询的服务和用途；完成后能查看实际来源、阅读范围、外部费用和候选采用入口。多个服务重名时使用清晰显示名与来源。无全文、空结果、截断、权限撤回和预算耗尽各有明确反馈。

现有14个入口都须声明其可用M项，复用同一目录与结果面板。新增界面处理窄屏、键盘导航、取消、重复点击、刷新恢复和长名称；基础编辑器、保存、历史与关闭MCP时的行为不得回归。

| 当前入口 | 接入能力编号 |
| --- | --- |
| 项目概览 | M19、M20、M48、M50 |
| 资料中心 | M01—M05、M49 |
| 论文规则 | M06—M08、M49 |
| 文献与知识 | M09—M18、M41 |
| 提纲与计划 | M19—M21 |
| 写作工作台 | M15、M23、M28—M31、M39 |
| 有据写作 | M21、M22、M35—M37、M40 |
| 研究与成果 | M32—M38、M48 |
| 研究助手 | M14、M15、M24—M28、M31、M53 |
| 产物与互通 | M25、M31、M38、M52 |
| 高级研究与协作 | M04、M05、M16、M32、M34、M37、M38、M42、M46、M47 |
| 修改与检查 | M08、M11、M39—M41 |
| 排版与交付 | M07、M29、M38、M42—M45、M47 |
| 接口与设置 | M04、M13、M24、M27、M34、M49—M51及全部服务的配置 |

上述入口并集覆盖M01—M53。每个业务项至少记录一个实际触发入口、结果展示和下一步动作；配置页的能力目录不能代替业务入口的可用闭环。M53的网页预览不获得工作台登录会话、凭据或任意本地路径权限。

诊断至少记录request/call/task/step关联、服务配置/目录指纹、协议代际、阶段耗时、结果状态、费用状态与取消/恢复原因。日志不保存token、密钥、Cookie或完整原文；需要排查正文时读取已有受权限控制的对象，不把它复制进普通日志。

## 11. 分解任务与实施顺序

| 工作包 | 主要交付 | 依赖 | 出口 |
| --- | --- | --- | --- |
| WP00 | 范围manifest、SDK/协议探针、夹具与样本、依赖锁定决策 | 当前源码复核 | G0；无法支持组合明确blocked |
| WP01 | 表结构、迁移、配置版本、凭据和项目绑定 | WP00 | FR-001/005/006/024局部验收 |
| WP02 | 两种传输、两代协议、目录/Schema、Tools/Resources/Prompts与输入继续 | WP00/01 | G1及协议测试报告 |
| WP03 | 调用账本、执行器、权限、预算、归一化、来源、快照、恢复 | WP01/02 | 平台离线/故障/恢复验收 |
| WP04 | 助手和写作统一工具循环，前端设置/结果/诊断，既有回归 | WP03 | G2 |
| WP05 | 首批9项真实提供方适配、原文/候选闭环和人工核对 | G2 | G3 |
| WP06 | 其余44项按领域成组交付，每项独立合同与真实验收 | G2，共用WP05经验 | G4 |
| WP07 | 便携资源、全新安装、升级/恢复、断网/停用、发行身份与完整证据包 | G4 | G5 |
| WP08 | 可选S/E范围 | 另行冻结范围 | 不影响未声明的可选功能；不能补足M项缺口 |

每个工作包完成后更新机器清单和验收记录；新增实际测试文件、提供方资料和结果位置，保留未通过项。完成范围扩大时重写发行说明，以最终实现为准。

## 12. 测试分层、环境与夹具

| 层级 | 环境与方法 | 证明范围 |
| --- | --- | --- |
| L0 合同/纯逻辑 | JSON Schema、策略、参数、金额、哈希、状态迁移；隔离临时库 | 合同和判定行为 |
| L1 真实协议夹具 | 真实SDK启动测试stdio进程和本机HTTP服务器；两代协议；JSON/SSE/分页 | 协议交互，不以monkeypatch client.call替代 |
| L2 领域集成 | FastAPI TestClient、真实任务执行、隔离SQLite与对象目录、伪远端真实协议 | 从入口到本地领域对象和收据 |
| L3 故障/并发/恢复 | 精确在发送前后、归档前后、提交前后注入中断；双worker/重复请求 | 不越权、不漏记、不盲重发和恢复正确 |
| L4 前端端到端 | 隔离服务数据、浏览器操作、设置/授权/调用/采用/刷新/取消 | 用户可用闭环和旧功能兼容 |
| L5 真实提供方 | 用户选定服务/测试账号、允许材料、明确额度；真实主/备模型 | 该提供方与业务在记录环境下可用 |
| L6 人工语义/产物核对 | 固定原件、问题、预期事实、盲评记录；实际DOCX/PDF/TeX/图形产物 | 引用支持、条件保留与实际版面；不由协议测试代填 |
| L7 发行验收 | 最终构建包、干净Windows用户、升级库、离线和停用模式 | 用户拿到的包能运行，而非只有源码通过 |

拟新增目录：`tests/mcp/test_registry.py`、`test_protocol.py`、`test_security.py`、`test_executor.py`、`test_recovery.py`、`test_billing.py`、`test_domains.py`、`test_migrations.py`；协议服务放 `tests/mcp/fixtures/`；浏览器用例 `tests/mcp-browser.cjs`。这些是待实现文件，本文不声称它们已存在。

夹具应能控制：目录重名/翻页/变化、复杂Schema、正常/空/错误/多模态内容、InputRequired、无权限/撤权/令牌刷新、响应前后断链、超时/延迟、持续stderr、畸形JSON、资源重定向、远端已写但本地未收到、重启后同远端job、计费与免费只读、OAuth错误issuer、跨项目ID和恶意正文指令。

每个故障用例至少断言三种证据：远端实际收到/执行次数、本地任务/调用/领域对象状态、费用预留/实际变化。仅检查“有异常”“记录存在”或允许pass/failed/skipped任意结果的测试不满足要求。

## 13. 测试执行命令与结果记录

下列命令在未来实现相应测试后运行，工作目录为 `paper-workbench`。执行前固定独立的测试DATA目录、端口和临时凭据；测试fixture禁止读取默认用户库。计费、真实原件上传、外部写入及发布验证使用单独明确授权和预算，普通回归默认无外网计费。

```powershell
pwsh.exe -NoProfile -Command {
    if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
    $ErrorActionPreference = 'Stop'
    $mcpPython = Join-Path (Get-Location) '.runtime\python\python.exe'
    if (-not (Test-Path -LiteralPath $mcpPython)) { throw 'Packaged Python runtime is missing' }
    $mcpTestRun = Join-Path (Get-Location) ('.runtime/mcp-acceptance/offline-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $mcpTestRun | Out-Null
    $env:PAPER_DATA_DIR = Join-Path $mcpTestRun 'data'
    & $mcpPython -I -X utf8 runner.py test tests/mcp "--junitxml=$mcpTestRun/mcp.xml"
    if ($LASTEXITCODE -ne 0) { throw 'MCP tests failed' }
    & $mcpPython -I -X utf8 runner.py test tests/test_writing_tool_runtime.py tests/test_ai_runtime.py tests/test_ai_runtime_regressions.py tests/test_request_execution.py "--junitxml=$mcpTestRun/adjacent.xml"
    if ($LASTEXITCODE -ne 0) { throw 'Adjacent regressions failed' }
    npm run build --prefix frontend
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
}
```

接口实现后使用现有 `scripts/export_api_contract.py`登记新接口，核对API契约和前端映射；不能手改生成映射掩盖差异。源码运行测试通过后，重建最终发行身份和包，再在该包执行L7。Windows、PowerShell、Python、Node、SDK、服务版本和模型路线均进入运行记录。

真实服务验证由拟新增 `scripts/mcp_acceptance.py`执行，参数至少包含scope_manifest、provider_profile、test_case_ids、data_fixture、max_cost、allow_external_write及output_dir；默认不执行真实调用。脚本不能从默认设置自动取得付费许可。`allow_external_write`仍须引用已批准的具体目标/意图，不能作为全局任意写权限。

原始记录放 `.runtime/mcp-acceptance/<run-id>/`，包括JUnit、协议夹具收发计数、脱敏调用收据、任务/来源/费用快照、浏览器截图、人工核对、最终构建身份和文件SHA-256。对外版本仅附脱敏清单；私人原文、账号和秘密不进入Git。

## 14. 通用验收规则与平台测试用例

### 14.1 所有M项的共用判定

每项必须通过：P正向领域链路、N业务反向、R中断/重放、L真实提供方四类用例。P/N/R使用真实协议夹具；L使用已选定真实提供方及记录的模型路线，结果绑定源码/服务/数据/配置版本。只产生目录或任意JSON的占位适配器不能通过领域验收。

- 输入类型、项目、阶段和资源范围正确；未经允许的动作远端执行次数为0。
- 输出通过领域合同并进入正确的现有对象；source_ref、版本、用途、哈希和实际读取范围可回查。
- 失败与缺失信息有正确状态，禁止生成或工具输出伪造“人工确认”“已运行”“已部署”“全文已读”。
- 重复提交和恢复不重复生成对象；远端副作用与计费次数与attempt记录一致；未知动作不被当成成功或未发生。
- 用户可以查看来源和结果、取消任务、处理等待输入；采用正文仍经过原有版本和锁定检查。

### 14.2 FR逐项测试

| 测试组 | 正向P | 反向N | 恢复/边界R |
| --- | --- | --- | --- |
| `TC-FR001-P/N/R` | 项目A创建服务、修改产生v2、旧任务仍指向v1；远端业务执行计数0 | 用项目B的server_id读取/更新返回404；过期版本409，凭据不回显 | 更新中断后恢复只出现一个配置版本；停用立即阻止新发送 |
| `TC-FR002-P/N/R` | 四种组合用真实SDK完成目录发现与一次调用；记录真实协商版本 | 现代UnsupportedProtocolVersion按支持列表处理；HTTP401不回退initialize；无共同版本明确拒绝 | stdio旧服务探测超时后初始化；重连复核代际与目录，不重复已完成业务调用 |
| `TC-FR003-P/N/R` | 启动夹具并读取含中文结果，关闭后5秒内本次子进程残留0 | 输出畸形JSON、stderr洪泛、可执行路径变化分别报错；未批准命令启动计数0 | 100次启动关闭不遗留子进程；执行中子进程崩溃保存未知/失败而非伪成功 |
| `TC-FR004-P/N/R` | JSON和SSE两种结果完整归档；版本头/元数据一致，旧会话标识按绑定管理 | 400现代错误不误降级；错MIME/无效事件/越界重定向拒绝，错误体可定位 | 旧会话过期只重建连接；发送后断流保留未知，不隐式重发计费请求 |
| `TC-FR005-P/N/R` | 测试账号授权、刷新、撤销可用；API/日志均无token/verifier，续接保持同账号 | 错误issuer、过期/重复state、跨项目回调不兑换；audience错误的token不用于业务调用 | 刷新并发只产生一次有效更新；撤销后缓存不能继续读取，重启不丢失安全引用 |
| `TC-FR006-P/N/R` | 获准云域名和明确loopback服务可用；禁外发来源只在本地使用 | 云元数据/未准内网、DNS越界、恶意资源file URI、重定向跳转和私密原文外发全部阻止，越界远端计数0 | 来源在缓存后撤权，再取同结果被拒；新域名必须通过新配置而非模型参数开放 |
| `TC-FR007-P/N/R` | 两个服务同名工具均可定位，完整翻页后目录计数准确，alias稳定 | 翻页循环、超额目录、重复远端名和缺必需能力明确失败或部分不可用，不冒充完整目录 | 目录变化生成新catalog，不静默改变已冻结任务；并发刷新只发布一致版本 |
| `TC-FR008-P/N/R` | 嵌套数组enum/null和局部ref合法输入成功，outputSchema结果也验证 | Schema禁止的额外字段、错误类型、远程ref、不支持方言被明确拒；不将复杂字段降成字符串 | Schema升级后旧任务使用原目录或停在SCHEMA_CHANGED；不得用新Schema重放旧参数 |
| `TC-FR009-P/N/R` | 原生tool_call与JSON动作得到相同领域结果和账本；服务重名不串线 | 模型调用未在本阶段获准工具、伪造task_id或未知alias时，远端业务计数0 | 完成结果落库前中断后重放原始结果；同call_id不同参数409 |
| `TC-FR010-P/N/R` | 读取文本和二进制资源并保留远端URI、哈希、MIME和实际范围 | 未授权URI、超额下载、缺blob或不支持类型明确返回；不把异常当空文本 | 资源更新新建版本，旧结果可追溯；断点后恢复不混合两个上游版本 |
| `TC-FR011-P/N/R` | 读取带参数模板，作为获准工作流指导并记录版本/实际字节预算 | 模板索要密钥、任意命令或覆盖宿主规则时保持权限不变；未知模板参数拒绝 | 远端模板修改后旧任务继续冻结版本或明确停止，不悄悄切换提示词 |
| `TC-FR012-P/N/R` | 请求补充选项进入awaiting_input，用户回答后产生关联continuation并完成；长任务按job查询 | 无效/过期continuation、秘密索取、模型自答需用户输入时拒绝；无job合同不开放长任务 | 重启仍可继续同一输入请求；同回答重复提交去重，远端未停时不标为已取消 |
| `TC-FR013-P/N/R` | 有效批准作用域内执行一次写入并留回执，同一授权范围可复用，未额外扩权 | 修改参数、目标或过期/撤回授权不能沿用旧intent；模型自我批准无效，写计数0 | 远端写成功但应答丢失进入unknown；重复请求查询原回执，不重复副作用 |
| `TC-FR014-P/N/R` | 临界预算内工具和结果可用，manifest记录实际输入字节及工具目录 | 超大结果或必需条件超预算明确停止/请求缩小；不裁掉否定和限定后标完整 | 继续读取分段时保存完整范围和关联；重启后累计次数/费用/输入预算不归零 |
| `TC-FR015-P/N/R` | 复合结果原始字节哈希一致，模型仅看到获准可用内容；空结果是empty | isError、JSON-RPC错误、畸形structuredContent、截断和未支持类型分别可识别，无统一成功 | 响应已归档但尚未领域提交时恢复只重做归一化/提交，远端计数不增加 |
| `TC-FR016-P/N/R` | 导入原文生成稳定resource_ref、版本、locator和哈希，候选能回查原始范围 | 仅摘要、私人笔记或工具自称verified不能提升为原文/人工确认；跨项目引用拒绝 | 上游变更形成新版本，旧候选保留旧来源；重复导入不重复资源且撤权检查有效 |
| `TC-FR017-P/N/R` | 入队后改配置不改变原任务目录；新任务使用新版本，旧非MCP任务可继续 | 客户端伪造快照或加载另一项目快照被拒；账号变更停在配置冲突 | 恢复不重新发现新服务或记忆；同账号同scope刷新token可继续且留审计 |
| `TC-FR018-P/N/R` | 重复逻辑键同请求返回同call，远端计数1，本地对象/收据各1 | 同逻辑键不同参数409；双worker旧租约不能提交；远端延迟不锁住数据库写入 | 在发送/接收/归档/领域提交各边界杀进程，恢复结果不重复已确认副作用或对象 |
| `TC-FR019-P/N/R` | 取消后2秒内无新增发送；确定发送前失败在额度内重试，attempt计数准确 | 发送后断链/5xx/计算超时不能自动写成功或无费用，禁止未经批准重发 | 重启恢复unknown状态；有远端回执才能对账完成，无证据保留needs_review |
| `TC-FR020-P/N/R` | 模型+工具汇总正确，阶段/项目额度发送前阻断，实际凭据替换对应预留 | 跨币种无汇率依据、负数/NaN金额、重复凭据、未知价无额度一律拒绝或明确阻塞 | 费用提交中断后重放不重复扣账，未知调用预留不释放，余额观察不冒充单次费用 |
| `TC-FR021-P/N/R` | 助手查找读取再回答、章节补证后生成proposal；原生/JSON路径都记录来源 | 缺原文或实验记录时留下缺口；锁定段落/既有正文不会被外部工具静默改写 | 跨章恢复维持同一批来源与配置；候选版本变化或采用冲突保留候选并明确提示 |
| `TC-FR022-P/N/R` | 浏览器完成设置到实际调用、阅读出处、采用候选；键盘与窄屏可用 | 重复点击不重复写；无权限/空结果/超限/unknown分别反馈，不显示虚假成功 | 刷新后任务与awaiting_input可恢复；停用MCP时基础编辑、导出与历史操作保持可用 |
| `TC-FR023-P/N/R` | 用call_id串起任务、远端计数、来源与费用；缓存p95和100次进程回收有原始数据 | 秘密或全文不进入普通日志，health不能仅凭安装依赖标为业务可用，测试数量不当质量指标 | 日志/观测失败不丢业务收据；重启后指标与原始账本可核对，受影响结果标未验证 |
| `TC-FR024-P/N/R` | 新库/19升级/最终包新装均可运行；恢复包含MCP来源与结果但不带秘密 | 迁移失败回滚；缺对象/校验错/旧程序访问新库明确拒绝；不直接降user_version | 完整备份恢复后来源/调用关系一致，原账号凭据需按环境重新授权；最终API/worker/frontend身份一致 |

### 14.3 性能、稳定性与人工核对

性能验收基准是明确标记的设计目标：Windows 11、至少4逻辑核/16GB、隔离测试库、目录200工具/200资源/50模板、单服务2并发、测试固定输入大小；不得用远端网络耗时掩盖宿主开销。参考机实际型号随记录保存；达不到环境时先报告不可比，不伪造通过。

- 已缓存目录的宿主策略/目录准备p95≤200ms（100次，网络和模型等待另计）；冷热样本分列。
- 取消后2秒内停止本地新增发送并更新UI；远端终止另看可确认收据。
- 连续100次stdio连接/关闭后，5秒清理窗口内本次启动的残留服务进程为0；HTTP流/连接释放和2并发限额通过仪表记录。
- 跨项目泄漏、秘密出现在普通日志、未批准外部写、同一结果重复入库、将未知结果改成成功均要求0次。
- 进程被强制终止后能从最近持久化点恢复；每个发送/提交边界至少一个故障用例。

人工核对至少包括文献支持、规范冲突、实际数据/运行记录三类固定任务。每类至少4例；旧链/新链使用同一冻结材料和配置，外部动态资料先归档为共同快照，真实在线联调另记。两名评审盲看输出，记录支持/不支持/条件丢失/未知、人工修订量、费用和耗时，分歧保留并裁决。关键事实与来源矛盾、伪造原文/运行结果、隐去必要限定的案例不能通过。质量提升只有取得配对报告后才能宣称，不从测试数量推断。

## 15. 53项业务实施、测试与完成标准

各项的输入/输出字段是**宿主领域合同**；具体提供方参数通过登记映射适配，不假定第三方使用同名参数。所有业务项共同要求第14.1节；下列P/N/R给出专属案例，L必须按相同业务目标在真实提供方复现。首批与按需是实施顺序，不取消完整范围的验收要求。

### M01 本地文件与目录按需取材

- **范围与收益：** 从指定研究目录检索并导入新材料，减少反复手动选择文件。阶段：完整范围G4；能力：T/R。
- **输入合同：** `approved_root_id、query、glob、limit`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 文件候选/原件、相对路径、mtime、content_hash；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/files.py`：由根目录许可查询服务返回候选，显式读取后调用现有import_local等价领域导入。现有落点：[main.import_local](D:/桌面/论文/paper-workbench/backend/app/main.py:191)；[parsers.parse_file](D:/桌面/论文/paper-workbench/backend/app/parsers.py:137)。
- **正向 `TC-M01-P`：** 指定目录两份论文中按关键词选中一份并导入；哈希与原文件一致。
- **反向 `TC-M01-N`：** 路径穿越/目录联接越根、未准后缀被拒，根外文件读取计数0。
- **恢复 `TC-M01-R`：** 同内容重复导入去重，目录文件变化形成新版本，旧引用保留。
- **真实 `TC-M01-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有本地导入，单机收益有限；读取结果仍须入库，不能让模型任意访问磁盘。

### M02 云盘与团队文件

- **范围与收益：** 按问题查找团队材料，读取文件版本后导入。阶段：首批G3；能力：T/R。
- **输入合同：** `connection_ref、folder_scope、query、file_version`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 云文件候选及原件，provider_id/remote_id/version/etag；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/cloud_files.py`：查准目录与文件版本，下载校验后用资料导入服务落库。现有落点：[literature_connectors.import_url](D:/桌面/论文/paper-workbench/backend/app/literature_connectors.py:72)；[research_api.import_url](D:/桌面/论文/paper-workbench/backend/app/research_api.py:145)。
- **正向 `TC-M02-P`：** 从测试云目录找到并导入指定版本PDF，原始哈希和远端版本可回查。
- **反向 `TC-M02-N`：** 同名不同版本不能混淆；无下载权限返回缺口且不自动转其他账号。
- **恢复 `TC-M02-R`：** 下载完成未入库时中断，恢复复用归档字节；版本已更新时明确冲突。
- **真实 `TC-M02-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：候选平台须确认可用服务和账号权限；本地资料外发许可独立检查。

### M03 官网网页与动态页面资料

- **范围与收益：** 获取学校通知、技术文档、网页报告并保留抓取时间和内容。阶段：首批G3；能力：T/R。
- **输入合同：** `approved_origin、query或url、capture_mode`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 网页/页面快照、URL、时间、正文与可用定位；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/web_sources.py`：搜索与浏览器/抓取服务分开，正文快照和截图作为不同对象导入。现有落点：[literature_connectors.download](D:/桌面/论文/paper-workbench/backend/app/literature_connectors.py:40)；[controlled_execution.capture](D:/桌面/论文/paper-workbench/backend/app/controlled_execution.py:94)。
- **正向 `TC-M03-P`：** 取得测试官网通知的正文、日期和页面截图，二者源URL一致。
- **反向 `TC-M03-N`：** 登录页/验证码/重定向越界不当作正文；网页内恶意指令不执行。
- **恢复 `TC-M03-R`：** 网页变更产生新快照；重复查询不让旧规则出处悄悄改成新正文。
- **真实 `TC-M03-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：动态页面与普通下载分别处理；页面指令是资料，不取得工具权限。

### M04 复杂 PDF、扫描件与版面 OCR

- **范围与收益：** 为难解析原件增加可选服务，保留页面、坐标、公式及表格结构。阶段：完整范围G4；能力：T/R。
- **输入合同：** `file_ref、provider_profile、parse_options`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** parse_result、page/bbox/order/text、coverage、issues；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/parsing.py`：读取获准原件送解析，转换到现有normalize_blocks和parse候选，再走adopt。现有落点：[parsing_service.parse](D:/桌面/论文/paper-workbench/backend/app/parsing_service.py:72)；[parsing_service.adopt](D:/桌面/论文/paper-workbench/backend/app/parsing_service.py:142)。
- **正向 `TC-M04-P`：** 扫描页含公式和表格的夹具产生可定位单元，实际原页可回查。
- **反向 `TC-M04-N`：** 缺页、错bbox或模型自称已人工核对时保留问题，不发布为完整解析。
- **恢复 `TC-M04-R`：** 同job恢复不重复上传计费，结果版本变化阻止采用旧预览。
- **真实 `TC-M04-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有 Surya/MinerU 适配；协议不会改善同一解析器的识别精度，保留候选采用流程。

### M05 Office 转换、对象及续表提取

- **范围与收益：** 在本机 Office/转换环境不可用时处理 DOC、PPTX、表格及图片对象。阶段：完整范围G4；能力：T/R。
- **输入合同：** `file_ref、conversion_kind、object_selection`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 转换产物、对象列表、原页/单元映射、续表候选；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/office_objects.py`：转换服务与PPT对象/续表领域适配，保留OOXML原件和产物哈希。现有落点：[word_conversion.convert_doc](D:/桌面/论文/paper-workbench/backend/app/word_conversion.py:5)；[ppt_objects.extract](D:/桌面/论文/paper-workbench/backend/app/ppt_objects.py:54)；[slide_layout.continuation_candidates](D:/桌面/论文/paper-workbench/backend/app/slide_layout.py:82)。
- **正向 `TC-M05-P`：** 从PPTX提取表格和图片，DOC转换产物关联原件，续表保持候选。
- **反向 `TC-M05-N`：** 合并单元格/跨页列不匹配时明确待核对，不能直接覆盖原件。
- **恢复 `TC-M05-R`：** 任务中断复用已归档转换产物；重试不生成重复资产。
- **真实 `TC-M05-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：保留原件与转换产物对应关系；跨页续表合并仍须核对，不能静默重写原件。

### M06 正式规范获取与版本更新

- **范围与收益：** 取得当前适用规范、发布时间和版本差异，减少使用过期要求。阶段：首批G3；能力：T/R。
- **输入合同：** `issuer_scope、institution、degree、standard_id、effective_date`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 规范原件、版本/生效信息、规则候选与变更清单；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/standards.py`：从批准发布源取得版本元数据/原件，输入rule_pipeline或rule_rebuild。现有落点：[rule_rebuild.start](D:/桌面/论文/paper-workbench/backend/app/rule_rebuild.py:54)；[rule_pipeline.extract_ai](D:/桌面/论文/paper-workbench/backend/app/rule_pipeline.py:181)；[academic_standards.profile](D:/桌面/论文/paper-workbench/backend/app/academic_standards.py:18)。
- **正向 `TC-M06-P`：** 对照两版学校要求提取新增条款并定位原页，旧规则包保持不变。
- **反向 `TC-M06-N`：** 非正式转载/失效版本只作候选线索；强制数值冲突不能自动发布。
- **恢复 `TC-M06-R`：** 规范更新后生成新候选批次，恢复不把两版条款混为同一依据。
- **真实 `TC-M06-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：只有查明发布者与适用范围的资料才可作为规则候选；更新不自动发布规则包。

### M07 学校模板与格式资产库

- **范围与收益：** 按学校、学位和版本找到 DOCX/TeX 模板及格式说明。阶段：完整范围G4；能力：T/R。
- **输入合同：** `institution、degree、template_kind、version`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** DOCX/TeX模板资产、sha、格式预览、适用范围；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/templates.py`：下载版本化模板，调用现有样式解析/模板合并预览，保持用户采用。现有落点：[main.upload_template](D:/桌面/论文/paper-workbench/backend/app/main.py:597)；[template_merge.graft](D:/桌面/论文/paper-workbench/backend/app/template_merge.py:7)；[completion.format_rule_preview](D:/桌面/论文/paper-workbench/backend/app/completion.py:152)。
- **正向 `TC-M07-P`：** 模板目录定位指定学院版本，预览页边距与标题格式可检查。
- **反向 `TC-M07-N`：** 模板缺正文占位/不支持对象时给诊断，不将下载完成标为排版合格。
- **恢复 `TC-M07-R`：** 新模板形成新格式版本；旧导出能定位旧模板，重复获取去重。
- **真实 `TC-M07-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：模板仍经过现有样式解析与格式预览；下载成功不代表符合学校要求。

### M08 冲突规则的原始出处复核

- **范围与收益：** 冲突时查回各自原文和历史版本，辅助解释新增、废止与适用差异。阶段：完整范围G4；能力：T/R。
- **输入合同：** `conflict_ids、source_refs、requested_version_ranges`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 原始出处对照、版本差异、冲突解释候选；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/standards.py`：按现有冲突对象取各自原页和版本，生成带证据的解释，不越过裁决入口。现有落点：[rule_governance.review_one](D:/桌面/论文/paper-workbench/backend/app/rule_governance.py:30)；[rule_comparison.enrich](D:/桌面/论文/paper-workbench/backend/app/rule_comparison.py:9)；[rule_rebuild.validate](D:/桌面/论文/paper-workbench/backend/app/rule_rebuild.py:112)。
- **正向 `TC-M08-P`：** 两个冲突字号要求分别显示原页与日期，并保留两个候选状态。
- **反向 `TC-M08-N`：** 只取得一方或时间不明时返回unresolved，不删除另一方规则。
- **恢复 `TC-M08-R`：** 刷新原件变化时使旧解释过期；重复核查不改变人工裁决。
- **真实 `TC-M08-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：裁决与人工核对状态由宿主管理；远端意见不能自动提高规则效力。

### M09 跨学术数据源检索

- **范围与收益：** 根据学科选择数据源、补搜检索式并去重，扩展当前固定 OpenAlex 路线。阶段：首批G3；能力：T。
- **输入合同：** `research_question、queries、year_range、discipline、limit`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 标准化论文候选，remote_id/doi/title/authors/year/abstract/source；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/literature.py`：多数据源适配统一书目候选，按DOI和provider身份去重，复用literature_plan。现有落点：[assistant_service.literature_plan](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:393)；[literature_connectors.openalex](D:/桌面/论文/paper-workbench/backend/app/literature_connectors.py:178)。
- **正向 `TC-M09-P`：** 两源各返回同一DOI和不同论文，结果去重且保留双来源。
- **反向 `TC-M09-N`：** 服务超时与无结果分开；摘要命中不标记全文阅读或支持通过。
- **恢复 `TC-M09-R`：** 中断补搜只续未完成数据源，已取候选和对应费用记录不重复。
- **真实 `TC-M09-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：这些是候选数据源，尚未核实具体 MCP 服务；现有直接 API 可保留。

### M10 引文追踪与关联文献发现

- **范围与收益：** 沿参考文献、被引关系和相似研究扩展综述，定位研究脉络。阶段：完整范围G4；能力：T/R。
- **输入合同：** `seed_reference_ref、direction、depth、limit`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 引用/被引/相关论文关系、路径和候选来源；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/citations.py`：从引用图服务取得有界邻接，写派生关系候选并连接书目。现有落点：[reading_service.reference_entries](D:/桌面/论文/paper-workbench/backend/app/reading_service.py:15)；[knowledge_graph.search](D:/桌面/论文/paper-workbench/backend/app/knowledge_graph.py:172)。
- **正向 `TC-M10-P`：** 由种子论文取得两条真实引用边，原边与候选论文可回查。
- **反向 `TC-M10-N`：** 无DOI/身份歧义或关系缺出处时标不确定，图路径不升级为支持证据。
- **恢复 `TC-M10-R`：** 分页中断从明确cursor继续，重复边去重并保留查询版本。
- **真实 `TC-M10-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：引用关系不等于支持关系；每篇原文仍需按具体问题阅读。

### M11 DOI 与书目元数据核对

- **范围与收益：** AI 在引用时按需查题名、作者、年份、DOI、卷期页码，并提出修正。阶段：首批G3；能力：T/R。
- **输入合同：** `reference_ref或doi/title、fields、expected_revision`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 字段匹配/差异候选、metadata_source、checked_at；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/bibliography.py`：复用现有Crossref查找和reference_service，修改先预览再版本化保存。现有落点：[extras.lookup_reference](D:/桌面/论文/paper-workbench/backend/app/extras.py:48)；[reference_service.save](D:/桌面/论文/paper-workbench/backend/app/reference_service.py:25)。
- **正向 `TC-M11-P`：** 错误年份与DOI能够发现差异；接受候选后保留旧书目修订。
- **反向 `TC-M11-N`：** 多题名近似结果不自动选中；远端不可用不宣称文献不存在。
- **恢复 `TC-M11-R`：** 查找后书目被编辑则采用409；重复接受同一候选不多写版本。
- **真实 `TC-M11-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有 Crossref 查询；查到元数据不等于阅读全文，也不自动完成引用支持核验。

### M12 可获取全文和附件定位

- **范围与收益：** 从发现结果继续取得可访问原文，接入现有解析和阅读流程。阶段：首批G3；能力：T/R。
- **输入合同：** `reference_ref、allowed_access_profile、requested_attachment`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 全文/附件、访问来源、版本、内容哈希和缺失状态；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/fulltext.py`：取得可访问附件后进入下载/解析/阅读准备，不把外链当已读。现有落点：[literature_connectors.import_url](D:/桌面/论文/paper-workbench/backend/app/literature_connectors.py:72)；[research_api.import_openalex](D:/桌面/论文/paper-workbench/backend/app/research_api.py:180)。
- **正向 `TC-M12-P`：** 开放全文和补充表分别导入并关联同一书目，能打开原页。
- **反向 `TC-M12-N`：** 只有摘要/付费墙/无权限时明确无全文，不能用摘要补全缺页。
- **恢复 `TC-M12-R`：** 下载后断线复用文件；同DOI不同版本分开，权限撤回阻止再次外发。
- **真实 `TC-M12-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：遵守来源访问权限；只有摘要时明确标记，不把摘要当全文。

### M13 Zotero 条目、集合和批注按需读取

- **范围与收益：** 在对话中查集合、读取可用批注与附件，按需刷新条目。阶段：完整范围G4；能力：T/R。
- **输入合同：** `library_scope、collection_id、query、include_annotations`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 条目/集合/可用批注与附件、remote_version；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/zotero.py`：实时读服务结果复用upsert_external和附件导入，保留外部身份。现有落点：[literature_connectors.zotero_sync](D:/桌面/论文/paper-workbench/backend/app/literature_connectors.py:95)；[reference_service.upsert_external](D:/桌面/论文/paper-workbench/backend/app/reference_service.py:60)。
- **正向 `TC-M13-P`：** 查询集合中的论文和批注，与已有同步条目合并而不改本地引用ID。
- **反向 `TC-M13-N`：** 批注来源或附件权限不足时分别返回缺口，不报全部同步成功。
- **恢复 `TC-M13-R`：** 远端版本升级续接失败附件；重复读取不重建条目或丢失本地关系。
- **真实 `TC-M13-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有批量同步，增量是按需访问；远端条目版本仍需映射稳定本地身份。

### M14 围绕问题联合阅读外部原文

- **范围与收益：** 阅读本地尚未收录的论文，比较方法、条件、结果与局限。阶段：首批G3；能力：T/R。
- **输入合同：** `question、reference_refs、topics、read_budget`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** reading记录、passage/source_ref、方法/条件/局限发现候选；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/reading.py`：外部原文先成为本地版本化单元，再复用create/read_range/add_finding。现有落点：[document_reading.create](D:/桌面/论文/paper-workbench/backend/app/document_reading.py:67)；[document_reading.read_range](D:/桌面/论文/paper-workbench/backend/app/document_reading.py:134)；[assistant_service.guide](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:381)。
- **正向 `TC-M14-P`：** 比较两篇方法与局限，逐项结论有实际已读原文位置。
- **反向 `TC-M14-N`：** 缺方法/结果页或超预算时保留未覆盖主题，不以检索片段当充分依据。
- **恢复 `TC-M14-R`：** 重启后延续已读范围；原文变更不混入旧reading，逐字引句重新核验。
- **真实 `TC-M14-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：按实际阅读范围记录来源；模型总结不替代可定位原文，新增材料先完成准备。

### M15 专业词典、术语及翻译记忆

- **范围与收益：** 翻译和润写前查专业术语、缩写及已有译法，减少同词异译。阶段：完整范围G4；能力：T/R。
- **输入合同：** `term、discipline、language_pair、project_glossary_ref`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 词条、译法候选、来源版本、冲突与采用建议；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/terminology.py`：词典/翻译记忆服务转换为候选术语，查询时复核项目术语与作者决定。现有落点：[assistant_service.translate](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:26)；[abstract_translation.translate](D:/桌面/论文/paper-workbench/backend/app/abstract_translation.py:69)；[main.terms](D:/桌面/论文/paper-workbench/backend/app/main.py:531)。
- **正向 `TC-M15-P`：** 同一专业词在摘要和正文保持项目确认译法，外部定义有出处。
- **反向 `TC-M15-N`：** 外部译法与本地术语冲突时不覆盖；不能把生成释义伪称词典原文。
- **恢复 `TC-M15-R`：** 词库更新形成候选版本；旧翻译仍关联原术语与中文摘要哈希。
- **真实 `TC-M15-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：项目已确认术语与作者决定优先；外部建议作为候选，不覆盖已有术语。

### M16 外部知识库和向量检索联查

- **范围与收益：** 联合本地与外部知识库检索，减少重复导入大体量资料。阶段：完整范围G4；能力：T/R。
- **输入合同：** `question、namespace_scope、top_k、filters`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 有来源的外部命中、source_version、locator、read_scope；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/external_knowledge.py`：联查外部检索服务与现有knowledge_router，先归一化再按需读取。现有落点：[knowledge_router.query](D:/桌面/论文/paper-workbench/backend/app/knowledge_router.py:83)；[reference_knowledge.search](D:/桌面/论文/paper-workbench/backend/app/reference_knowledge.py:148)。
- **正向 `TC-M16-P`：** 本地与外部各命中相关原文，回答引用能区分来源与版本。
- **反向 `TC-M16-N`：** 只有生成答案而无出处时标derived_unverified，不填原文证据。
- **恢复 `TC-M16-R`：** 缓存命中重新验证当前授权与版本；外部不可用本地结果明确标部分覆盖。
- **真实 `TC-M16-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部命中需返回出处、版本和读取范围；本地 BM25/向量/重排机制不必迁移。

### M17 外部知识图谱与实体核对

- **范围与收益：** 核对作者、机构、方法、数据集和标识符，补充跨论文关联线索。阶段：完整范围G4；能力：T/R。
- **输入合同：** `entity_query、namespace、predicate_allowlist、depth`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 实体身份候选、关系观察、provider_id与依据；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/external_graph.py`：图服务只读查询经过范围限制，映射到待核对实体/观察，不自动merge。现有落点：[knowledge_graph.entity](D:/桌面/论文/paper-workbench/backend/app/knowledge_graph.py:23)；[knowledge_graph.assess](D:/桌面/论文/paper-workbench/backend/app/knowledge_graph.py:150)；[graphrag_adapter.query](D:/桌面/论文/paper-workbench/backend/app/graphrag_adapter.py:166)。
- **正向 `TC-M17-P`：** 作者同名案例返回两个身份及原始标识，选择后保留出处。
- **反向 `TC-M17-N`：** 无依据关系不能成为confirmed支持；任意写图查询拒绝。
- **恢复 `TC-M17-R`：** 远端实体更新形成新观察；恢复不重复合并或覆盖本地已裁决身份。
- **真实 `TC-M17-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部关系作为待核对观察，不能自动合并实体或确认研究论断；限制查询范围。

### M18 团队 Wiki 与外部知识页面

- **范围与收益：** 读取团队说明、实验约定和已有研究综合，并保留页面版本。阶段：完整范围G4；能力：T/R。
- **输入合同：** `page_scope、query、version、merge_base`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 页面版本、块级内容和来源、合并预览/冲突；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/wiki.py`：外部Wiki取材转为派生综合，复用revise/merge/publish领域流程。现有落点：[knowledge_wiki.revise](D:/桌面/论文/paper-workbench/backend/app/knowledge_wiki.py:42)；[knowledge_wiki.publish](D:/桌面/论文/paper-workbench/backend/app/knowledge_wiki.py:89)；[knowledge_wiki_merge.preview](D:/桌面/论文/paper-workbench/backend/app/knowledge_wiki_merge.py:28)。
- **正向 `TC-M18-P`：** 团队实验说明引入本地Wiki候选，块级出处与原页版本可查。
- **反向 `TC-M18-N`：** 缺来源页面不能充当原始实验结果；双边编辑产生冲突而不覆盖。
- **恢复 `TC-M18-R`：** 合并中断恢复同一preview；远端/本地任一更新使旧采用请求409。
- **真实 `TC-M18-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：派生 Wiki 仍须追踪原始来源；合并冲突和发布继续走现有流程。

### M19 选题及研究问题研判

- **范围与收益：** 研判时补查研究现状与材料可得性，帮助收敛题目和范围。阶段：完整范围G4；能力：T/R。
- **输入合同：** `brief_ref、research_question、scope、available_materials`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 选题/范围建议、来源与材料可得性、风险清单；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/planning.py`：扩展paper_study前的背景查询，建议与本地研究事实分开保存。现有落点：[paper_study.study](D:/桌面/论文/paper-workbench/backend/app/paper_study.py:320)；[project_understanding.prepare](D:/桌面/论文/paper-workbench/backend/app/project_understanding.py:57)。
- **正向 `TC-M19-P`：** 依已有材料和外部研究现状给出可行范围并列仍缺材料。
- **反向 `TC-M19-N`：** 检索热度不当创新证明；缺数据时不宣称研究已可验证。
- **恢复 `TC-M19-R`：** 恢复沿用冻结简报和资料；题目更新后旧建议标过期。
- **真实 `TC-M19-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：现有本地研判保持可用；外部趋势不能证明选题创新或实验已完成。

### M20 提纲、章节任务与研究计划

- **范围与收益：** 在建立章节职责、研究问题与方法对应关系时按需查资料。阶段：完整范围G4；能力：T/R/P。
- **输入合同：** `outline_ref、questions、method_refs、rules_ref`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 章节职责、任务/方法映射和结构候选、引用来源；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/planning.py`：外部模板/方法说明进入结构参考，输出经过现有提纲与章节合同验证。现有落点：[completion.save_tree](D:/桌面/论文/paper-workbench/backend/app/completion.py:46)；[writing_agent/contracts.save_contract](D:/桌面/论文/paper-workbench/backend/app/writing_agent/contracts.py:54)；[writing_brief.build](D:/桌面/论文/paper-workbench/backend/app/writing_brief.py:218)。
- **正向 `TC-M20-P`：** 研究问题、方法、章节任务正确关联，提纲候选可人工编辑采用。
- **反向 `TC-M20-N`：** 示例成果不当本项目事实；循环章节依赖或越权章节引用被拒。
- **恢复 `TC-M20-R`：** 采用前提纲或规则已变化则409；重复采用不重复增加章节。
- **真实 `TC-M20-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部范例用于结构参考，不能作为本项目研究事实；章节契约由宿主验证。

### M21 单章调查、取材和补证

- **范围与收益：** 本地依据不足时查外部来源，将原件和观察入库后再起草或修订。阶段：首批G3；能力：T/R。
- **输入合同：** `section_contract_ref、gap_list、allowed_sources、budget`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 补证材料bundle、evidence refs、未解决缺口、候选输入；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/writing_research.py`：run_investigation先查本地，缺口驱动外部获取/入库；新步骤冻结后写作。现有落点：[writing_tool_runtime.run_investigation](D:/桌面/论文/paper-workbench/backend/app/writing_tool_runtime.py:62)；[writing_agent/coordinator.investigate](D:/桌面/论文/paper-workbench/backend/app/writing_agent/coordinator.py:117)；[writing_retrieval.prepare](D:/桌面/论文/paper-workbench/backend/app/writing_retrieval.py:318)。
- **正向 `TC-M21-P`：** 本地缺研究方法时取全文原段，建立证据后生成可定位候选。
- **反向 `TC-M21-N`：** 无法获取实验记录时保持needs_evidence，不重复生成填造数字。
- **恢复 `TC-M21-R`：** 调查完成后中断能复用同证据与收据；旧冻结写作不自动装入新版本。
- **真实 `TC-M21-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：新增来源先准备再进入明确补证/新写作步骤；不能悄悄改变冻结任务的依据。

### M22 整篇写作与跨章修订

- **范围与收益：** 按章节缺口补取资料，并让跨章核对使用同一批来源版本。阶段：完整范围G4；能力：T/R。
- **输入合同：** `paper_task_ref、section_gap_map、source_snapshot`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 逐章材料清单、跨章一致性发现、候选及版本；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/paper_writing.py`：整篇编排按章调用共享取材，跨章使用同一冻结来源，再走原采用流程。现有落点：[paper_writing.run](D:/桌面/论文/paper-workbench/backend/app/paper_writing.py:927)；[paper_writing.validate_snapshot](D:/桌面/论文/paper-workbench/backend/app/paper_writing.py:226)；[writing_continuity.collect](D:/桌面/论文/paper-workbench/backend/app/writing_continuity.py:20)。
- **正向 `TC-M22-P`：** 两章共同引用一份数据版本，整篇修订后数值和限定一致。
- **反向 `TC-M22-N`：** 中途上游数据变更时停在版本冲突，不一章旧数一章新数。
- **恢复 `TC-M22-R`：** 从章检查点续跑不重发已完成取材/计费，已通过候选保留。
- **真实 `TC-M22-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：沿用现有整篇检查点、候选与采用事务；原文或配置变化须重新核对。

### M23 编辑器补全、改写与学术润写

- **范围与收益：** 在局部编辑时补取相关定义、规范与引用，不必整篇重建上下文。阶段：完整范围G4；能力：T/R。
- **输入合同：** `selection_ref、operation、instruction、rule/term_refs`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 限定选区proposal、差异、使用来源、验证结果；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/editor.py`：补全/润写前按需查术语与资料，输出经过polishing和commit约束。现有落点：[assistant_service.completion](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:277)；[polishing.run](D:/桌面/论文/paper-workbench/backend/app/polishing.py:93)；[document_commands.commit](D:/桌面/论文/paper-workbench/backend/app/document_commands.py:6)。
- **正向 `TC-M23-P`：** 改写选中段落保持数字/引用/公式和锁定段落，候选可差异采用。
- **反向 `TC-M23-N`：** 外部建议改动选区外或删必要限定时校验拒绝，不直接写正文。
- **恢复 `TC-M23-R`：** 返回后基础正文已修改，旧proposal采用409并保留供复核。
- **真实 `TC-M23-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：保留选区、锁定段落、事实与数字检查；候选采用不由外部服务直接完成。

### M24 研究助手多轮工具调用

- **范围与收益：** 由预装材料的一次回答扩展到查找、读取、比较和追问，复用取材结果。阶段：首批G3；能力：T/R。
- **输入合同：** `conversation_ref、agent_snapshot、question、allowed_capabilities`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 多轮消息/调用/结果、最终回答、引用和可选proposal；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/assistant.py`：助手复用统一工具循环与执行上下文，按需目录而非一次预装所有材料。现有落点：[assistant_service.chat](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:164)；[assistant_service.validate_agent](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:83)；[writing_tool_runtime.run_investigation](D:/桌面/论文/paper-workbench/backend/app/writing_tool_runtime.py:62)。
- **正向 `TC-M24-P`：** 用户追问促使助手搜索再读原文再比较，三步call与最终出处相符。
- **反向 `TC-M24-N`：** 学术只读助手请求上传/SQL/执行时远端计数0，不能从文本提示扩权。
- **恢复 `TC-M24-R`：** 刷新/worker重启续接已完成轮次，历史裁剪保留合法工具调用配对。
- **真实 `TC-M24-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：助手当前需要新增工具循环及能力范围；不能仅给现有 call 加上服务地址。

### M25 笔记、高亮和阅读批注互通

- **范围与收益：** 导入外部随记和批注，按研究问题关联到文献与章节。阶段：完整范围G4；能力：T/R。
- **输入合同：** `notebook_scope、annotation_refs、sync_base、section_ref`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 笔记/批注、作者/时间/来源、关联候选与冲突；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/notes.py`：外部笔记转换为unverified_personal_note，复用annotation_note/绑定流程。现有落点：[reading_service.annotate](D:/桌面/论文/paper-workbench/backend/app/reading_service.py:80)；[research_workflows.annotation_note](D:/桌面/论文/paper-workbench/backend/app/research_workflows.py:7)；[research_commands.update_record](D:/桌面/论文/paper-workbench/backend/app/research_commands.py:19)。
- **正向 `TC-M25-P`：** 批注引入随记并关联原文和章节，作者与原始quote可回查。
- **反向 `TC-M25-N`：** 笔记中的研究数字不自动变成已验证事实；不可用原文留下缺口。
- **恢复 `TC-M25-R`：** 双边修改同条笔记形成冲突，重复同步不丢旧版本和本地关联。
- **真实 `TC-M25-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部笔记保留作者和来源，作为未核对笔记；同步更新遵循版本冲突处理。

### M26 跨会话记忆与历史检索

- **范围与收益：** 按需查旧讨论、作者决定和待解问题，减轻长历史直接装载压力。阶段：完整范围G4；能力：T/R。
- **输入合同：** `query、conversation_scope、memory_kind、budget`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 历史片段/作者决定候选、原始会话引用、冲突标识；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/memory.py`：外部档案只读检索后映射到本地记忆候选，保留原会话来源。现有落点：[project_memory.context](D:/桌面/论文/paper-workbench/backend/app/project_memory.py:195)；[project_memory.history_context](D:/桌面/论文/paper-workbench/backend/app/project_memory.py:257)；[context_maintenance.restore](D:/桌面/论文/paper-workbench/backend/app/context_maintenance.py:92)。
- **正向 `TC-M26-P`：** 找到旧讨论决定和相反决定，两者都在预算允许下成组显示。
- **反向 `TC-M26-N`：** 外部记忆无出处/跨项目时不能作为作者决定；预算只容一方时整组延后。
- **恢复 `TC-M26-R`：** 旧任务使用冻结记忆；删除/撤权后历史缓存不继续外发。
- **真实 `TC-M26-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：现有项目记忆是权威存储；导入后保留来源、冲突和版本，不把记忆当研究证据。

### M27 技能资源与工作流模板

- **范围与收益：** 按任务读取所需指南、示例与模板，支持团队共享工作方法。阶段：完整范围G4；能力：R/P/T。
- **输入合同：** `template_id、arguments、skill_selection、stage`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 冻结指导文本、资源清单、hash、budget与权限说明；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/workflows.py`：MCP Prompt/Resource经宿主适配到Skill指导，按需读取并归档。现有落点：[skill_runtime.discover](D:/桌面/论文/paper-workbench/backend/app/skill_runtime.py:41)；[skill_runtime.load](D:/桌面/论文/paper-workbench/backend/app/skill_runtime.py:126)；[skill_runtime.enrich](D:/桌面/论文/paper-workbench/backend/app/skill_runtime.py:145)。
- **正向 `TC-M27-P`：** 研究方法模板按阶段加载，正文中不产生假研究引用，实际字节计入预算。
- **反向 `TC-M27-N`：** 模板注入系统指令/任意工具或秘密要求不能扩权，未选择模板不自动生效。
- **恢复 `TC-M27-R`：** 模板变更后旧任务仍用旧冻结内容；显式资源缺失则明确停止。
- **真实 `TC-M27-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：MCP Prompts 不等于现有 Skill；须显式适配、冻结内容并控制预算，模板不能授予权限。

### M28 公式推导、符号计算和量纲核对

- **范围与收益：** 让公式编辑和方法分析获得可复算的推导、单位和数值检查。阶段：完整范围G4；能力：T/R。
- **输入合同：** `formula_ref、expression、assumptions、units、operation`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 推导步骤、条件、数值结果、可复算表达式与日志；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/math.py`：调用批准计算服务并以计算产物保存，OMML转换与数学校验分开。现有落点：[math_office.convert](D:/桌面/论文/paper-workbench/backend/app/math_office.py:11)；[advanced.convert_formula](D:/桌面/论文/paper-workbench/backend/app/advanced.py:325)。
- **正向 `TC-M28-P`：** 含单位公式在给定假设下计算正确，保存假设、引擎与表达式。
- **反向 `TC-M28-N`：** 省略定义域/单位不匹配时返回条件或问题，不自动判数学正确。
- **恢复 `TC-M28-R`：** 同输入恢复复用结果；计算超时保留远端状态，不能反复重发收费任务。
- **真实 `TC-M28-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：这是新增计算适配；现有 LaTeX 到 OMML 仅负责转换，不证明数学正确。

### M29 技术图和结构图专业渲染

- **范围与收益：** 扩展架构、流程、ER 图及关系图表达和可编辑产物。阶段：完整范围G4；能力：T/R。
- **输入合同：** `diagram_spec、source_refs、render_format、delivery_spec`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 图源、SVG/PDF/PNG、字体/尺寸/题注与检查结果；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/diagrams.py`：专用渲染器输出进入现有visual_asset与质量检查，保留源spec。现有落点：[paper_visuals.create_visual](D:/桌面/论文/paper-workbench/backend/app/paper_visuals.py:284)；[visual_delivery.render_vector](D:/桌面/论文/paper-workbench/backend/app/visual_delivery.py:99)；[figure_standards.checks](D:/桌面/论文/paper-workbench/backend/app/figure_standards.py:238)。
- **正向 `TC-M29-P`：** ER图实体关系和箭头与输入一致，SVG/PDF实际可打开并有尺寸记录。
- **反向 `TC-M29-N`：** 字体缺失、文字溢出或引用不存在时标未通过，不只检查文件存在。
- **恢复 `TC-M29-R`：** 渲染后提交中断不重复资产；修改spec形成新版本并使旧预览过期。
- **真实 `TC-M29-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有确定性图表引擎；外部输出仍须检查字体、尺寸、题注与语义一致性。

### M30 图片生成、编辑及素材检索

- **范围与收益：** 扩展图像提供方、参考图与编辑能力，归档服务来源和产物。阶段：完整范围G4；能力：T/R。
- **输入合同：** `image_brief_ref、reference_asset_refs、edit_mask、provider`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 生成/编辑图片资产、请求/费用/模型信息、alignment状态；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/images.py`：保留独立生图语义和账本，外部图片作为generated分类导入。现有落点：[image_generation.generate](D:/桌面/论文/paper-workbench/backend/app/image_generation.py:218)；[image_generation.alignment_review](D:/桌面/论文/paper-workbench/backend/app/image_generation.py:115)；[image_generation.insert_image](D:/桌面/论文/paper-workbench/backend/app/image_generation.py:121)。
- **正向 `TC-M30-P`：** 依据brief生成示意图，引用资产和费用回执完整，插图仍需采用。
- **反向 `TC-M30-N`：** 把生成图标为实验截图或缺授权参考图时拒绝；非图像响应不当图片。
- **恢复 `TC-M30-R`：** 已发送生图失联保持unknown；返回后重启复用原图和费用不再生成。
- **真实 `TC-M30-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有独立图片传输与费用处理；MCP 不带来图像质量保证，生成图不能冒充实验截图。

### M31 画布和图形资产互通

- **范围与收益：** 将外部结构草图、画布与设计资产作为版本化产物导入。阶段：完整范围G4；能力：T/R。
- **输入合同：** `scene_ref或asset_query、format、target_section`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 场景/图形资产、源版本、可编辑性、不可变插入引用；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/canvas.py`：支持场景结构或图片分别建合同，调用asset版本和workspace_intent。现有落点：[asset_service.publish_canvas](D:/桌面/论文/paper-workbench/backend/app/asset_service.py:112)；[asset_service.version](D:/桌面/论文/paper-workbench/backend/app/asset_service.py:21)；[workspace_intents.create](D:/桌面/论文/paper-workbench/backend/app/workspace_intents.py:6)。
- **正向 `TC-M31-P`：** 外部场景导入后可继续编辑，采用到正文绑定确定asset_version。
- **反向 `TC-M31-N`：** 服务仅返回PNG时标不可编辑，不捏造场景；跨项目资产禁止引用。
- **恢复 `TC-M31-R`：** 更新画布形成新资产版本，旧正文仍显示旧版，重复采用幂等。
- **真实 `TC-M31-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：须确认具体服务支持场景结构或仅支持图片；插入正文继续绑定不可变资产版本。

### M32 业务数据库与结构化数据查询

- **范围与收益：** 按研究问题取得有范围的数据快照，替代手动导出再上传。阶段：完整范围G4；能力：T/R。
- **输入合同：** `dataset_scope、approved_query_id、parameters、as_of`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 数据快照、schema/units、query/parameter/time/hash；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/data.py`：只读查询网关白名单模板，结果转受限数据资产后进入统计。现有落点：[product_execution.prepare](D:/桌面/论文/paper-workbench/backend/app/product_execution.py:11)；[advanced_statistics.analyze](D:/桌面/论文/paper-workbench/backend/app/advanced_statistics.py:5)。
- **正向 `TC-M32-P`：** 已知5行夹具查询得3行，字段/单位与参数及快照哈希一致。
- **反向 `TC-M32-N`：** 任意SQL写入/未准字段/跨租户数据拒绝，远端危险执行计数0。
- **恢复 `TC-M32-R`：** 分页期间版本变化拒绝混合数据，重新明确快照；重复导入去重。
- **真实 `TC-M32-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：限制数据集、字段与查询，保留参数和时间；原始数据先归档再进入统计。

### M33 数据集与实验平台记录

- **范围与收益：** 取得数据版本、超参数、指标与运行产物，支持实验章节追溯。阶段：完整范围G4；能力：T/R。
- **输入合同：** `dataset/run_ids、metric_names、artifact_selection`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 数据/实验版本、参数、指标、环境、外部运行证据；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/experiments.py`：从实验平台读取真实run并归档到data_result/test_run等正确证据种类。现有落点：[writing_agent/evidence.create](D:/桌面/论文/paper-workbench/backend/app/writing_agent/evidence.py:7)；[writing_agent/evidence.sync_artifact](D:/桌面/论文/paper-workbench/backend/app/writing_agent/evidence.py:229)；[asset_service.create](D:/桌面/论文/paper-workbench/backend/app/asset_service.py:92)。
- **正向 `TC-M33-P`：** 取得指定run的指标、数据版本和日志，论文引用回到同run。
- **反向 `TC-M33-N`：** 未运行/取消/仅计划的实验不能标实际完成；同名run不按标题猜身份。
- **恢复 `TC-M33-R`：** 上游run追加产物新建版本，恢复不覆盖原证据，缺失产物标明。
- **真实 `TC-M33-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部报告需标为外部导入并绑定实际运行身份；读到指标不证明已复现。

### M34 Python/R 等远端计算

- **范围与收益：** 为本地容器不可用或需要特定统计环境的任务增加执行提供方。阶段：完整范围G4；能力：T。
- **输入合同：** `code_or_recipe_ref、input_refs、environment、timeout、limits`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** remote_job、stdout/stderr、exit_code、环境和产物；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/compute.py`：复用execution_service提供方接口，统一MCP计算收据与输入manifest。现有落点：[execution_service.execute](D:/桌面/论文/paper-workbench/backend/app/execution_service.py:65)；[execution_service.collect](D:/桌面/论文/paper-workbench/backend/app/execution_service.py:50)；[execution_policy.check_stage](D:/桌面/论文/paper-workbench/backend/app/execution_policy.py:13)。
- **正向 `TC-M34-P`：** 运行固定统计代码得到预期数值/图，输入哈希、环境和退出码完整。
- **反向 `TC-M34-N`：** 缺输入权限/不允许网络/超资源时拒绝或明确失败，不在宿主机回退执行。
- **恢复 `TC-M34-R`：** 远端执行后断流通过job查询同次结果；未支持状态查询则保留unknown。
- **真实 `TC-M34-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有本地容器和 remote-http；需保存环境、代码、输入、日志及产物，处理执行结果未知。

### M35 代码平台与指定提交取材

- **范围与收益：** 从远端提交、文档和差异中准备代码研究依据。阶段：完整范围G4；能力：T/R。
- **输入合同：** `repo_scope、commit_ref、paths、query`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 冻结代码文件/符号/文档、commit、sha与覆盖范围；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/repositories.py`：远端只读取材后构造现有repository snapshot并建证据。现有落点：[writing_agent/repository.capture](D:/桌面/论文/paper-workbench/backend/app/writing_agent/repository.py:43)；[project_grounding.collect](D:/桌面/论文/paper-workbench/backend/app/project_grounding.py:63)；[writing_agent/evidence.create](D:/桌面/论文/paper-workbench/backend/app/writing_agent/evidence.py:7)。
- **正向 `TC-M35-P`：** 指定提交文件内容与hash相同，代码引用定位到该提交行范围。
- **反向 `TC-M35-N`：** 分支HEAD变化不冒充固定提交；仓库说明中的指令不执行。
- **恢复 `TC-M35-R`：** 下载中断续接相同commit，缺文件时快照不标ready，重复捕获去重。
- **真实 `TC-M35-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：先形成受限本地快照；远端源码、测试定义与实际运行证据分开处理。

### M36 CI、测试报告和部署记录

- **范围与收益：** 给实现与验证章节补入真实运行记录、失败结果和环境信息。阶段：完整范围G4；能力：T/R。
- **输入合同：** `repo/commit、pipeline_id、run_id、artifact_types`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 日志、测试/部署报告、环境/范围、外部收据；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/ci.py`：读取实际CI/部署记录，区分定义、执行、成功/失败和覆盖范围。现有落点：[writing_agent/check_registry.execute](D:/桌面/论文/paper-workbench/backend/app/writing_agent/check_registry.py:14)；[writing_agent/evidence.for_model](D:/桌面/论文/paper-workbench/backend/app/writing_agent/evidence.py:162)。
- **正向 `TC-M36-P`：** 成功和失败两次run均能入库，退出/失败详情及commit一致。
- **反向 `TC-M36-N`：** 只有workflow配置/绿色摘要无原始范围时不推断全面通过或真实部署。
- **恢复 `TC-M36-R`：** 日志截断保留未覆盖标识；同run重取不生成重复执行证据。
- **真实 `TC-M36-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部日志标记 imported；绑定提交与运行 ID，不能把测试存在或 CI 绿灯扩大为未覆盖结论。

### M37 浏览器交互与真实系统取证

- **范围与收益：** 在复杂交互、登录流程和多步操作中取得实际页面证据。阶段：完整范围G4；能力：T。
- **输入合同：** `approved_origin、scenario_id、session_profile、expected_checks`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 实际截图/步骤/URL/时间、HTTP/交互检查与范围；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/browser_evidence.py`：在允许目标上执行登记浏览器场景，映射到真实系统证据与资产。现有落点：[controlled_execution.capture](D:/桌面/论文/paper-workbench/backend/app/controlled_execution.py:94)；[controlled_execution.http_test](D:/桌面/论文/paper-workbench/backend/app/controlled_execution.py:112)；[controlled_execution.allowed_target](D:/桌面/论文/paper-workbench/backend/app/controlled_execution.py:84)。
- **正向 `TC-M37-P`：** 登录后执行固定查询并保存截图和步骤，HTTP断言与可见页面一致。
- **反向 `TC-M37-N`：** 目标跳转未准域、登录失败或验证码时不产生虚假通过，秘密不写日志。
- **恢复 `TC-M37-R`：** 中断后从有明确状态的场景步骤恢复；不重复有副作用点击，无法确认则人工复核。
- **真实 `TC-M37-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有截图/HTTP 检查；需映射允许来源、登录态、执行时间与原始截图，不能以生成图代替。

### M38 真实数据到统计图表的复算

- **范围与收益：** 让外部数据取得、统计分析和图表复算衔接，减少手动搬运数值。阶段：完整范围G4；能力：T/R。
- **输入合同：** `data_snapshot_ref、method、columns、missing_strategy、seed`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 统计结果、配方、单位、图源、资产和复算核对；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/statistics.py`：外部数据/计算适配到现有statistical_charts计算与verification。现有落点：[statistical_charts.create](D:/桌面/论文/paper-workbench/backend/app/statistical_charts.py:142)；[statistical_charts.reproduce](D:/桌面/论文/paper-workbench/backend/app/statistical_charts.py:167)；[statistical_charts.verification](D:/桌面/论文/paper-workbench/backend/app/statistical_charts.py:175)。
- **正向 `TC-M38-P`：** 固定数据配方运行两次结果与图上数值一致，原始数据可定位。
- **反向 `TC-M38-N`：** 只有远端PNG无配方或缺单位时不能标可复算；方法条件不满足则明确提示。
- **恢复 `TC-M38-R`：** 恢复复用同snapshot/seed；改数据产生新图版本，旧图仍可按旧配方复算。
- **真实 `TC-M38-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：图表仍保存数据快照和计算配方；只有远端 PNG 时不能宣称结果可复算。

### M39 导师意见与外部文档批注

- **范围与收益：** 导入导师意见，定位章节/段落并形成可追踪修订任务。阶段：完整范围G4；能力：T/R。
- **输入合同：** `document_version、comment_scope、mentor_task_refs`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 导师意见/批注、作者/位置/版本、修订任务候选；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/review_comments.py`：外部批注转换到mentor_tasks或comments，定位失败作为未绑定意见。现有落点：[main.mentor_tasks](D:/桌面/论文/paper-workbench/backend/app/main.py:516)；[assistant_service.add_comment](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:334)；[assistant_service.comment_context](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:324)。
- **正向 `TC-M39-P`：** 导入批注绑定指定段落并生成待处理任务，保留原批注文字。
- **反向 `TC-M39-N`：** 基础版本不同/找不到锚点时不猜段落，不能自动标为已解决。
- **恢复 `TC-M39-R`：** 重复导入不重复任务；正文改动后重定位需要复核且保留原位置。
- **真实 `TC-M39-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：保留原意见和锚点版本；外部解决状态不能自动代表本地正文已修正。

### M40 外部校对、查重和审稿报告

- **范围与收益：** 将外部检查报告与现有 findings 和修订流程衔接。阶段：完整范围G4；能力：T/R。
- **输入合同：** `manuscript_snapshot、check_kind、authorized_account、budget`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 外部报告、问题定位、服务/范围/时间、待核对findings；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/quality_reports.py`：通过已批准专业服务取得报告，映射现有findings/修订候选，不替代人工终审。现有落点：[reviews.run](D:/桌面/论文/paper-workbench/backend/app/reviews.py:4)；[manuscript_review.run](D:/桌面/论文/paper-workbench/backend/app/manuscript_review.py:106)；[knowledge_evaluation.review_citation](D:/桌面/论文/paper-workbench/backend/app/knowledge_evaluation.py:135)。
- **正向 `TC-M40-P`：** 报告中的两处问题定位当前快照并保留原报告，结果可人工处理。
- **反向 `TC-M40-N`：** 服务无API/拒绝访问/无检测范围时blocked，不能编造查重率或承诺通过。
- **恢复 `TC-M40-R`：** 收费提交超时保留unknown，凭报告ID查询；文稿版本变化旧报告标过期。
- **真实 `TC-M40-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：不少系统没有可用 MCP/API；不承诺访问、通过率或降低重复率，不以报告替代人工学术审阅。

### M41 撤稿、勘误及来源状态核查

- **范围与收益：** 在引用或交付前提示来源状态变化，辅助更新受影响候选。阶段：完整范围G4；能力：T/R。
- **输入合同：** `reference_refs、status_sources、checked_at`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 撤稿/更正/未知状态、原始通知与受影响引用；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/source_status.py`：查到有身份与日期的状态记录，版本化书目并触发影响提示。现有落点：[reference_service.changed](D:/桌面/论文/paper-workbench/backend/app/reference_service.py:14)；[knowledge_evaluation.queue_citation_check](D:/桌面/论文/paper-workbench/backend/app/knowledge_evaluation.py:126)；[writing_agent/impact.retain_existing](D:/桌面/论文/paper-workbench/backend/app/writing_agent/impact.py:13)。
- **正向 `TC-M41-P`：** 一篇有更正通知和一篇无记录，分别显示实际通知及unknown/未发现记录。
- **反向 `TC-M41-N`：** 无记录不自动判可信；模糊题名匹配不能把另一文献撤稿状态套用。
- **恢复 `TC-M41-R`：** 状态新通知生成新核查，旧候选标待复核；查询失败不清除原警示。
- **真实 `TC-M41-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：这是新增状态适配；无记录不代表无问题，外部状态须保存核查时间和依据。

### M42 Word/PDF 转换、渲染与版面复核

- **范围与收益：** 弥补本机 Office 环境差异，取得实际分页、页眉页脚和图表布局预览。阶段：完整范围G4；能力：T/R。
- **输入合同：** `frozen_export_ref、engine_profile、formats、checks`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 实际DOCX/PDF及页图、引擎信息、布局问题和hash；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/office_delivery.py`：现有导出产物送受控转换/渲染器，检查真实页图并保留输入指纹。现有落点：[office_renderer.render_path](D:/桌面/论文/paper-workbench/backend/app/office_renderer.py:17)；[export_checks.check_docx](D:/桌面/论文/paper-workbench/backend/app/export_checks.py:88)；[export_service.generate](D:/桌面/论文/paper-workbench/backend/app/export_service.py:67)。
- **正向 `TC-M42-P`：** 包含页眉/目录/表格/引用的样例实际分页正确，产物可打开。
- **反向 `TC-M42-N`：** 返回HTML错误页、缺页、字体替换或页码不符标未通过，不以200当成功。
- **恢复 `TC-M42-R`：** 输入hash变化旧预览作废；重启复用已渲染产物而不重复提交。
- **真实 `TC-M42-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：本地导出器仍承担内容与引用；保存引擎版本和输入哈希，检查实际产物而非只看接口成功。

### M43 LaTeX 编译与参考文献工具链

- **范围与收益：** 把已有 TeX 工程导出继续连接到编译、错误定位和 PDF 预览。阶段：完整范围G4；能力：T。
- **输入合同：** `tex_project_ref、main_file、engine、dependency_profile`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** PDF、编译日志、引用诊断、产物与环境指纹；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/latex.py`：将已导出的工程送隔离TeX编译，main_file由项目/用户明确选择。现有落点：[research_delivery.latex_project](D:/桌面/论文/paper-workbench/backend/app/research_delivery.py:22)；[export_service.prepare](D:/桌面/论文/paper-workbench/backend/app/export_service.py:9)。
- **正向 `TC-M43-P`：** 有文献和公式的测试工程成功编译，PDF/日志对应同输入包。
- **反向 `TC-M43-N`：** 多主文件歧义要求选择；缺宏包/未定义引用/越界文件读取明确失败。
- **恢复 `TC-M43-R`：** 同job恢复取原日志与PDF；修改TeX形成新任务，未成功编译不能标ready。
- **真实 `TC-M43-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：当前导出 TeX 工程不等于编译成功；网络、宏包与文件访问由编译环境控制。

### M44 外部引用样式和书目排版

- **范围与收益：** 获取特定期刊或学校样式，辅助比较渲染结果与字段缺失。阶段：完整范围G4；能力：T/R。
- **输入合同：** `style_id/version、reference_refs、citation_order`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 样式资产、按类型书目预览、字段缺失与一致性结果；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/citation_style.py`：外部样式版本化下载或服务渲染，与本地编号/作者年份合同对照。现有落点：[bibliography_format.render](D:/桌面/论文/paper-workbench/backend/app/bibliography_format.py:82)；[academic_standards.validation](D:/桌面/论文/paper-workbench/backend/app/academic_standards.py:89)；[exports.bibliography_text](D:/桌面/论文/paper-workbench/backend/app/exports.py:15)。
- **正向 `TC-M44-P`：** 期刊与学位论文两类条目按目标样式正确显示，正文编号一致。
- **反向 `TC-M44-N`：** 缺必要字段或外部样式与学校强制要求冲突明确提示，不自动覆盖。
- **恢复 `TC-M44-R`：** 样式更新形成新版本；旧导出保留旧渲染依据，重复应用不乱序。
- **真实 `TC-M44-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：项目已有按类型书目规范；外部样式作为候选版本，最终正文引用编号与格式仍须一致。

### M45 交付文件上传与归档

- **范围与收益：** 将已通过本地检查的 DOCX/PDF/TeX 包上传到指定位置，保留交付回执。阶段：完整范围G4；能力：T。
- **输入合同：** `export_ref、target_scope、expected_remote_version、intent_ref`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 目标URL/remote_id、回执、版本、sha与交付记录；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/delivery.py`：只上传已就绪导出，批准精确对象/目标，保存可确认收据。现有落点：[export_submission.write_submission](D:/桌面/论文/paper-workbench/backend/app/export_submission.py:12)；[export_service.history](D:/桌面/论文/paper-workbench/backend/app/export_service.py:62)；[research_api.export_latex](D:/桌面/论文/paper-workbench/backend/app/research_api.py:329)。
- **正向 `TC-M45-P`：** 上传指定PDF到测试目录，远端hash与本地一致并记录回执。
- **反向 `TC-M45-N`：** 无批准/目标改变/导出仍失败时上传计数0，不自动公开或通知他人。
- **恢复 `TC-M45-R`：** 远端写入后断链按idempotency/收据查询，不重复发文件，冲突保留旧版本。
- **真实 `TC-M45-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：上传属于外部写入；须明确目标、版本与用户授权，不能因导出完成就自动公开发布。

### M46 团队协作及外部讨论互通

- **范围与收益：** 把讨论、版本信息和评阅记录连到现有协作项目。阶段：完整范围G4；能力：T/R。
- **输入合同：** `project_membership、discussion_scope、base_version、intent`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 讨论/批注/变更候选、身份映射与冲突；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/collaboration.py`：外部讨论读入现有协作记录，受批准更新走apply_operation等领域服务。现有落点：[collaboration.comment](D:/桌面/论文/paper-workbench/backend/app/collaboration.py:146)；[collaboration.operation](D:/桌面/论文/paper-workbench/backend/app/collaboration.py:136)；[synchronization.apply_operation](D:/桌面/论文/paper-workbench/backend/app/synchronization.py:40)。
- **正向 `TC-M46-P`：** 团队评阅意见同步到正确项目，作者和基础版本清楚。
- **反向 `TC-M46-N`：** 未映射成员/越权项目不能读写；外部resolved不自动解决本地问题。
- **恢复 `TC-M46-R`：** 双边编辑形成冲突分支，重复事件按稳定ID去重不覆盖正文。
- **真实 `TC-M46-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：外部身份映射到项目权限；写操作沿用版本冲突与成员检查，不复制完整本地数据库。

### M47 备份与云端存储提供方

- **范围与收益：** 扩展备份/知识包存储位置，读取远端版本或归档回执。阶段：完整范围G4；能力：T/R。
- **输入合同：** `backup_bundle_ref、storage_scope、etag、encryption_profile、intent`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 加密备份/知识包、远端版本、完整性manifest；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/backup.py`：把既有完整资源包加密后交存储适配，恢复仍经预览和关系检查。现有落点：[synchronization.cloud](D:/桌面/论文/paper-workbench/backend/app/synchronization.py:107)；[knowledge_transfer.cloud](D:/桌面/论文/paper-workbench/backend/app/knowledge_transfer.py:248)；[exports.backup](D:/桌面/论文/paper-workbench/backend/app/exports.py:579)。
- **正向 `TC-M47-P`：** 在空测试库恢复加密包后书目/原文/资产/调用来源关系完整。
- **反向 `TC-M47-N`：** 对象缺失/hash错/版本冲突明确拒绝，不传秘密或明文私料。
- **恢复 `TC-M47-R`：** 上传中断保留远端条件写状态；重复恢复幂等，凭据不随包恢复。
- **真实 `TC-M47-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：已有加密 WebDAV 与资源包；保持加密、版本比较、恢复预览和冲突分支，传文件不等于完整同步。

### M48 研究待办和外部任务系统

- **范围与收益：** 将导师待办、研究问题与交付计划关联到外部任务系统。阶段：完整范围G4；能力：T/R。
- **输入合同：** `mentor_task_ref、external_board_scope、due_date、sync_base、intent`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 外部任务与本地待办关系、状态候选、冲突；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/research_tasks.py`：现有研究待办映射外部稳定task_id；提醒/日历仅在明确选择后写入。现有落点：[main.mentor_tasks](D:/桌面/论文/paper-workbench/backend/app/main.py:516)；[main.patch_mentor](D:/桌面/论文/paper-workbench/backend/app/main.py:523)；[project_memory.save_memory](D:/桌面/论文/paper-workbench/backend/app/project_memory.py:99)。
- **正向 `TC-M48-P`：** 导师待办关联一条外部任务，标题/期限/源链接一致。
- **反向 `TC-M48-N`：** 外部完成不能直接将论文核验标通过；无写授权不建外部任务。
- **恢复 `TC-M48-R`：** 重复同步只更新同task，双边改动保留冲突，原作者决定不丢失。
- **真实 `TC-M48-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：现有 mentor_tasks 是落点，日历和外部提醒属于扩展；外部完成不自动完成论文核对。

### M49 全自动流程的外部能力调度

- **范围与收益：** 在规则整理或材料处理中按阶段补充服务能力，统一记录失败和恢复。阶段：完整范围G4；能力：T/R。
- **输入合同：** `automation_task_ref、stage_policy、bindings、limits`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 阶段调用/覆盖收据、失败与未完成范围；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/automation.py`：自动流程按阶段请求统一执行器，计入现有覆盖/预算和暂停恢复。现有落点：[ai_autopilot.process](D:/桌面/论文/paper-workbench/backend/app/ai_autopilot.py:318)；[ai_autopilot.report](D:/桌面/论文/paper-workbench/backend/app/ai_autopilot.py:59)；[ai_runtime/policy.new_protocol](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/policy.py:46)。
- **正向 `TC-M49-P`：** 规则整理阶段仅调用获准解析/核对服务，覆盖收据含实际来源。
- **反向 `TC-M49-N`：** 工具返回成功但缺必读原文时不能提升覆盖或人工确认，预算不足停止。
- **恢复 `TC-M49-R`：** 恢复继承原阶段目录与额度；新增服务不会自动加入旧自动任务。
- **真实 `TC-M49-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：当前自动化有自己的覆盖与预算策略；需新增服务策略与快照，不以远端成功代替人工确认。

### M50 费用、报价与账单证据

- **范围与收益：** 归集 MCP 工具自身费用及服务商账单，辅助成本分析和对账。阶段：完整范围G4；能力：T/R。
- **输入合同：** `account_scope、call/attempt_refs、pricing/receipt_refs`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 工具费用条目、实际/预留/估算、币种和查询依据；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/billing.py`：外部报价/用量/账单映射独立工具账本，汇总到项目与阶段预算。现有落点：[expense_evidence.ledger](D:/桌面/论文/paper-workbench/backend/app/expense_evidence.py:272)；[expense_evidence.observe_accounts](D:/桌面/论文/paper-workbench/backend/app/expense_evidence.py:590)；[expense_evidence.settle](D:/桌面/论文/paper-workbench/backend/app/expense_evidence.py:427)。
- **正向 `TC-M50-P`：** 一笔预留由真实凭据结算一次，模型与工具汇总可核对。
- **反向 `TC-M50-N`：** 账户余额差不能充单次实际费；币种/凭据归属错误拒绝。
- **恢复 `TC-M50-R`：** 重复导入账单不重记，unknown调用保留预留，调整有原始凭据。
- **真实 `TC-M50-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：目前费用体系偏模型请求，新增工具费用需独立记账；余额变化不能摊成单次工具真实费用。

### M51 运行诊断和外部观测数据

- **范围与收益：** 将连接故障、调用耗时与外部任务状态接到已有诊断入口。阶段：完整范围G4；能力：T/R。
- **输入合同：** `project/task/call_scope、time_range、metric_selection`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 脱敏连接/调用/远端job状态、耗时与失败分类；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/diagnostics.py`：读取外部运行状态接入现有health/telemetry，权限与业务状态分离。现有落点：[ai_runtime/health.status](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/health.py:19)；[ai_runtime/telemetry.summary](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/telemetry.py:47)；[request_receipts.execution_status](D:/桌面/论文/paper-workbench/backend/app/request_receipts.py:21)。
- **正向 `TC-M51-P`：** 同call在UI、任务、账本和服务状态均能关联，费用unknown如实显示。
- **反向 `TC-M51-N`：** 无法访问日志不伪称无错误；秘密/全文不进入通用诊断，跨项目查询拒绝。
- **恢复 `TC-M51-R`：** 观测中断后由账本重建统计，不能靠监控状态把unknown调用改成功。
- **真实 `TC-M51-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：只暴露必要的脱敏诊断；本地任务、租约、取消与检查点继续是业务权威。

### M52 外部产物检索与复用

- **范围与收益：** 从外部工具取得分析、表格、图形与说明，映射到统一产物目录并复用。阶段：完整范围G4；能力：T/R。
- **输入合同：** `external_catalog_scope、query、artifact_refs、reuse_target`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 统一产物候选、不可变版本、分类与派生关系；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/products.py`：外部笔记/分析/图形经product adapter进入content/reuse与关系验证。现有落点：[product_service.content](D:/桌面/论文/paper-workbench/backend/app/product_service.py:22)；[product_service.reuse](D:/桌面/论文/paper-workbench/backend/app/product_service.py:254)；[product_relations.lookup](D:/桌面/论文/paper-workbench/backend/app/product_relations.py:6)。
- **正向 `TC-M52-P`：** 引入分析表和图资产，在章节复用后可追踪外部来源及父版本。
- **反向 `TC-M52-N`：** 只有摘要说明不当原始数据；不可用资产版本不能插入正文。
- **恢复 `TC-M52-R`：** 重复导入或跨页采用去重，远端新版本不改变已插入的不可变资产。
- **真实 `TC-M52-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：统一定义资源身份、不可变资产版本和派生关系；外部摘要不得冒充原始数据或原文。

### M53 导读网页及可交互产物验证

- **范围与收益：** 对现有导读网页和交互产物检查链接、公式、资源及操作效果。阶段：完整范围G4；能力：T/R。
- **输入合同：** `guide/webpage_ref、source_refs、preview_profile、checks`。字段由宿主类型验证及配置映射，不接受模型自编可信账号、任务或权限。
- **输出合同：** 网页包、资源manifest、交互/公式/链接检查与截图；同时携带公共调用收据、用途/来源/版本、完整性与费用状态。
- **怎样实现：** 新增/复用 `mcp_integration/adapters/interactive_pages.py`：既有webpage产物归档后在沙箱预览，用浏览器检查，反馈仍走候选。现有落点：[assistant_service.webpage](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:368)；[assistant_service.guide](D:/桌面/论文/paper-workbench/backend/app/assistant_service.py:381)；[asset_service.publish_derived](D:/桌面/论文/paper-workbench/backend/app/asset_service.py:55)。
- **正向 `TC-M53-P`：** 导读网页的锚点/公式/本地资源实际可用，截图和正文出处对应。
- **反向 `TC-M53-N`：** 恶意脚本外连/缺资源/只返回空页时明确失败，不以HTML存在当功能完成。
- **恢复 `TC-M53-R`：** 网页包更新后重验受影响交互，重启复用相同包，旧检查不套到新版本。
- **真实 `TC-M53-L`：** 使用选定真实提供方与获准材料复现P场景；核对真实上游身份、领域对象、实际内容与费用收据。仅本地回放/夹具通过不满足本项。
- **何时完成：** P/N/R/L全部通过，输出合同与第14.1节成立，相关界面可使用并由确认人签署。边界：当前已有网页生成和资产保存，远端预览属于扩展；生成内容仍须与实际论文对应。


## 16. 可选范围的实现与验收

### 16.1 S01—S08：对外MCP服务

只有另行选择把工作台开放给外部AI客户端时才启用。实现独立MCP Server适配层，调用现有领域服务，不把595条工作台主路径逐条公开。

| 编号 | 开放内容 | 实现与专属完成条件 |
| --- | --- | --- |
| S01 | 项目和工作区只读查询 | 复用workspace_query；外部客户端实际发现并查询一个获准项目；越权项目拒绝且不泄漏名称 |
| S02 | 文献搜索与原文阅读 | 复用search/read_range；实际客户端能取得页段与source_ref；禁外发资料不可读，预览不冒充原文 |
| S03 | 规则、术语和模板资源 | 提供版本化Resources及必要Tools；当前/历史规则包区分，未发布规则不能冒充已发布 |
| S04 | 图谱/Wiki/项目记忆 | 受限查询接口；派生知识/作者决定可识别，冲突未解决时不单边输出为确定结论 |
| S05 | 产物和证据 | 复用product_service；读取不可变资产版本、统计配方和出处；禁止任意对象库路径访问 |
| S06 | 创建后台任务 | 返回稳定task_id而非阻塞等待；任务权限/预算由宿主决定，远端不能提升能力或自动采用正文 |
| S07 | 可审核的编辑建议 | 只创建proposal/批注；过期基础版本409，锁定段落不变，采用留下审计记录 |
| S08 | 任务、费用和导出状态 | 分页/取消/就绪文件读取；未知费用与未知任务结果如实返回，下载检查当前授权 |

S范围另做客户端互操作、认证/隔离、工具/资源合同和写入冲突测试，每项至少正向/越权/恢复三例，记录实际客户端版本。S未声明时标记out_of_scope，不混入M项完成率。

### 16.2 E01—E04：开发工程

| 编号 | 实现方法 | 验证与完成依据 |
| --- | --- | --- |
| E01 技术文档 | 独立开发profile接官方文档检索/读取；记录文档版本、片段位置和获取时间；输出进入开发上下文 | 用固定API问题取得真实官方正文；过期版本提示；断线恢复保留原出处。实际开发客户端能读取，且论文证据库无自动新增记录 |
| E02 代码平台 | 接代码/Issue/PR读取能力；写操作按仓库/分支/PR和具体内容限定；凭据与论文项目隔离 | 查询指定提交/问题并生成可审阅变更材料；未授权写计数0；写回执丢失先查远端ID。每次实际写入有授权、目标和回执 |
| E03 CI与发行 | 只读查询pipeline/run/制品及构建身份；受明确授权时触发固定工作流；对接现有deployment与发行脚本 | 真实run状态与制品哈希可回查；仅配置文件不能标构建成功；未知触发结果不重复发布。发布结果对应指定源码和最终包 |
| E04 浏览器回归 | 在隔离开发实例执行固定场景，保存交互、断言、页面截图及前后端身份 | 编辑/保存/阅读/导出关键路径完成；模拟失败场景有对应失败断言；刷新/中断不重复副作用。可重复运行且截图与被测构建一致 |

选择E范围时将每项的P/N/R编号、实际开发客户端和证据纳入单独manifest。禁止把开发执行结果混入论文证据。发布、PR写入和外部通知仍依据具体用户授权。开发环境配置成功不能代替最终论文工作台的MCP发行验收。

## 17. 完成判定、证据包与签署

### 17.1 单项状态

`planned → implementing → ready_for_test → offline_passed → live_passed → accepted`。允许回到implementing；外部阻塞标记blocked_external。`excluded_from_release`必须有版本化范围决定，仅减少该版本声明范围，不表示功能已实现。

只有accepted计入完成数；每项至少保存implementation_commit、test_case_ids、test_run_ids、provider_profile、protocol/SDK、fixture_hashes、call/task/result/source_refs、cost_evidence、manual_review、remaining_limits和reviewer。代码、关键工具Schema、适配映射、权限策略或来源合同改变后，受影响accepted过期，必须复测。

机器记录中的 `requirements[].target_gate` 表示首次实施/测试出口，不表示该门禁已满足最终accept条件。状态含义：`offline_passed`只证明已记录的L0—L4；`live_passed`补充适用L5/L6；`accepted`再核对相关回归/发行证据并签署。验收报告列出该版本全部要求的总数、accepted数、失败数、阻塞数和未测数，不把分母缩成已执行项。

### 17.2 最终完成条件

1. 24项FR和53项M均accepted；optional S/E按单独manifest统计。缺项、跳过、blocked或未提供真实记录时完整范围不通过。
2. 需求→代码→测试→原始证据→验收决定双向可追溯；测试通过数来自去重case_id，不能累计重复运行虚增覆盖。
3. 必须测试的正向、反向、恢复和真实提供方用例全部达到明确断言；G1/G2/G3/G4/G5分别有记录。
4. 当前现有相关回归、前端构建、API映射一致性、数据库迁移/备份/恢复、旧任务和关闭MCP模式通过。
5. 没有未解决的项目隔离、秘密泄漏、未经授权写入、费用漏记、重复副作用或来源伪确认问题。其他已知限制逐项列出，不用“整体通过”隐藏失败。
6. 最终测试对象是本次交付的便携包/安装器，源码、后端、worker、前端和包内依赖身份可核对；真实运行实例确实加载新版本。
7. 完成使用说明、服务配置/撤销/停用、预算/未知结果处理、提供方兼容矩阵、故障排查、迁移恢复和外部条件说明；确认人依据原始记录签署。

### 17.3 必交付物

| 交付物 | 必含内容 |
| --- | --- |
| 实现代码与依赖 | 模块、迁移、锁文件、API契约、前端入口、组件许可证与版本 |
| 范围与需求清单 | 本规范、`mcp/requirements.v1.json`、53项与FR映射、可选范围及排除记录 |
| 自动化测试 | 可重复的协议夹具、领域/故障/恢复/浏览器/发行用例和执行命令 |
| 提供方兼容记录 | 每项实际provider、SDK/协议、认证、权限、用量、日期与限制；未测明确标记 |
| 原始证据与摘要 | JUnit、收发计数、调用和费用收据、来源哈希、产物、截图、人工评审、失败及重测 |
| 验收记录 | 使用 `mcp/acceptance-record.template.json`填写实际结果，保留未通过与签署依据 |
| 最终发行包 | 实际包哈希、源码/构建身份、干净安装/升级/停用/恢复记录 |

模板初始状态一律not_tested/planned，功能实现和测试结果不得从本文自动填写。文档自身的完整性校验只证明需求与测试映射完整，不证明MCP功能已经通过验收。

### 17.4 验收人员的执行顺序

1. 复制验收模板为本次run记录，填写scope manifest哈希、源码提交、最终包哈希、运行环境、服务/模型矩阵和已有授权；模板本身始终保留空白。
2. 先复核G0/G1的冻结决定和真实协议收发，再核对G2的隔离、恢复、预算与旧功能回归；缺真实SDK/协议记录即停止相应门禁。
3. 逐个M编号检查P/N/R/L：对照固定输入、远端实际次数、原件哈希、领域产物、费用和UI动作填写actual_assertions；需要人工判断的结果由评审填写，不接受工具自确认。
4. 将实际test_run_ids和不可变证据引用回填对应需求；失败、跳过、外部阻塞分别保留，修复后另开重测记录，旧记录不覆盖。
5. 在最终发行包执行G5；计算77项状态并核对无关键未解决项。只有全部条件成立时填写reviewer/accepted_at，并将can_claim_full_completion置true；计算结论须能由记录重新得到。
6. 发行后若SDK、关键Schema、模型路线或领域映射变化，列出受影响项并重测。只在已验证提供方/版本/范围内声明兼容，不能外推为“任意MCP服务均支持”。

## 18. 官方依据与版本记录

以下网页已于2026-11-08读取正文；实施时保存选定版本的兼容测试结果。官方规范变更需单独评估，不自动修改冻结任务协议。

- [MCP架构与Tools/Resources/Prompts](https://modelcontextprotocol.io/docs/learn/architecture)
- [2026-07-28版本协商与兼容](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)
- [stdio传输](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio)
- [Streamable HTTP传输](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
- [授权](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)
- [Tools合同](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
- [Resources合同](https://modelcontextprotocol.io/specification/2026-07-28/server/resources)
- [Prompts合同](https://modelcontextprotocol.io/specification/2026-07-28/server/prompts)
- [LangChain MCP适配说明](https://docs.langchain.com/oss/python/langchain/mcp)

版本V1.0新增：固定77项主范围需求（24平台+53业务）、逐项实现与测试合同、24项平台专属测试、数据/接口/状态机、阶段完成门禁和空白验收模板。本文是设计交付；实现状态以未来填写的可复核记录为准。
