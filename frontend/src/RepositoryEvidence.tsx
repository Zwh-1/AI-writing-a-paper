import { useEffect, useState } from "react";
import { get, post, label, parse, useResource, Row } from "./writingShared";
import ProjectRetrievalPanel from "./writing/ProjectRetrievalPanel";
import { useRetrievalScope } from "./writing/useRetrievalScope";
import ProjectEvidenceGovernance from "./ProjectEvidenceGovernance";

export default function RepositoryEvidence({
  pid,
  epoch,
  onChange,
  onError,
}: {
  pid: string;
  epoch: number;
  onChange: () => void;
  onError: (s: string) => void;
}) {
  const repos = useResource(pid, "/repositories", epoch),
    snaps = useResource(pid, "/snapshots", epoch),
    evidence = useResource(pid, "/evidence", epoch),
    state = useResource(pid, "/writing-state", epoch),
    rules = useResource(pid, "/rules", epoch),
    references = useResource(pid, "/references", epoch);
  const [root, setRoot] = useState(""),
    [allow, setAllow] = useState(false),
    [selected, setSelected] = useState(""),
    [query, setQuery] = useState(""),
    [hits, setHits] = useState<Row[]>([]),
    [view, setView] = useState<Row | null>(null),
    [mapView, setMapView] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [author, setAuthor] = useState("");
  const sid = selected || state.data?.target_snapshot_id || snaps.data?.[0]?.id;
  const beginAction = useRetrievalScope(JSON.stringify([pid, sid, query]));
  const rangeKey = (hit: Row) => JSON.stringify([hit.snapshot_id, hit.path, hit.char_start ?? hit.line_start, hit.char_end ?? hit.line_end]);
  const [sourceKind, setSourceKind] = useState("working_directory"),
    [searched, setSearched] = useState(false);
  const [symbolView, setSymbolView] = useState<Row | null>(null);
  const [gitRef, setGitRef] = useState("");
  useEffect(() => {
    setSelected("");
  }, [pid]);
  useEffect(() => {
    setHits([]);
    setBusy(false);
    setSearched(false);
  }, [pid, sid, query]);
  useEffect(() => {
    setView(null);
    setMapView(null);
    setSymbolView(null);
    setSearched(false);
  }, [pid, sid]);
  async function act(fn: (isCurrent: () => boolean) => Promise<any>, changed = true) {
    const isCurrent = beginAction();
    setBusy(true);
    try {
      await fn(isCurrent);
      if (isCurrent() && changed) onChange();
    } catch (e) {
      if (isCurrent()) onError((e as Error).message);
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }
  return (
    <div className="wa-stack">
      <ProjectEvidenceGovernance pid={pid} snapshotId={sid} onError={onError} />
      <ProjectRetrievalPanel
        pid={pid}
        epoch={epoch}
        snapshotId={sid}
        onChange={onChange}
        onError={onError}
      />
      <section className="wa-card">
        <h3>当前项目写作依据</h3>
        <p>
          项目规则、资料片段和文献会自动进入章节写作上下文；这里的登记用于确认来源范围，不需要复制到写作任务。
        </p>
        <div className="wa-project-evidence">
          <div>
            <strong>写作规范</strong>
            <ul>
              {((rules.data?.rules ?? rules.data?.items ?? []) as Row[])
                .slice(0, 6)
                .map((r) => (
                  <li key={r.id}>
                    {r.statement}
                    <small>
                      {label(r.modality)} · {r.scope}
                    </small>
                  </li>
                ))}
            </ul>
            {!((rules.data?.rules ?? rules.data?.items ?? []) as Row[])
              .length && <p>尚未加载规则工作区。</p>}
          </div>
          <div>
            <strong>文献与资料</strong>
            <ul>
              {(references.data ?? []).slice(0, 6).map((r: Row) => (
                <li key={r.id}>
                  {parse(r.metadata)?.title || "未命名文献"}
                  <small>{r.file_id ? "已关联原文" : "仅有书目信息"}</small>
                </li>
              ))}
            </ul>
            {!(references.data ?? []).length && <p>尚未登记文献。</p>}
          </div>
        </div>
      </section>
      <section className="wa-card">
        <h3>研究项目来源</h3>
        <p>
          选择本机项目目录。冻结后的代码有独立版本，工作目录变化不会改写已有证据。
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => {
              const r = await post(pid, "/repositories", {
                root,
                source_kind: sourceKind,
                egress: allow ? "selected_content" : "local_only",
              });
              await post(
                pid,
                `/repositories/${r.id}/snapshots`,
                sourceKind === "git_commit"
                  ? { mode: "git_commit", ref: gitRef.trim() }
                  : {},
              );
            });
          }}
        >
          <label>
            项目目录
            <input
              aria-label="项目代码目录"
              value={root}
              onChange={(e) => setRoot(e.target.value)}
              required
            />
          </label>
          <label>
            来源类型
            <select
              value={sourceKind}
              onChange={(e) => setSourceKind(e.target.value)}
            >
              <option value="working_directory">当前工作目录</option>
              <option value="frozen_copy">冻结副本</option>
              <option value="git_commit">Git 提交来源</option>
              <option value="imported_package">导入包</option>
            </select>
          </label>
          {(sourceKind === "git_commit" ||
            (repos.data ?? []).some(
              (r: Row) => r.source_identity?.source_kind === "git_commit",
            )) && (
            <label>
              Git 提交引用
              <input
                aria-label="Git 提交引用"
                value={gitRef}
                onChange={(e) => setGitRef(e.target.value)}
                required={sourceKind === "git_commit"}
                placeholder="明确填写提交、标签或分支引用"
              />
            </label>
          )}
          <label className="wa-check">
            <input
              type="checkbox"
              checked={allow}
              onChange={(e) => setAllow(e.target.checked)}
            />
            允许将选定代码证据发送到已配置的模型与接口
          </label>
          <button disabled={busy} className="wa-button" type="submit">
            绑定并冻结来源
          </button>
        </form>
        {(repos.data ?? []).map((r: Row) => (
          <div className="wa-row" key={r.id}>
            <span className="wa-wrap">{r.root_path_local}</span>
            <label>
              声明来源类型
              <select
                aria-label={`声明来源类型 ${r.root_path_local}`}
                disabled={busy}
                value={r.source_identity?.source_kind || "unknown"}
                onChange={(e) =>
                  void act(() =>
                    post(
                      pid,
                      `/repositories/${r.id}/source-identity`,
                      {
                        source_kind: e.target.value,
                        origin_root: r.root_path_local,
                        copied_from: r.source_identity?.copied_from || "",
                        copied_at: r.source_identity?.copied_at || null,
                      },
                      "PATCH",
                    ),
                  )
                }
              >
                <option value="unknown">待确认</option>
                <option value="working_directory">工作目录</option>
                <option value="git_commit">Git 提交</option>
                <option value="frozen_copy">冻结副本</option>
                <option value="imported_package">导入包</option>
              </select>
            </label>
            <span>
              {r.egress_policy === "local_only" ? "仅本机" : "允许选定内容外发"}
            </span>
            <button
              disabled={
                busy ||
                (r.source_identity?.source_kind === "git_commit" &&
                  !gitRef.trim())
              }
              onClick={() =>
                void act(() =>
                  post(
                    pid,
                    `/repositories/${r.id}/snapshots`,
                    r.source_identity?.source_kind === "git_commit"
                      ? { mode: "git_commit", ref: gitRef.trim() }
                      : {},
                  ),
                )
              }
            >
              更新快照
            </button>
            <button
              disabled={busy}
              onClick={() =>
                void act(() =>
                  post(
                    pid,
                    `/repositories/${r.id}`,
                    {
                      egress:
                        r.egress_policy === "local_only"
                          ? "selected_content"
                          : "local_only",
                    },
                    "PATCH",
                  ),
                )
              }
            >
              {r.egress_policy === "local_only"
                ? "允许选定证据外发"
                : "禁止外发"}
            </button>
          </div>
        ))}
        {repos.error && <p role="alert">{repos.error}</p>}
      </section>
      <section className="wa-card">
        <h3>冻结版本与覆盖</h3>
        <select
          aria-label="来源快照"
          value={sid ?? ""}
          onChange={(e) => {
            setSelected(e.target.value);
            setHits([]);
            setMapView(null);
            setView(null);
          }}
        >
          <option value="">请选择</option>
          {(snaps.data ?? []).map((s: Row) => (
            <option key={s.id} value={s.id}>
              {s.created_at} · {label(s.state)} · {s.id.slice(0, 8)}
            </option>
          ))}
        </select>
        <div className="wa-actions">
          <button
            disabled={!sid || busy}
            onClick={() =>
              void act(async (isCurrent) => {
                const value = await get(pid, `/snapshots/${sid}`);
                if (isCurrent()) setView(value);
              })
            }
          >
            查看覆盖清单
          </button>
          <button
            disabled={!sid || busy}
            onClick={() =>
              void act(async (isCurrent) => {
                const value = await get(pid, `/snapshots/${sid}/project-map`);
                if (isCurrent()) setMapView(value);
              }, false)
            }
          >
            查看项目功能地图
          </button>
          <button
            disabled={!sid || busy}
            onClick={() =>
              void act(async () => {
                const s = await get(pid, "/writing-state");
                await post(
                  pid,
                  "/writing-state",
                  { target_snapshot_id: sid, expected_revision: s.revision },
                  "PATCH",
                );
              })
            }
          >
            设为研究基线
          </button>
        </div>
        <form
          className="wa-row"
          onSubmit={(e) => {
            e.preventDefault();
            void act(async (isCurrent) => {
              const results = await get(
                  pid,
                  `/snapshots/${sid}/search?q=${encodeURIComponent(query)}`,
              );
              if (isCurrent()) {
                if (!Array.isArray(results)) throw new Error("检索结果格式无效，请刷新后重试。");
                setHits(results);
                setSearched(true);
              }
            }, false);
          }}
        >
          <input
            aria-label="代码检索"
            placeholder="函数、条件、功能或关键词"
            value={query}
            maxLength={10000}
            onChange={(e) => setQuery(e.target.value)}
            required
          />
          <button disabled={!sid || busy}>检索冻结代码</button>
        </form>
        {searched && !hits.length && (
          <p className="wa-notice">
            本次没有命中。请尝试具体角色、业务动作、表名或函数名；没有命中不代表项目没有该功能。
          </p>
        )}
        {hits.map((h: Row) => (
          <article className="wa-source" key={rangeKey(h)}>
            <strong>
              {h.path}:{h.line_start}–{h.line_end}
            </strong>
            <p>
              命中通道：
              {Object.keys(h.channel_ranks || {})
                .map(
                  (key) =>
                    (
                      ({
                        original_text: "原文关键词",
                        path_and_symbol: "路径与符号",
                        exact_symbol: "精确符号定义",
                        exact_path: "精确路径",
                        path_coverage: "路径关键词覆盖",
                        translated_path_coverage: "项目术语路径覆盖",
                        continuation: "定向续读",
                        static_import_navigation: "静态导入线索",
                      }) as Row
                    )[key] || key,
                )
                .join("、") || "路径或符号"}{" "}
              ·{" "}
              {h.complete_lines === false
                ? `部分行，精确字符范围 ${h.char_start}–${h.char_end}`
                : "完整行范围"}{" "}
              · 搜索预览，尚未授予语义支持
            </p>
            {h.text_warnings?.length > 0 && (
              <p className="wa-notice">{h.text_warnings.join("；")}</p>
            )}
            <pre>{h.text}</pre>
            <button
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  await post(pid, `/snapshots/${sid}/read-range`, {
                    path: h.path,
                    line_start: h.line_start,
                    line_end: h.line_end,
                    char_start: h.char_start,
                    char_end: h.char_end,
                    register: true,
                  });
                })
              }
            >
              登记为本项目依据
            </button>
            {h.more_lines_available && !h.continuation_loaded && (
              <button
                disabled={busy}
                onClick={() =>
                  void act(async (isCurrent) => {
                    const start = h.next_line;
                    const body: Row = {
                      path: h.path,
                      line_start: start,
                      line_end: Math.min(h.total_lines, start + 109),
                      register: true,
                    };
                    if (h.complete_lines === false) {
                      body.line_end = start;
                      body.char_start = h.next_char;
                      body.char_end = Math.min(
                        h.next_line_char_end,
                        h.next_char + 1500,
                      );
                    }
                    const more = await post(
                      pid,
                      `/snapshots/${sid}/read-range`,
                      body,
                    );
                    if (!isCurrent()) return;
                    setHits((previous) => {
                      const seen = new Set(previous.map(rangeKey));
                      const additions = more.items.filter((item: Row) => !seen.has(rangeKey(item))).map((item: Row) => ({ ...item, channel_ranks: { continuation: 1 } }));
                      return [...previous.map(item => rangeKey(item) === rangeKey(h) ? { ...item, continuation_loaded: true } : item), ...additions];
                    });
                  })
                }
              >
                继续补读并登记
              </button>
            )}
          </article>
        ))}
        {mapView && (
          <section className="wa-project-map" aria-label="持久项目功能地图">
            <h4>持久项目功能地图</h4>
            <p>
              快照 {mapView.snapshot_id?.slice(0, 8)} · {mapView.file_count}{" "}
              个文件 · 本次新增索引内容 {mapView.indexed_content_count} 份 ·{" "}
              {mapView.version}
            </p>
            <div className="wa-map-categories">
              {(mapView.categories ?? []).map((item: Row) => (
                <span key={item.category}>
                  {label(item.category)} {item.count}
                </span>
              ))}
            </div>
            {mapView.features?.length > 0 && (
              <>
                <h5>已缓存的项目理解</h5>
                <ul>
                  {mapView.features.map((feature: Row, index: number) => (
                    <li key={`${feature.section_id}-${feature.kind}-${index}`}>
                      <strong>{feature.name || feature.question_id}</strong>
                      <small>
                        {feature.kind === "workflow" ? "工作流" : "章节观察"} ·{" "}
                        {feature.evidence_ids?.length ?? 0} 项原文依据
                      </small>
                      {feature.summary && <p>{feature.summary}</p>}
                      {feature.steps?.map((step: Row, i: number) => (
                        <p key={i}>
                          {i + 1}. {step.description}{" "}
                          <small>依据：{step.evidence_ids.join("、")}</small>
                        </p>
                      ))}
                      {feature.limitations?.length > 0 && (
                        <small>边界：{feature.limitations.join("；")}</small>
                      )}
                    </li>
                  ))}
                </ul>
              </>
            )}
            <h5>文件与关系</h5>
            <ul>
              {(mapView.items ?? []).map((item: Row) => (
                <li key={item.relative_path}>
                  <strong>{item.title}</strong>
                  <small>
                    {item.category} · {item.relative_path} · {item.line_count}{" "}
                    行
                  </small>
                  {item.summary && <p>{item.summary}</p>}
                  {item.symbols?.length > 0 && (
                    <small>
                      符号：
                      {item.symbols
                        .slice(0, 10)
                        .map((symbol: Row) => symbol.symbol)
                        .join("、")}
                    </small>
                  )}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void act(async (isCurrent) => {
                        const value = await get(
                          pid,
                          `/snapshots/${sid}/symbols-page?path=${encodeURIComponent(item.relative_path)}`,
                        );
                        if (isCurrent()) setSymbolView({ ...value, path: item.relative_path });
                      }, false)
                    }
                  >
                    查看此文件全部符号
                  </button>
                  {item.relations?.length > 0 && (
                    <small>
                      静态关系：
                      {item.relations
                        .slice(0, 8)
                        .map(
                          (edge: Row) =>
                            `${edge.direction === "outgoing" ? "引用" : "被引用"} ${edge.path || "未解析"}`,
                        )
                        .join("；")}
                    </small>
                  )}
                </li>
              ))}
            </ul>
            {mapView.has_more && mapView.next_cursor && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void act(async (isCurrent) => {
                    const more = await get(
                      pid,
                      `/snapshots/${sid}/project-map?cursor=${encodeURIComponent(mapView.next_cursor)}`,
                    );
                    if (!isCurrent()) return;
                    setMapView((previous) =>
                      previous
                        ? {
                            ...more,
                            items: [...previous.items, ...more.items],
                            features: previous.features,
                          }
                        : more,
                    );
                  }, false)
                }
              >
                加载更多项目文件
              </button>
            )}
            {mapView.has_more && !mapView.next_cursor && (
              <p>当前显示限定数量的相关文件，请缩小检索问题以继续定位。</p>
            )}
            {!mapView.items?.length && !mapView.features?.length && (
              <p>此快照没有可建立地图的源文件。</p>
            )}
          </section>
        )}
        {symbolView && (
          <details open className="wa-source">
            <summary>{symbolView.path} 的符号与定位</summary>
            {symbolView.coverage?.complete === false && (
              <p className="wa-notice">
                当前仅列出已建立的静态符号。解析存在缺口或仅提供结构导航，不能据此认定未列出的功能不存在。
              </p>
            )}
            <ul>
              {(symbolView.items ?? []).map((symbol: Row) => (
                <li key={symbol.id}>
                  {symbol.symbol} · 第 {symbol.line_start}–{symbol.line_end} 行
                  · {symbol.parser_version}
                </li>
              ))}
            </ul>
            {symbolView.has_more && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void act(async (isCurrent) => {
                    const more = await get(
                      pid,
                      `/snapshots/${sid}/symbols-page?path=${encodeURIComponent(symbolView.path)}&cursor=${symbolView.next_cursor}`,
                    );
                    if (!isCurrent()) return;
                    setSymbolView((previous) =>
                      previous
                        ? {
                            ...more,
                            path: previous.path,
                            items: [...previous.items, ...more.items],
                          }
                        : more,
                    );
                  }, false)
                }
              >
                继续加载符号
              </button>
            )}
          </details>
        )}
        {view && (
          <details open>
            <summary>快照清单</summary>
            <p>
              纳入 {view.manifest?.files?.length ?? 0} 个文件；覆盖：
              {view.manifest?.coverage === "complete"
                ? "当前纳入范围完整"
                : "存在缺口"}
              ；失败/限制 {view.manifest?.gaps?.length ?? 0} 项。
            </p>
            <p>
              原始内容质量提示：
              {
                (view.manifest?.files ?? []).filter(
                  (f: Row) => f.text_warnings?.length,
                ).length
              }
              个文件；原文已含替换字符时会保留原样，不猜测修复。
            </p>
            <pre>{JSON.stringify(view.manifest?.gaps ?? [], null, 2)}</pre>
            <p>
              规则文件：
              {(view.manifest?.rules ?? [])
                .map((r: Row) => r.path)
                .join("、") || "未发现；不能假定已加载额外规则"}
            </p>
          </details>
        )}
      </section>
      <section className="wa-card">
        <h3>已有证据</h3>
        <p>
          源码观察、测试定义与实际运行结果分别保存；登记来源不会自动确认论文结论。
        </p>
        {(evidence.data ?? []).map((e: Row) => (
          <details key={e.id}>
            <summary>
              {label(e.kind)} ·{" "}
              {e.payload?.title ||
                parse(e.locator_json).path ||
                e.id.slice(0, 8)}{" "}
              · {label(e.validity)}
            </summary>
            <p>证据编号：{e.id}</p>
            {e.payload?.text_warnings?.length > 0 && (
              <p className="wa-notice">{e.payload.text_warnings.join("；")}</p>
            )}
            <pre>{e.payload?.text ?? JSON.stringify(e.payload, null, 2)}</pre>
            <p>条件：{(e.conditions ?? []).join("；") || "尚未补充额外条件"}</p>
            <button
              onClick={() =>
                void act(() =>
                  post(
                    pid,
                    `/evidence/${e.id}`,
                    {
                      validity:
                        e.validity === "revoked" ? "current" : "revoked",
                    },
                    "PATCH",
                  ),
                )
              }
            >
              {e.validity === "revoked" ? "恢复此依据" : "撤回此依据"}
            </button>
          </details>
        ))}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => {
              await post(pid, "/evidence", {
                kind: "author_statement",
                origin_type: "author",
                text: author,
              });
              setAuthor("");
            });
          }}
        >
          <label>
            研究意图或作者说明
            <textarea
              value={author}
              onChange={(e) => setAuthor(e.target.value)}
              placeholder="只用于记录研究问题、意图或作者声明，不自动视为测试或部署结果"
              required
            />
          </label>
          <button disabled={busy}>登记作者说明</button>
        </form>
      </section>
    </div>
  );
}
