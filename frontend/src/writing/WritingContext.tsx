import { useEffect, useState } from "react";
import { api, send } from "../client";
import { Modal } from "../ui/WorkbenchControls";
import type { Row } from "../core/presentation";
import "./writingContext.css";

const positions = (rows: Row[]) =>
  rows.map((n) => n.position).join("、") || "无";
const short = (id?: string) => id?.slice(0, 10) || "未绑定";

export function ContextPreview({
  pid,
  body,
  onClose,
  onSubmit,
}: {
  pid: string;
  body: Row;
  onClose: () => void;
  onSubmit: (body: Row) => Promise<void>;
}) {
  const selection = body.target_node_ids.length > 0;
  const [mode, setMode] = useState(selection ? "selected_only" : "project");
  const [advice, setAdvice] = useState<Row[]>([]),
    [mid, setMid] = useState("");
  const [preview, setPreview] = useState<Row | null>(null),
    [error, setError] = useState(""),
    [sending, setSending] = useState(false);
  const comment = advice.find((a) => a.id === mid);
  const request = {
    ...body,
    reading_scope: mode,
    ...(comment ? { mentor_id: comment.id, mentor_stamp: comment.stamp } : {}),
  };
  useEffect(() => {
    let active = true;
    api(`/projects/${pid}/work-assistant/mentor`)
      .then((r) => {
        if (active)
          setAdvice(
            (Array.isArray(r) ? r : r.items).filter(
              (a: Row) =>
                a.section_id === body.section_id &&
                ["open", "planned"].includes(a.status),
            ),
          );
      })
      .catch(() => {
        if (active) setError("导师意见暂时无法读取，请稍后重试");
      });
    return () => {
      active = false;
    };
  }, [pid, body.section_id]);
  useEffect(() => {
    let active = true;
    setPreview(null);
    setError("");
    send(`/projects/${pid}/writing-context/preview`, request)
      .then((r) => {
        if (active) setPreview(r);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [pid, body, mode, mid]);
  const submit = async () => {
    if (!preview || sending) return;
    setSending(true);
    setError("");
    try {
      await onSubmit({ ...request, preview_hash: preview.preview_hash });
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  };
  return (
    <Modal
      title="本次写作使用的资料"
      onClose={() => {
        if (!sending) onClose();
      }}
      wide
    >
      <div className="writing-context-sheet">
        <h3>{body.title}</h3>
        <div className="wc-fields">
          <label className="field">
            阅读范围
            <select
              disabled={sending}
              value={mode}
              onChange={(e) => {
                setPreview(null);
                setMode(e.target.value);
              }}
            >
              {selection && (
                <option value="selected_only">仅选区、必要邻段与依据</option>
              )}
              <option value="project">跟随项目设置</option>
              <option value="full_manuscript">全文参照</option>
            </select>
          </label>
          {advice.length > 0 && (
            <label className="field">
              关联导师意见
              <select
                disabled={sending}
                value={mid}
                onChange={(e) => {
                  setPreview(null);
                  setMid(e.target.value);
                }}
              >
                <option value="">不关联</option>
                {advice.map((a) => (
                  <option value={a.id} key={a.id}>
                    {a.comment}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {comment && (
          <p>验收条件　{comment.criteria || "请先在工作助理中填写"}</p>
        )}
        {error && (
          <p className="wc-alert" role="alert">
            {error}
          </p>
        )}
        {!preview && !error && <p role="status">正在核对版本和阅读范围…</p>}
        {preview && (
          <>
            <div className="wc-readout">
              <div>
                <small>允许修改</small>
                <strong>
                  {selection
                    ? `第 ${positions(preview.selection.targets)} 段`
                    : "当前章节"}
                </strong>
              </div>
              <div>
                <small>只读参照</small>
                <strong>
                  {mode === "selected_only"
                    ? `邻段 ${positions(preview.selection.neighbors)}`
                    : preview.paper_context?.scope === "full_saved_manuscript"
                      ? "已保存全文"
                      : "章节及依赖"}
                </strong>
              </div>
              <div>
                <small>正文输入估算</small>
                <strong>
                  {preview.minimum_input_estimate.toLocaleString()}
                </strong>
              </div>
            </div>
            <p>
              提纲版本 {preview.outline_revision_id}　正文{" "}
              {short(preview.draft_revision_id)}　篇幅预算{" "}
              {short(preview.budget_revision_id)}
            </p>
            <p className="muted">
              {preview.method}。接口容量{" "}
              {preview.context_limit.toLocaleString()}，输出预留{" "}
              {preview.reserved_output.toLocaleString()}
              。实际选材和发送记录可在任务详情中查看。
            </p>
            <details>
              <summary>
                可检索资料 {preview.available_files.length} 份 · 规则包{" "}
                {preview.rule_count} 条
              </summary>
              <ul>
                {preview.available_files.map((f: Row) => (
                  <li key={f.id}>{f.name}</li>
                ))}
              </ul>
            </details>
            {preview.gaps.map((g: string) => (
              <p className="wc-alert" key={g}>
                {g}
              </p>
            ))}
            {!preview.can_load && (
              <p role="alert" className="wc-alert">
                {preview.paper_context?.message ||
                  "超过可用容量，请缩小选区或调整阅读范围。"}
              </p>
            )}
          </>
        )}
        <div className="actions">
          <button
            type="button"
            className="btn"
            disabled={sending}
            onClick={onClose}
          >
            返回编辑
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={sending || !preview?.can_load}
            onClick={() => void submit()}
          >
            {sending ? "提交中…" : "确认并生成候选"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function ContextTrace({ pid, task }: { pid: string; task: Row }) {
  const [trace, setTrace] = useState<Row | null>(null),
    [error, setError] = useState("");
  const load = () => {
    setError("");
    api(`/projects/${pid}/tasks/${task.id}/writing-context`)
      .then(setTrace)
      .catch((e) => setError(e.message));
  };
  const changes = task.result?.selection_changes;
  return (
    <details
      className="writing-context-sheet wc-trace"
      onToggle={(e) => {
        if (e.currentTarget.open && !trace) load();
      }}
    >
      <summary>本次输入、来源与版本</summary>
      {error && <p role="alert">{error}</p>}
      {trace?.legacy ? (
        <p>{trace.message}</p>
      ) : (
        trace && (
          <>
            <p>
              快照 {short(trace.context_snapshot_id)}　提纲{" "}
              {trace.root.outline_revision_id}　篇幅预算{" "}
              {short(trace.root.budget_revision_id)}　正文{" "}
              {short(trace.root.draft_revision_id)}
            </p>
            {trace.root.selection && (
              <p>
                可改第 {positions(trace.root.selection.targets)} 段，邻段{" "}
                {positions(trace.root.selection.neighbors)} 只读
              </p>
            )}
            {trace.root.mentor_id && (
              <p>
                已关联导师意见 {short(trace.root.mentor_id)}
                ，采用后仍需作者复核。
              </p>
            )}
            {trace.compatibility.needs_review && (
              <p className="wc-alert">
                版本变化，需复核 {trace.compatibility.conflicts.join("、")}
              </p>
            )}
            {trace.compatibility.new_files > 0 && (
              <p>
                任务创建后新增 {trace.compatibility.new_files}{" "}
                份文件，未纳入原始清单。
              </p>
            )}
            {changes && Object.keys(changes).length > 0 && (
              <details>
                <summary>请复核数字、引用、限定条件与术语变化</summary>
                <pre>{JSON.stringify(changes, null, 2)}</pre>
              </details>
            )}
            <p>
              已记录 {trace.stages.length} 个阶段输入，{trace.attempts.length}{" "}
              次端点请求准备。准备记录与实际发送状态分别显示。
            </p>
            {trace.blocked?.map((v:Row,i:number)=><p key={i} role="alert">已停止发送，请核对{v.reasons.join('、')}</p>)}
            {trace.stages.map((s: Row) => (
              <details key={s.id}>
                <summary>
                  {s.stage} · 来源 {s.selected_blocks.length} 项 · 输入估算{" "}
                  {s.token_estimate.toLocaleString()}
                </summary>
                <p>
                  估算方式 {s.estimate_method}，未列入的文件{" "}
                  {s.excluded_files.length} 份
                </p>
                <ul>
                  {s.selected_blocks.map((r: Row, i: number) => (
                    <li key={i}>
                      {r.selection_reason} · {r.source_id} ·{" "}
                      {String(r.source_version ?? "待核对")}{" "}
                      {r.kind === "paragraph" && `（第 ${r.locator} 段）`}
                    </li>
                  ))}
                </ul>
                {s.gaps.map((g: string, i: number) => (
                  <p className="wc-alert" key={i}>
                    {g}
                  </p>
                ))}
              </details>
            ))}
            {trace.attempts.map((a: Row) => (
              <p key={a.attempt_id}>
                {a.stage} · {a.state} · 请求 {short(a.wire_hash)} · 阅读凭据{" "}
                {a.reading_deliveries?.length ?? 0} 条
              </p>
            ))}
            <button type="button" className="btn" onClick={load}>
              刷新核对
            </button>
          </>
        )
      )}
    </details>
  );
}
