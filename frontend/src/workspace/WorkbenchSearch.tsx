import { useMemo, useState } from "react";
import { Search, ArrowUpRight, FileText } from "lucide-react";
import { useLoad } from "../core/useResource";
import { useApp } from "../core/WorkbenchContext";
import { Modal } from "../ui/WorkbenchControls";
import ResourceState from "../ui/ResourceState";
import { registeredPages } from "./pageRegistry";
import { navigateWorkspace } from "./WorkspaceContext";
import { navigateAfterSave } from "../editor/saveCoordinator";
import { parse } from "../core/presentation";
export default function WorkbenchSearch({ onClose }: { onClose: () => void }) {
  const { pid, setPage } = useApp();
  const [query, setQuery] = useState("");
  const sections = useLoad(pid ? "/projects/" + pid + "/sections" : null);
  const files = useLoad(pid ? "/projects/" + pid + "/files" : null);
  const references = useLoad(pid ? "/projects/" + pid + "/references" : null);
  const results = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    const matches = (text: string) => text.toLocaleLowerCase().includes(needle);
    return [
      ...registeredPages
        .filter((p) => matches(p.title + p.description + p.group))
        .map((p) => ({
          id: "page-" + p.id,
          title: p.title,
          detail: p.group + " · " + p.description,
          page: p.id,
          icon: p.icon,
          location: {},
        })),
      ...(needle
        ? (sections.data || [])
            .filter((s: any) => s.state !== "archived" && matches(s.title))
            .map((s: any) => ({
              id: "section-" + s.id,
              title: s.title,
              detail: "论文章节",
              page: "editor",
              icon: FileText,
              location: { sectionId: s.id },
            }))
        : []),
      ...(needle
        ? (files.data || [])
            .filter((s: any) => s.active && matches(s.name))
            .map((s: any) => ({
              id: "file-" + s.id,
              title: s.name,
              detail: "项目原件",
              page: "materials",
              icon: FileText,
              location: { fileId: s.id, view: "library" },
            }))
        : []),
      ...(needle
        ? (references.data || [])
            .filter((r: any) => matches(JSON.stringify(r.metadata || {})))
            .map((r: any) => ({
              id: "reference-" + r.id,
              title: parse(r.metadata).title || "未命名文献",
              detail: "文献书目",
              page: "references",
              icon: FileText,
              location: { view: "library", fileId: r.file_id || undefined },
            }))
        : []),
    ].slice(0, 40);
  }, [query, sections.data, files.data, references.data]);
  return (
    <Modal title="搜索页面与项目内容" onClose={onClose} wide>
      <div className="command-search">
        <Search size={19} />
        <input
          autoFocus
          aria-label="全局搜索关键词"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索页面、章节、资料名称或文献…"
        />
      </div>
      <p className="muted small">
        搜索范围：页面入口与当前项目目录；原文内容请进入资料库检索。
      </p>
      <ResourceState
        error={sections.error || files.error || references.error}
        onRetry={() => {
          sections.reload();
          files.reload();
          references.reload();
        }}
      />
      {(sections.loading || files.loading || references.loading) && (
        <p role="status" className="muted small">
          正在读取项目目录，页面入口可立即打开。
        </p>
      )}
      <div className="command-results" role="group" aria-label="搜索结果">
        {results.map((result) => (
          <button
            key={result.id}
            type="button"

            onClick={() =>
              navigateAfterSave(() => {
                if (pid)
                  navigateWorkspace(pid, {
                    page: result.page,
                    ...result.location,
                  });
                else setPage(result.page);
                onClose();
              })
            }
          >
            <result.icon size={18} />
            <span>
              <strong>{result.title}</strong>
              <small>{result.detail}</small>
            </span>
            <ArrowUpRight size={15} />
          </button>
        ))}
      </div>
      {!results.length && <p className="empty">没有匹配结果，请调整关键词。</p>}
    </Modal>
  );
}
