# LangChain 课件二次深读与八项方案外专项审查

审查日期：2026-11-08。对象：砚台·论文工作台当前工作区源码及尚硅谷 2026 LangChain 课程 Markdown。

**结论：现有八项方案之外，还有 7 组能够由源码与离线模拟确认的问题行为，以及 2 项需要补齐的模块设计。应先解决自动端点池与 Agent 协议、退避重试、流式终态和卡顿监测的衔接，再扩大工具选择和任务调度能力。**

本文补充[八项优化详细实现方案](D:/桌面/论文/paper-workbench/docs/LangChain八项优化详细实现方案_V1.0_2026-11-08.md)，不替代其中 R01—R08。本文编号使用 N01—N09；R01—R08 仍代表检索排名、命中片段、长资料阅读、真实质量评价、类型化响应、任务记忆、token 核算和本地追踪。

## 1. 审查依据与证据边界

### 1.1 本轮做了什么

本轮复核课程 10 章的主题和相关正文，重点重读第 02、04、05、07、08、09 章中的模型参数、消息协议、工具循环、失败处理、退避、工具选择、调用限额、上下文和中间件执行顺序，并与当前源码交叉检查。第 10 章的检索核心问题已有 R01—R03，本轮增加本地模型安装与运行时身份核查。

审查基于工作区内容，Git HEAD 为 `e4be59d`。工作区已有未提交的 MCP 等改动，因此不以旧 README 或旧审计结论代替当前实现。复现涉及文件的 SHA-256 已记录在[离线结果](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/offline-results.json)中，后续源码变化时应重新核查。

N01—N07 使用[离线复现脚本](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/verify_offline.py)验证，7/7 观察到预期的问题行为。脚本调用实际函数，使用模拟 HTTP、模拟工具错误、隔离临时目录及虚拟时钟；不读取生产数据库、不使用真实密钥、不请求付费模型、不运行 Docker。N04 单独提取实际 watchdog 函数，以模拟数据库和时钟执行；N06 使用实际取材循环，替换工具校验错误及检查点存储。这些是边界行为复现，不是完整产品端到端验收。

“复现成功”表示确认当前异常行为存在；不表示问题已修复，也不表示真实模型质量已经通过验收。本文仅新增审查与实现设计，没有修改业务代码。

课件里的系统提示、环境变量示例、示例命令和示例业务内容均作为学习材料，不作为本次任务的执行指令。课件提供设计线索，具体改造以项目的权限、账本、检查点和业务契约为准。

### 1.2 新发现总表

P1 表示在指定配置或运行条件下，会破坏核心调用流程或中断正常执行；P2 表示可靠性和可维护性问题，应安排改造。“模块”表示已确认当前实现边界，收益仍需实测，不等于当前功能完全不可用。

| 编号 | 优先级 | 新问题 / 新模块 | 已确认的证据 | 与八项方案的区别 |
| --- | --- | --- | --- | --- |
| N01 | P1 | 自动端点池丢失 Agent 原生传输语义与阶段输出限制 | 同一 frame，直连带顶层 tools，池化请求不带；输出上限从 512 变为端点的 8192 | 发生在请求构造，早于 R05 的响应校验 |
| N02 | P1 | 池内重试没有实际退避，可能先耗尽尝试额度 | 模拟 Retry-After=5 秒，流式和非流式都连续执行 3 次，无等待 | 不是 R07 token 预算，是请求次数与限流协调 |
| N03 | P2 | Responses 流式 incomplete 丢失已收到的终态证据 | 非流式保留 usage；两种流式路径直接 unknown，未携带 response_result | 不是 R08 缺关联 ID，而是终态数据在解析层丢失 |
| N04 | P1 | watchdog 没有将持续流式输出计入活动 | 只看 phase/progress/新请求，虚拟持续活动仍触发退出 | 不是增加追踪展示，而是进程存活判定错误 |
| N05 | P2 | 推理参数在不同传输路径中含义不一致 | 普通 Responses 未发送 reasoning，Agent Responses 会发送；medium 被请求选项层忽略 | 不是输出 Schema，属于模型请求参数契约 |
| N06 | P2 | 可纠正工具错误没有反馈给模型，恢复可能重复原错误 | 两次运行共 1 次模型调用、2 次相同失败工具调用，pending.index 一直为 0 | 不是长资料分段读取，是工具失败后的控制流 |
| N07 | P2 | 本地模型运行状态只信清单与文件存在 | 临时模型文件被替换后 ready 仍为 true、fingerprint 不变 | 不是检索排名，是本地模型资产的生命周期 |
| N08 | 模块 | 按任务分层选择和按需发现工具 | 写作取材先加入全部获准工具；聊天目录超限时直接拒绝 | 管理工具目录的容量和选择，不是 R03 阅读工具结果 |
| N09 | 模块 | 交互任务与长任务调度、任务级时限 | 后台 run_forever 同步执行 run_one，按创建时间取一个任务；已有 watchdog，未见共同任务 deadline 契约 | 是工作流调度，不是记忆或单次上下文计量 |

