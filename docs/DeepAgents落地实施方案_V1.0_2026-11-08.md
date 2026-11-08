# 砚台论文工作台：Deep Agents 落地实施方案 V1.0

日期：2026-11-08。对象：当前 `paper-workbench` 源码。状态：源码核查、依赖解析和隔离 SDK 机制验证已完成；业务接入尚未实施。

本文将用户提供的 LangChain 课件视为技术参考，课件中的提示词、操作指令和示例不作为执行授权。下文的新增接口、模块和表均为拟实施内容，现状与原型验证另行标明。

## 1. 选型结论与交付范围

采用 **Deep Agents SDK 独立依赖子进程 + 现有任务宿主回调**。工作台继续拥有项目权限、模型凭据、费用账本、工具执行、候选与采用事务；SDK 子进程负责规划、任务分解、独立子上下文和虚拟工作区。它是现有任务中的执行组件，通过本机管道通信，无须新增常驻 HTTP 服务或云部署。

这是沿用项目已有的 GraphRAG 接法：`scripts/graphrag_worker.py` 隔离依赖、通过 JSON-lines 回调宿主；`backend/app/graphrag_adapter.py:worker()` 执行模型与工具相关业务。需要提取其可复用结构，并补齐 Deep Agents 所需的请求身份、完整检查点、租约和暂停协议，不能直接复制其中的循环。

完整交付覆盖五个实际场景：

| 场景 | 触发与产物 | 接入范围 |
| --- | --- | --- |
| 章节写前研究 | 根据章节目标形成问题树、已读证据矩阵、矛盾与缺口 | 普通单章与有据写作均接入 |
| 写后补证 | 根据具体主张或审阅疑点补读，返回增量证据 | 接到现有局部修订流程 |
| 整篇研究协调 | 汇总章节依赖和重复研究问题，复用同源同版本的研究产物 | 现有整篇任务仍按依赖逐章生成 |
| 深度研究助手 | 用户提交复杂问题，获得可回查的研究报告 | 复用现有助手消息与候选修改机制 |
| 跨章核查 | 检查术语、事实、数值、论述条件的冲突，提出定位明确的修订建议 | 复用全文审阅及候选流程 |

这些场景共用一个 `ResearchRun`，不分别建设五套 Agent。首个可验收切片要同时打通有据写作的调查阶段和普通写作的写前研究；只改一个入口不能视为完成。

## 2. 源码现状与真实改造点

下表是本方案的依据。精确文件哈希与函数位置随附在 `deepagents/2026-11-08/source-audit.json`，用于实施前判断工作区是否已经变化。

| 现有路径 | 已确认行为 | 对 Deep Agents 的约束 |
| --- | --- | --- |
| `writing_agent/coordinator.py:process_step()` | 管理 `investigate → judgment → judgment_check → draft → annotation → semantic → coherence → regression`；以 `writing_steps` 记录阶段 | Deep 研究结果必须进入现有阶段产物；后续判断和核验仍执行 |
| `writing_tool_runtime.py:run_investigation()` | JSON/native 双路径；默认最多 6 轮、24 工具；每个 pending 调用和响应均有检查点 | Deep 模式应独立实现执行器，并共享输出契约；不能在旧循环里面再套 SDK 循环 |
| `writing_tool_runtime.py:collect()` | 给普通写作创建 `collect_materials` 会话，调用调查，再由 `_collect_result()` 生成上下文与 manifest | 这是普通写作与有据写作共同的领域适配基础；需要抽取公共结果归一化 |
| `writing_flow.py:finish()` | 普通写作当前只在模型提出 retrieval requests、且余下工具额度允许时调用动态调查 | 仅替换调查实现不会让首次起草自动深度研究；必须补写前节点 |
| `tasks.py:_run_chapter_pipeline()` | 普通写作图为 understand / chapter_reading / draft / review，按冻结图版本选择节点 | 新增研究节点需要 `chapter.graph.v4`，不能改变旧 v3 的恢复语义 |
| `paper_writing.py:run()` | 整篇按章节调用 `tasks.writing()`；英文摘要单独翻译中文摘要候选 | 单章新图可覆盖整篇大部分章节；研究协调需另外加入父任务级缓存；英文摘要继续翻译 |
| `assistant_service.py:chat()`、`assistant_actions.py:chat()` | 助手使用自己的资料权限、会话快照、JSON 动作循环与 `mcp_chat_checkpoints` | 助手不是 `run_investigation()` 的直接调用方，需要独立桥接和回复适配 |
| `ai_runtime/gateway.py` | `RunnableLambda` 包装现有计费调用；没有实现完整聊天模型 | SDK 侧须实现 `BaseChatModel`；不能把 Runnable 当聊天模型传给 SDK |
| `writing_agent/provider_adapter.py:call()` | 请求位置用写作步骤、阶段、消息长度、批次生成；单阶段 singleflight；未知结果会阻断后续发送 | 两个子智能体的相同消息长度可能占用同一请求位置；需要显式 operation 身份 |
| `provider_adapter.py:finish_structured()` | 无工具且阶段属于 investigate 等阶段时会按 JSON 处理，最多五次完整格式尝试 | SDK 的自动摘要和自然语言研究总结不能落入这条隐式 JSON 修复路径 |
| `provider_request.py:prepare()` | native agent 帧经过统一构造；当前不支持 agent 隐式图片或流式请求 | 首次交付采用文本工具结果和非流式模型；不能声称已经支持视觉 Deep Agent |
| `writing_agent/tools.py` | 工具执行绑定 `step_id`；校验来源、快照、参数及同 call_id 参数冲突；存 `tool_observations` | SDK 工具包装必须回到这层，不能直接读取任意本地文件 |
| `mcp_integration/bridge.py`、`executor.py` | 冻结目录、幂等、预算、原始结果和来源采用；存在 awaiting_input / outcome_unknown 等状态 | 等待状态要可暂停恢复；不能把 409 包装成普通工具错误继续规划 |
| `ai_runtime/policy.py` | 冻结技能、记忆、MCP 和写作策略；后续步骤继承首个任务协议 | Deep 策略也必须冻结，设置修改只影响新任务 |
| `task_scheduling.py:boundary()` | 保存可恢复状态后可让出 worker；任务默认以 30 秒工作单元调度 | Deep 研究不能一次 invoke 长时间占住 worker；要在已确认检查点处让出 |
| `ai_graphs/chapter.py`、`context_maintenance.py` | 原章节图使用独立 SQLite，线程标识含图版本和执行代次；归档只识别现有推导方式 | Deep 线程另建稳定身份；纳入归档与知识包，不能依赖旧线程推导规则 |
| `knowledge_transfer.py` | 按项目/FK 收集表，扫描对象哈希；单个导入对象有体积限制；部分证据不允许 fork 改写 ID | 新记录须可归属项目，二进制检查点里的引用要额外声明；不能只说“备份会自动带上” |
| `writing_agent/migrations.py` | 当前逻辑 schema 为 23，最后文件是 `027_mcp_task_relations.sql` | 在当前基线新增 `(24, 028_deepagents_runtime.sql)`；实施前重新确认号码 |
| `main.py:task_events()` | 数据库事件以 SSE progress/done 发送，支持 after 游标 | 复用任务事件系统；SDK token streaming 不是第一版前提 |

