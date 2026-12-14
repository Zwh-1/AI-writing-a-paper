import { useState, useEffect } from "react";
import {
  ArrowRight,
  ClipboardCheck,
  PenLine,
  ShieldCheck,
  Check,
  FileText,
  MoreHorizontal,
} from "lucide-react";
import { PageTitle } from "../ui/PageTitle";
import SectionTabs from "../ui/SectionTabs";
import ResourceState from "../ui/ResourceState";
import { Button, Empty, Modal } from "../ui/WorkbenchControls";
import { useLoad } from "../core/useResource";
import { useApp } from "../core/WorkbenchContext";
import { Row, kinds } from "../core/presentation";
import {
  navigateWorkspace,
  useWorkspaceLocation,
} from "../workspace/WorkspaceContext";
import ResearchBriefEditor from "./ResearchBriefEditor";
import PaperFrontmatter from "./PaperFrontmatter";
import { ReadinessPanel } from "../Completion";
import { send } from "../client";
import WorkAssistant from "../work-assistant/WorkAssistant";
import { ContinueWorkCard } from "../work-assistant/ActivityView";
import "../work-assistant/workAssistant.css";
export default function Overview() {
  const { project, pid, tick, setPage, act, archiveProject, refresh } =
    useApp();
  const workspace = useWorkspaceLocation(pid, "overview");
  const [editing, setEditing] = useState(false);
  const [view, setView] = useState(workspace.location.view || "progress");
  useEffect(() => {
    if (workspace.location.view) setView(workspace.location.view);
  }, [workspace.location]);
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const sources = useLoad("/projects/" + pid + "/source-workspace", tick);
  const chapters: Row[] = sections.data || [];
  const stats = project.stats || {};
  const remembered = localStorage.getItem("paper_section");
  const current =
    chapters.find((s) => s.id === remembered) ||
    chapters.find((s) => s.current_revision_id) ||
    chapters[0];
  const steps: [string, string, boolean][] = [
    ["materials", "整理资料", stats.files > 0],
    ["rules", "确认写作规范", !!project.rule_package_id],
    ["outline", "规划章节", stats.sections > 0],
    ["editor", "完成章节草稿", project.word_count > 0],
    ["review", "审阅与交付", false],
  ];
  const continueWriting = () =>
    current
      ? navigateWorkspace(pid, { page: "editor", sectionId: current.id })
      : setPage("outline");
  return (
    <>
      <PageTitle
        title="项目概览"
        description="查看进度与待办，继续完成研究与写作。"
        actions={
          <>
            <details className="action-menu">
              <summary className="btn">
                <MoreHorizontal size={16} />
                项目操作
              </summary>
              <div className="action-menu-popover">
                <Button onClick={() => setEditing(true)}>编辑研究简报</Button>
                <Button onClick={archiveProject}>归档项目</Button>
              </div>
            </details>
            <Button variant="primary" onClick={continueWriting}>
              继续写作
              <ArrowRight size={16} />
            </Button>
          </>
        }
      />
      <SectionTabs
        id="overview"
        label="项目概览工作区"
        value={view}
        onChange={(next) => {
          setView(next);
          workspace.update({ view: next });
        }}
        tabs={[
          { id: "progress", label: "项目进度" },
          { id: "assistant", label: "工作助理" },
          { id: "brief", label: "研究简报" },
          { id: "files", label: "项目文件" },
        ]}
      />
      <section
        id="overview-panel-progress"
        role="tabpanel"
        aria-labelledby="overview-tab-progress"
        hidden={view !== "progress"}
      >
        <section className="overview-continue">
          <div>
            <span className="overview-kicker">
              {current ? "继续当前章节" : "当前研究项目"}
            </span>
            <h2>{current?.title || project.title}</h2>
            <p>
              {current
                ? "正文和依据保留在当前项目，可继续编辑并核对需要更新的内容。"
                : project.brief?.question ||
                  "先建立章节提纲，再逐步整理依据与正文。"}
            </p>
            <div className="overview-tags">
              <span>{kinds[project.paper_type] || "研究论文"}</span>
              <span>
                目标 {Number(project.target_words || 0).toLocaleString()} 字
              </span>
              <span>
                {project.rule_package_id ? "已有生效规范" : "规范待确认"}
              </span>
            </div>
          </div>
          <Button variant="primary" onClick={continueWriting}>
            {current ? "进入正文编辑" : "规划章节"}
            <ArrowRight size={16} />
          </Button>
        </section>
        <ContinueWorkCard />
        <div className="overview-metrics">
          {[
            [
              "在用资料",
              sources.data?.counts.active_files ?? "—",
              "当前在用原件",
            ],
            [
              "可纳入规范",
              sources.data?.counts.eligible_rules ?? "—",
              "候选范围；生效版本另行核对",
            ],
            [
              "已有正文",
              sections.data
                ? chapters.filter((s) => s.current_revision_id).length +
                  " / " +
                  chapters.length
                : "—",
              "已有草稿不等于已审阅",
            ],
            [
              "已写篇幅",
              Number(project.word_count || 0).toLocaleString(),
              "中文字符与英文单词合计",
            ],
          ].map(([title, value, hint]) => (
            <div key={title}>
              <span>{title}</span>
              <strong>{value}</strong>
              <small>{hint}</small>
            </div>
          ))}
        </div>
        <ResourceState
          error={sections.error || sources.error}
          onRetry={() => {
            sections.reload();
            sources.reload();
          }}
        />
        <div className="overview-columns">
          <div className="overview-stack">
            <section className="panel">
              <div className="section-heading">
                <h2>需要你处理</h2>
                <Button onClick={() => setPage("review")}>
                  查看检查结果
                  <ArrowRight size={14} />
                </Button>
              </div>
              {!project.rule_package_id && (
                <div className="overview-task">
                  <ShieldCheck size={18} />
                  <div>
                    <h3>确认适用的写作规范</h3>
                    <p>对照来源处理条款与冲突，再发布规范版本。</p>
                  </div>
                  <Button onClick={() => setPage("rules")}>前往规范</Button>
                </div>
              )}
              {chapters
                .filter((s) => s.stale)
                .slice(0, 4)
                .map((s) => (
                  <div className="overview-task" key={s.id}>
                    <ClipboardCheck size={18} />
                    <div>
                      <h3>{s.title}</h3>
                      <details>
                        <summary>查看需要复查的原因</summary>
                        <p>{s.stale_reason}</p>
                      </details>
                    </div>
                    <Button
                      onClick={() =>
                        navigateWorkspace(pid, {
                          page: "editor",
                          sectionId: s.id,
                        })
                      }
                    >
                      打开章节
                    </Button>
                  </div>
                ))}
              {project.findings?.slice(0, 3).map((f: Row, index: number) => (
                <div className="overview-task" key={f.id || index}>
                  <ClipboardCheck size={18} />
                  <div>
                    <p>{f.message}</p>
                  </div>
                  <Button onClick={() => setPage("review")}>核对</Button>
                </div>
              ))}
              {sections.loading && !sections.data && (
                <ResourceState loading label="正在读取章节待办…" />
              )}
              {sections.data &&
                project.rule_package_id &&
                !chapters.some((s) => s.stale) &&
                !project.findings?.length && (
                  <Empty
                    title="当前没有待复查提示"
                    detail="可继续写作或运行检查。此处状态不代表论文已完成人工验收。"
                  />
                )}
            </section>
            <ReadinessPanel pid={pid} tick={tick} act={act} />
          </div>
          <div className="overview-stack">
            <section className="panel">
              <div className="section-heading">
                <h2>论文进程</h2>
                <span>按实际记录</span>
              </div>
              <div className="steps">
                {steps.map(([id, label, done], i) => (
                  <button key={id} onClick={() => setPage(id)}>
                    <span className={"step-number " + (done ? "done" : "")}>
                      {done ? <Check size={15} /> : i + 1}
                    </span>
                    <div>
                      <strong>{label}</strong>
                      <small>{done ? "已有基础记录" : "待继续"}</small>
                    </div>
                    <ArrowRight size={14} />
                  </button>
                ))}
              </div>
            </section>
            <section className="panel">
              <div className="section-heading">
                <h2>项目文件</h2>
                <FileText size={18} />
              </div>
              <p className="muted">封面、声明和原件文件在项目中统一管理。</p>
              <div className="actions mt">
                <Button onClick={() => setView("files")}>查看项目文件</Button>
                <Button onClick={() => setPage("exports")}>排版与导出</Button>
              </div>
            </section>
          </div>
        </div>
      </section>
      {view === "assistant" && <section id="overview-panel-assistant" role="tabpanel" aria-labelledby="overview-tab-assistant"><WorkAssistant key={pid}/></section>}
      <section
        id="overview-panel-brief"
        role="tabpanel"
        aria-labelledby="overview-tab-brief"
        hidden={view !== "brief"}
        className="panel"
      >
        <div className="section-heading">
          <h2>{project.title}</h2>
          <Button onClick={() => setEditing(true)}>
            <PenLine size={15} />
            编辑研究简报
          </Button>
        </div>
        <p>
          {project.brief?.question || "尚未填写研究问题，可在研究简报中补充。"}
        </p>
        <dl className="format-list">
          <div>
            <dt>论文类型</dt>
            <dd>{kinds[project.paper_type] || project.paper_type}</dd>
          </div>
          <div>
            <dt>目标篇幅</dt>
            <dd>{Number(project.target_words || 0).toLocaleString()} 字</dd>
          </div>
          <div>
            <dt>研究事实</dt>
            <dd>{stats.facts ?? "—"} 项记录</dd>
          </div>
          <div>
            <dt>规则记录总数</dt>
            <dd>{stats.rules ?? "—"} 条；含历史与未纳入条目</dd>
          </div>
        </dl>
        <p className="scope-note">
          规范的纳入范围与生效快照在写作规范中分别查看。
        </p>
      </section>
      <section
        id="overview-panel-files"
        role="tabpanel"
        aria-labelledby="overview-tab-files"
        hidden={view !== "files"}
        className="overview-project-files"
      >
        {view === "files" && (
          <PaperFrontmatter
            key={pid}
            pid={pid}
            tick={tick}
            onChanged={refresh}
          />
        )}
        <section className="panel">
          <h2>项目资料与版式</h2>
          <p className="scope-note">
            原件保留在资料库，学校版式与导出包含选项在排版页管理。
          </p>
          <div className="actions">
            <Button onClick={() => setPage("materials")}>打开资料库</Button>
            <Button onClick={() => setPage("exports")}>配置排版与导出</Button>
          </div>
        </section>
      </section>
      {editing && (
        <Modal
          title="研究简报与项目信息"
          wide
          onClose={() => setEditing(false)}
        >
          <ResearchBriefEditor
            key={pid}
            project={project}
            onSave={async (data) => {
              const result = await act(
                () => send("/projects/" + pid, data, "PATCH"),
                "研究简报已保存，相关章节将提示复查",
              );
              if (result) setEditing(false);
              return !!result;
            }}
          />
        </Modal>
      )}
    </>
  );
}