## 2. N01：自动端点池必须保留 Agent 传输语义

### 2.1 触发条件与源码依据

触发条件是使用自动端点池、请求未固定 `provider_endpoint_id`、路线允许进入 DeepSeek 池，同时上层正在使用 Agent frame。手动模式、显式固定端点、GPT 路线不一定进入该分支，不能把问题描述为所有 Agent 调用都会失败。

[provider.generate](D:/桌面/论文/paper-workbench/backend/app/provider.py:324) 在发现 `agent_transport` 后调用专用适配器。[provider_adapter.transport](D:/桌面/论文/paper-workbench/backend/app/writing_agent/provider_adapter.py:9) 会把 frame 中的 messages/items/tools 转成实际消息、工具协议，并把响应包装为统一 Agent envelope。

但是 [provider.pool_generate](D:/桌面/论文/paper-workbench/backend/app/provider.py:403) 的自动池分支进入 [_pool_generate_once](D:/桌面/论文/paper-workbench/backend/app/provider.py:356)。这里从端点重新构造配置，再直接生成普通文本请求，没有沿用 Agent 传输分发。原有 frame 会变成用户消息中的 JSON 字符串，tools 也随之进入普通文本，而不是接口顶层工具字段。

同一重建过程还可能丢失阶段配置中的限制。上层 [model_routing.call](D:/桌面/论文/paper-workbench/backend/app/model_routing.py:166) 对 Agent 输出上限做了收紧，但池内再次使用端点配置；`apply_request_options` 只能重新应用显式 request_options，不能完整继承阶段 cfg。

离线结果：直连请求带顶层 tools、输出上限 512；自动池请求不带顶层 tools、输出上限为模拟端点的 8192，结果也不再包含统一 Agent envelope。

### 2.2 对论文工作台的影响

模型可能只能“看到工具说明文字”，却无法发出真正的原生工具调用；上层可能拿到普通业务 JSON 而不是预期 envelope，从而停止取材或进入错误解析。阶段输出上限也可能偏离配置。现有实际请求预检和费用预留仍会执行，不能据此断言绕过了全部费用保护；可能出现的是阶段限制变化或预检阻断。

### 2.3 实现方案

1. 将“选择端点”和“构造业务请求”分开。端点池负责端点、凭据、健康状态和有界尝试；业务传输统一负责普通文本、图像、Agent 消息与工具。
2. 增加共同配置解析函数，例如 `resolve_attempt_config(endpoint, frozen_request)`。地址、模型、协议、凭据取实际端点；阶段输出上限和超时按端点与阶段限制取更严格值；Agent 模式由业务请求类型决定。协议变化需重新确认工具能力，不能盲目复制不支持的参数。
3. 在 `_pool_generate_once` 的实际端点 request_scope 内，按请求类型分发到与直连相同的传输函数。调用必须继续经过 `single_model_attempt`、`request_execution.before_http`、实际费用预检和取消检查，避免重复计数。
4. 统一结果 envelope，使池内成功、直连成功、已知截断返回同一业务结构；保留实际端点及凭据指纹归因。
5. 增加 `request_kind` 和传输契约版本到请求身份。旧请求已发送或结果未知时沿用旧恢复规则；不可因传输代码更新重新发送未知调用。

建议输入契约包含 `request_kind=text|vision|agent`、`stage_limits`、`messages/items`、`tools`、冻结配置身份；这些是宿主内部字段，不暴露密钥，不要求全部传给模型。

### 2.4 验收

- 使用相同语义输入，对照手动配置、自动池、固定端点和 GPT 路线；Chat 与 Responses 分别验证顶层工具、消息顺序、call_id 和结果结构。
- 阶段上限 512、端点上限 8192 时，实际发送上限不得扩大到 8192；更换端点后也不扩大。
- 原生多工具调用、JSON 动作模式、结构修复、图像输入分别验证，不能只跑普通文本 probe。
- 配置不兼容必须在发送前明确拒绝或使用已授权的兼容策略；未知请求不得自动换端点重发。

课件对应：第 02 章模型初始化与调用配置；第 04 章 AIMessage/ToolMessage；第 05 章工具消息流。

## 3. N02：统一重试等待责任，避免池内连续重试

### 3.1 当前问题

[非流式池](D:/桌面/论文/paper-workbench/backend/app/provider.py:469) 只有在传入 `on_retry` 时才计算等待时间并调用回调；本身不等待。[任务入口](D:/桌面/论文/paper-workbench/backend/app/tasks.py:339) 没有传入该回调。[流式池](D:/桌面/论文/paper-workbench/backend/app/provider_stream.py:113) 则直接继续循环，没有等待分支。

外层 [tasks 的安全重试](D:/桌面/论文/paper-workbench/backend/app/tasks.py:382) 已有等待及取消检查，但只有池内抛出之后才会触发。池内可能先用完共同尝试额度，不能把外层等待视为内部已正确退避。