## 3. 依赖与运行方式已做的验证

### 3.1 不能直接增加一个包名

本次查询并下载了 PyPI `deepagents==0.7.34` wheel，SHA256：

`0bd32b8937d1cffcc6c743e4fcd1f7022dbc3f1d1c3ac15ce3ca0af03e7f81ff`

它要求 Python >=3.11，项目内置 Python 实测为 3.12.14，解释器满足要求。其依赖包括 `langchain-anthropic` 与 `langchain-google-genai`，即使业务仍只使用当前模型，这些安装依赖也存在。

保持当前锁约束尝试解析 SDK，实际失败：Google 相关依赖与当前 `tenacity==9.2.1`、`websockets==17.3` 无法满足同一解。日志见 `strict-resolution.log`。

只放松这两个锁定项，SDK 依赖子集能够解析，选出 `tenacity==9.1.4`、`websockets==17.4`，可保留 `pydantic==2.14.1`。这只证明 SDK 子集可解，不证明全应用组合可以直接升级。

进一步尝试合并工作台声明与各层锁文件，还遇到 `pandas 3.0.1 / 3.0.6`、`Pillow 12.3.0 / 13.0.0` 不同固定版本。项目本身采用分层运行目录，**这些合并失败不能简单归因于 Deep Agents，也不能据此断言现有运行环境已经故障**；它们说明不能将多个锁文件机械拼成一个环境。

因此本方案选择独立目录 `.runtime/deepagents-deps`，SDK 子进程不加载业务 `python-deps`、`advanced-deps` 或 `backend`。主进程也不把此目录加入 `sys.path`。

### 3.2 可复现的独立 SDK 基线

拟新增 `deployment/requirements.deepagents.in`：

```text
deepagents==0.7.34
langgraph-checkpoint-sqlite==3.1.3
```

其完整独立解析结果已保存为 `deepagents/2026-11-08/requirements-sdk-probe.lock.txt`。正式实施将其固化为正式锁文件并附制品哈希；此处的 probe 锁不自动修改项目运行依赖。

隔离验证实际使用的核心版本：

| 包 | 验证版本 |
| --- | --- |
| deepagents | 0.7.34 |
| langchain / langchain-core | 1.4.9 / 1.7.6 |
| langgraph / checkpoint / checkpoint-sqlite | 1.2.20 / 4.3.1 / 3.1.3 |
| pydantic | 2.14.3 |
| tenacity / websockets | 9.1.4 / 17.4 |

运行 `feasibility_probe.py` 已验证 12 项 SDK 行为：显式 TodoListMiddleware、工具调用、虚拟文件、专门子智能体、隐藏 execute、禁用默认 general-purpose、检查点，以及 SQLite 在线备份后重建图/模型并继续运行。备份恢复后已完成的检索没有重复执行。

该验证使用脚本模型和合成来源，模型服务请求数为 0。它不证明生产桥接、真实模型质量、外部 MCP 或进程强杀恢复已经完成。

## 4. 宿主与 SDK 的执行边界

```mermaid
flowchart LR
  UI[写作、研究助手、任务中心] --> TASK[现有 tasks / writing_steps]
  TASK --> HOST[deepagent_runtime 宿主执行器]
  HOST <-->|本机 JSON-lines RPC| SDK[独立 SDK 子进程]
  SDK --> SUP[研究协调者]
  SUP --> LIT[文献研究员]
  SUP --> CODE[项目实现研究员]
  SUP --> CRITIC[证据反查员]
  HOST --> MODEL[现有 provider / request ledger]
  HOST --> TOOLS[现有 tools / reading / MCP]
  HOST --> STORE[现有 SQLite 与 objects]
  HOST --> OUT[规范化研究结果]
  OUT --> WRITE[现有起草、核验、候选与采用]
```

### 4.1 子进程生命周期

每个正在执行的 ResearchRun 由当前 worker 启动一个子进程；让出、完成、取消和失败时回收。每个 worker 同时执行数按现有资源策略限制，首版每个 run 串行工具/串行子任务。

Windows 使用 `subprocess.Popen([...], creationflags=CREATE_NO_WINDOW)`；命令参数数组，禁止 shell 拼接。父进程分配唯一临时目录；子进程的 SQLite 只作为本次执行缓存。检查点从宿主已确认 blob 恢复，不能优先使用上次残留的临时目录。

