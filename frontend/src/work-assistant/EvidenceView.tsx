import { useEffect, useMemo, useState } from "react";
import { GitBranch, Search } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { useWorkspaceLocation } from "../workspace/WorkspaceContext";
import { Button, Empty } from "../ui/WorkbenchControls";
import {
  AssistantStatus,
  endpoint,
  openLocation,
  statusLabels,
  type Row,
} from "./shared";

const typeLabels: Record<string, string> = {
  section: "章节",
  claim: "论点",
  citation: "引用",
  source: "原文",
  evidence: "证据",
  file: "原件",
  reference: "书目",
  fact: "研究事实",
  asset: "研究产物",
  knowledge_unit: "原文单元",
  unit: "原文单元",
};
export default function EvidenceView() {
  const { pid, tick } = useApp();
  const workspace = useWorkspaceLocation(pid, "overview");
  const [sid, setSid] = useState(workspace.location.sectionId || ""),
    [fid, setFid] = useState(workspace.location.fileId || ""),
    [query, setQuery] = useState(""),
    [submitted, setSubmitted] = useState("");
  const [selected, setSelected] = useState(""),
    [limit, setLimit] = useState(100);
  useEffect(() => {
    setSid(workspace.location.sectionId || "");
    setFid(workspace.location.fileId || "");
  }, [workspace.location.sectionId, workspace.location.fileId]);
  const params = new URLSearchParams();
  if (sid) params.set("section_id", sid);
  if (fid) params.set("file_id", fid);
  if (submitted) params.set("query", submitted);
  const resource = useLoad(
    endpoint(pid, "evidence?" + params.toString()),
    tick,
  );
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const catalogue = useLoad(endpoint(pid, "catalogue"), tick);
  const nodes: Row[] = resource.data?.nodes || [],
    edges: Row[] = resource.data?.edges || [];
  const current = nodes.find((n) => n.id === selected);
  useEffect(() => {
    setSelected("");
    setLimit(100);
  }, [resource.data]);
  const related = current
    ? edges.filter((e) => e.from === current.id || e.to === current.id)
    : [];
  return (
    <div className="wa-stack">
      <div>
        <h3>从章节回到每一份依据</h3>
        <p className="muted">
          显示当前正文版本登记的引用、论点与依赖。关系表示来源连接，是否支持结论仍需对照原文核验。
        </p>
      </div>
      <form
        className="wa-toolbar"
        onSubmit={(e) => {
          e.preventDefault();
          setSubmitted(query.trim());
        }}
      >
        <select
          aria-label="按章节查看证据关系"
          value={sid}
          onChange={(e) => setSid(e.target.value)}
        >
          <option value="">全部章节</option>
          {(sections.data || []).map((s: Row) => (
            <option key={s.id} value={s.id}>
              {s.title}
            </option>
          ))}
        </select>
        <select
          aria-label="查看原件被哪些章节使用"
          value={fid}
          onChange={(e) => setFid(e.target.value)}
        >
          <option value="">全部原件</option>
          {(catalogue.data?.items || [])
            .filter((r: Row) => r.type === "file")
            .map((f: Row) => (
              <option key={f.id} value={f.id}>
                {f.title}
              </option>
            ))}
        </select>
        <label className="wa-search">
          <Search size={15} />
          <input
            value={query}
            maxLength={500}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索章节、论点或来源"
            aria-label="搜索证据关系"
          />
        </label>
        <Button type="submit">查找</Button>
        <Button
          onClick={() => {
            setSid("");
            setFid("");
            setQuery("");
            setSubmitted("");
          }}
        >
          清除筛选
        </Button>
      </form>
      <AssistantStatus resource={resource}>
        {!nodes.length ? (
          <Empty
            title="当前范围内还没有证据关系"
            detail="可在正文中插入引用，或在证据写作中登记并采用依据。"
          >
            <Button
              onClick={() => openLocation(pid, { page: "agent-writing" })}
            >
              打开证据写作
            </Button>
          </Empty>
        ) : (
          <>
            <section className="wa-card">
              <div className="wa-line">
                <h3>
                  <GitBranch size={18} />
                  证据关系导航
                </h3>
                <span>
                  {nodes.length} 个节点 · {edges.length} 条连接
                </span>
              </div>
              <EvidenceDiagram
                nodes={nodes}
                edges={edges}
                selected={selected}
                onSelect={setSelected}
              />
              <p className="muted">
                点击节点查看来源和连接。图中最多展示每列12个节点，完整结果可在下方列表选择。
              </p>
            </section>
            <div className="wa-evidence-layout">
              <section
                className="wa-card wa-node-list"
                aria-label="证据节点列表"
              >
                {nodes.slice(0, limit).map((n) => (
                  <button
                    className={selected === n.id ? "selected" : ""}
                    key={n.id}
                    onClick={() => setSelected(n.id)}
                  >
                    <span
                      className={
                        "wa-node-dot " + (n.state === "stale" ? "stale" : "")
                      }
                    />
                    <span>
                      <small>{typeLabels[n.type] || "来源"}</small>
                      <strong>{n.title}</strong>
                    </span>
                  </button>
                ))}
                {nodes.length > limit && (
                  <Button onClick={() => setLimit((v) => v + 100)}>
                    显示更多节点
                  </Button>
                )}
              </section>
              <section className="wa-card" aria-live="polite">
                {current ? (
                  <>
                    <span className="wa-eyebrow">
                      {typeLabels[current.type] || "来源"} ·{" "}
                      {statusLabels[current.state] || "待核对"}
                    </span>
                    <h3>{current.title}</h3>
                    {current.locator && (
                      <p className="wa-note">
                        {current.locator.path || ""}
                        {current.locator.page
                          ? " 第 " + current.locator.page + " 页"
                          : ""}
                        {current.locator.line_start
                          ? " 第 " +
                            current.locator.line_start +
                            "—" +
                            current.locator.line_end +
                            " 行"
                          : ""}
                      </p>
                    )}
                    {current.text && (
                      <blockquote className="wa-excerpt">
                        {current.text}
                      </blockquote>
                    )}
                    {current.location && (
                      <Button
                        onClick={() => openLocation(pid, current.location)}
                      >
                        打开对应位置
                      </Button>
                    )}
                    <h4>关联位置</h4>
                    {related.map((e: Row, i: number) => {
                      const other = nodes.find(
                        (n) => n.id === (e.from === current.id ? e.to : e.from),
                      );
                      return (
                        other && (
                          <button
                            className="wa-related"
                            key={i}
                            onClick={() => setSelected(other.id)}
                          >
                            <span>{e.relation}</span>
                            <strong>{other.title}</strong>
                          </button>
                        )
                      );
                    })}
                    {!related.length && <p>当前没有登记来源连接。</p>}
                  </>
                ) : (
                  <Empty
                    title="选择一个节点"
                    detail="查看它连接的章节、论点和原文。"
                  />
                )}
              </section>
            </div>
          </>
        )}
        {resource.data && !resource.data.complete && (
          <p role="status" className="wa-warning">
            当前关系较多，已达到本次展示上限。请选择一个章节或原件缩小范围。
          </p>
        )}
        {!!resource.data?.unlinked_sections.length && (
          <details className="wa-card">
            <summary>
              尚未登记来源关系的章节（{resource.data.unlinked_sections.length}）
            </summary>
            <p className="muted">
              此提示仅说明当前版本缺少登记关系，不判断该章节是否必须引用。
            </p>
            {resource.data.unlinked_sections.map((s: Row) => (
              <div className="wa-line" key={s.id}>
                <span>{s.title}</span>
                <Button
                  onClick={() =>
                    openLocation(pid, { page: "editor", sectionId: s.id })
                  }
                >
                  打开章节
                </Button>
              </div>
            ))}
          </details>
        )}
      </AssistantStatus>
    </div>
  );
}
function EvidenceDiagram({
  nodes,
  edges,
  selected,
  onSelect,
}: {
  nodes: Row[];
  edges: Row[];
  selected: string;
  onSelect: (id: string) => void;
}) {
  const layout = useMemo(() => {
    const columns = [
      nodes.filter((n) => n.type === "section"),
      nodes.filter((n) => ["claim", "citation"].includes(n.type)),
      nodes.filter((n) => !["section", "claim", "citation"].includes(n.type)),
    ];
    const positions: Record<string, { x: number; y: number; node: Row }> = {};
    columns.forEach((rows, col) =>
      rows.slice(0, 12).forEach((node, index) => {
        positions[node.id] = { x: 45 + col * 315, y: 55 + index * 60, node };
      }),
    );
    return {
      positions,
      height: Math.max(
        200,
        Math.min(12, Math.max(...columns.map((c) => c.length))) * 60 + 70,
      ),
    };
  }, [nodes]);
  return (
    <div className="wa-graph-scroll">
      <svg
        viewBox={"0 0 960 " + layout.height}
        className="wa-graph"
        role="img"
        aria-label="章节、论点和来源关系图"
      >
        <text x="45" y="22" className="wa-graph-label">
          章节
        </text>
        <text x="360" y="22" className="wa-graph-label">
          论点与引用
        </text>
        <text x="675" y="22" className="wa-graph-label">
          原文与证据
        </text>
        {edges.map((e, i) => {
          const a = layout.positions[e.from],
            b = layout.positions[e.to];
          return a && b ? (
            <path
              key={i}
              d={
                "M" +
                (a.x + 235) +
                "," +
                (a.y + 17) +
                " C" +
                (a.x + 275) +
                "," +
                (a.y + 17) +
                " " +
                (b.x - 40) +
                "," +
                (b.y + 17) +
                " " +
                b.x +
                "," +
                (b.y + 17)
              }
              className={
                selected && (e.from === selected || e.to === selected)
                  ? "active"
                  : ""
              }
            />
          ) : null;
        })}
        {Object.values(layout.positions).map(({ x, y, node }) => (
          <g
            key={node.id}
            transform={"translate(" + x + "," + y + ")"}
            role="button"
            tabIndex={0}
            aria-label={node.title}
            onClick={() => onSelect(node.id)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onSelect(node.id);
              }
            }}
            className={selected === node.id ? "selected" : ""}
          >
            <title>{node.title}</title>
            <rect width="235" height="38" rx="8" />
            <circle
              cx="14"
              cy="19"
              r="4"
              className={node.state === "stale" ? "stale" : ""}
            />
            <text x="26" y="24">
              {node.title.length > 16
                ? node.title.slice(0, 16) + "…"
                : node.title}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}
