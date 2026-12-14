import { lazyPanel } from "./ui/LazyPanel";

import { WorkspaceLoading } from "./ui/PageTitle";
import { useLoad } from "./core/useResource";
import { Button, Badge, Empty, Modal, Field } from "./ui/WorkbenchControls";
import { AppState, AppContext, useApp } from "./core/WorkbenchContext";
import { Row, date, kinds, formValues } from "./core/presentation";

import { listenWorkspace } from "./workspace/WorkspaceContext";

import { mcpContexts } from "./mcp/contexts";

import { Suspense } from "react";
import WorkspaceDialog from "./workspace/WorkspaceDialog";
import ProjectWorkspaceNavigation from "./workspace/ProjectWorkspaceNavigation";
import {
  projectWorkspaces,
  projectPageLabel,
  projectBreadcrumb,
  readWorkspacePage,
  rememberWorkspacePage,
  workspaceForPage,
} from "./workspace/projectNavigation";

import { PaperTaskDialog } from "./paper/PaperWriting";
import TaskAdmissionStatus from "./tasks/TaskAdmissionStatus";

import InvestigationPanel from "./InvestigationPanel";

import {
  RulesWorkspace,
  MaterialsWorkspace,
  AgentWriting,
  ResearchStudio,
  ProductWorkspace,
  MCPWorkspace,
} from "./ui/workspaces";

import "./studio/studio.css";

import {
  SOURCE_NAVIGATION,
  type SourceLocation,
} from "./workspace/sourceNavigation";

import { version as appVersion } from "../package.json";

import { useState, useEffect, useRef, useCallback } from "react";
import { createRoot } from "react-dom/client";

import {
  LayoutDashboard,
  Settings,
  Plus,
  ArrowRight,
  ChevronRight,
  X,
  LoaderCircle,
  Search,
  Upload,
  FileText,
  Sparkles,
  AlertTriangle,
  CheckCircle2,
  Activity,
  KeyRound,
  Square,
} from "lucide-react";
import "./styles.css";
import "./workspace/projectWorkspace.css";
import "./ui/workbench.css";
import "./ui/layoutRepairs.css";
import WorkbenchNavigation from "./workspace/WorkbenchNavigation";
import WorkbenchSearch from "./workspace/WorkbenchSearch";
import PageBoundary from "./ui/PageBoundary";
import ResourceState from "./ui/ResourceState";
import {
  readPageAddress,
  writePageAddress,
  validPage,
} from "./workspace/pageRegistry";
import {
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  X as CloseNavigation,
} from "lucide-react";

import { navigateAfterSave } from "./editor/saveCoordinator";

import { api, collection, send, setCsrf } from "./client";
import type { Collection } from "./api/types";

const taskVerified = (task: Row) =>
  Boolean(task.acknowledged_at) || task.status === "acknowledged";
function taskGroups(tasks: Row[], includeCompleted = false) {
  const groups: { task: Row; count: number; ids: string[] }[] = [];
  const index = new Map<string, number>();
  for (const task of tasks) {
    if (!includeCompleted && ["succeeded", "cancelled"].includes(task.status))
      continue;
    const grouped =
      ["failed", "budget_blocked", "incomplete"].includes(task.status) &&
      !task.acknowledged_at;
    const key = grouped
      ? `${task.kind}:${task.status}:${task.error ?? task.phase ?? ""}`
      : task.id;
    const existing = index.get(key);
    if (existing === undefined) {
      index.set(key, groups.length);
      groups.push({ task, count: 1, ids: [task.id] });
    } else {
      groups[existing].count += 1;
      groups[existing].ids.push(task.id);
    }
  }
  // 已核实的条目降到列表末尾：仍可回看和重试，但不再占用待处理的位置。
  return [
    ...groups.filter((g) => !g.task.acknowledged_at),
    ...groups.filter((g) => g.task.acknowledged_at),
  ];
}

