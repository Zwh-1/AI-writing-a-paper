import { useState, useRef, useEffect } from "react";
import { api, send, ApiError } from "../client";
import { Row, parse } from "../core/presentation";
import { registerWriter } from "./saveCoordinator";
import DocumentPreview from "../paper/DocumentPreview";
import "./manuscript.css";

export function mergeBlocks(base: string, local: string, remote: string) {
  const split = (s: string) =>
    s
      .split(/(?=^<!-- block:)/m)
      .map((v) => v.trimEnd())
      .filter(Boolean);
  const id = (v: string) => v.match(/^<!-- block:([^ ]+) -->/)?.[1] || "";
  const normalize = (s: string) =>
    split(s)
      .map((v) => v.replace(/^(<!-- block:[^ ]+ -->\n)[\s\S]*/, "$1"))
      .join("\n\n");
  const lists = [base, local, remote].map(split);
  if (
    lists.some(
      (xs) =>
        xs.some((x) => !id(x)) ||
        new Set(xs.map(id)).size !== xs.length ||
        xs.map(id).join(",") !== lists[0].map(id).join(","),
    )
  )
    return null;
  const out = [];
  for (let i = 0; i < lists[0].length; i++) {
    const [a, b, c] = lists.map((xs) => xs[i]);
    if (a !== b && a !== c && b !== c) return null;
    const content = (v: string) => v.replace(/^<!-- block:[^ ]+ -->\n/, "");
    const left = content(b),
      right = content(c),
      original = content(a);
    if (left !== right && left !== original && right !== original) return null;
    out.push(a.split("\n")[0] + "\n" + (left === original ? right : left));
  }
  return out.join("\n\n");
}

