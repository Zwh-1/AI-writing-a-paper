import { useLoad } from "../core/useResource";
import { Button } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, date } from "../core/presentation";
import { send } from "../client";

export default function ArchivedProjects({ showEmpty = false }: { showEmpty?: boolean }) {
  const { tick, act } = useApp();
  const { data } = useLoad("/projects?include_archived=true", tick);
  const archived = (data ?? []).filter((p: Row) => p.archived);
  return archived.length ? (
    <section className="panel mt">
      <div className="section-heading">
        <h2>已归档项目</h2>
        <span>资料与版本仍保留</span>
      </div>
      {archived.map((p: Row) => (
        <div className="export-row" key={p.id}>
          <div className="grow">
            <strong>{p.title}</strong>
            <small>{date(p.updated_at)}</small>
          </div>
          <Button
            onClick={() =>
              act(
                () => send("/projects/" + p.id, { archived: 0 }, "PATCH"),
                "项目已恢复到当前列表",
              )
            }
          >
            恢复项目
          </Button>
        </div>
      ))}
    </section>
  ) : showEmpty ? <section className="panel"><h2>已归档项目</h2><p className="muted">暂无归档项目。归档后的项目可以在这里恢复。</p></section> : null;
}