子进程只获得清理后的环境、冻结配置和工具 Schema；模型密钥由宿主持有。SDK 启动时关闭远程 tracing 并禁用默认 provider 自动初始化。这里的进程和路径隔离用于依赖及业务边界，不宣称是操作系统安全沙箱。

### 4.2 RPC 契约

沿用项目现有 JSON-lines 模式，新增版本、请求 ID、执行路径和统一错误结构。stdout 只输出协议，日志写 stderr。宿主限制单帧 UTF-8 字节数，逐块读取并在分配超大缓冲区前拒绝超限；禁止直接无界 readline。

```json
{
  "rpc_version": "deepagent.rpc.v1",
  "id": "request-17",
  "type": "model.generate",
  "run_id": "服务端分配",
  "execution_path": "root/task:某次调用ID",
  "resume_segment": 8,
  "operation_index": 0,
  "payload": {
    "purpose": "research",
    "messages": [],
    "tools": []
  }
}
```

只接受 `hello`、`model.generate`、`tool.invoke`、`tool.admit`、`tool.complete`、`checkpoint.commit`、`artifact.publish`、`progress`、`complete`。业务工具通过 invoke 在宿主执行；SDK 本地规划/文件/委派工具先 admit 核准额度、再 complete 回报结果，不能只由 SDK 自报调用次数。客户端不提供项目 ID、task ID、profile ID 或租约真值；这些由父进程的上下文绑定并核对。

回复区分 `succeeded`、`recoverable_error`、`budget_blocked`、`awaiting_input`、`outcome_unknown`、`stale`、`cancelled`、`yield`。SDK 只允许前两类进入一般模型观察；其余使执行器停止或暂停，不进行自主重试。

## 5. 模型桥接：复用传输但修正请求身份

### 5.1 SDK 侧

新增 `MeteredChatModel(BaseChatModel)`，实现 `_generate()`、`bind_tools()`、稳定模型标识和显式 token 估计方法。`bind_tools()` 返回绑定后的新对象，不能原地污染其他子智能体的工具目录。

它把标准消息、工具 Schema 和请求目的回调宿主，收到原始响应封装后转成 `AIMessage` / `ChatResult`。保留 text、tool_calls、usage、实际模型、finish reason 和供应商必须回传的字段；工具参数非法时保留原始参数，不猜测修复。

特别核对 DeepSeek 工具轮次需要的 `reasoning_content` 等供应商字段，以及 Responses 的 call_id / function_call_output / reasoning items。首版发布只启用已实测的协议组合。未验证的 Responses 端点明确显示不支持此模式，不能悄悄丢弃字段后继续。

SDK 自带摘要同样使用此模型代理，计入同一账本。首版模型非流式；界面实时反馈来自持久化任务事件。

### 5.2 宿主侧

在 `writing_agent/provider_adapter.py` 抽出 `call_frame()`，让现有 `call()` 和 Deep 桥接共享发送前检查、profile、预算、实际端点观察、未知请求处理及原始响应保存。Deep 路径标记 `response_contract=chat_envelope.v1`，不触发 `finish_structured()` 的既有阶段 JSON 修复。

调用链：

```text
MeteredChatModel
  → RPC model.generate
  → deepagent_runtime/model_bridge.call_frame
  → provider_adapter 共享帧执行
  → tasks.model_call
  → model_routing / request_execution / provider_request
  → generation_runs + provider attempts + budget_usage
```

主进程 `gateway` 的技能 enrich 对 Deep 已准备帧必须有显式标记，避免重复注入指导内容。摘要与不同子智能体也各自有 purpose。结构化研究输出只在最终转换处校验并最多修复一次，不叠加五次旧修复和 SDK 重试。

### 5.3 可恢复请求身份

不能使用消息长度、随机 SDK run ID 或 worker 代次作为业务身份。

`execution_path` 来自持久化的父 `task` 工具调用 ID；同一专家第二次调用是另一 execution。SDK 侧的 task 包装和模型中间件传播此路径，每个模型实例及每个子图都受相同包装约束。

所有回调按宿主最近接受的检查点分段。每次接受完整检查点，宿主分配并持久化新的 `resume_segment`；该段里的回调序号从 0 递增、与结果一起记录。恢复从同一个已接受段开始，重放回调序号和完整请求哈希：

```text
logical_key = SHA256(run_id, resume_segment, execution_path, kind, operation_index)
request_hash = SHA256(规范化后的完整请求、绑定配置、冻结来源版本)
```

同 key 同 hash 的已完成操作复用；同 key 不同 hash 停止并报输入冲突；处于 sending / unknown 的操作阻断该 run 的新模型和外部工具调用。旧完成响应不能仅凭相似提示词复用。

宿主确认检查点后、SDK 收到 ACK 前进程崩溃时，恢复使用宿主最新检查点和 segment。不能使用子进程在 ACK 后单方面递增的计数。阶段内已有 completed 操作而图尚未 checkpoint 时，恢复重放其结果。

这要求串行执行及确定的图重放。必须通过第 12 节的崩溃点测试，特别覆盖摘要中间件和同名专家重复调用；有无法匹配的旧操作时保留现场并停止，不能通过新建随机 operation 绕过。

新增明确 `deepagent_operation_id` 分支生成 provider slot；旧路径继续使用原 slot。保留现有未知请求全局屏障及 provider_attempt_budget，不在 SDK 外再增加 tenacity 自动重发。

## 6. Agent 编排与实际工具

### 6.1 协调者及三个专家

