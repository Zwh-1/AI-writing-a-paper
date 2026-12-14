import { useEffect, useRef, useState } from "react";
import { api, apiUrl, send } from "../client";
type Row = Record<string, any>;
export default function HistoricalVisualCheck({ pid, asset, sectionId }: { pid: string; asset: Row; sectionId?: string }) {
  const [versions, setVersions] = useState<Row[]>([]), [sections, setSections] = useState<Row[]>([]);
  const [version, setVersion] = useState(asset.asset_version_id || ""), [target, setTarget] = useState(sectionId || "");
  const [report, setReport] = useState<Row | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [confirmed, setConfirmed] = useState(false), [note, setNote] = useState("");
  const sequence = useRef(0);
  const visual = asset.kind === "figure" || asset.kind === "table";
  useEffect(() => {
    sequence.current++; let alive = true;
    setReport(null); setConfirmed(false); setNote(""); setError(""); setBusy(false);
    setVersion(asset.asset_version_id || "");
    if (!visual) return;
    Promise.all([api(`/projects/${pid}/asset-library/${asset.id}/versions`), api(`/projects/${pid}/sections`)])
      .then(([values, chapterRows]) => { if (!alive) return; setVersions(values); setSections(chapterRows); setVersion(asset.asset_version_id || values[0]?.id || ""); })
      .catch(failure => { if (alive) setError(failure.message); });
    return () => { alive = false; sequence.current++; };
  }, [pid, asset.id, asset.asset_version_id, visual]);
  useEffect(() => { sequence.current++; setBusy(false); setTarget(sectionId || ""); setReport(null); setConfirmed(false); }, [sectionId]);
  if (!visual) return null;
  const reset = () => { sequence.current++; setBusy(false); setReport(null); setConfirmed(false); setNote(""); setError(""); };
  async function execute(approve = false) {
    const request = ++sequence.current; setBusy(true); setError("");
    try {
      const value = await send(`/projects/${pid}/asset-library/${asset.id}/${approve ? "reuse-confirm" : "reuse-check"}`, {
        asset_version_id: version, section_id: target || undefined,
        ...(approve ? { fingerprint: report?.fingerprint, confirmed, note } : {}),
      });
      if (request === sequence.current) { setReport(value); setConfirmed(false); }
    } catch (failure) { if (request === sequence.current) { setError((failure as Error).message); if ((failure as Row).status === 409) setReport(null); } }
    finally { if (request === sequence.current) setBusy(false); }
  }
  return <section className="iv-checks" aria-label="历史图表复用检查">
    <h4>历史图表复用检查</h4>
    <p className="muted">按当前实际文件、来源和规则重新检查。本地检查不产生模型费用；图片文字、连线和图文含义仍需人工核对。</p>
    <div className="form-grid">
      <label className="field">检查固定版本<select aria-label="检查图表固定版本" value={version} disabled={busy} onChange={e => { reset(); setVersion(e.target.value); }}>
        {versions.map(row => <option key={row.id} value={row.id}>版本 {row.revision} · {row.name}</option>)}
      </select></label>
      <label className="field">复用目标章节<select aria-label="历史图表目标章节" value={target} disabled={busy} onChange={e => { reset(); setTarget(e.target.value); }}>
        <option value="">仅检查文件，尚未选择章节</option>
        {sections.filter(row => row.state !== "archived").map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
      </select></label>
    </div>
    {version && <details><summary>查看本次检查的固定版本</summary>
      {asset.kind === "figure" ? <img style={{ maxWidth: "100%", maxHeight: 420, objectFit: "contain" }} src={apiUrl(`/asset-versions/${version}/file`)} alt="所选历史图片固定版本" /> : <a className="btn" href={apiUrl(`/asset-versions/${version}/file`)} download>下载此版本表格原文件</a>}
    </details>}
    <button className="btn" disabled={busy || !version} onClick={() => void execute()}>检查历史图表 · 免费</button>
    {error && <p role="alert">{error}</p>}
    {report && <div role="status">
      <strong>{report.state === "failed" ? "复用检查未通过" : report.automatic_reuse_allowed ? "已检查并核对，可供自动写作复用" : "检查完成，仍需核对，不自动复用"}</strong>
      <ul>{report.checks.map((item: Row, index: number) => <li key={index}>{item.state === "pass" ? "通过" : item.state === "fail" ? "未通过" : "待核对"}：{item.message}</li>)}</ul>
      {report.state === "failed" ? <p role="alert">存在明确问题，不能采用；请修复或生成新版本后重新检查。</p> : <>
        <label className="field">人工核对依据<textarea aria-label="历史图表人工核对依据" value={note} maxLength={3000} disabled={busy} onChange={e => setNote(e.target.value)} placeholder="写明已核对的来源、字段/数值或图片文字连线，以及与目标章节的关系" /></label>
        <label><input type="checkbox" checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)} />已查看所选固定版本并核对当前来源和目标章节</label>
        <div><button className="btn" disabled={busy || !confirmed || note.trim().length < 6 || !target} onClick={() => void execute(true)}>记录本次人工核对</button></div>
      </>}
    </div>}
  </section>;
}
