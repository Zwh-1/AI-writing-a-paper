import { useEffect, useRef, useState } from "react";
import { api, apiUrl, send } from "../client";
import { navigateWorkspace } from "../workspace/WorkspaceContext";
import type { Row } from "../workspace/types";
import "./planning.css";

const labels: Record<string, string> = {
  question: "研究问题",
  object: "对象与场景",
  method: "方法",
  dataset: "样本和数据集",
  metric: "指标与单位",
  baseline: "比较基线",
  result: "主要结果",
  limitation: "局限和条件",
  use: "与本论文的关系",
  secondary: "二手来源及转引说明",
};
const types: Record<string, string> = {
  literature: "研究文献",
  code: "项目代码",
  test_definition: "测试定义",
  execution: "实际运行",
  deployment: "部署记录",
  data: "数据结果",
  author: "作者说明",
  material: "项目材料",
};
const relations: Record<string, string> = {
  direct: "直接支持",
  partial: "部分支持",
  background: "背景说明",
  comparison: "对比",
  counterexample: "反例",
};
const states: Record<string, string> = {
  candidate: "待核查",
  verified: "已核查",
  rejected: "不采用",
  needs_reading: "需补读",
  screened: "已初筛",
  read: "已读关键部分",
  excluded: "不采用",
  open: "待论证",
  omit: "已移除",
};
const loc = (r: Row) =>
  [
    r.page
      ? `原件第 ${r.page} 页`
      : r.paragraph
        ? `段落 ${r.paragraph}`
        : `原文 ${r.id.slice(0, 8)}`,
    r.start != null ? `字符 ${r.start}–${r.end}` : "",
    r.parse_id ? `解析 ${r.parse_id.slice(0, 8)}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
function options(values: Record<string, string>) {
  return Object.entries(values).map(([k, v]) => (
    <option key={k} value={k}>
      {v}
    </option>
  ));
}
function download(name: string, value: unknown) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  a.download = name + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function QuotePicker({ item, add }: { item: Row; add: (r: Row) => void }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  return (
    <article>
      <strong>{loc(item)}</strong>
      <textarea
        ref={ref}
        aria-label="原文范围"
        readOnly
        rows={5}
        value={item.text}
      />
      <button
        type="button"
        className="btn"
        onClick={() => {
          const el = ref.current!;
          const start = el.selectionStart,
            end = el.selectionEnd;
          // textarea normalizes CRLF. Server locators count original Unicode code points.
          const raw: string = item.text;
          const originalOffset = (pos: number) => {
            let cursor = 0;
            for (let i = 0; i < pos; i++) {
              if (raw.startsWith("\r\n", cursor)) cursor++;
              cursor++;
            }
            return cursor;
          };
          const from = start === end ? 0 : originalOffset(start);
          const to = start === end ? raw.length : originalOffset(end);
          add({
            ...item,
            text: undefined,
            quote: raw.slice(from, to),
            start: Array.from(raw.slice(0, from)).length,
            end: Array.from(raw.slice(0, to)).length,
          });
        }}
      >
        加入选区或整段
      </button>
    </article>
  );
}
function EvidenceCheck({
  ranges,
  onOpen,
}: {
  ranges: Row[];
  onOpen: (r: Row) => void;
}) {
  return (
    <>
      {ranges.map((r, i) => (
        <article key={i}>
          <button type="button" className="btn" onClick={() => onOpen(r)}>
            {loc(r)}
          </button>
          <blockquote>{r.quote}</blockquote>
          <label className="cp-check">
            <input type="checkbox" required name="quote" value={i} />
            已对照该处原文和上下文
          </label>
        </article>
      ))}
    </>
  );
}

export default function CitationPlanning({
  pid,
  initial = "plan",
  sectionId = "",
}: {
  pid: string;
  initial?: string;
  sectionId?: string;
}) {
  const base = `/projects/${pid}/citation-planning`;
  const [w, setW] = useState<Row>(),
    [report, setReport] = useState<Row>(),
    [view, setView] = useState(initial),
    [busy, setBusy] = useState(false),
    [msg, setMsg] = useState(""),
    [error, setError] = useState("");
  const [sid, setSid] = useState(sectionId),
    [rid, setRid] = useState(""),
    [cid, setCid] = useState(""),
    [filter, setFilter] = useState(""),
    [reverse, setReverse] = useState("");
  const [claim, setClaim] = useState<Row>(),
    [edit, setEdit] = useState<Row>(),
    [hits, setHits] = useState<Row[]>([]),
    [ranges, setRanges] = useState<Row[]>([]),
    [cards, setCards] = useState<Row>(),
    [selected, setSelected] = useState<Row>(),
    [originals, setOriginals] = useState<Row[]>([]),
    [query, setQuery] = useState(""),
    [origin, setOrigin] = useState("source"),
    [offset, setOffset] = useState(0),
    [reviewer, setReviewer] = useState(""),
    [preview, setPreview] = useState<Row>(),
    [expanded, setExpanded] = useState(false);
  const run = async (fn: () => Promise<unknown>, success = "") => {
    setBusy(true);
    setError("");
    setMsg("");
    try {
      await fn();
      setMsg(success);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  async function reload() {
    const [matrix, review] = await Promise.all([
      api(base + "/matrix?limit=500", { cache: "no-store" }),
      api(base + "/occurrences", { cache: "no-store" }),
    ]);
    while (matrix.claims.length < matrix.count) {
      const next = await api(
        base + "/matrix?limit=500&offset=" + matrix.claims.length,
      );
      if (!next.claims.length || next.token !== matrix.token)
        throw new Error("规划已变化，请刷新");
      matrix.claims.push(...next.claims);
    }
    setW(matrix);
    setReport(review);
    setPreview(undefined);
    return matrix;
  }
  useEffect(() => {
    void run(reload);
  }, [pid]);
  const books: Row[] = Object.values(w?.books || {}),
    claims: Row[] = w?.claims || [],
    assignments: Row[] = Object.values(w?.assignments || {}),
    sections: Row[] = w?.upstream.sections || [];
  const book = w?.books[rid],
    current = claims.find((c) => c.id === cid),
    relevant = assignments.filter((a) => a.claim_id === cid);
  const title = (key: string) => w?.books[key]?.title || "书目不可用";
  const chapter = (key: string) =>
    sections.find((s) => s.id === key)?.title || "章节待重新关联";
  const locked = w?.archived || w?.head.paused === 1;
  function switchBook(id: string, values: Row[] = []) {
    setRid(id);
    setRanges(values);
    setOriginals([]);
    setOffset(0);
    setQuery("");
    setOrigin("source");
    setCards(undefined);
    setSelected(undefined);
  }
  function chooseClaim(id: string) {
    setCid(id);
    setClaim(undefined);
    setHits([]);
    setEdit(undefined);
    switchBook("");
  }
  function switchView(v: string) {
    setView(v);
    setSelected(undefined);
    setError("");
    setMsg("");
    setPreview(undefined);
    setEdit(undefined);
    switchBook("");
  }
  async function mutate(
    url: string,
    data: Row,
    method = "PUT",
    after?: (v: Row) => void,
  ) {
    await run(async () => {
      const v = await send(
        base + url,
        { token: w!.token, reviewer, ...data },
        method,
      );
      await reload();
      after?.(v);
    }, "记录已保存");
  }
  function search(pos = 0) {
    void run(async () => {
      const x = await api(
        base +
          `/originals/${rid}?origin=${origin}&offset=${pos}&query=${encodeURIComponent(query)}`,
      );
      setOffset(pos);
      setOriginals(x.items);
      if (!x.items.length)
        throw new Error("没有找到原文，可切换来源类型或更换关键词");
    });
  }
  function openRef(id: string, r: Row, citation = "") {
    void run(async () => {
      const response = await api(
        base +
          `/originals/${id}?origin=${r.origin}&identity=${encodeURIComponent(r.id)}&citation_id=${citation}`,
      );
      setSelected({ ...response.items[0], quote: r.quote, reference_id: id });
    });
  }
  function author() {
    return (
      <>
        <label>
          核查人
          <input
            required
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
            placeholder="署名"
          />
        </label>
        <label>
          核查意见
          <textarea
            required
            rows={2}
            name="note"
            placeholder="说明证据适用范围、分歧或保留缺口的理由"
          />
        </label>
      </>
    );
  }
  const bookChoice = (
    <label>
      研究文献
      <select
        aria-label="研究文献"
        value={rid}
        onChange={(e) =>
          switchBook(
            e.target.value,
            view === "read" ? w?.books[e.target.value]?.card?.ranges : [],
          )
        }
      >
        <option value="">选择书目</option>
        {books.map((b) => (
          <option key={b.id} value={b.id}>
            {b.title} · {states[b.card?.state] || "已导入"}
          </option>
        ))}
      </select>
    </label>
  );
  const sourcePicker = book && (
    <div className="cp-picker">
      <div className="cp-line">
        <strong>{book.eligible ? "原文定位" : "仅初筛 · 无可用原件"}</strong>
        {book.file_id && (
          <a
            href={apiUrl(`/files/${book.file_id}/download`)}
            target="_blank"
            rel="noreferrer"
          >
            查看原件
          </a>
        )}
      </div>
      {!!book.duplicates.length && (
        <p>
          疑似重复，需核对作者、题名和 DOI。
          {book.duplicates
            .flatMap((x: Row) => x.ids)
            .map(title)
            .join("、")}
        </p>
      )}
      {book.eligible === 1 && (
        <>
          <div className="cp-line">
            <select
              aria-label="原文类型"
              value={origin}
              onChange={(e) => {
                setOrigin(e.target.value);
                setOriginals([]);
              }}
            >
              <option value="source">原始来源</option>
              <option value="unit">当前解析单元</option>
            </select>
            <input
              aria-label="原文关键词"
              placeholder="原文关键词"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button type="button" className="btn" onClick={() => search()}>
              查找原文
            </button>
          </div>
          <div className="cp-scroll">
            {originals.map((r) => (
              <QuotePicker
                item={r}
                key={r.id}
                add={(item) => {
                  setRanges((prev) => [...prev, item]);
                  setError("");
                }}
              />
            ))}
          </div>
          <div className="cp-line">
            {offset > 0 && (
              <button
                type="button"
                className="btn"
                onClick={() => search(offset - 20)}
              >
                上一页
              </button>
            )}
            {originals.length === 20 && (
              <button
                type="button"
                className="btn"
                onClick={() => search(offset + 20)}
              >
                下一页
              </button>
            )}
          </div>
        </>
      )}
      {ranges.map((r, i) => (
        <article key={i}>
          <div className="cp-line">
            {loc(r)}
            <button
              type="button"
              className="btn"
              onClick={() => setRanges(ranges.filter((_, j) => j !== i))}
            >
              移除
            </button>
          </div>
          <blockquote>{r.quote}</blockquote>
        </article>
      ))}
    </div>
  );
  if (!w || !report)
    return (
      <div className="panel cp">
        {error || "正在读取引用规划…"}
        {error && (
          <button className="btn" onClick={() => void run(reload)}>
            重试
          </button>
        )}
      </div>
    );
  const visible = claims.filter(
    (c) =>
      (!sid || sid === c.section_id) &&
      (!reverse ||
        assignments.some(
          (a) => a.reference_id === reverse && a.claim_id === c.id,
        )) &&
      (!filter ||
        (filter === "gaps"
          ? w.gaps.some((g: Row) => g.claim_id === c.id)
          : assignments.some(
              (a) =>
                a.claim_id === c.id &&
                (filter === "locked" ? a.locked : a.status === filter),
            ))),
  );
  const stats = report.stats;
  return (
    <section aria-label="引用规划与核查" className="panel cp">
      <header className="cp-line">
        <div>
          <h2>引用规划与核查</h2>
          <p>
            {w.archived
              ? "归档项目 · 只读"
              : w.head.paused
                ? "已暂停写入"
                : w.head.revision_id
                  ? `已确认 ${w.head.revision_id.slice(0, 8)}`
                  : "尚未确认计划"}{" "}
            · {books.length} 篇文献 · {claims.length} 条需求
          </p>
        </div>
        <button
          className="btn"
          disabled={busy}
          onClick={() => void run(reload)}
        >
          刷新
        </button>
      </header>
      <div className="cp-line cp-nav">
        {Object.entries({
          read: "预阅读",
          plan: "引用矩阵",
          confirm: "确认与版本",
          audit: "正文核查",
        }).map(([key, label]) => (
          <button
            key={key}
            className="btn"
            aria-pressed={key === view}
            onClick={() => switchView(key)}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="cp-feedback" aria-live="polite">
        {error ? <p role="alert">{error}</p> : busy ? "正在处理…" : msg}
      </div>
      {(!books.length || !sections.length) && (
        <div className="cp-line">
          {!books.length && (
            <button
              className="btn"
              onClick={() =>
                navigateWorkspace(pid, { page: "references", view: "intake" })
              }
            >
              导入研究文献
            </button>
          )}
          {!sections.length && (
            <button
              className="btn"
              onClick={() => navigateWorkspace(pid, { page: "outline" })}
            >
              建立提纲
            </button>
          )}
          <span>可先整理资料或规划章节。</span>
        </div>
      )}
      {selected && (
        <div className="cp-overlay" role="dialog" aria-label="原文对照">
          <div className="cp-line">
            <strong>{title(selected.reference_id)}</strong>
            <button
              type="button"
              className="btn"
              onClick={() => setSelected(undefined)}
            >
              关闭对照
            </button>
          </div>
          <p>{loc(selected)}</p>
          <blockquote>{selected.text}</blockquote>
          {selected.quote && <p>拟用引句 · {selected.quote}</p>}
        </div>
      )}
      {view === "read" && (
        <div className="cp-grid">
          <div>
            {bookChoice}
            {book && (
              <>
                <p>
                  {book.metadata.authors?.toString() || "作者待核对"} ·{" "}
                  {book.metadata.year || "年份待核对"} ·{" "}
                  {book.metadata.doi || "未登记 DOI"}
                </p>
                <button
                  className="btn"
                  onClick={() =>
                    void run(async () =>
                      setCards(await api(base + "/cards/" + rid)),
                    )
                  }
                >
                  提取记录与历史版本
                </button>
                {cards && (
                  <>
                    <h4>自动提取的候选 · 需查原文</h4>
                    {!cards.extracted.length && (
                      <p>尚无提取结果，可从原文选择范围。</p>
                    )}
                    {cards.extracted.map((x: Row, i: number) => (
                      <details key={i}>
                        <summary>
                          {labels[x.kind] || x.kind} · {x.page || "未定位"}
                        </summary>
                        {x.quote}
                      </details>
                    ))}
                    {cards.history.map((h: Row) => (
                      <details key={h.id}>
                        <summary>阅读卡 {h.id.slice(0, 8)}</summary>
                        {Object.keys(labels).map((k) => (
                          <p key={k}>
                            {labels[k]} · {h.fields[k] || "当前未定位"}
                          </p>
                        ))}
                      </details>
                    ))}
                  </>
                )}
                {sourcePicker}
              </>
            )}
          </div>
          {book && (
            <form
              key={rid + book.card?.id}
              onSubmit={(e) => {
                e.preventDefault();
                const d = Object.fromEntries(new FormData(e.currentTarget));
                void mutate("/cards/" + rid, {
                  ...d,
                  fields: Object.fromEntries(
                    Object.keys(labels).map((k) => [k, d[k]]),
                  ),
                  ranges,
                });
              }}
            >
              <h3>阅读卡</h3>
              <p>空白项视为当前未定位。阅读范围和支持性分别记录。</p>
              <label>
                阅读进度
                <select
                  name="state"
                  defaultValue={book.card?.state || "screened"}
                >
                  {options({
                    screened: "已初筛",
                    read: "已读关键部分",
                    excluded: "不采用",
                  })}
                </select>
              </label>
              <label>
                内容类型
                <select name="expression" defaultValue={book.card?.expression}>
                  {options({
                    interpretation: "解释与推断",
                    paraphrase: "忠实转述",
                    quote: "逐字摘录",
                  })}
                </select>
              </label>
              {Object.entries(labels).map(([k, v]) => (
                <label key={k}>
                  {v}
                  <textarea
                    rows={2}
                    name={k}
                    defaultValue={book.card?.fields[k]}
                  />
                </label>
              ))}
              <label>
                来源核对
                <select name="risk" defaultValue={book.card?.risk}>
                  {options({
                    normal: "无已知异常",
                    distinct: "已辨别同名或重复候选",
                    duplicate: "重复记录",
                    correction: "重大更正",
                    retraction: "已撤回",
                  })}
                </select>
              </label>
              <label>
                处理依据
                <textarea name="note" defaultValue={book.card?.note} />
              </label>
              <button className="btn primary" disabled={busy || locked}>
                保存阅读卡
              </button>
            </form>
          )}
        </div>
      )}
      {view !== "read" && (
        <div className="cp-line">
          <select
            aria-label="按章节筛选"
            value={sid}
            onChange={(e) => {
              setSid(e.target.value);
              chooseClaim("");
            }}
          >
            <option value="">全部章节</option>
            {sections.map((s) => (
              <option key={s.id} value={s.id}>
                {s.title}
              </option>
            ))}
          </select>
          {view === "plan" && (
            <>
              <select
                aria-label="按文献反查"
                value={reverse}
                onChange={(e) => setReverse(e.target.value)}
              >
                <option value="">全部文献</option>
                {books.map((b) => (
                  <option value={b.id} key={b.id}>
                    {b.title}
                  </option>
                ))}
              </select>
              <select
                aria-label="筛选状态"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              >
                {options({
                  "": "全部状态",
                  gaps: "存在缺口",
                  locked: "已锁定",
                  needs_reading: "需补读",
                  verified: "已核查",
                  rejected: "不采用",
                })}
              </select>
              <button
                className="btn"
                onClick={() =>
                  download("章节引用矩阵", {
                    claims: visible,
                    assignments: assignments.filter((a) =>
                      visible.some((c) => c.id === a.claim_id),
                    ),
                  })
                }
              >
                下载矩阵
              </button>
            </>
          )}
        </div>
      )}
      {view === "plan" && (
        <div className="cp-grid">
          <div>
            <div className="cp-line">
              <h3>论点与问题 · {visible.length}</h3>
              <button
                className="btn"
                disabled={!sections.length || locked}
                onClick={() => {
                  chooseClaim("");
                  setClaim({
                    id: "new",
                    section_id: sid || sections[0].id,
                    evidence_type: "literature",
                  });
                }}
              >
                新增论点
              </button>
            </div>
            {!visible.length && (
              <p>暂无匹配需求。可以新增论点，或从已确认的全文方案获取任务。</p>
            )}
            {visible.map((c) => (
              <button
                className="cp-item"
                aria-pressed={cid === c.id}
                key={c.id}
                onClick={() => chooseClaim(c.id)}
              >
                <small>
                  {chapter(c.section_id)} · {types[c.evidence_type]} ·{" "}
                  {c.required ? "必需" : "可选"}
                </small>
                <strong>{c.claim_text}</strong>
                <span>
                  {c.status === "omit"
                    ? "已移除"
                    : w.gaps.some((g: Row) => g.claim_id === c.id)
                      ? "待处理"
                      : "已有依据"}{" "}
                  ·{" "}
                  {
                    assignments.filter(
                      (a) => a.claim_id === c.id && a.status !== "rejected",
                    ).length
                  }{" "}
                  个来源
                </span>
              </button>
            ))}
          </div>
          <div>
            {claim ? (
              <form
                key={claim.id}
                onSubmit={(e) => {
                  e.preventDefault();
                  const d = Object.fromEntries(new FormData(e.currentTarget));
                  void mutate(
                    "/claims/" + claim.id,
                    {
                      ...d,
                      required: d.required === "on",
                      resolve: d.resolve === "on",
                      evidence_ids: String(d.ids || "")
                        .split(/[\s,，]+/)
                        .filter(Boolean),
                    },
                    "PUT",
                    (v) => chooseClaim(v.id),
                  );
                }}
              >
                <h3>论点需求</h3>
                <label>
                  所属章节
                  <select name="section_id" defaultValue={claim.section_id}>
                    {sections.map((s) => (
                      <option value={s.id} key={s.id}>
                        {s.title}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  待论证问题
                  <textarea
                    name="claim_text"
                    required
                    defaultValue={claim.claim_text}
                  />
                </label>
                <label>
                  证据类型
                  <select
                    name="evidence_type"
                    defaultValue={claim.evidence_type}
                  >
                    {options(types)}
                  </select>
                </label>
                <label>
                  优先级
                  <select
                    name="priority"
                    defaultValue={claim.priority || "normal"}
                  >
                    {options({ high: "高", normal: "普通", low: "低" })}
                  </select>
                </label>
                <label>
                  处理方式
                  <select name="status" defaultValue={claim.status}>
                    {options({
                      open: "待论证",
                      needs_reading: "需补读",
                      omit: "移除需求并保留记录",
                    })}
                  </select>
                </label>
                <label className="cp-check">
                  <input
                    type="checkbox"
                    name="required"
                    defaultChecked={claim.required !== false}
                  />
                  必需论点
                </label>
                {claim.upstream_changed && (
                  <label className="cp-check">
                    <input type="checkbox" required name="resolve" />
                    已核对任务变化{" "}
                    {claim.replacement?.claim_text || "原任务已删除"}
                  </label>
                )}
                <label>
                  项目证据 ID（文献需求留空）
                  <textarea
                    name="ids"
                    defaultValue={claim.project_evidence
                      ?.map((r: string[]) => r[0])
                      .join("\n")}
                  />
                </label>
                {claim.candidates?.map((x: Row) => (
                  <p key={x.id}>
                    {x.kind} · {x.id}
                  </p>
                ))}
                <label>
                  核查人
                  <input
                    value={reviewer}
                    onChange={(e) => setReviewer(e.target.value)}
                  />
                </label>
                <label>
                  变更或核查理由
                  <textarea name="note" defaultValue={claim.note} />
                </label>
                <div className="cp-line">
                  <button className="btn primary" disabled={busy || locked}>
                    保存论点
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setClaim(undefined)}
                  >
                    取消
                  </button>
                </div>
              </form>
            ) : (
              current && (
                <>
                  <h3>{current.claim_text}</h3>
                  <p>
                    {current.question} {current.points?.join("、")}
                  </p>
                  <button
                    className="btn"
                    disabled={locked}
                    onClick={() => setClaim(current)}
                  >
                    编辑需求
                  </button>
                  {w.gaps
                    .filter((g: Row) => g.claim_id === cid)
                    .map((g: Row, i: number) => (
                      <p key={i}>{g.reason}</p>
                    ))}
                  {current.evidence_type === "literature" &&
                    current.status !== "omit" && (
                      <>
                        <div className="cp-line">
                          {[false, true].map((neural) => (
                            <button
                              className="btn"
                              key={String(neural)}
                              disabled={busy}
                              onClick={() =>
                                void run(async () =>
                                  setHits(
                                    (
                                      await send(base + "/suggestions", {
                                        claim_id: cid,
                                        neural,
                                      })
                                    ).items,
                                  ),
                                )
                              }
                            >
                              {neural ? "本地 AI 重排" : "匹配候选"}
                            </button>
                          ))}
                          <button
                            className="btn"
                            disabled={locked}
                            onClick={() => {
                              setEdit({ id: "new" });
                              switchBook("");
                            }}
                          >
                            手工关联
                          </button>
                        </div>
                        {hits.map((x) => (
                          <article key={x.reference_id}>
                            <strong>{x.name}</strong>
                            <p>
                              {x.from_plan ? "方案指定 · " : ""}
                              {x.screening_only ? "仅初筛 · " : ""}
                              {x.counterpoint ? "可能有反例 · " : ""}
                              {x.matches.join("、")}
                            </p>
                            <p>
                              待查条件 ·{" "}
                              {x.missing_conditions
                                .map((k: string) => labels[k])
                                .join("、") || "请查看原文"}
                            </p>
                            <button
                              className="btn"
                              onClick={() => {
                                setEdit({ id: "new" });
                                switchBook(x.reference_id);
                                if (x.source_id)
                                  openRef(x.reference_id, {
                                    origin: "source",
                                    id: x.source_id,
                                  });
                              }}
                            >
                              查看并关联
                            </button>
                          </article>
                        ))}
                        {relevant.map((a) => (
                          <article key={a.id}>
                            <strong>{title(a.reference_id)}</strong>
                            <p>
                              {relations[a.relation]} · {states[a.status]}{" "}
                              {a.locked ? " · 锁定" : ""}
                            </p>
                            <p>{a.wording}</p>
                            <p>
                              {a.conditions} {a.limitations}
                            </p>
                            <button
                              className="btn"
                              disabled={locked}
                              onClick={() => {
                                setEdit(a);
                                switchBook(a.reference_id, a.ranges);
                              }}
                            >
                              {a.locked ? "查看锁定项" : "调整或移除"}
                            </button>
                            {a.status !== "rejected" && (
                              <details>
                                <summary>
                                  逐条复核 · {a.ranges.length} 处
                                </summary>
                                <form
                                  onSubmit={(e) => {
                                    e.preventDefault();
                                    const d = new FormData(e.currentTarget);
                                    void mutate(
                                      "/assignments/" + a.id + "/reviews",
                                      {
                                        decision: "verified",
                                        quotes: a.ranges.map(
                                          (r: Row) => r.quote,
                                        ),
                                        note: d.get("note"),
                                      },
                                      "POST",
                                    );
                                  }}
                                >
                                  <EvidenceCheck
                                    ranges={a.ranges}
                                    onOpen={(r) => openRef(a.reference_id, r)}
                                  />
                                  {author()}
                                  <button
                                    className="btn primary"
                                    disabled={
                                      locked || busy || !a.ranges.length
                                    }
                                  >
                                    确认该关联
                                  </button>
                                </form>
                              </details>
                            )}
                          </article>
                        ))}
                        {edit && (
                          <form
                            key={edit.id}
                            onSubmit={(e) => {
                              e.preventDefault();
                              const d = Object.fromEntries(
                                new FormData(e.currentTarget),
                              );
                              void mutate(
                                "/assignments/" + edit.id,
                                {
                                  ...d,
                                  claim_id: cid,
                                  reference_id: rid,
                                  ranges,
                                  locked: d.locked === "on",
                                  unlock: !!edit.locked,
                                },
                                "PUT",
                                () => {
                                  setEdit(undefined);
                                  switchBook("");
                                },
                              );
                            }}
                          >
                            <h3>
                              {edit.locked ? "解除锁定" : "关联书目与原文"}
                            </h3>
                            {!edit.locked && (
                              <>
                                {bookChoice}
                                {sourcePicker}
                                <label>
                                  证据关系
                                  <select
                                    name="relation"
                                    defaultValue={edit.relation}
                                  >
                                    {options(relations)}
                                  </select>
                                </label>
                                <label>
                                  正文需保留的限定语
                                  <input
                                    name="conditions"
                                    defaultValue={edit.conditions}
                                  />
                                </label>
                                <label>
                                  限制或分歧
                                  <textarea
                                    name="limitations"
                                    defaultValue={edit.limitations}
                                  />
                                </label>
                                <label>
                                  计划写法
                                  <textarea
                                    name="wording"
                                    defaultValue={edit.wording}
                                  />
                                </label>
                                <label>
                                  处理方式
                                  <select
                                    name="status"
                                    defaultValue={
                                      edit.status === "verified"
                                        ? "candidate"
                                        : edit.status
                                    }
                                  >
                                    {options({
                                      candidate: "候选",
                                      needs_reading: "需补读",
                                      rejected: "移除并记录原因",
                                    })}
                                  </select>
                                </label>
                                <label className="cp-check">
                                  <input
                                    type="checkbox"
                                    name="locked"
                                    defaultChecked={edit.locked}
                                  />
                                  锁定来源
                                </label>
                              </>
                            )}
                            <label>
                              理由或备注
                              <textarea name="note" defaultValue={edit.note} />
                            </label>
                            <button
                              className="btn primary"
                              disabled={locked || busy || !rid}
                            >
                              {edit.locked ? "解锁" : "保存关联"}
                            </button>
                          </form>
                        )}
                      </>
                    )}
                </>
              )
            )}
          </div>
        </div>
      )}
      {view === "confirm" && (
        <div className="cp-grid">
          <div>
            <h3>待确认变更</h3>
            <p>
              论点 {w.diff.claims.length} 条 · 关联 {w.diff.assignments.length}{" "}
              条 · 缺口 {w.gaps.length} 项
            </p>
            <button
              className="btn"
              onClick={() => download("引用证据缺口", w.gaps)}
            >
              下载缺口清单
            </button>
            {claims
              .filter(
                (c) =>
                  w.diff.claims.includes(c.id) ||
                  assignments.some(
                    (a) =>
                      a.claim_id === c.id && w.diff.assignments.includes(a.id),
                  ),
              )
              .map((c) => (
                <article key={c.id}>
                  <strong>
                    {chapter(c.section_id)} · {c.claim_text}
                  </strong>
                  {assignments
                    .filter((a) => a.claim_id === c.id)
                    .map((a) => (
                      <p key={a.id}>
                        {title(a.reference_id)} · {states[a.status]} ·{" "}
                        {a.wording}
                      </p>
                    ))}
                </article>
              ))}
            {w.gaps.map((g: Row, i: number) => (
              <button
                className="cp-item"
                key={i}
                onClick={() => {
                  switchView("plan");
                  setSid(g.section_id);
                  chooseClaim(g.claim_id);
                }}
              >
                <small>
                  {chapter(g.section_id)} · {g.blocking ? "定稿前处理" : "提示"}
                </small>
                {claims.find((c) => c.id === g.claim_id)?.claim_text} ·{" "}
                {g.reason}
              </button>
            ))}
          </div>
          <div>
            <form
              key={w.token}
              onSubmit={(e) => {
                e.preventDefault();
                const d = new FormData(e.currentTarget);
                void mutate(
                  "/revisions/confirm",
                  {
                    request_key: crypto.randomUUID(),
                    empty_sections: d.getAll("empty"),
                    gaps_hash: w.gaps_hash,
                    note: d.get("note"),
                  },
                  "POST",
                );
              }}
            >
              <h3>确认引用计划</h3>
              <p>确认后用于新任务。保留的缺口仍需处理，正文表述另行核查。</p>
              {w.empty_sections.map((id: string) => (
                <label className="cp-check" key={id}>
                  <input type="checkbox" name="empty" value={id} required />
                  {chapter(id)} 无外部引用需求
                </label>
              ))}
              {author()}
              <button
                className="btn primary"
                disabled={!sections.length || busy || locked}
              >
                确认当前版本
              </button>
            </form>
            <h3>历史版本与请求预览</h3>
            {w.history.map((h: Row) => (
              <button
                className="cp-item"
                key={h.id}
                onClick={() =>
                  void run(async () =>
                    setPreview(await api(base + "/revisions/" + h.id)),
                  )
                }
              >
                {h.id.slice(0, 8)} · {h.reviewer} ·{" "}
                {new Date(h.created_at).toLocaleString()}
              </button>
            ))}
            <div className="cp-line">
              <button
                className="btn"
                disabled={!sid || !w.head.revision_id}
                onClick={() =>
                  void run(async () =>
                    setPreview(await api(base + "/preview/" + sid)),
                  )
                }
              >
                预览所选章依据
              </button>
              <button
                className="btn"
                disabled={w.archived || busy}
                onClick={() =>
                  void mutate("/pause", { paused: !w.head.paused })
                }
              >
                {w.head.paused ? "恢复写入" : "暂停规划写入"}
              </button>
            </div>
            {preview && (
              <>
                <button
                  className="btn"
                  onClick={() => download("引用计划", preview)}
                >
                  下载此版本
                </button>
                <pre>{JSON.stringify(preview, null, 2)}</pre>
              </>
            )}
          </div>
        </div>
      )}
      {view === "audit" && (
        <>
          <div className="cp-line">
            <strong>
              可回查 {stats.located}/{stats.total} · 已核查 {stats.verified}/
              {stats.total} · 必需文献论点{" "}
              {stats.ratio === null
                ? "不适用"
                : `${stats.covered}/${stats.required}`}
            </strong>
            <button
              className="btn"
              onClick={() => download("引用审查报告", report)}
            >
              下载核查报告
            </button>
            <button className="btn" onClick={() => setExpanded(!expanded)}>
              {expanded ? "隐藏问题" : "查看问题"} · {report.issues.length}
            </button>
          </div>
          {expanded &&
            report.issues.map((r: Row, i: number) => (
              <p key={i}>
                {r.section_id ? chapter(r.section_id) : "全文"} · {r.reason}
              </p>
            ))}
          {!report.plan_id && <p>可查看旧引用。完成计划确认后可逐处核查。</p>}
          {report.occurrences
            .filter((o: Row) => !sid || o.section_id === sid)
            .map((o: Row, i: number) => (
              <article key={o.id || i}>
                <h3>
                  {chapter(o.section_id)} · {title(o.reference_id)}
                </h3>
                <p>
                  {o.broken ? "引用断裂" : o.verified ? "已核查" : "待核查"}
                </p>
                {!o.broken && (
                  <>
                    <blockquote>
                      {Array.from(o.paragraph as string)
                        .slice(0, o.offset)
                        .join("")}
                      <mark> 引用 </mark>
                      {Array.from(o.paragraph as string)
                        .slice(o.offset)
                        .join("")}
                    </blockquote>
                    <div className="cp-line">
                      {o.source_ids.map((id: string, j: number) => (
                        <button
                          key={id}
                          className="btn"
                          onClick={() =>
                            openRef(
                              o.reference_id,
                              { id, origin: "source" },
                              o.id,
                            )
                          }
                        >
                          原来源 {j + 1}
                        </button>
                      ))}
                      {o.units.map((u: Row) => (
                        <button
                          className="btn"
                          key={u.unit_id}
                          onClick={() =>
                            openRef(
                              o.reference_id,
                              { id: u.unit_id, origin: "unit" },
                              o.id,
                            )
                          }
                        >
                          {u.is_current ? "当前" : "历史"}单元 ·{" "}
                          {u.page || "未登记"} 页
                        </button>
                      ))}
                    </div>
                    {o.links.map((l: Row) => (
                      <p key={l.assignment_id}>
                        {l.valid ? "已核查" : "待复核"} · {l.text} {l.reviewer}{" "}
                        {l.note}
                      </p>
                    ))}
                    {assignments
                      .filter(
                        (a) =>
                          a.section_id === o.section_id &&
                          a.reference_id === o.reference_id &&
                          report.assignments[a.id] &&
                          w.valid_ids.includes(a.id) &&
                          report.assignments[a.id].reviewed_at ===
                            a.reviewed_at,
                      )
                      .map((a) => (
                        <details key={a.id}>
                          <summary>对照计划 · {a.wording}</summary>
                          <form
                            onSubmit={(e) => {
                              e.preventDefault();
                              const d = new FormData(e.currentTarget);
                              const v = String(d.get("text")).trim();
                              void mutate(
                                "/occurrences/" + o.id + "/reviews",
                                {
                                  anchor: o.anchor,
                                  revision_id: o.revision_id,
                                  assignment_id: a.id,
                                  plan_id: report.plan_id,
                                  text: v,
                                  start: o.suggested_start,
                                  previous:
                                    o.links.find(
                                      (l: Row) => l.assignment_id === a.id,
                                    )?.previous || null,
                                  quotes: a.ranges.map((r: Row) => r.quote),
                                  note: d.get("note"),
                                },
                                "POST",
                              );
                            }}
                          >
                            <p>
                              {relations[a.relation]} · {a.conditions}{" "}
                              {a.limitations}
                            </p>
                            <label>
                              实际原句（紧邻引用前）
                              <textarea
                                name="text"
                                required
                                readOnly
                                defaultValue={o.suggested_text}
                              />
                            </label>
                            <EvidenceCheck
                              ranges={a.ranges}
                              onOpen={(r) => openRef(a.reference_id, r)}
                            />
                            {author()}
                            <button
                              className="btn primary"
                              disabled={locked || busy}
                            >
                              确认此处表述
                            </button>
                          </form>
                        </details>
                      ))}
                    <button
                      className="btn"
                      onClick={() => {
                        switchView("plan");
                        setSid(o.section_id);
                        setReverse("");
                        chooseClaim("");
                      }}
                    >
                      回到本章规划
                    </button>
                  </>
                )}
              </article>
            ))}
        </>
      )}
    </section>
  );
}

export function CitationReviewPanel({
  pid,
  sectionId,
}: {
  pid: string;
  sectionId?: string;
}) {
  const [show, setShow] = useState(false);
  return (
    <details
      className="panel cp-entry"
      onToggle={(e) => setShow(e.currentTarget.open)}
    >
      <summary>正文引用与原文核查</summary>
      {show && (
        <CitationPlanning
          key={pid + sectionId}
          pid={pid}
          initial="audit"
          sectionId={sectionId}
        />
      )}
    </details>
  );
}