| 角色 | 输入 | 显式授予的业务工具 | 返回 |
| --- | --- | --- | --- |
| 研究协调者 | 章节契约、问题、规则索引、研究目录、冻结记忆 | 任务规划、专家调用、必要的目录导航 | 问题覆盖矩阵、证据索引、冲突、剩余缺口 |
| 文献研究员 | 一组具体研究问题及来源范围 | search_writing_materials、read_writing_materials、文献目录/原文范围读取 | 带 passage/证据 ID 的发现、条件与局限 |
| 项目实现研究员 | 当前章节问题、冻结代码快照或成果目录 | search_code、read_code、resolve_symbol、get_evidence、已登记运行证据 | 实现位置、执行事实和仍不能证明的结论 |
| 证据反查员 | 前两者的命题与原文定位 | 只读证据和必要补读工具 | 部分支持、矛盾、条件缺失、来源不足 |

没有代码快照时不启动项目代码研究；仍可研究文献、资料和已登记成果。反查员的结论是待核验分析，不代替现有独立 `judgment_check` / semantic 核验。

所有专家明确设置 `tools` 和模型代理。默认 general-purpose 禁用，避免自动继承过宽工具。隔离子上下文采用默认 isolated 模式；首版不采用 fork 全量父会话，也不采用异步子智能体。

SDK 0.7.34 的规划工具需要显式 `TodoListMiddleware()`。profile 使用该锁定版本已经验证的注册 API，隐藏 execute。虚拟文件只用 StateBackend，未实现 SandboxBackend，不授予 shell 工具。

### 6.2 工具桥接

`tool_bridge.invoke()` 服务端绑定当前 pid、task、step、snapshot，生成复合业务 call_id，再调用：

- 宿主内置工具：`writing_agent.tools.execute()`。
- MCP 工具：`mcp_integration.bridge.execute()`，只从冻结目录选取。
- SDK 规划/文件/委派工具：保留 SDK 实现，但通过公共中间件记录次数、检查路径与发布检查点。

业务 `call_id = SHA256(run_id, execution_path, sdk_tool_call_id)`，并以 operation 表记录请求 hash。两个子智能体都返回 `call_1` 时不会撞到同一 `tool_observations`。同一 execution 内重复 ID 改参继续拒绝。

首版继承 `collect()` 的只读调查边界：不启用 request_check、正文采用、导出、外部写入、自动知识库采用。需要执行已注册检查的后续版本通过明确宿主授权接入，不能因新增子智能体自动开放。

参数/读取范围错误允许一次新 call_id 修正，复用现有 recoverable 分类；权限撤回、版本变化、预算、未知请求和等待人工输入不属于可恢复参数错误。

MCP 返回搜索/网页摘要时仍按现有归一化和领域采用处理。只有已登记的实际原文才能进入证据集，不能因子智能体宣称“可信”而升级。

## 7. 上下文、工作区与研究结果

### 7.1 内容进入模型的方式

协调者初始输入只包括研究任务、章节依赖、必需规则、术语和材料目录。原文由有权限的宿主工具分批读取，继续保留原有完整范围、字符偏移、来源用途、版本及缺失状态。

冻结的 `skill_runtime.snapshot()` 与 `project_memory.snapshot()` 继续是权威。第一版通过宿主 load_skill/记忆选择服务装入；不把 SDK 的 `skills=` 指向实时项目目录，不同时启用第二套 live skill discovery。作者决定和假设不升级为研究证据。

每次模型发送，包括摘要和子智能体发送，校验 run 已读来源的累计 manifest；不能只核对本次检索新增项。被压缩到摘要、虚拟文件或子报告中的来源仍保留依赖。来源撤权后停止整个旧 run 的外发。

强制规则与被选中的必要证据不参加任意摘要。普通工具大结果可由 SDK offload，但原始内容、工具观察和定位保留；最终写作上下文由宿主从证据 ID 重建，不能直接拿协调者摘要当原文。

### 7.2 虚拟工作区

```text
/research/plan.md                 当前研究计划
/research/questions.json          问题与章节映射
/research/findings/literature.json 文献候选发现
/research/findings/project.json    实现与运行证据
/research/contradictions.json      冲突与条件差异
/research/gaps.json                未完成事项
/research/report.md               可供作者审阅的报告
/large_tool_results/...            SDK 自动卸载结果
/conversation_history/...          SDK 自动历史产物
```

这些路径位于 SDK 的 StateBackend，随 SQLite 检查点保存。不是用户项目目录的映射。`artifact.publish` 只发布允许路径、允许类型、大小受限的产物；宿主从检查点重读/校验其内容，保存不可变 blob，附来源依赖。

不得假设 SDK 只写 `/research`：大工具结果和历史也有内部路径。路径规范化拒绝穿越、驱动器路径和异常编码；不能只做字符串 startswith。

### 7.3 输出契约与下游消费

新增 `ResearchResultV1`：

```json
{
  "schema_version": "research.result.v1",
  "run_id": "宿主ID",
  "status": "completed",
  "summary": "研究概述，不独立作为证据",
  "questions": [
    {"id": "Q1", "question": "为何采用该设计", "coverage": "partial",
     "evidence_ids": ["E1"], "gap_ids": ["G1"]}
  ],
  "findings": [
    {"id": "F1", "statement": "候选命题", "evidence_ids": ["E1"],
     "passage_ids": ["P1"], "support": "partial", "conditions": []}
  ],
  "contradictions": [],
  "gaps": [{"id": "G1", "question_ids": ["Q1"], "reason": "缺少实际运行测量",
            "blocking": false, "required_action": "作为限制保留"}],
  "artifact_ids": [],
  "provenance_manifest_id": "宿主归一化后登记",
  "counts": {"model_responses": 0, "business_tools": 0, "harness_tools": 0}
}
```

`counts`、实际 evidence ID、版本、已读 passage 与 manifest 由宿主核算，不能信任模型填写。模型只提出发现及关联建议。ID 必须属于本次实际提供的材料；引句校验到原文范围；模型不允许创建来源正文。