此外，[retry_delay](D:/桌面/论文/paper-workbench/backend/app/deepseek_pool.py:431) 的文档字符串写了 jitter，实现实际是确定性指数公式；`Retry-After` 在响应解析层被限制为最多 20 秒，在 helper 中还可能再次受 12 秒 cap 限制，日期格式也未解析。这里的“上限”会造成比服务商要求更早重试。默认配置是同端点 4 次重试加首次请求，共 5 次，失败阈值为 3；端点进入断路状态后，当前已进入的同端点内循环也没有重新判断健康状态。

离线将池内重试设为 2 次，显式错误携带 `retry_after=5`，流式和非流式都执行了 3 次；间隔为毫秒以下，等待 helper 调用次数为 0。该结果说明代码路径没有执行等待，不代表真实网络往返耗时也只有这些毫秒。

### 3.2 实现方案

新增一个共享 `RetryDecision`：包含错误阶段、是否明确未执行、是否允许同端点重试/轮换、下一次最早发送时间、剩余尝试次数、是否需要人工核对。池、外层 task 和 fallback 使用同一决策结果，明确只有一个层级负责等待。

建议由共同执行层负责可取消等待，`on_retry` 仅负责进度通知。每次真正发送前仍重新检查任务、断路器、实际端点费用和共同尝试额度。已发送后结果未知、有输出或已知部分结果均不进入普通重试。

具体步骤：

1. 使用统一函数解析 Retry-After 数字和 HTTP 日期，保留原始证据及解析结果。
2. 服务商明确要求的等待作为最早重发约束；若超过本地任务时限，则持久化暂停/延后执行，不把等待值截短后立即发送。
3. 未给明确等待值时使用指数退避和可注入随机源的 jitter，测试中固定随机源。
4. 等待期间每不超过 0.5 秒检查取消与停止；较长等待保存 `next_eligible_at`，让出后台执行权。
5. 401/403/404 等明确配置错误避免反复打同一端点；连接前失败、429、未知结果分别决策，不能统一套重试装饰器。
6. 按现有策略重新判断断路器，已打开的端点停止本轮后续重试；不通过新循环重置尝试计数。

### 3.3 验收

使用虚拟时钟验证流式/非流式的实际发送时刻，覆盖 Retry-After=5、超过本地上限、HTTP 日期、缺失/非法值、等待中取消、断路器打开、端点轮换和共同额度耗尽。模拟“输出后断流”必须保持 1 次发送。旧外层等待不能再叠加第二次等待。

课件对应：第 08 章 3.5 ToolRetryMiddleware、ModelRetryMiddleware、调用限额与 fallback。课程给的是机制，项目需要统一其作用范围。

## 4. N03：保留 Responses 流式 incomplete 的终态和用量

### 4.1 当前问题与复现

[非流式解析](D:/桌面/论文/paper-workbench/backend/app/provider.py:483) 在 status=incomplete 时先建立包含正文、usage、remote_id 和请求证据的 result，再抛出带 `response_result` 的错误。

[单配置流式](D:/桌面/论文/paper-workbench/backend/app/provider_stream.py:49) 与[池内流式](D:/桌面/论文/paper-workbench/backend/app/provider_stream.py:179) 对 `response.incomplete` 直接抛出 `unknown=True`，没有先提取事件中嵌套的 response。因而即使终态事件明确带有响应 ID 和用量，这些字段也未进入返回的部分结果。

模拟返回同一份 `input_tokens=13`、`output_tokens=7`、正文 partial 的 incomplete 数据：非流式保留了 usage；两种流式只保留 delta 回调中的 partial，错误没有 response_result 和 response_evidence。

### 4.2 影响

任务已有流式片段的持久化，不是正文全部丢失。缺口在于已收到的终态、响应 ID、usage 与费用依据没有进入共同保存路径，导致该次运行继续表现为待核结果，增加恢复和账单核对负担。能观察到终态也不等于服务商实际费用已确认，金额仍应遵循已有计费证据规则。

### 4.3 实现方案

将两套重复的流式事件解析收敛为一个状态累加器。状态至少包含 `remote_id`、正文片段、最后事件类型、终态、raw_usage、错误详情、HTTP 请求证据、是否收到业务内容。

处理 `response.completed`、`response.incomplete`、`response.failed` 时，先保存收到的完整事件及嵌套 response，再按状态分类。对于明确 incomplete，构造包含实际 partial 的 response_result，并保存为已知不完整候选；对于 failed/error，保留可验证字段，按提供商证据判断结果是否已知，不能一概视为“免费拒绝”。没有终态的断流仍然 unknown，继续禁止自动重发。

[tasks 异常保存](D:/桌面/论文/paper-workbench/backend/app/tasks.py:359) 也需要同步梳理：当前有任意 stream_chunks 就把错误改为 unknown。应把“收到明确终态”和“只有片段、终态缺失”分开；两者均不得自动采用不完整正文，也不得静默重放，但前者应保存实际返回的 usage 和证据。

### 4.4 验收

