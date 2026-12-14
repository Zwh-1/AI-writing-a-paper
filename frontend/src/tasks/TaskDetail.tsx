import {ContextTrace} from '../writing/WritingContext';
import WritingPreview from '../writing/WritingPreview';
import { Button, Badge, Modal, JsonDetail } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse } from "../core/presentation";
import { useTask } from "./useCommand";
import TaskAgentPanel from "./TaskAgentPanel";
import TaskExecutionTimeline from "./TaskExecutionTimeline";
import "./taskRecovery.css";
import DocumentPreview from "../paper/DocumentPreview";
import EvidenceTrace from "../writing/EvidenceTrace";
import { CandidateMerge } from "../Completion";
import { useState, useEffect, useRef } from "react";
import { Download, CheckCircle2 } from "lucide-react";
import { apiUrl, api, send } from "../client";
import { navigateWorkspace } from "../workspace/WorkspaceContext";
import { roles as materialRoleLabels } from "../work-assistant/shared";

export default function TaskDetail({ task, onClose }: { task: Row; onClose: () => void }) {
  const { pid, act, refresh, notify } = useApp();
  const [t, setT] = useState(task),
    [selected, setSelected] = useState<string[]>([]);
  const result = t.result ?? {};
  const observed=useTask(["running","queued"].includes(t.status)?t.id:'');
  useEffect(()=>{if(observed.task && observed.task.id === t.id)setT({...observed.task,result:typeof observed.task.result==='string'?JSON.parse(observed.task.result):observed.task.result});},[observed.task]);
  const [recovering, setRecovering] = useState(false);
  const recoveryPending = useRef(false);
  const showRecoveryTask = async (next: Row) => {
    const detail: Row = {
      ...next,
      payload: typeof next.payload === "string" ? parse(next.payload) : next.payload,
      result: typeof next.result === "string" ? parse(next.result) : next.result,
    };
    setT(detail);
    const url = new URL(window.location.href);
    url.searchParams.set("task", detail.id);
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  };
  useEffect(() => {
    if (!["materials_rules_autopilot", "autopilot_exception_repair"].includes(t.kind)) return;
    const nextId = t.recovery?.task?.id;
    if (!nextId || nextId === t.id || ["queued", "running"].includes(t.status)) return;
    let current = true;
    api("/tasks/" + nextId).then(next => {
      if (current) void showRecoveryTask(next);
    }).catch(error => { if (current) notify(error.message, true); });
    return () => { current = false; };
  }, [t.id, t.recovery?.task?.id, t.status]);
  const [before, setBefore] = useState("");
  useEffect(() => {
    if (result.section_id)
      api("/sections/" + result.section_id + "/content").then((d) =>
        setBefore(d.revision?.text ?? ""),
      );
  }, [result.section_id]);
  const apply = async (partial = false) => {
    const d = await act(
      () =>
        send("/sections/" + result.section_id + "/accept", {
          task_id: t.id,
          base_revision_id: result.base_revision_id,
          ...(partial ? { node_ids: selected } : {}),
        }),
      "已形成新的正文版本",
    );
    if (d) {
      refresh();
      onClose();
    }
  };
  if (t.kind === "work_assistant_classify") {
    return <Modal title="资料用途分类" wide onClose={onClose}>
      <TaskAgentPanel task={t}/>
      <div className="inline"><Badge value={t.status}/><strong>{t.phase || "根据资料内容整理用途建议"}</strong></div>
      {t.error && <div className="alert">{t.error}</div>}
      <p>分类结果保存为待确认建议，可在智能收件箱调整用途和关联章节。</p>
      {(result.items || []).map((item: Row) => <section className="panel" key={item.file_id}>
        <strong>{item.name || "项目原件"} · {materialRoleLabels[item.role] || "待核对用途"}</strong>
        <p>{item.reason}</p>{item.fallback_reason && <p className="muted">{item.fallback_reason}</p>}
      </section>)}
      <Button variant="primary" onClick={() => {navigateWorkspace(pid,{page:"overview",view:"assistant",productType:"inbox"});onClose();}}>返回收件箱确认用途</Button>
    </Modal>;
  }
  if (t.kind === "material_summary_batch") {
    return <Modal title="批量资料总结" wide onClose={onClose}><TaskAgentPanel task={t}/>
      <div className="inline"><Badge value={t.status}/><strong>{t.phase || '多文献协同整理'}</strong></div>
      {t.error && <div className="alert">{t.error}</div>}
      <p>已完成 {result.completed_files || 0} / {result.files || t.payload?.file_ids?.length || 0} 份资料。已保存的整篇总结和分段结果会在恢复时复用。</p>
      <ul>{(result.results || []).map((row:Row)=><li key={row.file_id}>{row.name || '资料'}：{row.cached ? '复用已有总结' : '总结已保存'}{row.model ? ' · '+row.model : ''}</li>)}</ul>
      <p className="muted">总结仍需对照原文核对；每份资料可在资料库独立查看。远端状态未确认时，继续保留请求和费用记录。</p>
    </Modal>;
  }
  if (t.kind === "paper_image") {
    const asset = result.asset;
    return <Modal title="gpt-image-2 图片结果" wide onClose={onClose}>
      <TaskAgentPanel task={t} />
      <div className="inline"><Badge value={t.status} /><strong>{t.phase || "GPT 生图与修改"}</strong></div>
      {t.error && <div className="alert">{t.error}</div>}
      {asset && <><img alt={asset.name} src={apiUrl("/images/" + asset.sha256)} style={{display:"block",maxWidth:"100%",maxHeight:540,objectFit:"contain",margin:"16px auto"}} /><p>{asset.name} · {parse(asset.metadata).width} × {parse(asset.metadata).height} px</p><p>图片保存在“论文图表”的本项目列表中，核对后可从正文编辑插入正文。</p><a className="btn" href={apiUrl(`/projects/${pid}/paper-visuals/${asset.id}/download?format=png`)} download>下载 PNG</a></>}
      {["budget_blocked","failed","outcome_unknown","cancelled"].includes(t.status) && <div className="actions"><Button onClick={() => void act(() => send(`/tasks/${t.id}/retry`,{acknowledge_possible_duplicate_charge:true}),"已重新排队 gpt-image-2 图片任务")}>重新生图（可能再次计费）</Button><Button onClick={() => void act(async () => {const bill=await send(`/projects/${pid}/tasks/billing-reconcile`,{profile:"image-generation"});if(!bill.reconciled)throw new Error(bill.reason||"账单未能匹配，继续保留费用预留");return bill;},"独立生图接口账单已核对")}>核对生图接口账单</Button></div>}
      <details><summary>查看生图记录</summary><pre className="source-content">{JSON.stringify(result,null,2)}</pre></details>
    </Modal>;
  }
  if (t.kind === "materials_rules_autopilot" || t.kind === "autopilot_exception_repair") {
    const materials = result.materials ?? {};
    const rules = result.rules ?? {};
    const budget = t.recovery?.budget ?? result.budget ?? {};
    const active = ["queued", "running"].includes(t.status);
    const recovery = t.recovery ?? {};
    const target = recovery.task?.id !== t.id ? recovery.task : null;
    const liveReserved = recovery.blockers?.filter((blocker: Row) => blocker.kind === "expense_evidence").reduce((total: number, blocker: Row) => total + Number(blocker.reserved || 0), 0);
    const recover = async (reconcileBilling = false) => {
      if (recoveryPending.current || active) return;
      recoveryPending.current = true;
      setRecovering(true);
      try {
        const next = await act(async () => {
          const resumed = await (reconcileBilling ? api("/tasks/" + t.id + "/retry", { method: "POST", body: JSON.stringify({ reconcile_billing: true }), timeout: 120000 }) : send("/tasks/" + t.id + "/retry", {}));
          if (!resumed?.id) throw new Error("恢复接口未返回有效任务，请刷新任务状态后重试");
          await showRecoveryTask(resumed);
          return resumed;
        }, "");
        if (next) {
          if (next.status === "budget_blocked") notify(reconcileBilling ? (next.recovery?.billing_check?.message || "核对未完成，费用预留保持不变") : (next.error || "已保留结果，恢复任务等待费用核实"), true);
          else notify(next.status === "running" ? "已打开正在执行的恢复任务" : "已打开恢复任务，排队状态将在此更新");
        }
      } finally {
        recoveryPending.current = false;
        setRecovering(false);
      }
    };
    return <Modal title="任务结果与托管恢复" wide onClose={onClose}>
      <TaskAgentPanel task={t} />
      <div className="inline"><Badge value={t.status} /><strong>{t.phase || "资料与规则 AI 托管"}</strong></div>
      {t.error && !recovery.blockers?.some((blocker: Row) => blocker.message === t.error) && <div className="alert">{t.error}</div>}
      {observed.error && <div className="alert" role="alert">{observed.error}</div>}
      {active && <p role="status">{t.status === "queued" ? "恢复任务已排队，正在等待执行；进度会自动更新。" : "正在恢复未完成范围；进度会自动更新。"}</p>}
      {recovery.blockers?.map((blocker: Row) => <div className="alert compact" role="alert" key={blocker.kind}>{blocker.message} 待核实预留 {Number(blocker.reserved ?? 0).toFixed(6)}。</div>)}
      {!!recovery.requests?.length && <details><summary>查看阻塞请求与处理方法（{recovery.blockers?.[0]?.request_count ?? recovery.requests.length} 笔）</summary>
        {recovery.requests.map((request: Row) => <article key={request.id}><p>{request.material_name || "历史模型请求"} · {request.stage || "待核实"}</p><p>模型 {request.model || "未记录"} · 预留 {Number(request.reserved || 0).toFixed(6)} {request.currency || ""}</p><p>请求编号：<code>{request.id}</code> · {request.remote_response_id_available ? "已保存远端响应编号" : "没有保存远端响应编号"}</p></article>)}
        <p>可以导入匹配的逐请求账单；确实无法取得账单时，可在费用与账单中由你填写原因并登记结转。结转金额和依据需要你明确选择。</p>
      </details>}
      {recovery.billing_check && !!recovery.blockers?.length && <section className="alert compact task-recovery-billing" aria-label="账单核对结果"><strong>{recovery.billing_check.message}</strong><p>最近核对：{new Date(recovery.billing_check.checked_at).toLocaleString("zh-CN")}</p><ul>{recovery.billing_check.attempts?.map((item: Row, index: number) => <li key={index}>{item.kind === "receipt" ? "逐请求回执" : "账号账单"}：{item.reason || (item.recovered || item.reconciled ? "已取得匹配证据" : "未取得匹配证据")}</li>)}</ul><p>已保存的预留和历史请求保持可追溯；未重复发送未知请求。</p></section>}
      {target && <div className="alert compact"><p>这份历史任务已有恢复记录，状态：<Badge value={target.status} />。{target.error || target.phase}</p><Button disabled={recovering} onClick={() => void act(async () => { await showRecoveryTask(await api("/tasks/" + target.id)); }, "")}>查看恢复任务</Button></div>}
      <div className="task-recovery-summary">
        <div><strong>资料 · 当前版本核验</strong><span>{materials.automatic_completed ?? 0}/{materials.total ?? 0} 已完成</span><small>当前 AI 覆盖 {materials.ai_percent ?? 0}%</small>{recovery.preserved_results && <small>已保存 {recovery.preserved_results.saved_summaries} 份历史总结、{recovery.preserved_results.saved_part_files} 份资料的分段结果；历史内容保留，当前核验数不包含待更新记录。</small>}</div>
        <div><strong>规则 · 当前版本核验</strong><span>{rules.automatic_completed ?? 0}/{rules.total ?? 0} 已完成</span><small>当前 AI 覆盖 {rules.ai_percent ?? 0}%</small>{recovery.preserved_results && <small>已有 {recovery.preserved_results.existing_rule_decisions} 条历史判定；当前计数仅包含与现有原文、适用范围一致的复核结果。</small>}</div>
        <div><strong>预算</strong><span>预算占用 {Number(budget.used ?? 0).toFixed(2)}</span><small>待核实预留 {Number(liveReserved ?? budget.unknown_reserved ?? 0).toFixed(6)}</small>{Number(budget.pending_bill_reserved || 0) > 0 && <small>执行中预留 {Number(budget.pending_bill_reserved).toFixed(6)}（随响应结算）</small>}</div>
      </div>
      <p className="muted">已保存的资料总结、规则判定和原文依据会被复用。恢复只处理未完成范围，远端未知请求不会自动重复发送。</p>
      {!active && t.status !== "acknowledged" && !result.complete && <div className="actions"><Button variant="primary" disabled={recovering} onClick={() => void recover(!!recovery.blockers?.length)}>{recovering ? (recovery.blockers?.length ? "正在核对账单…" : "正在恢复…") : recovery.blockers?.length ? "核对账单并继续" : "恢复未完成范围"}</Button>{!!recovery.blockers?.length && <Button disabled={recovering} onClick={() => { onClose(); navigateWorkspace(t.project_id || pid, { page: "settings", view: "expenses" }); }}>前往费用与账单</Button>}<Button disabled={recovering} onClick={() => onClose()}>稍后处理</Button></div>}
      <details><summary>查看原始托管结果</summary><pre className="source-content">{JSON.stringify(result,null,2)}</pre></details>
      <details><summary>查看任务输入</summary><pre className="source-content">{JSON.stringify(t.payload??{},null,2)}</pre></details>
    </Modal>;
  }
  if (t.kind === "rules_ai") {
    const unresolved = result.unresolved_items ?? [];
    const budget = result.budget ?? {};
    const recover = () => act(
      () => send("/tasks/" + t.id + "/retry", {
        acknowledge_possible_duplicate_charge: true,
        retry_unknown: true,
        retry_invalid: true,
      }),
      "已保存当前规则结果，并重新排队恢复未完成批次",
    );
    return <Modal title="规则整理结果与恢复" wide onClose={onClose}>
      <TaskAgentPanel task={t} />
      <div className="inline"><Badge value={t.status} /><strong>{t.phase || "AI 结构化规则整理"}</strong></div>
      {t.error && <div className="alert">{t.error}</div>}
      <div className="task-recovery-summary">
        <div><strong>新增候选</strong><span>{result.added ?? 0} 条</span><small>本次新增 {result.added_this_attempt ?? 0} 条</small></div>
        <div><strong>原文片段</strong><span>{result.processed_source_units ?? 0}/{result.selected_source_units ?? 0}</span><small>批次 {result.completed_batches ?? 0}/{result.total_batches ?? 0}</small></div>
        <div><strong>待恢复</strong><span>{unresolved.length} 个</span><small>复用批次 {result.reused_batches ?? 0} 个</small></div>
      </div>
      {unresolved.length ? <div className="alert compact">已保存可用规则。以下原文片段没有得到完整远端结论，恢复时会复用已完成批次，只处理这些未完成范围。</div> : <div className="success-box"><CheckCircle2 size={20} /><span>当前结果没有列出未完成片段。</span></div>}
      {unresolved.length > 0 && <ul className="task-unresolved-list">{unresolved.slice(0,20).map((item:Row,i:number)=><li key={item.source_id||i}><strong>{item.source_id ? "来源 "+item.source_id.slice(0,10)+"…" : "未定位来源"}</strong><span>{item.state} · {item.error}</span></li>)}</ul>}
      {["incomplete","outcome_unknown","budget_blocked","failed"].includes(t.status) && <div className="actions"><Button variant="primary" onClick={recover}>恢复未完成批次</Button>{Boolean(budget.pending_bill_calls||budget.pending_bill_reserved||t.status==="budget_blocked")&&<Button onClick={()=>void act(async()=>{
        const billing=await send("/projects/"+pid+"/tasks/billing-reconcile",{profile:t.payload?.provider_profile==="gpt"?"gpt-fallback":"primary"});
        if(billing.budget)setT(current=>({...current,result:{...current.result,budget:billing.budget}}));
        if(!billing.reconciled)throw new Error(billing.reason||"账单尚未核对，已保留费用预留");
      },"账单核对完成，可用预算已刷新")}>核对账单并刷新预算</Button>}<Button onClick={onClose}>稍后处理</Button></div>}
      <details><summary>查看原始规则结果</summary><pre className="source-content">{JSON.stringify(result,null,2)}</pre></details>
      <details><summary>查看任务输入</summary><pre className="source-content">{JSON.stringify(t.payload??{},null,2)}</pre></details>
    </Modal>;
  }
  return (
    <Modal title="任务结果与候选审阅" wide onClose={onClose}>
      {['write','write_paper','write_paper_review','outline_ai','paper_plan','agent_step','agent_paper_review','agent_joint_review'].includes(t.kind)&&<ContextTrace key={t.id} pid={pid} task={t}/>}
      {["write","write_paper","write_paper_review","agent_step"].includes(t.kind)&&<WritingPreview key={t.id} pid={pid} tid={t.id}/>}
      <TaskAgentPanel task={t} />
      <TaskExecutionTimeline pid={pid} taskId={t.id} />
      <div className="inline">
        <Badge value={t.status} />
        <span>{t.phase}</span>
      </div>
      {t.error && <div className="alert">{t.error}</div>}
      {result.sections && <CandidateOutline task={t} />}
      {result.polish_validation && <p className="muted">{result.polish_validation.passed ? `独立润写检查：已核对 ${result.polish_validation.paragraphs_checked} 个原段落及其数值、单位、限定标记和保留片段。采用前仍需核对原意。` : "独立润写检查未通过，以下结果需重新处理，不能直接采用。"}</p>}
      {!!result.polish_issues?.length && <div className="alert">润写中发现的待核对问题：{result.polish_issues.join("；")}</div>}
      {result.document && result.validation_error && (
        <div className="alert">{result.validation_error}</div>
      )}
      {(result.evidence_bundle || result.writing_quality) && <EvidenceTrace pid={pid} sectionId={result.section_id} bundle={result.evidence_bundle} quality={result.writing_quality} argumentPlan={result.argument_plan} coverage={result.context_coverage} />}
      {result.document && (
        <CandidateMerge task={t} act={act} onClose={onClose} />
      )}
      {result.document ? (
        <>
          <p className="muted">
            接受前检查依据、数字和限定条件。版本冲突时不会覆盖新稿。
          </p>
          <div className="diff-grid">
            <section>
              <h4>当前正文</h4>
              <pre>{before || "尚无正文"}</pre>
            </section>
            <section>
              <h4>候选正文</h4>
              {result.document.content?.map((n: Row) => (
                <div className="candidate-paragraph" key={n.attrs.nodeId}>
                  <input
                    type="checkbox"
                    aria-label="选择候选段落"
                    checked={selected.includes(n.attrs.nodeId)}
                    onChange={(e) =>
                      setSelected(
                        e.target.checked
                          ? [...selected, n.attrs.nodeId]
                          : selected.filter((x) => x !== n.attrs.nodeId),
                      )
                    }
                  />
                  <DocumentPreview document={{type:"doc",content:[n]}} sectionId={result.section_id} figures={result.figure_index??[]} assets={result.preview_assets??[]} citations={result.citation_numbers??{}}/>
                </div>
              ))}
            </section>
          </div>
          {result.missing_materials?.length > 0 && (
            <div className="alert">
              待补资料：{result.missing_materials.join("；")}
            </div>
          )}
          <div className="actions">
            <Button variant="primary" onClick={() => apply(false)}>
              接受完整候选稿
            </Button>
            <Button disabled={!selected.length} onClick={() => apply(true)}>
              追加选中的 {selected.length} 段
            </Button>
          </div>
        </>
      ) : result.raw_text ? (
        <>
          <div className="alert">{result.validation_error}</div>
          <pre className="source-content">{result.raw_text}</pre>
        </>
      ) : result.text ? (
        <>
          <p className="muted">
            这是识别候选，核对后转录到对应页面，再确认规则。
          </p>
          <pre className="source-content">{result.text}</pre>
          <Button
            onClick={() => {
              navigator.clipboard.writeText(result.text);
              notify("候选文字已复制");
            }}
          >
            复制识别文字
          </Button>
        </>
      ) : result.export_id ? (
        <>
          <div className="success-box">
            <CheckCircle2 size={24} />
            <div>
              <h3>交付文件已生成</h3>
              <p>请在目标软件检查目录、页码与视觉版式。</p>
            </div>
          </div>
          <div className="download-grid">
            {result.files?.map((name: string) => (
              <a
                className="download-card"
                key={name}
                href={
                  apiUrl("/exports/" +
                  result.export_id +
                  "/files/" +
                  encodeURIComponent(name))
                }
              >
                <Download size={18} />
                {name}
              </a>
            ))}
          </div>
        </>
      ) : (
        <>
          {!result.sections && (
            <JsonDetail value={result || { phase: t.phase }} />
          )}
        </>
      )}
      <details className="mt">
        <summary>任务依据与调用清单</summary>
        <JsonDetail value={{ payload: t.payload, manifest: result.manifest }} />
      </details>
    </Modal>
  );
}

