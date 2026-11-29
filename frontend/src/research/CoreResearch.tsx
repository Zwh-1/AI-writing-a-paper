import { useEffect, useRef, useState } from "react";
import { api, send } from "../client";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import { navigateSources } from "../workspace/sourceNavigation";
import "./coreResearch.css";

type Row = Record<string, any>;
const labels: Record<string, string> = {
  question: "研究问题",
  method: "方法",
  dataset: "数据与样本",
  result: "结果",
  limitation: "局限与条件",
};
const dimensionLabels: Record<string, string> = {
  method: "方法",
  dataset: "数据与样本",
  metric: "指标",
  value: "数值",
  unit: "单位",
  comparator: "比较对象",
  conditions: "适用条件",
};

function useScope(identity: string) {
  const scope = useRef({ identity, generation: 0 });
  if (scope.current.identity !== identity)
    scope.current = { identity, generation: scope.current.generation + 1 };
  useEffect(
    () => () => {
      scope.current.generation++;
    },
    [],
  );
  return scope;
}

export function ResearchMatrix({ pid, tick }: { pid: string; tick: number }) {
  const [open, setOpen] = useState(false);
  const [comparisonOffset,setComparisonOffset]=useState(0);
  useEffect(()=>setComparisonOffset(0),[pid]);
  const state = useWorkspaceResource<Row>(
    open ? `/projects/${pid}/core-research/matrix?offset=${comparisonOffset}&limit=60` : "",
    tick,
  );
  return (
    <details
      className="panel core-research"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      aria-label="文献证据矩阵"
    >
      <summary>文献证据矩阵与待补信息</summary>
      <p>
        汇总已保存的原文卡片。空白表示尚未提取到信息，可在资料总结或文献内容更新中补齐。
      </p>
      {state.loading && <p role="status">正在读取证据矩阵…</p>}
      {state.error && <p role="alert">{state.error}</p>}
      <button className="btn" onClick={() => void state.load()}>
        刷新矩阵
      </button>
      {!state.loading && state.data && !state.data.items.length && (
        <p>当前没有研究文献，请先导入文献原件并设置用途。</p>
      )}
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>
              <th scope="col">文献</th>
              {Object.values(labels).map((label) => (
                <th scope="col" key={label}>
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(state.data?.items ?? []).map((row: Row) => (
              <tr key={row.file_id}>
                <th scope="row">
                  {row.title}
                  <small style={{ display: "block" }}>
                    {row.card_count} 条原文卡片
                  </small>
                </th>
                {Object.keys(labels).map((kind) => (
                  <td key={kind}>
                    {row.cells[kind].length
                      ? row.cells[kind].map((card: Row) => (
                          <details key={card.id}>
                            <summary>第 {card.page} 页 · 查看原文</summary>
                            <blockquote>{card.quote}</blockquote>
                            {!!card.conditions.length && (
                              <p>适用条件：{card.conditions.join("；")}</p>
                            )}
                            <button
                              className="btn"
                              onClick={() =>
                                navigateSources(pid, "references", {
                                  view: "reading",
                                  fileId: row.file_id,
                                  pageNumber: card.page,
                                })
                              }
                            >
                              打开原文核对
                            </button>
                          </details>
                        ))
                      : "待补读"}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!!state.data?.comparisons.length && (
        <details>
          <summary>跨文献可比性检查</summary>
          <ul>
            {state.data.comparisons.map((row: Row, i: number) => (
              <li key={i}>
                {row.file_ids
                  .map(
                    (id: string) =>
                      state.data?.items.find((item: Row) => item.file_id === id)
                        ?.title ?? id,
                  )
                  .join(" / ")}
                ：
                {row.status === "not_directly_comparable"
                  ? "当前不可直接比较"
                  : "需对照原文核对可比性"}
                {!!row.missing_dimensions.length &&
                  `；缺少 ${row.missing_dimensions.map((key: string) => dimensionLabels[key] ?? key).join("、")}`}
                {!!row.different_dimensions.length &&
                  `；差异 ${row.different_dimensions.map((key: string) => dimensionLabels[key] ?? key).join("、")}`}
              </li>
            ))}
          </ul>
        </details>
      )}
      {!!state.data?.comparison_total && <div className="actions"><button className="btn" disabled={comparisonOffset===0} onClick={()=>setComparisonOffset(Math.max(0,comparisonOffset-60))}>上一组对照</button><span>{comparisonOffset+1}–{Math.min(comparisonOffset+60,state.data.comparison_total)} / {state.data.comparison_total}</span><button className="btn" disabled={state.data.next_offset===null} onClick={()=>setComparisonOffset(state.data?.next_offset ?? comparisonOffset)}>下一组对照</button></div>}
      <p className="muted">卡片用于定位，结论、条件和研究归属仍需核对原文。</p>
    </details>
  );
}

export function RulePrecedence({
  pid,
  tick,
  onSaved,
}: {
  pid: string;
  tick: number;
  onSaved: () => void;
}) {
  const [open, setOpen] = useState(false),
    [saved, setSaved] = useState<Row | null>(null),
    [draft, setDraft] = useState<Row[]>([]);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [dirty, setDirty] = useState(false);
  const scope = useScope(pid);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const [reload, setReload] = useState(0);
  useEffect(() => {
    dirtyRef.current = false;
    setSaved(null);
    setDraft([]);
    setDirty(false);
    setError("");
    setBusy(false);
  }, [pid]);
  useEffect(() => {
    if (!open || dirtyRef.current) return;
    let active = true;
    api(`/projects/${pid}/core-research/rule-precedence`)
      .then((data) => {
        if (!active || dirtyRef.current) return;
        setError("");
        setSaved(data);
        setDraft(
          data.files.map((file: Row) => ({
            file_id: file.id,
            name: file.name,
            priority: "",
            reason: "",
            ...data.priorities.find((r: Row) => r.file_id === file.id),
          })),
        );
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [pid, open, tick, reload]);
  const patch = (id: string, key: string, value: string) => {
    setDraft((rows) =>
      rows.map((row) => (row.file_id === id ? { ...row, [key]: value } : row)),
    );
    setDirty(true);
  };
  const persist = async () => {
    const selected = scope.current.generation;
    setBusy(true);
    setError("");
    try {
      const data = await send(
        `/projects/${pid}/core-research/rule-precedence`,
        {
          revision: saved?.revision,
          priorities: draft
            .filter((r) => String(r.priority).trim())
            .map(({ file_id, priority, reason }) => ({
              file_id,
              priority: Number(priority),
              reason,
            })),
        },
        "PUT",
      );
      if (scope.current.generation !== selected) return;
      setSaved(data);
      setDirty(false);
      onSaved();
    } catch (e) {
      if (scope.current.generation === selected) setError((e as Error).message);
    } finally {
      if (scope.current.generation === selected) setBusy(false);
    }
  };
  return (
    <details
      className="panel core-research"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      aria-label="规则来源优先级"
    >
      <summary>规则来源优先级</summary>
      <p>
        为当前学校、年份和论文类型填写适用依据。数值越大越优先；留空参与原有冲突处理。保存后需重新发布规则包。
      </p>
      {error && <p role="alert">{error}</p>}
      {!saved && !error && open && <p role="status">正在读取规则来源…</p>}
      {draft.map((row) => (
        <fieldset key={row.file_id} disabled={busy}>
          <legend>{row.name}</legend>
          <label>
            优先级（1–100）
            <input
              type="number"
              min="1"
              max="100"
              value={row.priority}
              onChange={(e) => patch(row.file_id, "priority", e.target.value)}
            />
          </label>
          <label>
            适用依据
            <textarea
              maxLength={500}
              value={row.reason}
              onChange={(e) => patch(row.file_id, "reason", e.target.value)}
              placeholder="例如：2026年学院本科论文正式要求"
            />
          </label>
        </fieldset>
      ))}
      <button
        className="btn"
        disabled={!saved || busy || !dirty}
        onClick={() => void persist()}
      >
        {busy ? "正在保存…" : "保存来源优先级"}
      </button>
      <button
        className="btn"
        disabled={!saved || busy || !dirty}
        onClick={() => {
          setDraft(
            saved!.files.map((file: Row) => ({
              file_id: file.id,
              name: file.name,
              priority: "",
              reason: "",
              ...saved!.priorities.find((r: Row) => r.file_id === file.id),
            })),
          );
          setDirty(false);
        }}
      >
        放弃修改
      </button>
      {!!saved?.resolutions.length && (
        <ul>
          {saved.resolutions.map((row: Row) => (
            <li key={row.rule_id}>
              条款 {row.rule_id.slice(0, 8)} 按来源优先级由{" "}
              {row.preferred_rule_id.slice(0, 8)} 覆盖：{row.reason}
            </li>
          ))}
        </ul>
      )}
      <p className="muted">
        同级、未配置来源、不同适用条件及人工无来源条款继续核对。原始条款与已发布历史均保留。
      </p>
      <button
        className="btn"
        disabled={busy}
        onClick={() => {
          dirtyRef.current = false;
          setDirty(false);
          setReload((n) => n + 1);
        }}
      >
        重新加载并放弃修改
      </button>
    </details>
  );
}

export function ResearchReadiness({
  pid,
  tick,
}: {
  pid: string;
  tick: number;
}) {
  const [open, setOpen] = useState(false);
  const [comparisonOffset,setComparisonOffset]=useState(0);
  useEffect(()=>setComparisonOffset(0),[pid]);
  const state = useWorkspaceResource<Row>(
    open ? `/projects/${pid}/core-research/readiness` : "",
    tick,
  );
  const [prepared, setPrepared] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const scope = useScope(`${pid}:${tick}`);
  useEffect(() => {
    setPrepared(null);
    setError("");
    setBusy(false);
  }, [pid, tick]);
  const prepare = async (sid: string) => {
    const selected = scope.current.generation;
    setBusy(true);
    setError("");
    setPrepared(null);
    try {
      const value = await send(`/projects/${pid}/core-research/prepare`, {
        section_id: sid,
      });
      if (scope.current.generation === selected) setPrepared(value);
    } catch (e) {
      if (scope.current.generation === selected) setError((e as Error).message);
    } finally {
      if (scope.current.generation === selected) setBusy(false);
    }
  };
  return (
    <details
      className="panel core-research"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
      aria-label="章节证据准备"
    >
      <summary>章节证据准备与依赖检查</summary>
      <p>
        按章节问题读取本地原文，查看证据卡和待补范围。此操作不调用生成模型。
      </p>
      {(error || state.error) && <p role="alert">{error || state.error}</p>}
      {state.loading && <p role="status">正在读取章节准备状态…</p>}
      {state.data?.runtime && (
        <p>
          当前研究深度：
          {
            (
              { standard: "标准", auto: "自动", deep: "深入" } as Record<
                string,
                string
              >
            )[state.data.runtime.research_depth]
          }{" "}
          · 增强检索：
          {state.data.runtime.retrieval_optimization_enabled
            ? "已启用"
            : "未启用"}
          。已有任务沿用创建时的设置。
        </p>
      )}
      {!!state.data?.suggested_generation_order.length && (
        <p>
          建议章节顺序：
          {state.data.suggested_generation_order
            .map(
              (id: string) =>
                state.data?.sections.find((s: Row) => s.section_id === id)
                  ?.title,
            )
            .join(" → ")}
        </p>
      )}
      {!!state.data?.gaps.length && (
        <ul>
          {state.data.gaps.map((gap: Row, i: number) => (
            <li key={i}>{gap.reason}</li>
          ))}
        </ul>
      )}
      {(state.data?.sections ?? []).map((section: Row) => (
        <details key={section.section_id}>
          <summary>
            {section.title}
            {section.missing_dependency_drafts.length
              ? ` · ${section.missing_dependency_drafts.length} 个依赖章节尚无正文`
              : ""}
          </summary>
          <ul>
            {section.questions.map((q: Row) => (
              <li key={q.id}>{q.question}</li>
            ))}
          </ul>
          <button
            className="btn"
            disabled={busy}
            onClick={() => void prepare(section.section_id)}
          >
            {busy ? "正在准备原文…" : "准备本章证据"}
          </button>
        </details>
      ))}
      {prepared && (
        <section aria-label="本次章节证据">
          <p>
            已解析 {prepared.coverage.resolved_items} 项素材 ·{" "}
            {prepared.research_brief.cards.length} 条原文卡片
          </p>
          <ul>
            {prepared.research_brief.questions.map((q: Row) => (
              <li key={q.id}>
                {q.question} —{" "}
                {q.status === "needs_original_reading"
                  ? "尚缺结构化原文定位"
                  : "已定位原文，待核对支持性"}
              </li>
            ))}
          </ul>
          {prepared.gaps.map((gap: Row, i: number) => (
            <p key={i}>{gap.reason}</p>
          ))}
        </section>
      )}
    </details>
  );
}