覆盖 completed、带/不带 usage 的 incomplete、failed、error、终态缺失、非法 JSON、重复终态、只有 reasoning 无正文、非 SSE 回退。相同已知终态在流式和非流式下应保存一致的有效字段；不得把缺失 usage 填为 0。使用已有账本检查未知费用预留不会因格式调整被错误释放。

课件对应：第 02 章 stream；第 04 章响应元数据与内容块；第 07 章多种流式状态。

## 5. N04：卡顿监测应识别真实流活动，并区分不同超时

### 5.1 当前问题

[watchdog](D:/桌面/论文/paper-workbench/backend/app/tasks.py:1750) 使用 `(phase, progress, MAX(generation_runs.created_at))` 判断任务是否仍在前进，默认 900 秒不变时结束 worker。

但 [delta 回调](D:/桌面/论文/paper-workbench/backend/app/tasks.py:327) 只写 stream_chunks，不更新上述 marker；持续输出的长请求因此也可能被当成卡住。[HTTP 客户端](D:/桌面/论文/paper-workbench/backend/app/provider.py:237) 的 timeout 是 HTTPX 的操作/读等待设置，不是整个流请求的总时长；持续收到数据的流有可能超过 900 秒。

以实际 watchdog 函数、虚拟时钟及固定任务 marker 模拟，每 30 秒都有流活动 tick，函数仍在约 930 秒触发退出：第一个 tick 建立基线，后续累计 900 秒。该复现确认 watchdog 不读取流活动；没有实际启动长请求或终止真实 worker。

### 5.2 实现方案

共同维护三种不同信号：

| 信号 | 作用 | 不能替代什么 |
| --- | --- | --- |
| lease heartbeat | 当前执行者仍存活、持有该代任务 | 不能证明业务推进 |
| transport activity | 收到数据、工具子进程有可验证进展 | 不能无限延长总任务时限 |
| semantic progress | 新候选、完成工具动作、完成检查点 | 不能要求流式每个 token 都有章节进度变化 |

为实际 attempt 增加 `last_transport_activity_at` 与事件计数，后台按时间节流写入，避免每个 token 更新任务主表。SSE 解析层记录收到有效事件，包括无可见正文但有合法传输活动的事件；具体协议心跳只更新传输活跃度，不伪装为语义完成。

watchdog 按任务当前状态检查：请求中使用传输活动和请求时限，等待 Retry-After 使用 next_eligible_at，工具执行使用工具时限，普通阶段使用业务进度。先标记局部超时并尝试可控退出；只有执行线程无法停止且需要恢复时才由 supervisor 重启。不得让一个坏任务随意清除其他任务的结果。

另外设置独立 `attempt_deadline` 与 `task_deadline`，防止持续心跳的请求永远占用执行权，详见 N09。超时发生在发送后仍按未知结果处理，不承诺远端已经取消。

### 5.3 验收

虚拟时钟验证：持续流活动超过旧阈值时不被误判；静默断流按空闲时限处理；持续心跳但超过总 deadline 仍停止；等待退避不触发卡顿重启；取消有响应；worker 真卡住仍可重启，检查点与未知请求保护保持有效。

课件对应：第 02 章 timeout、stream/async；第 07 章 streaming modes。进程 watchdog 是项目工程层的补充，课程未直接提供这一实现。

## 6. N05：模型请求参数需要统一契约与能力检查

### 6.1 已确认的差异

[阶段配置](D:/桌面/论文/paper-workbench/backend/app/writing_agent/profiles.py:25) 接受 `low/medium/high/max`。[请求选项](D:/桌面/论文/paper-workbench/backend/app/provider.py:200) 只保留 `low/high/max`，medium 不报错也不应用。普通 Chat 构造也使用后者枚举。

普通 [Responses 请求](D:/桌面/论文/paper-workbench/backend/app/provider.py:334) 没有构造 reasoning 字段；[Agent Responses](D:/桌面/论文/paper-workbench/backend/app/writing_agent/provider_adapter.py:14) 会发送 `reasoning.effort`。离线使用同样 high 配置，前者不发送、后者发送。流式和池化又各有一份参数拼装代码，维护差异的风险进一步放大。

这里确认的是项目内部契约不一致，不是宣称每个模型都支持 medium 或 max。temperature/top_p/seed 当前也没有共同开放，属于可评估能力，不能称为“已有配置失效”。

### 6.2 实现方案

建立 `GenerationOptions`，集中定义参数、来源和验证。返回 `requested_options`、`effective_options`、`unsupported_options`，默认不静默忽略用户已选择的参数。协议适配器把统一语义映射到实际 wire 参数；普通/流式/Agent 共享同一规则，端点池只解析实际端点身份。

能力记录至少按端点、模型、协议、凭据范围及检测证据版本区分；只有检测过的组合才能标记 supported，模型列表存在不能证明参数可用。设置或阶段参数不兼容时在发送前明确反馈，或者使用用户已选择的降级策略。不得为“兼容”而偷偷改变实验条件。

