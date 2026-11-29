import { useState } from "react";
import { api, send } from "../client";
import type { Row } from "../workspace/types";
const stageLabels: Record<string, string> = {
  compose: "正文写作",
  review: "审阅核对",
  plan: "提纲与方案",
  research: "文献检索与资料准备",
  format: "排版",
  export: "导出",
  project_setup: "选题与准备",
};
export default function RuleSemanticEditor({
  rule,
  chapterOptions,
  onSaved,
}: {
  rule: Row;
  chapterOptions: Record<string, string>;
  onSaved: () => void;
}) {
  const routing = rule.adopted_semantics ?? rule.routing ?? {};
  const [kind, setKind] = useState<string>(
    routing.document_kind ?? "graduation_thesis",
  );
  const [stages, setStages] = useState<string[]>(
    routing.stages ?? ["compose", "review"],
  );
  const [chapters, setChapters] = useState<string[]>(
    routing.chapter_kinds?.length ? routing.chapter_kinds : [rule.scope],
  );
  const [aggregation, setAggregation] = useState<string>(
    routing.aggregation ?? "each_section",
  );
  const [authority, setAuthority] = useState<string>(
      rule.source_authority ?? "course",
    ),
    [reason, setReason] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [rebaseAction, setRebaseAction] = useState("retain_as_author"),
    [sourceId, setSourceId] = useState("");
  const [sources, setSources] = useState<Row[]>([]),
    [compared, setCompared] = useState(false);
  const [contextSources, setContextSources] = useState<Row[]>([]),
    [contextId, setContextId] = useState(""),
    [contextQuote, setContextQuote] = useState("");
  if (!rule.id) return null;
  const act = async (
    kind: "semantics" | "authority" | "reset-semantics" | "rebase",
  ) => {
    setBusy(true);
    setError("");
    try {
      if (kind !== "reset-semantics" && reason.trim().length < 8)
        throw new Error("请填写至少8字的原文适用依据");
      const validChapters = chapters.filter((value) => value in chapterOptions);
      const body =
        kind === "semantics"
          ? {
              document_kind: kindValue(),
              stages,
              ...(validChapters.length ? { chapter_kinds: validChapters } : {}),
              aggregation,
              reason,
              ...(contextId && contextQuote
                ? {
                    context_bindings: [
                      { source_id: contextId, quote: contextQuote },
                    ],
                  }
                : {}),
            }
          : kind === "authority"
            ? { authority, reason }
            : kind === "rebase"
              ? {
                  action: rebaseAction,
                  source_id: sourceId,
                  original_compared: compared,
                  reason,
                }
              : {};
      await send(
        `/rules/${rule.id}/${kind}`,
        { edit_revision: rule.edit_revision, ...body },
        kind === "semantics" || kind === "authority" ? "PUT" : "POST",
      );
      onSaved();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };
  function kindValue() {
    return kind;
  }
  const toggle = (items: string[], value: string) =>
    items.includes(value)
      ? items.filter((item) => item !== value)
      : [...items, value];
  const chapterEntries = Object.entries(chapterOptions).filter(
    ([value]) => !["literature", "methods", "results"].includes(value),
  );
  return (
    <details className="rule-advanced">
      <summary>原文适用与阶段裁决</summary>
      <p className="muted">
        保留原句与历史。保存后需要发布新版本；来源性质变化还需要重新审核或人工确认。
      </p>
      <label className="field">
        <span>文档用途</span>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="graduation_thesis">毕业论文</option>
          <option value="proposal">开题报告</option>
          <option value="literature_assignment">独立综述作业</option>
          <option value="retrieval_assignment">检索实训</option>
          <option value="tool_tutorial">工具教程</option>
          <option value="assessment_rubric">评分参考</option>
          <option value="thesis_example">论文样例</option>
        </select>
      </label>
      <fieldset>
        <legend>用于哪些阶段</legend>
        {Object.entries(stageLabels).map(([value, label]) => (
          <label key={value}>
            <input
              type="checkbox"
              checked={stages.includes(value)}
              onChange={() => setStages(toggle(stages, value))}
            />
            {label}
          </label>
        ))}
      </fieldset>
      <fieldset>
        <legend>适用章节</legend>
        {chapterEntries.map(([value, label]) => (
          <label key={value}>
            <input
              type="checkbox"
              checked={chapters.includes(value)}
              onChange={() =>
                setChapters(
                  value === "global"
                    ? chapters.includes("global")
                      ? []
                      : ["global"]
                    : toggle(
                        chapters.filter((item) => item !== "global"),
                        value,
                      ),
                )
              }
            />
            {label}
          </label>
        ))}
        <small>不选择新章节类型时保留原有具体章节范围。</small>
      </fieldset>
      <label className="field">
        <span>数量核对范围</span>
        <select
          value={aggregation}
          onChange={(e) => setAggregation(e.target.value)}
        >
          <option value="each_section">每个适用章节</option>
          <option value="document">全文累计</option>
          <option value="each_object">每个目标对象</option>
        </select>
      </label>
      {rule.source_id && (
        <label className="field">
          <span>这条原文的来源性质</span>
          <select
            value={authority}
            onChange={(e) => setAuthority(e.target.value)}
          >
            <option value="course">课程或一般写作建议</option>
            <option value="binding">已确认适用的正式要求</option>
            <option value="reference">知识或示例参考</option>
          </select>
        </label>
      )}
      {rule.source_id && (
        <details>
          <summary>补齐指代或跨页上下文</summary>
          <button
            type="button"
            className="btn"
            onClick={() =>
              void api(`/rules/${rule.id}/context-candidates`)
                .then((v) => setContextSources(v.items))
                .catch((e) => setError(e.message))
            }
          >
            读取附近原文
          </button>
          <label className="field">
            <span>上下文来源</span>
            <select
              value={contextId}
              onChange={(e) => {
                setContextId(e.target.value);
                setContextQuote(
                  contextSources.find((s) => s.id === e.target.value)?.text ??
                    "",
                );
              }}
            >
              <option value="">不新增绑定</option>
              {contextSources.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>必要上下文原句</span>
            <textarea
              value={contextQuote}
              maxLength={4000}
              onChange={(e) => setContextQuote(e.target.value)}
            />
          </label>
          <p className="muted">
            按原句绑定列表成员或限定条件；原件变化后需重新核对。
          </p>
        </details>
      )}
      <label className="field">
        <span>原件及适用依据</span>
        <textarea
          value={reason}
          minLength={8}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      {rule.human_rebase_required && (
        <fieldset>
          <legend>原件变化后的人工裁决</legend>
          <select
            value={rebaseAction}
            onChange={(e) => setRebaseAction(e.target.value)}
          >
            <option value="retain_as_author">明确作为用户新增要求保留</option>
            <option value="replace_source">对照新原件，重新关联来源</option>
            <option value="reject">明确排除此要求，保留历史</option>
          </select>
          {rebaseAction === "replace_source" && (
            <>
              <button
                type="button"
                className="btn"
                onClick={() =>
                  void api(`/rules/${rule.id}/rebase-candidates`)
                    .then((value) => setSources(value.items))
                    .catch((cause) => setError(cause.message))
                }
              >
                读取本页可用原文
              </button>
              <select
                value={sourceId}
                onChange={(e) => setSourceId(e.target.value)}
              >
                <option value="">选择已核对的原文片段</option>
                {sources.map((source) => (
                  <option key={source.id} value={source.id}>
                    {source.label}：{source.preview}
                  </option>
                ))}
              </select>
              <label>
                <input
                  type="checkbox"
                  checked={compared}
                  onChange={(e) => setCompared(e.target.checked)}
                />
                已对照所选原件确认这条要求
              </label>
            </>
          )}
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => void act("rebase")}
          >
            保存原件差异裁决
          </button>
        </fieldset>
      )}
      {error && <p className="alert">{error}</p>}
      <div className="actions">
        <button
          type="button"
          className="btn"
          disabled={busy}
          onClick={() => void act("semantics")}
        >
          保存适用裁决
        </button>
        {rule.source_id && (
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => void act("authority")}
          >
            保存这条原文的来源性质
          </button>
        )}
        {rule.adopted_semantics && (
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => void act("reset-semantics")}
          >
            撤回适用覆盖，沿用当前条款
          </button>
        )}
      </div>
    </details>
  );
}
