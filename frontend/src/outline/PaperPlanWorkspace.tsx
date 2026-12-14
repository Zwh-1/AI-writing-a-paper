import {submitWriting} from '../writing/submission';
import { useEffect, useMemo, useRef, useState } from "react";
import { api, send } from "../client";
import { registerWriter, downloadDraft } from "../editor/saveCoordinator";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import "./paperPlanWorkspace.css";

type Row = Record<string, any>;
type Plan = Row & {
  id: string;
  content_hash: string;
  state: string;
  content: Row;
  validation: Row;
};
type Overview = {
  head: Row | null;
  current: Plan | null;
  latest: Plan | null;
  revisions: Row[];
  tasks: Row[];
  readiness: Row | null;
  progress: Row | null;
  conflict: any;
  required: boolean;
  estimate?: Row;
  partial_checkpoints?: Row[];
};
type Props = {
  pid: string;
  tick: number;
  act: (fn: () => Promise<any>, message?: string) => Promise<any>;
  onReadyChange: (ready: boolean) => void;
  onWrite: (sectionId: string) => void;
};
const lines = (value: string) =>
  value
    .split("\n")
    .map((x) => x.trim())
    .filter(Boolean);
const stateLabel: Row = {
  building: "结构待修订（不可用于写作）",
  candidate: "候选方案",
  validated: "已完成规划审查",
  accepted: "正在采用",
  superseded: "历史版本",
  queued: "排队中",
  running: "执行中",
  failed: "执行未完成",
  succeeded: "任务已结束",
  incomplete: "等待处理",
  outcome_unknown: "请求结果待核对",
  cancelled: "已取消",
};
const typeLabel: Row = {
  description: "机制或内容说明",
  inference: "有前提的分析推导",
  result: "实际结果",
  translation: "翻译",
};
const prepLabel: Row = {
  locate: "定位材料",
  read: "读取原文",
  organize: "整理记录",
  experiment: "取得实验记录",
  screenshot: "采集截图",
  visual: "制作图表",
  decision: "处理范围或规则",
};
const viewTabs = [
  "全文主线",
  "章节与段落",
  "图表清单",
  "材料准备",
  "审查与版本",
];

