import { useEffect, useState } from "react";
import { api, send } from "../client";
import type { Row } from "../core/presentation";
import "./budgetWorkspace.css";

const scopes: Record<string, string> = {
  body: "正文",
  abstract: "中文摘要",
  abstract_en: "英文摘要",
  figure_caption: "图题",
  table_caption: "表题",
  table: "表格正文",
  formula: "公式",
  footnote: "脚注",
  references: "参考文献",
  appendix: "附录",
  code: "代码",
};
const totals: Record<string, string> = {
  total_min: "总量下限",
  total_target: "总目标",
  total_max: "总量上限",
  reserve: "修订余量",
};
const fields: Record<string, string> = {
  weight: "权重",
  min: "下限",
  target: "目标",
  max: "上限",
};
const types: Record<string, string> = {
  draft_created: "建立草案",
  draft_updated: "修改草案",
  confirmed: "确认预算",
  transfer: "转移篇幅",
  restructure: "调整章节",
};
const labels: Record<string, string> = {
  missing: "缺少材料",
  partial: "材料不全",
  unknown: "待核对",
  sufficient: "有材料依据",
};
export default function BudgetWorkspace({
  pid,
  tick,
}: {
  pid: string;
  tick: number;
}) {
  const [data, setData] = useState<Row | null>(null),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false),
    [dirty, setDirty] = useState(false),
    [offers, setOffers] = useState<Row[]>([]);
  const [transfer, setTransfer] = useState<Row>({
    from_section_id: "reserve",
    to_section_id: "",
    amount: 1,
    reason: "",
  });
  const [history, setHistory] = useState<Row[]>([]);
  const [restructure, setRestructure] = useState<Row>({ mode: "split", sources: [], sections: [], reviewed_duplicates: false, deduplicated_target: 0 });
  const [preview, setPreview] = useState<Row | null>(null);
  const base = `/projects/${pid}/budget`,
    revisions = `${base}/revisions`;
  useEffect(() => {
    setData(null);
    setDirty(false);
    setOffers([]);
    setHistory([]);
    setMessage("");
    setError("");
  }, [pid]);
  useEffect(() => {
    if (dirty || busy || data?.budget?.status === "draft") return;
    let active = true;
    api(`/projects/${pid}/word-budget`)
      .then((v) => {
        if (active) setData(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [pid, tick]);
  const b = data?.budget,
    rule = data?.counting_rule,
    rows: Row[] = data?.sections ?? [],
    frozen = b?.status !== "draft";
  const route = `${revisions}/${b?.id}`;
  const change = (next: Row) => {
    setData(next);
    setDirty(true);
    setMessage("修改待保存，保存后重新统计和校验");
  };
  const patch = (id: string, v: Row) =>
    change({
      ...data,
      sections: rows.map((r) => (r.section_id === id ? { ...r, ...v } : r)),
    });
  const updateRuleRecord = (name: "evidence" | "calibration", key: string, value: unknown) =>
    change({ ...data, counting_rule: { ...rule, [name]: { ...(rule?.[name] ?? {}), [key]: value } } });
  const ruleEvidence = rule?.evidence ?? {};
  const calibration = rule?.calibration ?? {};
  const calibrationSamples: Row[] = calibration.samples ?? [];
  const canConfirmSchoolRule = !!ruleEvidence.title?.trim() && !!ruleEvidence.source_ref?.trim()
    && calibrationSamples.some((sample) => !!sample.label?.trim()) && calibration.accepted === true;
  const run = async (action: string) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (action === "restructure-preview" || action === "restructure-apply") {
        const result = await send(`${route}/restructure`, { ...restructure, expected_hash: data?.revision_hash, apply: action === "restructure-apply", preview_hash: preview?.preview_hash });
        if (action === "restructure-preview") setPreview(result);
        else { setData(result); setPreview(null); setDirty(false); setMessage("目录预算已应用并重新校验"); }
        return;
      }
      if (action === "history") {
        setHistory(await api(revisions));
        return;
      }
      if (action === "suggest") {
        setOffers(
          (await send(`${route}/suggest`, {})).suggestions.filter(
            (o: Row) => !o.locked,
          ),
        );
        return;
      }
      let next;
      if (action === "create") next = await send(revisions, {});
      else if (action === "save")
        next = await send(
          route,
          {
            ...Object.fromEntries(Object.keys(totals).map((k) => [k, b[k]])),
            expected_hash: data?.revision_hash,
            counting_rule: rule,
            sections: rows.map(
              ({
                section_id,
                weight,
                min,
                target,
                max,
                locked,
                rationale,
                scope_note,
              }) => ({
                section_id,
                weight,
                min,
                target,
                max,
                locked,
                rationale,
                scope_note,
              }),
            ),
          },
          "PUT",
        );
      else if (action === "transfer")
        next = await send(`${route}/transfers`, {...transfer,expected_hash:data?.revision_hash});
      else
        next = await send(`${route}/confirm`, {
          expected_hash: data?.revision_hash,
        });
      setData(next);
      setDirty(false);
      setOffers([]);
      setHistory([]);
      setMessage(
        action === "confirm"
          ? "预算已确认，后续新任务将使用此版本"
          : "已保存并校验草案",
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败，请刷新后重试");
    } finally {
      setBusy(false);
    }
  };
  const sum = rows.reduce((n, r) => n + (r.included ? r.target : 0), 0);
  const interaction = (
    <>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
    </>
  );
  if (!b)
    return (
      <section className="panel">
        <h2>篇幅预算</h2>
        {interaction}
        {data ? (
          <button
            className="btn"
            disabled={busy}
            onClick={() => void run("create")}
          >
            从当前提纲和已有目标建立草案
          </button>
        ) : (
          <p>正在读取篇幅预算…</p>
        )}
      </section>
    );
  const valid = data!.validation.feasible;
  const options = rows.filter((r) => r.included && !r.locked);
  return (
    <section className="panel bw-length" aria-label="篇幅预算">
      <div className="panel-heading">
        <h2>篇幅预算 · {frozen ? "已确认" : "草案"}</h2>
        <span className="badge">
          {dirty ? "待校验" : valid ? "约束可行" : "存在冲突"}
        </span>
      </div>
      <p>
        提纲 {b.outline_revision_id}　全文方案{" "}
        {b.paper_plan_revision_id?.slice(0, 8) ?? "未绑定"}　预算{" "}
        {b.id.slice(0, 8)}
      </p>
      {b.outline_changes && <fieldset disabled={busy || frozen} className="bw-restructure">
        <legend>目录变化预算核对</legend>
        <p>先选择旧章节与新章节预览分配；合并必须确认重复论点已人工核对。</p>
        <label>操作 <select value={restructure.mode} onChange={e => { setRestructure({...restructure, mode:e.target.value, sources:[], sections:[]}); setPreview(null); }}><option value="split">拆分</option><option value="merge">合并</option></select></label>
        <div className="bw-options"><label>旧章节（来源）<select multiple value={restructure.sources} onChange={e => {setRestructure({...restructure,sources:Array.from(e.target.selectedOptions,o=>o.value)});setPreview(null);}}>{b.outline_changes.sources.map((r:Row)=><option key={r.section_id} value={r.section_id}>{r.title} · {r.target}字{r.locked?'（锁定）':''}</option>)}</select></label>
        <label>新章节（目标）<select multiple value={restructure.sections} onChange={e => {setRestructure({...restructure,sections:Array.from(e.target.selectedOptions,o=>o.value)});setPreview(null);}}>{rows.map(r=><option key={r.section_id} value={r.section_id} disabled={!r.included||r.locked}>{r.title} · {r.target}字{r.locked?'（锁定）':''}</option>)}</select></label></div>
        {restructure.mode === "merge" && <><label><input type="checkbox" checked={restructure.reviewed_duplicates} onChange={e=>{setRestructure({...restructure,reviewed_duplicates:e.target.checked});setPreview(null);}}/>我已人工核对重复论点</label><label>去重后目标字数<input type="number" value={restructure.deduplicated_target} onChange={e=>{setRestructure({...restructure,deduplicated_target:Number(e.target.value)});setPreview(null);}}/></label></>}
        <button className="btn" disabled={busy||!restructure.sources.length||!restructure.sections.length} onClick={()=>void run("restructure-preview")}>预览预算分配</button>
        {preview && <div role="status"><p>预览：{JSON.stringify(preview.assigned)}；修订余量 {preview.reserve} 字</p><button className="btn primary" disabled={busy} onClick={()=>void run("restructure-apply")}>确认应用预览</button></div>}
      </fieldset>}      <fieldset disabled={busy || frozen}>
        <legend>计数规则</legend>
        <div className="bw-options">
          <label>
            计数单位{" "}
            <select
              value={
                rule.unit === "chinese_characters_plus_english_words"
                  ? "mixed"
                  : rule.unit
              }
              onChange={(e) =>
                change({
                  ...data,
                  counting_rule: { ...rule, unit: e.target.value },
                })
              }
            >
              {Object.entries({
                mixed: "中文字符＋英文单词",
                chinese: "中文字符",
                english: "英文单词",
                characters: "非空白字符",
              }).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label>
            规则状态{" "}
            <select
              value={rule.school_requirement_status}
              onChange={(e) =>
                change({
                  ...data,
                  counting_rule: {
                    ...rule,
                    school_requirement_status: e.target.value,
                  },
                })
              }
            >
              <option value="pending">待核对</option>
              <option value="author_confirmed">作者已核对</option>
                            <option value="confirmed" disabled={!canConfirmSchoolRule}>学校口径已核对并校准</option>
              <option value="not_applicable">不适用</option>
            </select>
          </label>
          <label>学校或院系（选填）<input maxLength={200} value={ruleEvidence.institution ?? ""} onChange={e => updateRuleRecord("evidence", "institution", e.target.value)} /></label>
          <label>规则文件/条目名称<input maxLength={500} value={ruleEvidence.title ?? ""} onChange={e => updateRuleRecord("evidence", "title", e.target.value)} /></label>
          <label>来源链接或项目资料 ID<input maxLength={2000} value={ruleEvidence.source_ref ?? ""} onChange={e => updateRuleRecord("evidence", "source_ref", e.target.value)} /></label>
          <label>来源 SHA-256（有文件时填写）<input maxLength={64} value={ruleEvidence.source_hash ?? ""} onChange={e => updateRuleRecord("evidence", "source_hash", e.target.value)} /></label>
          <label>条款/页码定位<input maxLength={500} value={ruleEvidence.locator ?? ""} onChange={e => updateRuleRecord("evidence", "locator", e.target.value)} /></label>
          <label>适用要求<textarea maxLength={2000} value={ruleEvidence.requirement ?? ""} onChange={e => updateRuleRecord("evidence", "requirement", e.target.value)} /></label>
          <label>对照工具（如 Word/学校系统）<input maxLength={500} value={calibration.comparator ?? ""} onChange={e => updateRuleRecord("calibration", "comparator", e.target.value)} /></label>
          <fieldset><legend>与指定统计工具校准（最多 30 个样例）</legend>
            {calibrationSamples.map((sample, index) => <div className="bw-options" key={`calibration-${index}`}>
              <label>样例名称<input maxLength={200} value={sample.label ?? ""} onChange={e => updateRuleRecord("calibration", "samples", calibrationSamples.map((item, i) => i === index ? { ...item, label: e.target.value } : item))} /></label>
              <label>对照字数<input type="number" min={0} value={sample.comparator_count ?? 0} onChange={e => updateRuleRecord("calibration", "samples", calibrationSamples.map((item, i) => i === index ? { ...item, comparator_count: Number(e.target.value || 0) } : item))} /></label>
              <label>工作台字数<input type="number" min={0} value={sample.workbench_count ?? 0} onChange={e => updateRuleRecord("calibration", "samples", calibrationSamples.map((item, i) => i === index ? { ...item, workbench_count: Number(e.target.value || 0) } : item))} /></label>
              <label>样例 SHA-256（可选）<input maxLength={64} value={sample.source_hash ?? ""} onChange={e => updateRuleRecord("calibration", "samples", calibrationSamples.map((item, i) => i === index ? { ...item, source_hash: e.target.value } : item))} /></label>
              <label>差异说明<input maxLength={2000} value={sample.note ?? ""} onChange={e => updateRuleRecord("calibration", "samples", calibrationSamples.map((item, i) => i === index ? { ...item, note: e.target.value } : item))} /></label>
              <button type="button" className="btn" onClick={() => updateRuleRecord("calibration", "samples", calibrationSamples.filter((_, i) => i !== index))}>删除样例</button>
            </div>)}
            <button type="button" className="btn" disabled={calibrationSamples.length >= 30} onClick={() => updateRuleRecord("calibration", "samples", [...calibrationSamples, { label: "", comparator_count: 0, workbench_count: 0 }])}>添加校准样例</button>
          </fieldset>
          <label>校准人<input maxLength={200} value={calibration.verified_by ?? ""} onChange={e => updateRuleRecord("calibration", "verified_by", e.target.value)} /></label>
          <label><input type="checkbox" checked={calibration.accepted === true} onChange={e => updateRuleRecord("calibration", "accepted", e.target.checked)} />我已核对对照口径并接受当前差异</label>
          <p className="muted">来源及样例由作者提供并确认，工作台不会自行认定学校规定。规则确认后会生成新版本；已冻结预算不被静默改写。</p>
          {Object.entries(scopes).map(([key, label]) => (
            <label key={key}>
              <input
                type="checkbox"
                checked={
                  rule.scope[key] ?? ["body", "abstract", "table"].includes(key)
                }
                onChange={(e) =>
                  change({
                    ...data,
                    counting_rule: {
                      ...rule,
                      scope: { ...rule.scope, [key]: e.target.checked },
                    },
                  })
                }
              />
              {label}
            </label>
          ))}
        </div>
        <p>
          {rule.algorithm_version} · {rule.note}
        </p>
        <div className="bw-options">
          {Object.entries(totals).map(([k, v]) => (
            <label key={k}>
              {v}{" "}
              <input
                type="number"
                min={0}
                value={b[k]}
                onChange={(e) =>
                  change({
                    ...data,
                    budget: { ...b, [k]: Number(e.target.value) },
                  })
                }
              />
            </label>
          ))}
        </div>
        <div className="bw-scroll">
          <table>
            <thead>
              <tr>
                <th>章节及依据</th>
                {Object.values(fields).map((v) => (
                  <th key={v}>{v}</th>
                ))}
                <th>实际与差额</th>
                <th>锁定</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.section_id}>
                  <td>
                    <details>
                      <summary>
                        {r.title} ·{" "}
                        {r.included ? labels[r.material_status] : "不计入"}
                      </summary>
                      <label>预算理由 <input value={r.rationale} onChange={(e) => patch(r.section_id, { rationale: e.target.value })} /></label>
                      <label>
                        章节职责{" "}
                        <input
                          value={r.scope_note}
                          onChange={(e) =>
                            patch(r.section_id, { scope_note: e.target.value })
                          }
                        />
                      </label>
                      <p>{r.evidence_summary?.evidence_summary}</p>
                      {r.diagnosis?.actions?.map((a: string, i: number) => (
                        <p key={i}>{a}</p>
                      ))}
                    </details>
                  </td>
                  {Object.entries(fields).map(([k, v]) => (
                    <td key={k}>
                      <input
                        aria-label={r.title + v}
                        disabled={r.locked}
                        type="number"
                        min={0}
                        step={k === "weight" ? 0.1 : 1}
                        value={r[k]}
                        onChange={(e) =>
                          patch(r.section_id, { [k]: Number(e.target.value) })
                        }
                      />
                    </td>
                  ))}
                  <td>
                    {r.actual_count}（{r.actual_count - r.target > 0 ? "+" : ""}
                    {r.actual_count - r.target}）
                    <small>
                      中 {r.actual_breakdown.chinese} · 英{" "}
                      {r.actual_breakdown.english} · 原始{" "}
                      {r.actual_breakdown.characters}
                    </small>
                  </td>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={r.title + "锁定"}
                      checked={r.locked}
                      onChange={(e) =>
                        patch(r.section_id, { locked: e.target.checked })
                      }
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </fieldset>
      <p>
        计入章节 {sum} ＋ 修订余量 {b.reserve} ＝ {sum + b.reserve}
        ，与总目标相差 {sum + b.reserve - b.total_target}。
      </p>
      {!dirty &&
        data!.validation.errors.map((v: Row, i: number) => (
          <p role="alert" key={i}>
            {v.message} {v.difference ?? ""}
          </p>
        ))}
      {offers.map((o) => (
        <p key={o.section_id}>
          {o.title} 建议 {o.target} 字。{o.reason}{" "}
          <button
            className="btn"
            onClick={() => {
              patch(o.section_id, { target: o.target });
              setOffers(offers.filter((x) => x !== o));
            }}
          >
            接受
          </button>{" "}
          <button
            className="btn"
            onClick={() => setOffers(offers.filter((x) => x !== o))}
          >
            拒绝
          </button>
        </p>
      ))}
      {!frozen && (
        <details>
          <summary>章节间转移或使用余量</summary>
          <div className="bw-options">
            {["from_section_id", "to_section_id"].map((k, i) => (
              <label key={k}>
                {i ? "转入" : "转出"}{" "}
                <select
                  value={transfer[k]}
                  onChange={(e) =>
                    setTransfer({ ...transfer, [k]: e.target.value })
                  }
                >
                  <option value="">选择章节</option>
                  <option value="reserve">修订余量</option>
                  {options.map((r) => (
                    <option key={r.section_id} value={r.section_id}>
                      {r.title}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <label>
              数量{" "}
              <input
                type="number"
                min={1}
                value={transfer.amount}
                onChange={(e) =>
                  setTransfer({ ...transfer, amount: Number(e.target.value) })
                }
              />
            </label>
            <label>
              原因{" "}
              <input
                value={transfer.reason}
                onChange={(e) =>
                  setTransfer({ ...transfer, reason: e.target.value })
                }
              />
            </label>
            <button
              className="btn"
              disabled={busy || dirty || !transfer.reason.trim()}
              onClick={() => void run("transfer")}
            >
              转移并记录
            </button>
          </div>
        </details>
      )}
      {interaction}
      <div className="actions">
        {frozen ||
        data!.validation.errors.some((e: Row) =>
          ["outline_changed", "plan_changed"].includes(e.code),
        ) ? (
          <button
            className="btn"
            disabled={busy}
            onClick={() => void run("create")}
          >
            基于当前提纲新建草案
          </button>
        ) : (
          <>
            <button
              className="btn"
              disabled={busy || dirty}
              onClick={() => void run("suggest")}
            >
              重新建议
            </button>
            <button
              className="btn"
              disabled={busy}
              onClick={() => void run("save")}
            >
              保存草案并校验
            </button>
            <button
              className="btn primary"
              disabled={busy || dirty || !valid}
              onClick={() => void run("confirm")}
            >
              确认预算并冻结规则
            </button>
          </>
        )}
        <button
          className="btn"
          disabled={busy}
          onClick={() => void run("history")}
        >
          版本与转移记录
        </button>
      </div>
      {history.map((h) => (
        <details key={h.budget.id}>
          <summary>
            {h.budget.created_at} · {h.budget.total_target} 字 ·{" "}
            {h.budget.status}
          </summary>
          {!dirty && h.budget.status === "draft" && (
            <button
              className="btn"
              onClick={() => {
                setData(h);
                setOffers([]);
              }}
            >
              继续编辑此草案
            </button>
          )}
          {h.events.map((v: Row) => (
            <p key={v.id}>
              {v.created_at} {types[v.kind] ?? v.kind}{" "}
              {v.kind === "transfer" && v.payload}
            </p>
          ))}
        </details>
      ))}
    </section>
  );
}
