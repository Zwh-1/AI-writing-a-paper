import SectionTabs from "../ui/SectionTabs";
import Delivery from "../exports/ResearchDelivery";
import { navigateSources } from "../workspace/sourceNavigation";
import ProductLink from "../products/ProductLink";
import {
  navigateWorkspace,
  useWorkspaceLocation,
  readLocation,
} from "../workspace/WorkspaceContext";
import { LiteratureLibrary, Discover } from "../references/LiteratureIntake";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, apiUrl, send } from "../client";
import { base, Row, TaskStatus, useStudioTask } from "../research/shared";
import StudioReader from "../reading/Reader";
import { StudioChat, StudioNotes } from "../assistant/ChatNotes";
import CanvasEditor from "../assets/CanvasEditor";
import StudioSettings from "../settings/ResearchSettings";
import StudioAssets from "../assets/Assets";
import "./studio.css";
import "../workspace/workspace.css";

export default function ResearchStudio({
  pid,
  onOpenSection,
  navigation,
}: {
  pid: string;
  onOpenSection: (id: string) => void;
  navigation?: ReactNode;
}) {
  const workspace = useWorkspaceLocation(pid, "studio");
  const [tab, setTab] = useState(workspace.location.view || "chat"),
    [library, setLibrary] = useState<Row>({ items: [], tags: [], files: [] }),
    [assets, setAssets] = useState<Row[]>([]),
    [sections, setSections] = useState<Row[]>([]),
    [sectionId, setSectionId] = useState(workspace.location.sectionId || ""),
    [canvases, setCanvases] = useState<Row[]>([]),
    [canvasId, setCanvasId] = useState(workspace.location.canvasId || ""),
    [readFile, setReadFile] = useState(workspace.location.fileId || ""),
    [ask, setAsk] = useState<Row>({}),
    [notesTick, setNotesTick] = useState(0);
  const task = useStudioTask();
  useEffect(() => {
    const legacy = workspace.location.view;
    const sourceViews: Record<string, string> = {
      library: "intake",
      read: "parallel",
      discover: "discover",
    };
    if (legacy && sourceViews[legacy]) {
      workspace.update({ view: "chat" });
      navigateSources(pid, "references", {
        view: sourceViews[legacy],
        fileId: workspace.location.fileId,
      });
    } else if (legacy === "assets") {
      workspace.update({ view: "chat" });
      navigateWorkspace(pid, { page: "research", view: "artifacts" });
    } else if (legacy === "delivery" || legacy === "settings") {
      workspace.update({ view: "chat" });
      navigateWorkspace(pid, {
        page: legacy === "delivery" ? "exports" : "settings",
        view: legacy === "delivery" ? "records" : "runtime",
      });
    }
  }, [pid, workspace.location.view]);
  useEffect(() => {
    if (workspace.location.view) setTab(workspace.location.view);
    if (workspace.location.fileId) setReadFile(workspace.location.fileId);
  }, [workspace.location]);
  const load = useCallback(async () => {
    const [books, resources, chapters, drawings] = await Promise.all([
      api(base(pid) + "/library"),
      api(`/projects/${pid}/artifacts`),
      api(`/projects/${pid}/sections`),
      api(base(pid) + "/records?kind=canvas"),
    ]);
    setLibrary(books);
    setAssets(resources);
    setSections(chapters);
    setCanvases(drawings);
    setSectionId((value) => value || chapters[0]?.id || "");
  }, [pid]);
  useEffect(() => {
    void task.run(load);
    setReadFile(readLocation(pid, "studio").fileId || "");
    setCanvasId(readLocation(pid, "studio").canvasId || "");
  }, [load]);
  useEffect(() => {
    workspace.update({ view: tab, fileId: readFile, sectionId, canvasId });
  }, [tab, readFile, sectionId, canvasId]);
  const useImage = (id: string) => {
    if (!sectionId) return;
    void task.run(async () => {
      await send(`/projects/${pid}/workspace-intents`, {
        section_id: sectionId,
        artifact_id: id,
      });
      navigateWorkspace(pid, { page: "editor", sectionId });
      onOpenSection(sectionId);
    });
  };
  return (
    <div className="research-studio">
      <header className="studio-heading workspace-heading">
        <div>
          <h1>研究助手</h1>
          <p>连接文献、阅读、讨论与写作，把过程保留在当前项目。</p>
        </div>
        <div className="actions">
          <ProductLink pid={pid} sectionId={sectionId || undefined} />
          <button
            className="btn"
            disabled={task.busy}
            onClick={() => void task.run(load)}
          >
            刷新工作区
          </button>
        </div>
      </header>
      {navigation}
      <SectionTabs
        id="studio"
        label="研究助手功能"
        tabs={[
          { id: "chat", label: "学术对话" },
          { id: "notes", label: "研究随记" },
          { id: "canvas", label: "自由画布" },
        ]}
        value={tab}
        onChange={setTab}
      />
      <details className="studio-related-tools">
        <summary>文献与研究工具</summary>
        <div className="reference-mode-tools" aria-label="研究相关工作区">
          <button
            className="btn"
            onClick={() =>
              navigateSources(pid, "references", { view: "library" })
            }
          >
            文献库
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateSources(pid, "references", { view: "intake" })
            }
          >
            文献接入
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateSources(pid, "references", { view: "discover" })
            }
          >
            文献发现
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateSources(pid, "references", {
                view: "parallel",
                fileId: readFile,
              })
            }
          >
            原文阅读
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateWorkspace(pid, { page: "research", view: "artifacts" })
            }
          >
            共享资产
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateWorkspace(pid, { page: "exports", view: "records" })
            }
          >
            TeX 与数据
          </button>
          <button
            className="btn"
            onClick={() =>
              navigateWorkspace(pid, { page: "settings", view: "runtime" })
            }
          >
            解析与运行
          </button>
        </div>
      </details>
      <TaskStatus task={task} />
      <section
        role="tabpanel"
        id={"studio-panel-" + tab}
        aria-labelledby={"studio-tab-" + tab}
      >
        {["chat", "canvas"].includes(tab) && (
          <details className="studio-image-target" open={tab === "canvas"}>
            <summary>
              图片目标章节：
              {sections.find((row) => row.id === sectionId)?.title || "未选择"}
            </summary>
            <div className="studio-toolbar">
              <label>
                图片用于章节
                <select
                  aria-label="图片目标章节"
                  value={sectionId}
                  onChange={(e) => setSectionId(e.target.value)}
                >
                  <option value="">先选择章节</option>
                  {sections
                    .filter((row) => row.state !== "archived")
                    .map((row) => (
                      <option key={row.id} value={row.id}>
                        {row.title}
                      </option>
                    ))}
                </select>
              </label>
            </div>
          </details>
        )}
        {tab === "library" && (
          <LiteratureLibrary
            pid={pid}
            library={library}
            onRefresh={load}
            onRead={(fid) => {
              setReadFile(fid);
              setTab("read");
            }}
          />
        )}
        {tab === "read" && (
          <StudioReader
            pid={pid}
            files={library.files}
            initialFile={readFile}
            onAsk={(fid, text) => {
              setAsk({
                file: fid,
                text: `请解释这段原文，保留适用条件：\n${text}`,
              });
              setTab("chat");
            }}
          />
        )}
        {tab === "chat" && (
          <StudioChat
            pid={pid}
            files={library.files}
            assets={assets}
            initialFile={ask.file}
            initialText={ask.text}
            onSavedNote={() => setNotesTick((value) => value + 1)}
            onUseImage={useImage}
          />
        )}
        {tab === "notes" && <StudioNotes pid={pid} tick={notesTick} />}
        {tab === "assets" && <StudioAssets pid={pid} onRefresh={load} />}
        {tab === "canvas" && (
          <>
            <div className="studio-toolbar">
              <select
                aria-label="已存画布"
                value={canvasId}
                onChange={(e) => setCanvasId(e.target.value)}
              >
                <option value="">新建画布</option>
                {canvases.map((row) => (
                  <option key={row.id} value={row.id}>
                    {row.data.title}
                  </option>
                ))}
              </select>
              <button
                className="btn"
                onClick={() => {
                  setCanvasId("");
                }}
              >
                新建画布
              </button>
              <button className="btn" onClick={() => void task.run(load)}>
                刷新画布列表
              </button>
            </div>
            <CanvasEditor
              key={canvasId || "new"}
              pid={pid}
              identity={canvasId}
              onInsert={(value) => useImage(value.artifact_id)}
            />
          </>
        )}
        {tab === "discover" && <Discover pid={pid} onRefresh={load} />}
        {tab === "delivery" && <Delivery pid={pid} />}
        {tab === "settings" && (
          <StudioSettings pid={pid} files={library.files} onRefresh={load} />
        )}
      </section>
    </div>
  );
}
