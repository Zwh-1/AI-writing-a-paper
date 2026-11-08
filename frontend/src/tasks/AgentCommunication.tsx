type Row = Record<string, any>;
const roles: Record<string, string> = { supervisor: '任务协调', coordinator: '研究协调者', literature: '文献研究员', project: '项目实现研究员', evidence_critic: '证据反查员', all: '所有 agent', document_agent: '资料整理', writing_agent: '写作与核验', rule_agent: '规则提取', knowledge_agent: '知识整理', local_worker: '本地执行', research_agent: '研究分析' };
const kinds: Record<string, string> = { report: '成果回报', question: '提问', answer: '答复', conflict: '待协调冲突', resolution: '协调结论' };
function Report({ message }: { message: Row }) {
  let value: Row;
  try { value = JSON.parse(message.body); } catch { return <p>{message.body}</p>; }
  if (!value || typeof value !== 'object' || Array.isArray(value) || (message.scope === 'task' ? !value.stage : !value.report_id)) return <p>{message.body}</p>;
  if (message.scope === 'task') return <p>{value.stage}：{value.complete ? '已交回阶段结果' : '已交回部分结果'}{Object.keys(value.counts ?? {}).length > 0 ? `；${Object.values(value.counts).join(' / ')} 项成果或引用` : ''}</p>;
  return <><p>{value.summary}</p>{value.findings?.map((item: Row) => <p key={item.id}>{item.statement}</p>)}{value.gaps?.map((item: Row) => <p key={item.id}>{item.blocking ? '阻塞缺口：' : '待补充：'}{item.reason}</p>)}<small>完整条件与引用见下方专家报告。</small></>;
}
export default function AgentCommunication({ data }: { data?: Row }) {
  if (!data?.messages?.length) return null;
  const unresolved: string[] = data.unresolved_ids ?? [];
  return <details className="agent-communication" aria-label="agent 协作记录">
    <summary>agent 协作记录 · {data.messages.length} 条{unresolved.length > 0 ? ` · ${unresolved.length} 项待处理` : ''}</summary>
    <p>共享成果与讨论供后续 agent 使用；分析结论仍需核对原文。</p>
    <ol>{data.messages.map((message: Row) => <li key={message.id} id={`agent-message-${message.id}`}>
      <strong>{roles[message.sender.role] ?? '领域子 agent'} → {roles[message.recipient] ?? '领域子 agent'} · {kinds[message.kind] ?? '协作消息'}</strong>
      {unresolved.includes(message.id) && <span> · 待处理</span>}
      {message.reply_to && <a href={`#agent-message-${message.reply_to}`}> 查看关联问题</a>}
      {message.kind === 'report' ? <Report message={message} /> : <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{message.body}</p>}
    </li>)}</ol>
  </details>;
}