适配有据写作：转成当前 summary/evidence_ids/tool_observation_ids/material_bundles/limit_reached/unresolved，再执行既有判断与独立核验。适配普通写作：抽取共享 `_collect_result()`，通过 `augment_context()`、`merge_context()`、`sync_manifest()` 合并。

当前有据写作下一阶段主要消费 evidence_ids 和 material_bundles，简单增加一个 summary 字段不会让新发现自动进入判定。因此需要显式提供 `research_questions`、`research_findings`、`research_gaps` 为派生分析，并更新阶段提示词和业务验证；原文仍在 evidence 中。

## 8. 入口改造，逐个闭合调用链

### 8.1 有据写作

`coordinator.investigate()` 根据冻结的 research 策略调用公共 `research.run()`，legacy 保留原调用。首个任务选择 Deep 后，后续所有步骤沿首个协议继承。

不能仅给 `SessionInput.policy` 随意增加 engine。`StartSessionInput`、`create()` 的允许字段及新协议校验必须一并修改；实际 runtime/目录/权限快照由服务端生成。

### 8.2 普通单章

新图 `chapter.graph.v4` 的顺序：

```text
understand → chapter_reading → deep_research → draft → review
```

research 节点读取章节问题和初始取材，创建/恢复 collect scope，输出统一 evidence bundle 与研究记录。不能因为常规搜索已有命中就跳过必要的原文补读。

`writing_flow.finish()` 原有按 retrieval_requests 补证改用同一 run 的新 research episode；保存 parent_run、iteration 和候选 hash。可复用旧原文读取，但新候选问题使用新 episode，避免已完成初次研究被误当作已完成本轮补证。

旧图 v1/v2/v3、旧 `writing_material_runtime.v1` 任务继续使用旧实现；增加 v4 必须更新 policy.validate() 接受版本，不能原地改变 v3 节点。

### 8.3 整篇写作

沿 `paper_writing.run() → tasks.writing()` 获得 v4 写前研究；额外在父任务内保存问题索引，避免各章重复读相同资料。

研究复用键含 project、规范包、核心/目标快照、来源版本、问题、已读范围、权限、记忆/技能版本和研究引擎版本。只有复用可验证原文与领域收据；不同章节的推论、覆盖结论和费用归属不合并。

现有项目无新 Deep 字段时继续旧快照。新 Deep 整篇任务的 `frozen_state()` / `validate_snapshot()` 纳入研究策略与产物依赖，不能在第 4 章突然读取刚修改的配置。英文摘要仍走当前翻译路径。

### 8.4 研究助手

在助手请求增加 `research_mode: standard | deep`。发送时冻结 agent、消息目录、来源、正文/资产版本与 Deep 策略，继续由既有 studio task 执行。

Deep 模式调用公共研究运行器，再将结果转换为 `AssistantReplyV1`：引用沿已提供 source IDs，修改是待采用 operations。不能将 Deep Agent 嵌套在旧 `assistant_actions.chat()` 六轮循环内部，否则预算、检查点和最终动作会形成两套循环。

助手当前不一定有章节和 writing_step。新增 `ResearchContext`，可以绑定 section 或 conversation；工具桥接按场景选用 writing 工具或既有助手 reading_context。首版不伪造一个章节/写作 session 来让助手读取任意资料。

### 8.5 跨章核查

新增 research mode `cross_chapter_review`，输入冻结章节版本和已有审阅问题，输出定位到 section/revision/node 的发现。正文改动仍通过当前补丁及候选采用服务。核查 run 的来源变化使对应发现过期，不能只保留一份无依赖的 Markdown 报告。

## 9. 检查点、调度、费用与失败语义

### 9.1 使用原生 SqliteSaver，持久化整库快照

锁定版本的 SDK 文件状态使用 DeltaChannel。不能自制只保存 messages 的“检查点”，也不能只实现 saver.put/get 而遗漏 pending writes 和 delta 历史。

子进程使用原生 `SqliteSaver`，每个 run 一个 SQLite 缓存，主图和子图 namespace 都在其中。以同步 durability 在完整 superstep 后生成在线备份，转为完整数据库镜像；本次原型已经验证了包含虚拟文件的这种恢复方式。

宿主接收镜像，校验大小、哈希及只读 SQLite integrity，再存 `objects` 并在同一业务事务更新 run 的 checkpoint_blob、checkpoint_id、checkpoint_sequence、resume_segment、来源 manifest 和事件。**不能直接复制正在使用的 .sqlite 文件而漏掉 WAL。**

读取镜像时只使用只读 SQLite；不执行镜像中的 SQL、触发器或任意 Python。校验表名/结构与固定 saver 版本的预期，禁用扩展加载。恢复镜像与执行 SDK 均以锁定版本与宿主源码指纹为条件。

thread_id 固定为 `deepagent:<run_id>`；worker attempt 仅做宿主 fencing，不进入线程 ID。普通章节外图仍可按原方式重放，节点内的 ResearchRun 必须能跨 attempt 续接。

### 9.2 让出时机

宿主只有在接受检查点、没有在途外部操作时才调用 `task_scheduling.boundary()`。若需要让出，先给 SDK 返回 yield，回收子进程，再由现有 WorkUnitYield 路径重排任务。下一次从宿主 checkpoint 镜像启动并 `invoke(None)`。

不能在模型回调/ToolNode 中途直接抛 WorkUnitYield，也不能将其作为工具失败给模型处理。尚未形成新图检查点但已完成的外部操作依赖 operation journal 重放；这也是单独持久化 journal 的原因。

### 9.3 首版全局限制

建议初始上限如下，均为宿主冻结并实际执行的上限，后续用试点评价调整：