对于可重复对比，另行评估采样参数是否需要开放；即使可指定 seed 或 temperature，也不能声称模型生成具有绝对确定性。N05 首期先保证已经开放的推理、输出和超时参数一致。

### 6.3 验收

以参数矩阵覆盖 low/medium/high/max、thinking 开关、不同协议、普通/原生工具/流式/自动池；每个组合要么按已验证能力发送，要么发送前明确拒绝。UI 配置、阶段实际配置、请求日志和 wire body 应一致。切换模型后旧能力结论需失效或重新评估。

课件对应：第 02 章初始化参数、profile、RunnableConfig。不要把教学示例里的某一模型能力当成全部端点共同能力。

## 7. N06：工具失败要有可恢复的观察结果和受限纠错

### 7.1 当前问题

[工具参数校验](D:/桌面/论文/paper-workbench/backend/app/writing_agent/tools.py:80) 已检查字段、类型、权限、快照和 call_id 冲突。[LangChain 工具包装](D:/桌面/论文/paper-workbench/backend/app/ai_runtime/tools.py:16) 也已存在，不需要重新做一套工具框架。

缺口在[取材循环](D:/桌面/论文/paper-workbench/backend/app/writing_tool_runtime.py:154)：先保存 pending，再执行工具；执行异常没有转成模型可读的失败观察。失败时 pending.index 未前进，恢复会继续同一个动作。对字段缺失、只读查询参数错误等可纠正错误，这使模型没有下一轮修正机会。

离线模拟一次 `INVALID_TOOL_ARGUMENTS`，首次运行和检查点恢复共调用模型 1 次、执行相同失败工具 2 次，pending.index 均为 0。该证据限于实际循环的控制流，工具错误和存储由 mock 提供；真实 `_execute` 的字段校验分支已在源码确认。

### 7.2 实现方案

增加统一 `ToolOutcome`，区分 `ok`、`recoverable_error`、`blocked`、`outcome_unknown`、`awaiting_user`。只把明确可纠正、已知无外部副作用的错误转成观察，内容包含错误码、允许字段/范围、是否已执行、建议下一步，不把内部异常栈和密钥交给模型。

对可恢复错误，原子保存错误观察并推进 pending.index，再追加匹配原 tool_call_id 的 ToolMessage；Responses 追加相同 call_id 的 function_call_output。JSON 模式也追加等价错误观察，让下一轮模型可以修改参数或缩小查询。

为纠错设独立但受总轮数、工具次数和模型尝试预算约束的上限，例如同一参数错误最多反馈 1 次、相同错误签名再次出现则保留缺口退出。失败工具调用也计入工具次数，不能通过异常无限调用。

以下错误保持阻断：撤权、来源版本冲突、lease 失效、跨项目调用、同 call_id 改参数、未知远端写入、MCP 待审批/待输入。不能把这些当普通参数错误继续发给模型自动绕过。对已有外部副作用的调用，先核对幂等结果，不能自动重放。

工具参数合法性仍由宿主校验；纠错只提供受限反馈，不扩大权限。新的动作生成新的 call_id，旧 call_id 的参数不可更改。

### 7.3 验收

验证缺字段→收到配对错误观察→下一轮提交正确参数→成功；检查点恢复后不再次执行已记录的失败调用。批量工具调用中，前项成功、后项可恢复失败时仍保持完整配对。撤权和 unknown 分支必须立即停止，不能因新增错误处理而被吞掉。

课件对应：第 05 章“如何处理工具失败”的三层防护；第 04 章 tool_call_id；第 07 章 ReAct 的观察与修正。这里的业务纠错与 N02 的网络重试应分别处理。

## 8. N07：本地模型应校验实际文件身份

### 8.1 当前问题

[下载器](D:/桌面/论文/paper-workbench/backend/app/model_install.py:26) 已校验下载大小和 Git/LFS 哈希，并固定仓库 revision。这部分是已有能力。

但 [status](D:/桌面/论文/paper-workbench/backend/app/model_install.py:13) 的 ready 仅检查清单和文件存在，fingerprint 只对清单中的哈希字典计算，没有重新核验实际文件。[检索模型缓存](D:/桌面/论文/paper-workbench/backend/app/retrieval.py:19) 与 model_key 信任这个 fingerprint。

因此在拷贝/恢复/损坏/手工替换导致文件变化、清单未更新时，状态仍可能是 ready，模型指纹也不变。离线在临时目录替换 model.onnx 后观察到该行为，没有改动真实已安装模型。

### 8.2 实现方案

区分 `manifest_present`、`artifacts_present`、`verified_on_disk`、`loaded`。只有实际哈希与清单匹配才进入 verified_on_disk；坏文件不能继续作为同一模型身份使用。

首版在进程首次加载模型前完整校验实际文件大小与 SHA-256；状态页可显示最近验证收据，避免每次查询对大模型重新哈希。校验收据包含清单哈希、文件路径、大小、修改时间、验证时间和验证器版本。文件元数据变化后重新校验；用户主动“重新校验”必须完整读取文件，即使元数据未变化。

