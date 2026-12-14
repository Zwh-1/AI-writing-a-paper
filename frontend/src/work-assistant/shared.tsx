import { type ReactNode, useState } from "react";
import { api, send } from "../client";
import { useApp } from "../core/WorkbenchContext";
import { type Row } from "../core/presentation";
import ResourceState from "../ui/ResourceState";
import { navigateWorkspace } from "../workspace/WorkspaceContext";
import { navigateSources } from "../workspace/sourceNavigation";

export { api, send };
export type { Row };
export const endpoint = (pid: string, part: string) =>
  "/projects/" + pid + "/work-assistant/" + part;
export const roles: Record<string, string> = {
  rules: "学校规范",
  example: "写作示例",
  research: "研究文献",
  draft: "论文草稿",
  data: "数据与截图",
  supervisor: "导师意见",
};
export const materialKinds: Record<string, string> = {
  literature: "文献依据",
  material: "说明材料",
  execution: "实际运行记录",
  data: "原始数据",
  code: "代码依据",
  author: "作者说明",
  test_definition: "测试定义",
  deployment: "部署记录",
  screenshot: "系统截图",
  rules: "学校规范",
};
export const statusLabels: Record<string, string> = {
  queued: "等待执行",
  running: "正在执行",
  succeeded: "已生成结果",
  failed: "执行失败",
  incomplete: "尚未完成",
  budget_blocked: "等待预算处理",
  outcome_unknown: "远端结果待核对",
  open: "待处理",
  planned: "已安排修改",
  candidate_ready: "修改待确认",
  applied: "已采用，待复核",
  rechecked: "已确认解决",
  dismissed: "暂不处理",
  ready: "已满足",
  stale: "需重新核对",
  current: "当前有效",
  supported: "已有支持记录",
  unknown: "待核对",
};
export const when = (s?: string) =>
  s ? new Date(s).toLocaleString("zh-CN") : "—";
export function openLocation(pid: string, location?: Row) {
  if (!location) return;
  if (location.page === "materials")
    navigateSources(pid, "materials", {
      fileId: location.fileId,
      pageNumber: location.pageNumber,
      view: "library",
    });
  else navigateWorkspace(pid, location as any);
}
export function AssistantStatus({
  resource,
  children,
}: {
  resource: Row;
  children: ReactNode;
}) {
  if (resource.error)
    return <ResourceState error={resource.error} onRetry={resource.reload} />;
  if (!resource.data)
    return <ResourceState loading label="正在读取项目记录…" />;
  return <>{children}</>;
}
export function useAssistantAction() {
  const { act } = useApp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (work: () => Promise<any>, success = "已保存") => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      return await act(async () => {
        try {
          return await work();
        } catch (e) {
          setError(e instanceof Error ? e.message : "操作失败，请重试");
          throw e;
        }
      }, success);
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, run };
}
export function SectionSelect({
  sections,
  value,
  onChange,
  optional = true,
}: {
  sections: Row[];
  value: string;
  onChange: (s: string) => void;
  optional?: boolean;
}) {
  return (
    <select
      aria-label="关联章节"
      value={value}
      onChange={(e) => onChange(e.target.value)}
    >
      {optional && <option value="">整个项目 / 暂不关联</option>}
      {sections.map((s) => (
        <option key={s.id} value={s.id}>
          {s.title}
        </option>
      ))}
    </select>
  );
}
