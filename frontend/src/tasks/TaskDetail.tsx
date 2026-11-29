import { Button, Badge, Modal, JsonDetail } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse } from "../core/presentation";
import { useTask } from "./useCommand";
import TaskAgentPanel from "./TaskAgentPanel";
import DocumentPreview from "../paper/DocumentPreview";
import EvidenceTrace from "../writing/EvidenceTrace";
import { CandidateMerge } from "../Completion";
import { useState, useEffect } from "react";
import { Download, CheckCircle2 } from "lucide-react";
import { apiUrl, api, send } from "../client";

export default function TaskDetail({ task, onClose }: { task: Row; onClose: () => void }) {
  const { pid, act, refresh, notify } = useApp();
  const [t, setT] = useState(task),
    [selected, setSelected] = useState<string[]>([]);
  const result = t.result ?? {};
  const observed=useTask(["running","queued"].includes(t.status)?t.id:'');
  useEffect(()=>{if(observed.task)setT({...observed.task,result:typeof observed.task.result==='string'?JSON.parse(observed.task.result):observed.task.result});},[observed.task]);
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
    const budget = result.budget ?? {};
    const recover = () => act(
      () => send("/tasks/" + t.id + "/retry", { acknowledge_possible_duplicate_charge: true }),
      "已保存当前结果，并重新排队恢复未完成范围",
    );
    return <Modal title="任务结果与托管恢复" wide onClose={onClose}>
      <TaskAgentPanel task={t} />
      <div className="inline"><Badge value={t.status} /><strong>{t.phase || "资料与规则 AI 托管"}</strong></div>
      {t.error && <div className="alert">{t.error}</div>}
      <div className="task-recovery-summary">
        <div><strong>资料</strong><span>{materials.automatic_completed ?? 0}/{materials.total ?? 0} 已完成</span><small>AI 覆盖 {materials.ai_percent ?? 0}%</small></div>
        <div><strong>规则</strong><span>{rules.automatic_completed ?? 0}/{rules.total ?? 0} 已完成</span><small>AI 覆盖 {rules.ai_percent ?? 0}%</small></div>
        <div><strong>预算</strong><span>预算占用 {Number(budget.used ?? 0).toFixed(2)}</span><small>待核实预留 {Number(budget.unknown_reserved ?? 0).toFixed(2)}</small></div>
      </div>
      <div className="alert compact">已保存的资料总结、规则判定和原文依据会被复用。恢复操作只处理尚未完成的范围；远端未知请求不会自动重复发送。</div>
      {t.status !== "acknowledged" && !result.complete && <div className="actions"><Button variant="primary" onClick={recover}>恢复未完成范围</Button><Button onClick={() => onClose()}>稍后处理</Button></div>}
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
      <TaskAgentPanel task={t} />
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