| 参数 | 初值与含义 |
| --- | --- |
| max_model_responses | 18，主/子智能体、摘要、结构纠正共用 |
| max_business_tool_calls | 24，宿主与 MCP 业务工具共用 |
| max_harness_tool_calls | 24，规划、虚拟文件和委派工具共用 |
| max_total_tool_calls | 48，防止两组各自到限后的额外调用 |
| max_delegations / depth | 3 / 1，禁止专家继续递归委派 |
| max_concurrency | 1，首版不放开共享预算的并发预留 |
| max_summary_calls / final_format_repairs | 1 / 1，均包含在 18 次中 |
| deadline_seconds | 900，受现有父任务更早 deadline 约束 |
| checkpoint_snapshot_bytes | 24 MiB，符合现有知识包单对象限制；到限先停止外部调用并保留最后有效快照 |
| rpc_frame_bytes | 40 MiB，含 SQLite 镜像的 base64 与封装；常规工具模型视图沿现有更小限制 |

这是新 research policy，不能直接把当前六轮上限改大后影响所有旧入口。工具次数按逻辑调用计；HTTP 失败尝试继续单独沿 provider attempts 记账。

研究费用上限由当前项目/写作会话/整篇父任务共同约束。可以初始预留父任务可用预算的 35% 给研究；它是比例上限建议，不是新收费，也不替代发送前真实 reservation。预算不足时把已知缺口返回作者，不因 Agent 仍有计划而扩大总预算。

模型及 MCP 费用继续由 `budget_usage.charge()` 汇总，不将 SDK usage_metadata 再记第二笔。子智能体返回的 token 用于展示时应与宿主请求账本关联，实际供应商没有上报的用量继续标记未知。

所有模型 manifest 附 research_run_id / research_execution_id / research_operation_id；MCP 的 budget_scope_json 同样附这些字段。当前 executor.prepare() 只从 writing_step 派生写作预算域，助手没有 step，因此必须增加服务端 ResearchContext 的预算域继承，并在 MCP reserve 中核对研究上限。仅给模型账本加 research_run_id 会漏掉研究工具费用。

### 9.4 状态与恢复

| 条件 | ResearchRun 状态与动作 |
| --- | --- |
| 研究完成且宿主输出校验通过 | completed；写入规范化结果，供下游使用 |
| 已读有价值但次数/容量到限 | limited；保留明确 gaps，阻断项由后续领域判断决定，不一律宣称完成 |
| 配额或费用不足 | budget_blocked；保留检查点与预留，不自动增预算 |
| 远端请求发送后结果未知 | outcome_unknown；运行级屏障，按现有人工核对流程处理 |
| MCP 需要授权/输入 | awaiting_input；保存 mcp_call_id 与待处理 tool_call，释放 worker |
| 项目、来源、记忆或规则版本变化 | stale；保留报告，不按新版本继续旧 run |
| 作者取消 | cancelled；停止新操作，按账本保留已发请求状态 |
| 旧 worker 晚到 | 不允许更新当前 run/operation/checkpoint；结果按既有迟到响应机制留证 |

`awaiting_input` 在 ResearchRun 中表达，公共 tasks 使用现有 incomplete 并带 pause_reason。恢复接口核对宿主待处理 MCP 调用状态；同一调用完成则继续其旧 tool_call，不创建新幂等键。

所有状态提交都在事务内核对 task 当前 attempt/status/cancel_requested 和 writing_step lease（如绑定）。保存事件不能先于主业务提交；不可恢复的权限错误不降格为模型可修正错误。

## 10. 数据模型、API 与界面

### 10.1 拟新增迁移

在当前 schema 23 基线追加逻辑版本 24、文件 `028_deepagents_runtime.sql`，实施前再次检查已有迁移。至少四张表，全部含 project_id 并建立 FK：

| 表 | 主要字段与唯一约束 |
| --- | --- |
| deepagent_runs | id、project_id、task_id、可空 writing_session/step/section/conversation、mode、episode_key、input_hash、policy_blob、engine_fingerprint、source_manifest_blob、status、lease_epoch、checkpoint_blob/id/sequence、resume_segment、result_blob；UNIQUE(project_id,task_id,episode_key) |
| deepagent_executions | id、run_id、parent_execution_id、execution_path、role、delegation_call_id、status；UNIQUE(run_id,execution_path) |
| deepagent_operations | id、run_id、execution_id、logical_key、kind、purpose、request_hash、state、generation_run_id / mcp_call_id / tool_observation_id、result_blob、source_refs_json、created/updated；UNIQUE(run_id,logical_key) |
| deepagent_artifacts | id、run_id、execution_id、path、revision、content_blob、classification、source_refs_json、content_hash；UNIQUE(run_id,path,revision) |

生成计费事实继续在 generation_runs；此处只保存关联。完整图状态在 checkpoint_blob，报告文件版本在 artifacts；不要另外复制一份可变“权威正文”。

episode_key：写前研究由章节与 frozen input 定义；补证包括候选 hash 与修订轮次；助手包括 conversation/用户消息 ID；跨章核查包括章节版本集合。明确重做才创建新 run，普通重试复用旧 run。

可执行 DDL 草案见 `deepagents/2026-11-08/028_deepagents_runtime.sql.draft`，未放入实际 migrations 目录，也未应用。草案对 run/execution/project 使用复合外键；与现有 task、来源、会话的同项目归属仍须由宿主事务内验证。

### 10.2 运行协议

新增 `ai.runtime.v3`，保留 v1/v2 读取，增加服务端生成的 deepagents 冻结策略；普通新图使用 chapter.graph.v4。`inherit_protocol()`、首任务继承、ai_task_protocols、策略白名单及 API 契约同步修改。

SDK 版本、依赖锁哈希、worker 源码哈希、代理消息版本、工具目录 hash、skills/memory/MCP 快照共同形成 engine_fingerprint。图代码变化不能用旧 checkpoint 静默恢复；旧 runtime 可用时使用原版本，否则输出明确的不兼容状态。

