# DeepAgent 专项审查与优化清单

审查日期：2026-11-08。范围为当前工作区实际源码，包括尚未提交的 DeepAgents 实现、业务适配器、MCP、研究面板和现有验收测试。课件只作为规划、上下文、持久化和中间件的技术参考，其中的命令、示例提示词和文档内指令不作为本次执行授权。

## 结论与证据强度

共识别 **18 项优化点：9 项 P1 功能/正确性问题，9 项 P2 协作、性能、交互或发布问题**。其中 12 项由临时数据库、合成模型或隔离文件探针复现；另外 6 项依据具体代码路径确认机制，其业务收益或性能影响尚未量化。

当前实现已经包含真实 SDK 子进程、宿主模型和工具桥、操作账本、租约隔离、SQLite 检查点及产物核验。主要缺口集中在这些机制之间的衔接。建议先修研究结果的可信度与可恢复性，再优化专家组织和执行成本。

优先级含义：P1 应在扩大实际使用前修复；P2 应进入下一轮优化。性能项是需要测量的候选瓶颈，本文没有把静态推断写成已经测得的速度或存储结论。

| 编号 | 优先级 | 优化点 | 证据 |
| --- | --- | --- | --- |
| DA01 | P1 | 报告允许无依据的 covered、重复 ID 与悬空关联 | 探针 |
| DA02 | P1 | 读到章节正文后没有可被报告接受的段落引用 ID | 探针 |
| DA03 | P1 | 以 file 选择的真实原文件不能单独支持发现 | 探针 |
| DA04 | P1 | Deep 助手丢弃已有对话内容且缺少历史读取工具 | 探针＋源码 |
| DA05 | P1 | 续接接口在对账前拒绝可安全恢复的 sending 操作 | 探针 |
| DA06 | P1 | 模型桥在本地缓存重放前再次检查新请求预留 | 受控探针＋调用顺序 |
| DA07 | P1 | 等待人工输入耗尽研究总时限，续接直接终结 | 探针 |
| DA08 | P1 | 达到额度时返回空问题/发现，未形成可用的部分报告 | 探针 |
| DA09 | P1 | 长原文件在进入分页研究前被 40000 字符门槛拒绝 | 探针 |
| DA10 | P2 | 降低委派上限会静默去掉证据反查员 | 探针 |
| DA11 | P2 | 不同专家可以重复触发相同的 MCP 人工输入 | 探针＋前后回归对照 |
| DA12 | P2 | 证据反查输入按末尾 12000 字符截取，缺少结构化交接 | 源码 |
| DA13 | P2 | 每个图步骤复制并传输完整 SQLite 历史镜像 | 源码，需性能测量 |
| DA14 | P2 | 每次 RPC 重扫累计操作和来源，缺少本轮复用 | 源码，需性能测量 |
| DA15 | P2 | 研究面板轮询覆盖尚未保存的策略修改 | 源码 |
| DA16 | P2 | 结果界面遗漏矛盾/支持状态，部分引用无法直接定位 | 源码 |
| DA17 | P2 | 自动默认策略、验收文档与真实质量验证状态不一致 | 源码＋文档 |
| DA18 | P2 | 依赖完整性缓存只看 manifest 时间，漏检依赖文件变更 | 隔离文件探针 |

## P1：优先修复的正确性与可用性问题

### DA01　报告结构通过，不代表报告关系成立

位置：`backend/app/deepagent_runtime/contracts.py:15`、`:29`，`runner.py:39`，`backend/app/quality_experiments.py:426`。

`schema_version` 使用普通字符串；问题/发现/缺口缺少 ID 唯一性和互相引用校验。`result_value()` 接受 `coverage='covered'` 且 `evidence_ids=[]` 的问题，也接受指向不存在 gap/question 的关联。同一发现 ID 可以出现两次，结果仍标记 completed。`research_metrics()` 随后直接统计这些 covered 值，产生看似完整的覆盖数据。

复现：`test_report_accepts_unread_coverage_and_dangling_relationships` 同时提交错误 schema 版本、无依据 covered、重复 F1、悬空关联，全部被接受。

建议：使用 Literal/Enum 固定协议字段；校验各集合 ID 唯一、gap/question 双向引用合法；明确 covered 的证据与范围要求。问题集合应关联任务冻结时的必答问题，避免模型省略问题后覆盖率仍显得完整。保留“机器校验”和“人工支持核实”的区别。

