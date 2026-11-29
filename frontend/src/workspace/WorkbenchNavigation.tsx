import { ChevronDown, LayoutDashboard } from "lucide-react";
import { useEffect, useState } from "react";
import { projectWorkspaces, workspaceForPage } from "./projectNavigation";
export default function WorkbenchNavigation({
  page,
  onNavigate,
}: {
  page: string;
  onNavigate: (page: string) => void;
}) {
  const [closed, setClosed] = useState<Record<string, boolean>>({});
  const activeGroup = workspaceForPage(page)?.id;
  useEffect(() => {
    if (activeGroup) setClosed((value) => ({ ...value, [activeGroup]: false }));
  }, [activeGroup]);
  return (
    <nav className="workbench-navigation" aria-label="项目功能导航">
      <div className="nav-section-label">项目</div>
      <button
        className={page === "overview" ? "active" : ""}
        aria-label="项目概览"
        aria-current={page === "overview" ? "page" : undefined}
        onClick={() => onNavigate("overview")}
      >
        <LayoutDashboard size={17} />
        <span>项目概览</span>
      </button>
      {projectWorkspaces.map((group) => (
        <section className="nav-section" key={group.id}>
          <button
            className="nav-section-toggle"
            aria-label={group.label}
            aria-expanded={!closed[group.id]}
            aria-controls={"nav-group-" + group.id}
            onClick={() =>
              setClosed((value) => ({ ...value, [group.id]: !value[group.id] }))
            }
          >
            <span>{group.label}</span>
            <ChevronDown size={13} />
          </button>
          <div id={"nav-group-" + group.id} hidden={!!closed[group.id]}>
            {group.pages.map((item) => (
              <button
                key={item.id}
                className={page === item.id ? "active" : ""}
                aria-label={item.title}
                aria-current={page === item.id ? "page" : undefined}
                title={item.title + "：" + item.description}
                onClick={() => onNavigate(item.id)}
              >
                <item.icon size={17} />
                <span>{item.title}</span>
              </button>
            ))}
          </div>
        </section>
      ))}
    </nav>
  );
}
