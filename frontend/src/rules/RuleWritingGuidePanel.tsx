import { useCallback, useEffect, useState } from "react";
import { BookOpenCheck, Download, Sparkles } from "lucide-react";
import { api, apiUrl, send } from "../client";
import { ruleScopeLabel, stateLabels } from "../RuleEditor";
import type { Row } from "../workspace/types";

export default function RuleWritingGuidePanel({ pid }: { pid: string }) {
  const [data, setData] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [runInfo, setRunInfo] = useState<Row | null>(null);
  const path = `/projects/${pid}/skills/rule-summaries`;

  const refresh = useCallback(async () => {
    try {
      setData(await api(path));
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
  }, [path]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!data?.task || !["queued", "running"].includes(data.task.status)) return;
    const timer = window.setInterval(() => void refresh(), 2500);
    return () => window.clearInterval(timer);
  }, [data?.task?.status, refresh]);

  const generate = async () => {
    setBusy(true);
    setError("");
    try {
      setRunInfo(await send(path, {}));
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  const task = data?.task;
  const running = ["queued", "running"].includes(task?.status ?? "");
  const current = data?.summary_current;
  const chunks: Row[] = Array.isArray(data?.summary?.chunks) ? data.summary.chunks : [];
  return (
    <section className="panel mb" aria-label="章节写作指南">
      <div className="section-heading">
        <div>
          <h2>章节写作指南</h2>
          <p className="muted">
            将已发布规则归纳成按章节读取的 skill 指南，并保留原规则编号以便核对。
          </p>
        </div>
        <BookOpenCheck size={21} aria-hidden="true" />
      </div>
      <div className="rule-package-status">
        <div>
          <strong>
            {current
              ? `当前规则包 V${data?.package_version} 的指南已就绪`
              : task?.status === "running"
                ? "正在生成章节指南"
                : task?.status === "queued"
                  ? "章节指南等待处理"
                  : task?.status === "failed"
                    ? "上次生成未完成"
                    : data?.literal_guide_available ? "原文规则指南已就绪" : "尚未发布当前版本规则"}
          </strong>
          <p>
            {current
              ? `已归纳 ${data?.summary?.rule_count ?? 0} 条规则；模型 ${data?.summary?.model ?? ""}。`
              : running
                ? `${task?.phase ?? "正在排队"} · ${task?.progress ?? 0}%`
                : "原文指南无需模型调用即可使用和导出；AI归纳是可选增强，保留原规则范围、强弱及来源。"}
          </p>
        </div>
        <button
          className="btn"
          disabled={busy || running || !data?.rule_count}
          onClick={() => void generate()}
        >
          <Sparkles size={15} />
          {busy || running ? "处理中" : current ? "更新指南" : "生成指南"}
        </button>
        {(current || data?.literal_guide_available) && (
          <a className="btn" href={apiUrl(`/projects/${pid}/skills/export`)} download>
            <Download size={15} />
            下载 skill 包
          </a>
        )}
      </div>
      <small className="muted">
        点击AI归纳按钮会使用当前模型并按实际请求计费；基础原文指南不计模型费用。导出保留规则版本和来源。
      </small>
      {runInfo && (
        <p className="muted">
          本次计划 {runInfo.request_count} 次模型请求 · {runInfo.model}
        </p>
      )}
      {current && chunks.length > 0 && (
        <details className="rule-guide-preview">
          <summary>检查章节归纳（{chunks.length} 组）</summary>
          {chunks.map((chunk, chunkIndex) => {
            const items: Row[] = [
              ...(Array.isArray(chunk.guidance)
                ? chunk.guidance.map((item: Row) => ({ ...item, kind: "写作指南" }))
                : []),
              ...(Array.isArray(chunk.checks)
                ? chunk.checks.map((item: Row) => ({ ...item, kind: "核对项" }))
                : []),
            ];
            return (
              <section className="rule-guide-chunk" key={`${chunk.scope}-${chunkIndex}`}>
                <h3>{ruleScopeLabel({ scope: chunk.scope } as Row)}</h3>
                {items.map((item, index) => (
                  <div className="rule-guide-entry" key={`${item.kind}-${index}`}>
                    <strong>{item.kind}</strong>
                    <p>{item.text}</p>
                    <details className="rule-guide-citations">
                      <summary>查看原规则（{(item.rule_ids ?? []).length}）</summary>
                      {(item.rule_ids ?? []).map((identity: string) => {
                        const original = data?.rule_details?.[identity];
                        return (
                          <div className="rule-guide-citation" key={identity}>
                            <strong>{stateLabels[original?.modality] ?? original?.modality ?? identity}</strong>
                            <p>{original?.statement ?? "当前规则详情不可用"}</p>
                            <small>
                              {original?.source_file ?? "规则来源"}
                              {original?.page ? ` · 第 ${original.page} 页` : ""} · {identity}
                            </small>
                          </div>
                        );
                      })}
                    </details>
                  </div>
                ))}
              </section>
            );
          })}
        </details>
      )}
      {error && <p role="alert" className="error-text">{error}</p>}
      {task?.status === "failed" && task.error && <p role="alert" className="error-text">{task.error}</p>}
    </section>
  );
}