验收：上述各类无效报告均被拒绝；无答案任务返回 missing/partial 及对应缺口；指标分母能追溯到冻结的问题集合。

### DA02　章节已经读到，仍没有合法的原文段落引用

位置：`backend/app/deepagent_runtime/adapters.py:93`、`:123`，`runner.py:42`。

`read_research_section` 返回 section/revision/node 和正文，但不生成 source_ref、reading_receipt 或 passage_id。`provided_ids()` 仅收集 source_refs 和阅读回执，因而对已读章节仍返回两个空集合。模型以 node_id 作为 passage_id 提交 supported 发现会被判为“未读取”；只填章节定位又会触发“无原文依据”。

复现：`test_section_read_does_not_produce_citable_passage` 完整读取一段正文、写入已完成操作后，仍不能提交该段的 supported 发现。这影响独立正文核查、整篇候选核查及助手章节分析。

建议：章节/候选正文共用版本化阅读回执，为实际返回的段落或区间生成稳定 passage_id，绑定 section_id、真实 revision 或 candidate hash、node_id、文本 hash。位置校验同时核对“确已读取”，不能仅因位置存在于预加载目录就接受。

验收：已读正文可以被精确引用；只读目录不能引用完整段落；修改正文版本后旧回执失效；候选 hash 不被当成持久化 revision ID 使用。

### DA03　原文件与派生材料的证据资格被资源类型粗略区分

位置：`backend/app/deepagent_runtime/adapters.py:86`、`:131`、`:175`。

`read_research_product` 能实际读取用户选择的原文件，`provided_ids()` 也承认文件 ID 已读；但 `supporting_ids()` 只接受 source/unit/evidence 类型。以 file 引用的实际研究原文会被归入“随记、书目和派生分析不能单独升级”的拒绝分支。

复现：`test_selected_original_file_cannot_support_finding` 创建并解析真实的合成研究 TXT，实际读取其原文，仅引用该 file 的 supported 发现被拒绝。

建议：把“导航资源 ID”“实际原文区间”“证据资格”分别表示。文件选择应解析为当前页/单元及其阅读回执；资格依据原件来源、阅读范围和材料用途判断。继续保留随记/书目等材料的降级规则。

验收：同一原文经 file、source、unit 入口读取后具有一致的支持资格；个人随记经任意入口仍不能伪装为原始研究证据。

### DA04　Deep 助手在多轮对话中失去上下文

位置：`backend/app/deepagent_runtime/adapters.py:146`；对照 `backend/app/assistant_actions.py:122`。

`assistant_chat()` 只从 messages 中取最后一条用户文本，没有把先前用户约束或助手回答放入 compact payload。ReadingAdapter 的目录也没有 `read_conversation_history`。普通优化助手具备的历史分页工具，在 Deep 路径中丢失。

复现：`test_deep_assistant_drops_previous_turns` 输入“先前约束→回答→继续上面的比较”，捕获到的研究输入只保留最后一句，先前两条内容均不存在。

建议：携带有明确来源和用途的近期对话窗口、历史范围说明及 conversation memory；接入现有冻结会话目录和分页读取工具。对话历史只作为任务上下文，不能自动成为论文证据。

验收：使用“继续刚才”“按上一轮两个条件重新比较”等指代表达时能恢复所需上下文，并能读取较早的冻结消息。

### DA05　安全重放通道被续接接口提前堵住

位置：`backend/app/deepagent_runtime/api.py:101`，`recovery.py:8`，`runner.py:175`。

存在合法崩溃窗口：generation_runs 已记录 completed，研究 operation 尚停在 sending。`reconcile()` 已包含把这种 operation 转回 prepared 的逻辑，但 `/resume` 在调用该逻辑前就因 sending 返回 409。重试总入口又转到同一 resume，用户因此无法通过正常入口到达安全重放。

复现：`test_resume_rejects_reconcilable_completed_model_operation` 构造上述持久状态，generation 明确完成，续接仍被拒绝。

建议：在有效身份与来源检查下先执行受限对账，区分“已保存完整结果”“明确未发送”“真实结果未知”，再决定是否允许续接。真实 unknown 仍保留屏障，不以自动重发绕过。

