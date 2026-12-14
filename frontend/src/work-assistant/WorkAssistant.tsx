import { useEffect, useState } from "react";
import {
  BellRing,
  ClipboardList,
  FolderInput,
  GitBranch,
  History,
  ListChecks,
} from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useWorkspaceLocation } from "../workspace/WorkspaceContext";
import ActivityView from "./ActivityView";
import InboxView from "./InboxView";
import GapsView from "./GapsView";
import ImpactsView from "./ImpactsView";
import EvidenceView from "./EvidenceView";
import MentorView from "./MentorView";
import "./workAssistant.css";

const tabs = [
  { id: "inbox", title: "资料收件箱", icon: FolderInput },
  { id: "activity", title: "继续工作", icon: History },
  { id: "gaps", title: "材料缺口", icon: ListChecks },
  { id: "impacts", title: "来源影响", icon: BellRing },
  { id: "evidence", title: "证据导航", icon: GitBranch },
  { id: "mentor", title: "导师意见", icon: ClipboardList },
];
export default function WorkAssistant() {
  const { pid } = useApp();
  const workspace = useWorkspaceLocation(pid, "overview");
  const [view, setView] = useState(workspace.location.productType || "inbox");
  useEffect(() => {
    if (
      workspace.location.productType &&
      tabs.some((t) => t.id === workspace.location.productType)
    )
      setView(workspace.location.productType);
  }, [workspace.location.productType]);
  return (
    <section className="wa" aria-label="论文工作助理">
      <header className="wa-header">
        <span className="wa-eyebrow">论文工作助理</span>
        <h2>整理资料，接续进度，补齐依据</h2>
        <p>沿着当前项目的资料、正文和任务记录继续完成论文。</p>
      </header>
      <div className="wa-tabs" role="tablist" aria-label="工作助理功能">
        {tabs.map(({ id, title, icon: Icon }) => (
          <button
            type="button"
            role="tab"
            id={"wa-tab-" + id}
            aria-controls={"wa-panel-" + id}
            aria-selected={view === id}
            tabIndex={view === id ? 0 : -1}
            key={id}
            onKeyDown={(event) => {
              if (
                ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
              ) {
                event.preventDefault();
                const index = tabs.findIndex((t) => t.id === view);
                const target =
                  event.key === "Home"
                    ? tabs[0]
                    : event.key === "End"
                      ? tabs[tabs.length - 1]
                      : tabs[
                          (index +
                            (event.key === "ArrowRight"
                              ? 1
                              : tabs.length - 1)) %
                            tabs.length
                        ];
                setView(target.id);
                workspace.update({ view: "assistant", productType: target.id });
                document.getElementById("wa-tab-" + target.id)?.focus();
              }
            }}
            onClick={() => {
              setView(id);
              workspace.update({ view: "assistant", productType: id });
            }}
          >
            <Icon size={17} />
            {title}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={"wa-panel-" + view}
        aria-labelledby={"wa-tab-" + view}
        className="wa-body"
      >
        {view === "inbox" && <InboxView />}
        {view === "activity" && <ActivityView />}
        {view === "gaps" && <GapsView />}
        {view === "impacts" && <ImpactsView />}
        {view === "evidence" && <EvidenceView />}
        {view === "mentor" && <MentorView />}
      </div>
    </section>
  );
}
