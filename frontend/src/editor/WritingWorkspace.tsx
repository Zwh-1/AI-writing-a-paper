import {CitationReviewPanel} from "../citations/CitationPlanning";
import {ContextPreview} from '../writing/WritingContext';
import {RecentWriting} from '../writing/WritingPreview';
import {submitWriting} from '../writing/submission';
import { listenWorkspace } from "../workspace/WorkspaceContext";
import SourceViewer from "../materials/SourceViewer";
import RichEditor from "./ThesisEditor";
import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { Button, Badge, Empty, Modal } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse, date, sourceLocation } from "../core/presentation";
import WritingSources from "../WritingSources";
import { PaperWritingButton } from "../paper/PaperWriting";
import {
  ensureInvestigation,
  investigationRequest,
  useInvestigation,
} from "../investigationContext";
import { useState, useEffect, useRef, useCallback } from "react";
import ResourceState from "../ui/ResourceState";
import { PanelLeft, PanelRight, Focus, Sparkles } from "lucide-react";
import {
  BookOpen,
  ListTree,
  ArrowUpRight,
  ArrowRight,
  LoaderCircle,
  History,
  ArchiveRestore,
} from "lucide-react";
import { navigateAfterSave } from "./saveCoordinator";
import { api, send } from "../client";

export default function Writing() {
  const { pid, tick, act, notify, setPage, refresh } = useApp();
  const investigation = useInvestigation(pid);
  const previousTopic = useRef("");
  const {
    data: sections,
    loading: sectionsLoading,
    error: sectionsError,
    reload: reloadSections,
  } = useLoad("/projects/" + pid + "/sections", tick);
  const [contextRequest,setContextRequest]=useState<Row|null>(null);
  const [sid, setSidRaw] = useState(
    new URLSearchParams(window.location.search).get("section") ||
      localStorage.getItem("paper_section") ||
      "",
  );
  const setSid = useCallback(
    (next: string) => navigateAfterSave(() => setSidRaw(next)),
    [],
  );
  useEffect(() => {
    const stop = listenWorkspace((projectId, location) => {
      if (projectId === pid && location.page === "editor" && location.sectionId)
        setSid(location.sectionId);
    });
    const restore = () => {
      const section = new URLSearchParams(window.location.search).get(
        "section",
      );
      if (section) setSid(section);
    };
    window.addEventListener("popstate", restore);
    return () => {
      stop();
      window.removeEventListener("popstate", restore);
    };
  }, [pid, setSid]);
  const { data: content } = useLoad(
    sid ? "/sections/" + sid + "/content" : null,
    tick,
  );
  const { data: refs } = useLoad("/projects/" + pid + "/references", tick);
  const { data: artifacts } = useLoad("/projects/" + pid + "/artifacts", tick);
  const { data: facts } = useLoad("/projects/" + pid + "/facts", tick);
  const { data: writingLink } = useLoad(
    "/projects/" + pid + "/writing-link",
    tick,
  );
  const { data: history } = useLoad(
    sid ? "/sections/" + sid + "/revisions" : null,
    tick,
  );
  const [showChapters, setShowChapters] = useState(
    () => window.innerWidth > 1100,
  );
  const [showEvidence, setShowEvidence] = useState(
    () => window.innerWidth > 1350,
  );
  const [assistantTarget, setAssistantTarget] = useState<HTMLDivElement | null>(
    null,
  );
  const [historyOpen, setHistoryOpen] = useState(false),
    [instruction, setInstruction] = useState(""),
    [operation, setOperation] = useState("generate"),
    [saveState, setSaveState] = useState("已保存"),
    [sourceFile, setSourceFile] = useState<Row | null>(null),
    [panel, setPanel] = useState("sources");
  useEffect(() => {
    const session = investigation.session;
    if (!session) {
      if (!investigation.loading && !investigation.id) {
        setInstruction((value) =>
          value === previousTopic.current ? "" : value,
        );
        previousTopic.current = "";
      }
      return;
    }
    const oldTopic = previousTopic.current;
    setInstruction((value) =>
      !value.trim() || value === oldTopic ? session.data.topic : value,
    );
    previousTopic.current = session.data.topic;
    if (session.data.section_id) setSid(session.data.section_id);
  }, [
    investigation.session?.id,
    investigation.session?.revision,
    investigation.id,
  ]);
  useEffect(() => {
    if (sections?.length && !sections.some((s: Row) => s.id === sid))
      setSid(sections[0].id);
  }, [sections, sid]);
  useEffect(() => {
    localStorage.setItem("paper_section", sid);
    const address = new URL(window.location.href);
    if (sid && address.searchParams.get("page") === "editor") {
      address.searchParams.set("section", sid);
      window.history.replaceState(
        null,
        "",
        address.pathname + address.search + address.hash,
      );
    }
  }, [sid]);
  if (!sections && (sectionsLoading || sectionsError))
    return (
      <>
        <PageTitle title="正文编辑" />
        <ResourceState
          loading={sectionsLoading}
          error={sectionsError}
          onRetry={reloadSections}
          label="正在读取论文章节…"
        />
      </>
    );
  if (!sections?.length)
    return (
      <>
        <PageTitle title="正文编辑" workspace="editor" />
        <Empty
          title="先建立论文提纲"
          detail="整篇或按章写作都使用提纲安排内容，章节目标与适用规则也便于你统一核对结果。"
        >
          <Button variant="primary" onClick={() => setPage("outline")}>
            前往提纲计划
            <ArrowRight size={15} />
          </Button>
        </Empty>
      </>
    );
  return (
    <>
      {contextRequest && contextRequest.pid===pid && contextRequest.section_id===sid && <ContextPreview pid={pid} body={contextRequest} onClose={()=>setContextRequest(null)}
        onSubmit={async request=>{
          const session=await ensureInvestigation(pid,{topic:request.instruction.trim()||request.title,section_id:sid,goal:'quick_write'});
          const {title:_,pid:_pid,...inputs}=request;
          await submitWriting(pid,sid,{...investigationRequest(session),...inputs});
          notify('写作任务已创建，完成后可在任务中心核对来源和候选稿');refresh();
        }}/>}
      <PageTitle
        title="正文编辑"
        workspace="editor"
        description="让每段论述有依据，让每次修改可追溯。"
        actions={
          <>
            <Button
              variant="primary"
              onClick={() => {
                setShowEvidence(true);
                setPanel("ai");
              }}
            >
              <Sparkles size={16} />
              辅助本节写作
            </Button>
            <PaperWritingButton pid={pid} act={act} onChanged={refresh} />
            <Button onClick={() => setPage("agent-writing")}>
              <BookOpen size={16} />
              证据写作
            </Button>
            <Button
              onClick={() => {
                refresh();
                setHistoryOpen(true);
              }}
            >
              <History size={16} />
              版本历史
            </Button>
          </>
        }
      />
      <CitationReviewPanel pid={pid} sectionId={sid} />
      <div className="writing-controls" aria-label="编辑布局">
        <button
          type="button"
          className="btn"
          aria-pressed={showChapters}
          onClick={() => setShowChapters((value) => !value)}
        >
          <PanelLeft size={15} />
          {showChapters ? "收起目录" : "章节目录"}
        </button>
        <button
          type="button"
          className="btn"
          aria-pressed={showEvidence}
          onClick={() => setShowEvidence((value) => !value)}
        >
          <PanelRight size={15} />
          {showEvidence ? "收起辅助面板" : "依据与辅助写作"}
        </button>
        <button
          type="button"
          className="btn"
          aria-pressed={!showChapters && !showEvidence}
          onClick={() => {
            const focused = !showChapters && !showEvidence;
            setShowChapters(focused);
            setShowEvidence(focused);
          }}
        >
          <Focus size={15} />
          专注模式
        </button>
      </div>
      <RecentWriting pid={pid} sid={sid}/>
      <div
        className={`writing-layout ${showChapters ? "" : "without-chapters"} ${showEvidence ? "" : "without-evidence"}`}
      >
        <aside className="chapter-list" hidden={!showChapters}>
          <div className="section-heading">
            <h3>论文目录</h3>
            <ListTree size={16} />
          </div>
          {sections.map((s: Row, i: number) => (
            <button
              className={s.id === sid ? "selected" : ""}
              key={s.id}
              onClick={() => {
                if (
                  saveState !== "保存中…" &&
                  (saveState !== "有未保存修改" ||
                    confirm("仍有未保存修改，确认切换章节？"))
                )
                  setSid(s.id);
              }}
            >
              <span>{String(i + 1).padStart(2, "0")}</span>
              <div>
                {s.title}
                <small>
                  {s.stale
                    ? "需要复查"
                    : s.current_revision_id
                      ? "已有正文"
                      : "等待写作"}
                </small>
              </div>
              {!!s.stale && <i className="amber-dot" />}
            </button>
          ))}
        </aside>
        <div className="writing-center">
          {content && content.section.id === sid ? (
            <RichEditor
              key={sid}
              content={content}
              assistantTarget={assistantTarget}
              refs={refs ?? []}
              artifacts={artifacts ?? []}
              facts={facts ?? []}
              onSaveState={setSaveState}
              onGenerate={async (targetNodeIds: string[] = []) => {
                const latest = await api("/sections/" + sid + "/content");
                setContextRequest({pid,section_id:sid,title:latest.section.title,operation:latest.section.kind==='abstract_en'?'translate':operation,
                  base_revision_id:latest.section.current_revision_id,instruction,target_node_ids:targetNodeIds});
              }}
              operation={
                content.section.kind === "abstract_en" ? "translate" : operation
              }
              setOperation={setOperation}
              instruction={instruction}
              setInstruction={setInstruction}
            />
          ) : (
            <div className="loading">
              <LoaderCircle className="spin" />
              加载章节…
            </div>
          )}
        </div>
        <aside className="evidence-panel" hidden={!showEvidence}>
          {writingLink?.sections?.find(
            (item: Row) => item.section_id === sid,
          ) &&
            (() => {
              const current = writingLink.sections.find(
                (item: Row) => item.section_id === sid,
              );
              const linkedFacts = (writingLink.facts ?? []).filter(
                (fact: Row) => current.fact_ids?.includes(fact.id),
              );
              return (
                <section className="writing-link-card">
                  <div className="section-heading">
                    <h3>本节研究链路</h3>
                    {current.revision_id || current.stale ? (
                      <Badge value={current.stale ? "stale" : "draft"} />
                    ) : (
                      <span className="badge">待写作</span>
                    )}
                  </div>
                  <p className="muted small">
                    {current.contract?.goal || "尚未发布章节写作任务"}
                  </p>
                  <p className="small">
                    研究事实 {linkedFacts.length} 项 · 任务证据{" "}
                    {current.source_ids?.length ?? 0} 项
                  </p>
                  {linkedFacts.map((fact: Row) => (
                    <button
                      className="text-button writing-link-fact"
                      key={fact.id}
                      onClick={() => notify(`${fact.label}：${fact.statement}`)}
                    >
                      {fact.label}
                    </button>
                  ))}
                  <button
                    className="text-button"
                    onClick={() => setPage("agent-writing")}
                  >
                    在证据写作中核验任务 <ArrowUpRight size={14} />
                  </button>
                </section>
              );
            })()}
          <div className="tabs" role="group" aria-label="编辑辅助内容">
            <button
              className={panel === "ai" ? "active" : ""}
              aria-pressed={panel === "ai"}
              onClick={() => setPanel("ai")}
            >
              AI 写作
            </button>
            <button
              className={panel === "sources" ? "active" : ""}
              onClick={() => setPanel("sources")}
            >
              资料依据
            </button>
            <button
              className={panel === "references" ? "active" : ""}
              onClick={() => setPanel("references")}
            >
              文献与资源
            </button>
          </div>
          <div
            ref={setAssistantTarget}
            hidden={panel !== "ai"}
            className="editor-assistant-target"
          />
          <div hidden={panel === "ai"}>
            {panel === "sources" ? (
              <WritingSources
                key={pid + ":" + sid}
                pid={pid}
                sid={sid}
                tick={tick}
                onOpen={(file) =>
                  setSourceFile({
                    ...file,
                    ...writingLink?.materials?.find(
                      (item: Row) => item.id === file.id,
                    ),
                  })
                }
                onMaterials={() => setPage("materials")}
                location={sourceLocation}
              />
            ) : (
              <>
                <h4>可用参考文献</h4>
                {refs?.map((r: Row) => (
                  <div className="reference-mini" key={r.id}>
                    {parse(r.metadata).title || "未命名文献"}
                    <small>{parse(r.metadata).authors || "作者待补"}</small>
                  </div>
                ))}
                <button
                  className="text-button"
                  onClick={() => setPage("references")}
                >
                  管理文献与术语表
                  <ArrowUpRight size={14} />
                </button>
                <h4>研究资源</h4>
                {artifacts?.map((a: Row) => (
                  <div className="reference-mini" key={a.id}>
                    {a.name}
                    <small>{a.kind}</small>
                  </div>
                ))}
              </>
            )}
          </div>
        </aside>
      </div>
      {sourceFile && (
        <SourceViewer file={sourceFile} onClose={() => setSourceFile(null)} />
      )}
      {historyOpen && (
        <Modal
          title="章节版本与恢复"
          wide
          onClose={() => setHistoryOpen(false)}
        >
          {history?.length ? (
            history.map((r: Row) => (
              <details className="history-item" key={r.id}>
                <summary>
                  <span>
                    {date(r.created_at)} ·{" "}
                    {r.kind === "manual"
                      ? "人工编辑"
                      : r.kind === "accepted"
                        ? "接受模型候选"
                        : "恢复历史版本"}
                  </span>
                  <span>{r.id.slice(0, 10)}…</span>
                </summary>
                <pre>{r.text}</pre>
                <Button
                  onClick={async () => {
                    const latest = await api("/sections/" + sid + "/content");
                    const d = await act(
                      () =>
                        send("/sections/" + sid + "/restore", {
                          revision_id: r.id,
                          base_revision_id: latest.section.current_revision_id,
                        }),
                      "已创建恢复版本",
                    );
                    if (d) setHistoryOpen(false);
                  }}
                >
                  <ArchiveRestore size={15} />
                  从此稿创建恢复版本
                </Button>
              </details>
            ))
          ) : (
            <Empty title="还没有保存版本" />
          )}
        </Modal>
      )}
    </>
  );
}