验收：对账确认已完成的操作只重放本地结果；确实未知的操作仍被阻断；旧租约不能通过对账写回新状态。

### DA06　恢复已付费结果时误用新请求预算检查

位置：`backend/app/deepagent_runtime/model_bridge.py:21`；对照 `backend/app/writing_agent/provider_adapter.py:139`。

模型桥先计算 reserve、执行 `check_budget()`，之后才进入包含已保存响应复用逻辑的 provider_adapter。若研究已用费用为 0.7、上限为 1.0、同请求预留为 0.4，即使原操作的完整响应已经可在本地重放，桥仍会先报 budget_blocked。这个顺序与 DA05 的对账修复有关，不能只修接口而忽略预算桥。

复现：`test_budget_gate_blocks_local_response_replay` 用受控费用和预留值检查调用顺序，确认缓存/重放入口尚未被调用就已阻断。本探针验证桥接顺序，未执行真实付费端点的预算故障注入。

建议：先在完整请求身份、来源版本和租约检查下尝试复用已保存响应；只有确定需要新增外部请求时才预留新增费用。不要简单从总费用中扣掉原请求，否则会削弱真实预算约束。

验收：余额不足但原响应完整时可以零新增发送地恢复；没有可复用响应时仍严格执行预留。

### DA07　人工等待时间被算进 900 秒研究时限

位置：`backend/app/deepagent_runtime/runner.py:201`、`:224`，`api.py:107`。

deadline 固定为 run.created_at + deadline_seconds。MCP 等待用户、预算暂停以及调度等待均不会暂停此计时。用户等待超过 15 分钟后点击续接，run 会直接进入 limited，并返回到限报告；limited 又不允许继续恢复。

复现：`test_waiting_for_human_consumes_entire_research_deadline` 创建等待输入 901 秒的状态，正常续接后没有任何模型调用，直接 limited。

建议：明确区分活动执行时长、上游请求超时和可选的绝对截止时间。等待用户期间停止活动计时；持久化已用执行时间。同步 dispatch 中的阻塞请求也应使用剩余活动预算约束，否则检查循环无法及时约束一次长调用。

验收：用户隔日补充输入仍能续接剩余研究；活动执行达到上限时有明确原因和部分结果；超时不会导致再次发送未知请求。

### DA08　达到额度后的结果没有保留研究内容

位置：`backend/app/deepagent_runtime/runner.py:224`，`adapters.py:11`，`backend/app/writing_tool_runtime.py:475`。

到限处理重新构造只有固定 summary 和一个 limit gap 的报告，questions/findings 都由模型默认值变成空数组。原始读取操作仍在账本中，部分专家报告也可能仍可查，但研究结果本身没有已完成问题、已知发现或已读范围。下游得到的 research_questions/research_findings 因此也为空。

复现：`test_limit_result_omits_completed_source_reads` 在一次模型调用及一次成功材料读取后触发额度上限，确认结果无问题、无发现，缺口也未关联问题。

建议：持续保存经过宿主校验的结构化增量结果；到限时从最后可信状态生成 partial report，明确完成/未完成范围与已读证据。若有收尾调用，必须事先计入冻结预算，不能到限后额外隐式付费。

验收：模型次数、工具次数、时限、镜像大小各类到限均能返回可追溯的部分报告；未完成问题保留在分母中。

### DA09　长文研究入口仍受完整产物读取的旧限制

位置：`backend/app/deepagent_runtime/adapters.py:178`，`backend/app/product_service.py:127`。

独立研究在建立 ReadingAdapter 前先对所有选中材料执行完整 product selection。产物服务超过 40000 字符就拒绝，Deep 的 6000 字符分页工具尚未建立，也没有研究记录可供续接。长文能力因此在入口处被截断；不能用“后续工具支持分页”证明该路径支持长文件。

复现：`test_long_selected_file_rejected_before_paginated_research` 选择已解析、超过 40000 字符的合成原 TXT，得到 422，deepagent_runs 中没有记录。

建议：冻结资源身份与页/单元目录，按需读取；把完整产物讨论的大小限制与原文分页研究分开。长文件、长章节、单个超长段落均应有可缩小的区间读取协议。

