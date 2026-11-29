import { type FormEvent } from "react";

export type Row = Record<string, any>;

export const parse = (x: any, f: any = {}) => {
  try {
    return typeof x === "string" ? JSON.parse(x) : (x ?? f);
  } catch {
    return f;
  }
};

export const date = (x: string) =>
  x
    ? new Date(x).toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "—";

export const kinds: Row = {
  software_system: "系统设计与实现",
  experimental: "实验研究",
  survey: "调研研究",
  review: "文献综述",
};

export const roles: Row = {
  rules: "写作规范",
  example: "写作示例",
  research: "研究文献",
  data: "研究数据",
  draft: "已有草稿",
  supervisor: "导师意见",
};

export function sourceLocation(source: Row) {
  const ext =
    source.extension ?? source.name?.match(/\.[^.]+$/)?.[0]?.toLowerCase();
  return ext === ".docx"
    ? "段落与表格（非固定页码）"
    : [".txt", ".md", ".csv", ".xlsx"].includes(ext)
      ? "文本片段/工作表 " + source.page_number
      : "第 " + source.page_number + " 页";
}

export const stateLabel: Row = {
  stale: "待复查",
  draft: "草稿",
  open: "未处理",
  resolved: "已标记处理",
  accepted_risk: "已知悉保留",
  excluded: "不适用",
  candidate_ready: "候选就绪",
  applied: "已修改，待复查",
  rechecked: "已复查",
  queued: "排队中",
  budget_blocked: "预算待核对",
  running: "执行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
  outcome_unknown: "远端状态未知",
  incomplete: "未完成待恢复",
  acknowledged: "已核实",
  ready: "文字已提取",
  parsing: "解析中",
  unreviewed: "待核对",
  reviewed: "已核对",
  not_applicable: "已排除",
  confirmed: "已确认",
  candidate: "待确认",
  rejected: "已排除",
  mandatory: "强制要求",
  recommended: "建议",
  pending: "待判断",
  counterexample: "反例",
  example: "正例",
  planned: "计划中",
  implemented: "已有实现",
  measured: "已有测量",
  unverified: "待核实",
  human_confirmed: "人工确认",
  pass: "通过",
  fail: "未通过",
  unknown: "待判断",
};

export function formValues(e: FormEvent<HTMLFormElement>) {
  e.preventDefault();
  return Object.fromEntries(new FormData(e.currentTarget).entries()) as Record<
    string,
    string
  >;
}

export const money = (value: unknown) => Number(value ?? 0).toFixed(2);
