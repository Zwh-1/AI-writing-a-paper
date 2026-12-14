import { useEffect, useRef, useState } from "react";
import { Download, FileText, Upload, X } from "lucide-react";
import { api, apiUrl, send } from "../api/client";
import "./paperFrontmatter.css";

type Kind = "cover" | "declaration";
type Original = { uploaded_at: string; name: string; sha256: string; size: number; sections: number };
type Policy = {
  cover_enabled: boolean;
  declaration_enabled: boolean;
  cover: Original | null;
  declaration: Original | null;
};
const labels: Record<Kind, string> = { cover: "封面", declaration: "声明" };

export default function PaperFrontmatter({ pid, tick, onChanged, settings = false }: {
  pid: string; tick: number; onChanged: () => void; settings?: boolean;
}) {
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [busy, setBusy] = useState<Kind | null>(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const readVersion = useRef(0);
  const path = `/projects/${pid}/frontmatter`;
  useEffect(() => {
    const controller = new AbortController();
    const version = ++readVersion.current;
    setError("");
    api(path, { signal: controller.signal }).then(value => {
      if (version === readVersion.current) setPolicy(value);
    }).catch((e: Error) => {
      if (!controller.signal.aborted && version === readVersion.current) setError(e.message);
    });
    return () => controller.abort();
  }, [path, tick, reload]);

  async function change(kind: Kind, operation: () => Promise<Policy>, pending?: Partial<Policy>) {
    ++readVersion.current;
    const previous = policy;
    if (pending) setPolicy(current => current ? { ...current, ...pending } : current);
    setBusy(kind); setError("");
    try { setPolicy(await operation()); onChanged(); }
    catch (e) { if (pending) setPolicy(previous); setError(e instanceof Error ? e.message : "保存失败，请重试"); }
    finally { setBusy(null); }
  }

  return <section className="panel paper-frontmatter" aria-label={settings ? "封面与声明设置" : "封面与声明上传"}>
    <div className="section-heading"><div><h2>封面与声明</h2><p className="muted">{settings
      ? "分别决定论文导出时是否包含封面和声明，修改后自动保存。"
      : "可分别上传学校要求的 DOCX 原件，导出时按封面、声明、正文的顺序合并。"}</p></div><FileText size={20} /></div>
    {error && <div role="alert" className="paper-frontmatter-error">{error}<button type="button" className="text-button" onClick={() => setReload(x => x + 1)}>重新加载</button></div>}
    {!policy ? <p role="status">{error ? "暂时无法读取封面与声明配置。" : "正在加载封面与声明…"}</p> : <div className="paper-frontmatter-grid">
      {(["cover", "declaration"] as Kind[]).map(kind => {
        const original = policy[kind];
        const enabled = policy[`${kind}_enabled`];
        return <div className="paper-frontmatter-item" key={kind}>
          <div className="paper-frontmatter-top"><h3>{labels[kind]}</h3><span className="muted">{enabled ? "导出包含" : "已关闭"}</span></div>
          <p className="paper-frontmatter-name" title={original?.name}>{original?.name || (kind === "cover" ? "使用研究简报自动生成封面" : "尚未上传声明")}</p>
          {settings ? <label className="paper-frontmatter-toggle"><input type="checkbox" checked={enabled} disabled={!!busy}
            onChange={event => { const patch = { [`${kind}_enabled`]: event.target.checked }; void change(kind, () => send(path, patch, "PATCH"), patch); }} />导出时包含{labels[kind]}</label>
            : <div className="paper-frontmatter-actions">
              <label className={`btn upload-label${busy ? " disabled" : ""}`}><Upload size={15} />{busy === kind ? "正在保存…" : original ? `替换${labels[kind]}` : `上传${labels[kind]}`}
                <input type="file" accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document" aria-label={`上传${labels[kind]} DOCX`} disabled={!!busy}
                  onChange={event => {
                    const file = event.target.files?.[0]; event.target.value = "";
                    if (!file) return;
                    if (!file.name.toLowerCase().endsWith(".docx") || file.size > 20 * 1024 * 1024) { setError("请选择不超过 20 MB 的 DOCX 文件"); return; }
                    const form = new FormData(); form.append("file", file);
                    void change(kind, () => api(`${path}/${kind}`, { method: "POST", body: form }));
                  }} />
              </label>
              {original && <><a className="btn" href={apiUrl(`${path}/${kind}/download`)} aria-label={`下载${labels[kind]}原件`}><Download size={15} />原件</a>
                <button type="button" className="btn" disabled={!!busy} aria-label={`移除${labels[kind]}`} onClick={() => void change(kind, () => api(`${path}/${kind}`, { method: "DELETE" }))}><X size={15} />移除</button></>}
            </div>}
          <VersionPicker key={`${path}/${kind}/${original?.sha256}/${reload}`} path={`${path}/${kind}`} original={original} busy={!!busy}
            select={sha => change(kind, () => send(`${path}/${kind}/versions/${sha}/select`, {expected_sha256: original?.sha256 ?? null}))} />
          {kind === "declaration" && enabled && !original && <p className="paper-frontmatter-error">请先在首页上传声明，或关闭此项后导出。</p>}
          {original && !enabled && <p className="muted">原件已保留，重新启用后参与导出。</p>}
        </div>;
      })}
    </div>}
    <p className="muted paper-frontmatter-help">{settings ? "独立文件请在项目首页上传。完整模板模式沿用模板中的封面和声明。" : "每份文件不超过 20 MB。上传后自动启用，可在「设置 → 封面与声明」分别关闭。请上传仅含对应页面的文件。"}</p>
  </section>;
}

function VersionPicker({path, original, busy, select}: {path:string; original:Original|null; busy:boolean; select:(sha:string)=>void}) {
  const [versions,setVersions] = useState<Original[]>([]);
  const [image,setImage] = useState("");
  const [error,setError] = useState("");
  return <details onToggle={e=>{if(e.currentTarget.open) api(path+"/versions").then(setVersions).catch(err=>setError(err.message));}}>
    <summary>原件版本与首页预览 {original?.sha256.slice(0, 10)}</summary>
    {error && <p role="alert">{error}</p>}
    {!versions.length && <small>暂无可选原件</small>}
    {versions.map(v=>{const base=`${path}/versions/${v.sha256}`;return <div key={v.sha256} style={{overflowWrap:"anywhere"}}>
      <p>{v.name} · {v.uploaded_at} · {v.sections} 节</p><small>SHA-256 {v.sha256}</small>
      <div className="paper-frontmatter-actions">
        <button type="button" className="btn" onClick={()=>{setError("");setImage(image===base?"":base)}}>{image===base?"收起":"首页预览"}</button>
        <a className="btn" href={apiUrl(base+"/download")}>下载此版</a>
        {original?.sha256===v.sha256?<strong>当前版本</strong>:<button type="button" className="btn" disabled={busy} onClick={()=>select(v.sha256)}>选用此版</button>}
      </div>
      {image===base && <img style={{maxWidth:"100%"}} alt={v.name+" 首页"} src={apiUrl(base+"/preview")} onError={()=>setError("无法渲染首页，请下载原件核对。")}/>}
    </div>})}
  </details>;
}
