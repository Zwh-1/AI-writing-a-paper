import CitationPlanning from "../citations/CitationPlanning";
import { apiUrl } from "../client";
import { useEffect, useState } from "react";
import {
  BookOpen,
  FileText,
  Languages,
  Plus,
  X,
  GitBranch,
  ScanText,
  Settings2,
  ArrowUpRight,
} from "lucide-react";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import ProductLink from "../products/ProductLink";
import type { Row, SourceRenderer, WorkspaceAction } from "../workspace/types";
import {
  ArchiveImportDialog,
  BibliographyImportDialog,
  ReferenceEditor,
  ReferenceLookupDialog,
  TermEditor,
} from "./ReferenceDialogs";
import "./referencesWorkspace.css";
import "./referenceWorkbench.css";
import LiteratureProcessing from "./LiteratureProcessing";
import ReferenceLibrary from "./ReferenceLibrary";
import ConnectedLiterature from "./ConnectedLiterature";
import Reader from "../reading/Reader";
import { StudioChat, StudioNotes } from "../assistant/ChatNotes";
import {
  navigateWorkspace,
  useWorkspaceLocation,
} from "../workspace/WorkspaceContext";
import TermsWorkbench from "./TermsWorkbench";
import { ReferenceTitles } from "./ReferenceWorkbenchParts";
import { KnowledgeBasePanel, KnowledgeDocumentDialog } from "./KnowledgeBase";
import EvidenceKnowledgePanel from "./EvidenceKnowledge";
import DocumentReadingPanel from "./DocumentReading";
import LiteratureRefreshPanel from "./LiteratureRefreshPanel";
import { ResearchMatrix } from "../research/CoreResearch";
import GraphWikiWorkspace from "./GraphWikiWorkspace";
import { MaterialSummary } from "../MaterialSummary";
import WorkspaceDialog from "../workspace/WorkspaceDialog";
import { WorkspaceHeader, WorkspaceTabs } from "../workspace/WorkspaceChrome";
import {
  SourceWorkspaceNavigation,
  SourceFocus,
  SourceWorkspaceData,
  useSourceMetadata,
  useSourceWorkspaceResource,
} from "../workspace/SourceWorkspace";
import {
  navigateSources,
  useSourceLocation,
} from "../workspace/sourceNavigation";

type ReferenceView =
  | "prereading"
  | "library"
  | "reading"
  | "evidence"
  | "knowledge"
  | "terms"
  | "manage"
  | "parallel"
  | "intake"
  | "processing"
  | "discover"
  | "assistant"
  | "notes";
const referenceViews = [
  {key:"prereading",label:"预阅读",icon: BookOpen},
  { key: "library", label: "文献书目", icon: BookOpen },
  { key: "reading", label: "问题阅读", icon: FileText },
  { key: "parallel", label: "对照阅读", icon: BookOpen },
  { key: "processing", label: "全文预处理", icon: ScanText },
  { key: "intake", label: "文献接入", icon: Plus },
  { key: "discover", label: "文献发现", icon: BookOpen },
  { key: "assistant", label: "学术对话", icon: FileText },
  { key: "notes", label: "思维随记", icon: FileText },
  { key: "evidence", label: "原文与证据", icon: ScanText },
  { key: "knowledge", label: "图谱与Wiki", icon: GitBranch },
  { key: "terms", label: "术语表", icon: Languages },
  { key: "manage", label: "处理与维护", icon: Settings2 },
] as const;
const referenceTabs = [
  { key: "library", label: "文献库", icon: BookOpen },
  { key: "reading", label: "阅读", icon: FileText },
  { key: "evidence", label: "证据", icon: ScanText },
  { key: "knowledge", label: "主题知识", icon: GitBranch },
  { key: "terms", label: "术语表", icon: Languages },
] as const;
const referenceGroup = (view: ReferenceView): ReferenceView =>
  ["intake", "discover", "processing"].includes(view)
    ? "library"
    : view === "parallel" || view === "prereading"
      ? "reading"
      : view === "manage"
        ? "knowledge"
        : ["assistant", "notes"].includes(view)
          ? "reading"
          : view;

