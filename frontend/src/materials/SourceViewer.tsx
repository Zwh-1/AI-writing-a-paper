import { useLoad } from "../core/useResource";
import { Button, Badge, Empty, Field } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse } from "../core/presentation";
import WorkspaceDialog from "../workspace/WorkspaceDialog";
import { MaterialSummary } from "../MaterialSummary";
import LiteratureEvidence from "./LiteratureEvidence";
import { PageSourceTools } from "../Completion";
import { useState, useEffect, useRef } from "react";
import { Download, ChevronRight, ChevronLeft, Check, LoaderCircle, Sparkles } from "lucide-react";
import { apiUrl, send } from "../client";

export default function SourceViewer({ file, onClose }: { file: Row; onClose: () => void }) {
  const { tick, act, notify } = useApp();
  const { data: pages, set: setPages } = useLoad("/files/" + file.id + "/pages", tick);
  const { data: parseReport, set: setParseReport } = useLoad("/files/" + file.id + "/parse-report", tick);
  const [renderTask, setRenderTask] = useState("");
  const [showOriginal, setShowOriginal] = useState(false);
  const { data: renderJob } = useLoad(renderTask ? "/tasks/" + renderTask : null, tick);
  useEffect(() => { if (renderJob?.status === "succeeded") setShowOriginal(true); }, [renderJob?.status]);
  const [idx, setIdx] = useState((file.initialPage ?? 1) - 1),
    [transcript, setTranscript] = useState(""),
    [reason, setReason] = useState("");
  const p = pages?.[idx];
  const images = parse(p?.images, []);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [documentReviewBusy, setDocumentReviewBusy] = useState(false);
  const reviewInFlight = useRef(false);
  const [pendingPage,setPendingPage]=useState<number|null>(null);
  const goToOriginalPage=(number:number)=>{
    if(reviewInFlight.current)return;
    const next=pages?.findIndex((page:Row)=>page.page_number===number);
    if(next!==undefined&&next>=0){setIdx(next);setPendingPage(null);document.querySelector('.source-content')?.scrollIntoView({behavior:'smooth',block:'start'});}
    else if(!pages?.length)setPendingPage(number);
    else notify('该页不在当前原件中，请核对引用版本。',true);
  };
  useEffect(()=>{setPendingPage(null);},[file.id]);
  useEffect(()=>{
    if(pendingPage===null||!pages?.length)return;
    const next=pages.findIndex((page:Row)=>page.page_number===pendingPage);
    setPendingPage(null);
    if(next>=0){setIdx(next);document.querySelector('.source-content')?.scrollIntoView({behavior:'smooth',block:'start'});}
    else notify('该页不在当前原件中，请核对引用版本。',true);
  },[pages,pendingPage]);
  const hasTranscript = Boolean(transcript.trim());
  const reviewComplete = (p?.current_review_state ?? p?.review_state) === "reviewed" && !hasTranscript;
  const documentReviewComplete = Boolean(pages?.length) && pages.every((page:Row)=>["reviewed","not_applicable"].includes(page.current_review_state ?? page.review_state));
  useEffect(() => { setTranscript(""); setReason(""); }, [p?.id]);
  return (
    <WorkspaceDialog title={file.name} wide onClose={onClose} closeLabel="关闭资料查看" busy={reviewBusy || documentReviewBusy}>
      <div className="viewer-toolbar">
        <Button onClick={() => act(() => send("/files/" + file.id + "/reparse", {}), "已排队执行本地补解析，保留来源和人工修改")}>补解析 / 重试缺项</Button>
        {file.extension === ".pptx" && <Button disabled={renderJob?.status === "running" || renderJob?.status === "queued"} onClick={async () => { const job = await act(() => send("/projects/" + file.project_id + "/advanced/office", {file_id:file.id}), "原版式预览正在本地准备"); if (job) setRenderTask(job.id); }}>对照整页原件</Button>}
        {file.role === "draft" && (
          <Button
            onClick={() =>
              act(
                () => send("/files/" + file.id + "/import-draft", {}),
                "已有草稿已建立正文版本，请到正文编辑核对引用与图表",
              )
            }
          >
            从此草稿建立正文
          </Button>
        )}
        <Button disabled={documentReviewBusy || reviewBusy || idx === 0} onClick={() => setIdx((i) => i - 1)}>
          <ChevronLeft size={15} />
        </Button>
        <select value={idx} disabled={reviewBusy || documentReviewBusy || !pages?.length} onChange={(e) => setIdx(Number(e.target.value))}>
          {!pages?.length&&<option value="">{pages?"暂无可定位页面":"正在加载原文页…"}</option>}
          {pages?.map((p: Row, i: number) => (
            <option key={p.id} value={i}>
              第 {p.page_number} 页 · {p.title.slice(0, 40)}
            </option>
          ))}
        </select>
        <Button
          disabled={documentReviewBusy || reviewBusy || !pages || idx >= pages.length - 1}
          onClick={() => setIdx((i) => i + 1)}
        >
          <ChevronRight size={15} />
        </Button>
        <a className="btn" href={apiUrl("/files/" + file.id + "/download")}>
          <Download size={14} />
          原文件
        </a>
      </div>
      {pendingPage!==null&&<p role="status">正在定位第{pendingPage}页原文…</p>}
      <MaterialSummary file={file} tick={tick} onPage={goToOriginalPage} />
      {file.role === "research" && <LiteratureEvidence pid={file.project_id} fid={file.id} tick={tick} onPage={goToOriginalPage} />}
      {parseReport && <div className="material-parse-detail" data-testid="parse-report">
        <div className="summary-heading">
          <div>
            <strong>原文提取：{parseReport.label}</strong>{parseReport.repair_needed && <p className="muted">待处理：{(parseReport.repair_reasons ?? []).join("；")}</p>} · 图片识别完成 {parseReport.ocr_completed_pages} 页，待补 {parseReport.ocr_pending_pages} 页，缺项 {parseReport.ocr_failed_pages} 页。
            <p>原文提取核对 {parseReport.reviewed_pages}/{parseReport.pages} 页{parseReport.excluded_pages > 0 ? "；已排除 " + parseReport.excluded_pages + " 页" : ""}。请对照原页检查数字、否定词、表格和正反例；此进度不代表 AI 总结已审核。</p>
          </div>
          {documentReviewComplete ? (
            <span className="badge green document-review-complete" role="status"><Check size={15} />本文档原文核对已完成</span>
          ) : (
            <Button variant="primary" disabled={documentReviewBusy || reviewBusy || hasTranscript || !pages?.length || file.status !== "ready"} onClick={async () => {
              if (reviewInFlight.current || hasTranscript) return;
              reviewInFlight.current = true;
              setDocumentReviewBusy(true);
              try {
                const result = await act(() => send("/files/" + file.id + "/review", { confirm: true, page_ids: pages.map((page: Row) => page.id), expected_text_hashes: Object.fromEntries(pages.map((page:Row)=>[page.id,page.current_text_hash])) }), "本文档原文核对已完成；AI 总结仍需另行审阅");
                if (result) { setPages(result.pages); setParseReport(result.parse_report); }
              } finally { reviewInFlight.current = false; setDocumentReviewBusy(false); }
            }}>
              {documentReviewBusy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}
              {documentReviewBusy ? "正在保存整份文档核对…" : "确认整份文档原文已核对"}
            </Button>
          )}
        </div>
        {!documentReviewComplete && <p className="muted">整份确认会将本文件剩余 {parseReport.unreviewed_pages} 页原文标记为已核对，保留已排除页面，不代表 AI 总结已审核。{hasTranscript ? "请先保存或清空当前页的补充内容。" : ""}</p>}
      </div>}
      {renderJob?.status === "failed" && <p className="error-text">原版式预览失败：{renderJob.error}</p>}
      {p ? (
        <>
          {showOriginal && file.extension === ".pptx" && <img className="material-original-page" alt={"第" + p.page_number + "页原版式预览"} src={apiUrl("/pages/" + p.id + "/office-preview")} onError={() => {setShowOriginal(false);notify("整页预览暂不可用，请查看原文件或重试本地渲染", true);}} />}
          <PageSourceTools key={p.id} pageId={p.id} tick={tick} act={act} />
          <div className="section-heading"><h3>本页原文提取核对</h3></div>
          <div className="viewer-status">
            <Badge value={(p.current_review_state ?? p.review_state) === "reviewed" ? "当前提取已核对" : p.review_state === "not_applicable" ? "原文页已排除" : "原文待核对"} tone={(p.current_review_state ?? p.review_state) === "reviewed" ? "green" : p.review_state === "not_applicable" ? "" : "amber"} />
            <span>本页识别：{({pending:"待处理",running:"处理中",legacy_ocr:"旧版识别，需补解析",complete:"文字已识别，原文待核对",no_text:"已检查，未识别到文字",failed:"失败",partial:"存在缺项",unavailable:"引擎不可用",not_needed:"原生文字提取",reviewed:"保留原文人工核对结果",excluded:"原文页已人工排除"} as Row)[p.extraction?.ocr_state] ?? "待检查"}</span>
            <span>
              {p.has_visual
                ? "请对照原页核对提取文字与图片中的文字"
                : "请对照原页检查提取文字是否完整、准确"}
            </span>
          </div>
          {!!p.extraction?.warnings?.length && <div className="material-parse-warnings" role="status">{p.extraction.warnings.map((warning: string, i: number) => <p key={i}>{warning}</p>)}</div>}
          {!!p.extraction?.errors?.length && <div className="material-parse-errors" role="status">{p.extraction.errors.map((error: string, i: number) => <p key={i}>{error}</p>)}</div>}
          <div className="source-content">
            <h3>{p.title}</h3>
            <pre>
              {(p.current_text ?? p.text) || "本页没有可直接提取的文字，请查看图片或原件。"}
            </pre>
            {p.current_parse_id && <p className="muted">当前解析版本：{p.current_parse_id}</p>}
            {!!p.independent_observations?.length && <details><summary>独立转录与补充观察（{p.independent_observations.length}）</summary>{p.independent_observations.map((o:Row)=><article key={o.unit_id}><small>{o.origin} · {o.review_state}</small><pre>{o.text}</pre></article>)}</details>}
            {p.current_text !== undefined && p.current_text !== p.text && <details><summary>历史提取与补充记录</summary><pre>{p.text}</pre></details>}
            {p.notes && (
              <details>
                <summary>讲者备注</summary>
                <pre>{p.notes}</pre>
              </details>
            )}
            {file.extension === ".pdf" && (
              <img
                className="source-preview"
                alt="PDF原页"
                src={apiUrl("/pages/" + p.id + "/preview")}
              />
            )}
            <div className="source-images">
              {images.map((im: Row) => (
                <a
                  key={im.sha256}
                  href={apiUrl("/images/" + im.sha256)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <img
                    loading="lazy"
                    alt="幻灯片原始图片"
                    src={apiUrl("/images/" + im.sha256)}
                  />
                </a>
              ))}
            </div>
          </div>
          <Field label="补充原文转录或 OCR 纠错说明" hint="内容将追加到当前页原文，留空则保留现有文字。确认仅记录本页原文核对，不代表 AI 总结已审核。">
            <textarea
              rows={4}
              disabled={reviewBusy || documentReviewBusy}
              value={transcript}
              onChange={(e) => setTranscript(e.target.value)}
              placeholder="补充遗漏的原文，或注明识别错误及正确内容；保留数字、否定词与正反例标签"
            />
          </Field>
          <div className="actions">
            {reviewComplete ? (
              <span className="badge green source-review-complete" role="status"><Check size={15} />本页原文已核对</span>
            ) : (
              <Button
                variant="primary"
                disabled={reviewBusy || documentReviewBusy}
                onClick={async () => {
                  if (reviewInFlight.current || (p.review_state === "reviewed" && !transcript.trim())) return;
                  reviewInFlight.current = true;
                  setReviewBusy(true);
                  try {
                    const d = await act(
                      () => send("/pages/" + p.id, { review_state: "reviewed", expected_text_hash: p.current_text_hash, transcript }, "PATCH"),
                      "本页原文已核对；AI 总结仍需另行对照原文审阅",
                    );
                    if (d) {
                      setPages((current: Row[]) => current.map((page: Row) => page.id === d.id ? { ...page, ...d } : page));
                      setTranscript("");
                    }
                  } finally {
                    reviewInFlight.current = false;
                    setReviewBusy(false);
                  }
                }}
              >
                {reviewBusy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}
                {reviewBusy ? "正在保存核对…" : p.review_state === "reviewed" ? "保存补充并确认核对" : "确认本页原文已核对"}
              </Button>
            )}
            {reviewComplete && idx < pages.length - 1 && (
              <Button disabled={documentReviewBusy} onClick={() => setIdx((i) => i + 1)}>核对下一页<ChevronRight size={15} /></Button>
            )}
            <Button
              onClick={() =>
                act(
                  () => send("/pages/" + p.id + "/ocr", {}),
                  "已创建视觉识别任务，请在任务中心查看候选并人工核对",
                )
              }
              disabled={documentReviewBusy || reviewBusy || (!images.length && file.extension !== ".pdf")}
            >
              <Sparkles size={15} />
              API 图片识别
            </Button>
            <Button
              disabled={reviewBusy || documentReviewBusy}
              onClick={async () => {
                if (!reason) {
                  notify("排除页面需要填写理由", true);
                  return;
                }
                await act(
                  () =>
                    send(
                      "/pages/" + p.id,
                      { review_state: "not_applicable", review_note: reason },
                      "PATCH",
                    ),
                  "本页已排除",
                );
              }}
            >
              不作为规则来源
            </Button>
          </div>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="排除理由，例如：封面或与当前论文无关的示例"
            className="mt"
          />
        </>
      ) : (
        <Empty
          title="页面仍在解析"
          detail="可在任务中心查看进度，解析完成后会出现在这里。"
        />
      )}
    </WorkspaceDialog>
  );
}