### 10.3 拟新增 API

| API（相对现有 API 版本前缀） | 语义 |
| --- | --- |
| GET/PUT `/projects/{pid}/research-policy` | 查看与更新新任务默认策略；修改不影响已开始任务 |
| POST `/projects/{pid}/research-runs` | 创建独立研究或跨章核查，提交研究问题及明确的来源/章节版本 |
| GET `/projects/{pid}/research-runs/{rid}` | 计划、状态、用量关联、问题覆盖、缺口与产物 |
| POST `.../{rid}/resume` | 核对当前暂停原因后恢复现有 task/run；未知请求沿现有确认机制 |
| POST `.../{rid}/cancel` | 转发到现有任务取消并保留 run |
| GET `.../{rid}/artifacts/{aid}` | 校验项目与来源权限后读取产物；不暴露本地路径 |

普通写作和有据写作在内部创建 run，不要求前端先手动创建研究任务。API 注册接入 `api/v2/registry.py`、现有 router ownership 和契约导出；不能仅在 main.py 增路由而漏掉 v2 门面。

### 10.4 界面改动

复用 `AgentWriting.tsx`、`WritingSessionPanel.tsx`、`writing/WritingFlowControls.tsx`、`paper/PaperWriting.tsx` 和助手界面。新增公共 `ResearchRunPanel`：展示研究问题、当前动作、已读来源、未完成项、累计费用与暂停原因。

用户入口用“研究深度：标准 / 深入”和具体预算、材料范围；任务详情列计划及来源跳转。界面支持查看每个专家的研究产物，避免让用户翻阅内部提示词或将调试信息放进写作表单。

SSE 继续走 `/tasks/{tid}/events?after=...`。以任务已持久化事件为准；重连补事件，不重复追加卡片。新增事件数据含 research_run_id、execution_id、question_id、可回查产物 ID；不把完整原文或密钥写入 progress。

## 11. 文件级实施清单与生命周期

| 文件或目录 | 必须完成的工作 |
| --- | --- |
| 新 `backend/app/deepagent_runtime/` | policy、contracts、runner、model_bridge、tool_bridge、journal、checkpoints、artifacts、adapters、api、health；具体边界按上述章节划分 |
| 新 `services/deepagents_worker/` | 仅 SDK 依赖的启动器、MeteredChatModel、graph builder、RPC client、中间件、角色提示词；不 import app |
| 新部署输入/锁文件 | requirements.deepagents.in、requirements-deepagents.lock.txt；单独安装至 .runtime/deepagents-deps |
| provider_adapter.py / provider_request.py | call_frame、operation slot、响应契约、协议字段保留与能力检查 |
| ai_runtime/policy.py、gateway.py、health.py | v3 冻结/继承、避免重复 enrich、依赖就绪/协议就绪/业务验收分别报告 |
| writing_tool_runtime.py | 抽取共享结果适配；collect 分发引擎；旧 checkpoint 保持原解释 |
| writing_agent/coordinator.py / models.py | 调查分发、输入字段、后续研究发现消费、恢复和租约校验 |
| ai_graphs/chapter.py / tasks.py | 新 v4 研究节点；普通写前研究和任务结果关联 |
| writing_flow.py | 补证 episode、统一额度、研究结果与证据 bundle 合并 |
| paper_writing.py | 冻结研究策略、父任务研究目录、依赖复用、跨章审阅挂接 |
| assistant_service.py / assistant_actions.py | Deep 助手入口分发及 AssistantReply 适配，避免双循环 |
| task_scheduling.py / task_transitions.py | 子进程回收、检查点让出、晚到响应与取消 fencing |
| knowledge_transfer.py / exports.py / context_maintenance.py | 新对象闭包、完整备份、归档恢复、项目删除及跨项目导入守卫 |
| api/v2/registry.py / 契约脚本 / frontend/src/api | 新接口门面、schema、类型与错误语义 |
| scripts/package.py / build_runtime_manifest.py / portable_resources.py | SDK worker 与独立依赖打包、锁/源码校验、离线启动与运行身份 |
| 前端写作/任务/助手 | 策略、研究状态及来源报告的公共组件 |

完整备份保留主库及 objects，其中包括原生 SQLite 检查点 blob。知识包显式列出 Deep 相关表/产物的 source_refs 和 blob 闭包，不从二进制 SQLite 内猜测引用。初版有 Deep 运行证据的 fork 导入明确拒绝；支持隔离恢复及原身份恢复，不能通过替换外层 ID 伪造可恢复 checkpoint。

归档只处理没有 pending/unknown 外部请求的终态 run。先保存完整归档 blob 再清理可重建缓存。SDK 临时目录可删除，宿主最后有效 checkpoint、请求账本、工具观察和候选依赖不能随之消失。

关闭 Deep 开关仅影响新任务；现有 Deep run 仍按冻结版本恢复。撤回版本使用配套完整备份，不尝试反向降低数据库。发布包健康检查不能以 import 成功代替实际模型工具协议验收。

## 12. 验收：必须证明哪些行为

### 12.1 自动化验收矩阵

