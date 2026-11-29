import { useEffect, useState } from "react";
import { post, useResource, type Row } from "../writingShared";
import { useRetrievalScope } from "./useRetrievalScope";

const names: Record<string, string> = {
  unknown: "来源类型待确认",
  working_directory: "工作目录",
  git_commit: "Git 提交",
  frozen_copy: "冻结副本",
  imported_package: "导入包",
  ready: "来源已具备，仍需核查主张",
  ready_with_gaps: "可以准备，存在待补范围",
  needs_material: "需要补充依据",
  blocked_access: "来源访问受阻",
  not_built: "尚未建立",
  building: "正在建立",
  failed: "建立未完成",
  source_available_not_semantically_verified: "已读取，语义仍需核对",
  needs_reading: "已发现来源，尚需读取",
  missing: "缺少来源",
};

export default function ProjectRetrievalPanel({
  pid,
  epoch,
  sectionId,
  snapshotId,
  onError,
  onChange,
}: {
  pid: string;
  epoch: number;
  sectionId?: string;
  snapshotId?: string;
  onError: (value: string) => void;
  onChange: () => void;
}) {
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const scopeKey = JSON.stringify([pid, sectionId, snapshotId]);
  const beginAction = useRetrievalScope(scopeKey);
  useEffect(() => setBusy(false), [scopeKey]);
  const query = new URLSearchParams();
  if (sectionId) query.set("section_id", sectionId);
  if (snapshotId) query.set("snapshot_id", snapshotId);
  const data = useResource(pid, `/project-retrieval?${query}`, epoch + refresh);
  const value = data.data?.project_id === pid && (!snapshotId || data.data?.snapshot_id === snapshotId) ? data.data : null;
  const source = value?.source_identity;
  useEffect(() => {
    if (
      !busy &&
      (value?.index?.status !== "building" || value?.active_mode === "legacy")
    )
      return;
    const timer = window.setInterval(() => setRefresh((n) => n + 1), 2000);
    return () => window.clearInterval(timer);
  }, [busy, value?.index?.status, value?.active_mode]);
  async function buildIndex() {
    if (!value?.snapshot_id) return;
    const isCurrent = beginAction();
    setBusy(true);
    try {
      await post(pid, `/snapshots/${value.snapshot_id}/retrieval-index`, {});
      if (!isCurrent()) return;
      setRefresh((n) => n + 1);
      onChange();
    } catch (error) {
      if (isCurrent()) onError((error as Error).message);
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }
  return (
    <section
      className="wa-card wa-retrieval-panel"
      aria-label="项目检索与证据预检"
    >
      <h3>项目检索与证据预检</h3>
      <p>
        按章节需要区分文献、设计、实现和执行记录。此处只做本地检查，不调用模型。
      </p>
      {data.error && <p role="alert">{data.error}</p>}
      {!value && !data.error && <p>正在核对来源与章节证据需求…</p>}
      {value && (
        <>
          {source ? (
            <div className="wa-source-identity">
              <strong>{names[source.source_kind] || source.source_kind}</strong>
              <p className="wa-wrap">
                {source.bound_root || "导入来源尚未绑定本机目录"}
              </p>
              <p>
                采集时间：
                {source.captured_at
                  ? new Date(source.captured_at).toLocaleString()
                  : "未记录"}{" "}
                · 快照 {value.snapshot_id?.slice(0, 8)}
              </p>
              {source.copied_from && (
                <p className="wa-wrap">副本原始来源：{source.copied_from}</p>
              )}
              {source.source_kind === "frozen_copy" && (
                <p className="wa-notice">
                  当前使用冻结副本。真实项目后续修改不会自动进入此副本；请核对研究基线。
                </p>
              )}
              {source.requires_source_confirmation && (
                <p className="wa-notice">
                  请在研究项目来源中声明此目录的类型。目录名称不能证明它是最新项目。
                </p>
              )}
              {source.provenance_notice && (
                <p className="wa-notice">{source.provenance_notice}</p>
              )}
            </div>
          ) : (
            <p>尚未绑定代码快照。文献型章节仍可依据获准使用的研究原文准备。</p>
          )}
          <div className="wa-actions">
            <label>
              检索方式
              <select
                aria-label="项目检索方式"
                disabled={busy}
                value={value.active_mode || "v2"}
                onChange={(e) => {
                  const mode = e.target.value;
                  const isCurrent = beginAction();
                  setBusy(true);
                  void post(
                    pid,
                    "/project-retrieval-policy",
                    { policy: { mode } },
                    "PUT",
                  )
                    .then(() => {
                      if (!isCurrent()) return;
                      setRefresh((n) => n + 1);
                      onChange();
                    })
                    .catch((error) => { if (isCurrent()) onError(error.message); })
                    .finally(() => { if (isCurrent()) setBusy(false); });
                }}
              >
                <option value="v2">增强检索</option>
                <option value="legacy">兼容检索</option>
              </select>
            </label>
            <span>
              检索索引：
              {value.index?.status === "ready"
                ? "就绪"
                : names[value.index?.status] || "待检查"}{" "}
              · {value.index?.file_count ?? 0} 个文件 ·{" "}
              {value.index?.unit_count ?? 0} 个可定位范围
            </span>
            <button
              type="button"
              disabled={busy || !value.snapshot_id}
              onClick={() => void buildIndex()}
            >
              建立或核对检索索引
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => setRefresh((n) => n + 1)}
            >
              刷新本地预检
            </button>
          </div>
          {value.index?.status === "building" &&
            value.index?.details?.phase && (
              <p role="status">
                {value.index.details.phase}：{value.index.details.current} /{" "}
                {value.index.details.total}
              </p>
            )}
          {value.active_mode === "legacy" && (
            <p className="wa-notice">
              当前使用兼容检索恢复访问，中文与代码定位效果可能受旧索引限制；原始快照和证据要求继续保留。
            </p>
          )}
          <p>
            已保存理解 {value.cache?.completed_understanding_packets ?? 0}{" "}
            份，带来源依赖的事实卡{" "}
            {value.cache?.source_dependent_fact_cards ?? 0}{" "}
            份。复用时会重新核查版本和权限。
          </p>
          <details open>
            <summary>各章证据需求与缺口</summary>
            {(value.sections ?? []).map((chapter: Row) => (
              <article
                className="wa-retrieval-chapter"
                key={chapter.section_id}
              >
                <strong>{chapter.title}</strong>
                <p>
                  {names[chapter.assessment?.status] ||
                    chapter.assessment?.status}
                </p>
                {(chapter.assessment?.requirements ?? []).map(
                  (requirement: Row) => (
                    <p key={requirement.id}>
                      {requirement.description}：
                      {names[requirement.status] || requirement.status}
                    </p>
                  ),
                )}
                {!(chapter.assessment?.requirements ?? []).length && (
                  <p>按具体主张选择依据，本章没有统一的最低代码数量要求。</p>
                )}
                {(chapter.assessment?.gaps ?? []).map(
                  (gap: Row, index: number) => (
                    <p className="wa-notice" key={`${gap.code}-${index}`}>
                      {gap.reason}。{gap.next_action}
                    </p>
                  ),
                )}
                {(chapter.assessment?.blocker ?? []).map((block: Row) => (
                  <p role="alert" key={block.evidence_id}>
                    来源 {block.evidence_id.slice(0, 8)}：
                    {typeof block.reason === "string"
                      ? block.reason
                      : block.reason?.message || "访问或版本核查未通过"}
                  </p>
                ))}
              </article>
            ))}
          </details>
          <details>
            <summary>实际阅读与检索记录</summary>
            <p>记录仅证明读取范围，不代表引用支持或毕业设计运行已通过。</p>
            <ul>
              {(value.recent_readings ?? []).map((reading: Row) => (
                <li key={reading.id}>
                  {reading.relative_path}：{reading.line_start}–
                  {reading.line_end} 行 · 字符 {reading.char_start}–
                  {reading.char_end} · 依据 {reading.evidence_id?.slice(0, 8)}
                </li>
              ))}
            </ul>
            {(value.recent_retrievals ?? []).map((trace: Row) => (
              <details key={trace.id}>
                <summary>{trace.query}</summary>
                <p>
                  {trace.strategy_version} ·{" "}
                  {new Date(trace.created_at).toLocaleString()}
                </p>
                <pre>{JSON.stringify(trace.receipt, null, 2)}</pre>
              </details>
            ))}
            {!value.recent_readings?.length &&
              !value.recent_retrievals?.length && (
                <p>尚无新检索器的阅读或检索记录。</p>
              )}
          </details>
        </>
      )}
    </section>
  );
}
