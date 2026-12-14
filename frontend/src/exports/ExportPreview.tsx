import { useEffect, useMemo, useState } from "react";
import { useLoad } from "../core/useResource";
import { parse } from "../core/presentation";
import DocumentPreview from "../paper/DocumentPreview";
import ResourceState from "../ui/ResourceState";
import { apiUrl } from "../client";
import type { Row } from "../workspace/types";
export default function ExportPreview({
  pid,
  tick,
  format,
  exports,
}: {
  pid: string;
  tick: number;
  format: Row | null;
  exports: Row[];
}) {
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const [sid, setSid] = useState("");
  useEffect(() => {
    if (sections.data && !sections.data.some((s: Row) => s.id === sid))
      setSid(
        sections.data.find((s: Row) => s.current_revision_id)?.id ||
          sections.data[0]?.id ||
          "",
      );
  }, [sections.data, sid]);
  const content = useLoad(sid ? "/sections/" + sid + "/content" : null, tick);
  const figures = useLoad("/projects/" + pid + "/figure-index", tick),
    assets = useLoad("/projects/" + pid + "/artifacts", tick),
    live = useLoad("/projects/" + pid + "/writing-live", tick);
  const citations = useMemo(() => {
    const numbers: Record<string, number> = {};
    for (const section of live.data?.sections || [])
      for (const id of section.citation_ids || [])
        if (!numbers[id]) numbers[id] = Object.keys(numbers).length + 1;
    return numbers;
  }, [live.data]);
  const [selected,setSelected]=useState('');
  const versions=exports.filter(x=>x.artifacts?.some((a:Row)=>a.name==='论文.pdf'));
  const pdf=versions.find(x=>x.id===selected)?.artifacts?.find((a:Row)=>a.name==='论文.pdf');
  const config = format?.config;
  return (
    <section className="export-preview" aria-label="已保存正文预览">
      <div className="section-heading">
        <h2>正文结构预览</h2>
        {!!versions.length&&<select aria-label="选择已生成 PDF 的导出版本" value={selected} onChange={e=>setSelected(e.target.value)}><option value="">选择历史 PDF</option>{versions.map(x=><option key={x.id} value={x.id}>{x.id.slice(0,10)} · {x.created_at.slice(0,10)} · {x.status==='published'?'定稿':'复核稿'}</option>)}</select>}
        {pdf && (
          <a
            className="btn"
            href={apiUrl(pdf.download_url)}
            target="_blank"
            rel="noreferrer"
          >
            打开已生成 PDF
          </a>
        )}
      </div>
      <label className="field">
        <span>预览章节</span>
        <select
          aria-label="预览章节"
          value={sid}
          onChange={(e) => setSid(e.target.value)}
        >
          <option value="">选择章节</option>
          {sections.data
            ?.filter((s: Row) => s.state !== "archived")
            .map((s: Row) => (
              <option key={s.id} value={s.id}>
                {s.title}
              </option>
            ))}
        </select>
      </label>
      <p className="scope-note">
        显示已保存正文与当前版式参数。最终分页、目录和页眉请核对生成文件。
      </p>
      <ResourceState
        loading={
          (sections.loading && !sections.data) ||
          (!!sid && content.loading && !content.data)
        }
        error={
          sections.error ||
          content.error ||
          figures.error ||
          assets.error ||
          live.error
        }
        onRetry={() => {
          sections.reload();
          content.reload();
          figures.reload();
          assets.reload();
          live.reload();
        }}
      />
      {content.data?.section.id === sid && (
        <article
          className="export-paper"
          style={{
            fontFamily: config?.font || "SimSun,serif",
            fontSize: config?.font_size ? config.font_size + "pt" : undefined,
            lineHeight: config?.line_spacing_points
              ? config.line_spacing_points + "pt"
              : config?.line_spacing || 1.8,
          }}
        >
          <h2>{content.data.section.title}</h2>
          <DocumentPreview
            document={parse(content.data.document, {
              type: "doc",
              content: [],
            })}
            sectionId={sid}
            figures={figures.data?.figures || []}
            assets={assets.data || []}
            citations={citations}
          />
        </article>
      )}
      {sections.data && !sections.data.length && (
        <p className="empty-selection">
          建立章节并保存正文后，可在这里预览结构。
        </p>
      )}
    </section>
  );
}
