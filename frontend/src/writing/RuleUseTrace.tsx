import type { Row } from "../workspace/types";
const labels: Record<string, string> = { satisfied: "满足", violation: "违反", not_applicable: "有依据的不适用", unknown: "待判断" };
export default function RuleUseTrace({ quality }: { quality?: Row | null }) {
  if (!quality) return null;
  const summary = quality.rule_application_summary;
  const reviews: Row[] = quality.discourse?.rule_reviews ?? [];
  if (!summary && !reviews.length) return null;
  return <section className="writing-trace-quality" aria-label="逐条规则核验"><strong>规则核验</strong>
    <p>适用 {summary?.applicable ?? "—"} 条 · 已核对 {summary?.reviewed ?? reviews.length} 条 · 待判断 {summary?.unknown ?? "—"} 条 · 违反 {summary?.violations ?? "—"} 条</p>
    {(summary?.deferred_document_rules ?? 0) > 0 && <p>另有 {summary.deferred_document_rules} 条在全文层级核对，本章结果不代替全文核验。</p>}
    <p>已加载不等于已满足；结果对应本稿和冻结规则版本，模型辅助核对仍保留人工复核状态。</p>
    <details><summary>查看逐条依据</summary>{reviews.map(row => <article key={row.rule_id}><p><strong>{labels[row.status] ?? row.status}</strong> · 规则 {row.rule_id}</p><p>{row.reason}</p>{row.quote && <blockquote>{row.quote}</blockquote>}{row.paragraph_indices?.length > 0 && <small>段落 {row.paragraph_indices.map((i: number) => i + 1).join("、")}</small>}</article>)}</details>
  </section>;
}