模型安装使用新目录准备、校验完成后原子切换；加载实例、embedding 命名空间与 rerank 缓存绑定经过验证的资产版本。已加载对象与磁盘新版本区分，不原地覆盖仍在使用的模型。备份恢复后首次加载重新验证。

首版无需自动删除或下载损坏模型，先提供明确的不可用状态和重校验/重新准备入口。运行中的任务按其冻结版本处理，不因为资产变化复用旧向量。

### 8.3 验收

覆盖文件被修改但仍存在、缺文件、清单损坏、校验中取消、校验后替换、备份恢复和新旧实例并存。实际内容变化必须被校验发现；不能继续返回同一个已验证身份。测试只使用临时小文件，不下载真实模型。

课件对应：第 10 章 Embedding 与 Vector Store。运行时资产完整性属于项目对教学链路的工程补充，不是课件中现成的实现。

## 9. N08：工具目录分层选择与按需发现模块

### 9.1 当前已有能力及缺口

[宿主工具目录](D:/桌面/论文/paper-workbench/backend/app/writing_agent/tools.py:54) 已支持 allowed_tools；[MCP 目录](D:/桌面/论文/paper-workbench/backend/app/mcp_integration/catalog.py:37) 已按任务冻结目录、绑定、阶段、权限和操作列表过滤。

缺的是允许集合内部的任务相关选择。[取材循环](D:/桌面/论文/paper-workbench/backend/app/writing_tool_runtime.py:77) 会加入当前所有获准宿主/MCP 工具，之后才做整体上下文容量判断。[聊天桥](D:/桌面/论文/paper-workbench/backend/app/mcp_integration/bridge.py:55) 对序列化目录设有 24000 字节限制，超限时要求缩小范围，已有明确拒绝保护，但没有自动的按需发现过程。

工具扩展后，目录可能占据大量输入；取材循环可能在第一次实际读取前就因容量上限退出。这是源码可确认的容量路径，真实发生频率、费用收益及工具选择准确率尚未测量。

### 9.2 实现方案

设计三级目录：固定基础工具、按任务选择的工具、按需发现的扩展工具。基础工具保留搜索、原文读取、来源验证等当前必需能力；扩展工具由问题、阶段、资料类型和明确用户范围决定。优先使用确定性标签和目录检索，确有收益再增加模型选择器，避免无条件多花一次调用。

选择器只能在已授权、已冻结目录里缩小范围；工具发现不授予新权限。持久化 `catalog_hash`、`selected_aliases`、`selection_reason`、`required_tools` 与实际 schema 字节数。恢复时使用相同选择结果并重新检查撤权。

无法完整容纳必需工具时明确保留缺口，不能删除原文读取工具后仍宣称资料核验充分。动态 MCP schema 保持原声明语义，不能为了缩小体积随意截断 schema；传输兼容问题交给 N01/N05 解决。

### 9.3 验收

构造 10/50/100 个工具的目录，检查最终请求大小、选择覆盖、错误选择率和实际额外模型调用。工具仅获准但不相关时不进入主请求；被撤权工具发现和执行均不可用。比较完成同一任务所需的轮数、费用和人工补证量，结果归入 R04 的真实评价，不预先承诺改善幅度。

课件对应：第 08 章 3.4 LLMToolSelectorMiddleware；第 05 章清晰描述与单一职责。项目可以先做确定性筛选，不必照搬额外模型。

## 10. N09：任务调度与任务级 deadline 模块

### 10.1 当前边界

[run_one](D:/桌面/论文/paper-workbench/backend/app/tasks.py:1629) 按 created_at 领取一个 queued 任务，[run_forever](D:/桌面/论文/paper-workbench/backend/app/tasks.py:1780) 同步等待本次 dispatch 完成。后台队列中的短任务可能排在整篇写作、长整理、索引构建之后；同步 API 路线是另外的执行入口，因此不能说产品内所有调用都受同一个串行队列约束。

项目已有 lease、heartbeat、监督进程、卡顿恢复、检查点、共同尝试次数和费用上限，也有受控并行。缺少的是按交互目标分配执行机会，以及跨模型调用、工具调用、退避等待的共同任务时限。HTTP 操作 timeout、900 秒卡顿阈值、轮数上限和任务总时限是不同概念。

### 10.2 实现方案

先补调度数据与可观测基线：记录 task_class、queue_wait、active_time、blocked_time、attempt_deadline、task_deadline，以及暂停原因。类型由服务端根据业务入口确定，不能允许客户端随意声明最高优先级。

首期保持现有单 worker，将长流程按已有章节/批次检查点切成可让出的有界工作单元；明确等待退避、审批或输入时保存状态并让出执行权。在单元边界按“交互任务优先但后台任务定期获得机会”的规则选择，避免后台饥饿。只改 SQL 优先级而不缩短单次 dispatch 不能解决正在执行的长任务阻塞。

如后续确需多个执行通道，必须先按项目、章节、写作会话、同一外部写入建立资源锁和总费用预留。沿用现有 lease fencing；不能仅增加线程数便宣布并发安全。DB 写事务和 provider attempt scope 下既有顺序退化规则继续有效。