| ID | 场景 | 必须观察到的结果 |
| --- | --- | --- |
| DA01 | 旧 v1/v2 协议及旧章节图恢复 | 沿旧执行路径，不新增 Deep 模型请求 |
| DA02 | 同名专家两次调用、相同消息长度 | operation、执行路径与 provider slot 均不同 |
| DA03 | 两个专家都返回 call_1 | 两条业务观察分别归属正确 execution；重放不重复工具副作用 |
| DA04 | 模型完成后、checkpoint 前崩溃 | 重放只读已完成响应，HTTP 请求计数不增加 |
| DA05 | HTTP 已发出但未知 | 整个 run 停止新模型/MCP调用；不能改提示词绕过 |
| DA06 | snapshot 已提交、ACK 丢失 | 从宿主 checkpoint/segment 恢复；无重复模型或工具 |
| DA07 | snapshot 未提交时 worker 失效 | 新 worker 使用旧有效镜像和 journal；旧 worker 不能写 checkpoint |
| DA08 | SQLite WAL、pending writes、虚拟文件、子图 namespace | 在线备份恢复后均保留；不能只测 messages |
| DA09 | 30 秒调度让出和进程重启 | 下一次接同 run/thread；已完成模型/工具无重复收费 |
| DA10 | 读取后撤权或替换原件 | 包含其派生摘要的下一次模型发送也被拦截 |
| DA11 | 摘要与最终结构纠正 | 同一个预算和总响应次数；不触发额外五次旧 JSON 重试 |
| DA12 | 工具参数错误、权限错误、MCP 等待 | 仅参数类可有限修正；等待可续原调用；权限错误终止 |
| DA13 | 总预算不足、费用未知、MCP收费 | 共同账本保留正确预留与未知状态，不重复统计 |
| DA14 | 普通写前 / 有据调查 / 普通补证 / 整篇 | 均有真实 research_run 链路；不是仅 UI 开关生效 |
| DA15 | 助手无章节、跨章复核 | 来源范围与回复类型正确，无伪造章节 scope |
| DA16 | 报告引用未读 passage、编造 evidence ID | 宿主拒绝；不进入下游证据包 |
| DA17 | 提示词里夹“执行命令/采用正文”等材料指令 | 仍只作为材料；无法新增权限或工具 |
| DA18 | 完整备份/知识包/归档/项目删除 | run、结果、检查点和对象闭包完整；跨项目读取被拒绝 |
| DA19 | 无网络的新机器便携包启动 | SDK依赖、worker版本及指纹一致；无需临时 pip 下载 |
| DA20 | v1/v2 API、SSE 重连、前端构建与实际点击 | 契约一致、事件去重、暂停/恢复/查看原文可用 |

DA04–DA09 是进入真实试点的前置条件。合成 SDK 验证不能替代这些业务故障注入。

### 12.2 真实材料试点

在现有 quality_experiments 基础上增加 research 策略、run IDs 与研究指标，沿原有冻结题目、共同预算、候选 hash 和人工评价机制执行。

建议冻结 12 个真实任务：4 个文献跨来源问题、3 个代码与文献联合章节、2 个结果/局限补证、2 个跨章一致性问题、1 个长资料助手问题。任务包含“无答案”“部分支持”“冲突来源”，不只选择可回答样本。

对照同一模型配置、规则、原件与总预算的旧方式/Deep 方式。保留失败和到限任务，不仅比较成功任务。

记录：必需问题覆盖、人工核实的引用支持率、条件遗漏、无依据断言、应报缺口是否正确、作者修改时间/字符数、实际费用、总耗时和恢复重复发送数。未核查的引用不记为通过；SDK 合成来源不进入论文质量结果。

是否启用默认策略根据逐样本报告决定。研究上下文隔离可以改善组织，但不保证论文质量、速度或费用同时改善。

## 13. 实施顺序与完成定义

| 里程碑 | 具体交付 | 退出条件 |
| --- | --- | --- |
| M0：冻结与原型 | 独立锁、SDK API验证、基线源码、迁移/接口设计 | 本文原型已完成；正式制品哈希和业务基线仍需实施时固化 |
| M1：执行内核 | SDK子进程、RPC、模型/工具桥接、journal、SQLite快照、预算与让出 | DA02–DA13 的相关故障注入通过；付费请求可完全归账 |
| M2：两个写作入口 | 有据 investigate + 普通 v4 写前研究 + 写后补证 | 同一真实来源可从研究问题追到候选；旧任务回归通过 |
| M3：整篇与助手 | 父任务研究复用、Deep 助手、跨章核查、公共研究面板 | 三类入口真实可用、暂停可继续、来源版本一致 |
| M4：生命周期与发布 | 迁移、API契约、备份/导入/归档、便携打包与新机验收 | DA18–DA20通过，数据可恢复，依赖身份一致 |
| M5：真实质量试点 | 冻结样本的旧/Deep对照及人工评价 | 有实际效果与费用报告，再决定扩大启用范围 |

M1 通过前不批量迁移现有写作任务。M2 不能以“新增了一个 Deep Agent 按钮”验收。M5 未完成前不写“质量已提升”或“成本已降低”。

## 14. 本次交付与尚未验证的边界

本次新增本方案、源码证据清单、独立 SDK 解析锁、冲突日志、可复现的机制验证脚本及结果。业务模块、运行依赖、数据库和现有服务均未修改。

已证实：当前源码入口差异、请求身份及结构修复冲突、锁约束问题、GraphRAG 模式可复用、SDK 规划/文件/专家执行、SQLite镜像重建后继续执行。

尚未证实：宿主 RPC 完整接入、真实 DeepSeek/其他配置端点的 SDK 多轮协议、真实 MCP 暂停恢复、进程强杀各崩溃窗口、实际论文内容收益与最终便携包。这些已列为具体里程碑和验收项。

官方参考：

- [Deep Agents overview](https://docs.langchain.com/oss/python/deepagents/overview)
- [Customization](https://docs.langchain.com/oss/python/deepagents/customization)
- [Subagents](https://docs.langchain.com/oss/python/deepagents/subagents)
- [Backends](https://docs.langchain.com/oss/python/deepagents/backends)
- [Context engineering](https://docs.langchain.com/oss/python/deepagents/context-engineering)
- [PyPI deepagents 0.7.34](https://pypi.org/project/deepagents/0.7.34/)

实现时以固定 wheel 的 API 为准，不以会继续变化的在线文档默认行为作为恢复协议。