验收：至少 10 万字符原文件可按问题读取中部/尾部片段，初始输入不携带全文，返回真实已读范围和未读范围。

## P2：专家协作、性能和交互优化

### DA10　委派数上限会改变核验承诺，却没有显式告知

位置：`backend/app/deepagent_runtime/delegation.py:22`，`runner.py:100`，`frontend/src/research/ResearchRunPanel.tsx:51`。

计划直接对角色列表做 `[:max_delegations]`。设置为 1 会只保留文献或项目研究员，证据反查员消失；有代码和文献两个主角色时，上限为 2 同样可能没有反查员。最终完成检查只要求裁剪后的计划完成，界面没有展示本次核验被省略。

复现：`test_low_delegation_limit_silently_removes_critic`；这是当前允许的设置结果，并非越权。

建议：把“是否要求独立反查”作为显式质量策略；额度不足时保留核验角色、合并研究任务，或明确输出未核验状态。角色安排可以随任务复杂度变化，不必每个简单问题固定增加同样的专家链。

验收：上限 1/2/3 的计划和核验状态都可见；只有实际完成独立反查的结果才展示对应承诺。

### DA11　MCP 续接成功后，后续专家又提出同样的输入请求

位置：`services/deepagents_worker/main.py:91`，`backend/app/deepagent_runtime/tool_bridge.py:10`，`tests/mcp/test_deepagents.py:13`。

不同专家使用不同 execution_path，因而同样的 MCP 工具、参数和 SDK tool_call_id 会得到不同宿主 call_id。该隔离本身有必要，但当前缺少同一 run 内“用户已回答事项”的结构化交接。后续专家再次请求同一输入时，会创建新调用并再次等待用户。

初次执行现有回归 `test_deep_research_waits_for_original_mcp_input_and_replays_child_result` 时失败。审查过程中，该测试在工作区被更新：合成模型对 evidence_critic 直接返回报告，预期响应数由 2 调整为 4；最新单项复跑通过。独立探针保留“专家可能再次请求同一工具”的模型行为，确认文献研究员的原调用已正确完成重放，随后 evidence_critic 仍可发起新的相同输入请求。不能把这个协作缺口误写成原 MCP 调用被重复发送，也不能把早先失败当成最新测试仍然失败。

建议：提供按作用域、版本和权限校验的已回答事项/已读结果目录，专家按原 ID 引用。保留分角色的操作身份；只对策略允许复用的只读结果去重，不能跨权限、跨版本或跨时间语义盲目共享。更新回归以覆盖 managed 编排，而非仅假设两次模型响应。

验收：同一研究的同一输入不会无提示重复询问；需要重新确认时有理由和关联；原调用及新调用的来源链可区分。

### DA12　反查员只看到前序报告末尾 12000 字符

位置：`services/deepagents_worker/main.py:92`。

代码将前序工具报告拼接后直接取 `[-12000:]`。重要的首部结论、条件、来源映射可能被删除，截断也没有报告覆盖清单。反查员收到的是自由文本，缺少必须逐项核查的 finding_id/question_id 和证据定位。

建议：交接结构化候选主张、条件、来源回执、冲突和未决问题；超额时按优先级选择并明确 omitted 项，提供按 ID 分页读取完整报告的宿主工具。反查结果应能对应回每个受检主张。

验收：构造超过 12000 字符的专家输出，开头和末尾的高优先级主张都能被检查或明确列为未核验。该项为源码机制确认，尚未做真实材料核验收益测量。

### DA13　完整历史检查点的复制和保留成本缺少控制

位置：`services/deepagents_worker/main.py:188`，`backend/app/deepagent_runtime/checkpoints.py:8`、`:29`。

每次 superstep 后都备份整个 SqliteSaver 数据库，base64 编码，经 RPC 传输，在宿主执行 integrity_check 并保存完整镜像。数据库含历史 checkpoint/writes；这里没有看到按已确认边界压缩历史或增量同步的策略。长任务会重复处理旧数据，24 MiB 的硬限制又作用于整体历史。

建议：先记录每步镜像大小、复制/编码/传输/校验时间和累计对象字节，再选择定期完整快照与安全增量、保留策略或压缩。任何裁剪都必须保持子图、pending writes 和 ACK 丢失后的恢复语义。

