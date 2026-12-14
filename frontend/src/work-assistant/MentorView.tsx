import { useState } from "react";
import { CheckCircle2, ClipboardList, FilePenLine } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { useWorkspaceLocation } from "../workspace/WorkspaceContext";
import { Button, Empty } from "../ui/WorkbenchControls";
import {
  AssistantStatus,
  endpoint,
  send,
  openLocation,
  SectionSelect,
  statusLabels,
  useAssistantAction,
  type Row,
} from "./shared";

export default function MentorView() {
  const { pid, tick } = useApp();
  const workspace = useWorkspaceLocation(pid, "overview");
  const resource = useLoad(endpoint(pid, "mentor"), tick);
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const catalogue = useLoad(endpoint(pid, "catalogue"), tick);
  const [showDone, setShowDone] = useState(false),
    [importOpen, setImportOpen] = useState(true);
  const { busy, error, run } = useAssistantAction();
  const rows: Row[] = resource.data?.items || [];
  return (
    <div className="wa-stack">
      <div className="wa-toolbar">
        <div className="grow">
          <h3>导师意见处理</h3>
          <p className="muted">
            拆分反馈，关联章节，查看修改差异，再确认本次意见是否解决。
          </p>
        </div>
        <Button onClick={() => setImportOpen((v) => !v)}>
          <ClipboardList size={16} />
          导入反馈
        </Button>
      </div>
      {importOpen && (
        <ImportFeedback
          files={(catalogue.data?.items || []).filter(
            (f: Row) => f.type === "file" && f.kind === "supervisor",
          )}
          initialFile={workspace.location.fileId || ""}
          sections={sections.data || []}
          busy={busy}
          onSave={async (body) => {
            const result = await run(
              () => send(endpoint(pid, "mentor/import"), body),
              "导师意见已拆分为修改事项",
            );
            if (result) {
              setImportOpen(false);
              resource.reload();
            }
          }}
        />
      )}
      <label className="wa-inline">
        <input
          type="checkbox"
          checked={showDone}
          onChange={(e) => setShowDone(e.target.checked)}
        />
        显示已解决 / 暂不处理
      </label>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      <AssistantStatus resource={resource}>
        {!rows.length && (
          <Empty
            title="还没有导师意见"
            detail="粘贴反馈，或从已解析的导师意见文件中导入。"
          />
        )}
        {rows
          .filter(
            (r) =>
              showDone ||
              !["rechecked", "dismissed"].includes(r.status) ||
              (r.status === "rechecked" && !r.confirmation_current),
          )
          .sort((a, b) => priority(a.priority) - priority(b.priority))
          .map((r) => (
            <MentorCard
              key={r.id + r.stamp}
              item={r}
              sections={sections.data || []}
              onSaved={resource.reload}
            />
          ))}
      </AssistantStatus>
    </div>
  );
}
const priority = (v: string) => ({ high: 0, normal: 1, low: 2 })[v] ?? 1;
function ImportFeedback({
  files,
  initialFile,
  sections,
  busy,
  onSave,
}: {
  files: Row[];
  initialFile: string;
  sections: Row[];
  busy: boolean;
  onSave: (body: Row) => void;
}) {
  const [text, setText] = useState(""),
    [fid, setFid] = useState(initialFile),
    [sid, setSid] = useState(""),
    [criteria, setCriteria] = useState("");
  return (
    <form
      className="wa-card wa-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          text,
          file_id: fid || null,
          section_id: sid || null,
          criteria,
          priority: "normal",
        });
      }}
    >
      <h3>把反馈拆成可核对的修改事项</h3>
      <p className="muted">
        Word 文件优先提取原生批注；没有批注时，按反馈原文逐行拆分。
      </p>
      <label>
        粘贴导师反馈
        <textarea
          maxLength={30000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={
            "每行一条，例如：\n1. 补充系统总体架构说明\n2. 测试结果需注明环境与测量方法"
          }
        />
      </label>
      <div className="wa-form-grid">
        <label>
          或选择反馈原件
          <select value={fid} onChange={(e) => setFid(e.target.value)}>
            <option value="">不从文件提取</option>
            {files.map((f) => (
              <option key={f.id} value={f.id}>
                {f.title}
              </option>
            ))}
          </select>
        </label>
        <label>
          关联章节
          <SectionSelect sections={sections} value={sid} onChange={setSid} />
        </label>
      </div>
      <label>
        本批意见的验收条件
        <input
          maxLength={4000}
          value={criteria}
          onChange={(e) => setCriteria(e.target.value)}
          placeholder="可稍后为每条意见单独填写"
        />
      </label>
      <div className="wa-toolbar">
        <Button type="submit" disabled={busy || (!text.trim() && !fid)}>
          拆分并导入
        </Button>
      </div>
    </form>
  );
}
function MentorCard({
  item,
  sections,
  onSaved,
}: {
  item: Row;
  sections: Row[];
  onSaved: () => void;
}) {
  const { pid } = useApp();
  const { busy, error, run } = useAssistantAction();
  const [sid, setSid] = useState(item.section_id || ""),
    [resolution, setResolution] = useState(item.resolution || ""),
    [criteria, setCriteria] = useState(item.criteria || ""),
    [rank, setRank] = useState(item.priority || "normal");
  const transition = async (action: string) => {
    const result = await run(
      () =>
        send(endpoint(pid, "mentor/" + item.id + "/transition"), {
          action,
          expected_stamp: item.stamp,
          expected_revision_id: item.current_revision_id || null,
          section_id: sid || null,
          resolution,
          criteria,
          priority: rank,
        }),
      action === "confirm" ? "已确认当前版本解决此意见" : "意见处理进度已更新",
    );
    if (result) onSaved();
  };
  return (
    <article className="wa-card">
      <div className="wa-line">
        <h3>{item.comment}</h3>
        <span
          className={"wa-pill " + (item.confirmation_current ? "success" : "")}
        >
          {item.status === "rechecked" && !item.confirmation_current
            ? "正文已更新，需复查"
            : statusLabels[item.status] || item.status}
        </span>
      </div>
      <div className="wa-form-grid">
        <label>
          关联章节
          <SectionSelect sections={sections} value={sid} onChange={setSid} />
        </label>
        <label>
          优先级
          <select value={rank} onChange={(e) => setRank(e.target.value)}>
            <option value="high">优先处理</option>
            <option value="normal">正常</option>
            <option value="low">稍后处理</option>
          </select>
        </label>
      </div>
      <label className="wa-form">
        验收条件
        <textarea
          maxLength={4000}
          value={criteria}
          onChange={(e) => setCriteria(e.target.value)}
          placeholder="明确修改到什么程度才算解决"
        />
      </label>
      <label className="wa-form">
        处理说明
        <textarea
          maxLength={4000}
          value={resolution}
          onChange={(e) => setResolution(e.target.value)}
          placeholder="说明修改位置、采用的依据和仍需核对之处"
        />
      </label>
      <details className="wa-diff">
        <summary>
          查看修改前后差异{item.changed ? " · 有新正文版本" : " · 尚无新版本"}
        </summary>
        {!item.baseline_available && (
          <p className="muted">
            尚无修改前正文，或该意见来自旧记录。先保存安排，之后的正文版本会用于对照。
          </p>
        )}
        <p>
          <small>
            修改前：{item.baseline_revision_id?.slice(0, 12) || "空正文"} →
            当前：{item.current_revision_id?.slice(0, 12) || "空正文"}
          </small>
        </p>
        <pre>{item.diff || "当前没有文本差异。"}</pre>
        {item.diff_truncated && (
          <p className="wa-warning">
            差异仅显示前300行，完整正文请打开章节核对。
          </p>
        )}
      </details>
      <div className="wa-toolbar">
        {item.source_file_id && (
          <Button
            onClick={() =>
              openLocation(pid, {
                page: "materials",
                fileId: item.source_file_id,
              })
            }
          >
            查看反馈原件
            {item.source_comment_id ? " · 批注 " + item.source_comment_id : ""}
          </Button>
        )}
        <Button disabled={busy} onClick={() => void transition("plan")}>
          <FilePenLine size={15} />
          保存修改安排
        </Button>
        {sid && (
          <Button
            onClick={() =>
              openLocation(pid, { page: "editor", sectionId: sid })
            }
          >
            打开章节修改
          </Button>
        )}
        <Button
          disabled={
            busy || !item.changed || !criteria.trim() || !resolution.trim()
          }
          onClick={() => void transition("ready")}
        >
          标记为修改待确认
        </Button>
        <Button
          variant="primary"
          disabled={
            busy ||
            item.status !== "candidate_ready" ||
            !criteria.trim() ||
            !resolution.trim()
          }
          onClick={() => void transition("confirm")}
        >
          <CheckCircle2 size={15} />
          核对并确认解决
        </Button>
        <Button disabled={busy} onClick={() => void transition("reopen")}>
          重新打开
        </Button>
        <Button
          disabled={busy || !resolution.trim()}
          onClick={() => void transition("dismiss")}
        >
          暂不处理
        </Button>
      </div>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </article>
  );
}
