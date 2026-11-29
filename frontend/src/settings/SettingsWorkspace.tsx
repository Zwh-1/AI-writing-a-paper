import { useWorkspaceLocation } from "../workspace/WorkspaceContext";
import { useApp } from "../core/WorkbenchContext";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronRight, Search, type LucideIcon } from "lucide-react";
import "./settingsWorkspace.css";

export type SettingsSection = {
  id: string;
  label: string;
  description: string;
  keywords?: string;
  icon: LucideIcon;
  scope: string;
  content: ReactNode;
};

export default function SettingsWorkspace({
  sections,
  compact = false,
}: {
  sections: SettingsSection[];
  compact?: boolean;
}) {
  const { pid } = useApp();
  const workspace = useWorkspaceLocation(
    pid || "global",
    compact ? "models" : "settings",
  );
  const requested =
    workspace.location.view === "runtime"
      ? "documents"
      : workspace.location.view;
  const initial = sections.some((section) => section.id === requested)
    ? requested!
    : sections[0].id;
  const [active, setActive] = useState(initial);
  const [visited, setVisited] = useState([initial]);
  const [query, setQuery] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const current = sections.find((section) => section.id === active)!;
  const filtered = sections.filter((section) =>
    `${section.label} ${section.description} ${section.keywords || ""}`
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  function select(id: string) {
    setActive(id);
    workspace.update({ view: id });
    setVisited((previous) =>
      previous.includes(id) ? previous : [...previous, id],
    );
    requestAnimationFrame(() =>
      heading.current?.focus({ preventScroll: true }),
    );
  }
  useEffect(() => {
    if (requested && sections.some((section) => section.id === requested)) {
      setActive(requested);
      setVisited((previous) =>
        previous.includes(requested) ? previous : [...previous, requested],
      );
    }
  }, [requested]);
  return (
    <div
      className={`preferences-workspace${compact ? " preferences-models" : ""}`}
    >
      <aside className="preferences-nav">
        {!compact && (
          <label className="preferences-search">
            <Search size={16} />
            <input
              type="search"
              aria-label="查找设置分类"
              placeholder="查找设置"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        )}
        <nav aria-label={compact ? "接口类型" : "设置分类"}>
          {filtered.map((section) => (
            <button
              type="button"
              key={section.id}
              aria-current={active === section.id ? "page" : undefined}
              onClick={() => select(section.id)}
            >
              <section.icon size={18} />
              <span>
                <strong>{section.label}</strong>
                <small>{section.description}</small>
              </span>
              <ChevronRight size={14} />
            </button>
          ))}
        </nav>
        {!filtered.length && (
          <p className="muted preferences-empty">
            未找到分类，试试“密钥”“缓存”或“文档”。
          </p>
        )}
        {!compact && (
          <p className="preferences-nav-note">
            按用途调整设置。切换分类会保留本页已填写的内容。
          </p>
        )}
      </aside>
      <div className="preferences-body">
        <div className="preferences-section-heading">
          <div>
            <h2 ref={heading} tabIndex={-1}>
              {current.label}
            </h2>
            <p>{current.description}</p>
          </div>
          <span className="preferences-scope">{current.scope}</span>
        </div>
        {sections
          .filter((section) => visited.includes(section.id))
          .map((section) => (
            <div
              key={section.id}
              hidden={active !== section.id}
              className="preferences-section"
              aria-label={section.label}
            >
              {section.content}
            </div>
          ))}
      </div>
    </div>
  );
}