export default function MarkdownEditor({
  sid,
  pid,
  refs,
  assets,
  figures,
  onSaved,
  close,
}: {
  sid: string;
  pid: string;
  refs: Row[];
  assets: Row[];
  figures: Row[];
  onSaved: (r: Row) => void;
  close: () => void;
}) {
  const path = `/sections/${sid}/markdown`,
    storage = "manuscript-md:" + sid;
  const [base, setBase] = useState<Row | null>(null),
    baseRef = useRef<Row | null>(null),
    [source, setSource] = useState(""),
    [preview, setPreview] = useState<Row | null>(null),
    [remote, setRemote] = useState<Row | null>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [compare, setCompare] = useState(true),
    [note, setNote] = useState(""),
    [older, setOlder] = useState("");
  const [inspect, setInspect] = useState<Row | null>(null);
  const input = useRef<HTMLTextAreaElement>(null),
    pending = useRef(false),
    flush = useRef<() => Promise<boolean>>(async () => false),
    generation = useRef(0);
  const dirty = !!base && source !== base.source;
  useEffect(() => {
    let active = true;
    void api(path)
      .then((data) => {
        if (!active) return;
        baseRef.current = data;
        let draft;
        try {
          draft = JSON.parse(localStorage.getItem(storage) || "null");
        } catch {}
        if (draft?.base && draft.base.mapping_hash !== data.mapping_hash) {
          setRemote(data);
          setBase(draft.base);
        } else setBase(data);
        setSource(draft?.source ?? data.source);
      })
      .catch((e) => setError(e.message));
    return () => {
      active = false;
    };
  }, [sid]);
  function edit(value: string) {
    setSource(value);
    setPreview(null);
    generation.current++;
    try {
      localStorage.setItem(storage, JSON.stringify({ source: value, base }));
    } catch {
      setError("浏览器草稿空间不足，请下载源码副本");
    }
  }
  function payload() {
    return {
      source,
      base_revision_id: base?.base_revision_id,
      mapping_hash: base?.mapping_hash,
      reason: note,
    };
  }
  async function failure(e: unknown) {
    setError(e instanceof Error ? e.message : String(e));
    if (e instanceof ApiError && e.status === 409) {
      const current = await api(path, { cache: "no-store" });
      baseRef.current = current;
      if (current.mapping_hash !== base?.mapping_hash) setRemote(current);
    }
  }
  useEffect(() => {
    if (!base || remote || !source) return;
    let active = true;
    const timer = setTimeout(() => {
      void send(path + "/preview", payload())
        .then((data) => {
          if (active) {
            setPreview(data);
            setError("");
          }
        })
        .catch((e) => {
          if (active) void failure(e);
        });
    }, 360);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [base, source, remote]);
  async function save() {
    const saveBase = baseRef.current ?? base;
    if (pending.current || remote || !base || !saveBase) return false;
    if (!dirty) return true;
    if (base.editable === false) return false;
    pending.current = true;
    setBusy(true);
    const rev = generation.current;
    const content = source;
    try {
      const currentPayload = {
        ...payload(),
        base_revision_id: saveBase.base_revision_id,
        mapping_hash: saveBase.mapping_hash,
        source: content,
      };
      const check = await send(path + "/preview", currentPayload);
      if (rev !== generation.current) return false;
      setPreview(check);
      if (
        check.changes.some((d: Row) => d.evidence_review || !d.after) &&
        !confirm("修改涉及删除内容或已关联的证据。已核对差异并保存为新草稿？")
      )
        return false;
      const data = await send(
        path,
        { ...currentPayload, confirm_changes: true },
        "PUT",
      );
      baseRef.current = data;
      setBase(data);
      if (generation.current === rev) setSource(data.source);
      setNote("");
      setError("");
      setPreview(null);
      try {
        localStorage.removeItem(storage);
      } catch {}
      if (data.revision) onSaved(data.revision);
      return true;
    } catch (e) {
      await failure(e);
      return false;
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  flush.current = save;
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty || busy;
  useEffect(() => {
    const before = (e: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", before);
    const remove = registerWriter("markdown:" + sid, {
      dirty: () => dirtyRef.current,
      flush: async () => {
        const ok = await flush.current();
        if (ok) dirtyRef.current = false;
        return ok;
      },
    });
    return () => {
      remove();
      window.removeEventListener("beforeunload", before);
    };
  }, [sid]);
  async function decide(action: string) {
    if (!base || dirty || busy) return;
    setBusy(true);
    try {
      const data = await send(`/sections/${sid}/approval-events`, {
        action,
        previous_id: base.approval?.id ?? null,
        revision_id:
          action === "revoke"
            ? base.approval.revision_id
            : base.base_revision_id,
        note,
      });
      setBase(data);
      setError("");
      setNote("");
    } catch (e) {
      await failure(e);
    } finally {
      setBusy(false);
    }
  }
  function insert(value: string) {
    const el = input.current;
    if (!el || !value) return;
    const a = el.selectionStart;
    edit(source.slice(0, a) + value + source.slice(el.selectionEnd));
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(a + value.length, a + value.length);
    });
  }
  function download() {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([source], { type: "text/markdown" }));
    a.download = `${sid.slice(0, 8)}-${base?.base_revision_id?.slice(0, 8) || "草稿"}.md`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  const merged =
    remote && base ? mergeBlocks(base.source, source, remote.source) : null;
  function rebase(value: string) {
    setSource(value);
    baseRef.current = remote;
    setBase(remote);
    setRemote(null);
    setError("");
    try {
      localStorage.setItem(
        storage,
        JSON.stringify({ source: value, base: remote }),
      );
    } catch {}
  }
  return (
    <section className="ms-panel" aria-label="Markdown 正文编辑">
      <div className="ms-tools">
        <button
          className="btn"
          disabled={busy}
          onClick={async () => {
            if (!base || (await save())) close();
          }}
        >
          返回富文本
        </button>
        <button
          className="btn"
          aria-pressed={compare}
          onClick={() => setCompare(!compare)}
        >
          {compare ? "仅看源码" : "对照预览"}
        </button>
        <button className="btn" onClick={download}>
          下载编辑稿
        </button>
        <button
          className="btn primary"
          disabled={!dirty || busy || !!remote || base?.editable === false}
          onClick={() => void save()}
        >
          保存 Markdown
        </button>
      </div>
      <p role="status">
        {base?.title} · {base?.editable === false && "只读对照 · "}工作修订{" "}
        {base?.base_revision_id?.slice(0, 8) || "尚未保存"} · 最近确认{" "}
        {base?.approval?.action === "approve"
          ? base.approval.revision_id.slice(0, 8)
          : "暂无"}{" "}
        ·{" "}
        {dirty
          ? "本地草稿"
          : base?.last_event?.action === "submit" &&
              base.last_event.revision_id === base.base_revision_id
            ? "已送审"
            : "已同步"}{" "}
        {preview &&
          `· 本次增减 ${preview.word_delta} 字 · ${preview.counts.total} / ${preview.target_words || "未设目标"} 字`}
      </p>
      {error && (
        <p className="alert" role="alert">
          {error}
        </p>
      )}
      {remote && (
        <div className="ms-conflict">
          <strong>当前修订已变化。对照三份内容后再合并。</strong>
          <details>
            <summary>原始基线</summary>
            <pre>{base?.source}</pre>
          </details>
          <details open>
            <summary>服务端最新稿</summary>
            <pre>{remote.source}</pre>
          </details>
          <button
            className="btn"
            disabled={merged === null}
            onClick={() => rebase(merged!)}
          >
            合并不同段落的修改
          </button>
          <button
            className="btn"
            onClick={() => {
              if (
                confirm(
                  "已手动将最新内容合入下方文本？将以最新版本为基线，保存前仍可核对差异。",
                )
              )
                rebase(source);
            }}
          >
            我已手工合并
          </button>
          <button
            className="btn"
            onClick={() => {
              if (confirm("放弃本机改动并使用最新稿？")) rebase(remote.source);
            }}
          >
            使用最新稿
          </button>
        </div>
      )}
      <fieldset
        disabled={!base || busy || base.editable === false}
        className="ms-tools"
      >
        <select
          aria-label="Markdown 插入文献"
          value=""
          onChange={(e) => insert(`[cite:${e.target.value}]`)}
        >
          <option value="">插入引用</option>
          {refs.map((x) => (
            <option key={x.id} value={x.id}>
              {parse(x.metadata).title || x.id}
            </option>
          ))}
        </select>
        <select
          aria-label="Markdown 插入图表引用"
          value=""
          onChange={(e) => insert(`[figref:${e.target.value}]`)}
        >
          <option value="">交叉引用</option>
          {figures.map((x) => (
            <option key={x.node_id} value={`${x.section_id}:${x.node_id}`}>
              {x.label} {x.caption}
            </option>
          ))}
        </select>
        <button className="btn" onClick={() => insert("$x^2$")}>
          公式
        </button>
        <button
          className="btn"
          onClick={() => insert("\n\n```python\nprint(1)\n```\n\n")}
        >
          代码块
        </button>
        <button
          className="btn"
          onClick={() => {
            const el = input.current;
            if (!el) return;
            const id = crypto.randomUUID().slice(0, 8);
            edit(
              source.slice(0, el.selectionStart) +
                `[^${id}]` +
                source.slice(el.selectionEnd) +
                `\n\n[^${id}]: 脚注内容`,
            );
          }}
        >
          脚注
        </button>
        <button
          className="btn"
          onClick={() =>
            insert("\n\n| 项目 | 说明 |\n| --- | --- |\n| 示例 | 内容 |\n\n")
          }
        >
          表格
        </button>
      </fieldset>
      <div className={compare ? "ms-columns" : "ms-single"}>
        <textarea
          aria-label="Markdown 正文源码"
          ref={input}
          readOnly={base?.editable === false}
          spellCheck={false}
          disabled={!base || busy}
          value={source}
          onChange={(e) => edit(e.target.value)}
          placeholder="输入正文，使用空行分隔段落。保留已有段落标识，复杂图表请切回富文本编辑。"
        />
        {compare && (
          <article>
            {preview ? (
              <DocumentPreview
                document={preview.document}
                sectionId={sid}
                figures={preview.figures ?? figures}
                onInspect={(node) => {
                  const a = node.attrs;
                  if (node.type === "citation") {
                    const details = preview.citation_details?.[a.nodeId];
                    setInspect(
                      details
                        ? { ...details, nodeId: a.nodeId, loading: true }
                        : null,
                    );
                    if (details)
                      void api(
                        `/sections/${sid}/markdown/citations/${encodeURIComponent(a.nodeId)}?revision_id=${base?.base_revision_id}`,
                        { cache: "no-store" },
                      )
                        .then((fresh: Row) =>
                          setInspect((current) =>
                            current?.nodeId === a.nodeId
                              ? { ...current, ...fresh, loading: false }
                              : current,
                          ),
                        )
                        .catch((e: Error) =>
                          setInspect((current) =>
                            current?.nodeId === a.nodeId
                              ? { ...current, loading: false, error: e.message }
                              : current,
                          ),
                        );
                  } else {
                    const target = preview.figures?.find(
                      (f: Row) =>
                        f.node_id === a.targetId &&
                        (!a.targetSectionId ||
                          a.targetSectionId === f.section_id),
                    );
                    setInspect(target ? { target } : null);
                    if (target?.section_id === sid)
                      input.current
                        ?.closest(".ms-panel")
                        ?.querySelector(
                          `[data-preview-target="${CSS.escape(a.targetId)}"]`,
                        )
                        ?.scrollIntoView({ block: "center" });
                  }
                }}
                assets={assets}
                citations={preview.citations}
              />
            ) : (
              <p>等待有效正文</p>
            )}
          </article>
        )}
      </div>
      {inspect && (
        <aside className="ms-checks" role="status">
          <button className="btn" onClick={() => setInspect(null)}>
            关闭详情
          </button>
          {inspect.target ? (
            <p>
              {inspect.target.section_title} · {inspect.target.label}{" "}
              {inspect.target.caption}
            </p>
          ) : (
            <>
              {inspect.loading && <p role="status">正在加载原文定位…</p>}
              {inspect.error && <p role="alert">{inspect.error}</p>}
              {(inspect.sources || []).map((id: string) => (
                <OriginalSource
                  key={id}
                  pid={pid}
                  rid={inspect.reference_id}
                  citation={inspect.citation_record_id}
                  id={id}
                  origin="source"
                />
              ))}
              {(inspect.units || []).map((id: string) => (
                <OriginalSource
                  key={id}
                  pid={pid}
                  rid={inspect.reference_id}
                  citation={inspect.citation_record_id}
                  id={id}
                  origin="unit"
                />
              ))}
              {inspect.readings?.map((r: Row) => (
                <small key={r.id}>
                  阅读记录 {r.id} · 版本 {r.version} · {r.scope}
                </small>
              ))}
              {inspect.excerpt && <blockquote>{inspect.excerpt}</blockquote>}
              <p>
                当前书目 · {inspect.current?.title || "待核对"}{" "}
                {inspect.changed && "（与采用时不同）"}
              </p>
              <p>
                原支持状态 · {inspect.prior_support || "待核对"} · 来源{" "}
                {inspect.sources?.join("、") || "尚未关联"}
              </p>
              <details open={inspect.changed}>
                <summary>采用时与当前书目对照</summary>
                <pre>{JSON.stringify(inspect.adopted, null, 2)}</pre>
                <pre>{JSON.stringify(inspect.current, null, 2)}</pre>
              </details>
            </>
          )}
        </aside>
      )}
      {base?.protected?.map((n: Row) => (
        <small key={n.node_id}>受保护 · {n.caption || n.type}　</small>
      ))}
      <details open={!!preview?.changes?.length}>
        <summary>修订差异 · {preview?.changes?.length || 0} 处</summary>
        {preview?.changes?.map((d: Row) => (
          <p key={d.node_id}>
            <del>{d.before}</del>
            <br />
            <ins>{d.after}</ins>
            {d.evidence_review && <strong> 请复查原段证据</strong>}
          </p>
        ))}
      </details>
      <div className="ms-tools">
        <select
          aria-label="历史修订"
          value=""
          onChange={(e) =>
            void api(path + "?revision_id=" + e.target.value)
              .then((d) => setOlder(d.source))
              .catch(failure)
          }
        >
          <option value="">查看历史修订</option>
          {base?.versions?.map((v: Row) => (
            <option key={v.id} value={v.id}>
              {v.id.slice(0, 8)} · {v.reason || v.kind}
            </option>
          ))}
        </select>
        <input
          aria-label="修订或审阅说明"
          placeholder="修订或审阅说明"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        <button
          className="btn"
          disabled={dirty || busy || !base?.base_revision_id}
          onClick={() => void decide("submit")}
        >
          送审
        </button>
        <button
          className="btn"
          disabled={dirty || busy || !base?.base_revision_id}
          onClick={() => void decide("approve")}
        >
          确认本章版本
        </button>
        {base?.approval?.action === "approve" && (
          <button
            className="btn"
            disabled={dirty || busy}
            onClick={() => void decide("revoke")}
          >
            撤销确认
          </button>
        )}
      </div>
      {older && <pre>{older}</pre>}
    </section>
  );
}

function OriginalSource({
  pid,
  rid,
  citation,
  id,
  origin,
}: {
  pid: string;
  rid: string;
  citation: string;
  id: string;
  origin: "source" | "unit";
}) {
  const [data, setData] = useState<Row | null>(null),
    [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    const q = new URLSearchParams({
      origin,
      identity: id,
      citation_id: citation,
    });
    void api(`/projects/${pid}/citation-planning/originals/${rid}?${q}`, {
      cache: "no-store",
    })
      .then((v: Row) => {
        if (active) setData(v.items?.[0] ?? null);
      })
      .catch((e: Error) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [pid, rid, citation, id, origin]);
  return (
    <details>
      <summary>
        {origin === "source" ? "原始来源" : "知识证据"} · {id.slice(0, 10)}
      </summary>
      {error ? (
        <p role="alert">{error}</p>
      ) : data ? (
        <>
          <small>
            {data.page ? `第 ${data.page} 页 · ` : ""}
            {data.paragraph || data.block_id || "原文片段"}
          </small>
          <blockquote>{data.text}</blockquote>
        </>
      ) : (
        <p>正在读取…</p>
      )}
    </details>
  );
}
