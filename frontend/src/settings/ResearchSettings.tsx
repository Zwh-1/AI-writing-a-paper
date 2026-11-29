import { useCallback, useEffect, useRef, useState } from "react";
import { api, apiUrl, send } from "../client";
import { base, Row, TaskStatus, useStudioTask } from "../research/shared";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import { FriendlyData } from './SettingsFields';

export default function StudioSettings({
  pid,
  files: providedFiles,
  onRefresh,
  area = 'documents',
}: {
  pid: string;
  files: Row[];
  onRefresh: () => Promise<void>;
  area?: 'documents' | 'storage';
}) {
  const resource = useWorkspaceResource<Row[]>(
    area === 'storage' || providedFiles.length ? "" : `/projects/${pid}/files`,
    0,
  );
  const files = providedFiles.length ? providedFiles : resource.data || [];
  const [batchFiles,setBatchFiles]=useState<string[]>([]),[onlyMissing,setOnlyMissing]=useState(true);
  useEffect(()=>setBatchFiles([]),[pid]);
  const [parsing, setParsing] = useState<Row | null>(null),
    [execution, setExecution] = useState<Row | null>(null),
    [cache, setCache] = useState<Row | null>(null),
    [orphans, setOrphans] = useState<Row | null>(null),
    [fid, setFid] = useState(files[0]?.id || ""),
    [parseResults, setParseResults] = useState<Row[]>([]),
    [code, setCode] = useState(
      "import matplotlib.pyplot as plt\nplt.plot([1,2,3],[2,4,3])\nplt.title('Research figure')\nplt.show()",
    ),
    [result, setResult] = useState<Row | null>(null),
    [parseKey, setParseKey] = useState(""),
    [executionKey, setExecutionKey] = useState(""),
    [health, setHealth] = useState<Row | null>(null);
  const [notice, setNotice] = useState('');
  const [loadError, setLoadError] = useState('');
  const resultRequest = useRef(0);
  const testTools = useRef<HTMLDetailsElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  const requests = useStudioTask();
  const task = useStudioTask(async (value) => {
    if (value && 'exit_code' in value) setResult(value);
    if (value?.installed) {
      setExecution(await api(base(pid) + '/execution'));
      setNotice('隔离绘图镜像已准备，可以运行测试代码。');
    }
    if (value?.kind === 'parse_result' || value?.requires_adoption) await loadResults();
  }, pid + ":parsing-execution");
  const busy = task.busy || requests.busy;
  const load = useCallback(async () => {
    if (area === 'storage') setCache(await api('/studio/cache'));
    else {
      const [p, e] = await Promise.allSettled([api(base(pid) + '/parsing'), api(base(pid) + '/execution')]);
      if (p.status === 'fulfilled') setParsing(p.value);
      if (e.status === 'fulfilled') setExecution(e.value);
      if (p.status === 'rejected') throw p.reason;
      if (e.status === 'rejected') throw e.reason;
    }
  }, [pid, area]);
  useEffect(() => {
    void requests.run(load);
  }, [load]);
  useEffect(() => {
    if (result && testTools.current) {
      testTools.current.open = true;
      testTools.current.scrollIntoView({ block: 'nearest' });
    }
  }, [result]);
  useEffect(() => {
    if (task.error || requests.error || notice || health)
      feedback.current?.scrollIntoView({ block: 'nearest' });
  }, [task.error, requests.error, notice, health]);
  const loadResults = async () => {
    const request = ++resultRequest.current;
    const rows = fid ? await api(base(pid) + `/records?kind=parse_result&owner=${fid}`) : [];
    if (request === resultRequest.current) setParseResults(rows);
  };
  useEffect(() => {
    if (!files.some((row) => row.id === fid)) setFid(files[0]?.id || "");
  }, [files, fid]);
  useEffect(() => {
    setParseResults([]);
    setLoadError('');
    void loadResults().catch(error => setLoadError(error instanceof Error ? error.message : String(error)));
    return () => { resultRequest.current++; };
  }, [pid, fid]);
  const provider = parsing?.provider || "surya-local",
    config = parsing?.providers?.[provider] || {};
  const patchParseConfig=(patch:Row)=>setParsing(current=>current&&({...current,providers:{...current.providers,[provider]:{...config,...patch}}}));
  const selectedFile = files.find(file => file.id === fid);
  const supported = !!selectedFile && /\.(pdf|pptx|docx)$/i.test(selectedFile.extension || selectedFile.name);
  const saveParsing = async () => {
    if (!parsing) throw new Error('解析设置尚未加载，请重新打开本页。');
    const saved = await send(base(pid) + '/parsing', {
      provider,
      routing:parsing.routing || 'selected',
      providers: { [provider]: { ...config, ...(parseKey ? { api_key: parseKey } : {}) } },
    }, 'PUT');
    setParsing(saved); setParseKey('');
    return saved;
  };
  const saveExecution = async () => {
    if (!execution) throw new Error('运行设置尚未加载，请重新打开本页。');
    const saved = await send(base(pid) + '/execution', {
      ...execution, ...(executionKey ? { api_key: executionKey } : {}),
    }, 'PUT');
    setExecution(saved); setExecutionKey('');
    return saved;
  };
  const checkExecution = async () => {
    await saveExecution();
    const status = await api(base(pid) + '/execution/health');
    setHealth(status);
    if (status.provider === 'local-container')
      setExecution(previous => previous && { ...previous, plot_image_ready: status.image_ready });
    return status;
  };
  return (
    <section onChangeCapture={() => setNotice('')} onClickCapture={() => setNotice('')}>
      <div ref={feedback}>
      <TaskStatus task={task} />
      <TaskStatus task={requests} />
      {loadError && <p className="studio-error" role="alert">{loadError}</p>}
      {resource.error && <p className="studio-error" role="alert">文献列表加载失败：{resource.error}</p>}
      {notice && !task.error && !requests.error && <p className="settings-feedback success" role="status">{notice}</p>}
      {health && (
        <div className="studio-card" role="status">
          <h3>连接状态</h3>
          <FriendlyData value={health} />
        </div>
      )}
      </div>
      {area === 'documents' && <><div className="studio-card">
        <h3>高级文档解析</h3>
        <p>
          原有本地解析继续可用。高级解析保留结构类型、阅读顺序与页坐标，结果须核对后再设为当前阅读版本。
        </p>
        <p className="muted">支持 PDF、PPTX 和 DOCX；Office 文档先使用本机 Office 转为 PDF。Surya 本地服务需单独启动，默认端口为 8769。检查和提交时会先保存当前设置。</p>
        {parsing && (
          <>
            <label><input type="checkbox" checked={parsing.routing==='capacity'} disabled={busy} onChange={e=>setParsing({...parsing,routing:e.target.checked?'capacity':'selected'})}/>让已配置服务分担独立原件</label>
            <p className="muted">启用后按可用容量选择服务；已提交的文件继续使用原服务恢复。云服务仍遵守原件外发权限。</p>
            <details><summary>当前服务的容量限制</summary><label>同时处理文件上限<input type="number" min={1} max={4} value={config.max_concurrency||1} disabled={busy} onChange={e=>patchParseConfig({max_concurrency:Number(e.target.value)})}/></label><label>共享资源组<input maxLength={100} value={config.resource_group||''} disabled={busy} onChange={e=>patchParseConfig({resource_group:e.target.value})}/></label><p className="muted">共用同一GPU或账号的服务使用相同资源组。请先核对服务容量再提高上限。</p></details>
            <div className="studio-toolbar">
              <label>
                解析来源
                <select
                  aria-label="高级解析来源"
                  disabled={busy}
                  value={provider}
                  onChange={(e) => {
                    setParsing({ ...parsing, provider: e.target.value });
                    setParseKey("");
                  }}
                >
                  <option value="surya-local">Surya 本地服务</option>
                  <option value="surya-modal">Surya Modal 服务</option>
                  <option value="mineru">MinerU 云解析</option>
                </select>
              </label>
              <label>
                服务地址
                <input
                  aria-label="高级解析服务地址"
                  disabled={busy}
                  value={config.url || ""}
                  onChange={(e) =>
                    setParsing({
                      ...parsing,
                      providers: {
                        ...parsing.providers,
                        [provider]: { ...config, url: e.target.value },
                      },
                    })
                  }
                />
              </label>
              <label>
                访问凭证
                <input
                  type="password"
                  aria-label="高级解析访问凭证"
                  disabled={busy}
                  value={parseKey}
                  onChange={(e) => setParseKey(e.target.value)}
                  placeholder={
                    config.key_configured
                      ? "已保存，留空保留"
                      : "按服务要求填写"
                  }
                />
              </label>
            </div>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                void task.run(async () => {
                  await saveParsing();
                  setNotice('解析设置已保存。');
                })
              }
            >
              保存解析设置
            </button>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                void task.run(async () => {
                  await saveParsing();
                  setHealth(await api(base(pid) + "/parsing/health"));
                })
              }
            >
              检查解析连接
            </button>
          </>
        )}
        <div className="studio-toolbar">
          <label>
            待解析文献
            <select
              aria-label="待解析文献"
              disabled={busy}
              value={fid}
              onChange={(e) => setFid(e.target.value)}
            >
              <option value="">选择原件</option>
              {files.map((file) => (
                <option key={file.id} value={file.id}>
                  {file.name}
                </option>
              ))}
            </select>
          </label>
          <button
            className="btn primary"
            disabled={busy || !supported || !parsing}
            onClick={() =>
              void task
                .run(async () => {
                  await saveParsing();
                  if(parsing?.routing!=='capacity') {
                    const status = await api(base(pid) + '/parsing/health');setHealth(status);
                    if(status.ready===false || status.configured===false)throw new Error(status.message || '解析服务尚未就绪，请检查连接。');
                  }
                  return send(base(pid) + '/parsing/'+fid,parsing?.routing==='capacity'?{}:{provider});
                })
                .then(() => requests.run(loadResults))
            }
          >
            提交高级解析
          </button>
          <button
            className="btn"
            disabled={busy || !fid}
            onClick={() => void task.run(loadResults)}
          >
            刷新解析结果
          </button>
        </div>
        <details><summary>批量协同解析</summary>
          <p>选择原件后由可用服务分担处理，结果分别预览并采用。</p>
          {files.filter(file=>/\.(pdf|pptx|docx)$/i.test(file.extension || file.name)).map(file=><label className="checkbox" key={file.id}><input type="checkbox" checked={batchFiles.includes(file.id)} disabled={busy} onChange={e=>setBatchFiles(previous=>e.target.checked?[...previous,file.id]:previous.filter(id=>id!==file.id))}/>{file.name}</label>)}
          <label className="checkbox"><input type="checkbox" checked={onlyMissing} onChange={e=>setOnlyMissing(e.target.checked)}/>跳过已有完整原生文字且无视觉缺项的原件</label>
          <button className="btn" disabled={busy || !batchFiles.length || !parsing} onClick={()=>void task.run(async()=>{await saveParsing();return send(base(pid)+'/parsing-batch',{file_ids:batchFiles,only_missing:onlyMissing,...(parsing?.routing==='capacity'?{}:{provider})});})}>提交所选原件（{batchFiles.length}）</button>
        </details>
        {fid && !supported && <p role="status">所选文件不支持高级解析，请使用原有本地解析，或选择 PDF、PPTX、DOCX。</p>}
        {parseResults.map((row) => (
          <article key={row.id} className="studio-card">
            <strong>{row.data.provider}</strong>
            <p>
              {row.data.status === "completed"
                ? `${row.data.pages} 页 · ${row.data.blocks} 个结构块`
                : row.data.status === 'partial' ? `解析缺页：${(row.data.coverage?.missing_pages ?? []).join("、")}` : row.data.status === 'failed' ? '解析失败' : "远端任务处理中"}
              {row.data.job_id ? ` · 任务 ${row.data.job_id}` : ""}
            </p>
            {row.data.error && <p className="studio-error">{row.data.error}</p>}
            <button
              className="btn"
              disabled={busy || row.data.status !== "completed"}
              onClick={() =>
                void task.run(async () => {
                  await send(base(pid) + `/parse-results/${row.id}/adopt`, {
                    revision: row.revision,
                  });
                  await onRefresh();
                  await loadResults();
                })
              }
            >
              设为当前阅读版本
            </button>
            <small>切换会使旧阅读位置与依赖需要复查；不会替代人工核对。</small>
          </article>
        ))}
      </div>
      <div className="studio-card">
        <h3>Python 运行与绘图</h3>
        {execution && (
          <>
            <div className="studio-toolbar">
              <label>
                运行引擎
                <select
                  aria-label="Python 运行引擎"
                  disabled={busy}
                  value={execution.provider}
                  onChange={(e) =>
                    setExecution({ ...execution, provider: e.target.value })
                  }
                >
                  <option value="local-container">本机 Docker 隔离运行</option>
                  <option value="remote-http">远端执行服务</option>
                </select>
              </label>
              {execution.provider === "remote-http" && (
                <>
                  <label>
                    远端地址
                    <input
                      aria-label="Python 远端执行地址"
                      disabled={busy}
                      value={execution.url}
                      onChange={(e) =>
                        setExecution({ ...execution, url: e.target.value })
                      }
                    />
                  </label>
                  <label>
                    访问凭证
                    <input
                      type="password"
                      aria-label="Python 执行访问凭证"
                      disabled={busy}
                      value={executionKey}
                      onChange={(e) => setExecutionKey(e.target.value)}
                      placeholder={
                        execution.key_configured
                          ? "已保存，留空保留"
                          : "服务访问凭证"
                      }
                    />
                  </label>
                </>
              )}
            </div>
            <div className="studio-toolbar">
              <button
                className="btn"
                disabled={busy}
                onClick={() =>
                  void task.run(async () => {
                    await saveExecution();
                    setNotice('运行设置已保存。');
                  })
                }
              >
                保存运行设置
              </button>
              <button
                className="btn"
                disabled={busy}
                onClick={() =>
                  void task.run(checkExecution)
                }
              >
                检查运行引擎
              </button>
              {execution.provider === 'local-container' && <button
                className="btn"
                disabled={busy}
                onClick={() =>
                  void task
                    .run(async () => {
                      const status = await checkExecution();
                      if (!status.docker_engine) throw new Error(status.message);
                      return send(base(pid) + "/execution/install", {});
                    })
                }
              >
                准备隔离绘图镜像
              </button>}
              {execution.provider === 'local-container' && <span>
                {execution.plot_image_ready
                  ? "绘图镜像已准备"
                  : "绘图镜像待准备"}
              </span>}
            </div>
          </>
        )}
        <details ref={testTools} className="settings-test-tools"><summary>测试 Python 绘图环境</summary><p className="muted">填写测试代码，运行后可预览并收集图片。</p><label>
          Python 代码
          <textarea
            aria-label="研究助手 Python 代码"
            disabled={busy}
            rows={8}
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        </label>
        <button
          className="btn primary"
          disabled={busy || !execution || !code.trim()}
          onClick={() =>
            void task
              .run(async () => {
                setResult(null);
                const status = await checkExecution();
                if (status.ready === false || status.image_ready === false)
                  throw new Error(status.message || '绘图环境尚未就绪，请检查运行引擎。');
                return send(base(pid) + "/execution", { code, timeout_seconds: 30 });
              })
          }
        >
          运行并收集图片
        </button>
        {result && (
          <div>
            <p>退出状态：{result.exit_code}</p>
            {result.timed_out_or_output_limited && <p role="alert">运行已超过时限或输出上限，请缩短代码后重试。</p>}
            <pre>{result.stdout}</pre>
            {result.stderr && <pre>{result.stderr}</pre>}
            {result.artifacts?.map((item: Row) => (
              <figure key={item.artifact_id}>
                <img
                  className="studio-output-image"
                  src={apiUrl(item.preview_url)}
                  alt={item.name}
                />
                <figcaption>{item.name} · 已存入研究资源</figcaption>
              </figure>
            ))}
          </div>
        )}
        </details>
      </div></>}
      {area === 'storage' && <><div className="studio-card">
        <h3>作者与关键词图谱</h3>
        <p>
          从当前书目建立作者和关键词导航。作者未提供唯一标识时保留独立身份，避免同名误合并。
        </p>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void task.run(() => send(base(pid) + "/metadata-graph", {}))
          }
        >
          更新书目关系图谱
        </button>
      </div>
      <div className="studio-card">
        <h3>磁盘缓存与孤立资源</h3>
        <p>原始资料、论文正文与历史版本不属于可再生缓存。</p>
        <button
          className="btn"
          disabled={busy}
          onClick={() => void task.run(load)}
        >
          重新统计
        </button>
        {cache && (
          <ul className="studio-cache-list">
            {cache.categories.map((item: Row) => (
              <li key={item.id}>
                <span>
                  {{
                    previews: "原页预览",
                    temporary: "临时产物",
                    ocr: "OCR 缓存",
                    models: "本地模型",
                  }[item.id as string] || item.id}{" "}
                  · {(item.bytes / 1024 / 1024).toFixed(1)} MB · {item.files}{" "}
                  个文件
                </span>
                <button
                  className="btn"
                  disabled={busy || !item.bytes}
                  onClick={() =>
                    void task.run(async () => {
                      await send("/studio/cache/clear", {
                        category: item.id,
                        expected_bytes: item.bytes,
                      });
                      await load();
                    })
                  }
                >
                  清理并按需重建
                </button>
              </li>
            ))}
          </ul>
        )}
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void task.run(async () =>
              setOrphans(await api("/studio/cache/orphans")),
            )
          }
        >
          预览无人引用的资源
        </button>
        {orphans && (
          <div>
            <p>
              发现 {orphans.items.length} 个无人引用的对象，占{" "}
              {(orphans.bytes / 1024 / 1024).toFixed(2)}{" "}
              MB。历史记录引用的对象继续保留。
            </p>
            <button
              className="btn"
              disabled={busy || !orphans.items.length}
              onClick={() =>
                void task.run(async () => {
                  await send("/studio/cache/orphans", {
                    fingerprint: orphans.fingerprint,
                  });
                  setOrphans(null);
                  await load();
                })
              }
            >
              回收这批孤立资源
            </button>
            <button className="btn" onClick={() => setOrphans(null)}>
              保留
            </button>
          </div>
        )}
      </div></>}
    </section>
  );
}
