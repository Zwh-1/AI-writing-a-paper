type Check = { code: string; state: string; message: string; details?: Record<string, any> };
type Report = { state: string; checks?: Check[] };
const states: Record<string, string> = { passed: "自动检查通过", failed: "检查未通过", needs_review: "自动检查完成，仍有待核对项" };
export default function VisualQualityReport({ report, phase }: { report?: Report | null; phase: "before" | "after" }) {
  if (!report) return phase === "after" ? <p className="iv-warning">此版本尚无生成后检查记录。</p> : null;
  const label = phase === "before" ? "生成前提示词检查" : "生成后图表检查";
  return <details className={report.state === "passed" ? "iv-checks" : "iv-checks iv-warning"} open={report.state !== "passed"} aria-label={label}>
    <summary><strong>{label}</strong> · {states[report.state] ?? "尚未完成检查"}</summary>
    <ul>{(report.checks ?? []).map((item, index) => <li key={`${item.code}-${index}`}>
      {item.state === "pass" ? "通过" : item.state === "fail" ? "未通过" : "待核对"}：{item.message}
      {item.details?.review?.findings?.length > 0 && <ul>{(item.details?.review?.findings ?? []).map((text: string, i: number) => <li key={i}>{text}</li>)}</ul>}
    </li>)}</ul>
    {report.state === "failed" && <p role="alert">候选已保留。请修改后重新检查，通过前不能采用。</p>}
  </details>;
}
