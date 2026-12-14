import katex from "katex";
import { apiUrl } from "../client";
import type { ReactNode } from "react";
import "./documentPreview.css";
type Row = Record<string, any>;
export default function DocumentPreview({
  document,
  sectionId,
  figures = [],
  assets = [],
  citations = {},
  onInspect,
}: {
  document: Row;
  sectionId: string;
  figures?: Row[];
  assets?: Row[];
  citations?: Record<string, number>;
  onInspect?: (node: Row) => void;
}) {
  const label = (attrs: Row) => {
    const matches = figures.filter(
      (r) =>
        r.node_id === attrs.targetId &&
        (!attrs.targetSectionId || r.section_id === attrs.targetSectionId),
    );
    return matches.length === 1 ? matches[0].label : "【图表引用待核对】";
  };
  const render = (node: Row, key: string): ReactNode => {
    const a = node.attrs ?? {},
      children = (node.content ?? []).map((c: Row, i: number) =>
        render(c, `${key}-${i}`),
      );
    if (node.type === "text") {
      let text: ReactNode = node.text ?? "";
      for (const mark of node.marks ?? []) {
        if (mark.type === "code") text = <code>{text}</code>;
        if (mark.type === "strike") text = <s>{text}</s>;
        if (mark.type === "bold") text = <strong>{text}</strong>;
        if (mark.type === "italic") text = <em>{text}</em>;
        if (mark.type === "underline") text = <u>{text}</u>;
        if (mark.type === "superscript") text = <sup>{text}</sup>;
        if (mark.type === "subscript") text = <sub>{text}</sub>;
      }
      return <span key={key}>{text}</span>;
    }
    if (node.type === "citation")
      return (
        <sup key={key}>
          {onInspect ? (
            <button className="text-button" onClick={() => onInspect(node)}>
              [{citations[a.citationId] ?? "引用待核对"}]
            </button>
          ) : (
            `[${citations[a.citationId] ?? "引用待核对"}]`
          )}
        </sup>
      );
    if (node.type === "crossReference")
      return onInspect ? (
        <button
          key={key}
          className="text-button"
          onClick={() => onInspect(node)}
        >
          {label(a)}
        </button>
      ) : (
        <span key={key} className="preview-crossref">
          {label(a)}
        </span>
      );
    if (node.type === "hardBreak") return <br key={key} />;
    if (node.type === "paragraph")
      return <p key={key}>{children.length ? children : <br />}</p>;
    if (node.type === "heading") return <h4 key={key}>{children}</h4>;
    if (node.type === "blockquote")
      return <blockquote key={key}>{children}</blockquote>;
    if (node.type === "bulletList") return <ul key={key}>{children}</ul>;
    if (node.type === "orderedList")
      return (
        <ol key={key} start={a.start}>
          {children}
        </ol>
      );
    if (node.type === "listItem") return <li key={key}>{children}</li>;
    if (node.type === "tableRow") return <tr key={key}>{children}</tr>;
    if (node.type === "tableCell")
      return (
        <td key={key} colSpan={a.colspan} rowSpan={a.rowspan}>
          {children}
        </td>
      );
    if (node.type === "tableHeader")
      return (
        <th key={key} colSpan={a.colspan} rowSpan={a.rowspan}>
          {children}
        </th>
      );
    if (node.type === "table") {
      const source = node.content ?? [];
      let headerCount = 0;
      for (const item of source) {
        if (
          !item.content?.length ||
          !item.content.every((cell: Row) => cell.type === "tableHeader")
        )
          break;
        headerCount++;
      }
      const row = figures.find(
        (r) => r.section_id === sectionId && r.node_id === a.nodeId,
      );
      return (
        <div data-preview-target={a.nodeId} className="preview-table" key={key}>
          <table data-table-style={a.tableStyle || "three-line"}>
            <caption>
              {row?.label} {a.caption || "【表题待补】"}
            </caption>
            <thead>{children.slice(0, headerCount)}</thead>
            <tbody>{children.slice(headerCount)}</tbody>
          </table>
          {a.note && <p className="preview-note">注：{a.note}</p>}
        </div>
      );
    }
    if (node.type === "figure") {
      const asset = assets.find((r) => r.id === a.artifactId),
        row = figures.find(
          (r) => r.section_id === sectionId && r.node_id === a.nodeId,
        );
      return (
        <figure data-preview-target={a.nodeId} key={key}>
          {asset?.sha256 ? (
            <img
              alt={a.caption || asset.name}
              src={apiUrl(`/images/${asset.sha256}`)}
            />
          ) : (
            <p>【图片资源待核对】</p>
          )}
          <figcaption>
            {row?.label} {a.caption || asset?.name}
          </figcaption>
        </figure>
      );
    }
    if (node.type === "codeBlock")
      return (
        <pre key={key}>
          <code>{children}</code>
        </pre>
      );
    if (node.type === "formula" || node.type === "inlineFormula") {
      const displayMode = node.type === "formula",
        Tag = displayMode ? "div" : "span",
        value = a.latex || a.expression;
      if (!value) return <Tag key={key}>〔原生公式，见 Word〕</Tag>;
      try {
        return (
          <Tag
            key={key}
            className={displayMode ? "preview-formula" : ""}
            dangerouslySetInnerHTML={{
              __html: katex.renderToString(value, {
                displayMode,
                trust: false,
                throwOnError: true,
                maxExpand: 500,
                maxSize: 20,
              }),
            }}
          />
        );
      } catch {
        return (
          <Tag key={key} role="alert">
            公式待核对 {value}
          </Tag>
        );
      }
    }
    if (node.type === "footnote")
      return (
        <sup title={a.noteText} key={key}>
          〔注〕
        </sup>
      );
    return <div key={key}>{children}</div>;
  };
  return <div className="document-preview">{render(document, "root")}</div>;
}