function App() {
  const [ready, setReady] = useState(false),
    [authError, setAuthError] = useState(""),
    [page, setPageRaw] = useState(() => readPageAddress().page),
    [pid, setPidRaw] = useState(
      () =>
        readPageAddress().pid || localStorage.getItem("paper_project") || "",
    ),
    [tick, setTick] = useState(0),
    [toast, setToast] = useState(""),
    [toastError, setToastError] = useState(false),
    [newProject, setNewProject] = useState(false),
    [showTasks, setShowTasks] = useState(false),
    [taskHistory, setTaskHistory] = useState<Row[]>([]),
    [taskPageCount, setTaskPageCount] = useState(1),
    [taskTotal, setTaskTotal] = useState(0),
    [taskHasMore, setTaskHasMore] = useState(false),
    [taskLoading, setTaskLoading] = useState(false),
    [showMcp, setShowMcp] = useState(false),
    [taskDetail, setTaskDetail] = useState<Row | null>(null),
    [allTasks, setAllTasks] = useState<Row[]>([]);
  const [searchOpen, setSearchOpen] = useState(false);
  const [mobileNavigation, setMobileNavigation] = useState(false);
  const [compactNavigation, setCompactNavigation] = useState(
    () => localStorage.getItem("paper-navigation-compact") === "true",
  );
  const routeState = useRef({ page, pid });
  routeState.current = { page, pid };
  const setPage = useCallback(
    (next: string) =>
      navigateAfterSave(() => {
        const destination = validPage(next);
        writePageAddress(destination, routeState.current.pid);
        setPageRaw(destination);
        setMobileNavigation(false);
      }),
    [],
  );
  const setPid = useCallback(
    (next: string) =>
      navigateAfterSave(() => {
        const destination = routeState.current.page;
        setPidRaw(next);
        setPageRaw(destination);
        writePageAddress(destination, next);
      }),
    [],
  );
  useEffect(() => {
    localStorage.setItem("paper-navigation-compact", String(compactNavigation));
  }, [compactNavigation]);
  useEffect(() => {
    const initial = readPageAddress();
    if (initial.sectionId)
      localStorage.setItem("paper_section", initial.sectionId);
    const pop = () => {
      const next = readPageAddress();
      navigateAfterSave(() => {
        if (next.sectionId)
          localStorage.setItem("paper_section", next.sectionId);
        setPidRaw(next.pid || routeState.current.pid);
        setPageRaw(next.page);
        setMobileNavigation(false);
      });
    };
    const key = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSearchOpen((value) => !value);
      }
      if (event.key === "Escape") setMobileNavigation(false);
    };
    window.addEventListener("popstate", pop);
    window.addEventListener("keydown", key);
    return () => {
      window.removeEventListener("popstate", pop);
      window.removeEventListener("keydown", key);
    };
  }, []);
  useEffect(() => {
    if (ready) writePageAddress(page, pid, true);
  }, [ready]);
  useEffect(() => {
    const blocked = (event: Event) => {
      setToast((event as CustomEvent).detail.message);
      setToastError(true);
      writePageAddress(routeState.current.page, routeState.current.pid, true);
    };
    window.addEventListener("paper-navigation-blocked", blocked);
    return () =>
      window.removeEventListener("paper-navigation-blocked", blocked);
  }, []);
  const lastTaskSig = useRef("");
  const navigationProject = useRef(pid);
  useEffect(() => {
    setTaskPageCount(1);
    setTaskHistory([]);
    setTaskHasMore(false);
  }, [pid, showTasks]);
  useEffect(
    () =>
      listenWorkspace((projectId, location) => {
        if (projectId !== pid) return;
        if (location.sectionId)
          localStorage.setItem("paper_section", location.sectionId);
        setPage(location.page === "investigation" ? "outline" : location.page);
      }),
    [pid],
  );
  useEffect(() => {
    const navigate = (event: Event) => {
      const detail = (
        event as CustomEvent<{ pid: string; location: SourceLocation }>
      ).detail;
      if (
        detail?.pid === pid &&
        ["materials", "rules", "references"].includes(detail.location?.page)
      )
        setPage(detail.location.page);
    };
    window.addEventListener(SOURCE_NAVIGATION, navigate);
    return () => window.removeEventListener(SOURCE_NAVIGATION, navigate);
  }, [pid]);
  useEffect(() => {
    rememberWorkspacePage(pid, page);
  }, [pid, page]);
  const { data: projects, set: setProjects } = useLoad(
    ready ? "/projects" : null,
    tick,
  );
  const {
    data: project,
    error: projectError,
    loading: projectLoading,
    reload: reloadProject,
  } = useLoad(ready && pid ? "/projects/" + pid : null, tick);
  const notify = (msg: string, error = false) => {
    setToast(msg);
    setToastError(error);
    setTimeout(() => setToast(""), 6000);
  };
  const act = async (fn: () => Promise<any>, success = "已完成") => {
    try {
      const d = await fn();
      if (success) notify(success);
      setTick((t) => t + 1);
      return d;
    } catch (e) {
      notify((e as Error).message, true);
      return null;
    }
  };
  const refresh = () => setTick((t) => t + 1);
  const liveProjectVersion = useRef({ pid: "", version: "" });
  useEffect(() => {
    if (!ready || !pid) return;
    let active = true,
      polling = false,
      timer: ReturnType<typeof setTimeout>;
    const schedule = (delay: number) => {
      clearTimeout(timer);
      timer = setTimeout(() => void poll(), delay);
    };
    const poll = async () => {
      if (polling || !active) return;
      polling = true;
      try {
        const value = await api(`/projects/${pid}/writing-live?stamp=true`);
        if (!active) return;
        const previous = liveProjectVersion.current;
        if (
          previous.pid === pid &&
          previous.version &&
          previous.version !== value.version
        )
          setTick((t) => t + 1);
        liveProjectVersion.current = { pid, version: value.version };
      } catch {
      } finally {
        polling = false;
        if (active) schedule(15000);
      }
    };
    const onFocus = () => schedule(2000);
    schedule(5000);
    window.addEventListener("focus", onFocus);
    return () => {
      active = false;
      clearTimeout(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [ready, pid]);
  useEffect(() => {
    const token = new URLSearchParams(location.hash.slice(1)).get("token");
    send("/session", { token })
      .then((d) => {
        setCsrf(d.csrf);
        history.replaceState(null, "", location.pathname + location.search);
        setReady(true);
      })
      .catch((e) => setAuthError(e.message));
  }, []);
  useEffect(() => {
    if (projects?.length && !projects.some((p: Row) => p.id === pid))
      setPid(projects[0].id);
  }, [projects, pid]);
  useEffect(() => {
    localStorage.setItem("paper_project", pid);
  }, [pid]);
  useEffect(() => {
    if (!ready) return;
    let alive = true;
    let polling = false;
    const controller = new AbortController();
    const poll = () => {
      if (polling || !alive) return;
      polling = true;
      setTaskLoading(true);
      (async () => {
        const path =
          "/tasks?summary=true&limit=100" +
          (showTasks ? "" : "&active_only=true") +
          (pid ? "&project_id=" + pid : "");
        const items: Row[] = [];
        let cursor: string | null = null;
        let total = 0;
        for (let index = 0; index < (showTasks ? taskPageCount : 1); index++) {
          const value: Collection<Row> = await collection<Row>(
            path + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
            { signal: controller.signal },
          );
          items.push(...value.items);
          cursor = value.next_cursor;
          total = value.total;
          if (!cursor) break;
        }
        if (alive && showTasks) {
          setTaskTotal(total);
          setTaskHasMore(!!cursor);
        }
        return items;
      })()
        .then((d) => {
          if (!alive) return;
          if (showTasks) setTaskHistory(d);
          const visible = d.filter(
            (t: Row) => !["succeeded", "cancelled"].includes(t.status),
          );
          setAllTasks(visible);
          const sig = visible.map((t: Row) => t.id + t.status).join();
          if (lastTaskSig.current !== sig) refresh();
          lastTaskSig.current = sig;
        })
        .catch(() => {})
        .finally(() => {
          polling = false;
          if (alive) setTaskLoading(false);
        });
    };
    poll();
    const id = setInterval(poll, 2500);
    return () => {
      alive = false;
      clearInterval(id);
      controller.abort();
    };
  }, [ready, pid, showTasks, taskPageCount]);
  const closeTaskDetail = () => {
    setTaskDetail(null);
    const url = new URL(window.location.href);
    url.searchParams.delete("task");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  };
  useEffect(() => {
    if (!ready) return;
    const id = new URLSearchParams(window.location.search).get("task");
    if (!id) return;
    let active = true;
    api("/tasks/" + encodeURIComponent(id))
      .then((detail) => {
        if (active && (!pid || !detail.project_id || detail.project_id === pid))
          setTaskDetail(detail);
      })
      .catch((error) => {
        if (active) notify(error.message, true);
      });
    return () => {
      active = false;
    };
  }, [ready, pid]);
  const taskOpen = async (t: Row) => {
    try {
      const detail = await api("/tasks/" + t.id);
      setTaskDetail(detail);
      const url = new URL(window.location.href);
      url.searchParams.set("task", t.id);
      window.history.replaceState(
        null,
        "",
        url.pathname + url.search + url.hash,
      );
    } catch (e) {
      notify((e as Error).message, true);
    }
  };
  if (!ready)
    return (
      <div className="welcome-screen">
        <div className="brand-mark">砚</div>
        <h1>砚台 · 论文工作台</h1>
        {authError ? (
          <>
            <p>{authError}</p>
            <p className="muted">
              请运行项目中的「启动论文工作台.ps1」，通过它打开本机页面。
            </p>
            <Button onClick={() => location.reload()}>重新连接本机服务</Button>
          </>
        ) : (
          <>
            <LoaderCircle className="spin" />
            <p>正在连接本机项目库…</p>
          </>
        )}
      </div>
    );
  const archiveProject = async () => {
    if (!pid) return;
    if (
      !confirm(
        "归档会从当前列表隐藏项目，资料与版本保留；可在设置页恢复。确认归档？",
      )
    )
      return;
    const d = await act(
      () => send("/projects/" + pid, { archived: 1 }, "PATCH"),
      "项目已归档，可在设置页恢复",
    );
    if (d) {
      setProjects((items: Row[] | null) =>
        (items ?? []).filter((p: Row) => p.id !== pid),
      );
      setPid("");
      setPage("overview");
    }
  };
  const ctx: AppState = {
    pid,
    project: project ?? {},
    tick,
    refresh,
    act,
    notify,
    setPage,
    taskOpen,
    archiveProject,
  };
  const groupedTasks = taskGroups(
    showTasks
      ? taskHistory.filter((t) => !pid || t.project_id === pid)
      : allTasks,
    showTasks,
  );
  return (
    <AppContext.Provider value={ctx}>
      <div
        className={`app-shell workbench ${compactNavigation ? "navigation-compact" : ""} ${mobileNavigation ? "navigation-open" : ""}`}
        data-page={page}
      >
        <a className="skip-link" href="#workbench-main">
          跳到页面内容
        </a>
        {mobileNavigation && (
          <button
            className="navigation-backdrop"
            aria-label="关闭页面导航"
            onClick={() => setMobileNavigation(false)}
          />
        )}
        <aside className="sidebar" aria-label="工作台导航">
          <div className="brand">
            <div className="brand-mark">砚</div>
            <div>
              <strong>砚台</strong>
              <small>研究 · 写作 · 交付</small>
            </div>
            <button
              type="button"
              className="navigation-mobile-close"
              aria-label="关闭页面导航"
              onClick={() => setMobileNavigation(false)}
            >
              <CloseNavigation size={18} />
            </button>
          </div>
          <div className="project-switch">
            <span>当前论文</span>
            <select
              aria-label="切换论文项目"
              value={pid}
              onChange={(e) => setPid(e.target.value)}
            >
              <option value="">选择项目</option>
              {projects?.map((p: Row) => (
                <option key={p.id} value={p.id}>
                  {p.title}
                </option>
              ))}
            </select>
            <button onClick={() => setNewProject(true)}>
              <Plus size={14} />
              新建论文项目
            </button>
          </div>
          <WorkbenchNavigation page={page} onNavigate={setPage} />
          <div className="sidebar-bottom">
            <div className="storage-note">
              <span className="status-dot" />
              <div>
                资料保存在本机<small>模型调用按设置发送资料</small>
              </div>
            </div>
            <button
              className={page === "models" ? "active" : ""}
              aria-label="模型与接口"
              aria-current={page === "models" ? "page" : undefined}
              onClick={() => setPage("models")}
            >
              <KeyRound size={18} />
              <span>模型与接口</span>
            </button>
            <button
              className={page === "settings" ? "active" : ""}
              aria-label="设置"
              aria-current={page === "settings" ? "page" : undefined}
              onClick={() => setPage("settings")}
            >
              <Settings size={18} />
              <span>设置</span>
            </button>
          </div>
        </aside>
        <div className="main-shell">
          <header className="topbar">
            <div className="breadcrumb">
              <button
                type="button"
                className="navigation-menu"
                aria-label="展开页面导航"
                aria-expanded={mobileNavigation}
                onClick={() => setMobileNavigation(true)}
              >
                <Menu size={20} />
              </button>
              <button
                type="button"
                className="navigation-collapse"
                aria-label={compactNavigation ? "展开侧栏" : "收起侧栏"}
                aria-pressed={compactNavigation}
                onClick={() => setCompactNavigation((value) => !value)}
              >
                {compactNavigation ? (
                  <PanelLeftOpen size={18} />
                ) : (
                  <PanelLeftClose size={18} />
                )}
              </button>
              <span className="breadcrumb-project" title={project?.title}>
                {project?.title || "我的研究空间"}
              </span>
              <ChevronRight size={14} />
              <span>{projectBreadcrumb(page)}</span>
            </div>
            <div className="topbar-right">
              <button
                type="button"
                className="task-trigger workbench-search-trigger"
                onClick={() => setSearchOpen(true)}
                aria-label="搜索页面与项目内容"
              >
                <Search size={17} />
                <span>搜索</span>
                <kbd>Ctrl K</kbd>
              </button>
              {pid && (
                <button
                  className="task-trigger"
                  onClick={() => setShowMcp(true)}
                  aria-label="本页的外部工具与资料"
                >
                  <Sparkles size={16} />
                  外部工具
                </button>
              )}
              <BudgetEntry />
              <button
                className="task-trigger"
                onClick={() => setShowTasks(true)}
              >
                <Activity size={16} />
                任务中心
                {allTasks.some((t) =>
                  ["running", "queued"].includes(t.status),
                ) && <i />}
              </button>
              <span className="avatar">研</span>
            </div>
          </header>
          <main
            id="workbench-main"
            tabIndex={-1}
            className={`page-shell ${page === "editor" ? "editor-main" : page === "outline" ? "outline-main" : page === "references" ? "references-main" : ""}`}
            data-page={page}
          >
            <PageBoundary
              page={pid + ":" + page}
              onHome={() => setPage("overview")}
            >
              {page === "models" ? (
                <ModelSettingsPage />
              ) : page === "settings" ? (
                <SettingsPage />
              ) : pid &&
                (!project || project.id !== pid) &&
                (projectLoading || projectError) ? (
                <ResourceState
                  loading={projectLoading}
                  error={projectError}
                  onRetry={reloadProject}
                  label="正在读取项目…"
                />
              ) : !project || project.id !== pid ? (
                <Empty
                  title="从一个论文项目开始"
                  detail="建立研究范围，导入规则与参考资料，再逐节完成写作。"
                >
                  <Button variant="primary" onClick={() => setNewProject(true)}>
                    <Plus size={16} />
                    新建论文项目
                  </Button>
                </Empty>
              ) : (
                <>
                  {["outline", "editor", "studio"].includes(page) && (
                    <InvestigationPanel
                      key={"investigation:" + pid}
                      pid={pid}
                      act={act}
                      onChanged={refresh}
                      onTaskOpen={taskOpen}
                    />
                  )}
                  {page === "overview" && <Overview />}
                  {page === "materials" && <Materials />}
                  {page === "rules" && <Rules />}
                  {page === "outline" && <Outline />}
                  {page === "editor" && <Writing key={"editor:" + pid} />}
                  {page === "agent-writing" && (
                    <Suspense
                      fallback={
                        <WorkspaceLoading
                          page="agent-writing"
                          message="正在打开有据写作…"
                        />
                      }
                    >
                      <AgentWriting
                        pid={pid}
                        tick={tick}
                        navigation={
                          <ProjectWorkspaceNavigation
                            page={page}
                            onNavigate={setPage}
                          />
                        }
                        onOpenEditor={(sectionId) => {
                          localStorage.setItem("paper_section", sectionId);
                          setPage("editor");
                        }}
                        onOpenResearch={() => setPage("research")}
                        onOpenProject={() => setPage("overview")}
                        onOpenSettings={() => setPage("models")}
                        onOpenRules={() => setPage("rules")}
                      />
                    </Suspense>
                  )}
                  {page === "research" && <Research />}
                  {page === "studio" && (
                    <Suspense
                      fallback={
                        <WorkspaceLoading
                          page="studio"
                          message="正在打开研究助手…"
                        />
                      }
                    >
                      <ResearchStudio
                        key={"studio:" + pid}
                        pid={pid}
                        navigation={
                          <ProjectWorkspaceNavigation
                            page={page}
                            onNavigate={setPage}
                          />
                        }
                        onOpenSection={(sectionId) => {
                          localStorage.setItem("paper_section", sectionId);
                          setPage("editor");
                        }}
                      />
                    </Suspense>
                  )}
                  {page === "products" && (
                    <Suspense
                      fallback={
                        <WorkspaceLoading
                          page="products"
                          message="正在读取项目产物…"
                        />
                      }
                    >
                      <ProductWorkspace
                        key={"products:" + pid}
                        pid={pid}
                        navigation={
                          <ProjectWorkspaceNavigation
                            page={page}
                            onNavigate={setPage}
                          />
                        }
                      />
                    </Suspense>
                  )}
                  {page === "references" && <References />}
                  {page === "review" && <Review />}
                  {page === "exports" && <Exports />}
                  {page === "advanced" && (
                    <AdvancedPage
                      key={"advanced:" + pid}
                      pid={pid}
                      tick={tick}
                      navigation={
                        <ProjectWorkspaceNavigation
                          page={page}
                          onNavigate={setPage}
                        />
                      }
                      onProjectImported={(id) => {
                        setPid(id);
                        refresh();
                      }}
                    />
                  )}
                </>
              )}
            </PageBoundary>
          </main>
          <footer className="app-footer">
            <span>
              <span className="status-dot" />
              本机服务：已连接
            </span>
            <span>内容有依据 · 修改可回退 · 规则可核对</span>
            <span>砚台 v{appVersion}</span>
          </footer>
        </div>
      </div>
      {searchOpen && <WorkbenchSearch onClose={() => setSearchOpen(false)} />}
      {toast && (
        <div role="status" className={`toast ${toastError ? "error" : ""}`}>
          {toastError ? (
            <AlertTriangle size={18} />
          ) : (
            <CheckCircle2 size={18} />
          )}
          <span>{toast}</span>
          <button onClick={() => setToast("")}>
            <X size={16} />
          </button>
        </div>
      )}
      {newProject && (
        <Modal title="建立新的论文项目" onClose={() => setNewProject(false)}>
          <form
            onSubmit={async (e) => {
              const f = formValues(e);
              const d = await act(
                () =>
                  send("/projects", {
                    ...f,
                    target_words: Number(f.target_words),
                    budget: Number(f.budget),
                  }),
                "论文项目已建立",
              );
              if (d) {
                setProjects((existing: Row[] | null) => [
                  d,
                  ...(existing ?? []).filter((p: Row) => p.id !== d.id),
                ]);
                setPid(d.id);
                setPage("overview");
                setNewProject(false);
              }
            }}
          >
            <Field label="论文题目或项目名称">
              <input
                autoFocus
                name="title"
                required
                placeholder="例如：社区服务管理系统的设计与实现"
              />
            </Field>
            <Field label="论文类型">
              <select name="paper_type">
                {Object.entries(kinds).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </Field>
            <div className="form-grid">
              <Field label="目标篇幅">
                <input
                  name="target_words"
                  type="number"
                  min="500"
                  defaultValue="15000"
                />
              </Field>
              <Field label="API 项目预算（服务计价币种）">
                <input
                  name="budget"
                  type="number"
                  min="0"
                  step="0.01"
                  defaultValue="20"
                />
              </Field>
            </div>
            <Button type="submit" variant="primary">
              建立项目
              <ArrowRight size={16} />
            </Button>
          </form>
        </Modal>
      )}
      {showMcp && pid && (
        <WorkspaceDialog
          title={`${projectPageLabel(page) || (page === "overview" ? "项目概览" : page === "models" ? "模型与接口" : "设置")} · 外部工具与资料`}
          wide
          onClose={() => setShowMcp(false)}
        >
          <Suspense fallback={<p>正在加载工具与业务合同…</p>}>
            <MCPWorkspace
              key={pid + ":" + page}
              pid={pid}
              businessIds={mcpContexts[page]}
            />
          </Suspense>
        </WorkspaceDialog>
      )}
      {showTasks && (
        <Modal title="任务中心" wide onClose={() => setShowTasks(false)}>
          <TaskAdmissionStatus />
          <p className="muted">
            已显示 {taskHistory.length} / {taskTotal} 项任务
          </p>
          {groupedTasks.length ? (
            groupedTasks.map(({ task: t, count, ids }) => (
              <div className="task-row" key={t.id} data-task-id={t.id}>
                <div className="task-icon">
                  {t.status === "running" ? (
                    <LoaderCircle className="spin" size={18} />
                  ) : (
                    <FileText size={18} />
                  )}
                </div>
                <div className="grow">
                  <strong>
                    {(
                      {
                        advanced_index: "建立语义索引",
                        advanced_benchmark: "独立检索评测",
                        advanced_statistics: "统计分析",
                        advanced_office: "原版式渲染",
                        advanced_screenshot: "实际系统截图",
                        advanced_execute: "隔离执行研究代码",
                        advanced_tables: "续表候选整理",
                        advanced_objects: "复杂对象提取",
                        advanced_model_download: "安装本地模型",
                        advanced_http_test: "实际HTTP检查",
                        advanced_sandbox_install: "准备代码执行镜像",
                        parse: "解析资料",
                        extract_rules: "整理规则",
                        write: "论文写作",
                        write_paper: "整篇论文写作",
                        paper_visual: "论文图表候选",
                        paper_image: "GPT 图片生成与修改",
                        review: "论文检查",
                        export: "导出论文",
                        backup: "创建备份",
                        ocr: "API图片识别",
                        ocr_local: "本地页面OCR",
                        ocr_local_batch: "本地批量OCR",
                        rules_ai: "AI结构化规则整理",
                        material_summary: "资料总结",
                        material_summary_batch: "批量资料总结",
                        materials_rules_autopilot: "资料与规则 AI 托管",
                        autopilot_exception_repair: "修复资料与规则例外",
                        outline_ai: "规划提纲",
                        project_brief: "生成研究简报",
                        work_assistant_classify: "资料用途分类",
                        knowledge_index: "更新文献知识库",
                        evidence_knowledge_build: "构建结构化证据知识库",
                        provider_probe: "验证模型生成",
                        provider_image_probe: "验证模型图片识别",
                      } as Row
                    )[t.kind] ?? t.kind}
                  </strong>
                  <small>
                    {t.phase || "等待执行"} · {date(t.created_at)}
                  </small>
                  {count > 1 && (
                    <small className="task-group-note">
                      相同问题任务 {count} 个，已合并显示
                    </small>
                  )}
                  {t.acknowledged_at && (
                    <small className="task-group-note">
                      已于 {date(t.acknowledged_at)} 人工核实
                      {t.acknowledged_note ? "：" + t.acknowledged_note : ""}
                      ，通知已关闭，任务记录仍保留
                    </small>
                  )}
                  {t.error && <p className="error-text">{t.error}</p>}
                </div>
                <Badge value={taskVerified(t) ? "acknowledged" : t.status} />
                <Button onClick={() => taskOpen(t)}>查看</Button>
                {["queued", "running"].includes(t.status) && (
                  <Button
                    onClick={() =>
                      act(
                        () => send("/tasks/" + t.id + "/cancel"),
                        "已请求取消",
                      )
                    }
                  >
                    <Square size={13} />
                  </Button>
                )}
                {!taskVerified(t) &&
                  [
                    "failed",
                    "incomplete",
                    "budget_blocked",
                    "cancelled",
                    "outcome_unknown",
                  ].includes(t.status) && (
                    <Button
                      onClick={() => {
                        if (
                          !confirm(
                            t.status === "outcome_unknown"
                              ? "请确认已核对服务方账单或远端任务状态；标记后不再把它显示为待处理警告。"
                              : `标记后${count > 1 ? `这 ${count} 条同因任务` : "这一条"}不再作为待处理问题提醒，任务结果、费用记录和失败原因都会保留，之后仍可重试。确认已核对失败原因？`,
                          )
                        )
                          return;
                        act(
                          async () => {
                            for (const id of ids)
                              await send("/tasks/" + id + "/acknowledge", {});
                            return true;
                          },
                          count > 1 ? `已核实 ${count} 条任务` : "已标记为核实",
                        );
                      }}
                    >
                      已核实
                    </Button>
                  )}
                {["failed", "cancelled", "outcome_unknown"].includes(
                  t.status,
                ) && (
                  <Button
                    onClick={() => {
                      if (
                        (!["outcome_unknown", "incomplete"].includes(
                          t.status,
                        ) &&
                          ![
                            "write",
                            "write_paper",
                            "ocr",
                            "outline_ai",
                            "semantic_review",
                            "support_check",
                            "provider_probe",
                          ].includes(t.kind)) ||
                        confirm(
                          t.kind === "write_paper"
                            ? "整篇任务会重新生成未通过章节契约校验的章节。旧请求可能已计费，请先核实账单；确认继续？"
                            : "远端可能已执行，重试可能重复计费。确认已核实并继续？",
                        )
                      )
                        act(
                          () =>
                            send("/tasks/" + t.id + "/retry", {
                              acknowledge_possible_duplicate_charge: true,
                            }),
                          "已重新排队",
                        );
                    }}
                  >
                    重试
                  </Button>
                )}
                {[
                  "failed",
                  "cancelled",
                  "outcome_unknown",
                  "incomplete",
                ].includes(t.status) &&
                  [
                    "write",
                    "rules_ai",
                    "outline_ai",
                    "semantic_review",
                    "support_check",
                    "ocr",
                    "material_summary",
                    "material_summary_batch",
                    "provider_probe",
                    "provider_image_probe",
                  ].includes(t.kind) && (
                    <Button
                      onClick={() => {
                        if (
                          !confirm(
                            "确认改用 GPT 重试？如果此前远端已经执行，可能产生重复费用；请先核实账单。",
                          )
                        )
                          return;
                        act(
                          () =>
                            send("/tasks/" + t.id + "/retry", {
                              provider_profile: "gpt",
                              acknowledge_possible_duplicate_charge: true,
                              ...(t.kind === "rules_ai"
                                ? { retry_unknown: true, retry_invalid: true }
                                : {}),
                            }),
                          "已使用 GPT 重新排队，并续接未完成范围",
                        );
                      }}
                    >
                      用 GPT 重试
                    </Button>
                  )}
              </div>
            ))
          ) : (
            <Empty title="还没有后台任务" />
          )}
          {taskHasMore && (
            <Button
              disabled={taskLoading}
              onClick={() => setTaskPageCount((value) => value + 1)}
            >
              {taskLoading ? "正在读取…" : "加载更多任务"}
            </Button>
          )}
        </Modal>
      )}
      {taskDetail &&
        (taskDetail.kind === "write_paper" ? (
          <PaperTaskDialog
            pid={pid}
            task={taskDetail}
            act={act}
            onChanged={refresh}
            onClose={closeTaskDetail}
          />
        ) : (
          <TaskDetail task={taskDetail} onClose={closeTaskDetail} />
        ))}
    </AppContext.Provider>
  );
}

function Materials() {
  const { pid, tick, act, notify, refresh, setPage } = useApp();
  return (
    <Suspense
      fallback={
        <WorkspaceLoading page="materials" message="正在打开资料中心…" />
      }
    >
      <MaterialsWorkspace
        key={pid}
        pid={pid}
        tick={tick}
        act={act}
        notify={notify}
        refresh={refresh}
        onRules={() => setPage("rules")}
        renderSource={(file, onClose) => (
          <SourceViewer file={file} onClose={onClose} />
        )}
      />
    </Suspense>
  );
}

function Rules() {
  const { pid, tick, act, setPage, refresh } = useApp();
  return (
    <Suspense
      fallback={<WorkspaceLoading page="rules" message="正在打开论文规则…" />}
    >
      <RulesWorkspace
        pid={pid}
        tick={tick}
        act={act}
        refresh={refresh}
        onMaterials={() => setPage("materials")}
        onTasks={() =>
          document.querySelector<HTMLButtonElement>(".task-trigger")?.click()
        }
        renderSource={(file, onClose) => (
          <SourceViewer file={file} onClose={onClose} />
        )}
      />
    </Suspense>
  );
}

const References = lazyPanel(() => import("./references/ReferencesPage"));
const Exports = lazyPanel(() => import("./exports/ExportsWorkspace"));
const Review = lazyPanel(() => import("./review/ReviewWorkspace"));
const Outline = lazyPanel(() => import("./outline/OutlinePage"));
const Writing = lazyPanel(() => import("./editor/WritingWorkspace"));
const Overview = lazyPanel(() => import("./project/Overview"));
const SettingsPage = lazyPanel(() => import("./settings/SettingsPages"));
const ModelSettingsPage = lazyPanel<Record<string, never>>(() =>
  import("./settings/SettingsPages").then((module) => ({
    default: module.ModelSettingsPage,
  })),
);
const TaskDetail = lazyPanel(() => import("./tasks/TaskDetail"));
const Research = lazyPanel(() => import("./research/ResearchWorkspace"));
const SourceViewer = lazyPanel(() => import("./materials/SourceViewer"));
const BudgetEntry = lazyPanel(() => import("./billing/BudgetEntry"));
const AdvancedPage = lazyPanel(() => import("./Advanced"));

const applicationContainer = document.getElementById("root")! as HTMLElement & {
  paperRoot?: ReturnType<typeof createRoot>;
};
const applicationRoot =
  applicationContainer.paperRoot ??
  (applicationContainer.paperRoot = createRoot(applicationContainer));
applicationRoot.render(<App />);