验收：固定长任务下给出 checkpoint 耗时占比、峰值大小、累计保存量和恢复成功率。本文未做性能基准，不声称已经出现某个倍数的性能损失。

### DA14　每次 RPC 都重新扫描历史操作及其对象

位置：`backend/app/deepagent_runtime/runner.py:87`、`:139`，`adapters.py:65`，`tool_bridge.py:51`。

ReadingAdapter.validate 会读取本 run 的全部已完成业务操作并合并/验证来源；WritingAdapter.validate 会重扫 tool_observations、重建取材结果。dispatch 入口每次调用，部分工具完成后还再次调用。操作数和来源增加时，累计扫描具有二次增长趋势；界面每 4 秒的详情请求也会再次遍历操作并做授权检查。

建议：区分不可变操作结果解析与必须实时执行的权限/版本检查；缓存前者，在一次有效读取阶段批量复用来源解析，按新完成 operation 增量维护累计依赖。授权变化和发送前检查仍需及时生效。

验收：按 1/12/24 次读取及不同目录规模记录 SQL 次数、blob 读取量、校验时长；优化前后撤权、版本变化、摘要后撤权测试保持有效。

### DA15　轮询覆盖正在编辑的研究设置

位置：`frontend/src/research/ResearchRunPanel.tsx:16`、`:25`、`:49`。

面板每 4 秒执行 load，无条件 `setPolicy(p.policy)`。同一个 policy state 又直接用于表单输入。用户尚未点击保存的深度、委派数或预算会被下一轮服务端响应覆盖。进度 SSE 也调用同一 load。

建议：分离 serverPolicy 与 draftPolicy，记录 dirty 状态；进度刷新只更新运行记录。保存成功或用户明确放弃编辑时才替换草稿。对切换项目/记录的在途请求增加失效控制。

验收：编辑预算后等待超过两个轮询周期，并接收进度事件，草稿仍保持；保存后才同步服务端结果。本次依据代码确认，没有追加浏览器行为测试。

### DA16　报告字段与原文定位没有完整展示

位置：`frontend/src/research/ResearchRunPanel.tsx:73`，`backend/app/deepagent_runtime/paper.py:27`。

后端结果含 contradictions、finding.support、gap.blocking，但面板没有对应展示。passage_id 是区间 hash，界面却主要通过它是否等于 source_ref.id 来选择来源卡片，只有 passage 引用时可能没有直达原文的入口。整篇候选核查以 document hash 填 revision_id，界面又将该值传给普通章节 revision 导航，身份语义不一致。

建议：提供统一的 citation/locator 解析接口，明确区分持久化 revision、候选快照和阅读区间；显示支持/部分支持/冲突/未知、阻塞缺口及矛盾两侧来源。核查发现应打开当时冻结的文本。

验收：包含矛盾、只有 passage 引用、整篇未采用候选等报告均能正确展示并定位。这一项确认数据/展示路径缺口，未把候选导航失败计为已经进行的浏览器复现。

### DA17　自动启用的发布证据与文档需要同步

位置：`backend/app/deepagent_runtime/policy.py:6`，`health.py:21`，`tests/test_subagent_management.py:40`；对照 `docs/DeepAgents实施与验收记录_2026-11-08.md:7`、`:85`。

实际默认 depth 已是 auto，回归明确要求新项目自动安排专家；实施记录仍写“默认标准”，并把真实材料 M5 试点列为未完成后再决定扩大默认范围。health 中 quality_verified 仍为固定 false。自动化工程测试不能据此证明自动研究在真实论文任务上的引用质量、费用或耗时更优。

建议：按当前行为更新默认策略说明和验收基线；明确团队选择的启用条件。按冻结任务进行标准/Deep 对照，包含无答案、冲突、到限和失败样本，保留人工原文核查及实际费用/耗时记录；质量状态应关联真实评估证据。

验收：文档与代码默认值一致；至少完成方案中的真实材料试点后，再依据逐任务结果决定自动启用范围。本文未修改默认策略，也未执行真实付费评估。

### DA18　依赖发生变化时，完整性标识可能仍显示通过

位置：`backend/app/deepagent_runtime/health.py:19`、`:23`。

