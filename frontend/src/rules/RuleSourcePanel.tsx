import { useEffect, useState } from "react";
import { api, apiUrl, send } from "../client";
import type { Row } from "../workspace/types";
const kinds: Record<string, string> = {
  graduation_thesis: "毕业论文",
  literature_assignment: "独立综述作业",
  proposal: "开题报告",
  retrieval_assignment: "检索实训",
  tool_tutorial: "工具教程",
  assessment_rubric: "评分参考",
  thesis_example: "论文样例",
};
function SupportEvidence({ row, onSaved }: { row: Row; onSaved: () => void }) {
  const [source, setSource] = useState(""),
    [reason, setReason] = useState(""),
    [compared, setCompared] = useState(false),
    [error, setError] = useState("");
  return (
    <article>
      <p>{row.statement}</p>
      <p className="muted">作者身份保留，支持来源需单独核对。</p>
      {row.candidate_supports.map((s: Row) => (
        <details key={s.source_id}>
          <summary>
            {s.file} · 第{s.page}页
          </summary>
          <p>{s.preview}</p>
        </details>
      ))}
      <label className="field">
        <span>支持原件</span>
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="">选择已对照的来源</option>
          {row.candidate_supports.map((s: Row) => (
            <option key={s.source_id} value={s.source_id}>
              {s.file} · 第{s.page}页
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>来源支持依据</span>
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <label>
        <input
          type="checkbox"
          checked={compared}
          onChange={(e) => setCompared(e.target.checked)}
        />
        已对照原件确认支持关系
      </label>
      <button
        className="btn"
        disabled={!source || !compared || reason.trim().length < 8}
        onClick={() =>
          void send(
            `/rules/${row.rule_id}/source-supports`,
            {
              edit_revision: row.edit_revision,
              expected_support_revision: row.support_revision,
              source_id: source,
              original_compared: compared,
              reason,
            },
            "PUT",
          )
            .then(onSaved)
            .catch((e) => setError(e.message))
        }
      >
        保存支持关系，保留作者身份
      </button>
      {error && <p className="alert">{error}</p>}
    </article>
  );
}
function ImageExcerptReview({
  item,
  onSaved,
}: {
  item: Row;
  onSaved: () => void;
}) {
  const [compared, setCompared] = useState(false),
    [reason, setReason] = useState(""),
    [error, setError] = useState("");
  const [imageOpen, setImageOpen] = useState(false);
  const image = item.review.source.image_sha256;
  if (!image || !item.rule?.edit_revision) return null;
  return (
    <details onToggle={(event) => setImageOpen(event.currentTarget.open)}>
      <summary>对照原图核对本摘录</summary>
      {imageOpen && <img
        loading="lazy"
        decoding="async"
        src={apiUrl(`/images/${image}`)}
        alt="待核对摘录对应的原图"
        style={{ maxWidth: "100%", height: "auto" }}
      />}
      <p>{item.rule.statement}</p>
      <label>
        <input
          type="checkbox"
          checked={compared}
          onChange={(e) => setCompared(e.target.checked)}
        />
        已对照原图逐字核对这段原句
      </label>
      <label className="field">
        <span>原图校对依据</span>
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <button
        className="btn"
        disabled={!compared || reason.trim().length < 8}
        onClick={() =>
          void send(`/rules/${item.rule.id}/verify-original`, {
            edit_revision: item.rule.edit_revision,
            image_sha256: image,
            quote: item.rule.statement,
            original_compared: compared,
            reason,
          })
            .then(onSaved)
            .catch((e) => setError(e.message))
        }
      >
        保存摘录校对，继续保留待采用状态
      </button>
      {error && <p className="alert">{error}</p>}
    </details>
  );
}
export default function RuleSourcePanel({
  pid,
  tick = 0,
  onChanged,
}: {
  pid: string;
  tick?: number;
  onChanged?: () => void;
}) {
  const [data, setData] = useState<Row | null>(null),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState(""),
    [kind, setKind] = useState("graduation_thesis"),
    [identity, setIdentity] = useState("course_unverified"),
    [reason, setReason] = useState("");
  const [pkg, setPkg] = useState<Row | null>(null),
    [preview, setPreview] = useState<Row | null>(null),
    [migration, setMigration] = useState<Row | null>(null),
    [objects, setObjects] = useState<Row | null>(null),
    [page, setPage] = useState(1),
    [supports, setSupports] = useState<Row[]>([]),
    [interpretations, setInterpretations] = useState<Row[]>([]),
    [costs, setCosts] = useState<Row | null>(null);
  const load = () =>
    api(`/projects/${pid}/rules/source-workspace`).then(setData);
  useEffect(() => {
    let active = true;
    api(`/projects/${pid}/rules/source-workspace`)
      .then((v) => {
        if (active) setData(v);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [pid, tick]);
  const file = (data?.files ?? []).find((v: Row) => v.id === selected);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const pick = (id: string) => {
    const row = (data?.files ?? []).find((v: Row) => v.id === id);
    setSelected(id);
    setKind(row?.profile?.document_kind ?? "graduation_thesis");
    setIdentity(row?.profile?.identity_status ?? "course_unverified");
    setObjects(null);
  };
  return (
    <section className="panel mb" aria-label="原件分析与规则生成">
      <h2>原件分析与规则生成</h2>
      <p className="muted">
        原文提取、用途解释、身份裁决、规则采用和正文满足分别记录。旧版本与人工要求保留。
      </p>
      {error && (
        <p className="alert" role="alert">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      <details>
        <summary>原件用途与对象核对（{data?.files?.length ?? 0}）</summary>
        <label className="field">
          <span>选择原件</span>
          <select value={selected} onChange={(e) => pick(e.target.value)}>
            <option value="">请选择</option>
            {(data?.files ?? []).map((r: Row) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </label>
        {file && (
          <>
            <p>
              当前用途：{kinds[file.profile.document_kind]}；{file.pages}
              页。用途确认不会自动提高来源权威。
            </p>
            <label className="field">
              <span>原件交付物用途</span>
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                {Object.entries(kinds).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>身份及范围核对</span>
              <select
                value={identity}
                onChange={(e) => setIdentity(e.target.value)}
              >
                <option value="course_unverified">
                  课程资料，正式身份未核定
                </option>
                <option value="cited_identity_pending">转引规范身份待核</option>
                <option value="reviewed_scope">已对照原件核定本用途范围</option>
              </select>
            </label>
            <label className="field">
              <span>用途裁决依据</span>
              <textarea
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                minLength={8}
              />
            </label>
            <button
              className="btn"
              disabled={busy || reason.trim().length < 8}
              onClick={() =>
                void act(async () => {
                  await send(
                    `/projects/${pid}/files/${selected}/rule-profile`,
                    {
                      expected_revision: file.profile_revision,
                      document_kind: kind,
                      identity_status: identity,
                      reason,
                    },
                    "PUT",
                  );
                  await load();
                  onChanged?.();
                  setMessage("已保存用途裁决，请预览并发布新版本后生效。");
                })
              }
            >
              保存原件用途
            </button>
            <label className="field">
              <span>原件对象页码</span>
              <input
                type="number"
                min={1}
                max={file.pages}
                value={page}
                onChange={(e) => setPage(Number(e.target.value))}
              />
            </label>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                void act(async () =>
                  setObjects(
                    await api(
                      `/projects/${pid}/files/${selected}/rule-objects?page=${page}`,
                    ),
                  ),
                )
              }
            >
              查看原页对象结构
            </button>
            {objects && (
              <div>
                <p>
                  本页对象
                  {objects.object_graph?.nodes?.length ??
                    objects.rows?.length ??
                    0}
                  个；对象存在不等于已经解释或采用。
                </p>
                <pre
                  style={{
                    whiteSpace: "pre-wrap",
                    maxHeight: 300,
                    overflow: "auto",
                  }}
                >
                  {JSON.stringify(
                    objects.object_graph ?? objects.rows,
                    null,
                    2,
                  )}
                </pre>
              </div>
            )}
          </>
        )}
      </details>
      <details>
        <summary>导入原件审计包到待审区</summary>
        <p className="muted">
          核验文件哈希、原页、原句和图片归属。图像校对声明保留为待核，导入不会直接发布或提升为强制要求。
        </p>
        <label className="field">
          <span>选择原件审计规则包 JSON</span>
          <input
            type="file"
            accept=".json,application/json"
            disabled={busy}
            onChange={(e) => {
              const chosen = e.target.files?.[0];
              setPreview(null);
              setPkg(null);
              if (chosen)
                void act(async () => {
                  if (chosen.size > 8 * 1024 * 1024)
                    throw new Error("审计包应不超过8MiB");
                  const value = JSON.parse(await chosen.text());
                  setPkg(value);
                });
            }}
          />
        </label>
        <button
          className="btn"
          disabled={busy || !pkg}
          onClick={() =>
            void act(async () =>
              setPreview(
                await api(`/projects/${pid}/rules/audit-import/preview`, {
                  method: "POST",
                  body: JSON.stringify({ package: pkg }),
                }),
              ),
            )
          }
        >
          预览导入差异
        </button>
        {preview && (
          <>
            <p>
              新增候选{preview.new_candidates}条、参考{preview.new_references}
              条，关联既有{preview.existing_count}条；未发布。
            </p>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const v = await send(
                    `/projects/${pid}/rules/audit-import/apply`,
                    { package: pkg, expected_hash: preview.hash },
                  );
                  await load();
                  onChanged?.();
                  setMessage(
                    `已建立${v.created_rule_ids.length}条待审记录，正文和生效包保持。`,
                  );
                  setPreview(null);
                })
              }
            >
              导入到待审区
            </button>
          </>
        )}
      </details>
      <details>
        <summary>预览编译升级与新旧差异</summary>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void act(async () =>
              setMigration(
                await api(`/projects/${pid}/rules/migration-preview`),
              ),
            )
          }
        >
          读取当前包升级差异
        </button>
        {migration && (
          <>
            <p>
              当前版本V{migration.previous_package_version}；
              {migration.raw_rule_count}条原句保留。预览不是发布。
            </p>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>条款</th>
                    <th>原用途/对象</th>
                    <th>新用途/对象</th>
                    <th>依据</th>
                  </tr>
                </thead>
                <tbody>
                  {migration.changes
                    .filter(
                      (r: Row) =>
                        r.before.document_kind !== r.after.document_kind ||
                        r.before.target !== r.after.target ||
                        JSON.stringify(r.before.stages) !==
                          JSON.stringify(r.after.stages),
                    )
                    .map((r: Row) => (
                      <tr key={r.rule_id}>
                        <td>{r.statement}</td>
                        <td>
                          {kinds[r.before.document_kind] ??
                            r.before.document_kind}{" "}
                          / {r.before.target}
                        </td>
                        <td>
                          {kinds[r.after.document_kind] ??
                            r.after.document_kind}{" "}
                          / {r.after.target}
                        </td>
                        <td>{r.reasons.join("；")}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            <button
              className="btn"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const v = await send(
                    `/projects/${pid}/rules/apply-migration`,
                    { expected_hash: migration.hash },
                  );
                  setMessage(`已发布V${v.package.version}，历史版本继续保留。`);
                  setMigration(null);
                  await load();
                  onChanged?.();
                })
              }
            >
              应用已预览的升级并发布新版本
            </button>
          </>
        )}
      </details>
      <details>
        <summary>人工要求的原件支持线索</summary>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void act(async () =>
              setSupports(
                (await api(`/projects/${pid}/rules/source-supports`)).items,
              ),
            )
          }
        >
          读取原件支持建议
        </button>
        {supports.map((r: Row) => (
          <SupportEvidence
            key={r.rule_id}
            row={r}
            onSaved={() =>
              void api(`/projects/${pid}/rules/source-supports`).then((v) =>
                setSupports(v.items),
              )
            }
          />
        ))}
      </details>
      <details>
        <summary>导入解释与采用状态</summary>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void act(async () =>
              setInterpretations(
                (await api(`/projects/${pid}/rules/interpretations`)).items,
              ),
            )
          }
        >
          读取条款解释记录
        </button>
        {interpretations.map((r: Row) => (
          <article key={r.rule?.id ?? r.review.audit_id}>
            <p>{r.rule?.statement}</p>
            <ImageExcerptReview
              item={r}
              onSaved={() =>
                void api(`/projects/${pid}/rules/interpretations`).then((v) =>
                  setInterpretations(v.items),
                )
              }
            />
            <small>
              状态：{r.rule?.state}；用途：
              {kinds[r.review.interpretation.document_kind]}
              ；原文保持。解释建议尚未采用。
            </small>
            <p>
              对象：{r.review.interpretation.target_component}；原页：
              {r.review.source.file_name} · 第{r.review.source.page}页
            </p>
          </article>
        ))}
      </details>
      <details>
        <summary>规则处理的实际请求与费用</summary>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            void act(async () =>
              setCosts(await api(`/projects/${pid}/rules/cost-stages`)),
            )
          }
        >
          读取规则阶段账本
        </button>
        {costs && (
          <>
            <p>{costs.scope}。本地义务库存不调用模型。</p>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>阶段</th>
                    <th>请求</th>
                    <th>已知费用</th>
                    <th>未定价</th>
                  </tr>
                </thead>
                <tbody>
                  {costs.stages.map((r: Row) => (
                    <tr key={r.stage}>
                      <td>{r.stage}</td>
                      <td>{r.requests}</td>
                      <td>{Number(r.known_cost).toFixed(6)}</td>
                      <td>{r.unpriced_requests}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </details>
    </section>
  );
}
