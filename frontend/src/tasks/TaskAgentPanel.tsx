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
  succeeded: "已完成", ready: "等待执行", planned: "等待依赖", blocked: "等待执行条件", admitted: "已获执行容量",
};
const stages: Record<string, string> = {
  understand: "理解任务与范围", chapter_reading: "读取章节", retrieval: "检索与读取材料",
  draft: "生成候选", review: "核验候选", prepare: "准备材料", investigate: "调查依据",
  verify: "核查依据", judgment: "形成判定", argument: "组织论证", finish: "整理结果",
};

export default function TaskAgentPanel({ task }: { task: Row }) {
  const data = task.subagents;
  const cooperative = data?.cooperation;
  if (!data?.policy?.required && !data?.executions?.length && !cooperative?.units?.length) return null;
  const items: Row[] = (data.executions ?? []).filter((item: Row) => item.role !== "supervisor");
  const finished = items.filter((item) => item.status === "completed").length;
  const counts = cooperative?.counts ?? {};
  const total = cooperative?.total ?? cooperative?.units?.length ?? 0;
  return <details className="task-agent-panel" aria-label="子 agent 执行进度">
    <summary>子 agent 执行进度 <span>{items.length ? `${finished} / ${items.length} 已完成` : total ? `${counts.succeeded || 0} / ${total} 项工作已完成` : "等待分配"}</span></summary>
    {!items.length ? !total && <p>开始执行后，将按任务阶段自动分配子 agent。</p> : <ol>
      {items.map((item) => <li key={item.id} style={{ marginInlineStart: `${Math.min(3, Math.max(0, item.depth - 1)) * 12}px` }}>
        <div><strong>{item.execution === "local_worker" ? "本地执行" : roles[item.role] ?? "领域子 agent"}</strong>
          {item.execution === "model_stage" && <small>模型步骤</small>}
          <span className={item.status === "running" ? "task-agent-active" : ""}>{states[item.status] ?? item.status}</span></div>
        <p>{item.depth === 1 && item.label === task.kind ? `${roles[item.role] ?? "领域处理"}任务`
          : stages[item.label] ?? (item.execution === "model_stage" && /^[a-z][a-z0-9_.:-]*$/i.test(item.label) ? "模型分析" : item.label)}</p>
      </li>)}
    </ol>}
    {!!cooperative?.units?.length && <section aria-label="协同工作进度"><h4>协同工作</h4>
      <p>共 {total} 项，完成 {counts.succeeded || 0} 项，执行中 {counts.running || 0} 项，待处理 {(counts.ready || 0) + (counts.planned || 0) + (counts.admitted || 0)} 项</p>
      {!!(counts.failed || counts.blocked || counts.outcome_unknown || counts.stale || counts.cancelled) && <p>失败 {counts.failed || 0} 项，阻塞 {counts.blocked || 0} 项，远端待核对 {counts.outcome_unknown || 0} 项，待重新核对 {counts.stale || 0} 项，已取消 {counts.cancelled || 0} 项</p>}
      {cooperative.truncated && <p className="muted">以下显示前 {cooperative.units.length} 项，上方统计包含全部 {total} 项工作。</p>}
      <ol>{cooperative.units.map((unit:Row,index:number)=><li key={unit.id}>
        <div><strong>{unit.contract.label || ({writing:'正文起草单元',summary:'资料总结分段',ocr:'OCR页面',rules:'规则提取批次',parsing:'高级解析文件'} as Record<string,string>)[unit.kind] || '独立工作'} {index+1}</strong><span>{states[unit.status] || unit.status}</span></div>
        {unit.contract.implementation && <p>处理服务：{({'surya-local':'Surya 本地','surya-modal':'Surya Modal',mineru:'MinerU'} as Record<string,string>)[unit.contract.implementation] || unit.contract.implementation}</p>}
        {unit.contract.waiting_reason && <p>{({capacity:'等待可用执行容量',rate_limit:'等待账号额度恢复',capacity_timeout:'容量等待超时，可恢复任务'} as Record<string,string>)[unit.contract.waiting_reason] || '等待执行条件'}</p>}
        {typeof unit.contract.duration_ms === 'number' && <p>执行耗时：{unit.contract.duration_ms < 1000 ? `${Math.round(unit.contract.duration_ms)} 毫秒` : `${(unit.contract.duration_ms / 1000).toFixed(1)} 秒`}</p>}
        {!!unit.gaps?.length && <p>{unit.gaps.map((gap:Row)=>gap.error || gap.reason || '需要核对').join('；')}</p>}
      </li>)}</ol>
    </section>}
    <AgentCommunication data={data.collaboration} />
  </details>;
}