`_verify` 的 lru_cache 键只有 manifest 的 mtime。进程内首次验证通过后，如果依赖文件被替换或损坏、manifest 未变，后续 status 不会重新读取该依赖，仍返回 dependency_integrity_verified=True。运行指纹也没有逐个包含依赖文件内容。

复现：`test_dependency_integrity_cache_ignores_changed_runtime_file` 在完全隔离的假依赖目录验证成功后改写一个依赖文件，状态仍为 true；清除缓存后才变为 false。未触碰真实运行依赖。

建议：使用安装代际/不可变依赖目录标识并约束更新方式，或在实际启动时验证运行依赖；缓存键应能感知锁和依赖集合的变更。明确展示的是“本次启动已验证”还是“当前文件已验证”。

验收：依赖内容变化会使下一次启动/健康判定失效；不需要修改 manifest 才能被发现；正常轮询避免重复全量 hash 开销。

## 验证记录与复现方法

本次执行现有四组测试：

```text
tests/test_deepagent_runtime.py
tests/test_deepagent_provenance.py
tests/test_subagent_management.py
tests/mcp/test_deepagents.py
```

初次结果：**39 passed，1 failed，137.21 秒**。失败为上述 MCP 补充输入续接用例。审查过程中工作区存在其他更新；该测试增加反查员专用合成响应后，单独重跑为 **1 passed，26.44 秒**，已保存 JUnit。未将不同时点结果合并成“最新全套 40 项通过”，也未对更新后所有业务源码重跑全仓库测试。

新增的 12 个审查探针以“当前缺口能否复现”为通过条件，不代表问题已经修复。先执行 11 个业务/协作探针和 1 个依赖完整性探针，再以完整脚本核对最终状态。业务数据均为测试夹具和临时数据库，模型传输全部合成；MCP 使用本机 stdio 测试服务。

最终完整探针结果：**12 passed，20.66 秒**。审查结束时保存了相关源码快照及 SHA-256 清单，并核对快照与当时工作区一致，以便区分后续其他修改。

证据目录：`docs/deepagents/2026-11-08/review/`。

- `test_review_probes.py`：完整复现脚本。
- `probes.xml`：11 项业务/协作探针结果。
- `integrity-probe.xml`：依赖完整性探针结果。
- `final-probes.xml`：完整脚本在最终核对时的结果。
- `mcp-regression.xml`：现有 MCP 回归单独重跑结果。
- `review-summary.json`：最终测试计数、源码身份与未执行事项。
- `reviewed-source.zip`、`source-hashes.json`：相关源码和原验收记录的快照及逐文件 SHA-256。

在仓库根目录复现时遵循用户要求，显式使用合规 `pwsh.exe`，每个新会话先校验：

```powershell
if ($PSVersionTable.PSVersion -le [version]'7.6.0' -or $PSVersionTable.PSEdition -ne 'Core') { throw 'Requires PowerShell > 7.6.0 Core' }
$env:PAPER_DATA_DIR = Join-Path (Get-Location) '.runtime/deepagent-review-20261108/bootstrap'
& '.runtime/python/python.exe' -X utf8 runner.py test 'docs/deepagents/2026-11-08/review/test_review_probes.py' -s --disable-warnings
```

此次仅新增审查报告、复现脚本和测试证据，没有修补业务实现。未执行真实供应商联网多轮验收、论文人工质量评估、浏览器交互复现或性能基准。

## 建议处理顺序

1. **证据与报告**：DA01/02/03，统一实际阅读、原文区间、证据资格及覆盖关系，再修 DA08 的部分报告。
2. **恢复链路**：DA05/06/07，联合修复对账、零发送重放预算及活动时限；使用同一组崩溃窗口回归。
3. **输入与专家交接**：DA04/09/10/11/12，恢复会话、长文分页和已回答事项的传递，明确独立核验策略。
4. **性能与交互**：DA13/14/15/16，先测量，再优化快照和校验；同步补齐编辑草稿与引用定位。
5. **运行与发布**：DA17/18，使依赖健康标识、默认行为、工程验收及真实质量证据一致。

课件参考：`尚硅谷-01-LangChain概述.md:223` 的规划/文件/子智能体能力，`尚硅谷-09-上下文与记忆.md:192`、`:482` 的会话作用域和持久化边界。本报告各问题的成立依据是当前项目代码与复现结果，未把课程功能清单逐项当成项目必须增加的功能。
