import ChartTools from "./ChartTools";
import ResearchMap from "./ResearchMap";
import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { Button, Badge, Empty, Modal, Field, JsonDetail } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse, date, stateLabel, formValues } from "../core/presentation";
import AssetWorkspace from "../assets/AssetWorkspace";
import { useState } from "react";
import { BookOpen, PenLine, FlaskConical, Plus, Upload, FileText } from "lucide-react";
import { apiUrl, api, send } from "../client";

export default function Research() {
  const { pid, tick, act, setPage, refresh } = useApp();
  const { data: facts } = useLoad("/projects/" + pid + "/facts", tick),
    { data: artifacts } = useLoad("/projects/" + pid + "/artifacts", tick),
    { data: files } = useLoad("/projects/" + pid + "/files", tick),
    { data: writingLink } = useLoad("/projects/" + pid + "/writing-link", tick);
  const [editing, setEditing] = useState<Row | null>(null),
    [upload, setUpload] = useState(false),
    [analysis, setAnalysis] = useState(false);
  return (
    <>
      <PageTitle
        title="研究与成果"
        workspace="research"
        description="计划、实现与测量分别记录，每个结论都能回到对应材料。"
        actions={
          <>
            <ChartTools />
            <Button onClick={() => setPage("agent-writing")}><BookOpen size={15} />进入有据写作</Button>
            <Button onClick={() => setAnalysis(true)}>
              <FlaskConical size={15} />
              描述性统计
            </Button>
            <Button onClick={() => setUpload(true)}>
              <Upload size={15} />
              上传研究产物
            </Button>
            <Button variant="primary" onClick={() => setEditing({})}>
              <Plus size={15} />
              登记事实
            </Button>
          </>
        }
      />
      <ResearchMap />
      <AssetWorkspace key={pid} pid={pid}/>
      <section className="panel research-chain">
        <div className="section-heading"><h2>写作链路状态</h2><span>研究事实 → 章节任务 → 正文复核</span></div>
        <div className="research-chain-grid">
          <button onClick={() => setEditing({})}><FlaskConical size={18} /><strong>{facts?.length ?? 0} 项研究事实</strong><small>登记后可绑定到章节任务</small></button>
          <button onClick={() => setPage("agent-writing")}><BookOpen size={18} /><strong>{writingLink?.sections?.filter((s: Row) => s.contract_id).length ?? 0} 个章节任务</strong><small>发布目标、事实和证据</small></button>
          <button onClick={() => setPage("editor")}><PenLine size={18} /><strong>{writingLink?.sections?.filter((s: Row) => s.revision_id).length ?? 0} 个正文版本</strong><small>回到编辑器核对关联</small></button>
        </div>
      </section>
      <div className="panel">
        <div className="section-heading">
          <h2>研究事实与成果</h2>
          <span>事实变化后，相关章节提示复查</span>
        </div>
        {facts?.length ? (
          facts.map((f: Row) => (
            <div className="fact-row" key={f.id}>
              <div className="fact-icon">
                <FlaskConical size={19} />
              </div>
              <div className="grow">
                <h3>{f.label}</h3>
                <p>{f.statement}</p>
                <div className="inline">
                  <Badge value={f.status} />
                  <Badge value={f.verification} />
                  <small>
                    修订 {f.revision} · {date(f.updated_at)}
                  </small>
                </div>
                {!!writingLink?.facts?.find((item: Row) => item.id === f.id)?.used_by?.length && <small>已用于：{writingLink.facts.find((item: Row) => item.id === f.id).used_by.map((item: Row) => item.title).join("、")}</small>}
              </div>
              <div className="actions"><Button onClick={() => setEditing(f)}>编辑依据</Button><Button onClick={() => { const first = writingLink?.facts?.find((item: Row) => item.id === f.id)?.used_by?.[0]; if (first) { localStorage.setItem("paper_section", first.id); setPage("editor"); } else setPage("agent-writing"); }}>进入写作</Button></div>
            </div>
          ))
        ) : (
          <Empty
            title="记录你的实际工作"
            detail="登记已实现的模块、实验与测试记录，也可以先记录计划工作。"
          />
        )}
      </div>
      <section className="panel mt">
        <div className="section-heading">
          <h2>研究产物</h2>
          <span>图表、截图、数据和代码说明</span>
        </div>
        <div className="artifact-grid">
          {artifacts?.map((a: Row) => (
            <div className="artifact-card" key={a.id}>
              {a.kind === "figure" ? (
                <img alt={a.name} src={apiUrl("/images/" + a.sha256)} />
              ) : (
                <div className="artifact-placeholder">
                  <FileText size={28} />
                </div>
              )}
              <h4>{a.name}</h4>
              <small>
                {a.kind} · {date(a.created_at)}
              </small>
              {a.kind === "analysis" && (
                <details>
                  <summary>查看实际计算结果</summary>
                  <JsonDetail value={parse(a.metadata)} />
                </details>
              )}
            </div>
          ))}
        </div>
        {!artifacts?.length && <p className="muted">尚未上传研究产物。</p>}
      </section>
      {editing && (
        <Modal
          title={editing.id ? "修订研究事实" : "登记研究事实"}
          onClose={() => setEditing(null)}
        >
          <form
            onSubmit={async (e) => {
              const f = formValues(e);
              const d = await act(
                () =>
                  send(
                    editing.id
                      ? "/facts/" + editing.id
                      : "/projects/" + pid + "/facts",
                    {
                      ...f,
                      source_ids: f.source_ids
                        .split(/[,，\s]+/)
                        .filter(Boolean),
                      artifact_id: f.artifact_id || null,
                    },
                    editing.id ? "PATCH" : "POST",
                  ),
                "研究事实已保存",
              );
              if (d) setEditing(null);
            }}
          >
            <Field label="事实名称">
              <input
                name="label"
                required
                defaultValue={editing.label ?? ""}
                placeholder="例如：用户管理模块已经实现"
              />
            </Field>
            <Field label="具体内容与适用范围">
              <textarea
                name="statement"
                rows={4}
                required
                defaultValue={editing.statement ?? ""}
              />
            </Field>
            <div className="form-grid">
              <Field label="工作状态">
                <select
                  name="status"
                  defaultValue={editing.status ?? "planned"}
                >
                  {["planned", "implemented", "measured"].map((x) => (
                    <option key={x} value={x}>
                      {stateLabel[x]}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="核查状态">
                <select
                  name="verification"
                  defaultValue={editing.verification ?? "unverified"}
                >
                  <option value="unverified">待核实</option>
                  <option value="user_confirmed">用户确认</option>
                  <option value="artifact_linked">已关联材料</option>
                  <option value="independently_checked">已独立核对</option>
                </select>
              </Field>
            </div>
            <Field label="关联研究产物">
              <select
                name="artifact_id"
                defaultValue={editing.artifact_id ?? ""}
              >
                <option value="">暂未关联</option>
                {artifacts?.map((a: Row) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="原文来源 ID（可选）"
              hint="可从资料来源详情取得，多个用逗号分隔。"
            >
              <input
                name="source_ids"
                defaultValue={parse(editing.source_ids, []).join(",")}
              />
            </Field>
            <Button type="submit" variant="primary">
              保存事实
            </Button>
          </form>
        </Modal>
      )}
      {upload && (
        <Modal title="上传研究产物" onClose={() => setUpload(false)}>
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              const d = await act(
                () =>
                  api("/projects/" + pid + "/artifacts", {
                    method: "POST",
                    body: new FormData(e.currentTarget),
                  }),
                "研究产物已保存",
              );
              if (d) setUpload(false);
            }}
          >
            <Field label="原始文件">
              <input type="file" name="file" required />
            </Field>
            <Field label="产物类型">
              <select name="kind">
                <option value="figure">图表/实际截图</option>
                <option value="data">数据</option>
                <option value="test_record">测试记录</option>
                <option value="code">代码说明/快照</option>
                <option value="analysis">已有分析结果</option>
              </select>
            </Field>
            <Field label="模型使用范围">
              <select name="egress">
                <option value="selected_content">允许按任务使用选定内容</option>
                <option value="local_only">仅限本地，不发送模型</option>
              </select>
            </Field>
            <Button type="submit" variant="primary">
              上传保存
            </Button>
          </form>
        </Modal>
      )}
      {analysis && (
        <Modal title="执行描述性统计" onClose={() => setAnalysis(false)}>
          <p className="muted">
            对CSV/XLSX计算缺失情况及数值列的均值、标准差和分位数，保存输入版本和实际结果。
          </p>
          <form
            onSubmit={async (e) => {
              const d = await act(
                () => send("/projects/" + pid + "/analysis", formValues(e)),
                "统计结果已保存到研究产物",
              );
              if (d) setAnalysis(false);
            }}
          >
            <Field label="数据文件">
              <select name="file_id" required>
                <option value="">请选择</option>
                {files
                  ?.filter((f: Row) => [".csv", ".xlsx"].includes(f.extension))
                  .map((f: Row) => (
                    <option key={f.id} value={f.id}>
                      {f.name}
                    </option>
                  ))}
              </select>
            </Field>
            <Button type="submit" variant="primary">
              执行并保存
            </Button>
          </form>
        </Modal>
      )}
    </>
  );
}
