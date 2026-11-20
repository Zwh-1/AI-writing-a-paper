import { useLoad } from "../core/useResource";
import { Badge } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row } from "../core/presentation";

export default function ResearchMap() {
  const { pid, tick, setPage } = useApp();
  const { data } = useLoad("/projects/" + pid + "/research-map", tick);
  return (
    <section className="panel mb">
      <div className="section-heading">
        <h2>研究问题—章节—证据</h2>
        <span>在编辑器中关联原文与研究事实</span>
      </div>
      <p className="muted mb">
        {data?.research_question || "请先在研究简报中明确研究问题。"}
      </p>
      {data?.sections?.length ? (
        <table className="data-table">
          <thead>
            <tr>
              <th>章节</th>
              <th>有关联依据的段落</th>
              <th>原文 / 事实 / 产物</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {data.sections.map((s: Row) => (
              <tr key={s.section_id}>
                <td>
                  <button
                    className="text-button"
                    onClick={() => {
                      localStorage.setItem("paper_section", s.section_id);
                      setPage("editor");
                    }}
                  >
                    {s.title}
                  </button>
                </td>
                <td>{s.claim_count}</td>
                <td>
                  {s.source_ids.length} / {s.fact_ids.length} / {s.artifact_ids?.length ?? 0}
                </td>
                <td>
                  <Badge
                    value={
                      s.stale ? "待复查" : s.revision_id ? "已有正文" : "待写作"
                    }
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="muted">建立提纲后显示研究材料覆盖情况。</p>
      )}
    </section>
  );
}
