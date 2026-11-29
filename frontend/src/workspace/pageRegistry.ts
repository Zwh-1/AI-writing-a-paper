import { LayoutDashboard, Settings, KeyRound } from "lucide-react";
import { projectWorkspaces } from "./projectNavigation";
export const registeredPages = [
  {
    id: "overview",
    title: "项目概览",
    description: "项目进度、研究简报与项目文件",
    icon: LayoutDashboard,
    group: "项目",
  },
  ...projectWorkspaces.flatMap((group) =>
    group.pages.map((page) => ({ ...page, group: group.label })),
  ),
  {
    id: "models",
    title: "模型与接口",
    description: "写作、备选与图片服务",
    icon: KeyRound,
    group: "管理",
  },
  {
    id: "settings",
    title: "设置",
    description: "偏好、数据、费用与诊断",
    icon: Settings,
    group: "管理",
  },
];
export function validPage(value: string | null) {
  return registeredPages.some((page) => page.id === value)
    ? value!
    : "overview";
}
export function readPageAddress() {
  const query = new URLSearchParams(window.location.search);
  return {
    page: validPage(query.get("page")),
    pid: query.get("project") || "",
    sectionId: query.get("section") || "",
  };
}
export function writePageAddress(page: string, pid: string, replace = false) {
  const url = new URL(window.location.href);
  url.searchParams.set("page", validPage(page));
  if (pid) url.searchParams.set("project", pid);
  else url.searchParams.delete("project");
  if (page !== "editor") url.searchParams.delete("section");
  if (url.href === window.location.href) return;
  window.history[replace ? "replaceState" : "pushState"](
    null,
    "",
    url.pathname + url.search + url.hash,
  );
}