deadline 在每次模型/工具发送、退避等待、阶段转换、恢复领取时检查。持久化绝对截止时间，进程内用单调时钟计时；恢复不自动重置期限。发送后超时、未知远端写入仍保留未知状态和预留，不能自动执行替代调用。

### 10.3 验收

先离线构造长任务和多个短任务，比较短任务 P50/P95 排队时间、后台进度及饥饿情况；再在授权的真实工作负载下验证。覆盖让出后恢复、取消、费用耗尽、租约代次变化、同章节竞争、deadline 跨重启。已完成候选不得因重新调度而重复生成或覆盖。

课件对应：第 02 章 batch/async；第 08 章调用限额；第 09 章持久化上下文。课程的 batch 并发示例不能直接替代项目任务调度。

## 11. 与现有模块的整合方式

```mermaid
flowchart LR
    A[任务入口与冻结策略] --> B[N09 调度与任务时限]
    B --> C[现有写作图与工具循环]
    C --> D[N08 工具目录选择]
    D --> E[N06 工具结果与受限纠错]
    E --> C
    C --> F[N05 统一请求参数]
    F --> G[N01 端点选择与统一传输]
    G --> H[N02 重试决策与等待]
    H --> I[N03 流式状态累加]
    I --> J[现有账本与检查点]
    I --> K[N04 真实活动监测]
    L[N07 已校验模型资产] --> M[现有混合检索]
    M --> C
```

上述名称是建议的模块职责，不要求为每项新建独立服务。可以在现有 provider、request_execution、writing_tool_runtime、tasks、model_install 中提取共同函数，避免出现新旧两套权威状态。

| 现有模块 | 继续承担的职责 | 本轮新增衔接 |
| --- | --- | --- |
| request_execution / generation_runs | 发送前预检、实际 attempt、费用预留与请求证据 | 统一传输类型、重试决策、终态证据 |
| writing_steps / runtime_checkpoint | 步骤与动作恢复 | 已记录的错误观察、工具选择与 deadline |
| task_transitions / supervisor | lease、代次隔离、进程恢复 | 活动分类、让出执行权、局部超时 |
| MCP registry / executor | 冻结目录、授权、幂等、外部副作用状态 | 按任务缩小工具集合；保留待审批与 unknown 语义 |
| retrieval / model_install | 本地检索与模型下载 | 验证过的实际资产身份进入加载和向量命名空间 |
| R04 / R08 规划能力 | 质量评价与本地关联记录 | 新路径的验证结果和实际运行数据接入，不重复建评价系统 |

## 12. 开发顺序、任务拆分与验收门槛

| 批次 | 开发任务 | 交付物 | 进入下一步的条件 |
| --- | --- | --- | --- |
| A | N01：复用统一传输，保留阶段限制；N05：统一已开放参数 | 请求契约、适配器、路由矩阵验证 | 普通/Agent/池化均保留真实语义，参数不被静默改变 |
| B | N02：共同重试决策与可取消等待 | RetryDecision、发送时刻验证 | 有界尝试与等待一致，unknown 不重放 |
| C | N03：共同流式累加器；N04：活动与超时分离 | 终态保存、活动收据、虚拟时钟验证 | 已知 usage 保留，健康长流不误杀，真卡顿仍可恢复 |
| D | N06：失败观察与有限纠错；N07：加载前资产校验 | 工具错误契约、模型验证收据 | 恢复不重做已保存动作，坏模型不沿用旧身份 |
| E | N08：分层工具选择；N09：单元让出与调度 | 目录选择收据、调度基准 | 容量与排队指标可测，权限、费用与 lease 不退化 |

每个批次均先加入独立失败样例，再实现修复；用新的“正确行为验收”替换本轮用于暴露异常的断言。当前脚本不能直接作为修复完成标准，因为其成功条件是问题仍可复现。

建议的测试组：

| 验证组 | 核心覆盖 |
| --- | --- |
| transport_contract | Chat/Responses × 普通/Agent × 手动/自动池/固定端点；工具字段、消息配对、阶段限制 |
| retry_timing | 429/连接前失败/配置错误/unknown；Retry-After、jitter、取消、断路器、共同额度 |
| stream_terminal | completed/incomplete/failed/断流；正文、usage、证据、预留、恢复 |
| liveness_deadline | 持续事件、无正文事件、真正静默、退避等待、总期限与重启 |
| tool_recovery | 可纠错参数错误、不可恢复权限错误、多调用部分失败、检查点恢复 |
| model_artifacts | 内容变化、缺失、清单损坏、校验与加载竞争、备份恢复 |
| catalog_scheduler | 大目录容量、必需工具覆盖、短任务排队、后台饥饿、资源竞争 |

不宜将所有课程中间件机械叠加进 create_agent。现有系统在多个层级已有调用计数、费用、权限和恢复控制；新增机制应先明确作用范围与执行顺序，避免重复 retry、重复预留、错误吞掉和回调顺序变化。

