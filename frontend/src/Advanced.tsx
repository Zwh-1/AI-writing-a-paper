import {useApp} from './core/WorkbenchContext';
import SectionTabs from "./ui/SectionTabs";
import ResourceState from "./ui/ResourceState";
import { PageTitle } from "./ui/PageTitle";
import { useEffect, useState, type ReactNode } from "react";
import { apiUrl, api, send } from "./client";
import katex from "katex";
import "katex/dist/katex.min.css";
type Row = Record<string, any>;
const labels = [
  "检索评测",
  "文档处理",
  "统计取证",
  "公式文档",
  "流式恢复",
  "协作同步",
];
const toolDescriptions = [
  "关键词、向量与重排；评估实际召回效果。",
  "原版式整页、跨页续表与复杂对象提取。",
  "真实数据统计、系统截图与HTTP请求记录。",
  "公式结构与保真文档的读取、转换和恢复。",
  "已接收输出、任务检查点与中断恢复。",
  "协作权限、知识包、冲突处理与云同步。",
];
function FormulaPreview({ value }: { value: string }) {
  try {
    return (
      <div
        className="formula-preview"
        dangerouslySetInnerHTML={{
          __html: katex.renderToString(value, {
            throwOnError: false,
            trust: false,
            displayMode: true,
          }),
        }}
      />
    );
  } catch {
    return <pre>{value}</pre>;
  }
}
export function StreamPreview({ taskId }: { taskId: string }) {
  const {act}=useApp();
  const [state, setState] = useState<Row>({ chunks: [] }),
    [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    let rows: Row[] = [];
    let cursor = 0, run = '', timer:number|undefined;
    setState({chunks:[]});
    const poll = async () => {
      try {
        let r = await api("/tasks/" + taskId + "/stream?after=" + cursor);
        if (!alive) return;
        if(r.run_id!==run){
          if(cursor&&r.run_id)r=await api('/tasks/'+taskId+'/stream?after=0&run_id='+encodeURIComponent(r.run_id));
          if(!alive)return;
          run=r.run_id;cursor=0;rows=[];
        }
        setError('');
        for (const c of r.chunks) {
          if (c.seq > cursor) {
            rows.push(c);
            cursor = c.seq;
          }
        }
        setState({ ...r, chunks: [...rows] });
      } catch (e) {
        if (alive) setError((e as Error).message);
      }finally{if(alive)timer=window.setTimeout(poll,800);}
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [taskId]);
  return (
    <section className="stream-preview" aria-label="上游实时输出">
      <p>
        已到达片段 {state.chunks.length} · {state.status || "等待请求"}
        。中断片段保留在本机，尚未进入正文。
      </p>
      {error && <p role="alert">{error}</p>}
      <pre>
        {state.chunks.map((c: Row) => c.text).join("") ||
          "等待服务方发送真实文本增量…"}
      </pre>
      {state.run_id && (
        <a
          className="btn"
          href={apiUrl("/streams/" + state.run_id + "/text")}
          download
        >
          下载当前已接收文本
        </a>
      )}
      {state.run_id&&<button className="btn" disabled={!state.chunks.length} onClick={()=>act(()=>send('/tasks/'+taskId+'/recover-stream?run_id='+encodeURIComponent(state.run_id),{}))}>将已到达片段另存为待审阅草稿资料</button>}
    </section>
  );
}
function ContinuedTable({
  pid,
  runId,
  index,
  candidate,
  onDone,
}: {
  pid: string;
  runId: string;
  index: number;
  candidate: Row;
  onDone: (value: Row) => void;
}) {
  const [rows, setRows] = useState<string[][]>(
      (candidate.merged_rows || []).map((r: Row[]) =>
        r.map((c) => c.text || ""),
      ),
    ),
    [note, setNote] = useState(""),
    [ack, setAck] = useState(false),
    [error, setError] = useState("");
  return (
    <details>
      <summary>
        核对第{candidate.from_page}、{candidate.to_page}页续表
      </summary>
      <div style={{ overflow: "auto", maxHeight: 320 }}>
        <table>
          {rows.map((r, i) => (
            <tbody key={i}>
              <tr>
                {r.map((v, j) => (
                  <td key={j}>
                    <input
                      aria-label={`续表行${i + 1}列${j + 1}`}
                      value={v}
                      onChange={(e) =>
                        setRows(
                          rows.map((row, k) =>
                            k === i
                              ? row.map((x, l) =>
                                  l === j ? e.target.value : x,
                                )
                              : row,
                          ),
                        )
                      }
                    />
                  </td>
                ))}
              </tr>
            </tbody>
          ))}
        </table>
      </div>
      <label>
        人工核对说明
        <input value={note} onChange={(e) => setNote(e.target.value)} />
      </label>
      <label>
        <input
          type="checkbox"
          checked={ack}
          onChange={(e) => setAck(e.target.checked)}
        />
        我已对照原页核对表头、数字与合并方式
      </label>
      {error && <p role="alert">{error}</p>}
      <button
        className="btn"
        disabled={!ack || !note}
        onClick={async () => {
          try {
            onDone(
              await send(
                "/projects/" +
                  pid +
                  "/continued-tables/" +
                  runId +
                  "/" +
                  index +
                  "/confirm",
                { rows, note, acknowledge: true },
              ),
            );
          } catch (e) {
            setError((e as Error).message);
          }
        }}
      >
        保存已核对表格与CSV
      </button>
    </details>
  );
}
export default function AdvancedPage({
  pid,
  tick,
  onProjectImported,
  navigation,
}: {
  pid: string;
  tick: number;
  onProjectImported?: (id: string) => void;
  navigation?: ReactNode;
}) {
  const [loadPending, setLoadPending] = useState(true);
  const [tab, setTab] = useState(0),
    [caps, setCaps] = useState<Row>({}),
    [cfg, setCfg] = useState<Row | null>(null),
    [files, setFiles] = useState<Row[]>([]),
    [sections, setSections] = useState<Row[]>([]),
    [runs, setRuns] = useState<Row[]>([]),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [error, setError] = useState(""),
    [result, setResult] = useState<Row | null>(null),
    [task, setTask] = useState<Row | null>(null);
  const [query, setQuery] = useState(""),
    [cases, setCases] = useState("[]"),
    [fid, setFid] = useState(""),
    [pages, setPages] = useState<Row[]>([]),
    [page, setPage] = useState(""),
    [layout, setLayout] = useState<Row | null>(null),
    [officeImage, setOfficeImage] = useState(""),
    [expectedStatus, setExpectedStatus] = useState(200),
    [expectedText, setExpectedText] = useState(""),
    [method, setMethod] = useState("welch_t"),
    [columns, setColumns] = useState(""),
    [missing, setMissing] = useState("reject"),
    [url, setUrl] = useState("http://127.0.0.1:3000"),
    [code, setCode] = useState("print(sum([1, 2, 3]))"),
    [latex, setLatex] = useState("\\frac{a+b}{\\sqrt{c}}"),
    [note, setNote] = useState(""),
    [sid, setSid] = useState(""),
    [doc, setDoc] = useState<Row | null>(null),
    [edits, setEdits] = useState<Record<string, string>>({}),
    [streamTask, setStreamTask] = useState(""),
    [calls, setCalls] = useState<Row[]>([]),
    [template, setTemplate] = useState<Row>({}),
    [citationStyle, setCitationStyle] = useState("numeric"),
    [preserve, setPreserve] = useState(false),
    [sharing, setSharing] = useState(false),
    [cloudUrl, setCloudUrl] = useState(""),
    [cloudUser, setCloudUser] = useState(""),
    [cloudPassword, setCloudPassword] = useState(""),
    [syncPassword, setSyncPassword] = useState(""),
    [etag, setEtag] = useState(""),
    [pending, setPending] = useState(""),
    [conflicts, setConflicts] = useState<Row[]>([]),
    [recordConflicts, setRecordConflicts] = useState<Row[]>([]),
    [adminName, setAdminName] = useState(""),
    [adminPassword, setAdminPassword] = useState("");
  const base = "/projects/" + pid;
  const load = async () => {
    setLoadPending(true);
    try {
      const paths = [
        "/advanced/capabilities",
        base + "/advanced",
        base + "/files",
        base + "/sections",
        base + "/advanced/runs",
        base + "/usage",
        base + "/format",
        base + "/sync/conflicts",
        base + "/sync/record-conflicts",
      ];
      const values = await Promise.allSettled(paths.map((path) => api(path)));
      const good = (index: number) =>
        values[index].status === "fulfilled"
          ? (values[index] as PromiseFulfilledResult<any>).value
          : undefined;
      const a = good(0),
        c = good(1),
        f = good(2),
        s = good(3),
        r = good(4),
        u = good(5),
        t = good(6),
        x = good(7),
        records = good(8);
      if (a) setCaps(a);
      if (f) setFiles(f);
      if (s) {
        setSections(s);
        if (!sid && s.length) setSid(s[0].id);
      }
      if (r) setRuns(r);
      if (u) setCalls(u);
      if (t) setTemplate(t);
      if (x) setConflicts(x);
      if (records) setRecordConflicts(records);
      if (!c) {
        setCfg(null);
        throw new Error(
          values[1].status === "rejected"
            ? String(
                (values[1] as PromiseRejectedResult).reason?.message ||
                  "研究工具配置读取失败",
              )
            : "研究工具配置尚未就绪",
        );
      }
      setCfg(c);
      setSharing(c.sharing);
      const failed = values.flatMap((value, index) =>
        value.status === "rejected" ? [paths[index]] : [],
      );
      setError(
        failed.length
          ? "部分工具资料未能读取，可重新读取：" + failed.join("、")
          : "",
      );
    } finally {
      setLoadPending(false);
    }
  };

  useEffect(() => {
    let alive = true;
    load().catch((e) => {
      if (alive) setError(e.message);
    });
    return () => {
      alive = false;
    };
  }, [pid, tick]);
  useEffect(() => {
    if (!task || !["queued", "running"].includes(task.status)) return;
    let alive = true;
    const timer = setInterval(async () => {
      try {
        const r = await api("/tasks/" + task.id);
        if (!alive) return;
        setTask(r);
        if (!["queued", "running"].includes(r.status)) {
          if (r.status === "succeeded") {
            setResult(r.result);
            setMessage("后台任务已完成");
            load().catch(() => {});
          } else setError(r.error || "任务未完成");
        }
      } catch (e) {
        if (alive) setError((e as Error).message);
      }
    }, 900);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [task?.id, task?.status]);
  const act = async (fn: () => Promise<any>, text = "操作已完成") => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const r = await fn();
      setResult(r);
      if (r?.id && r?.status === "queued") {
        setTask(r);
        setMessage("后台任务已排队，可在任务中心查看进度");
      } else setMessage(text);
      return r;
    } catch (e) {
      setError((e as Error).message);
      return null;
    } finally {
      setBusy(false);
    }
  };
  const saveCfg = async (changes: Row) => {
    const r = await send(base + "/advanced", changes, "PUT");
    setCfg(r);
    return r;
  };
  const pickFile = async (value: string) => {
    setFid(value);
    setLayout(null);
    setOfficeImage("");
    setDoc(null);
    setEdits({});
    if (value) {
      const p = await api("/files/" + value + "/pages");
      setPages(p);
      setPage(p[0]?.id || "");
    }
  };
  const upload = async (file: File, role: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("role", role);
    const r = await api(base + "/files", { method: "POST", body: form });
    await load();
    setFid(r.file.id);
    return r;
  };
  if (!cfg)
    return (
      <>
        <PageTitle
          title="研究工具"
          description="先选择任务，核对当前工具的配置与使用条件。"
          actions={
            <button
              className="btn"
              disabled={loadPending}
              onClick={() => void load().catch((e) => setError(e.message))}
            >
              重新读取状态
            </button>
          }
        />
        <ResourceState
          loading={loadPending}
          error={error}
          label="正在检查研究工具…"
          onRetry={() => void load().catch((e) => setError(e.message))}
        />
        <div className="tool-directory">
          {labels.map((label, index) => (
            <button
              type="button"
              key={label}
              aria-pressed={tab === index}
              onClick={() => setTab(index)}
            >
              <strong>{label}</strong>
              <p>{toolDescriptions[index]}</p>
              <small>工具状态未就绪，执行前需先完成读取。</small>
            </button>
          ))}
        </div>
        <section className="panel">
          <h2>{labels[tab]}</h2>
          <p className="scope-note">
            {toolDescriptions[tab]} 当前配置读取完成后会显示对应输入与操作。
          </p>
        </section>
      </>
    );

  const fileSelect = (extensions: string[]) => (
    <select
      aria-label="选择高级操作文件"
      value={fid}
      onChange={(e) => act(() => pickFile(e.target.value))}
    >
      <option value="">选择项目资料</option>
      {files
        .filter((f) => extensions.includes(f.extension))
        .map((f) => (
          <option key={f.id} value={f.id}>
            {f.name}
          </option>
        ))}
    </select>
  );
  const sectionSelect = (
    <select
      aria-label="目标章节"
      value={sid}
      onChange={(e) => setSid(e.target.value)}
    >
      <option value="">选择章节</option>
      {sections
        .filter((s) => s.state !== "archived")
        .map((s) => (
          <option key={s.id} value={s.id}>
            {s.title}
          </option>
        ))}
    </select>
  );
  return (
    <>
      <div className="page-title">
        <div>
          <span className="eyebrow">RESEARCH WORKBENCH</span>
          <h1>研究工具</h1>
          <p>管理本地语义检索、原版式资料、研究计算、复杂文档与跨设备修改。</p>
        </div>
      </div>
      {navigation}
      <SectionTabs
        id="advanced"
        label="研究工具分类"
        tabs={labels.map((label, index) => ({ id: String(index), label }))}
        value={String(tab)}
        onChange={(value) => {
          setTab(Number(value));
          setError("");
          setResult(null);
        }}
      />
      <p className="scope-note">{toolDescriptions[tab]}</p>
      {error && (
        <div role="alert" className="settings-feedback error">
          {error}
        </div>
      )}
      {message && (
        <div role="status" className="settings-feedback success">
          {message}
        </div>
      )}
      <div className="advanced-grid" role="tabpanel" id={"advanced-panel-" + tab} aria-labelledby={"advanced-tab-" + tab}>
        <section className="panel advanced-form">
          <fieldset disabled={busy} className="settings-fieldset">
            {tab === 0 && (
              <>
                <h2>神经向量与关键词混合检索</h2>
                <p>
                  本地模型处理资料，关键词与向量先分别召回，再融合和重排。规则仍按适用范围强制加载。
                </p>
                <label>
                  向量模型
                  <select
                    aria-label="向量模型"
                    value={cfg.retrieval.model}
                    onChange={(e) =>
                      setCfg({
                        ...cfg,
                        retrieval: { ...cfg.retrieval, model: e.target.value },
                      })
                    }
                  >
                    <option value="BAAI/bge-small-zh-v1.5">
                      BGE small 中文模型
                    </option>
                    <option value="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2">
                      多语言 MiniLM 模型
                    </option>
                  </select>
                </label>
                <label>
                  重排策略
                  <select
                    aria-label="重排策略"
                    value={cfg.retrieval.rerank}
                    onChange={(e) =>
                      setCfg({
                        ...cfg,
                        retrieval: { ...cfg.retrieval, rerank: e.target.value },
                      })
                    }
                  >
                    <option value="fusion">融合排序（基线，不追加重排）</option>
                    <option value="cosine">本地语义相似度重排</option>
                    <option value="cross_encoder">
                      交叉编码器重排（需安装独立模型）
                    </option>
                  </select>
                </label>
                <label>
                  交叉编码器
                  <select
                    aria-label="交叉编码器"
                    value={cfg.retrieval.cross_encoder}
                    onChange={(e) =>
                      setCfg({
                        ...cfg,
                        retrieval: {
                          ...cfg.retrieval,
                          cross_encoder: e.target.value,
                        },
                      })
                    }
                  >
                    <option value="Xenova/ms-marco-MiniLM-L-6-v2">
                      MiniLM 英文重排
                    </option>
                    <option value="BAAI/bge-reranker-base">
                      BGE 中文/多语言重排（量化）
                    </option>
                  </select>
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={cfg.retrieval.enabled}
                    onChange={(e) =>
                      setCfg({
                        ...cfg,
                        retrieval: {
                          ...cfg.retrieval,
                          enabled: e.target.checked,
                        },
                      })
                    }
                  />
                  写作检索使用本项目混合索引
                </label>
                <div className="action-row">
                  <button
                    className="btn"
                    onClick={() =>
                      act(() => saveCfg({ retrieval: cfg.retrieval }))
                    }
                  >
                    保存检索方案
                  </button>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/model_download", {
                          model: cfg.retrieval.model,
                        }),
                      )
                    }
                  >
                    安装所选模型
                  </button>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/model_download", {
                          model: cfg.retrieval.cross_encoder,
                        }),
                      )
                    }
                  >
                    安装重排模型
                  </button>
                  <button
                    className="btn primary"
                    onClick={() =>
                      act(async () => {
                        await saveCfg({ retrieval: cfg.retrieval });
                        return send(base + "/retrieval/index");
                      })
                    }
                  >
                    建立或恢复语义索引
                  </button>
                </div>
                <label>
                  检索问题
                  <input
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="例如：参考文献数量与外文比例要求"
                  />
                </label>
                <button
                  className="btn"
                  disabled={!query}
                  onClick={() =>
                    act(() => send(base + "/retrieval/hybrid", { query }))
                  }
                >
                  运行混合检索
                </button>
                <details>
                  <summary>独立召回与重排评测</summary>
                  <p>
                    比较关键词、融合候选与最终重排的 Recall、MRR 和
                    nDCG。来源标注需人工确认。
                  </p>
                  <textarea
                    aria-label="检索评测样本"
                    rows={7}
                    value={cases}
                    onChange={(e) => setCases(e.target.value)}
                    placeholder='[{"query":"问题","expected_source_ids":["来源ID"]}]'
                  />
                  <label>
                    导入样本JSON
                    <input
                      type="file"
                      accept=".json"
                      onChange={async (e) => {
                        if (e.target.files?.[0])
                          try {
                            const r = JSON.parse(
                              await e.target.files[0].text(),
                            );
                            setCases(JSON.stringify(r.cases || r, null, 2));
                          } catch {
                            setError("样本不是有效JSON");
                          }
                      }}
                    />
                  </label>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() =>
                        send(base + "/retrieval/benchmark", {
                          cases: JSON.parse(cases),
                        }),
                      )
                    }
                  >
                    分别评测召回与重排
                  </button>
                </details>
              </>
            )}
            {tab === 1 && (
              <>
                <h2>PPT整页与跨页表格</h2>
                {fileSelect([".pptx", ".pdf"])}
                <label>
                  原始页码
                  <select
                    value={page}
                    onChange={(e) => {
                      setPage(e.target.value);
                      setOfficeImage("");
                      setLayout(null);
                    }}
                  >
                    <option value="">选择页面</option>
                    {pages.map((p) => (
                      <option key={p.id} value={p.id}>
                        第{p.page_number}页 · {p.title}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="action-row">
                  <button
                    className="btn primary"
                    disabled={!fid}
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/office", { file_id: fid }),
                      )
                    }
                  >
                    按原版式本地渲染
                  </button>
                  <button
                    className="btn"
                    disabled={!page}
                    onClick={() => {
                      setOfficeImage(
                        apiUrl(
                          "/pages/" + page + "/office-preview?t=" + Date.now(),
                        ),
                      );
                      setLayout(null);
                    }}
                  >
                    查看原版式页面
                  </button>
                  <button
                    className="btn"
                    disabled={!page}
                    onClick={() =>
                      act(async () => {
                        const r = await api("/pages/" + page + "/layout");
                        setLayout(r);
                        setOfficeImage("");
                        return r;
                      })
                    }
                  >
                    查看结构预览
                  </button>
                  <button
                    className="btn"
                    disabled={!fid}
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/tables", { file_id: fid }),
                      )
                    }
                  >
                    识别连续页表格
                  </button>
                  <button
                    className="btn"
                    disabled={!fid}
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/objects", { file_id: fid }),
                      )
                    }
                  >
                    提取图表与SmartArt结构
                  </button>
                </div>
                <p>
                  整页渲染使用本机Office引擎；结构预览会标注近似结果和不支持的对象。续表结果保留两页出处，作为待核对候选。
                </p>
                {officeImage && (
                  <img
                    className="advanced-page-preview"
                    src={officeImage}
                    alt="Office原版式渲染页"
                    onError={() => {
                      setError("尚无渲染结果，请先完成本地渲染任务");
                      setOfficeImage("");
                    }}
                  />
                )}
                {layout && (
                  <>
                    <p>预览方式：{layout.mode}；复杂对象仍需对照原件。</p>
                    <iframe
                      sandbox=""
                      title="PPT结构版式预览"
                      className="slide-layout-preview"
                      srcDoc={layout.svg}
                    />
                  </>
                )}
              </>
            )}
            {tab === 2 && (
              <>
                <h2>统计分析与实际系统验证</h2>
                {fileSelect([".csv", ".xlsx"])}
                <label>
                  导入原始数据
                  <input
                    type="file"
                    accept=".csv,.xlsx"
                    onChange={(e) => {
                      if (e.target.files?.[0])
                        act(() => upload(e.target.files![0], "data"));
                    }}
                  />
                </label>
                <label>
                  分析方案
                  <select
                    aria-label="分析方案"
                    value={method}
                    onChange={(e) => setMethod(e.target.value)}
                  >
                    {Object.entries({
                      welch_t: "Welch独立样本t检验",
                      paired_t: "配对t检验",
                      mann_whitney: "Mann–Whitney检验",
                      anova: "单因素方差分析",
                      pearson: "Pearson相关",
                      spearman: "Spearman相关",
                      ols: "OLS回归及HC3稳健标准误",
                      bootstrap_mean: "均值自助法置信区间",
                      correlation_matrix: "多重比较校正的相关矩阵",
                    }).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  数据列（逗号分隔，回归时第一列为因变量）
                  <input
                    value={columns}
                    onChange={(e) => setColumns(e.target.value)}
                  />
                </label>
                <label>
                  缺失值策略
                  <select
                    aria-label="缺失值策略"
                    value={missing}
                    onChange={(e) => setMissing(e.target.value)}
                  >
                    <option value="reject">发现缺失时停止</option>
                    <option value="complete_cases">删除缺失的整行</option>
                    <option value="groupwise">独立组分别删除缺失</option>
                  </select>
                </label>
                <button
                  className="btn primary"
                  disabled={!fid || !columns}
                  onClick={() =>
                    act(() =>
                      send(base + "/advanced/statistics", {
                        file_id: fid,
                        method,
                        columns: columns
                          .split(/[,，]/)
                          .map((x) => x.trim())
                          .filter(Boolean),
                        missing,
                        seed: 20261021,
                      }),
                    )
                  }
                >
                  执行并记录真实统计
                </button>
                <hr />
                <h3>实际系统截图与HTTP测试</h3>
                <label>
                  目标系统URL
                  <input value={url} onChange={(e) => setUrl(e.target.value)} />
                </label>
                <label>
                  HTTP预期状态
                  <input
                    type="number"
                    min="100"
                    max="599"
                    value={expectedStatus}
                    onChange={(e) => setExpectedStatus(Number(e.target.value))}
                  />
                </label>
                <label>
                  HTTP响应应包含的文字（可选）
                  <input
                    value={expectedText}
                    onChange={(e) => setExpectedText(e.target.value)}
                  />
                </label>
                <button
                  className="btn"
                  onClick={() =>
                    act(() =>
                      saveCfg({
                        capture_origins: [
                          ...new Set([
                            ...cfg.capture_origins,
                            new URL(url).origin,
                          ]),
                        ],
                      }),
                    )
                  }
                >
                  登记本项目采集地址
                </button>
                <details>
                  <summary>目标系统登录态（可选）</summary>
                  <label>
                    导入本项目的Playwright登录态JSON
                    <input
                      type="file"
                      accept=".json"
                      onChange={async (e) => {
                        const f = e.target.files?.[0];
                        if (f)
                          await act(async () =>
                            send(base + "/capture/profile", {
                              storage_state: JSON.parse(await f.text()),
                            }),
                          );
                      }}
                    />
                  </label>
                  <p>
                    仅接受已登记来源的Cookie和LocalStorage，使用本机DPAPI保护，备份与云快照不包含此登录态。
                  </p>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() => send(base + "/capture/profile", {}, "DELETE"))
                    }
                  >
                    删除本项目登录态
                  </button>
                </details>
                <div className="action-row">
                  <button
                    className="btn"
                    onClick={() =>
                      act(() => send(base + "/advanced/screenshot", { url }))
                    }
                  >
                    采集真实页面截图
                  </button>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/http_test", {
                          url,
                          expected_status: expectedStatus,
                          contains: expectedText,
                        }),
                      )
                    }
                  >
                    执行受控HTTP检查
                  </button>
                </div>
                <details>
                  <summary>隔离运行研究代码</summary>
                  <p>
                    Docker引擎：
                    {caps.execution?.docker_engine
                      ? "已就绪"
                      : "未运行或不可用"}
                    。用户代码仅在无网络、只读文件系统的容器内运行。
                  </p>
                  <button
                    className="btn"
                    onClick={() =>
                      act(() => send(base + "/advanced/sandbox_install", {}))
                    }
                  >
                    准备Python执行镜像
                  </button>
                  <textarea
                    aria-label="隔离执行代码"
                    rows={6}
                    value={code}
                    onChange={(e) => setCode(e.target.value)}
                  />
                  <button
                    className="btn"
                    disabled={!caps.execution?.docker_engine}
                    onClick={() =>
                      act(() =>
                        send(base + "/advanced/execute", {
                          code,
                          file_ids: fid ? [fid] : [],
                          timeout_seconds: 20,
                        }),
                      )
                    }
                  >
                    在隔离容器执行
                  </button>
                </details>
              </>
            )}
            {tab === 3 && (
              <>
                <h2>复杂公式、脚注与文档保真</h2>
                {sectionSelect}
                <label>
                  LaTeX公式
                  <textarea
                    aria-label="LaTeX公式"
                    rows={3}
                    value={latex}
                    onChange={(e) => setLatex(e.target.value)}
                  />
                </label>
                <FormulaPreview value={latex} />
                <button
                  className="btn"
                  disabled={!sid}
                  onClick={() =>
                    act(() =>
                      send(base + "/sections/" + sid + "/formula", { latex }),
                    )
                  }
                >
                  插入可编辑Word公式
                </button>
                <label>
                  脚注内容
                  <textarea
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    rows={3}
                  />
                </label>
                <button
                  className="btn"
                  disabled={!sid || !note}
                  onClick={() =>
                    act(() =>
                      send(base + "/sections/" + sid + "/footnote", {
                        text: note,
                      }),
                    )
                  }
                >
                  在本节末段插入脚注
                </button>
                <hr />
                <h3>保留复杂封面与分节</h3>
                <label>
                  引文样式
                  <select
                    aria-label="引文样式"
                    value={citationStyle}
                    onChange={(e) => setCitationStyle(e.target.value)}
                  >
                    <option value="numeric">数字顺序编码</option>
                    <option value="author_year">作者与年份</option>
                  </select>
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={preserve}
                    onChange={(e) => setPreserve(e.target.checked)}
                  />
                  保留学校模板全部封面、分节、页眉页脚，在正文占位符处插入内容
                </label>
                <p>
                  已配置模板：{template.template_sha256 ? "是" : "否"}
                  。保真排版模板应在正文处提供唯一的 {"{{PAPER_BODY}}"} 段落。
                </p>
                <button
                  className="btn primary"
                  disabled={preserve && !template.template_sha256}
                  onClick={() =>
                    act(() =>
                      send(base + "/exports", {
                        mode: "draft",
                        pdf: true,
                        citation_style: citationStyle,
                        preserve_template: preserve,
                      }),
                    )
                  }
                >
                  导出复杂文档与检查报告
                </button>
                <details>
                  <summary>原始DOCX保真编辑</summary>
                  <label>
                    导入原始DOCX
                    <input
                      type="file"
                      accept=".docx"
                      onChange={(e) => {
                        if (e.target.files?.[0])
                          act(() => upload(e.target.files![0], "draft"));
                      }}
                    />
                  </label>
                  {fileSelect([".docx"])}
                  <button
                    className="btn"
                    disabled={!fid}
                    onClick={() =>
                      act(async () => {
                        const r = await api(base + "/docx/" + fid + "/inspect");
                        setDoc(r);
                        setEdits({});
                        return {
                          sections: r.sections,
                          formulas: r.formulas.length,
                          footnotes: r.footnotes,
                        };
                      })
                    }
                  >
                    读取原件文本与保护对象
                  </button>
                  {doc && (
                    <>
                      <p>
                        分节 {doc.sections}；公式 {doc.formulas.length}
                        。域结果受保护；未修改部件按字节校验保留。
                      </p>
                      <div className="preserve-runs">
                        {doc.runs
                          .filter((r: Row) => r.text.trim())
                          .map((r: Row) => (
                            <label key={r.part + ":" + r.id}>
                              {r.part} · 文本{r.id}
                              <textarea
                                disabled={!r.editable}
                                value={edits[r.part + ":" + r.id] ?? r.text}
                                onChange={(e) =>
                                  setEdits({
                                    ...edits,
                                    [r.part + ":" + r.id]: e.target.value,
                                  })
                                }
                                rows={2}
                              />
                            </label>
                          ))}
                      </div>
                      <button
                        className="btn"
                        onClick={() =>
                          act(() =>
                            send(base + "/docx/" + fid + "/patch", {
                              package_sha256: doc.package_sha256,
                              patches: doc.runs
                                .filter(
                                  (r: Row) =>
                                    edits[r.part + ":" + r.id] !== undefined &&
                                    edits[r.part + ":" + r.id] !== r.text,
                                )
                                .map((r: Row) => ({
                                  id: r.id,
                                  part: r.part,
                                  expected_text: r.text,
                                  text: edits[r.part + ":" + r.id],
                                })),
                            }),
                          )
                        }
                      >
                        另存保真修订副本
                      </button>
                    </>
                  )}
                </details>
              </>
            )}
            {tab === 4 && (
              <>
                <h2>真实流式预览与片段恢复</h2>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={cfg.streaming}
                    onChange={(e) =>
                      act(() => saveCfg({ streaming: e.target.checked }))
                    }
                  />
                  启用当前API的SSE流式文本输出
                </label>
                <p>
                  服务方需要支持所选协议的流式接口。预览只显示实际收到的增量。连接中断后，已到达片段可重新读取，程序保留未知费用预留。
                </p>
                <label>
                  选择生成记录
                  <select
                    aria-label="选择生成记录"
                    value={streamTask}
                    onChange={(e) => setStreamTask(e.target.value)}
                  >
                    <option value="">选择任务</option>
                    {calls
                      .filter((c) => c.task_id)
                      .map((c) => (
                        <option key={c.id} value={c.task_id}>
                          {c.model} · {c.status} ·{" "}
                          {new Date(c.created_at).toLocaleString()}
                        </option>
                      ))}
                  </select>
                </label>
                {streamTask && (
                  <>
                    <StreamPreview key={streamTask} taskId={streamTask} />
                  </>
                )}
                <p>
                  恢复片段不会再次请求模型，也不会自动进入正文。继续写作需从当前版本发起新的明确任务。
                </p>
              </>
            )}
            {tab === 5 && (
              <>
                <h2>多用户协作与云同步</h2>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={sharing}
                    onChange={(e) => setSharing(e.target.checked)}
                  />
                  允许本项目参与协作和同步
                </label>
                <button
                  className="btn"
                  onClick={() => act(() => saveCfg({ sharing }))}
                >
                  保存项目共享选择
                </button>
                <p>
                  仅限本地的原件和产物会阻止项目外发。协作账号与模型API
                  key分别管理。
                </p>
                <label>
                  协作AI总预算与未知费用预留（0表示关闭）
                  <input
                    type="number"
                    min="0"
                    step="any"
                    value={cfg.remote_ai_global_budget ?? 0}
                    onChange={(e) =>
                      setCfg({
                        ...cfg,
                        remote_ai_global_budget: Number(e.target.value),
                      })
                    }
                  />
                </label>
                <button
                  className="btn"
                  onClick={() =>
                    act(() =>
                      saveCfg({
                        remote_ai_global_budget: cfg.remote_ai_global_budget,
                      }),
                    )
                  }
                >
                  保存协作AI预算
                </button>
                <details open>
                  <summary>本机协作服务</summary>
                  <label>
                    首次管理员用户名
                    <input
                      value={adminName}
                      onChange={(e) => setAdminName(e.target.value)}
                      autoComplete="username"
                    />
                  </label>
                  <label>
                    首次管理员密码
                    <input
                      type="password"
                      value={adminPassword}
                      onChange={(e) => setAdminPassword(e.target.value)}
                      autoComplete="new-password"
                    />
                  </label>
                  <div className="action-row">
                    <button
                      className="btn"
                      onClick={() =>
                        act(async () => {
                          const r = await send(
                            "/advanced/collaboration/bootstrap",
                            { username: adminName, password: adminPassword },
                          );
                          setAdminPassword("");
                          return r;
                        })
                      }
                    >
                      建立首次协作账号
                    </button>
                    <button
                      className="btn"
                      onClick={() =>
                        act(() => send("/advanced/collaboration/start", {}))
                      }
                    >
                      启动本机协作服务
                    </button>
                    <button
                      className="btn"
                      onClick={() =>
                        act(() => send("/advanced/collaboration/stop", {}))
                      }
                    >
                      停止本机协作服务
                    </button>
                    <a
                      className="btn"
                      href="http://127.0.0.1:8774"
                      target="_blank"
                      rel="noreferrer"
                    >
                      打开协作编辑器
                    </a>
                  </div>
                  <p>
                    公网部署使用随附部署配置，需配置域名与HTTPS。当前主工作台继续绑定本机。
                  </p>
                </details>
                <details>
                  <summary>加密包导出与新设备导入</summary>
                  <label>
                    独立同步口令（至少12字符）
                    <input
                      type="password"
                      value={syncPassword}
                      onChange={(e) => setSyncPassword(e.target.value)}
                      autoComplete="off"
                    />
                  </label>
                  <button
                    className="btn"
                    disabled={syncPassword.length < 12}
                    onClick={() =>
                      act(() =>
                        send(base + "/sync/export", {
                          sync_password: syncPassword,
                        }),
                      )
                    }
                  >
                    生成项目加密包
                  </button>
                  <label>
                    导入.papersync加密项目包
                    <input
                      type="file"
                      accept=".papersync"
                      onChange={async (e) => {
                        const f = e.target.files?.[0];
                        if (!f) return;
                        await act(async () => {
                          const encoded = await new Promise<string>(
                            (resolve, reject) => {
                              const reader = new FileReader();
                              reader.onload = () =>
                                resolve(String(reader.result).split(",")[1]);
                              reader.onerror = () => reject(reader.error);
                              reader.readAsDataURL(f);
                            },
                          );
                          const r = await send("/advanced/sync/import", {
                            data: encoded,
                            sync_password: syncPassword,
                          });
                          onProjectImported?.(r.project_id);
                          return r;
                        });
                      }}
                    />
                  </label>
                  <p>
                    包内包含本项目原件和引用关系；账号、API
                    key和浏览器登录态不随包迁移。
                  </p>
                </details>
                <details>
                  <summary>加密WebDAV云同步</summary>
                  <label>
                    云端HTTPS文件地址
                    <input
                      value={cloudUrl}
                      onChange={(e) => setCloudUrl(e.target.value)}
                    />
                  </label>
                  <label>
                    WebDAV用户名
                    <input
                      value={cloudUser}
                      onChange={(e) => setCloudUser(e.target.value)}
                    />
                  </label>
                  <label>
                    WebDAV密码
                    <input
                      type="password"
                      value={cloudPassword}
                      onChange={(e) => setCloudPassword(e.target.value)}
                      autoComplete="off"
                    />
                  </label>
                  <label>
                    独立同步加密口令（至少12字符）
                    <input
                      type="password"
                      value={syncPassword}
                      onChange={(e) => setSyncPassword(e.target.value)}
                      autoComplete="off"
                    />
                  </label>
                  <label>
                    上次远端ETag
                    <input
                      value={etag}
                      onChange={(e) => setEtag(e.target.value)}
                      placeholder="首次推送留空；已有对象需先拉取"
                    />
                  </label>
                  <div className="action-row">
                    {["pull", "push"].map((direction) => (
                      <button
                        className="btn"
                        key={direction}
                        onClick={() =>
                          act(async () => {
                            const r = await send(base + "/sync/" + direction, {
                              url: cloudUrl,
                              username: cloudUser,
                              cloud_password: cloudPassword,
                              sync_password: syncPassword,
                              etag: etag || null,
                            });
                            if (r.etag) setEtag(r.etag);
                            if (r.encrypted_blob) setPending(r.encrypted_blob);
                            return r;
                          })
                        }
                      >
                        {direction === "pull"
                          ? "拉取加密快照"
                          : "条件推送项目快照"}
                      </button>
                    ))}
                    <button
                      className="btn"
                      disabled={!pending}
                      onClick={() =>
                        act(() =>
                          send(base + "/sync/apply", {
                            encrypted_blob: pending,
                            sync_password: syncPassword,
                          }),
                        )
                      }
                    >
                      校验资源并合并拉取快照
                    </button>
                  </div>
                </details>
                <details>
                  <summary>资料与规则冲突（{recordConflicts.length}）</summary>
                  {recordConflicts.map((c) => (
                    <div className="sync-conflict" key={c.id}>
                      <p>
                        {c.table_name} · {c.id}
                      </p>
                      <pre>
                        当前：{c.local_row}
                        {"\n"}远端：{c.remote_row}
                      </pre>
                      {["keep_local", "take_remote"].map((choice) => (
                        <button
                          className="btn"
                          key={choice}
                          onClick={() =>
                            act(async () => {
                              const r = await send(
                                base + "/sync/record-conflicts/" + c.id,
                                { choice, expected_local_hash: c.current_hash },
                              );
                              await load();
                              return r;
                            })
                          }
                        >
                          {choice === "keep_local"
                            ? "保留当前记录"
                            : "采用远端记录"}
                        </button>
                      ))}
                    </div>
                  ))}
                </details>
                <details>
                  <summary>跨设备正文冲突分支（{conflicts.length}）</summary>
                  {conflicts.map((c) => (
                    <div key={c.id} className="sync-conflict">
                      <p>
                        章节{" "}
                        {sections.find((s) => s.id === c.section_id)?.title ||
                          c.section_id}
                      </p>
                      <pre>
                        {JSON.stringify(JSON.parse(c.remote_document), null, 2)}
                      </pre>
                      {["keep_local", "take_remote"].map((choice) => (
                        <button
                          className="btn"
                          key={choice}
                          onClick={() =>
                            act(async () => {
                              const state = await api(
                                "/sections/" + c.section_id + "/content",
                              );
                              const r = await send(
                                base + "/sync/conflicts/" + c.id,
                                {
                                  choice,
                                  base_revision_id:
                                    state.section.current_revision_id,
                                },
                              );
                              await load();
                              return r;
                            })
                          }
                        >
                          {choice === "keep_local"
                            ? "保留当前版本"
                            : "采用此远端分支"}
                        </button>
                      ))}
                    </div>
                  ))}
                </details>
              </>
            )}
          </fieldset>
        </section>
        <aside>
          <section className="panel">
            <h2>执行状态</h2>
            {task && (
              <p>
                {task.kind} · {task.status} · {task.progress}%<br />
                {task.phase}
              </p>
            )}
            <p>
              当前资料 {files.length} 份，章节 {sections.length} 节。
            </p>
            <p>
              Office引擎：{caps.office_renderer ? "已检测到" : "尚未检测到"}
              ；语义运行库：{caps.neural_library ? "已安装" : "尚未安装"}。
            </p>
            {result && (
              <>
                <h3>本次结果</h3>
                {result.download && (
                  <a className="btn" href={result.download}>
                    下载项目加密包
                  </a>
                )}
                {result.candidates
                  ?.filter((c: Row) => Array.isArray(c.merged_rows))
                  .map((c: Row, i: number) => (
                    <ContinuedTable
                      key={result.run_id + ":" + i}
                      pid={pid}
                      runId={result.run_id}
                      index={i}
                      candidate={c}
                      onDone={setResult}
                    />
                  ))}
                {result.csv_download && (
                  <a className="btn" href={result.csv_download}>
                    下载已确认表格CSV
                  </a>
                )}
                {result.artifact_id && result.metadata?.capture_method && (
                  <img
                    className="advanced-page-preview"
                    alt="实际采集截图"
                    src={apiUrl(
                      "/artifacts/" + result.artifact_id + "/content",
                    )}
                  />
                )}{" "}
                {result.file_id && (
                  <a
                    className="btn"
                    href={apiUrl(
                      "" + base + "/advanced/files/" + result.file_id,
                    )}
                  >
                    下载文档副本
                  </a>
                )}
                <pre className="advanced-result" data-testid="advanced-result">
                  {JSON.stringify(
                    result,
                    (key, value) =>
                      ["svg", "document", "omml"].includes(key)
                        ? "[内容已保存]"
                        : value,
                    2,
                  )}
                </pre>
              </>
            )}
          </section>
          <details className="panel mt">
            <summary>本项目高级操作记录（{runs.length}）</summary>
            {runs.map((r) => (
              <button
                className="history-item"
                key={r.id}
                onClick={() => setResult(JSON.parse(r.result))}
              >
                {r.kind} · {new Date(r.created_at).toLocaleString()}
              </button>
            ))}
          </details>
        </aside>
      </div>
    </>
  );
}