function ReferencesWorkspaceContent({
  pid,
  tick,
  act,
  renderSource,
}: {
  pid: string;
  tick: number;
  act: WorkspaceAction;
  renderSource: SourceRenderer;
}) {
  const route = useSourceLocation(pid, "references", "library");
  const workspace = useWorkspaceLocation(pid, "references");
  useEffect(() => {
    if (workspace.location.view)
      route.update({
        view: workspace.location.view,
        fileId: workspace.location.fileId,
      });
  }, [workspace.location]);
  const sourceMetadata = useSourceMetadata();
  const sourceResource = useSourceWorkspaceResource();
  const files = {
    data: sourceMetadata?.files as Row[] | undefined,
    error: sourceResource?.error || "",
    loading: sourceResource?.loading,
    load: sourceResource?.load || (async () => {}),
  };
  const view: ReferenceView = referenceViews.some(
    (t) => t.key === route.location.view,
  )
    ? (route.location.view as ReferenceView)
    : "library";
  const primaryView = referenceGroup(view);
  useEffect(() => {
    if (view === "assistant" || view === "notes") {
      route.update({ view: "reading" });
      navigateWorkspace(pid, {
        page: "studio",
        view: view === "assistant" ? "chat" : "notes",
        fileId: route.location.fileId,
      });
    }
  }, [view, pid]);
  const [evidenceView, setEvidenceView] = useState<"units" | "search">("units");
  const references = useWorkspaceResource<Row[]>(
      `/projects/${pid}/references`,
      tick,
    ),
    terms = useWorkspaceResource<Row[]>(
      view === "terms" ? `/projects/${pid}/terms` : "",
      tick,
    ),
    knowledge = useWorkspaceResource<Row>(
      view === "evidence" && evidenceView === "search"
        ? `/projects/${pid}/knowledge-base`
        : "",
      tick,
    ),
    archives = useWorkspaceResource<Row[]>(
      view === "library" ? `/projects/${pid}/references/archives` : "",
      tick,
    );
  const [editing, setEditing] = useState<Row | null>(null),
    [knowledgeDocument, setKnowledgeDocument] = useState<Row | null>(null),
    [literatureSummary, setLiteratureSummary] = useState<Row | null>(null),
    [term, setTerm] = useState<Row | null>(null),
    [source, setSource] = useState<Row | null>(null),
    [dialog, setDialog] = useState(""),
    [notice, setNotice] = useState("");
  const latest = archives.data?.[0];
  const error =
    references.error || files.error || terms.error || archives.error;
  return (
    <ReferenceTitles
      references={references.data ?? []}
      files={files.data ?? []}
    >
      <section
        className="references-workspace"
        aria-label="文献与术语"
        data-view={view}
      >
        <WorkspaceHeader
          section="RESEARCH / 文献与知识"
          title="文献与知识"
          description="管理文献，围绕问题阅读，让每一条认识都能回到原文。"
          actions={
            <>
              <ProductLink pid={pid} />
              <button
                className="btn"
                onClick={() => {
                  route.update({ view: "terms" });
                  setTerm({});
                }}
              >
                <Languages size={17} />
                新增术语
              </button>
              <button
                className="btn primary"
                onClick={() => {
                  route.update({ view: "library" });
                  setEditing({});
                }}
              >
                <Plus size={17} />
                添加文献
              </button>
            </>
          }
        />
        <SourceWorkspaceNavigation pid={pid} tick={tick} current="references" />
        <WorkspaceTabs<ReferenceView>
          id="references"
          label="文献知识工作区"
          tabs={referenceTabs}
          value={primaryView}
          onChange={(next) => {
            route.update({ view: next });
          }}
        />
        <div
          className="reference-mode-tools"
          role="group"
          aria-label="文献当前模式"
        >
          {primaryView === "library" &&
            [
              ["library", "文献书目"],
              ["processing", "全文预处理"],
              ["intake", "文献接入"],
              ["discover", "文献发现"],
            ].map(([id, label]) => (
              <button
                key={id}
                className="btn"
                aria-pressed={view === id}
                onClick={() => route.update({ view: id })}
              >
                {label}
              </button>
            ))}
          {primaryView === "reading" &&
            [
              ["reading", "问题阅读"],
              ["prereading", "预阅读"],
              ["parallel", "对照阅读"],
            ].map(([id, label]) => (
              <button
                key={id}
                className="btn"
                aria-pressed={view === id}
                onClick={() => route.update({ view: id })}
              >
                {label}
              </button>
            ))}
          {primaryView === "knowledge" &&
            [
              ["knowledge", "主题与关系"],
              ["manage", "构建与维护"],
            ].map(([id, label]) => (
              <button
                key={id}
                className="btn"
                aria-pressed={view === id}
                onClick={() => route.update({ view: id })}
              >
                {label}
              </button>
            ))}
          <button
            className="btn"
            onClick={() =>
              navigateWorkspace(pid, {
                page: "studio",
                view: "chat",
                fileId: route.location.fileId,
              })
            }
          >
            学术对话
            <ArrowUpRight size={13} />
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateWorkspace(pid, {
                page: "studio",
                view: "notes",
                fileId: route.location.fileId,
              })
            }
          >
            研究随记
            <ArrowUpRight size={13} />
          </button>
        </div>
        <div
          role="tabpanel"
          id={`references-panel-${primaryView}`}
          aria-labelledby={`references-tab-${primaryView}`}
        >
          <SourceFocus
            pid={pid}
            tick={tick}
            fileId={
              ["library", "reading", "evidence", "knowledge"].includes(view)
                ? route.location.fileId
                : undefined
            }
            onClear={() =>
              route.update({ fileId: undefined, pageNumber: undefined })
            }
          >
            <button
              className="btn"
              onClick={() =>
                navigateSources(pid, "materials", {
                  view: "library",
                  fileId: route.location.fileId,
                })
              }
            >
              回到资料管理
            </button>
          </SourceFocus>
          {notice && (
            <p className="reference-notice" role="status">
              {notice}
              <button
                className="icon-button"
                aria-label="关闭导入结果"
                onClick={() => setNotice("")}
              >
                <X size={16} />
              </button>
            </p>
          )}
          {error && (
            <div className="panel reference-error" role="alert">
              <p>{error}</p>
              <button
                className="btn"
                onClick={() => {
                  void references.load();
                  void files.load();
                  void terms.load();
                  void archives.load();
                }}
              >
                重新加载
              </button>
            </div>
          )}
          {view === "processing" && <LiteratureProcessing key={pid} pid={pid} tick={tick} fileId={route.location.fileId} onSource={(file,page)=>setSource({...file,initialPage:page})} />}
          {view === "intake" && <ConnectedLiterature pid={pid} tick={tick} />}
          {view === "discover" && (
            <ConnectedLiterature pid={pid} tick={tick} discover />
          )}
          {view === "parallel" && (
            <Reader
              pid={pid}
              files={files.data || []}
              initialFile={route.location.fileId}
              initialUnit={workspace.location.unitId}
            />
          )}
          {view === "assistant" && (
            <StudioChat
              pid={pid}
              files={files.data || []}
              assets={[]}
              initialFile={route.location.fileId}
            />
          )}
          {view === "notes" && <StudioNotes pid={pid} tick={tick} />}
          {(view === "knowledge" || view === "manage") && (
            <section>
              <GraphWikiWorkspace
                key={view + (route.location.namespace || "literature")}
                pid={pid}
                tick={tick}
                initialNamespace={route.location.namespace || "literature"}
                initialTab={view === "manage" ? "operations" : "wiki"}
                visibleTabs={
                  view === "manage"
                    ? ["build", "maintenance", "evaluation", "operations"]
                    : ["wiki", "graph", "query"]
                }
                initialQuery={route.location.query}
                focusFileId={
                  view === "knowledge" ? route.location.fileId : undefined
                }
                onSource={(fileId, page) => {
                  const original = files.data?.find(
                    (item) => item.id === fileId,
                  );
                  if (original) setSource({ ...original, initialPage: page });
                  else
                    navigateSources(pid, "materials", {
                      view: "library",
                      fileId,
                      pageNumber: page || 1,
                    });
                }}
              />
            </section>
          )}
          {view === "manage" && (
            <LiteratureRefreshPanel
              pid={pid}
              tick={tick}
              onSummary={(file) =>
                setLiteratureSummary(
                  files.data?.find((item) => item.id === file.id) || file,
                )
              }
              onCompleted={() => {
                void files.load();
              }}
            />
          )}
          {view === "prereading" && <CitationPlanning key={pid} pid={pid} initial="read" />}
          {view === "reading" && (
            <section>
              <DocumentReadingPanel
                pid={pid}
                tick={tick}
                initialFileId={route.location.fileId}
                onSource={(file, page) =>
                  setSource({ ...file, initialPage: page })
                }
                onChanged={() => {
                  void knowledge.load();
                }}
              />
            </section>
          )}
          {view === "evidence" && (
            <section>
              <div
                className="reference-evidence-switch"
                role="group"
                aria-label="原文证据工具"
              >
                <button
                  className="btn"
                  aria-pressed={evidenceView === "units"}
                  onClick={() => setEvidenceView("units")}
                >
                  原文单元与支持性
                </button>
                <button
                  className="btn"
                  aria-pressed={evidenceView === "search"}
                  onClick={() => setEvidenceView("search")}
                >
                  全文与向量检索
                </button>
              </div>
              {evidenceView === "units" && (
                <EvidenceKnowledgePanel
                  pid={pid}
                  tick={tick}
                  initialFileId={route.location.fileId}
                  onFileChange={(id) =>
                    route.update({ fileId: id || undefined })
                  }
                  onSource={(file, page) =>
                    setSource({ ...file, initialPage: page })
                  }
                  onImported={() =>
                    void act(async () => ({}), "研究文献已导入")
                  }
                />
              )}
              {evidenceView === "search" && (
                <KnowledgeBasePanel
                  pid={pid}
                  fileId={route.location.fileId}
                  knowledge={knowledge}
                  files={files.data ?? []}
                  act={act}
                  onSource={(file, page) =>
                    setSource({ ...file, initialPage: page })
                  }
                />
              )}
            </section>
          )}
          {view === "library" && (
            <section>
              <ResearchMatrix pid={pid} tick={tick} />
              <ReferenceLibrary
                onProcessing={(file) => route.update({view: "processing", fileId:file.id})}
                references={references.data ?? []}
                files={files.data ?? []}
                tick={tick}
                fileId={route.location.fileId}
                loading={references.loading}
                filesLoading={!!files.loading}
                onEdit={setEditing}
                onImport={setDialog}
                onSource={(file, page) =>
                  setSource({ ...file, initialPage: page || 1 })
                }
                onReading={(file) =>
                  route.update({ view: "reading", fileId: file.id })
                }
                onChunks={setKnowledgeDocument}
                onPermissions={(file) =>
                  navigateSources(pid, "materials", {
                    view: "library",
                    fileId: file.id,
                  })
                }
              />
              {latest && (
                <details className="reference-archive-history research-advanced">
                  <summary>
                    文献包导入记录 · {latest.pdf_count} 篇 / {latest.pages} 页
                  </summary>
                  <p>{latest.filename}</p>
                  <p>{latest.warnings?.join(" ")}</p>
                  <a
                    className="btn"
                    href={apiUrl(
                      `/projects/${pid}/references/archives/${latest.sha256}/download`,
                    )}
                  >
                    下载原始文献包
                  </a>
                </details>
              )}
            </section>
          )}
          {view === "terms" && (
            <section>
              <TermsWorkbench
                pid={pid}
                terms={terms.data ?? []}
                loading={terms.loading}
                act={act}
              />
            </section>
          )}
          {editing && (
            <ReferenceEditor
              pid={pid}
              reference={editing}
              files={files.data ?? []}
              act={act}
              onClose={() => setEditing(null)}
            />
          )}
          {term && (
            <TermEditor
              pid={pid}
              term={term}
              act={act}
              onClose={() => setTerm(null)}
            />
          )}
          {dialog === "archive" && (
            <ArchiveImportDialog
              pid={pid}
              act={act}
              onClose={() => setDialog("")}
              onImported={(result) =>
                setNotice(
                  `识别 ${result.pdf_count} 篇，新增 ${result.imported} 篇，补充原文关联 ${result.linked} 篇，重复跳过 ${result.unchanged} 篇。原文在本地解析，书目保留待核对。`,
                )
              }
            />
          )}
          {dialog === "bib" && (
            <BibliographyImportDialog
              pid={pid}
              act={act}
              onClose={() => setDialog("")}
            />
          )}
          {dialog === "lookup" && (
            <ReferenceLookupDialog
              pid={pid}
              act={act}
              onClose={() => setDialog("")}
            />
          )}
          {source && renderSource(source, () => setSource(null))}
          {literatureSummary && (
            <WorkspaceDialog
              title="文献内容总结"
              onClose={() => setLiteratureSummary(null)}
              wide
            >
              <p>{literatureSummary.name}</p>
              <MaterialSummary
                file={literatureSummary}
                tick={tick}
                onPage={(page) => {
                  setSource({ ...literatureSummary, initialPage: page });
                  setLiteratureSummary(null);
                }}
              />
            </WorkspaceDialog>
          )}
          {knowledgeDocument && (
            <KnowledgeDocumentDialog
              pid={pid}
              file={knowledgeDocument}
              tick={tick}
              files={files.data ?? []}
              onClose={() => setKnowledgeDocument(null)}
              onSource={(file, page) => {
                setKnowledgeDocument(null);
                setSource({ ...file, initialPage: page });
              }}
            />
          )}
        </div>
      </section>
    </ReferenceTitles>
  );
}

export default function ReferencesWorkspace(props: {
  pid: string;
  tick: number;
  act: WorkspaceAction;
  renderSource: SourceRenderer;
}) {
  return (
    <SourceWorkspaceData pid={props.pid} tick={props.tick}>
      <ReferencesWorkspaceContent key={props.pid} {...props} />
    </SourceWorkspaceData>
  );
}
