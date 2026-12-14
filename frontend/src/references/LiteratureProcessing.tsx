import { useEffect, useState } from "react";
import { BookOpen, FileDown, ScanText, Upload, Search } from "lucide-react";
import { api, apiUrl, send, downloadPost, request } from "../api/client";
import { useWorkspaceResource } from "../workspace/useWorkspaceResource";
import type { Row } from "../workspace/types";
import "./literatureProcessing.css";

const status: Record<string, string> = {
  candidate: "待复核",
  published: "已发布",
  superseded: "历史版",
  pending: "待核对",
  reviewed: "已核对",
  excluded: "已排除",
  failed: "处理失败",
  ready: "已提取",
  parsing: "解析中",
  queued: "等待解析",
  complete: "已识别",
  unavailable: "不可用",
  not_needed: "无需识别",
  unknown: "未知",
};
const label = (key: string) => status[key] || key || "历史版";
const fieldNames: Record<string, string> = {
  title: "题名",
  authors: "作者",
  year: "年份",
  doi: "DOI",
  journal: "期刊或来源",
};
const issueNames: Record<string, string> = {
  reading_order_needs_review: "核对阅读顺序",
  boundary_inferred: "段落边界待核对",
  possible_continuation: "可能跨段或跨页",
  missing_figure: "缺少图形",
  missing_formula: "缺少公式",
  missing_table: "缺少表格",
  unreliable_character_mapping: "字符映射异常",
  transcript_needs_original_comparison: "转录待核对",
  formula_needs_original_review: "公式待核对",
  figure_requires_original_view: "图形待核对",
};
const issues = (list: string[]) =>
  list.map((i) => issueNames[i] || i).join(" · ");
const title = (row: Row) =>
  row.references?.[0]?.metadata?.title || row.file.name;
const names = (v: any) => (Array.isArray(v) ? v.join("，") : String(v ?? ""));
const location = (b: Row) =>
  b.physical_page_number
    ? `物理页 ${b.physical_page_number}`
    : `段落组 ${b.locator.page}`;

