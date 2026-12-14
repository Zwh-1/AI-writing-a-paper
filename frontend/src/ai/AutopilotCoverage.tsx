import { CheckCircle2 } from "lucide-react";
import { useAIAutopilot, type AIDomain } from "./useAIAutopilot";

export default function AutopilotCoverage() {
  const { data } = useAIAutopilot();
  if (!data) return null;
  return (
    <>
    <div className="autopilot-metrics">
      {(
        [
          ["materials", "资料"],
          ["rules", "规则"],
        ] as [AIDomain, string][]
      ).map(([key, label]) => {
        const rate = data[key];
        return (
          <section key={key} aria-label={`${label}自动处理覆盖`}>
            <div className="autopilot-metric-heading">
              <h3>{label}</h3>
              <span>
                <CheckCircle2 size={13} />
                {rate.automatic_completed}/{rate.total} 项已完成
              </span>
            </div>
            <div className="autopilot-rate-pair">
              <div>
                <strong>
                  {rate.ai_percent.toFixed(2)}
                  <small>%</small>
                </strong>
                <span>AI 参与率</span>
              </div>
              <div>
                <strong>
                  {rate.automatic_percent.toFixed(2)}
                  <small>%</small>
                </strong>
                <span>自动完成率</span>
              </div>
            </div>
            <progress
              aria-label={`${label}自动完成率`}
              max={100}
              value={rate.automatic_percent}
            />
            <p>
              AI 参与 {rate.ai_covered}/{rate.total} · 自动完成{" "}
              {rate.automatic_completed}/{rate.total}
            </p>
            <small>{rate.target_met ? "全部完成" : `目标 100% · 尚缺 ${Math.max(0, rate.total - rate.automatic_completed)} 项`}</small>
            {key === "rules" && data.extraction && (
              <small>
                原文提取覆盖 {data.extraction.automatic_completed}/
                {data.extraction.total} · {data.extraction.automatic_percent.toFixed(2)}%
              </small>
            )}
          </section>
        );
      })}
    </div>
    {data.completion_gaps && !data.target_met && <div className="autopilot-result-summary" role="status" aria-label="全部完成所需处理">
      <strong>目标：资料、规则和原文提取全部达到 100%</strong>
      <p>尚缺 {data.completion_gaps.materials_remaining} 份资料、{data.completion_gaps.rules_remaining} 条规则判定、{data.completion_gaps.sources_remaining} 个原文来源。</p>
      {data.completion_gaps.original_comparison_rules > 0 && <p>{data.completion_gaps.original_comparison_rules} 条规则需要对照原图后才能完成，重复文字判定不能代替原图核对。</p>}
      {data.completion_gaps.unread_visual_pages > 0 && <p>另有 {data.completion_gaps.unread_visual_pages} 页原图尚未完整读取。</p>}
      <p>AI 参与率达到 100% 只表示已经处理过，全部完成还须通过原文和用途校验。</p>
    </div>}
    </>
  );
}
