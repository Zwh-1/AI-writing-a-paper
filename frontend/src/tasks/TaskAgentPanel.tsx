import "./taskAgents.css";
import AgentCommunication from './AgentCommunication';

type Row = Record<string, any>;
const roles: Record<string, string> = {
  supervisor: "任务协调", document_agent: "资料整理", rule_agent: "规则提取",
  knowledge_agent: "知识整理", writing_agent: "写作与核验", visual_agent: "图表生成",
  research_agent: "研究分析", local_worker: "本地执行", tool_agent: "外部工具",
};
const states: Record<string, string> = {
  queued: "等待执行", running: "执行中", completed: "已完成", limited: "部分完成",
  cancelled: "已取消", paused: "已暂停", stale: "待重新核对", failed: "执行失败",
  awaiting_input: "等待输入", outcome_unknown: "远端结果待核对", budget_blocked: "等待预算",
};
const stages: Record<string, string> = {
  understand: "理解任务与范围", chapter_reading: "读取章节", retrieval: "检索与读取材料",
  draft: "生成候选", review: "核验候选", prepare: "准备材料", investigate: "调查依据",
  verify: "核查依据", judgment: "形成判定", argument: "组织论证", finish: "整理结果",
};

export default function TaskAgentPanel({ task }: { task: Row }) {
  const data = task.subagents;
  if (!data?.policy?.required && !data?.executions?.length) return null;
  const items: Row[] = (data.executions ?? []).filter((item: Row) => item.role !== "supervisor");
  const finished = items.filter((item) => item.status === "completed").length;
  return <details className="task-agent-panel" aria-label="子 agent 执行进度">
    <summary>子 agent 执行进度 <span>{items.length ? `${finished} / ${items.length} 已完成` : "等待分配"}</span></summary>
    {!items.length ? <p>开始执行后，将按任务阶段自动分配子 agent。</p> : <ol>
      {items.map((item) => <li key={item.id} style={{ marginInlineStart: `${Math.min(3, Math.max(0, item.depth - 1)) * 12}px` }}>
        <div><strong>{item.execution === "local_worker" ? "本地执行" : roles[item.role] ?? "领域子 agent"}</strong>
          {item.execution === "model_stage" && <small>模型步骤</small>}
          <span className={item.status === "running" ? "task-agent-active" : ""}>{states[item.status] ?? item.status}</span></div>
        <p>{item.depth === 1 && item.label === task.kind ? `${roles[item.role] ?? "领域处理"}任务`
          : stages[item.label] ?? (item.execution === "model_stage" && /^[a-z][a-z0-9_.:-]*$/i.test(item.label) ? "模型分析" : item.label)}</p>
      </li>)}
    </ol>}
    <AgentCommunication data={data.collaboration} />
  </details>;
}