type Props = {
  pid: string;
  tick: number;
  fileId?: string;
  onSource: (file: Row, page: number) => void;
};
export default function LiteratureProcessing({
  pid,
  tick,
  fileId,
  onSource,
}: Props) {
  const root = `/projects/${pid}/literature-library`,
    imports = `/projects/${pid}/evidence-knowledge/imports`;
  const catalog = useWorkspaceResource<Row>(root, tick);
  const [fid, setFid] = useState(fileId || ""),
    [version, setVersion] = useState(""),
    [page, setPage] = useState(1),
    [uid, setUid] = useState("");
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [error, setError] = useState("");
  const [who, setWho] = useState(""),
    [why, setWhy] = useState(""),
    [query, setQuery] = useState(""),
    [include, setInclude] = useState(false),
    [reviewed, setReviewed] = useState(false);
  const [side, setSide] = useState("text"),
    [mode, setMode] = useState("read"),
    [draft, setDraft] = useState(""),
    [printed, setPrinted] = useState(""),
    [checked, setChecked] = useState(false);
  const [preview, setPreview] = useState<Row | null>(null),
    [reuse, setReuse] = useState<Row[]>([]),
    [selected, setSelected] = useState<string[]>([]),
    [history, setHistory] = useState<Row | null>(null);
  const [metadata, setMetadata] = useState<Row>({}),
    [confirmed, setConfirmed] = useState<string[]>([]),
    [filters, setFilters] = useState<Row>({}),
    [hits, setHits] = useState<Row[]>([]),
    [diff, setDiff] = useState<Row | null>(null);
  const rows: Row[] = catalog.data?.documents || [],
    enabled = !!catalog.data?.enabled;
  const filtered = rows.filter((r) =>
    [title(r), r.file.name, ...Object.values(r.references[0]?.metadata || {})]
      .join(" ")
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  const doc = filtered.find((r) => r.file.id === fid) || filtered[0],
    file = doc?.file,
    book = doc?.references[0];
  const versions: Row[] = doc?.versions || [];
  const id =
    versions.find((r) => r.id === version)?.id ||
    versions.find((r) => r.publication_state === "candidate")?.id ||
    doc?.current_parse_id ||
    versions[0]?.id;
  const path = id ? `${root}/versions/${id}` : "";
  const details = useWorkspaceResource<Row>(path, tick),
    impact = useWorkspaceResource<Row>(path ? path + "/impact" : "", tick);
  const projection = useWorkspaceResource<Row>(
    path ? `${path}/projection?page=${page}&limit=5000` : "",
    tick,
  );
  const item = details.data?.parse?.id === id ? details.data : null,
    quality = item?.quality,
    canEdit = item?.review?.state === "candidate";
  const blocks: Row[] =
      projection.data?.parse_id === id ? projection.data?.blocks || [] : [],
    block = blocks.find((b) => b.unit_id === uid) || blocks[0];
  const currentPage = projection.data?.pages?.find(
      (p: Row) => p.page_number === page,
    ),
    box = block?.locator.bbox,
    size = block?.locator.page_size;
  const whoWhy = { reviewer: who.trim(), reason: why.trim() },
    canSave = !!who.trim() && !!why.trim() && !busy;
  const errors =
    error || catalog.error || details.error || projection.error || impact.error;
  useEffect(() => {
    setReviewed(false);
    setDiff(null);
    setHistory(null);
  }, [id, item?.snapshot_hash]);
  useEffect(() => {
    setDraft(block?.text || "");
    setPrinted(block?.printed_page_label || "");
    setChecked(false);
  }, [block?.unit_id]);
  useEffect(() => {
    setMetadata(
      Object.fromEntries(
        Object.keys(fieldNames).map((k) => [k, names(book?.metadata?.[k])]),
      ),
    );
    setConfirmed([]);
  }, [book?.id, book?.revision, file?.id]);
  function go(fileId: string, parse = "", n = 1, unit = "") {
    setFid(fileId);
    setVersion(parse);
    setPage(n);
    setUid(unit);
    setMode("read");
    setQuery("");
    setHistory(null);
  }
  async function run(task: () => Promise<any>, success = "") {
    if (busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await task();
      setMessage(typeof result === "string" ? result : success);
      return result;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function adopt(result: Row) {
    await catalog.load();
    setVersion(result.parse?.id || result.parse_id);
    setUid(result.unit_id || "");
    setReviewed(false);
    setMode("read");
  }
  const correction = (fields: Row) =>
    run(async () => {
      const result = await send(path + "/corrections", {
        ...whoWhy,
        expected_revision: item?.review.revision,
        ...fields,
      });
      await adopt(result);
    }, "已保存到新候选，正式版保持可用");
  const edit = (fields: Row) =>
    correction({
      unit_id: block.unit_id,
      expected_hash: block.content_hash,
      text: draft,
      printed_page_label: printed.trim() || null,
      compared_original: checked,
      ...fields,
    });
  const move = (delta: number) =>
    run(async () => {
      const { order } = await api(path + "/order");
      const i = order.indexOf(block.unit_id);
      if (i + delta < 0 || i + delta >= order.length)
        throw Error("已经到达文献边界");
      [order[i], order[i + delta]] = [order[i + delta], order[i]];
      const r = await send(path + "/corrections", {
        ...whoWhy,
        expected_revision: item?.review.revision,
        order,
      });
      await adopt(r);
    }, "已保存新的阅读顺序");
  const upload = (files: FileList) =>
    run(async () => {
      const form = new FormData();
      Array.from(files).forEach((f) => form.append("files", f));
      setPreview(
        await api(imports + "/preview", { method: "POST", body: form }),
      );
    });
  const [batch, setBatch] = useState<string[]>([]);
  const chosen = rows.filter((r) => batch.includes(r.file.id) && !r.historical);
  const published = rows
    .filter((r) => r.current_parse_id && !r.historical)
    .map((r) => r.current_parse_id);
  const exportIds = batch.length
    ? chosen.map((r) => r.current_parse_id).filter(Boolean)
    : published;
  const sourceMd = useWorkspaceResource<Row>(
    mode === "markdown" && path ? path + "/projection?limit=1" : "",
    tick,
  );
  useEffect(() => {
    if (uid && block?.unit_id === uid && mode === "read")
      document
        .getElementById(`lit-${uid}`)
        ?.scrollIntoView({ block: "center" });
  }, [block?.unit_id, uid, mode]);
  return (
    <section className="lit-desk" aria-label="全文预处理">
      <header className="lit-heading">
        <div>
          <h2>
            <ScanText size={21} />
            全文预处理
          </h2>
          <p>
            {rows.length} 份研究原件 · {published.length} 份有可读版本 ·{" "}
            {
              rows.filter((r) =>
                r.versions.some(
                  (v: Row) => v.publication_state === "candidate",
                ),
              ).length
            }{" "}
            份待复核
          </p>
        </div>
        <div className="lit-tools">
          <button
            className="btn"
            disabled={busy}
            onClick={() => void catalog.load()}
          >
            刷新目录
          </button>
          <button
            className={enabled ? "btn" : "btn primary"}
            disabled={busy || catalog.loading}
            onClick={() =>
              run(
                () =>
                  send(
                    root + "/settings",
                    { paused: enabled ? !catalog.data?.paused : false },
                    "PUT",
                  ),
                "项目设置已更新",
              )
            }
          >
            {!enabled
              ? "启用文献预处理"
              : catalog.data?.paused
                ? "恢复发布"
                : "暂停发布"}
          </button>
        </div>
      </header>
      {!enabled && (
        <p className="lit-info">
          启用后，新文献先生成候选，复核发布后可供正式检索。已有版本继续可读。
        </p>
      )}
      {enabled && (
        <div className="lit-tools">
          <label className="btn">
            <Upload size={15} />
            导入文献
            <input
              type="file"
              hidden
              multiple
              accept=".md,.txt,.docx,.pdf"
              disabled={busy}
              onChange={(e) => {
                if (e.target.files?.length) void upload(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
          <button
            className="btn"
            disabled={busy}
            onClick={() =>
              run(async () => {
                const items = (await api(root + "/reuse")).references;
                setReuse(items);
                setSelected([]);
                return items.length ? "请选择需复用的文献" : "没有可复用的文献";
              })
            }
          >
            从其他项目复用
          </button>
          <button
            className="btn"
            disabled={busy || !exportIds.length || exportIds.length > 100}
            onClick={() =>
              run(
                () =>
                  downloadPost(
                    root + "/reading-packs",
                    { versions: exportIds, include_original: include },
                    "文献阅读包.zip",
                  ),
                "已生成批量阅读包",
              )
            }
          >
            批量导出可读版本（{exportIds.length}）
          </button>
          <label>
            <input
              type="checkbox"
              checked={include}
              onChange={(e) => setInclude(e.target.checked)}
            />
            附原件
          </label>
        </div>
      )}
      {enabled && (
        <div className="lit-tools lit-author">
          <input
            aria-label="复核人"
            placeholder="复核人"
            value={who}
            onChange={(e) => setWho(e.target.value)}
          />
          <input
            aria-label="处理原因"
            placeholder="本次处理原因或书目来源"
            value={why}
            onChange={(e) => setWhy(e.target.value)}
          />
        </div>
      )}
      {errors && (
        <p role="alert" className="lit-warning">
          {errors}
        </p>
      )}
      {(busy || message) && (
        <p className="lit-info" role="status">
          {busy ? "正在处理，请稍候…" : message}
        </p>
      )}
      {preview && (
        <section className="lit-card">
          <h3>导入预览</h3>
          {preview.items.map((r: Row) => (
            <div className="lit-tools" key={r.index}>
              {r.name}{" "}
              {r.error ||
                (r.duplicate ? "已存在，将复用" : r.sha256?.slice(0, 10))}
              {!r.duplicate && !!r.same_name.length && (
                <select
                  aria-label="同名文件处理"
                  value={r.choice || ""}
                  onChange={(e) =>
                    setPreview({
                      ...preview,
                      items: preview.items.map((v: Row) =>
                        v.index === r.index
                          ? { ...v, choice: e.target.value }
                          : v,
                      ),
                    })
                  }
                >
                  <option value="">同名不同内容，请选择</option>
                  <option value="independent">独立文献</option>
                  {r.same_name.map((v: Row) => (
                    <option key={v.id} value={v.id}>
                      新增版本 · {v.id.slice(0, 8)}
                    </option>
                  ))}
                </select>
              )}
            </div>
          ))}
          <div className="lit-tools">
            <button
              className="btn primary"
              disabled={busy}
              onClick={() =>
                run(async () => {
                  await send(`${imports}/${preview.id}/commit`, {
                    egress: "local_only",
                    items: preview.items.map((r: Row) => ({
                      index: r.index,
                      include: !r.error,
                      resolution:
                        r.choice === "independent"
                          ? "independent"
                          : r.choice
                            ? "version"
                            : undefined,
                      reference_id: r.choice,
                      ...whoWhy,
                    })),
                  });
                  setPreview(null);
                  await catalog.load();
                }, "已登记原件，基础解析完成后请建立候选")
              }
            >
              确认本地导入
            </button>
            <button className="btn" onClick={() => setPreview(null)}>
              取消
            </button>
          </div>
        </section>
      )}
      {!!reuse.length && (
        <div className="lit-card">
          <h3>选择原件与书目</h3>
          <p>仅在本机登记。原项目的引用、审核结论和外发许可不会转移。</p>
          <div className="lit-choices">
            {reuse.map((r) => (
              <label key={r.reference_id}>
                <input
                  type="checkbox"
                  disabled={!!r.duplicate}
                  checked={selected.includes(r.reference_id)}
                  onChange={(e) =>
                    setSelected(
                      e.target.checked
                        ? [...selected, r.reference_id]
                        : selected.filter((i) => i !== r.reference_id),
                    )
                  }
                />
                {r.name} · {r.archived ? "归档" : ""}
                {r.title} {r.duplicate ? " · 已存在" : ""}
              </label>
            ))}
          </div>
          <div className="lit-tools">
            <button
              className="btn primary"
              disabled={busy || !selected.length}
              onClick={() =>
                run(async () => {
                  await send(root + "/reuse", {
                    confirmed: true,
                    references: reuse.filter((r) =>
                      selected.includes(r.reference_id),
                    ),
                  });
                  setReuse([]);
                  await catalog.load();
                }, "已复用所选文献，等待本地解析")
              }
            >
              确认复用 {selected.length} 篇
            </button>
            <button className="btn" onClick={() => setReuse([])}>
              取消
            </button>
          </div>
        </div>
      )}
      <details className="lit-card">
        <summary>
          <Search size={15} /> 检索已发布全文
        </summary>
        <form
          className="lit-tools"
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              const result = (
                await request<Row>(root + "/search", {
                  method: "POST",
                  body: JSON.stringify(filters),
                })
              ).data;
              const found = Array.isArray(result) ? result : result.items;
              setHits(found);
              return `找到 ${found.length} 条定位结果 · ${result.retrieval_mode === "hybrid" ? "混合检索" : "关键词检索"}`;
            });
          }}
        >
          {Object.entries({
            query: "关键词",
            authors: "作者",
            year: "年份",
            journal: "来源",
            category: "分类",
          }).map(([k, v]) => (
            <input
              key={k}
              aria-label={v}
              placeholder={v}
              required={k === "query"}
              value={filters[k] || ""}
              onChange={(e) => setFilters({ ...filters, [k]: e.target.value })}
            />
          ))}
          <select
            aria-label="核对状态"
            value={filters.state || "all"}
            onChange={(e) => setFilters({ ...filters, state: e.target.value })}
          >
            <option value="all">全部核对状态</option>
            <option value="reviewed">已核对</option>
            <option value="pending">待核对</option>
          </select>
          <button className="btn">检索</button>
        </form>
        {hits.map((h) => (
          <button
            className="lit-hit"
            key={h.id}
            onClick={() =>
              go(h.file_id, h.parse_id, h.page_number, h.knowledge_unit_id)
            }
          >
            {h.reference_title} ·{" "}
            {Array.isArray(h.heading_path)
              ? h.heading_path.join(" / ")
              : h.heading_path}{" "}
            · {h.locator?.physical_page ? "物理页" : "段落组"} {h.page_number} ·{" "}
            {label(h.review_state)}
            <br />
            {h.preview_text}
          </button>
        ))}
      </details>
      {!rows.length && !catalog.loading ? (
        <div className="lit-empty">
          <BookOpen size={32} />
          <h3>暂无研究文献</h3>
          <p>
            可导入 PDF、DOCX、Markdown
            或纯文本，也可以选择其他项目中的研究文献。
          </p>
        </div>
      ) : (
        <div className="lit-grid">
          <aside className="lit-card lit-list">
            <input
              type="search"
              placeholder="筛选题名、作者或年份"
              aria-label="筛选文献"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {enabled && (
              <details>
                <summary>批量选择（{chosen.length}）</summary>
                {filtered
                  .filter((r) => !r.historical)
                  .map((r) => (
                    <label key={r.file.id} style={{ display: "block" }}>
                      <input
                        type="checkbox"
                        checked={batch.includes(r.file.id)}
                        onChange={(e) =>
                          setBatch(
                            e.target.checked
                              ? [...batch, r.file.id]
                              : batch.filter((k) => k !== r.file.id),
                          )
                        }
                      />
                      {title(r)}
                    </label>
                  ))}
                <button className="btn" onClick={() => setBatch([])}>
                  清空选择
                </button>
                <button
                  className="btn"
                  disabled={!chosen.length || busy}
                  onClick={() =>
                    run(async () => {
                      const failures: string[] = [];
                      for (const r of chosen) {
                        try {
                          await send(
                            `${root}/documents/${r.file.id}/candidates`,
                            {},
                          );
                        } catch (e) {
                          failures.push(`${title(r)} ${(e as Error).message}`);
                        }
                      }
                      await catalog.load();
                      return `候选就绪 ${chosen.length - failures.length}/${chosen.length} ${failures.join(" · ")}`;
                    })
                  }
                >
                  为所选建立候选
                </button>
              </details>
            )}
            {filtered.map((r) => (
              <button
                key={r.file.id}
                aria-pressed={file?.id === r.file.id}
                onClick={() => go(r.file.id)}
              >
                <strong>{title(r)}</strong>
                <small>
                  {r.file.extension} · {r.file.pages}{" "}
                  {r.file.extension === ".pdf" ? "页" : "组"} ·{" "}
                  {r.historical
                    ? "已替换"
                    : r.legacy_unreviewed
                      ? "历史版待核对"
                      : r.current_parse_id
                        ? "已发布"
                        : label(r.file.status)}
                  {r.versions.some(
                    (v: Row) => v.publication_state === "candidate",
                  )
                    ? " · 有候选"
                    : ""}
                </small>
              </button>
            ))}
          </aside>
          {file ? (
            <article className="lit-card lit-main">
              <h3>{title(doc)}</h3>
              <div className="lit-tools">
                <select
                  aria-label="解析版本"
                  value={id || ""}
                  onChange={(e) => go(file.id, e.target.value)}
                >
                  {!versions.length && <option value="">尚无解析版本</option>}
                  {versions.map((v) => (
                    <option key={v.id} value={v.id}>
                      {label(v.publication_state)} · {v.id.slice(0, 8)} ·{" "}
                      {v.created_at.slice(0, 10)}
                    </option>
                  ))}
                </select>
                <button
                  className="btn primary"
                  disabled={
                    !enabled ||
                    busy ||
                    file.status !== "ready" ||
                    doc.historical
                  }
                  onClick={() =>
                    run(
                      async () =>
                        adopt(
                          await send(
                            `${root}/documents/${file.id}/candidates`,
                            {},
                          ),
                        ),
                      "候选已就绪",
                    )
                  }
                >
                  建立候选
                </button>
                <button className="btn" onClick={() => onSource(file, page)}>
                  查看原件
                </button>
                {id && (
                  <button
                    className="btn"
                    disabled={busy}
                    onClick={() =>
                      run(
                        () =>
                          downloadPost(
                            path + "/reading-pack",
                            { include_original: include },
                            `原文阅读包-${id.slice(0, 8)}.zip`,
                          ),
                        "已生成原文阅读包",
                      )
                    }
                  >
                    <FileDown size={15} />
                    导出阅读包
                  </button>
                )}
              </div>
              {file.error && (
                <p role="alert" className="lit-warning">
                  {file.error} · 文件指纹 {file.sha256}
                </p>
              )}
              <div className="lit-modes">
                {Object.entries({
                  read: "原文对照",
                  markdown: "Markdown 全文",
                  quality: "质量检查",
                  meta: "书目字段",
                  publish: "版本与引用",
                }).map(([k, v]) => (
                  <button
                    key={k}
                    aria-pressed={mode === k}
                    onClick={() => setMode(k)}
                  >
                    {v}
                  </button>
                ))}
              </div>
              {mode === "markdown" ? (
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {sourceMd.error ||
                    (sourceMd.data?.parse_id === id
                      ? sourceMd.data?.markdown
                      : id
                        ? "正在读取…"
                        : "请先建立候选")}
                </pre>
              ) : mode === "meta" ? (
                <section className="lit-fields">
                  {Object.keys(fieldNames).map((k) => (
                    <label key={k}>
                      {fieldNames[k]}
                      <input
                        value={metadata[k] || ""}
                        onChange={(e) =>
                          setMetadata({ ...metadata, [k]: e.target.value })
                        }
                      />
                      <span>
                        <input
                          type="checkbox"
                          checked={confirmed.includes(k)}
                          onChange={(e) =>
                            setConfirmed(
                              e.target.checked
                                ? [...confirmed, k]
                                : confirmed.filter((i) => i !== k),
                            )
                          }
                        />
                        已核实 ·{" "}
                        {book?.metadata?.field_sources?.[k]?.source ||
                          "来源待补"}
                      </span>
                    </label>
                  ))}
                  <button
                    className="btn"
                    disabled={!enabled || !canSave}
                    onClick={() =>
                      run(async () => {
                        await send(
                          `${root}/documents/${file.id}/metadata`,
                          {
                            ...whoWhy,
                            reference_id: book?.id,
                            expected_revision: book?.revision,
                            fields: metadata,
                            confirm: confirmed,
                          },
                          "PUT",
                        );
                        await catalog.load();
                      }, "书目已保存，请建立新的候选版本")
                    }
                  >
                    保存书目修订
                  </button>
                </section>
              ) : !id ? (
                <p>基础解析完成后，选择“建立候选”开始核对。</p>
              ) : !item ? (
                <p>正在读取版本…</p>
              ) : (
                <>
                  <div className="lit-summary">
                    覆盖 {quality.covered_pages} / {quality.expected_pages}{" "}
                    {file.extension === ".pdf" ? "页" : "组"} · {quality.units}{" "}
                    个单元 · {quality.pending_units} 待核对 ·{" "}
                    {quality.errors.length} 个阻断问题
                  </div>
                  {mode === "read" && (
                    <>
                      <div className="lit-tools">
                        <button
                          className="btn"
                          disabled={page <= 1}
                          onClick={() => setPage(page - 1)}
                        >
                          上一页
                        </button>
                        <select
                          aria-label="原文位置"
                          value={page}
                          onChange={(e) => setPage(+e.target.value)}
                        >
                          {quality.pages.map((p: Row) => (
                            <option key={p.page} value={p.page}>
                              {file.extension === ".pdf" ? "物理页" : "段落组"}{" "}
                              {p.page}
                              {p.excluded ? " · 排除" : ""}
                            </option>
                          ))}
                        </select>
                        <button
                          className="btn"
                          disabled={page >= quality.expected_pages}
                          onClick={() => setPage(page + 1)}
                        >
                          下一页
                        </button>
                        <button
                          className="btn"
                          onClick={() =>
                            setSide(side === "text" ? "original" : "text")
                          }
                        >
                          {side === "text" ? "聚焦原件" : "聚焦转录"}
                        </button>
                      </div>
                      <div className={"lit-compare focus-" + side}>
                        <section className="lit-original">
                          <h4>原件 · {file.name}</h4>
                          {file.extension === ".pdf" && currentPage ? (
                            <div className="lit-sheet">
                              <img
                                alt={`原件物理页 ${page}`}
                                src={apiUrl(`/pages/${currentPage.id}/preview`)}
                              />
                              {box && size && (
                                <span
                                  style={{
                                    left: `${(100 * box[0]) / size[0]}%`,
                                    top: `${(100 * box[1]) / size[1]}%`,
                                    width: `${(100 * (box[2] - box[0])) / size[0]}%`,
                                    height: `${(100 * (box[3] - box[1])) / size[1]}%`,
                                  }}
                                />
                              )}
                            </div>
                          ) : (
                            <pre>
                              {projection.data?.source_text ||
                                "请查看原件，按段落或字符位置核对。"}
                            </pre>
                          )}
                          {doc?.current_parse_id === id &&
                          item?.review?.state === "published" ? (
                            <a
                              className="btn"
                              href={apiUrl(`/files/${file.id}/download`)}
                            >
                              下载已发布原件
                            </a>
                          ) : (
                            <p className="lit-muted">
                              候选或历史版本不提供原件直链；请在当前已发布版本中核对并下载。
                            </p>
                          )}
                        </section>
                        <section className="lit-transcript">
                          <h4>Markdown 阅读版</h4>
                          {blocks.map((b) => (
                            <button
                              id={`lit-${b.unit_id}`}
                              className="lit-block"
                              key={b.unit_id}
                              aria-pressed={block?.unit_id === b.unit_id}
                              onClick={() => setUid(b.unit_id)}
                            >
                              <small>
                                {location(b)}{" "}
                                {b.printed_page_label &&
                                  ` · 印刷页 ${b.printed_page_label}`}{" "}
                                · {label(b.review_state)} ·{" "}
                                {b.kind === "image_observation"
                                  ? "观察转录"
                                  : b.anchor.slice(0, 10)}
                              </small>
                              {b.kind === "heading" ? (
                                <strong>{b.text}</strong>
                              ) : (
                                b.text
                              )}
                              {b.asset && (
                                <img
                                  loading="lazy"
                                  src={apiUrl(`${path}/assets/${b.unit_id}`)}
                                  alt="原文区域"
                                />
                              )}
                            </button>
                          ))}
                        </section>
                      </div>
                      {block && (
                        <div className="lit-edit">
                          <p>
                            {block.heading_path.join(" / ")} ·{" "}
                            {block.locator.bbox
                              ? "已定位区域"
                              : block.physical_page_number
                                ? "仅定位到页"
                                : `字符 ${block.locator.char_start}–${block.locator.char_end}`}{" "}
                            · {issues(block.issues) || "暂无解析提示"}
                          </p>
                          {canEdit && (
                            <>
                              <textarea
                                aria-label="原文转录"
                                rows={4}
                                value={draft}
                                onChange={(e) => setDraft(e.target.value)}
                              />
                              <div className="lit-tools">
                                {block.physical_page_number && (
                                  <input
                                    aria-label="印刷页码"
                                    placeholder="印刷页码（可空）"
                                    value={printed}
                                    onChange={(e) => setPrinted(e.target.value)}
                                  />
                                )}
                                <label>
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={(e) =>
                                      setChecked(e.target.checked)
                                    }
                                  />
                                  已对照原件并处理所列问题
                                </label>
                              </div>
                              <div className="lit-tools">
                                <button
                                  className="btn primary"
                                  disabled={!canSave}
                                  onClick={() =>
                                    edit({
                                      review_state: checked
                                        ? "reviewed"
                                        : "pending",
                                      resolved_issues: checked
                                        ? block.issues
                                        : [],
                                    })
                                  }
                                >
                                  {checked ? "确认关键块" : "保存转录"}
                                </button>
                                <button
                                  className="btn"
                                  disabled={!canSave}
                                  onClick={() => move(-1)}
                                >
                                  上移
                                </button>
                                <button
                                  className="btn"
                                  disabled={!canSave}
                                  onClick={() => move(1)}
                                >
                                  下移
                                </button>
                                <select
                                  aria-label="标记缺失"
                                  disabled={!canSave}
                                  value=""
                                  onChange={(e) =>
                                    e.target.value &&
                                    edit({ missing: e.target.value })
                                  }
                                >
                                  <option value="">标记缺失…</option>
                                  <option value="missing_figure">缺图</option>
                                  <option value="missing_table">缺表</option>
                                  <option value="missing_formula">
                                    缺公式
                                  </option>
                                </select>
                              </div>
                            </>
                          )}
                        </div>
                      )}
                    </>
                  )}
                  {mode === "quality" && (
                    <section>
                      <h4>问题页与识别记录</h4>
                      {quality.errors.map((r: Row, i: number) => (
                        <p className="lit-warning" key={i}>
                          {r.page ? `第 ${r.page} 页 · ` : ""}
                          {r.message}
                        </p>
                      ))}
                      {quality.pages.map((p: Row) => (
                        <div key={p.page} className="lit-row">
                          <button
                            className="btn"
                            onClick={() => {
                              setPage(p.page);
                              setMode("read");
                            }}
                          >
                            {file.extension === ".pdf" ? "物理页" : "段落组"}{" "}
                            {p.page}
                          </button>
                          <div>
                            {p.excluded
                              ? `已排除 · ${p.exclusion_reason}`
                              : `${p.pending} 待核对 · ${p.visuals} 图表 · OCR ${label(p.ocr_state)}`}
                            <small>{issues(p.issues)}</small>
                          </div>
                          {canEdit && !p.excluded && (
                            <div className="lit-tools">
                              {file.extension === ".pdf" && (
                                <button
                                  className="btn"
                                  disabled={!canSave}
                                  onClick={() =>
                                    run(async () => {
                                      const r = await send(
                                        `${path}/pages/${p.page}/ocr`,
                                        {
                                          ...whoWhy,
                                          expected_revision:
                                            item.review.revision,
                                        },
                                      );
                                      setPage(p.page);
                                      await adopt(r);
                                    }, "本页识别已保存到新候选，请核对转录")
                                  }
                                >
                                  重试本页 OCR
                                </button>
                              )}
                              <button
                                className="btn"
                                disabled={!canSave}
                                onClick={() =>
                                  correction({ exclude_page: p.page })
                                }
                              >
                                在候选中排除
                              </button>
                            </div>
                          )}
                        </div>
                      ))}
                      <p>
                        覆盖仅统计页面。字符、顺序、标题、表格、图表召回和定位准确率需以标注样本另行测量。
                      </p>
                      {item.runs?.map((r: Row) => (
                        <p key={r.id}>
                          第 {r.page_number} 页 · {label(r.state)} ·{" "}
                          {r.error || r.updated_at}
                        </p>
                      ))}
                    </section>
                  )}
                  {mode === "publish" && (
                    <section>
                      <h4>版本差异与引用影响</h4>
                      <div className="lit-tools">
                        <select
                          aria-label="比较版本"
                          value={diff?.other || ""}
                          onChange={(e) => {
                            const other = e.target.value;
                            if (!other) return setDiff(null);
                            void run(async () =>
                              setDiff(await api(`${path}/diff?other=${other}`)),
                            );
                          }}
                        >
                          <option value="">选择另一版比较</option>
                          {versions
                            .filter((v) => v.id !== id)
                            .map((v) => (
                              <option key={v.id} value={v.id}>
                                {label(v.publication_state)} ·{" "}
                                {v.id.slice(0, 8)}
                              </option>
                            ))}
                        </select>
                        {!canEdit && enabled && (
                          <button
                            className="btn"
                            disabled={!canSave || !!doc.historical}
                            onClick={() =>
                              run(
                                async () =>
                                  adopt(await send(path + "/restore", whoWhy)),
                                "已从所选历史版建立候选，发布前请核对差异",
                              )
                            }
                          >
                            从此版恢复为候选
                          </button>
                        )}
                        <label className="btn">
                          核验外部阅读包
                          <input
                            type="file"
                            hidden
                            accept=".zip"
                            onChange={(e) => {
                              const pack = e.target.files?.[0];
                              if (!pack) return;
                              const form = new FormData();
                              form.append("file", pack);
                              void run(async () => {
                                const check = await api(path + "/check-pack", {
                                  method: "POST",
                                  body: form,
                                });
                                return check.status === "verified"
                                  ? "与当前快照一致"
                                  : `本地修改版，未回写。变更文件 ${check.changed.join("、")}`;
                              });
                              e.target.value = "";
                            }}
                          />
                        </label>
                      </div>
                      {diff && (
                        <div className="lit-diff">
                          <p>差异 {diff.count} 处，按原文顺序展示前 100 处。</p>
                          {diff.changes.map((c: Row) => (
                            <div className="lit-row" key={c.ordinal}>
                              <small>#{c.ordinal}</small>
                              <span>{c.before || "空"}</span>
                              <strong>{c.after || "空"}</strong>
                            </div>
                          ))}
                        </div>
                      )}
                      {item.changes?.map((c: Row, i: number) => (
                        <p key={i}>
                          {c.reviewer} · {c.reason} ·{" "}
                          {c.created_at.slice(0, 16)}
                        </p>
                      ))}
                      {impact.data && impact.data.parse_id === id && (
                        <>
                          <p>
                            当前修订 {impact.data.current_citations} 条引用 ·
                            历史修订 {impact.data.historical_citations} 条引用 ·{" "}
                            {impact.data.summary ? "已有摘要" : "无摘要"} ·{" "}
                            {impact.data.cards ? "已有卡片" : "无卡片"}
                          </p>
                          {enabled &&
                            id === doc.current_parse_id &&
                            !doc.historical && (
                              <button
                                className="btn"
                                disabled={!canSave}
                                onClick={() => {
                                  if (
                                    window.confirm(
                                      `确定停用《${title(doc)}》？当前引用 ${impact.data?.current_citations} 条，历史引用 ${impact.data?.historical_citations} 条。停用后退出检索，保留依据记录。`,
                                    )
                                  )
                                    void run(async () => {
                                      await send(path + "/deactivate", {
                                        ...whoWhy,
                                        impact_hash: impact.data?.impact_hash,
                                        confirmed: true,
                                      });
                                      setHits([]);
                                      go("");
                                      await catalog.load();
                                    }, "原件已停用，可在资料管理恢复");
                                }}
                              >
                                核对影响并停用原件
                              </button>
                            )}
                          {impact.data.citations.map((c: Row, i: number) => (
                            <div className="lit-row" key={i}>
                              <span>
                                {c.section_title || "历史修订"} ·{" "}
                                {c.locator.page
                                  ? `位置 ${c.locator.page}`
                                  : "来源记录"}{" "}
                                ·{" "}
                                {c.candidate_units.length
                                  ? "有相同内容，须核对范围"
                                  : "需人工确认对应位置"}
                              </span>
                              <button
                                className="btn"
                                onClick={() =>
                                  run(async () =>
                                    setHistory(
                                      await api(`${root}/citations/${c.id}`),
                                    ),
                                  )
                                }
                              >
                                回查采用时依据
                              </button>
                            </div>
                          ))}
                          {history && (
                            <div className="lit-history">
                              <h4>
                                {history.reference_snapshot.title || "引用记录"}
                              </h4>
                              {[...history.units, ...history.sources].map(
                                (h: Row) => (
                                  <div key={h.id}>
                                    <p>
                                      {h.name} ·{" "}
                                      {h.parse_id?.slice(0, 8) || "原始来源"} ·
                                      位置 {h.locator.page || h.page_number}
                                    </p>
                                    <pre>
                                      {h.text || "原件已停用，保留来源说明"}
                                    </pre>
                                    {!!h.active && (
                                      <button
                                        className="btn"
                                        onClick={() =>
                                          onSource(
                                            {
                                              id: h.file_id,
                                              name: h.name,
                                              extension:
                                                h.name.match(/\.[^.]+$/)?.[0],
                                              project_id: pid,
                                            },
                                            h.locator.page || h.page_number,
                                          )
                                        }
                                      >
                                        回到原件
                                      </button>
                                    )}
                                    {h.current_id && (
                                      <button
                                        className="btn"
                                        onClick={() =>
                                          go(
                                            h.file_id,
                                            h.current_id,
                                            h.locator.page,
                                          )
                                        }
                                      >
                                        查看新版同页
                                      </button>
                                    )}
                                  </div>
                                ),
                              )}
                            </div>
                          )}
                          {canEdit && (
                            <div className="lit-publish">
                              <label>
                                <input
                                  type="checkbox"
                                  checked={reviewed}
                                  onChange={(e) =>
                                    setReviewed(e.target.checked)
                                  }
                                />
                                我已查看质量提示和引用影响，知道发布后仍需核对具体论断。
                              </label>
                              <button
                                className="btn primary"
                                disabled={
                                  busy ||
                                  !reviewed ||
                                  !canSave ||
                                  !quality.can_publish ||
                                  catalog.data?.paused
                                }
                                onClick={() =>
                                  run(async () => {
                                    await send(path + "/publish", {
                                      ...whoWhy,
                                      expected_revision: item.review.revision,
                                      expected_head_id: item.current_parse_id,
                                      reference_revision:
                                        item.reference_revision,
                                      snapshot_hash: item.snapshot_hash,
                                      impact_hash: impact.data?.impact_hash,
                                      impact_reviewed: true,
                                      acknowledged_warnings: true,
                                    });
                                    setReviewed(false);
                                    setHits([]);
                                    await Promise.all([
                                      catalog.load(),
                                      details.load(),
                                      impact.load(),
                                    ]);
                                  }, "正式版本已切换，原引用保留采用时依据")
                                }
                              >
                                发布阅读版
                              </button>
                            </div>
                          )}
                        </>
                      )}
                    </section>
                  )}
                </>
              )}
              {enabled && !canSave && !busy && (
                <small>
                  修订、重试和发布前，请在上方填写复核人及处理原因。
                </small>
              )}
            </article>
          ) : (
            <p>未找到匹配文献。</p>
          )}
        </div>
      )}
    </section>
  );
}