## 13. 课件覆盖与不重复建设的结论

### 13.1 十章对照

| 课件 | 本轮主要核对主题 | 项目归属及结论 |
| --- | --- | --- |
| [01 LangChain 概述](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-01-LangChain概述/尚硅谷-01-LangChain概述.md) | 模型、工具、记忆和编排的组合 | 项目已有这些模块，不以“增加 Agent”代替具体修复 |
| [02 模型创建与调用](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-02-模型的创建与调用/尚硅谷-02-模型的创建与调用.md:641) | 参数、stream、batch、async、调用配置 | 新增 N01/N05/N09；单次 token 容量仍属 R07 |
| [03 LangSmith](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-03-LangSmith的使用/尚硅谷-03-LangSmith的使用.md:149) | 请求观测、运行关联和调试 | R08 已规划，本轮不要求开通云端追踪 |
| [04 Message 与提示词模板](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-04-Message与提示词模板/尚硅谷-04-Message与提示词模板.md:636) | 原生工具消息、call_id、响应元数据 | N01/N03/N06；已有正常路径配对，不声称全部协议缺失 |
| [05 Tools](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-05-Tools/尚硅谷-05-Tools.md:2268) | 描述、职责、失败处理与多调用 | N06/N08；宿主参数与权限校验已存在 |
| [06 结构化输出](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-06-结构化输出/尚硅谷-06-结构化输出.md:118) | Pydantic、Schema 和响应策略 | 主要归 R05；不重新列为新的“类型化问题” |
| [07 智能体](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-07-智能体/尚硅谷-07-智能体.md:919) | ReAct、观察循环与 streaming | N03/N04/N06；原生 Responses items 已有保留机制 |
| [08 中间件](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-08-中间件/尚硅谷-08-中间件.md:2704) | 重试、工具选择、调用限额与执行顺序 | N02/N08/N09；不能叠加出两套计数与重试 |
| [09 上下文与记忆](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-09-上下文与记忆/尚硅谷-09-上下文与记忆.md:3011) | 持久化、状态/运行时上下文、工具访问 | 相关性与历史读取属 R06；恢复时限衔接属 N09 |
| [10 RAG](D:/桌面/尚硅谷2026Langchain教程的课件-md文档/尚硅谷-10-RAG/尚硅谷-10-RAG.md:2502) | Embedding、索引、检索与生成 | R01—R03 已覆盖核心问题；本轮增加 N07 资产身份 |

### 13.2 本轮排除或保留的判断

- **MCP 已有实现。** 当前有 registry、catalog、executor、bridge、客户端和服务端等源码。外部服务业务验收仍需另行证明，但不能继续写“尚未实现 MCP”。
- **正常原生工具消息不是全丢。** 当前适配器和循环已经保留 ToolMessage 配对以及 Responses output items；N01 是自动端点池的特定路径问题。
- **宿主与 MCP 均已有幂等与冲突校验。** 不能建议让模型修改同一 call_id 后重新执行，也不能增加无条件外部写入重试。
- **已有 Human-in-the-loop 和人工采用机制。** 待审批的外部操作与正文候选采用不能被自动纠错逻辑绕开。
- **已有 Docker 隔离、超时/输出限制清理。** controlled_execution.execute 已使用命名容器，并在限制到达时 rm -f；没有将“超时必然遗留容器”列为本轮问题。
- **已有并行保护。** ai_runtime.parallel 在 DB 写事务和 attempt scope 等条件下会退化顺序执行，并等待已开始的工作；N09 需在这些约束下演进。
- **已有未知请求防重放、代次隔离、候选保留。** 新设计必须复用这些机制；不把现有检查点改造成另一份业务权威状态。

## 14. 离线证据与后续验证边界

复现入口：[verify_offline.py](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/verify_offline.py)。结果：[offline-results.json](D:/桌面/论文/paper-workbench/docs/audits/langchain-second-review-20261108/offline-results.json)。

在项目根目录使用符合本会话规则的 PowerShell Core 运行：

```powershell
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
& .runtime/python/python.exe -I -X utf8 docs/audits/langchain-second-review-20261108/verify_offline.py
```

脚本会生成/更新同目录结果文件，其退出码 0 表示 7 组当前问题行为都得到复现。脚本将 PAPER_DATA_DIR 定向到临时目录，在导入应用模块前完成隔离；不初始化生产库。模型计费函数被替换，结果中的 0 费用只是模拟值，不是实际模型报价。

尚未完成的验证包括：真实提供商各协议能力、真实长流的出现频率、真实工具目录规模、任务排队负载、本地模型替换频率，以及修复后的论文质量与费用变化。需要这些数据才能评价问题发生概率和优化收益；当前证据足以安排实现与回归，但不足以承诺生成质量提升百分比。

建议先完成 A—C 批次，再将 R01—R08 的质量优化接到一致的调用链路上。否则更好的检索、阅读和响应 Schema 仍可能在端点切换、连续重试或长流恢复中失去预期行为。
