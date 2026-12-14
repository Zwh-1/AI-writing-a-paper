import { useEffect, useRef, useState } from "react";
import { ImagePlus, WandSparkles, X, Check, RefreshCw } from "lucide-react";
import { apiUrl, send } from "../client";
import { useCommand } from "../tasks/useCommand";
import { TaskStatus } from "../research/shared";
import {
  readVisualSession,
  saveVisualSession,
  clearVisualSession,
  parseVisualDraft,
  visualNodes,
  visualChanges,
} from "./visualSession";
import "./visualAssistant.css";
import VisualQualityReport from "./VisualQualityReport";
import HistoricalVisualCheck from "./HistoricalVisualCheck";

type Row = Record<string, any>;
type Props = {
  pid: string;
  sectionId?: string;
  editor?: any;
  asset?: Row;
  getRevision?: () => string;
  ensureSaved?: () => Promise<boolean>;
  onDocumentAdopted?: (revision: Row) => void;
  onSaved?: () => void | Promise<void>;
};
const kinds: Record<string, string> = {
  flowchart: "流程图",
  architecture: "架构图",
  module: "功能模块图",
  er: "ER 图",
  use_case: "用例图",
  class_diagram: "类图",
  sequence: "时序图",
  data_flow: "数据流图",
  contract_interaction: "合约交互图",
  circuit: "电路设计图",
  structure: "结构示意图",
  three_line_table: "三线表",
};
const targetFor = (scope: Row) => ({
  ...(scope.section_id
    ? { section_id: scope.section_id, node_id: scope.node_id }
    : {}),
  ...(scope.source_artifact_id
    ? {
        source_artifact_id: scope.source_artifact_id,
        source_asset_version_id: scope.source_asset_version_id,
      }
    : {}),
});