export default function PaperPlanWorkspace({
  pid,
  tick,
  act,
  onReadyChange,
  onWrite,
}: Props) {
  const path = `/projects/${pid}/paper-plans`;
  const { data, error, load } = useWorkspaceResource<Overview>(path, tick);
  const { data: catalogue } = useWorkspaceResource<Row>(
    path + "/catalogue",
    tick,
  );
  const [selection, setSelection] = useState("");
  const [fetched, setFetched] = useState<Plan | null>(null);
  const [draft, setDraft] = useState<Row | null>(null);
  const [baseHash, setBaseHash] = useState("");
  const [dirty, setDirtyState] = useState(false);
  const dirtyRef = useRef(false);
  const advancedDirtyRef = useRef(false);
  const editHeadRef = useRef<string | null>(null);
  const flushRef = useRef<() => Promise<boolean>>(async () => true);
  const setDirty = (value: boolean) => {
    dirtyRef.current = value;
    if (!value) advancedDirtyRef.current = false;
    setDirtyState(value);
  };
  useEffect(
    () =>
      registerWriter("paper-plan:" + pid, {
        dirty: () => dirtyRef.current,
        flush: () => flushRef.current(),
      }),
    [pid],
  );
  useEffect(() => {
    const block = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", block);
    return () => window.removeEventListener("beforeunload", block);
  }, []);
  const [tab, setTab] = useState(viewTabs[0]);
  const [nodeId, setNodeId] = useState("");
  const [instruction, setInstruction] = useState("");
  const [mode, setMode] = useState("outline");
  const [budget, setBudget] = useState("");
  const [timeLimit, setTimeLimit] = useState("");
  const [pending, setPending] = useState("");
  const pendingRef = useRef(false);
  const [visualNodes, setVisualNodes] = useState<Record<string, string>>({});
  const [changeReason, setChangeReason] = useState("");
  const [taskSelection, setTaskSelection] = useState<Record<string, boolean>>({});
  const [preparationOutputs, setPreparationOutputs] = useState<Record<string, string>>({});
  const [preparationEnvironments, setPreparationEnvironments] = useState<Record<string, Record<string, string>>>({});
  useEffect(() => {
    try { const saved = JSON.parse(localStorage.getItem("paper-plan-preparations:" + pid) || "{}"); setPreparationOutputs(saved.outputs || {}); setPreparationEnvironments(saved.environments || {}); } catch { setPreparationOutputs({}); setPreparationEnvironments({}); }
  }, [pid]);
  const rememberPreparation = (outputs: Record<string, string>, environments: Record<string, Record<string, string>>) => { localStorage.setItem("paper-plan-preparations:" + pid, JSON.stringify({outputs, environments})); };
  const [notice, setNotice] = useState("");
  const [advanced, setAdvanced] = useState("");
  const [baseline, setBaseline] = useState<Plan | null>(null);
  const running = (data?.tasks || []).some((t) =>
    ["queued", "running"].includes(t.status),
  );
  const view = selection
    ? [data?.latest, data?.current, fetched].find((p) => p?.id === selection) ||
      null
    : data?.latest || data?.current || null;
  useEffect(() => {
    onReadyChange(Boolean(data?.current && !data.conflict));
  }, [data?.current?.id, data?.conflict, onReadyChange]);
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => {
      void load();
    }, 2200);
    return () => window.clearInterval(id);
  }, [running, load]);
  useEffect(() => {
    if (!view || (baseHash === view.content_hash && draft)) return;
    setDraft(structuredClone(view.content));
    setBaseHash(view.content_hash);
    setDirty(false);
    setNodeId(view.content.nodes[0]?.id || "");
    setAdvanced(JSON.stringify(view.content, null, 2));
  }, [view?.id, view?.content_hash]);
  useEffect(() => {
    if (tab === "审查与版本" && draft && !advancedDirtyRef.current)
      setAdvanced(JSON.stringify(draft, null, 2));
  }, [tab, draft]);
  const selectedNode =
    draft?.nodes.find((n: Row) => n.id === nodeId) || draft?.nodes[0];
  const selectedTasks: Row[] =
    draft?.tasks.filter((t: Row) => t.node_id === selectedNode?.id) || [];
  const selectedStatus = new Map<string, Row>(
    (data?.readiness?.tasks || []).map((t: Row) => [t.id, t]),
  );
  const findings: Row[] = view?.validation?.semantic?.findings || [];
  const changes = useMemo(() => {
    if (!baseline || !draft) return [];
    const before = new Map(
      baseline.content.tasks.map((t: Row) => [t.id, JSON.stringify(t)]),
    );
    const after = new Map(
      draft.tasks.map((t: Row) => [t.id, JSON.stringify(t)]),
    );
    return [...new Set([...before.keys(), ...after.keys()])].filter(
      (id) => before.get(id) !== after.get(id),
    );
  }, [baseline, draft]);
  const update = (fn: (next: Row) => void) => {
    if (advancedDirtyRef.current) {
      setNotice("请先保存或放弃高级结构编辑，再修改普通表单。");
      return;
    }
    if (!dirtyRef.current)
      editHeadRef.current = data?.head?.revision_id || null;
    if (view) {
      setFetched(view);
      setSelection(view.id);
    }
    setDraft((old) => {
      if (!old) return old;
      const next = structuredClone(old);
      fn(next);
      return next;
    });
    setDirty(true);
  };
  const run = async (
    name: string,
    work: () => Promise<any>,
    success: string,
  ) => {
    if (pendingRef.current) return;
    pendingRef.current = true;
    setPending(name);
    setNotice("");
    try {
      const result = await act(work, success);
      if (result) {
        setNotice(success);
        await load();
      }
      return result;
    } finally {
      pendingRef.current = false;
      setPending("");
    }
  };
  const pick = async (id: string) => {
    if (dirty) {
      setNotice("当前有未保存的计划调整，请先保存为候选版本后再切换。");
      return;
    }
    const item = await api<Plan>(path + "/" + id);
    setFetched(item);
    setSelection(id);
    setBaseHash(item.content_hash);
    setDraft(structuredClone(item.content));
  };
  const budgetBody = () => ({
    ...(budget.trim() ? { budget_limit: Number(budget) } : {}),
    ...(timeLimit.trim()
      ? { plan_timeout_seconds: Number(timeLimit) * 60 }
      : {}),
  });
  const save = async () => {
    if (!view || !draft) return false;
    if (!dirtyRef.current) {
      setNotice("当前没有未保存调整，可直接核对当前方案。");
      return true;
    }
    let content = draft;
    if (advancedDirtyRef.current) {
      try {
        content = JSON.parse(advanced);
      } catch (e) {
        setNotice("结构未保存：" + (e as Error).message);
        return false;
      }
    }
    const result = await run(
      "save",
      () =>
        send(path + "/" + view.id + "/changes", {
          content,
          base_hash: baseHash,
          expected_head: editHeadRef.current,
          reason: changeReason || "作者调整全文写作方案",
        }),
      "计划调整已保存为新候选，需要核对后采用",
    );
    if (!result) return false;
    setFetched(result);
    setSelection(result.id);
    setBaseHash(result.content_hash);
    setDraft(structuredClone(result.content));
    setDirty(false);
    return true;
  };
  flushRef.current = async () => {
    if (pendingRef.current) return false;
    return save();
  };
  const depth = (node: Row) => {
    let n = node,
      result = 0;
    const seen = new Set();
    while (n?.parent_id && !seen.has(n.id)) {
      seen.add(n.id);
      result++;
      n = draft?.nodes.find((x: Row) => x.id === n.parent_id);
    }
    return result;
  };
  return (
    <section
      id="paper-plan-workspace"
      className="paper-plan-workspace"
      aria-label="全文写作方案"
    >
      <div className="thesis-plan-heading">
        <div>
          <span className="thesis-plan-eyebrow">写作前的完整安排</span>
          <h2>全文写作方案</h2>
          <p>
            先明确每章与每段的任务，再准备依据、安排图表，按准备情况开始写作。
          </p>
        </div>
        <span className="thesis-plan-state">
          {view ? stateLabel[view.state] || view.state : "尚未建立详细方案"}
        </span>
      </div>
      {error && (
        <p role="alert" className="thesis-plan-alert">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="thesis-plan-notice">
          {notice}
        </p>
      )}
      {data?.conflict && (
        <div role="alert" className="thesis-plan-alert">
          <strong>当前方案需要更新</strong>
          <p>
            {typeof data.conflict === "string"
              ? data.conflict
              : data.conflict.message}
          </p>
          <p>原正文和历史方案仍保留。请根据变化建立修订候选。</p>
          <button className="btn" disabled={Boolean(pending) || running || dirty} onClick={() => void run("rebuild", () => send(path, {mode: "revision", parent: view?.id || data.current?.id, source_rebuild: true, instruction, ...budgetBody()}), "已从当前许可材料重建候选；旧派生内容不进入新请求，范围额度继续累计")}>
            以当前许可材料重建候选
          </button>
        </div>
      )}
      {data?.estimate && <div className="thesis-plan-notice" aria-label="规划步骤与费用估算">
        <strong>本次规划估算</strong>
        <p>常规约 {data.estimate.steps.normal} 步；计入每步一次格式修复最多约 {data.estimate.steps.with_one_format_repair_per_step} 步。输入约 {data.estimate.input_tokens.low.toLocaleString()}–{data.estimate.input_tokens.high.toLocaleString()} token。</p>
        <p>{data.estimate.cost_range ? `配置单价下估算 ${data.estimate.cost_range.low}–${data.estimate.cost_range.high} ${data.estimate.currency}` : "当前单价依据不足，费用区间暂不可计算。"} 取材扩展可能增加请求；估算不会提高已授权上限。</p>
      </div>}
      <details className="thesis-plan-generate" open={!view}>
        <summary>{view ? "重新规划或补充范围" : "建立全文方案"}</summary>
        <div className="thesis-plan-fields">
          <label>
            规划方式
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="outline">根据目录和原始材料规划</option>
              <option value="existing">整理现有正文并补全计划</option>
              <option value="independent">依据原始材料独立重新规划</option>
            </select>
          </label>
          <label>
            本次规划预算上限
            <input
              type="number"
              min="0.01"
              step="0.01"
              placeholder="继承原规划上限；首次使用项目可用预算"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
            />
          </label>
        </div>
        <label>
          自动执行累计上限（分钟）
          <input
            type="number"
            min="1"
            max="1440"
            placeholder="继承原规划上限；首次120分钟"
            value={timeLimit}
            onChange={(e) => setTimeLimit(e.target.value)}
          />
        </label>
        <label>
          研究范围与本次要求
          <textarea
            rows={3}
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="说明要回答的问题、已经完成的工作、希望重点解释的内容，以及当前限制。"
          />
        </label>
        <button
          className="btn primary"
          disabled={Boolean(pending) || running}
          onClick={() =>
            void run(
              "generate",
              () =>
                send(path, {
                  mode,
                  instruction,
                  ...(view && mode !== "independent"
                    ? { parent: view.id }
                    : {}),
                  ...budgetBody(),
                }),
              "全文规划任务已创建，章节细化和审查进度将在此更新",
            )
          }
        >
          {pending === "generate" ? "正在提交…" : "生成全文方案"}
        </button>
        <p className="thesis-plan-help">
          规划与核对会调用已配置模型并计入项目费用。未知结果会保留为准备任务；采用方案不会自动写入论文正文。
        </p>
      </details>
      {(data?.tasks || []).slice(0, 3).map((t) => (
        <div className="thesis-plan-job" key={t.id}>
          <span>{stateLabel[t.status] || t.status}</span>
          <span>
            {t.phase ||
              (t.kind === "paper_plan" ? "全文规划" : "方案核对与材料准备")}
          </span>
          {t.error && <p role="alert">{t.error}</p>}
          {[
            "failed",
            "budget_blocked",
            "cancelled",
            "incomplete",
            "outcome_unknown",
          ].includes(t.status) && (
            <button
              className="btn"
              disabled={Boolean(pending)}
              onClick={() =>
                void run(
                  "resume",
                  () => send(path + "/tasks/" + t.id + "/resume", budgetBody()),
                  "已恢复原任务和已完成步骤；不会复制付费请求",
                )
              }
            >
              从检查点继续
            </button>
          )}
        </div>
      ))}
      {draft && view && (
        <fieldset
          className="thesis-plan-editor-guard"
          disabled={Boolean(pending)}
        >
          <div className="thesis-plan-metrics" aria-label="方案与写作进度">
            <div>
              <strong>{draft.tasks.length}</strong>
              <span>已规划任务</span>
            </div>
            <div>
              <strong>
                {view.id === data?.current?.id
                  ? (data?.readiness?.ready_tasks ?? "—")
                  : "—"}
              </strong>
              <span>当前材料就绪任务</span>
            </div>
            <div>
              <strong>
                {view.id === data?.current?.id
                  ? (data?.progress?.candidate_checked_tasks ?? 0)
                  : "—"}
              </strong>
              <span>候选中已核对任务</span>
            </div>
            <div>
              <strong>
                {view.id === data?.current?.id
                  ? (data?.progress?.current_body_checked_tasks ?? 0)
                  : "—"}
              </strong>
              <span>当前正文已核对任务</span>
            </div>
          </div>
          <p className="thesis-plan-help">
            {draft.visuals.length} 项图表需求 · {draft.preparations.length}{" "}
            项材料准备。方案采用、正文生成与实际核对分别记录。
          </p>
          <div className="thesis-plan-actions">
            <label>
              查看版本
              <select
                aria-label="查看方案版本"
                value={view.id}
                onChange={(e) => void pick(e.target.value)}
              >
                {(data?.revisions || []).map((r) => (
                  <option value={r.id} key={r.id}>
                    {stateLabel[r.state] || r.state} ·{" "}
                    {new Date(r.created_at).toLocaleString("zh-CN")}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="btn"
              disabled={!dirty || Boolean(pending)}
              onClick={() => void save()}
            >
              保存调整为候选
            </button>
            <button
              className="btn"
              disabled={dirty || Boolean(pending) || running}
              onClick={() =>
                void run(
                  "review",
                  () => send(path + "/" + view.id + "/validate", budgetBody()),
                  "方案核对已创建，原文支持与全文分工分别检查",
                )
              }
            >
              核对方案与依据
            </button>
            <button
              className="btn primary"
              disabled={
                dirty ||
                Boolean(pending) ||
                view.state !== "validated" ||
                !view.validation?.semantic?.coverage_complete ||
                findings.some((f) => f.severity === "blocker") ||
                draft.unresolved_core.length > 0
              }
              onClick={() =>
                void run(
                  "accept",
                  () =>
                    send(path + "/" + view.id + "/accept", {
                      expected_head: data?.head?.revision_id || null,
                    }),
                  "方案已采用；正文将使用此版本的任务和材料要求",
                )
              }
            >
              采用此方案
            </button>
            <button
              className="btn"
              onClick={() => void load()}
              disabled={Boolean(pending)}
            >
              刷新状态
            </button>
          </div>
          {dirty && (
            <div className="thesis-plan-actions">
              <button
                className="btn"
                onClick={() =>
                  downloadDraft("全文方案-" + pid, {
                    plan_revision: view.id,
                    content: advancedDirtyRef.current ? advanced : draft,
                    base_hash: baseHash,
                  })
                }
              >
                下载方案草稿
              </button>
              <button
                className="btn"
                onClick={() => {
                  setDraft(structuredClone(view.content));
                  setBaseHash(view.content_hash);
                  setDirty(false);
                  setNotice("已放弃尚未保存的本地调整");
                }}
              >
                放弃未保存调整
              </button>
            </div>
          )}
          {dirty && (
            <label>
              本次调整原因
              <input
                value={changeReason}
                onChange={(e) => setChangeReason(e.target.value)}
                placeholder="说明范围、任务或材料为什么需要调整"
              />
            </label>
          )}
          {dirty && (
            <p className="thesis-plan-notice" role="status">
              有尚未保存的调整。保存将创建候选版本，当前采用的方案保持有效。
            </p>
          )}
          <nav className="thesis-plan-tabs" aria-label="方案内容">
            {viewTabs.map((name) => (
              <button
                key={name}
                type="button"
                className={tab === name ? "active" : ""}
                aria-pressed={tab === name}
                onClick={() => setTab(name)}
              >
                {name}
              </button>
            ))}
          </nav>
          {tab === "全文主线" && (
            <div className="thesis-plan-content">
              <label>
                核心研究问题
                <textarea
                  aria-label="核心研究问题"
                  value={draft.research_question}
                  onChange={(e) =>
                    update((n) => {
                      n.research_question = e.target.value;
                    })
                  }
                />
              </label>
              <label>
                实际工作范围与限制
                <textarea
                  aria-label="实际工作范围与限制"
                  value={draft.work_scope}
                  onChange={(e) =>
                    update((n) => {
                      n.work_scope = e.target.value;
                    })
                  }
                />
              </label>
              <h3>摘要表达结构</h3>
              <p className="thesis-plan-help">
                这里安排摘要需要回答的问题，最终摘要根据正文和实际结果定稿。
              </p>
              {[
                ["problem", "具体问题"],
                ["approach", "方法或方案"],
                ["work_scope", "工作范围"],
              ].map(([key, label]) => (
                <label key={key}>
                  {label}
                  <textarea
                    value={draft.abstract_plan[key]}
                    onChange={(e) =>
                      update((n) => {
                        n.abstract_plan[key] = e.target.value;
                      })
                    }
                  />
                </label>
              ))}
              {[
                ["result_questions", "结果需要回答什么"],
                ["conclusion_questions", "结论需要回应什么"],
                ["keywords", "关键词候选"],
              ].map(([key, label]) => (
                <label key={key}>
                  {label}（每行一项）
                  <textarea
                    value={draft.abstract_plan[key].join("\n")}
                    onChange={(e) =>
                      update((n) => {
                        n.abstract_plan[key] = lines(e.target.value);
                      })
                    }
                  />
                </label>
              ))}
              {draft.unresolved_core.length > 0 && (
                <div className="thesis-plan-alert">
                  <strong>核心范围尚未闭合</strong>
                  <ul>
                    {draft.unresolved_core.map((x: string, i: number) => (
                      <li key={i}>{x}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
          {tab === "章节与段落" && (
            <div className="thesis-plan-layout">
              <nav className="thesis-plan-tree" aria-label="章节计划目录">
                {draft.nodes.map((node: Row) => (
                  <button
                    key={node.id}
                    className={selectedNode?.id === node.id ? "selected" : ""}
                    style={{ paddingInlineStart: 14 + depth(node) * 12 }}
                    onClick={() => setNodeId(node.id)}
                  >
                    <span>{node.title}</span>
                    <small>
                      {node.task_ids.length} 项任务
                      {node.heading_node_id ? " · 正文小节" : ""}
                    </small>
                  </button>
                ))}
              </nav>
              <div className="thesis-plan-content">
                {selectedNode && (
                  <>
                    <h3>{selectedNode.title}</h3>
                    <label>
                      章节或小节标题
                      <input
                        value={selectedNode.title}
                        onChange={(e) =>
                          update((n) => {
                            n.nodes.find(
                              (x: Row) => x.id === selectedNode.id,
                            ).title = e.target.value;
                          })
                        }
                      />
                    </label>
                    <label>
                      本节核心内容与职责
                      <textarea
                        aria-label="本节核心内容与职责"
                        value={selectedNode.purpose}
                        onChange={(e) =>
                          update((n) => {
                            n.nodes.find(
                              (x: Row) => x.id === selectedNode.id,
                            ).purpose = e.target.value;
                          })
                        }
                      />
                    </label>
                    <p className="thesis-plan-help">
                      接收：{selectedNode.receives.join("；") || "未单列"}
                      <br />
                      交付：{selectedNode.delivers.join("；") || "见本节任务"}
                      <br />
                      避免重复：
                      {selectedNode.scope_out.join("；") || "按全文分工核对"}
                    </p>
                    {selectedTasks.map((task, index) => (
                      <article className="thesis-plan-task" key={task.id}>
                        <div className="thesis-plan-task-heading">
                          <label><input type="checkbox" aria-label={"选择起草任务：" + task.question} checked={Boolean(taskSelection[task.id])} disabled={view.id !== data?.current?.id || !selectedStatus.get(task.id)?.ready} onChange={(e) => setTaskSelection((old) => ({...old, [task.id]: e.target.checked}))} />任务 {index + 1}</label>
                          <span>{typeLabel[task.assertion]}</span>
                          <span>
                            {task.words_min}–{task.words_max} 字建议
                          </span>
                        </div>
                        <label>
                          本段回答的问题
                          <textarea
                            aria-label="本段回答的问题"
                            value={task.question}
                            onChange={(e) =>
                              update((n) => {
                                n.tasks.find(
                                  (t: Row) => t.id === task.id,
                                ).question = e.target.value;
                              })
                            }
                          />
                        </label>
                        {[
                          ["required_points", "必须写清的内容"],
                          ["analysis", "需要展开的分析"],
                          ["acceptance", "完成条件"],
                        ].map(([key, label]) => (
                          <label key={key}>
                            {label}
                            <textarea
                              rows={2}
                              aria-label={label}
                              value={task[key].join("\n")}
                              onChange={(e) =>
                                update((n) => {
                                  n.tasks.find((t: Row) => t.id === task.id)[
                                    key
                                  ] = lines(e.target.value);
                                })
                              }
                            />
                          </label>
                        ))}
                        <div className="thesis-plan-task-links">
                          <span>
                            依据：
                            {task.evidence_requirement_ids
                              .map(
                                (id: string) =>
                                  draft.requirements.find(
                                    (r: Row) => r.id === id,
                                  )?.question,
                              )
                              .join("；") ||
                              "没有单列材料要求，仍须经过正文事实核对"}
                          </span>
                          <span>
                            图表：
                            {task.visual_ids
                              .map(
                                (id: string) =>
                                  draft.visuals.find((v: Row) => v.id === id)
                                    ?.title,
                              )
                              .join("；") || "无"}
                          </span>
                        </div>
                        {view.id === data?.current?.id &&
                          (selectedStatus.get(task.id) as Row)?.gaps?.map(
                            (g: Row, i: number) => (
                              <p className="thesis-plan-alert" key={i}>
                                {g.issues.join("；")}
                              </p>
                            ),
                          )}
                      </article>
                    ))}
                    <button
                      className="btn"
                      onClick={() =>
                        update((n) => {
                          const id = "task-" + crypto.randomUUID();
                          n.tasks.push({
                            id,
                            node_id: selectedNode.id,
                            question: "",
                            required_points: [""],
                            analysis: [],
                            assertion: "description",
                            evidence_requirement_ids: [],
                            visual_ids: [],
                            claim_ids: [],
                            acceptance: [""],
                            words_min: 100,
                            words_max: 350,
                            atomic_group: null,
                          });
                          n.nodes
                            .find((x: Row) => x.id === selectedNode.id)
                            .task_ids.push(id);
                        })
                      }
                    >
                      新增段落任务
                    </button>
                    {!selectedTasks.length && (
                      <p className="thesis-plan-help">
                        {draft.nodes.some(
                          (n: Row) => n.parent_id === selectedNode.id,
                        )
                          ? "本级为目录容器，正文由下级小节持有，生成时不重复展开。"
                          : "本节尚需补充具体段落任务；完成结构后再核对采用。"}
                      </p>
                    )}
                    <button className="btn primary" disabled={Boolean(pending) || dirty || view.id !== data?.current?.id || Boolean(data?.conflict) || !selectedTasks.some((t) => selectedStatus.get(t.id)?.ready)} onClick={() => void run("write-ready", async () => {
                      const sections = await api<Row[]>(`/projects/${pid}/sections`);
                      const section = sections.find((s) => s.id === selectedNode.section_id);
                      const ready = selectedTasks.filter((t) => selectedStatus.get(t.id)?.ready);
                      const chosen = ready.filter((t) => taskSelection[t.id]);
                      const checkpoint = data?.partial_checkpoints?.find((r) => r.section_id === selectedNode.section_id);
                      return submitWriting(pid,selectedNode.section_id,{base_revision_id: section?.current_revision_id || null, operation: "generate", ...(chosen.length ? {paper_plan_task_ids: chosen.map((t) => t.id)} : {}), ...(checkpoint ? {paper_plan_seed_execution: checkpoint.id, paper_plan_continue: true} : {}), ...(budget ? {budget_limit: Number(budget)} : {})});
                    }, "已创建就绪任务的写作候选，健康成果将保留；未完成任务仍单独记录")}>起草选中或就绪任务</button>
                    <button
                      className="btn"
                      disabled={
                        view.id !== data?.current?.id || Boolean(data?.conflict)
                      }
                      onClick={() => onWrite(selectedNode.section_id)}
                    >
                      打开本节正文
                    </button>
                    <button
                      className="btn"
                      disabled={
                        Boolean(pending) ||
                        dirty ||
                        view.id !== data?.current?.id ||
                        Boolean(data?.conflict)
                      }
                      onClick={() =>
                        void run(
                          "check-current",
                          () =>
                            send(path + "/" + view.id + "/check-body", {
                              section_id: selectedNode.section_id,
                              ...budgetBody(),
                            }),
                          "现有正文复核已创建；只核对任务与依据，不重新起草",
                        )
                      }
                    >
                      复核现有正文
                    </button>
                  </>
                )}
              </div>
            </div>
          )}
          {tab === "图表清单" && (
            <div className="thesis-plan-content">
              {draft.visuals.length ? (
                draft.visuals.map((v: Row) => (
                  <article className="thesis-plan-task" key={v.id}>
                    <h3>{v.title}</h3>
                    <p>{v.purpose}</p>
                    <p className="thesis-plan-help">
                      类型：
                      {
                        (
                          {
                            diagram: "结构或流程示意",
                            screenshot: "真实运行截图",
                            table: "数据或比较表",
                            chart: "数据图",
                          } as Row
                        )[v.kind]
                      }{" "}
                      · {v.required ? "必需" : "可选"}
                    </p>
                    <ul>
                      {v.content.map((x: string, i: number) => (
                        <li key={i}>{x}</li>
                      ))}
                    </ul>
                    <p>
                      首次解释：
                      {
                        draft.tasks.find((t: Row) => t.id === v.anchor_task_id)
                          ?.question
                      }
                    </p>
                    <p>完成检查：{v.completion_checks.join("；")}</p>
                    <label>
                      已有图表资产
                      <select
                        value={v.artifact_id || ""}
                        onChange={(e) =>
                          update((n) => {
                            n.visuals.find(
                              (x: Row) => x.id === v.id,
                            ).artifact_id = e.target.value || null;
                          })
                        }
                      >
                        <option value="">
                          尚未选择资产；原生表格可直接选择正文节点
                        </option>
                        {(catalogue?.assets || []).map((a: Row) => (
                          <option value={a.id} key={a.id}>
                            {a.name} · {a.kind}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      需要检查的正文图表
                      <select
                        aria-label={"检查图表：" + v.title}
                        value={visualNodes[v.id] || ""}
                        onChange={(e) =>
                          setVisualNodes((old) => ({
                            ...old,
                            [v.id]: e.target.value,
                          }))
                        }
                      >
                        <option value="">在对应正文插入后选择</option>
                        {(catalogue?.visual_nodes || [])
                          .filter(
                            (a: Row) =>
                              a.section_id ===
                              draft.nodes.find(
                                (n: Row) =>
                                  n.id ===
                                  draft.tasks.find(
                                    (t: Row) => t.id === v.anchor_task_id,
                                  )?.node_id,
                              )?.section_id,
                          )
                          .map((a: Row) => (
                            <option key={a.node_id} value={a.node_id}>
                              {a.caption} ·{" "}
                              {a.kind === "table" ? "表格" : "图片"}
                            </option>
                          ))}
                      </select>
                    </label>
                    <button
                      className="btn"
                      disabled={
                        dirty ||
                        Boolean(pending) ||
                        view.id !== data?.current?.id ||
                        !visualNodes[v.id]
                      }
                      onClick={() =>
                        void run(
                          "visual-check",
                          () =>
                            send(
                              path +
                                "/" +
                                view.id +
                                "/visuals/" +
                                v.id +
                                "/check",
                              { node_id: visualNodes[v.id], reviewed: true },
                            ),
                          "已记录对所选图表内容、图文关系和可读性的人工核对",
                        )
                      }
                    >
                      已核对图表，记录检查
                    </button>
                    <p className="thesis-plan-help">
                      绑定资产后仍需核对内容、图文关系和导出可读性；源码示意不能代替运行截图。
                    </p>
                  </article>
                ))
              ) : (
                <p>当前没有选择图表需求。</p>
              )}
            </div>
          )}
          {tab === "材料准备" && (
            <div className="thesis-plan-content">
              <button
                className="btn"
                disabled={Boolean(pending) || running || dirty}
                onClick={() =>
                  void run(
                    "prepare",
                    () => send(path + "/" + view.id + "/prepare", budgetBody()),
                    "材料准备任务已创建；新增依据将在修订候选中核对",
                  )
                }
              >
                检索与准备可自动取得的材料
              </button>
              <p className="thesis-plan-help">
                检索和读取可以自动推进。实验、真实截图、业务修改和需要作者判断的事项会保留明确任务。
              </p>
              {draft.requirements.map((r: Row) => (
                <article className="thesis-plan-task" key={r.id}>
                  <h3>{r.question}</h3>
                  <p>
                    需要的依据类型：{r.source_types.join("、")} ·{" "}
                    {r.required ? "阻塞相关断言" : "可选补充"}
                  </p>
                  <label>
                    绑定已有原文观察
                    <select
                      multiple
                      aria-label={"绑定依据：" + r.question}
                      value={r.evidence_ids}
                      onChange={(e) => {
                        const ids = Array.from(
                          e.target.selectedOptions,
                          (x) => x.value,
                        );
                        update((n) => {
                          n.requirements.find(
                            (x: Row) => x.id === r.id,
                          ).evidence_ids = ids;
                        });
                      }}
                    >
                      {(catalogue?.evidence_catalogue || []).map(
                        (item: Row) => (
                          <option key={item.id} value={item.id}>
                            {item.title || item.kind} · {item.kind}
                          </option>
                        ),
                      )}
                    </select>
                  </label>
                  <p className="thesis-plan-help">
                    已找到、已读取与语义支持是不同状态。改变绑定后需保存和重新核对。
                  </p>
                </article>
              ))}
              {draft.preparations.map((p: Row) => (
                <article className="thesis-plan-task" key={p.id}>
                  <strong>{p.title}</strong>
                  <span className="thesis-plan-state">{prepLabel[p.kind]}</span>
                  <p>获取方式：{p.method}</p>
                  <p>所需产物：{p.output}</p>
                  <p>完成标准：{p.completion_checks.join("；")}</p>
                  <p>登记状态：{(view.preparation_receipts || []).find((r: Row) => r.preparation_id === p.id)?.state === "available" ? "已登记产物，按当前条件检查" : "待取得或检查实际产物"}</p>
                  <p className="thesis-plan-help">未提交的说明保存在本机草稿，登记并检查后才计为准备记录。</p>
                  <label>实际产物或作者裁决<textarea aria-label={"准备产物：" + p.title} value={preparationOutputs[p.id] || ""} onChange={(e) => { const next = {...preparationOutputs, [p.id]: e.target.value}; setPreparationOutputs(next); rememberPreparation(next, preparationEnvironments); }} placeholder="填写可复核产物位置、结果范围或明确裁决；确认不会替代实际运行依据。" /></label>
                  {Object.entries(p.environment).map(([key, expected]) => <label key={key}>实际环境 {key}（要求：{String(expected)}）<input aria-label={"实际环境：" + p.title + " " + key} value={preparationEnvironments[p.id]?.[key] || ""} onChange={(e) => { const next = {...preparationEnvironments, [p.id]: {...preparationEnvironments[p.id], [key]: e.target.value}}; setPreparationEnvironments(next); rememberPreparation(preparationOutputs, next); }} /></label>)}
                  <button className="btn" disabled={Boolean(pending) || dirty || !preparationOutputs[p.id]?.trim()} onClick={() => void run("complete-preparation", () => send(`${path}/${view.id}/preparations/${p.id}/complete`, {confirmed: true, output: preparationOutputs[p.id], environment: preparationEnvironments[p.id] || {}}), "准备产物已登记并检查；实验和截图仍须有相应真实依据")}>核对完成标准并登记产物</button>
                  {Object.keys(p.environment).length > 0 && (
                    <p>
                      环境要求：
                      {Object.entries(p.environment)
                        .map(([k, v]) => `${k}：${v}`)
                        .join("；")}
                    </p>
                  )}
                </article>
              ))}
            </div>
          )}
          {tab === "审查与版本" && (
            <div className="thesis-plan-content">
              <p>
                {view.validation?.semantic?.summary ||
                  "尚未完成独立的方案核对。结构完整不代表全部事实已有证据。"}
              </p>
              {(view.impact?.actions || []).map((action: Row, i: number) => <p className="thesis-plan-notice" key={"impact-" + i}><strong>{{materials: "重新取材", review: "重检内容", rewrite: "局部改写", arrangement: "编排更新"}[action.kind as string] || action.kind}：</strong>{action.message}</p>)}
              {findings.map((f, i) => (
                <div
                  className={
                    f.severity === "blocker"
                      ? "thesis-plan-alert"
                      : "thesis-plan-notice"
                  }
                  key={i}
                >
                  {f.message}
                </div>
              ))}
              <label>
                与历史版本比较
                <select
                  aria-label="比较方案版本"
                  value={baseline?.id || ""}
                  onChange={async (e) =>
                    setBaseline(
                      e.target.value
                        ? await api(path + "/" + e.target.value)
                        : null,
                    )
                  }
                >
                  <option value="">选择比较基准</option>
                  {(data?.revisions || [])
                    .filter((r) => r.id !== view.id)
                    .map((r) => (
                      <option key={r.id} value={r.id}>
                        {stateLabel[r.state] || r.state} ·{" "}
                        {new Date(r.created_at).toLocaleString("zh-CN")}
                      </option>
                    ))}
                </select>
              </label>
              {baseline && (
                <p>
                  {changes.length
                    ? `${changes.length} 项任务有新增、删除或内容调整。保存候选后按依赖重新核对。`
                    : "段落任务内容相同；研究范围、材料、图表或目录变化仍会单独校验。"}
                </p>
              )}
              <details>
                <summary>高级结构编辑</summary>
                <p className="thesis-plan-help">
                  用于调整目录映射、任务关系及准备要求。编号与引用会由程序检查，不能在这里填写核验状态。
                </p>
                <textarea
                  className="thesis-plan-json"
                  rows={14}
                  value={advanced}
                  onChange={(e) => {
                    if (!dirtyRef.current)
                      editHeadRef.current = data?.head?.revision_id || null;
                    if (view) {
                      setFetched(view);
                      setSelection(view.id);
                    }
                    advancedDirtyRef.current = true;
                    setDirty(true);
                    setAdvanced(e.target.value);
                  }}
                  aria-label="方案结构JSON"
                />
                <button
                  className="btn"
                  disabled={Boolean(pending)}
                  onClick={() => void save()}
                >
                  验证并保存结构候选
                </button>
              </details>
            </div>
          )}
        </fieldset>
      )}
    </section>
  );
}
