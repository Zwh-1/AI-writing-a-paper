import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { Button, Empty, Modal, Field } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, date, formValues } from "../core/presentation";
import { ExportActions, ExportFiles } from "./ExportArtifacts";
import ProductLink from "../products/ProductLink";
import { FormatPlans } from "../Completion";
import { useState } from "react";
import { ClipboardCheck, Download, FileText, FileUp, AlertTriangle, CheckCircle2, ArchiveRestore } from "lucide-react";
import { apiUrl, api, send } from "../client";

export default function Exports() {
  const { pid, tick, act } = useApp();
  const { data: format } = useLoad("/projects/" + pid + "/format", tick),
    { data: exports } = useLoad("/projects/" + pid + "/exports", tick),
    { data: backups } = useLoad("/backups", tick);
  const [editing, setEditing] = useState(false),
    [restored, setRestored] = useState<Row | null>(null);
  const [writingPolicy, setWritingPolicy] = useState("draft");
  return (
    <>
      <PageTitle
        title="排版与交付"
        workspace="exports"
        description="正文、引用、规则与格式一起冻结版本，在目标软件检查最终版面。"
        actions={
          <>
            <ProductLink pid={pid}/>
            <Button
              onClick={() =>
                act(
                  () => send("/backups", { project_id: pid }),
                  "正在创建一致性备份",
                )
              }
            >
              <ArchiveRestore size={15} />
              备份工作台
            </Button>
            <Button
              variant="primary"
              onClick={() =>
                act(
                  () =>
                    send("/projects/" + pid + "/exports", {
                      mode: writingPolicy,
                      pdf: true,
                    }),
                  "导出已排队，完成后可下载文件与报告",
                )
              }
            >
              <Download size={16} />
              导出论文与报告
            </Button>
          </>
        }
      />
      <label style={{display:"flex",alignItems:"center",gap:12,marginBottom:16}}>交付核验策略<select aria-label="交付核验策略" value={writingPolicy} onChange={e=>setWritingPolicy(e.target.value)}><option value="draft">草稿：保留并报告所有未决项</option><option value="strict">严格交付：检查当前依据、逐句核验与全文复核</option></select></label>
      <FormatPlans pid={pid} tick={tick} act={act} />
      <div className="two-col">
        <section className="panel">
          <div className="section-heading">
            <h2>排版配置</h2>
            <Button onClick={() => setEditing(true)}>调整格式</Button>
          </div>
          <dl className="format-list">
            <div>
              <dt>中文字体</dt>
              <dd>{format?.config.font}</dd>
            </div>
            <div>
              <dt>西文字体</dt>
              <dd>{format?.config.latin_font}</dd>
            </div>
            <div>
              <dt>字号 / 行距</dt>
              <dd>
                {format?.config.font_size} pt / {format?.config.line_spacing_points?`固定 ${format.config.line_spacing_points} 磅`:`${format?.config.line_spacing} 倍`}
              </dd>
            </div>
            <div>
              <dt>页面</dt>
              <dd>
                A4 · {format?.config.margin_top}/{format?.config.margin_bottom}/
                {format?.config.margin_left}/{format?.config.margin_right} mm
              </dd>
            </div>
            <div>
              <dt>模板</dt>
              <dd>
                {format?.template_sha256
                  ? "用户 DOCX 模板（待验收）"
                  : "内置基础模板（非学校认证）"}
              </dd>
            </div>
            <div>
              <dt>PDF 渲染组件</dt>
              <dd>
                {format?.renderer_available ? "可用" : "未检测到，DOCX仍可导出"}
              </dd>
            </div>
          </dl>
          <label className="btn upload-label">
            <FileUp size={15} />
            上传学校 DOCX 模板
            <input
              hidden
              type="file"
              accept=".docx"
              onChange={(e) => {
                if (e.target.files?.[0]) {
                  const f = new FormData();
                  f.append("file", e.target.files[0]);
                  act(
                    () =>
                      api("/projects/" + pid + "/template", {
                        method: "POST",
                        body: f,
                      }),
                    "模板已保存，请导出样本验收",
                  );
                }
              }}
            />
          </label>
        </section>
        <section className="panel">
          <div className="section-heading">
            <h2>交付前核对</h2>
            <ClipboardCheck size={18} />
          </div>
          <ul className="checklist">
            <li>
              <CheckCircle2 size={17} />
              确认本次规则包与版本
            </li>
            <li>
              <CheckCircle2 size={17} />
              核对研究结果及引用原文
            </li>
            <li>
              <CheckCircle2 size={17} />
              处理待补内容和导师意见
            </li>
            <li>
              <CheckCircle2 size={17} />
              在目标软件更新目录与页码
            </li>
            <li>
              <CheckCircle2 size={17} />
              逐页检查图表、分页和字体
            </li>
          </ul>
          <div className="notice compact">
            <AlertTriangle size={17} />
            <p>导出成功表示文件生成成功，报告会保留尚未人工验收的状态。</p>
          </div>
        </section>
      </div>
      <ExportActions pid={pid} mode={writingPolicy} />
      <section className="panel mt">
        <div className="section-heading">
          <h2>导出历史</h2>
          <span>每次导出保留独立快照</span>
        </div>
        {exports?.map((x: Row) => (
          <div className="export-row" key={x.id}>
            <div className="file-icon">
              <FileText size={21} />
            </div>
            <div className="grow">
              <h3>论文交付快照</h3>
              <small>
                {date(x.created_at)} · {x.id.slice(0, 10)}…
              </small>
            </div>
            <ExportFiles item={x} />
          </div>
        ))}
        {!exports?.length && (
          <Empty
            title="尚无导出快照"
            detail="可以先导出草稿，未解决问题会出现在随附报告中。"
          />
        )}
      </section>
      <section className="panel mt">
        <div className="section-heading">
          <h2>备份与恢复</h2>
          <label className="btn upload-label">
            <ArchiveRestore size={15} />
            恢复隔离副本
            <input
              hidden
              type="file"
              accept=".zip"
              onChange={async (e) => {
                if (e.target.files?.[0]) {
                  const f = new FormData();
                  f.append("file", e.target.files[0]);
                  const d = await act(
                    () => api("/backups/restore", { method: "POST", body: f }),
                    "备份已校验并恢复到隔离目录",
                  );
                  if (d) setRestored(d);
                }
              }}
            />
          </label>
        </div>
        {backups?.map((b: Row) => (
          <div className="export-row" key={b.id}>
            <ArchiveRestore size={19} />
            <div className="grow">
              <strong>工作台一致性备份</strong>
              <small>{date(b.created_at)} · 不含 API key</small>
            </div>
            <a className="btn" href={apiUrl("/backups/" + b.id + "/download")}>
              下载备份
            </a>
          </div>
        ))}
        {!backups?.length && (
          <p className="muted">
            暂无备份。备份包含所有项目、资料及版本，不包含密钥。
          </p>
        )}
        {restored && (
          <div className="success-box">
            <div>
              <p>{restored.message}</p>
              <code>{restored.restored_data_directory}</code>
            </div>
          </div>
        )}
      </section>
      {editing && (
        <Modal title="论文格式配置" wide onClose={() => setEditing(false)}>
          <form
            onSubmit={async (e) => {
              const f = formValues(e);
              const cfg: Row = {};
              for (const [k, v] of Object.entries(f))
                cfg[k] = ["font", "latin_font", "heading_font","alignment"].includes(k)
                  ? v
                  : Number(v);
              cfg.reference_superscript = f.reference_superscript==="on";
              const d = await act(
                () => send("/projects/" + pid + "/format", cfg, "PUT"),
                "格式配置已保存",
              );
              if (d) setEditing(false);
            }}
          >
            <div className="form-grid">
              {[
                ["中文字体", "font"],
                ["西文字体", "latin_font"],
                ["标题字体", "heading_font"],
                ["字号pt", "font_size"],
                ["行距倍数（未启用固定行距时使用）", "line_spacing"],
                ["固定行距（磅；0 为不启用）", "line_spacing_points"],
                ["首行缩进字符", "first_line_chars"],
                ["上边距mm", "margin_top"],
                ["下边距mm", "margin_bottom"],
                ["左边距mm", "margin_left"],
                ["右边距mm", "margin_right"],
              ].map(([label, key]) => (
                <Field key={key} label={label}>
                  <input
                    name={key}
                    type={
                      ["font", "latin_font", "heading_font"].includes(key)
                        ? "text"
                        : "number"
                    }
                    step="0.1"
                    defaultValue={format?.config[key]??""}
                  />
                </Field>
              ))}
              <Field label="段落对齐"><select name="alignment" defaultValue={format?.config.alignment??"justify"}><option value="justify">两端对齐</option><option value="left">左对齐</option><option value="center">居中</option><option value="right">右对齐</option></select></Field>
              <label className="checkbox"><input type="checkbox" name="reference_superscript" defaultChecked={format?.config.reference_superscript??true}/>文献编号使用上标</label>
            </div>
            <Button type="submit" variant="primary">
              保存格式
            </Button>
          </form>
        </Modal>
      )}
    </>
  );
}
