import { useEffect, useState } from "react";
import RuleSourcePanel from "./RuleSourcePanel";
import SchoolRuleLibraryPanel from "./SchoolRuleLibraryPanel";
import { api } from "../client";
import type { Row } from "../workspace/types";
export default function RuleHealthPanel({
  pid,
  tick = 0,
}: {
  pid: string;
  tick?: number;
}) {
  const [data, setData] = useState<Row | null>(null);
  const [error, setError] = useState("");
  const [sourceRevision, setSourceRevision] = useState(0);
  useEffect(() => {
    let active = true;
    api(`/projects/${pid}/rules/health`)
      .then((value) => {
        if (active) {
          setData(value);
          setError("");
        }
      })
      .catch((cause) => {
        if (active) setError(String(cause.message ?? cause));
      });
    return () => {
      active = false;
    };
  }, [pid, tick, sourceRevision]);
  if (error) return <p className="alert">规则应用检查：{error}</p>;
  if (!data) return <p className="muted">正在核对当前规则的使用范围…</p>;
  return (
    <>
      <SchoolRuleLibraryPanel pid={pid} tick={tick + sourceRevision} onChanged={() => setSourceRevision((value) => value + 1)} />
      <RuleSourcePanel
        pid={pid}
        tick={tick + sourceRevision}
        onChanged={() => setSourceRevision((v) => v + 1)}
      />
      <section className="panel mb" aria-label="规则应用与待核范围">
        <h2>规则应用与待核范围</h2>
        <p className="muted">
          生效 {data.published_rule_count} 条；待分类{" "}
          {data.record_counts?.candidate ?? 0} 条，参考{" "}
          {data.record_counts?.reference_only ?? 0} 条。历史{" "}
          {data.retired_count} 条保持可追溯。
        </p>
        <p>
          {data.coverage_statement}
          。下表是当前规则的应用预览，实际载入与核验结果见每次写作记录。
        </p>
        <details>
          <summary>各章生成与润色规则</summary>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>章节</th>
                  <th>生成内容规则</th>
                  <th>润色内容规则</th>
                  <th>信息不足 / 来源变化</th>
                </tr>
              </thead>
              <tbody>
                {(data.application_preview ?? []).map((row: Row) => (
                  <tr key={row.section_id}>
                    <td>{row.title}</td>
                    <td>{row.generate.content_rules}</td>
                    <td>{row.polish.content_rules}</td>
                    <td>
                      {row.generate.unknown +
                        row.generate.revoked +
                        row.polish.unknown +
                        row.polish.revoked}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
        <details>
          <summary>条件规范待核（{data.conditional_norm_count}）</summary>
          <p className="muted">
            这些条目可能包含数量、比例或引用要求；先在条款管理中查看原件，确认正式版本和适用范围，不能直接当作全部强制要求。
          </p>
          {(data.conditional_norms ?? []).map((row: Row) => (
            <article key={row.id}>
              <p>{row.statement}</p>
              <small>
                {row.source_file} · 第 {row.page_number ?? "?"} 页 ·{" "}
                {row.reason}
              </small>
            </article>
          ))}
        </details>
        {(data.human_rebase?.unresolved?.length ?? 0) > 0 && (
          <p className="alert">
            {data.human_rebase.unresolved.length}{" "}
            条人工裁决需要与新原文对照；原裁决已保留。
          </p>
        )}
      </section>
    </>
  );
}
