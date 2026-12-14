import { useState } from "react";
import { api, apiUrl, send } from "../client";
import { useApp } from "../core/WorkbenchContext";
import { Row } from "../core/presentation";
import { useLoad } from "../core/useResource";
import { flushWriters } from "../editor/saveCoordinator";
import "../editor/manuscript.css";

export async function queueExport(pid: string, options: Row, version?: string) {
  if (!(await flushWriters())) throw Error("正文未保存，导出已取消");
  const expected_version =
    version || (await api(`/projects/${pid}/manuscript-head`)).version;
  return send(`/projects/${pid}/exports`, {
    ...options,
    expected_version,
    idempotency_key: crypto.randomUUID(),
  });
}
export function ManuscriptHead({ pid, tick }: { pid: string; tick: number }) {
  const { act, refresh } = useApp();
  const { data, error } = useLoad(
    "/projects/" + pid + "/manuscript-head",
    tick,
  );
  const [scope, setScope] = useState<string[]>([]);
  const rows: Row[] = data?.sections || [];
  return (
    <section className="ms-checks">
      <strong>本次导出版本</strong>
      {data?.features && (
        <details>
          <summary>本项目的编辑与发布权限</summary>
          {(["editing", "publication"] as const).map((k) => (
            <label key={k}>
              <input
                type="checkbox"
                checked={!!data.features[k]}
                onChange={(e) => {
                  const value = e.target.checked;
                  void act(async () => {
                    await send(
                      `/projects/${pid}/manuscript-features`,
                      { [k]: value },
                      "PATCH",
                    );
                    refresh();
                  }, "项目设置已更新");
                }}
              />
              {k === "editing" ? "允许保存 Markdown" : "允许申请和发布定稿"}
            </label>
          ))}
        </details>
      )}
      {error && <p role="alert">{String(error)}</p>}
      <p>
        {rows.filter((s) => s.confirmed).length} / {rows.length} 个章节已确认 ·
        目录 {data?.outline_revision_id?.slice(0, 8)} · 模板{" "}
        {data?.template?.slice(0, 8) || "项目样式"}
      </p>
      {["cover", "declaration"].map((k) => {
        const asset = data?.frontmatter?.[k];
        return (
          asset && (
            <small key={k}>
              {k === "cover" ? "封面" : "声明"} · {asset.name} ·{" "}
              {asset.sha256.slice(0, 12)} ·{" "}
              {data.frontmatter[k + "_enabled"] ? "已启用" : "未启用"}
            </small>
          )
        );
      })}
      {!rows.length ? (
        <p>请先在提纲中添加章节并保存正文。</p>
      ) : (
        <details>
          <summary>核对工作稿、确认稿与局部试排范围</summary>
          <ul>
            {rows.map((s) => (
              <li key={s.id}>
                <label>
                  <input
                    type="checkbox"
                    disabled={!s.current_revision_id}
                    checked={scope.includes(s.id)}
                    onChange={(e) =>
                      setScope(
                        e.target.checked
                          ? [...scope, s.id]
                          : scope.filter((x) => x !== s.id),
                      )
                    }
                  />{" "}
                  {s.title} · 工作稿{" "}
                  {s.current_revision_id?.slice(0, 8) || "无"} ·{" "}
                  {s.confirmed
                    ? "已确认"
                    : `待确认，旧确认稿 ${s.approved_revision_id?.slice(0, 8) || "无"}`}
                </label>
              </li>
            ))}
          </ul>
          <button
            className="btn"
            disabled={!scope.length}
            onClick={() =>
              void act(
                () =>
                  queueExport(
                    pid,
                    { mode: "draft", section_ids: scope, pdf: true },
                    data.version,
                  ),
                "局部试排已排队",
              )
            }
          >
            试排所选章节
          </button>
        </details>
      )}
    </section>
  );
}
const status: Record<string, string> = {
  cancelled: "导出已取消",
  published: "已发布定稿",
  awaiting_review: "待逐页复核",
  manual_copy: "Word 手改件",
  render_failed: "分页失败",
  qa_failed: "逐页检查失败",
  structure_failed: "结构检查失败",
  conversion_failed: "转换失败",
  blocked: "已拦截",
  staging: "校验中",
};
export function statusLabel(item: Row) {
  return (
    status[item.status] ||
    (item.section_ids
      ? "局部试排"
      : item.mode === "strict"
        ? "严格检查记录"
        : "草稿")
  );
}
export function DeliveryReview({ item }: { item: Row }) {
  const { refresh } = useApp();
  const [page, setPage] = useState(1),
    [note, setNote] = useState(""),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [result, setResult] = useState("");
  const [decisions, setDecisions] = useState<Row>(item.page_reviews || {});
  const qa = item.page_qa;
  const p = qa?.pages[page - 1];
  const image = item.artifacts?.find(
    (a: Row) => a.name === `page-${String(page).padStart(3, "0")}.png`,
  );
  const reviewed = Object.values(decisions).filter(
    (d) => d.decision === "accept",
  ).length;
  const body = { output_hash: item.output_hash, pdf_hash: item.pdf_hash };
  const submit = async (action: string) => {
    setBusy(true);
    setError("");
    try {
      if (action === "publish") {
        await send(`/exports/${item.id}/actions/publish`, body);
        setResult("定稿已发布");
      } else {
        setDecisions(
          await send(`/exports/${item.id}/page-reviews`, {
            ...body,
            page,
            decision: action,
            note,
          }),
        );
        setNote("");
        if (action === "accept" && page < qa.page_count) setPage(page + 1);
      }
      refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="ms-checks">
      {item.error && <p role="alert">{item.error}</p>}
      <small>
        {item.snapshot_id
          ? "快照 " + item.snapshot_id.slice(0, 12)
          : "历史记录缺少快照"}{" "}
        {item.output_hash && " · 文件 " + item.output_hash.slice(0, 12)}{" "}
        {item.historical_incomplete && " · 历史核对信息不完整"}{" "}
        {item.parent_export_id &&
          " · 源文件 " + item.parent_export_id.slice(0, 10)}{" "}
        {item.reason}
      </small>
      {item.checks?.word_budget && (() => {
        const budget = item.checks.word_budget as Row;
        const evidence = (budget.school_evidence || {}) as Row;
        const calibration = (budget.calibration || {}) as Row;
        const samples: Row[] = calibration.samples || [];
        const statusLabel: Record<string, string> = { pending: "学校口径待核实", author_confirmed: "作者已确认（未完成校准）", confirmed: "来源与样例已记录（作者声明）", not_applicable: "标记为不适用" };
        return <details className="mt">
          <summary>字数口径：{budget.school_compliance_claim_supported ? "有来源与样例记录" : "内部统计，非学校合规结论"}</summary>
          <p>本次导出实际统计 {budget.total_actual ?? "—"} · 算法 {budget.algorithm_version || "—"} · 单位 {budget.unit || "—"}</p>
          <p>学校状态：{statusLabel[String(budget.school_requirement_status)] || "未知"}。规则：{evidence.title || "未记录学校正式规则"}；来源：{evidence.source_ref || "未记录"}{evidence.locator ? `（${evidence.locator}）` : ""}</p>
          {calibration.comparator && <p>校准工具：{calibration.comparator} · 核对人：{calibration.verified_by || "未记录"} · {calibration.accepted ? "样例已标记为接受" : "样例尚未接受"}</p>}
          {!!samples.length && <ul>{samples.map((sample,index) => <li key={`${sample.label}-${index}`}>{sample.label}: 对照 {sample.comparator_count}，工作台 {sample.workbench_count}，差值 {sample.delta > 0 ? "+" : ""}{sample.delta}</li>)}</ul>}
          <p className="muted">{budget.note || "内部计数仅供过程参考，最终以学校正式口径及指定软件复核为准。"}</p>
        </details>;
      })()}
      {item.lineage && (
        <details>
          <summary>查看冻结版本</summary>
          {item.lineage.sections.map(([s, r]: string[]) => (
            <small key={s}>
              {item.lineage.section_titles?.[s] || s.slice(0, 8)} ·{" "}
              {r?.slice(0, 10) || "无正文"}
            </small>
          ))}
          <small>
            目录 {item.lineage.outline_revision_id.slice(0, 10)} · 书目{" "}
            {item.lineage.bibliography_revision_id.slice(0, 10)} · 图表{" "}
            {item.lineage.asset_manifest_hash.slice(0, 10)}
          </small>
        </details>
      )}
      {qa && (
        <p>
          自动检查 {qa.page_count} 页 · 人工通过 {reviewed} 页 · 仍需核对{" "}
          {qa.page_count - reviewed} 页
        </p>
      )}
      {item.status === "awaiting_review" && p && (
        <details>
          <summary>逐页核对并发布</summary>
          <div className="ms-tools">
            <select
              aria-label="复核页码"
              value={page}
              onChange={(e) => {
                setPage(Number(e.target.value));
                setNote("");
              }}
            >
              {qa.pages.map((v: Row) => (
                <option key={v.page} value={v.page}>
                  第 {v.page} 页 ·{" "}
                  {decisions[v.page]?.decision === "accept"
                    ? "已通过"
                    : decisions[v.page]
                      ? "需修复"
                      : "待核对"}
                </option>
              ))}
            </select>
            <span>
              {p.warnings?.join(" · ") || "请核对字体、裁切、图题和跨页表头"}
            </span>
          </div>
          {image && (
            <div className="ms-page">
              <img src={apiUrl(image.download_url)} alt={`第 ${page} 页预览`} />
              {p.boxes?.map(([x, y, r, b]: number[], i: number) => (
                <i
                  key={i}
                  style={{
                    left: (x / p.width) * 100 + "%",
                    top: (y / p.height) * 100 + "%",
                    width: ((r - x) / p.width) * 100 + "%",
                    height: ((b - y) / p.height) * 100 + "%",
                  }}
                />
              ))}
            </div>
          )}
          <p>上次意见 {decisions[page]?.note || "无"}</p>
          <div className="ms-tools">
            <input
              placeholder="本页复核意见"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
            <button
              className="btn"
              disabled={busy}
              onClick={() => void submit("repair")}
            >
              标记需修复
            </button>
            <button
              className="btn"
              disabled={busy || !image}
              onClick={() => void submit("accept")}
            >
              本页通过
            </button>
            <button
              className="btn primary"
              disabled={busy || reviewed !== qa.page_count}
              onClick={() => void submit("publish")}
            >
              发布已核对的 Word
            </button>
          </div>
        </details>
      )}
      {item.artifacts?.some(
        (a: Row) => a.name === item.filename && a.name.endsWith(".docx"),
      ) && (
        <details>
          <summary>登记 Word 手改稿并核对差异</summary>
          <form
            className="ms-tools"
            onSubmit={async (e) => {
              e.preventDefault();
              const body = new FormData(e.currentTarget);
              setBusy(true);
              try {
                const r = await api(`/exports/${item.id}/word-edits`, {
                  method: "POST",
                  body,
                });
                setResult(r.diff || "已登记，未发现段落文字变化");
                refresh();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <input type="file" name="file" accept=".docx" required />
            <input name="reason" placeholder="修改原因" required />
            <button disabled={busy} className="btn">
              保留独立副本
            </button>
          </form>
        </details>
      )}
      {error && <p role="alert">{error}</p>}
      {result && <pre>{result}</pre>}
    </div>
  );
}