export function CandidateOutline({ task }: { task: Row }) {
  const { act } = useApp();
  const [sections, setSections] = useState<Row[]>(task.result.sections);
  return (
    <section className="panel mt">
      <h3>提纲候选（接受前可编辑）</h3>
      {sections.map((s, i) => (
        <div className="outline-candidate" key={i}>
          <input
            aria-label={"候选章节标题" + (i + 1)}
            value={s.title}
            onChange={(e) =>
              setSections((old) =>
                old.map((x, n) =>
                  n === i ? { ...x, title: e.target.value } : x,
                ),
              )
            }
          />
          <input
            aria-label={"候选章节篇幅" + (i + 1)}
            type="number"
            value={s.target_words}
            onChange={(e) =>
              setSections((old) =>
                old.map((x, n) =>
                  n === i ? { ...x, target_words: Number(e.target.value) } : x,
                ),
              )
            }
          />
          <textarea
            aria-label={"候选章节目标" + (i + 1)}
            value={s.goal ?? ""}
            onChange={(e) =>
              setSections((old) =>
                old.map((x, n) =>
                  n === i ? { ...x, goal: e.target.value } : x,
                ),
              )
            }
          />
        </div>
      ))}
      <Button
        variant="primary"
        onClick={() =>
          act(
            () =>
              send(
                "/projects/" + task.project_id + "/outline/accept-candidate",
                { task_id: task.id, sections, mode: "append" },
              ),
            "已追加可编辑章节，原有内容保留",
          )
        }
      >
        采用并追加这些章节
      </Button>
    </section>
  );
}