function OriginalVisual({ source }: { source: Row }) {
  const spec = source.spec;
  return (
    <details className="iv-original" open>
      <summary>
        修改前 ·{" "}
        {source.asset ? `固定版本 ${source.asset.revision}` : "正文表格"}
      </summary>
      {source.asset && source.asset.representation !== "native_table" ? (
        <img
          className="iv-image"
          src={apiUrl(`/asset-versions/${source.asset.asset_version_id}/file`)}
          alt="修改前的原图"
        />
      ) : spec?.kind === "three_line_table" ? (
        <div className="iv-table-scroll">
          <table className="iv-table" aria-label="修改前的原表">
            <thead>
              <tr>
                {spec.headers.map((v: string, i: number) => (
                  <th key={i}>{v}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {spec.rows.map((row: string[], ri: number) => (
                <tr key={ri}>
                  {row.map((v, ci) => (
                    <td key={ci}>{v}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <p>{spec?.title}</p>
      {spec?.note && <p>表注：{spec.note}</p>}
      {source.explanation && <p>{source.explanation}</p>}
    </details>
  );
}

export function selectedVisualContext(editor: any): Row | null {
  if (!editor || editor.isDestroyed) return null;
  let selected: Row | null = null;
  const position = editor.state.selection.from;
  editor.state.doc.forEach((node: any, offset: number) => {
    if (offset <= position && offset + node.nodeSize > position)
      selected = { node_id: node.attrs.nodeId, type: node.type.name };
  });
  return selected;
}

export default function VisualAssistant({
  pid,
  sectionId,
  editor,
  asset,
  getRevision,
  ensureSaved,
  onDocumentAdopted,
  onSaved,
}: Props) {
  const [selection, setSelection] = useState<Row | null>(null);
  const [open, setOpen] = useState(false),
    [source, setSource] = useState<Row | null>(null);
  const [target, setTarget] = useState<Row>({}),
    [kind, setKind] = useState("flowchart");
  const [method, setMethod] = useState("auto"),
    [title, setTitle] = useState("");
  const [instruction, setInstruction] = useState(""),
    [explanation, setExplanation] = useState("");
  const [prepared, setPrepared] = useState<Row | null>(null),
    [result, setResult] = useState<Row | null>(null);
  const [draft, setDraft] = useState(""),
    [checked, setChecked] = useState(false),
    [note, setNote] = useState("");
  const [allowData, setAllowData] = useState(false),
    [notice, setNotice] = useState("");
  const [sessionSaved, setSessionSaved] = useState(true);
  const host = useRef<HTMLElement>(null),
    submitKey = useRef({ fingerprint: "", id: "" });
  const applyAttempt = useRef<{ fingerprint: string; request: Row } | null>(
    null,
  );
  const localKey = useRef({ fingerprint: "", id: "" });
  const active = useRef(true);
  const epoch = useRef(0),
    sessionReady = useRef(false);
  const base = `/projects/${pid}/visual-actions`;
  const sessionKey = `${pid}:embedded-visual-draft:${sectionId || asset?.id || "asset"}`;
  const acceptResult = async (value: Row) => {
    if (!value?.asset || !value.visual_scope) return;
    ++epoch.current;
    let original = source;
    if (!original) {
      try {
        original = await send(base + "/context", {
          ...targetFor(value.visual_scope),
          resume_scope: value.visual_scope,
        });
      } catch {
        /* The saved candidate remains visible; adoption still checks its original scope. */
      }
    }
    if (!active.current) return;
    sessionReady.current = true;
    setResult(value);
    setDraft(JSON.stringify(value.asset.metadata.spec, null, 2));
    const scope = value.visual_scope;
    setTarget(targetFor(scope));
    setSource(original || { scope, node_type: scope.node_type });
    setKind(value.asset.metadata.spec.kind);
    setTitle(value.asset.metadata.spec.title);
    setExplanation(value.asset.metadata.explanation || "");
    setMethod(value.asset.representation === "raster" ? "image" : "auto");
    setPrepared(null);
    setChecked(false);
    setNote("");
    setOpen(true);
    setNotice("候选已保存。核对后可替换原图表或插入当前段落之后。");
    await onSaved?.();
  };
  const command = useCommand(
    acceptResult,
    `${pid}:embedded-visual:${sectionId || asset?.id || "asset"}`,
  );
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  useEffect(() => {
    let cancelled = false;
    sessionReady.current = false;
    const saved = readVisualSession(sessionKey),
      version = epoch.current;
    if (!saved) {
      sessionReady.current = true;
      return;
    }
    void send(base + "/context", {
      ...saved.target,
      resume_scope: saved.scope,
      ...(saved.candidate
        ? {
            candidate_artifact_id: saved.candidate.id,
            candidate_asset_version_id: saved.candidate.version,
          }
        : {}),
    })
      .then((value) => {
        if (cancelled || epoch.current !== version) return;
        setSource(value);
        setTarget(targetFor(value.scope));
        setResult(value.candidate || null);
        setDraft(saved.draft);
        setTitle(saved.title || "");
        setInstruction(saved.instruction || "");
        setExplanation(saved.explanation || "");
        setKind(
          value.candidate?.asset.metadata.spec.kind ||
            value.spec?.kind ||
            saved.kind ||
            "flowchart",
        );
        setMethod(saved.method || "auto");
        setAllowData(saved.allowData === true);
        submitKey.current = saved.submitKey || { fingerprint: "", id: "" };
        localKey.current = saved.localKey || { fingerprint: "", id: "" };
        setChecked(false);
        setNote("");
        setPrepared(null);
        setOpen(true);
        setNotice(
          "已恢复本次草稿与已保存候选，请核对后继续。生成要求需重新预览。",
        );
        sessionReady.current = true;
      })
      .catch(() => {
        if (!cancelled && epoch.current === version)
          setNotice(
            "草稿仍保留，但原内容暂不可恢复或已经变化。请重新选择需要修改的内容。",
          );
      });
    return () => {
      cancelled = true;
    };
  }, [sessionKey, base]);
  useEffect(() => {
    if (!sessionReady.current || !source?.scope || (!draft && !open)) return;
    setSessionSaved(
      saveVisualSession(sessionKey, {
        target,
        scope: source.scope,
        draft,
        title,
        instruction,
        explanation,
        kind,
        method,
        allowData,
        candidate: result?.asset
          ? { id: result.asset.id, version: result.asset.asset_version_id }
          : null,
        submitKey: submitKey.current,
        localKey: localKey.current,
      }),
    );
  }, [
    sessionKey,
    source,
    target,
    draft,
    title,
    instruction,
    explanation,
    kind,
    method,
    allowData,
    result,
    open,
  ]);
  useEffect(() => {
    if (!editor) return;
    const changed = () => setSelection(selectedVisualContext(editor));
    editor.on("selectionUpdate", changed);
    editor.on("update", changed);
    changed();
    return () => {
      editor.off("selectionUpdate", changed);
      editor.off("update", changed);
    };
  }, [editor]);
  const start = async (override?: string, referenceId?: string) => {
    if (command.busy) return;
    const chosen = override
      ? { node_id: override }
      : selectedVisualContext(editor);
    if (ensureSaved && !(await ensureSaved())) return;
    if (sectionId && !chosen?.node_id)
      throw new Error("请先选择需要配图的段落或待修改的图片、表格。");
    const request = sectionId
      ? {
          section_id: sectionId,
          node_id: chosen!.node_id,
          ...(referenceId ? { source_artifact_id: referenceId } : {}),
        }
      : {
          source_artifact_id: asset?.id,
          source_asset_version_id: asset?.asset_version_id,
        };
    const value = await send(base + "/context", request);
    if (!active.current) return;
    ++epoch.current;
    sessionReady.current = true;
    setTarget(targetFor(value.scope));
    setSource(value);
    setResult(null);
    setPrepared(null);
    setNotice("");
    setKind(
      value.spec?.kind ||
        (value.node_type === "table" ? "three_line_table" : "flowchart"),
    );
    setMethod(value.asset?.representation === "raster" ? "image" : "auto");
    setTitle(value.spec?.title || "");
    setInstruction("");
    setExplanation(value.explanation || "");
    setDraft(
      value.spec && value.asset?.representation !== "raster"
        ? JSON.stringify(value.spec, null, 2)
        : "",
    );
    setChecked(false);
    setNote("");
    setAllowData(false);
    setOpen(true);
    applyAttempt.current = null;
    submitKey.current = { fingerprint: "", id: "" };
    localKey.current = { fingerprint: "", id: "" };
  };
  useEffect(() => {
    if (!sectionId) return;
    const edit = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail.section_id && detail.section_id !== sectionId) return;
      void command.run(async () => {
        await start(detail.node_id, detail.source_artifact_id);
        host.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      });
    };
    window.addEventListener("paper-visual-edit", edit);
    return () => window.removeEventListener("paper-visual-edit", edit);
  }, [sectionId, command.run, command.busy, base]);
  const assetResult = result?.asset;
  const raster = (assetResult || source?.asset)?.representation === "raster";
  const { spec, error: draftError } = parseVisualDraft(draft);
  const sourceTable =
    source?.node_type === "table" || source?.spec?.kind === "three_line_table";
  const structured = spec && !raster && assetResult?.representation !== "image";
  const draftChanged =
    !!assetResult &&
    ((!raster &&
      draft !== JSON.stringify(assetResult.metadata.spec, null, 2)) ||
      title !== assetResult.metadata.spec.title ||
      explanation !== (assetResult.metadata.explanation || ""));
  const requestBody = () => ({
    ...target,
    kind,
    title,
    method,
    instruction,
    explanation,
    ...(draft && !raster ? { current_spec: spec } : {}),
    ...(assetResult
      ? {
          candidate_artifact_id: assetResult.id,
          candidate_asset_version_id: assetResult.asset_version_id,
        }
      : {}),
    allow_data_changes: allowData,
  });
  const invalidate = () => {
    setPrepared(null);
    setChecked(false);
    setNotice("");
  };
  const preview = async () => {
    if (!raster && draftError) throw new Error(draftError);
    const body = requestBody();
    const brief = await send(base + "/prepare", body);
    setPrepared({ ...brief, request: body });
    setNotice("已按当前内容整理要求，尚未调用模型。");
  };
  const generate = async () => {
    if (
      !prepared ||
      JSON.stringify(requestBody()) !== JSON.stringify(prepared.request)
    )
      throw new Error("要求已变化，请重新预览。");
    const fingerprint = JSON.stringify({
      request: prepared.request,
      brief_hash: prepared.brief_hash,
    });
    if (submitKey.current.fingerprint !== fingerprint)
      submitKey.current = { fingerprint, id: crypto.randomUUID() };
    persistRequestKeys();
    return send(base + "/tasks", {
      ...prepared.request,
      brief_hash: prepared.brief_hash,
      request_id: submitKey.current.id,
    });
  };
  const saveLocal = () => {
    if (!raster && (!spec || draftError))
      throw new Error(draftError || "请先补充图表结构");
    const body = {
      ...target,
      ...(raster ? {} : { current_spec: { ...spec, title } }),
      title,
      explanation,
      candidate_artifact_id: assetResult?.id,
      candidate_asset_version_id: assetResult?.asset_version_id,
    };
    const fingerprint = JSON.stringify(body);
    if (localKey.current.fingerprint !== fingerprint)
      localKey.current = { fingerprint, id: crypto.randomUUID() };
    persistRequestKeys();
    return send(base + "/render", { ...body, request_id: localKey.current.id });
  };
  const apply = async () => {
    if (!assetResult || !checked || draftChanged)
      throw new Error("请先保存并核对当前候选。");
    if (ensureSaved && !(await ensureSaved())) return;
    const body = {
      artifact_id: assetResult.id,
      asset_version_id: assetResult.asset_version_id,
      visual_scope: result!.visual_scope,
      base_revision_id: getRevision?.(),
      confirmed: checked,
      review_note: note,
    };
    const fingerprint = JSON.stringify({
      ...body,
      base_revision_id: undefined,
    });
    if (applyAttempt.current?.fingerprint !== fingerprint)
      applyAttempt.current = {
        fingerprint,
        request: { ...body, request_id: crypto.randomUUID() },
      };
    let value: Row;
    try {
      value = await send(base + "/apply", applyAttempt.current.request);
    } catch (error) {
      if ((error as Row).status >= 400 && (error as Row).status < 500)
        applyAttempt.current = null;
      throw error;
    }
    onDocumentAdopted?.(value.revision);
    setChecked(false);
    setNotice(
      value.replaced
        ? "已替换原图表，原节点及交叉引用位置保留。"
        : "已插入绑定段落之后，图后说明一并保存。",
    );
    setResult(null);
    setPrepared(null);
    setDraft("");
    setOpen(false);
    setSource(null);
    setTarget({});
    sessionReady.current = false;
    clearVisualSession(sessionKey);
    await onSaved?.();
  };
  const update = (change: (next: Row) => void) => {
    if (!spec) return;
    const next = structuredClone(spec);
    change(next);
    setDraft(JSON.stringify(next, null, 2));
    invalidate();
  };
  const persistRequestKeys = () => {
    if (source?.scope)
      setSessionSaved(
        saveVisualSession(sessionKey, {
          target,
          scope: source.scope,
          draft,
          title,
          instruction,
          explanation,
          kind,
          method,
          allowData,
          candidate: result?.asset
            ? { id: result.asset.id, version: result.asset.asset_version_id }
            : null,
          submitKey: submitKey.current,
          localKey: localKey.current,
        }),
      );
  };
  const resetDraft = () => {
    const saved = assetResult?.metadata.spec || source?.spec;
    setDraft(saved && !raster ? JSON.stringify(saved, null, 2) : "");
    setTitle(saved?.title || "");
    setExplanation(
      assetResult
        ? assetResult.metadata.explanation || ""
        : source?.explanation || "",
    );
    invalidate();
  };
  const selectionLabel = asset
    ? "修改图片与表格"
    : selection?.type === "figure"
      ? "修改当前图片"
      : selection?.type === "table"
        ? "修改当前表格"
        : "为当前段落配图";
  const nodes = visualNodes(spec);
  const changes = visualChanges(source?.spec, spec ? { ...spec, title } : null);
  if (source?.explanation !== undefined && explanation !== source.explanation)
    changes.push("图后说明已修改");
  if (
    source?.asset &&
    assetResult &&
    source.asset.sha256 !== assetResult.sha256 &&
    !changes.length
  )
    changes.push("图像内容已更新，请对照原图核对");
  const localChanged = assetResult
    ? draftChanged
    : !!source?.spec &&
      (draft !== JSON.stringify(source.spec, null, 2) ||
        title !== source.spec.title ||
        explanation !== source.explanation);
  const stale =
    assetResult?.metadata.generation_quality?.source_changed ||
    assetResult?.metadata.alignment_status === "source_changed";
  const canApply =
    !!assetResult &&
    checked &&
    !draftChanged &&
    !stale &&
    assetResult?.metadata.visual_checks?.after?.state !== "failed" &&
    (!raster || note.trim().length >= 6) &&
    !command.busy;
  return (
    <section
      className="inline-visual"
      ref={host}
      aria-label="当前内容的图表工具"
    >
      <div className="iv-launch">
        <button
          className="btn"
          disabled={command.busy || (!!sectionId && !selection?.node_id)}
          onClick={() => void command.run(() => start())}
        >
          <ImagePlus size={15} />
          {selectionLabel}
        </button>
        {!open && source && (
          <button
            className="text-button"
            disabled={command.busy}
            onClick={() => setOpen(true)}
          >
            继续上次编辑
          </button>
        )}
        <span>在当前内容中生成、修改，保留来源与版本</span>
      </div>
      <TaskStatus task={command} />
      {notice && (
        <p className="iv-notice" role="status">
          {notice}
        </p>
      )}
      {!sessionSaved && (
        <p className="iv-warning" role="status">
          本次草稿未能缓存，请在离开前保存候选。
        </p>
      )}
      {open && (
        <div className="iv-panel">
          <div className="iv-header">
            <strong>
              {source?.node_type === "table"
                ? "修改正文表格"
                : source?.node_type === "figure" || asset
                  ? "修改当前图表"
                  : "为当前段落配图"}
            </strong>
            <button
              className="text-button"
              aria-label="收起图表工具"
              onClick={() => setOpen(false)}
            >
              <X size={17} />
            </button>
          </div>
          <div className="iv-columns">
            <div className="iv-inputs">
              <p className="iv-context">
                {source?.scope?.passages?.[0]?.text?.slice(0, 240) ||
                  source?.asset?.name ||
                  "使用当前图表的固定版本作为修改依据"}
              </p>
              {source?.asset && <HistoricalVisualCheck key={source.asset.asset_version_id} pid={pid} asset={source.asset} sectionId={sectionId} />}
              <div className="iv-row">
                <label>
                  图表类型
                  <select
                    aria-label="嵌入式图表类型"
                    value={kind}
                    disabled={command.busy || !!source?.spec || !!assetResult}
                    onChange={(e) => {
                      setKind(e.target.value);
                      invalidate();
                    }}
                  >
                    {Object.entries(kinds).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  图表标题
                  <input
                    aria-label="嵌入式图表标题"
                    value={title}
                    disabled={command.busy}
                    onChange={(e) => {
                      setTitle(e.target.value);
                      if (spec && !raster)
                        setDraft(
                          JSON.stringify(
                            { ...spec, title: e.target.value },
                            null,
                            2,
                          ),
                        );
                      invalidate();
                    }}
                  />
                </label>
              </div>
              <label>
                {source?.spec ? "具体修改要求" : "需要表达的内容"}
                <textarea
                  aria-label="嵌入式绘图要求"
                  rows={3}
                  value={instruction}
                  disabled={command.busy}
                  onChange={(e) => {
                    setInstruction(e.target.value);
                    invalidate();
                  }}
                  placeholder="例如：依据当前段落绘制流程图；或只修改一个节点的名称，保留其余关系。"
                />
              </label>
              <label>
                图后说明
                <textarea
                  aria-label="嵌入式图后说明"
                  rows={2}
                  value={explanation}
                  disabled={command.busy}
                  onChange={(e) => {
                    setExplanation(e.target.value);
                    invalidate();
                  }}
                />
              </label>
              <label>
                生成方式
                <select
                  aria-label="嵌入式生成方式"
                  value={method}
                  disabled={
                    command.busy || sourceTable || kind === "three_line_table"
                  }
                  onChange={(e) => {
                    setMethod(e.target.value);
                    invalidate();
                  }}
                >
                  <option value="auto">使用设置中的默认方式（ChatGPT 优先）</option>
                  <option value="structured">可编辑结构图表</option>
                  <option value="image">图片生成或修改</option>
                </select>
              </label>
              {sourceTable && (
                <label className="iv-check">
                  <input
                    type="checkbox"
                    checked={allowData}
                    disabled={command.busy}
                    onChange={(e) => {
                      setAllowData(e.target.checked);
                      invalidate();
                    }}
                  />
                  本次明确允许 AI 调整原表数据（默认保留数值）
                </label>
              )}
              <div className="iv-actions">
                <button
                  className="btn"
                  disabled={
                    command.busy ||
                    !instruction.trim() ||
                    (!raster && !!draftError)
                  }
                  onClick={() => void command.run(preview)}
                >
                  预览绘图要求 · 免费
                </button>
                <button
                  className="btn primary"
                  disabled={command.busy || !prepared}
                  onClick={() => void command.run(generate)}
                >
                  <WandSparkles size={14} />
                  生成候选（计费）
                </button>
              </div>
              {prepared && (
                <div className="iv-brief">
                  <strong>
                    {prepared.method === "image"
                      ? "图片生成或修改"
                      : "可编辑结构图表"}
                  </strong>
                  <p>目标小节：{[prepared.payload.target_context?.title, ...(prepared.payload.target_context?.heading_path ?? []).map((heading: Row) => heading.title)].filter(Boolean).join(" / ") || "尚未绑定"}</p>
                  <p>{prepared.summary}</p>
                  <p>{prepared.review_summary}</p>
                  <VisualQualityReport report={prepared.prompt_checks} phase="before" />
                  <p>
                    范围：当前{sourceTable ? "表格" : "段落或图表"}
                    及必要邻段。采用时保持绑定位置。
                  </p>
                  <details>
                    <summary>查看绘图依据与要求</summary>
                    <pre>
                      {prepared.payload.prepared_prompt ||
                        JSON.stringify(
                          {
                            title: prepared.title,
                            instruction: prepared.payload.instruction,
                            passages: prepared.scope.passages.map(
                              (row: Row) => ({
                                role: row.role,
                                text: row.text,
                              }),
                            ),
                            current_spec: prepared.payload.current_spec,
                          },
                          null,
                          2,
                        )}
                    </pre>
                  </details>
                </div>
              )}
            </div>
            <div className="iv-output">
              {(source?.asset || source?.spec) && (
                <OriginalVisual source={source} />
              )}
              {changes.length > 0 && (
                <details className="iv-changes" open>
                  <summary>本次改动 · {changes.length} 项</summary>
                  <ul>
                    {changes.slice(0, 30).map((change, i) => (
                      <li key={i}>{change}</li>
                    ))}
                  </ul>
                  {changes.length > 30 && (
                    <p>其余 {changes.length - 30} 项请对照原表核对。</p>
                  )}
                </details>
              )}
              {assetResult ? (
                <>
                  <div className="iv-output-head">
                    <strong>候选 · 固定版本 {assetResult.revision}</strong>
                    <span>
                      {assetResult.representation === "native_table"
                        ? "Word 原生表格"
                        : raster
                          ? "图片候选"
                          : "可编辑图表"}
                    </span>
                  </div>
                  {assetResult.representation !== "native_table" && (
                    <img
                      className="iv-image"
                      src={apiUrl(
                        `/asset-versions/${assetResult.asset_version_id}/file`,
                      )}
                      alt={assetResult.name}
                    />
                  )}
                  <VisualQualityReport report={assetResult.metadata.visual_checks?.after} phase="after" />
                  {(assetResult?.metadata.image_output_quality?.warnings ?? []).map((warning: string, index: number) => (
                    <p className="iv-warning" role="alert" key={`image-quality-${index}`}>{warning}</p>
                  ))}
                  {(result?.missing_materials || []).length > 0 && (
                    <div className="iv-warning">
                      <strong>采用前需核对</strong>
                      <ul>
                        {result!.missing_materials.map(
                          (text: string, i: number) => (
                            <li key={i}>{text}</li>
                          ),
                        )}
                      </ul>
                    </div>
                  )}
                  {stale && (
                    <p className="iv-warning" role="alert">
                      生成期间原内容发生变化，请重新选择当前内容生成。
                    </p>
                  )}
                </>
              ) : !source?.asset && !source?.spec ? (
                <p className="iv-empty">
                  生成后的候选在这里预览。已有图表可直接编辑结构或单元格，不调用图片模型。
                </p>
              ) : null}
              {structured && spec?.kind === "three_line_table" && (
                <>
                  <div className="iv-table-tools" aria-label="表格行列编辑">
                    <span>
                      {spec.rows.length} 行 × {spec.headers.length} 列
                    </span>
                    <button
                      className="btn"
                      disabled={command.busy || spec.rows.length >= 100}
                      onClick={() =>
                        update((next) =>
                          next.rows.push(next.headers.map(() => "")),
                        )
                      }
                    >
                      增加一行
                    </button>
                    <button
                      className="btn"
                      disabled={command.busy || spec.headers.length >= 10}
                      onClick={() =>
                        update((next) => {
                          next.headers.push(`列${next.headers.length + 1}`);
                          next.rows.forEach((row: string[]) => row.push(""));
                        })
                      }
                    >
                      增加一列
                    </button>
                  </div>
                  <div className="iv-table-scroll">
                    <table className="iv-table">
                      <thead>
                        <tr>
                          {spec.headers.map((value: string, i: number) => (
                            <th key={i}>
                              <input
                                aria-label={`图表表头 ${i + 1}`}
                                disabled={command.busy}
                                value={value}
                                onChange={(e) =>
                                  update((next) => {
                                    next.headers[i] = e.target.value;
                                  })
                                }
                              />
                              <button
                                className="text-button iv-remove"
                                aria-label={`删除第 ${i + 1} 列`}
                                disabled={
                                  command.busy || spec.headers.length <= 1
                                }
                                onClick={() =>
                                  update((next) => {
                                    next.headers.splice(i, 1);
                                    next.rows.forEach((row: string[]) =>
                                      row.splice(i, 1),
                                    );
                                  })
                                }
                              >
                                删除此列
                              </button>
                            </th>
                          ))}
                          <th className="iv-table-operation" scope="col">
                            行操作
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {spec.rows.map((row: string[], ri: number) => (
                          <tr key={ri}>
                            {row.map((value, ci) => (
                              <td key={ci}>
                                <input
                                  aria-label={`图表单元格 ${ri + 1}-${ci + 1}`}
                                  disabled={command.busy}
                                  value={value}
                                  onChange={(e) =>
                                    update((next) => {
                                      next.rows[ri][ci] = e.target.value;
                                    })
                                  }
                                />
                              </td>
                            ))}
                            <td className="iv-table-operation">
                              <button
                                className="text-button"
                                aria-label={`删除第 ${ri + 1} 行`}
                                disabled={command.busy || spec.rows.length <= 1}
                                onClick={() =>
                                  update((next) => {
                                    next.rows.splice(ri, 1);
                                  })
                                }
                              >
                                删除此行
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <label>
                    表注
                    <textarea
                      aria-label="图表表注"
                      rows={2}
                      disabled={command.busy}
                      value={spec.note || ""}
                      onChange={(e) =>
                        update((next) => {
                          next.note = e.target.value;
                        })
                      }
                    />
                  </label>
                </>
              )}
              {structured &&
                spec?.kind !== "three_line_table" &&
                nodes.length > 0 && (
                  <details className="iv-details">
                    <summary>直接修改图中文字</summary>
                    {nodes.map((node: Row) => (
                      <label key={node.id}>
                        {node.id}
                        <input
                          value={node.label}
                          disabled={command.busy}
                          aria-label={`图表节点 ${node.id}`}
                          onChange={(e) =>
                            update((next) => {
                              const all = visualNodes(next);
                              const selected = all.find(
                                (n: Row) => n.id === node.id,
                              );
                              if (selected) selected.label = e.target.value;
                            })
                          }
                        />
                      </label>
                    ))}
                  </details>
                )}
              {!raster && draft && (
                <details className="iv-details">
                  <summary>结构与高级编辑</summary>
                  <textarea
                    aria-label="嵌入式图表结构"
                    rows={9}
                    value={draft}
                    disabled={command.busy}
                    onChange={(e) => {
                      setDraft(e.target.value);
                      const parsed = parseVisualDraft(e.target.value);
                      if (typeof parsed.spec?.title === "string")
                        setTitle(parsed.spec.title);
                      invalidate();
                    }}
                  />
                </details>
              )}
              {!raster && draftError && (
                <p className="iv-warning" role="alert">
                  {draftError}
                </p>
              )}
              {localChanged && (
                <button
                  className="text-button iv-reset"
                  disabled={command.busy}
                  onClick={resetDraft}
                >
                  还原未保存修改
                </button>
              )}
              {draft && !raster && (
                <button
                  className="btn"
                  disabled={command.busy || !spec}
                  onClick={() => void command.run(saveLocal)}
                >
                  <RefreshCw size={14} />
                  保存结构并生成预览 · 本机
                </button>
              )}
              {raster && (!assetResult || draftChanged) && (
                <button
                  className="btn"
                  disabled={command.busy}
                  onClick={() => void command.run(saveLocal)}
                >
                  保存图题与说明 · 本机
                </button>
              )}
              {assetResult && (
                <div className="iv-adopt">
                  <label className="iv-check">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={command.busy || draftChanged}
                      onChange={(e) => setChecked(e.target.checked)}
                    />
                    已核对当前版本的文字、关系、图后说明及放置位置
                  </label>
                  {raster && sectionId && (
                    <label>
                      图片核对依据
                      <textarea
                        aria-label="嵌入式图片核对依据"
                        rows={2}
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                        placeholder="填写与实际设计逐项核对的依据"
                      />
                    </label>
                  )}
                  {sectionId ? (
                    <button
                      className="btn primary"
                      disabled={!canApply}
                      onClick={() => void command.run(apply)}
                    >
                      <Check size={15} />
                      {source?.node_type === "figure" ||
                      source?.node_type === "table"
                        ? "替换当前图表"
                        : "插入当前段落之后"}
                    </button>
                  ) : (
                    <p className="iv-context">
                      新候选已保存到现有共享资产中。可继续修改或通过原有“用于正文”流程使用。
                    </p>
                  )}
                  {draftChanged && (
                    <p className="iv-warning">
                      结构已修改，请先保存并生成新预览，再核对采用。
                    </p>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
